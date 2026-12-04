"""G41: a notification whose DATA is null, empty or malformed.

Bitfinex answers a refused write with a notification whose DATA can be null
(a `fon-req` ERROR is the documented case). Typing that DATA used to raise
TypeError/AssertionError out of the handler, past the receive loop's except,
and end `start()`: one refused offer killed the authenticated socket. The
notification now reaches its listener with `data=None` and the loop goes on.
"""

import json
import logging
from functools import partial
from unittest.mock import MagicMock

import pytest

from bfxapi.types import dataclasses, serializers
from bfxapi.types.notification import Notification
from bfxapi.websocket._client.bfx_websocket_client import BfxWebSocketClient
from bfxapi.websocket._handlers import AuthEventsHandler

from .conftest import FakeWebSocket

_HOST = "wss://example.invalid/ws/2"
_LOGGER_NAME = "bfxapi.websocket._handlers.auth_events_handler"

_ORDER = [
    1001,
    0,
    123,
    "tBTCUSD",
    1000000,
    1000001,
    0.5,
    1.0,
    "EXCHANGE LIMIT",
    "LIMIT",
    0,
    None,
    0,
    "ACTIVE",
    None,
    None,
    50000.0,
    50000.0,
    0,
    0,
    None,
    None,
    None,
    0,
    0,
    0,
    None,
    None,
    "API>2",
    None,
    None,
    {},
]

_OFFER = [
    2001,
    "fUSD",
    1000000,
    1000001,
    1000.0,
    1000.0,
    "LIMIT",
    None,
    None,
    0,
    "ACTIVE",
    None,
    None,
    None,
    0.0001,
    30,
    0,
    0,
    None,
    0,
    None,
]

_KINDS = ["on-req", "ou-req", "oc-req", "fon-req", "foc-req"]

# DATA with nothing to type: emitted with data=None, no warning.
_EMPTY = [None, [], [None]]

# DATA that is there but does not fit the layout: emitted with data=None,
# and a warning says so.
# A 40-char string is longer than either layout: it used to be split into
# characters and typed as a garbage Order/FundingOffer.
_SHORT = [[1, 2, 3], [[1, 2, 3]], "oops", 42, {"a": 1}, "x" * 40]

# A refusal: empty DATA is expected, malformed DATA warns.
_REFUSED = ["ERROR", "FAILURE"]

# The write went through but its DATA cannot be read: always an ERROR log.
_SUCCEEDED = ["SUCCESS", "success"]


def _frame(kind: str, data, status: str = "ERROR", text: str = "refused"):
    return [1700000000000, kind, None, None, data, None, status, text]


def _only_record(caplog, level: int, event: str):
    assert len(caplog.records) == 1
    (record,) = caplog.records
    assert record.levelno == level
    assert event in record.getMessage()
    return record


def _handler():
    emitter = MagicMock()
    return AuthEventsHandler(event_emitter=emitter), emitter


def _emitted(emitter) -> tuple[str, Notification]:
    assert emitter.emit.call_count == 1
    event, notification = emitter.emit.call_args[0]
    return event, notification


class TestHandler:
    @pytest.mark.parametrize("kind", _KINDS)
    @pytest.mark.parametrize("data", _EMPTY)
    @pytest.mark.parametrize("status", _REFUSED)
    def test_refusal_with_empty_data_emits_quietly(
        self, kind, data, status, caplog
    ):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", _frame(kind, data, status))

        event, notification = _emitted(emitter)
        assert event == f"{kind}-notification"
        assert notification.data is None
        assert (
            notification.mts,
            notification.type,
            notification.status,
            notification.text,
        ) == (1700000000000, kind, status, "refused")
        assert caplog.records == []

    @pytest.mark.parametrize("kind", _KINDS)
    @pytest.mark.parametrize("data", _SHORT)
    @pytest.mark.parametrize("status", _REFUSED)
    def test_refusal_with_malformed_data_emits_and_warns(
        self, kind, data, status, caplog
    ):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", _frame(kind, data, status))

        event, notification = _emitted(emitter)
        assert event == f"{kind}-notification"
        assert notification.data is None
        assert notification.status == status
        _only_record(caplog, logging.WARNING, f"{kind}-notification")

    @pytest.mark.parametrize("kind", _KINDS)
    @pytest.mark.parametrize("data", [*_EMPTY, *_SHORT])
    @pytest.mark.parametrize("status", _SUCCEEDED)
    def test_success_with_unreadable_data_logs_an_error(
        self, kind, data, status, caplog
    ):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", _frame(kind, data, status, "Submitted"))

        event, notification = _emitted(emitter)
        assert event == f"{kind}-notification"
        assert notification.data is None
        assert (notification.status, notification.text) == (
            status,
            "Submitted",
        )
        record = _only_record(caplog, logging.ERROR, f"{kind}-notification")
        message = record.getMessage()
        assert "SUCCESS with unreadable DATA" in message
        assert ("offer" if kind.startswith("f") else "order") in message
        # Event name and status only: never the payload.
        assert repr(data) not in message or data is None

    def test_a_parse_failure_past_the_shape_check_is_still_contained(
        self, monkeypatch, caplog
    ):
        """The narrow except is a backstop: a list of the right length whose
        fields still fail to parse is handled like any other bad DATA."""

        def _boom(*_args):
            raise KeyError("field")

        monkeypatch.setattr(serializers.Order, "parse", _boom)
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", _frame("on-req", [_ORDER]))

        _, notification = _emitted(emitter)
        assert notification.data is None
        _only_record(caplog, logging.WARNING, "on-req-notification")

    @pytest.mark.parametrize(
        "stream",
        [
            [1700000000000, "fon-req"],
            [1700000000000, "on-req", None, None],
            [],
            None,
            "n",
        ],
    )
    def test_unparseable_frame_is_logged_and_skipped(self, stream, caplog):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", stream)

        emitter.emit.assert_not_called()
        assert len(caplog.records) == 1
        assert "unparseable notification frame" in caplog.records[0].message

    def test_unparseable_typed_frame_names_its_event(self, caplog):
        handler, _ = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", [1700000000000, "fon-req", None])

        assert "fon-req-notification" in caplog.records[0].message

    @pytest.mark.parametrize(
        "kind, data, expected",
        [
            ("on-req", [_ORDER], dataclasses.Order),
            ("on-req", _ORDER, dataclasses.Order),
            ("fon-req", [_OFFER], dataclasses.FundingOffer),
            ("foc-req", _OFFER, dataclasses.FundingOffer),
        ],
    )
    def test_well_formed_data_is_typed_as_before(
        self, kind, data, expected, caplog
    ):
        handler, emitter = _handler()

        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            handler.handle("n", _frame(kind, data, "SUCCESS", "Submitted"))

        event, notification = _emitted(emitter)
        assert event == f"{kind}-notification"
        assert isinstance(notification.data, expected)
        fields = data[0] if isinstance(data[0], list) else data
        assert notification.data.id == fields[0]
        assert notification.status == "SUCCESS"
        assert caplog.records == []

    @pytest.mark.parametrize("data", [None, [], "free text", [1, 2]])
    def test_untyped_notification_passes_data_through(self, data):
        handler, emitter = _handler()

        handler.handle("n", _frame("info", data, "SUCCESS", "ok"))

        event, notification = _emitted(emitter)
        assert event == "notification"
        assert notification.data == data

    def test_a_listener_error_is_not_taken_for_malformed_data(self):
        """Only parsing is guarded: a listener's TypeError still surfaces
        and the notification is not emitted a second time."""
        emitter = MagicMock()
        emitter.emit.side_effect = TypeError("listener bug")
        handler = AuthEventsHandler(event_emitter=emitter)

        with pytest.raises(TypeError, match="listener bug"):
            handler.handle("n", _frame("on-req", [_ORDER], "SUCCESS", "ok"))

        assert emitter.emit.call_count == 1


def _client() -> tuple[BfxWebSocketClient, list]:
    client = BfxWebSocketClient(_HOST)
    captured: list = []

    def _capture(event: str, *args) -> None:
        captured.append((event, *args))

    for event in (*(f"{kind}-notification" for kind in _KINDS), "notification"):
        client.on(event, partial(_capture, event))
    client.on("balance_update", partial(_capture, "balance_update"))

    return client, captured


class TestReceiveLoop:
    """Through the real `start()` loop, on the account channel (chanId 0)."""

    @pytest.mark.parametrize("kind", ["on-req", "fon-req"])
    @pytest.mark.parametrize("data", [*_EMPTY, *_SHORT])
    @pytest.mark.parametrize("status", ["ERROR", "SUCCESS"])
    async def test_loop_survives_and_the_event_fires(
        self, connect_each, kind, data, status
    ):
        connect_each(
            lambda: FakeWebSocket(
                incoming=[
                    json.dumps([0, "n", _frame(kind, data, status)]),
                    # A frame after the bad one: the loop must still be live.
                    json.dumps([0, "bu", [1.5, 2.5]]),
                ]
            )
        )
        client, captured = _client()

        await client.start()

        notifications = [e for e in captured if e[0] == f"{kind}-notification"]
        assert len(notifications) == 1
        assert notifications[0][1].data is None
        assert (notifications[0][1].status, notifications[0][1].text) == (
            status,
            "refused",
        )
        assert [e[0] for e in captured][-1] == "balance_update"

    async def test_loop_survives_an_unparseable_frame(self, connect_each):
        connect_each(
            lambda: FakeWebSocket(
                incoming=[
                    json.dumps([0, "n", [1700000000000, "fon-req"]]),
                    json.dumps([0, "bu", [1.5, 2.5]]),
                ]
            )
        )
        client, captured = _client()

        await client.start()

        assert [e[0] for e in captured] == ["balance_update"]

    async def test_well_formed_notification_through_the_loop(
        self, connect_each
    ):
        connect_each(
            lambda: FakeWebSocket(
                incoming=[
                    json.dumps(
                        [
                            0,
                            "n",
                            _frame("fon-req", [_OFFER], "SUCCESS", "ok"),
                        ]
                    )
                ]
            )
        )
        client, captured = _client()

        await client.start()

        (event,) = captured
        assert event[0] == "fon-req-notification"
        assert isinstance(event[1].data, dataclasses.FundingOffer)
        assert event[1].data.symbol == "fUSD"
