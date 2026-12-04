"""G29: managed order books verified against Bitfinex's checksums.

The fixtures are real public frames (captured 2026-12-04, no keys; see
docs/evidence/ws-book-checksum-2026-12-04.json), kept as wire text so the
numbers are exactly the tokens Bitfinex hashed.
"""

import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pyee import EventEmitter

from bfxapi import Client
from bfxapi._utils.financial_json import (
    FinancialTokenDecimal,
    financial_decode_options,
)
from bfxapi._utils.json_decoder import JSONDecoder
from bfxapi.websocket import ChecksumMismatch, ManagedOrderBook
from bfxapi.websocket._client.bfx_websocket_bucket import BfxWebSocketBucket
from bfxapi.websocket._event_emitter import BfxEventEmitter
from bfxapi.websocket._handlers.public_channels_handler import (
    PublicChannelsHandler,
)
from bfxapi.websocket.order_book import wire_number

from .conftest import FakeWebSocket

_FIXTURES = Path(__file__).parent / "fixtures" / "ws_book_checksum_2026-12-04"

# Funding fixtures are kept as evidence only: funding books are not managed.
_TRADING = sorted(_FIXTURES.glob("t*.ndjson"))

_FUNDING = sorted(_FIXTURES.glob("f*.ndjson"))

_HOST = "wss://example.invalid/ws/2"


def _frames(path: Path, lossless: bool) -> tuple[dict[str, Any], list[Any]]:
    options = financial_decode_options(lossless)
    lines = path.read_text().splitlines()
    subscribed = json.loads(lines[0], cls=JSONDecoder)
    frames = [
        json.loads(line, cls=JSONDecoder, **options) for line in lines[1:]
    ]
    return subscribed, frames


def _subscription(subscribed: dict[str, Any]) -> dict[str, Any]:
    return {
        "channel": "book",
        "sub_id": subscribed["sub_id"],
        "symbol": subscribed["symbol"],
        "prec": subscribed["prec"],
        "freq": subscribed["freq"],
        "len": subscribed["len"],
    }


def test_fixtures_cover_trading_and_raw():
    names = {path.name for path in _TRADING}
    assert {
        "tBTCUSD_P0.ndjson",
        "tBTCUSD_P2.ndjson",
        "tBTCUSD_R0.ndjson",
        "tPEPE_USD_P0.ndjson",
    } <= names


class TestRealFrames:
    @pytest.mark.parametrize("lossless", [False, True], ids=["float", "token"])
    @pytest.mark.parametrize("path", _TRADING, ids=lambda p: p.stem)
    def test_every_checksum_matches(self, path, lossless):
        subscribed, frames = _frames(path, lossless)
        book = ManagedOrderBook(subscribed["symbol"], subscribed["prec"])
        checked = 0

        for frame in frames:
            payload = frame[1]
            if payload == "cs":
                assert book.verify(frame[2]) is None, path.name
                assert book.checksum() == frame[2]
                checked += 1
            elif payload and isinstance(payload[0], list):
                book.snapshot(payload)
            else:
                book.update(payload)

        assert checked >= 1

    @pytest.mark.parametrize("decimal_mode", [None, True])
    @pytest.mark.parametrize("path", _TRADING, ids=lambda p: p.stem)
    def test_handler_raises_no_mismatch(self, path, decimal_mode):
        subscribed, frames = _frames(path, lossless=False)
        emitter = MagicMock()
        handler = PublicChannelsHandler(
            emitter, decimal_mode=decimal_mode, manage_order_books=True
        )
        subscription = _subscription(subscribed)

        for frame in frames:
            handler.handle(subscription, frame[1:])

        events = [c.args[0] for c in emitter.emit.call_args_list]
        assert "checksum-mismatch" not in events
        assert "checksum" in events
        assert handler.order_book(subscription["sub_id"]) is not None

    @pytest.mark.parametrize("lossless", [False, True], ids=["float", "token"])
    async def test_bucket_replays_wire_text(self, connect, lossless):
        path = _FIXTURES / "tPEPE_USD_P0.ndjson"
        lines = path.read_text().splitlines()
        emitter = EventEmitter()
        mismatches: list = []
        checksums: list = []
        emitter.on("checksum-mismatch", lambda *a: mismatches.append(a))
        emitter.on("checksum", lambda *a: checksums.append(a))
        bucket = BfxWebSocketBucket(
            _HOST,
            emitter,
            lossless_financial_decode=lossless,
            manage_order_books=True,
        )
        websocket = connect(FakeWebSocket(incoming=lines))

        await bucket.start()

        assert checksums and not mismatches
        sub_id = json.loads(lines[0])["subId"]
        book = bucket.order_book(sub_id)
        assert book is not None and len(book) > 0
        # Opting in sends nothing new: the conf flag was already requested.
        assert websocket.events == [{"event": "conf", "flags": 131072}]


class TestWireNumber:
    @pytest.mark.parametrize(
        ("value", "text"),
        [
            (1e-8, "1e-8"),
            (1.643835616438356e-8, "1.643835616438356e-8"),
            (1e-7, "1e-7"),
            (1.5e-7, "1.5e-7"),
            (0.000001, "0.000001"),
            (0.00001, "0.00001"),
            (0.00000327, "0.00000327"),
            (0.00007000000000000001, "0.00007000000000000001"),
            (0.1 + 0.2, "0.30000000000000004"),
            (123.0, "123"),
            (-500.0, "-500"),
            (-0.5, "-0.5"),
            (-2.19e-8, "-2.19e-8"),
            (1760711561.6837175, "1760711561.6837175"),
            (1e16, "10000000000000000"),
            (123456789012345680000.0, "123456789012345680000"),
            (1e21, "1e+21"),
            (1.5e22, "1.5e+22"),
            (0.0, "0"),
            (-0.0, "0"),
            (51271, "51271"),
            (-1, "-1"),
            ("0.10", "0.10"),
        ],
    )
    def test_matches_bitfinex_text(self, value, text):
        assert wire_number(value) == text

    def test_lossless_token_is_kept(self):
        assert wire_number(FinancialTokenDecimal("1.10")) == "1.10"
        assert wire_number(FinancialTokenDecimal("1e-8")) == "1e-8"

    def test_decimal_mode_value_is_written_as_the_float_was(self):
        # decimal_mode builds Decimal(str(float)): "1e-08" -> Decimal("1E-8").
        assert wire_number(Decimal(str(1e-8))) == "1e-8"
        assert wire_number(Decimal(str(-500.0))) == "-500"

    @pytest.mark.parametrize("value", [True, None, object()])
    def test_rejects_non_numbers(self, value):
        with pytest.raises(TypeError):
            wire_number(value)

    @pytest.mark.parametrize("value", [float("nan"), float("inf")])
    def test_rejects_non_finite(self, value):
        with pytest.raises(ValueError):
            wire_number(value)


class TestBookMaintenance:
    def test_trading_levels_insert_replace_delete(self):
        book = ManagedOrderBook("tBTCUSD")
        book.snapshot([[100, 1, 2.0], [99, 2, 1.0], [101, 1, -1.5]])

        book.update([99, 3, 4.0])
        book.update([100, 0, 1])
        book.update([102, 1, -0.5])
        book.update([98, 0, 1])  # unknown level: ignored

        assert book.bids() == [[99, 3, 4.0]]
        assert book.asks() == [[101, 1, -1.5], [102, 1, -0.5]]
        book.update([101, 0, -1])
        assert book.asks() == [[102, 1, -0.5]]

    def test_level_moving_side_is_replaced(self):
        book = ManagedOrderBook("tBTCUSD", "P1")
        book.snapshot([[100, 1, 2.0]])

        book.update([100, 1, -2.0])

        assert book.bids() == [] and book.asks() == [[100, 1, -2.0]]

    def test_raw_trading_orders_delete_on_price_zero(self):
        book = ManagedOrderBook("tBTCUSD", "R0")
        book.snapshot([[11, 100, 1.0], [10, 100, 2.0], [12, 101, -1.0]])

        assert [e[0] for e in book.bids()] == [10, 11]  # same price: by id

        book.update([10, 0, 1])

        assert book.bids() == [[11, 100, 1.0]]

    def test_string_tokens_sort_numerically_and_hash_verbatim(self):
        import zlib

        book = ManagedOrderBook("tBTCUSD")
        book.snapshot(
            [
                ["9.5", "1", "2.50"],
                ["10", "1", "1"],
                ["1e-8", "1", "3"],
                ["11", "2", "-1.0"],
                ["100", "1", "-2"],
            ]
        )
        book.update(["10.0", "0", "1"])  # same level as "10": deleted

        assert [e[0] for e in book.bids()] == ["9.5", "1e-8"]
        assert [e[0] for e in book.asks()] == ["11", "100"]
        crc = zlib.crc32(b"9.5:2.50:11:-1.0:1e-8:3:100:-2")
        assert book.checksum() == (crc - (1 << 32) if crc >= 1 << 31 else crc)

    def test_raw_string_tokens(self):
        book = ManagedOrderBook("tBTCUSD", "R0")
        book.snapshot(
            [["11", "100", "1"], ["10", "100", "2"], ["9", "99", "1"]]
        )
        book.update(["9", "0", "1"])

        assert [e[0] for e in book.bids()] == ["10", "11"]

    def test_checksum_is_the_crc_of_the_interleaved_text(self):
        import zlib

        book = ManagedOrderBook("tBTCUSD")
        book.snapshot([[1e-8, 1, 5.0], [2.5e-8, 2, -1e-7], [0.5e-8, 1, 3.0]])
        text = "1e-8:5:2.5e-8:-1e-7:5e-9:3"
        crc = zlib.crc32(text.encode())
        expected = crc - (1 << 32) if crc >= 1 << 31 else crc

        assert book.checksum() == expected
        assert book.verify(expected) is None
        assert book.verify(expected & 0xFFFFFFFF) is None  # unsigned form

    def test_only_the_top_25_count(self):
        book = ManagedOrderBook("tBTCUSD")
        book.snapshot([[float(100 - i), 1, 1.0] for i in range(30)])
        before = book.checksum()

        book.update([70.0, 1, 1.0])  # 31st bid: outside the top 25

        assert book.checksum() == before

    def test_mismatch_carries_symbol_expected_computed(self):
        book = ManagedOrderBook("tBTCUSD")
        book.snapshot([[100, 1, 1.0]])

        mismatch = book.verify(12345)

        assert mismatch == ChecksumMismatch("tBTCUSD", 12345, book.checksum())

    def test_copy_is_independent(self):
        book = ManagedOrderBook("tBTCUSD")
        book.snapshot([[100, 1, 1.0]])
        clone = book.copy()
        clone.update([100, 0, 1])

        assert len(book) == 1 and len(clone) == 0
        book.clear()
        assert len(book) == 0

    @pytest.mark.parametrize(
        ("symbol", "prec"),
        [
            ("fUSD", "P0"),
            ("fUSD", "P4"),
            ("fUSD", "R0"),
            ("BTCUSD", "P0"),
            ("tBTCUSD", "P9"),
        ],
    )
    def test_unsupported_books_are_refused(self, symbol, prec):
        with pytest.raises(ValueError):
            ManagedOrderBook(symbol, prec)


def _book(symbol="tBTCUSD", prec="P0", sub_id="abc") -> dict[str, Any]:
    return {
        "channel": "book",
        "sub_id": sub_id,
        "symbol": symbol,
        "prec": prec,
        "freq": "F0",
        "len": "25",
    }


class TestHandler:
    def test_mismatch_emits_event_then_checksum(self):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)
        subscription = _book()
        handler.handle(subscription, [[[100.0, 1, 1.0], [101.0, 1, -1.0]]])
        good = ManagedOrderBook("tBTCUSD")
        good.snapshot([[100.0, 1, 1.0], [101.0, 1, -1.0]])

        handler.handle(subscription, ["cs", good.checksum()])
        handler.handle(subscription, [[100.0, 0, 1]])  # book changed...
        handler.handle(subscription, ["cs", good.checksum()])  # ...cs did not

        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert names.count("checksum-mismatch") == 1
        call = next(
            c
            for c in emitter.emit.call_args_list
            if c.args[0] == "checksum-mismatch"
        )
        assert call.args[1] is subscription
        assert call.args[2] == ChecksumMismatch(
            "tBTCUSD", good.checksum(), handler.order_book("abc").checksum()
        )
        # The existing event is still delivered for every cs frame.
        assert names.count("checksum") == 2

    def test_a_snapshot_resyncs_the_book(self):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)
        handler.handle(_book(), [[[100.0, 1, 1.0]]])
        handler.handle(_book(), [[[200.0, 1, 1.0]]])

        assert handler.order_book("abc").bids() == [[200.0, 1, 1.0]]

    def test_cs_before_any_snapshot_is_not_judged(self):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)
        handler.handle(_book(), [[100.0, 1, 1.0]])  # update, no book yet
        handler.handle(_book(), ["cs", 1])

        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert "checksum-mismatch" not in names
        assert handler.order_book("abc") is None

    def test_forget(self):
        handler = PublicChannelsHandler(MagicMock(), manage_order_books=True)
        handler.handle(_book(sub_id="a"), [[[100.0, 1, 1.0]]])
        handler.handle(_book(sub_id="b"), [[[100.0, 1, 1.0]]])

        handler.forget_order_books(["a"])
        assert handler.order_book("a") is None
        assert handler.order_book("b") is not None

        handler.forget_order_books()
        assert handler.order_book("b") is None

    @pytest.mark.parametrize("prec", ["P0", "P4", "R0"])
    def test_funding_book_is_left_unmanaged_with_one_warning(
        self, caplog, prec
    ):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)
        subscription = _book("fUSD", prec)

        def warnings() -> int:
            return len(
                [r for r in caplog.records if "not managed" in r.message]
            )

        with caplog.at_level(logging.WARNING):
            handler.handle(subscription, [[[0.0001, 2, 1, 10.0]]])
            handler.handle(subscription, [[[0.0001, 2, 1, 10.0]]])
            handler.handle(subscription, [[0.0001, 2, 1, 20.0]])
            handler.handle(subscription, ["cs", 1])
            assert warnings() == 1

            # Unsubscribed, then subscribed again: warned again.
            handler.forget_order_books(["abc"])
            handler.handle(subscription, [[[0.0001, 2, 1, 10.0]]])
            assert warnings() == 2

        assert handler.order_book("abc") is None
        assert any("does not document" in r.message for r in caplog.records)
        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert "checksum-mismatch" not in names
        assert names.count("checksum") == 1

    @pytest.mark.parametrize("path", _FUNDING, ids=lambda p: p.stem)
    def test_funding_fixtures_emit_no_mismatch(self, path):
        subscribed, frames = _frames(path, lossless=False)
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)

        for frame in frames:
            handler.handle(_subscription(subscribed), frame[1:])

        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert "checksum-mismatch" not in names

    def test_a_failing_book_never_breaks_the_frame_events(
        self, caplog, monkeypatch
    ):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter, manage_order_books=True)
        subscription = _book()
        handler.handle(subscription, [[[100.0, 1, 1.0]]])

        def broken(self, entry):
            raise RuntimeError("boom")

        monkeypatch.setattr(ManagedOrderBook, "update", broken)

        with caplog.at_level(logging.ERROR):
            handler.handle(subscription, [[101.0, 1, -1.0]])

        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert names == [
            "t_book_snapshot",
            "checksum-mismatch",
            "t_book_update",
        ]
        mismatch = emitter.emit.call_args_list[1].args[2]
        assert mismatch == ChecksumMismatch(
            "tBTCUSD", None, None, reason="book-error"
        )
        assert handler.order_book("abc") is None  # dropped, never verified
        assert any(r.exc_info for r in caplog.records)

        handler.handle(subscription, ["cs", 1])  # no book: not judged
        assert [c.args[0] for c in emitter.emit.call_args_list][-1] == (
            "checksum"
        )

        monkeypatch.undo()
        handler.handle(subscription, [[[100.0, 1, 1.0]]])  # next snapshot
        assert handler.order_book("abc") is not None

    async def test_a_failing_book_keeps_the_socket_up(
        self, connect, monkeypatch
    ):
        lines = (_FIXTURES / "tPEPE_USD_P0.ndjson").read_text().splitlines()
        emitter = EventEmitter()
        seen: list = []
        for event in ("checksum", "checksum-mismatch", "t_book_update"):
            emitter.on(event, lambda *a, e=event: seen.append(e))

        def broken(self, entry):
            raise RuntimeError("boom")

        monkeypatch.setattr(ManagedOrderBook, "update", broken)
        bucket = BfxWebSocketBucket(_HOST, emitter, manage_order_books=True)
        connect(FakeWebSocket(incoming=lines))

        await bucket.start()  # returns normally: every frame was consumed

        assert seen.count("checksum") == 3
        assert "t_book_update" in seen and "checksum-mismatch" in seen

    def test_mismatch_is_logged(self, caplog):
        handler = PublicChannelsHandler(MagicMock(), manage_order_books=True)
        handler.handle(_book(), [[[100.0, 1, 1.0]]])

        with caplog.at_level(logging.WARNING):
            handler.handle(_book(), ["cs", 1])

        assert any("checksum mismatch" in r.message for r in caplog.records)


class TestDefaultOff:
    def test_handler_keeps_no_book_and_emits_nothing_new(self):
        emitter = MagicMock()
        handler = PublicChannelsHandler(emitter)
        handler.handle(_book(), [[[100.0, 1, 1.0]]])
        handler.handle(_book(), [[100.0, 0, 1]])
        handler.handle(_book(), ["cs", 1])

        names = [c.args[0] for c in emitter.emit.call_args_list]
        assert names == ["t_book_snapshot", "t_book_update", "checksum"]
        assert handler.order_book("abc") is None

    async def test_bucket_sends_the_same_frames(self, connect):
        path = _FIXTURES / "tPEPE_USD_P0.ndjson"
        lines = path.read_text().splitlines()
        emitter = EventEmitter()
        mismatches: list = []
        emitter.on("checksum-mismatch", lambda *a: mismatches.append(a))
        bucket = BfxWebSocketBucket(_HOST, emitter)
        websocket = connect(FakeWebSocket(incoming=lines))

        await bucket.start()

        assert websocket.events == [{"event": "conf", "flags": 131072}]
        assert not mismatches
        assert bucket.order_book(json.loads(lines[0])["subId"]) is None

    def test_client_default(self):
        client = Client()
        assert client.wss._BfxWebSocketClient__manage_order_books is False
        assert client.wss.get_order_book("nope") is None
        on = Client(manage_order_books=True)
        assert on.wss._BfxWebSocketClient__manage_order_books is True

    def test_client_reads_the_book_from_its_bucket(self):
        client = Client(manage_order_books=True)
        book = ManagedOrderBook("tBTCUSD")
        bucket = MagicMock()
        bucket.has.side_effect = lambda sub_id: sub_id == "abc"
        bucket.order_book.return_value = book
        client.wss._BfxWebSocketClient__buckets = {bucket: None}

        assert client.wss.get_order_book("abc") is book
        assert client.wss.get_order_book("other") is None


def test_event_is_registrable():
    emitter = BfxEventEmitter()

    @emitter.on("checksum-mismatch")
    def _listener(subscription, mismatch): ...

    assert emitter.listeners("checksum-mismatch") == [_listener]


class TestBucketLifecycle:
    async def test_unsubscribe_and_reconnect_drop_the_books(self, connect):
        path = _FIXTURES / "tPEPE_USD_P0.ndjson"
        lines = path.read_text().splitlines()
        sub_id = json.loads(lines[0])["subId"]
        bucket = BfxWebSocketBucket(
            _HOST, EventEmitter(), manage_order_books=True
        )
        connect(FakeWebSocket(incoming=lines))
        await bucket.start()
        assert bucket.order_book(sub_id) is not None

        # A reconnection with no snapshot yet: the book belonged to the
        # socket that has gone, so there is none rather than a stale one.
        connect(FakeWebSocket(incoming=[]))
        await bucket.start()
        assert bucket.order_book(sub_id) is None

        websocket = connect(FakeWebSocket(incoming=lines))
        await bucket.start()
        assert bucket.order_book(sub_id) is not None

        bucket._websocket = websocket
        await bucket.unsubscribe(sub_id)
        assert bucket.order_book(sub_id) is None
