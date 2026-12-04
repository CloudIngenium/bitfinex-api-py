"""G42: a malformed account frame other than `n` no longer ends `start()`.

Typing a short, null, dict or string stream on the account channel (`on`,
`fon`, `ws`, `os`, `miu`, ...) used to raise AssertionError/TypeError out of
the handler, past the receive loop, and close the authenticated socket. A bad
record is now skipped with a WARNING; a snapshot with a bad item is dropped
whole with an ERROR (a partial snapshot would make a live order, offer,
credit, loan, position or wallet look absent) and signalled by a payload-free
`snapshot-dropped` event, since Bitfinex will not re-send it on this
connection. Well-formed frames type and emit exactly as before.
"""

import json
import logging
from functools import partial
from unittest.mock import MagicMock

import pytest

from bfxapi.types import dataclasses, serializers
from bfxapi.websocket import SnapshotDropped
from bfxapi.websocket._client.bfx_websocket_client import BfxWebSocketClient
from bfxapi.websocket._handlers import AuthEventsHandler

from .conftest import FakeWebSocket

_HOST = "wss://example.invalid/ws/2"
_LOGGER_NAME = "bfxapi.websocket._handlers.auth_events_handler"

# A string no log line may ever carry: it stands for account data.
_SECRET = "SECRET-PAYLOAD-7f3a"

# abbreviation -> (event, serializer), for every one-record event.
_SINGLE = {
    "on": ("order_new", serializers.Order),
    "ou": ("order_update", serializers.Order),
    "oc": ("order_cancel", serializers.Order),
    "pn": ("position_new", serializers.Position),
    "pu": ("position_update", serializers.Position),
    "pc": ("position_close", serializers.Position),
    "te": ("trade_execution", serializers.Trade),
    "tu": ("trade_execution_update", serializers.Trade),
    "fte": ("funding_trade_execution", serializers.FundingTrade),
    "ftu": ("funding_trade_execution_update", serializers.FundingTrade),
    "fon": ("funding_offer_new", serializers.FundingOffer),
    "fou": ("funding_offer_update", serializers.FundingOffer),
    "foc": ("funding_offer_cancel", serializers.FundingOffer),
    "fcn": ("funding_credit_new", serializers.FundingCredit),
    "fcu": ("funding_credit_update", serializers.FundingCredit),
    "fcc": ("funding_credit_close", serializers.FundingCredit),
    "fln": ("funding_loan_new", serializers.FundingLoan),
    "flu": ("funding_loan_update", serializers.FundingLoan),
    "flc": ("funding_loan_close", serializers.FundingLoan),
    "wu": ("wallet_update", serializers.Wallet),
    "bu": ("balance_update", serializers.BalanceInfo),
}

_SNAPSHOT = {
    "os": ("order_snapshot", serializers.Order),
    "ps": ("position_snapshot", serializers.Position),
    "ws": ("wallet_snapshot", serializers.Wallet),
    "fos": ("funding_offer_snapshot", serializers.FundingOffer),
    "fcs": ("funding_credit_snapshot", serializers.FundingCredit),
    "fls": ("funding_loan_snapshot", serializers.FundingLoan),
}

# Streams that are not a record. Strings and the dict carry the secret.
_NOT_A_LIST = [None, {_SECRET: 1}, _SECRET * 10, 42]

# Lists that are not a record of any of these layouts.
_SHORT = [[_SECRET, 2], [None], [_SECRET]]


def _record(serializer) -> list:
    """A well-formed record: one distinct value per required field."""
    return [index + 1 for index in range(serializer.required_length)]


def _handler():
    emitter = MagicMock()
    return AuthEventsHandler(event_emitter=emitter), emitter


def _same(left, right) -> bool:
    return type(left) is type(right) and vars(left) == vars(right)


def _only_record(caplog, level: int, event: str):
    assert len(caplog.records) == 1
    (record,) = caplog.records
    assert record.levelno == level
    message = record.getMessage()
    assert event in message
    assert _SECRET not in message
    return message


class TestWellFormedUnchanged:
    @pytest.mark.parametrize("abbr", sorted(_SINGLE))
    def test_single_record(self, abbr, caplog):
        event, serializer = _SINGLE[abbr]
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(abbr, _record(serializer))

        emitter.emit.assert_called_once()
        name, data = emitter.emit.call_args[0]
        assert name == event
        assert _same(data, serializer.parse(*_record(serializer)))
        assert caplog.records == []

    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    def test_snapshot(self, abbr, caplog):
        event, serializer = _SNAPSHOT[abbr]
        handler, emitter = _handler()
        items = [_record(serializer), _record(serializer)]

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(abbr, items)

        name, data = emitter.emit.call_args[0]
        assert name == event
        assert len(data) == 2
        assert all(_same(d, serializer.parse(*items[0])) for d in data)
        assert caplog.records == []

    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    def test_empty_snapshot_still_emitted(self, abbr):
        handler, emitter = _handler()

        handler.handle(abbr, [])

        emitter.emit.assert_called_once_with(_SNAPSHOT[abbr][0], [])

    def test_unwrapped_record_without_list_fields_on_a_snapshot_event(self):
        """Not what Bitfinex sends, but the old shape test typed it: kept.

        Only while no field is a list: an unwrapped record holding a list
        field reads as a snapshot of bad items and is dropped (see
        `TestSnapshotMalformed.test_unwrapped_record_with_a_list_field`).
        """
        handler, emitter = _handler()

        handler.handle("os", _record(serializers.Order))

        name, data = emitter.emit.call_args[0]
        assert name == "order_snapshot"
        assert isinstance(data, dataclasses.Order)

    @pytest.mark.parametrize("abbr", sorted(_SINGLE))
    def test_extra_trailing_fields_single_record(self, abbr):
        # Bitfinex appends fields to existing layouts: a longer record types
        # exactly as its required prefix did.
        event, serializer = _SINGLE[abbr]
        handler, emitter = _handler()
        longer = [*_record(serializer), "x", 7, None]

        handler.handle(abbr, longer)

        name, data = emitter.emit.call_args[0]
        assert name == event
        assert _same(data, serializer.parse(*longer))
        assert _same(data, serializer.parse(*_record(serializer)))

    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    def test_extra_trailing_fields_snapshot(self, abbr):
        event, serializer = _SNAPSHOT[abbr]
        handler, emitter = _handler()
        longer = [*_record(serializer), "x", 7, None]

        handler.handle(abbr, [longer, _record(serializer)])

        emitter.emit.assert_called_once()
        name, data = emitter.emit.call_args[0]
        assert name == event
        expected = serializer.parse(*_record(serializer))
        assert len(data) == 2
        assert all(_same(d, expected) for d in data)

    def test_margin_info_base(self):
        # Flat layout: two top-level items, six fields after flattening.
        handler, emitter = _handler()

        handler.handle("miu", ["base", [1.0, 2.0, 3.0, 4.0, 5.0]])

        name, data = emitter.emit.call_args[0]
        assert name == "base_margin_info"
        assert isinstance(data, dataclasses.BaseMarginInfo)
        assert data.margin_min == 5.0

    def test_margin_info_symbol(self):
        handler, emitter = _handler()

        handler.handle("miu", ["sym", "tBTCUSD", [1.0, 2.0, 3.0, 4.0]])

        name, data = emitter.emit.call_args[0]
        assert name == "symbol_margin_info"
        assert isinstance(data, dataclasses.SymbolMarginInfo)
        assert (data.symbol, data.sell) == ("tBTCUSD", 4.0)

    def test_funding_info(self):
        handler, emitter = _handler()

        handler.handle("fiu", ["sym", "fUSD", [0.1, 0.2, 3, 4]])

        name, data = emitter.emit.call_args[0]
        assert name == "funding_info_update"
        assert isinstance(data, dataclasses.FundingInfo)
        assert (data.symbol, data.duration_lend) == ("fUSD", 4)

    def test_unknown_margin_info_kind_ignored_quietly(self, caplog):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("miu", ["other", [1]])

        emitter.emit.assert_not_called()
        assert caplog.records == []

    def test_listener_exception_still_propagates(self):
        # The guard covers parsing only: a listener's bug is not hidden.
        handler, emitter = _handler()
        emitter.emit.side_effect = TypeError("listener bug")

        with pytest.raises(TypeError, match="listener bug"):
            handler.handle("fon", _record(serializers.FundingOffer))

        with pytest.raises(TypeError, match="listener bug"):
            handler.handle("fos", [_record(serializers.FundingOffer)])


class TestSingleRecordMalformed:
    @pytest.mark.parametrize("abbr", sorted(_SINGLE))
    @pytest.mark.parametrize("stream", [*_NOT_A_LIST, *_SHORT])
    def test_skipped_with_a_warning(self, abbr, stream, caplog):
        event, serializer = _SINGLE[abbr]
        if (
            isinstance(stream, list)
            and len(stream) >= serializer.required_length
        ):
            pytest.skip(f"{serializer.name} takes {len(stream)} fields")
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(abbr, stream)

        emitter.emit.assert_not_called()
        message = _only_record(caplog, logging.WARNING, event)
        assert serializer.name in message
        cause = "not a list" if not isinstance(stream, list) else "short"
        assert f"cause: {cause}" in message

    def test_batched_records_keep_the_good_ones(self, caplog):
        # A list of records on a non-snapshot event (the old shape test
        # accepted it): the readable ones are emitted, the rest counted.
        handler, emitter = _handler()
        good = _record(serializers.Order)

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("on", [good, [_SECRET, 2]])

        name, data = emitter.emit.call_args[0]
        assert name == "order_new"
        assert len(data) == 1
        message = _only_record(caplog, logging.WARNING, "order_new")
        assert "1 of 2" in message

    def test_batched_records_all_bad_emit_nothing(self, caplog):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("fon", [[_SECRET, 2]])

        emitter.emit.assert_not_called()
        _only_record(caplog, logging.WARNING, "funding_offer_new")

    def test_right_length_with_unparseable_fields(self, caplog, monkeypatch):
        # The narrow except is the backstop behind the shape check.
        handler, emitter = _handler()

        def _boom(*_values):
            raise TypeError("bad field")

        monkeypatch.setattr(serializers.Wallet, "parse", _boom)

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("wu", _record(serializers.Wallet))

        emitter.emit.assert_not_called()
        message = _only_record(caplog, logging.WARNING, "wallet_update")
        # The exception's class, never its message (it could quote a field).
        assert "cause: TypeError" in message
        assert "bad field" not in message


def _dropped(emitter) -> SnapshotDropped:
    """The one thing emitted: a `snapshot-dropped` with no account data."""
    emitter.emit.assert_called_once()
    name, payload = emitter.emit.call_args[0]
    assert name == "snapshot-dropped"
    assert isinstance(payload, SnapshotDropped)
    assert _SECRET not in repr(payload)
    return payload


class TestSnapshotMalformed:
    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    @pytest.mark.parametrize("stream", _NOT_A_LIST)
    def test_not_a_list_is_dropped(self, abbr, stream, caplog):
        event, _serializer = _SNAPSHOT[abbr]
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(abbr, stream)

        assert _dropped(emitter) == SnapshotDropped(
            snapshot=abbr, event=event, items=None, skipped=None
        )
        message = _only_record(caplog, logging.ERROR, event)
        assert "cause: not a list" in message

    def test_unwrapped_record_with_a_list_field(self, caplog):
        # Its fields read as snapshot items: dropped, never typed.
        handler, emitter = _handler()
        record = _record(serializers.Order)
        record[-1] = [_SECRET]

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("os", record)

        dropped = _dropped(emitter)
        assert (dropped.snapshot, dropped.items) == ("os", len(record))
        _only_record(caplog, logging.ERROR, "order_snapshot")

    def test_unwrapped_record_that_fits_but_fails_to_type(
        self, caplog, monkeypatch
    ):
        handler, emitter = _handler()

        def _boom(*_values):
            raise KeyError("bad field")

        monkeypatch.setattr(serializers.Order, "parse", _boom)

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("os", _record(serializers.Order))

        assert _dropped(emitter) == SnapshotDropped(
            snapshot="os", event="order_snapshot", items=1, skipped=1
        )
        message = _only_record(caplog, logging.ERROR, "order_snapshot")
        assert "cause: KeyError" in message

    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    @pytest.mark.parametrize(
        "bad", [*_SHORT, None, {_SECRET: 1}, _SECRET * 10, 42]
    )
    def test_one_bad_item_drops_the_whole_snapshot(self, abbr, bad, caplog):
        event, serializer = _SNAPSHOT[abbr]
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(
                abbr, [_record(serializer), bad, _record(serializer)]
            )

        assert _dropped(emitter) == SnapshotDropped(
            snapshot=abbr, event=event, items=3, skipped=1
        )
        message = _only_record(caplog, logging.ERROR, event)
        assert "1 of 3" in message
        assert serializer.name in message
        cause = "short" if isinstance(bad, list) else "not a list"
        assert f"cause: {cause}" in message

    @pytest.mark.parametrize("abbr", sorted(_SNAPSHOT))
    @pytest.mark.parametrize("stream", [[None], [[_SECRET]], [["exchange"]]])
    def test_nothing_readable_drops_the_snapshot(self, abbr, stream, caplog):
        event, _serializer = _SNAPSHOT[abbr]
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle(abbr, stream)

        assert _dropped(emitter) == SnapshotDropped(
            snapshot=abbr, event=event, items=1, skipped=1
        )
        _only_record(caplog, logging.ERROR, event)

    def test_signal_listener_exception_still_propagates(self):
        # snapshot-dropped is emitted outside the parse guard too.
        handler, emitter = _handler()
        emitter.emit.side_effect = TypeError("listener bug")

        with pytest.raises(TypeError, match="listener bug"):
            handler.handle("fcs", [[1]])

        with pytest.raises(TypeError, match="listener bug"):
            handler.handle("fls", None)


class TestFlatMalformed:
    @pytest.mark.parametrize(
        "stream",
        [
            None,
            [],
            {_SECRET: 1},
            _SECRET * 10,
            ["base"],
            ["base", None],
            ["base", [1.0, 2.0]],
            ["sym", _SECRET],
            ["sym", _SECRET, [1.0]],
        ],
    )
    def test_margin_info_skipped_with_a_warning(self, stream, caplog):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("miu", stream)

        emitter.emit.assert_not_called()
        _only_record(caplog, logging.WARNING, "margin_info")

    @pytest.mark.parametrize(
        "stream", [None, ["sym", _SECRET], ["sym", _SECRET, [1.0]], [None]]
    )
    def test_funding_info_skipped_with_a_warning(self, stream, caplog):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("fiu", stream)

        emitter.emit.assert_not_called()
        _only_record(caplog, logging.WARNING, "funding_info_update")

    def test_deep_nesting_cannot_raise(self, caplog):
        # Enough leaves to pass the count, too deep to flatten recursively.
        nested: list = [5.0]
        for _ in range(5000):
            nested = [nested]
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("miu", ["base", 1.0, 2.0, 3.0, 4.0, nested])

        emitter.emit.assert_not_called()
        message = _only_record(caplog, logging.WARNING, "base_margin_info")
        assert "cause: RecursionError" in message


def _client() -> tuple[BfxWebSocketClient, list]:
    client = BfxWebSocketClient(_HOST)
    captured: list = []

    def _capture(event: str, *args) -> None:
        captured.append((event, *args))

    for event in (
        "order_new",
        "order_snapshot",
        "funding_offer_new",
        "funding_offer_snapshot",
        "funding_credit_snapshot",
        "wallet_snapshot",
        "base_margin_info",
        "balance_update",
        # Accepted by the client's event-name check, like any other event.
        "snapshot-dropped",
    ):
        client.on(event, partial(_capture, event))

    return client, captured


class TestReceiveLoop:
    """Through the real `start()` loop, on the account channel (chanId 0)."""

    # The frames a review probed, each of which used to end `start()`.
    _PROBED = [
        ["on", [1, 2, 3]],
        ["fon", [None]],
        ["ws", [["exchange"]]],
        ["os", None],
        ["miu", None],
        ["fcs", [_record(serializers.FundingCredit), [1]]],
    ]

    @pytest.mark.parametrize("frame", _PROBED, ids=lambda f: f[0])
    async def test_loop_survives_a_malformed_frame(self, connect_each, frame):
        connect_each(
            lambda: FakeWebSocket(
                incoming=[
                    json.dumps([0, *frame]),
                    # A frame after the bad one: the loop must still be live.
                    json.dumps([0, "bu", [1.5, 2.5]]),
                ]
            )
        )
        client, captured = _client()

        await client.start()

        if frame[0] in _SNAPSHOT:
            assert [e[0] for e in captured] == [
                "snapshot-dropped",
                "balance_update",
            ]
            dropped = captured[0][1]
            assert isinstance(dropped, SnapshotDropped)
            assert (dropped.snapshot, dropped.event) == (
                frame[0],
                _SNAPSHOT[frame[0]][0],
            )
        else:
            assert [e[0] for e in captured] == ["balance_update"]

    async def test_loop_survives_all_of_them_in_a_row(self, connect_each):
        connect_each(
            lambda: FakeWebSocket(
                incoming=[
                    *(json.dumps([0, *frame]) for frame in self._PROBED),
                    json.dumps(
                        [0, "fos", [_record(serializers.FundingOffer)] * 2]
                    ),
                    json.dumps([0, "miu", ["base", [1.0, 2.0, 3.0, 4.0, 5.0]]]),
                    json.dumps([0, "bu", [1.5, 2.5]]),
                ]
            )
        )
        client, captured = _client()

        await client.start()

        # ws, os and fcs were dropped: one signal each, in frame order.
        assert [e[0] for e in captured] == [
            "snapshot-dropped",
            "snapshot-dropped",
            "snapshot-dropped",
            "funding_offer_snapshot",
            "base_margin_info",
            "balance_update",
        ]
        assert [e[1].snapshot for e in captured[:3]] == ["ws", "os", "fcs"]
        assert captured[2][1] == SnapshotDropped(
            snapshot="fcs",
            event="funding_credit_snapshot",
            items=2,
            skipped=1,
        )
        offers = captured[3][1]
        assert len(offers) == 2
        assert all(isinstance(o, dataclasses.FundingOffer) for o in offers)
