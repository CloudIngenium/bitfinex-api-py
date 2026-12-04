"""Opt-in ``conf`` flags beyond the checksum (G63).

The default payload is the checksum alone, as before; TIMESTAMP and SEQ_ALL
are OR-ed in, and the flags the client cannot parse are refused.
"""

from unittest.mock import MagicMock

import pytest

from bfxapi import Client
from bfxapi.websocket import BfxWebSocketClient, WsConfFlag
from bfxapi.websocket._handlers.public_channels_handler import (
    PublicChannelsHandler,
)

from .conftest import FakeWebSocket
from .test_websocket_bucket import make_bucket, subscribed_frame

_CHECKSUM = 131072
_TICKER = [0.1, 1.0, 0.2, 2.0, 0.01, 0.1, 0.15, 100.0, 0.3, 0.05]


def test_flag_values_follow_the_docs():
    assert WsConfFlag.TIMESTAMP == 32768
    assert WsConfFlag.SEQ_ALL == 65536
    assert WsConfFlag.OB_CHECKSUM == 131072
    assert WsConfFlag.BULK_UPDATES == 536870912


class TestConfPayload:
    async def test_default_payload_is_the_checksum_alone(self, connect):
        bucket, _, _ = make_bucket()
        websocket = connect(FakeWebSocket())

        await bucket.start()

        assert websocket.events == [{"event": "conf", "flags": _CHECKSUM}]

    @pytest.mark.parametrize(
        ("conf_flags", "expected"),
        [
            (WsConfFlag.TIMESTAMP, _CHECKSUM | 32768),
            (65536, _CHECKSUM | 65536),
            ([WsConfFlag.TIMESTAMP, WsConfFlag.SEQ_ALL], _CHECKSUM | 98304),
            ((WsConfFlag.OB_CHECKSUM, WsConfFlag.SEQ_ALL), _CHECKSUM | 65536),
            ([], _CHECKSUM),
            (None, _CHECKSUM),
        ],
    )
    async def test_extra_flags_are_ored_with_the_checksum(
        self, connect, conf_flags, expected
    ):
        bucket, _, _ = make_bucket(conf_flags=conf_flags)
        websocket = connect(FakeWebSocket())

        await bucket.start()

        assert websocket.events == [{"event": "conf", "flags": expected}]

    async def test_flags_are_re_sent_on_every_reconnection(self, connect):
        bucket, _, _ = make_bucket(conf_flags=WsConfFlag.SEQ_ALL)
        first = connect(FakeWebSocket())
        await bucket.start()

        second = connect(FakeWebSocket())
        await bucket.start()

        want = [{"event": "conf", "flags": _CHECKSUM | 65536}]
        assert first.events == want
        assert second.events == want


class TestRefusedFlags:
    @pytest.mark.parametrize(
        "flag",
        [
            WsConfFlag.BULK_UPDATES,
            WsConfFlag.DEC_S,
            WsConfFlag.TIME_S,
            1 << 20,
            [WsConfFlag.TIMESTAMP, WsConfFlag.BULK_UPDATES],
            -1,
        ],
    )
    def test_unparseable_flags_raise_value_error(self, flag):
        with pytest.raises(ValueError, match="conf_flags"):
            BfxWebSocketClient("wss://example.invalid/ws/2", conf_flags=flag)

    def test_non_int_entries_raise_type_error(self):
        with pytest.raises(TypeError):
            BfxWebSocketClient("wss://example.invalid/ws/2", conf_flags=["x"])

    def test_client_passes_the_option_through_and_validates(self):
        with pytest.raises(ValueError, match="BULK_UPDATES"):
            Client(conf_flags=WsConfFlag.BULK_UPDATES)

        Client(conf_flags=WsConfFlag.TIMESTAMP)


class TestExtraElementsAreIgnored:
    """TIMESTAMP and SEQ_ALL append elements after the data."""

    def setup_method(self):
        self.ee = MagicMock()
        self.handler = PublicChannelsHandler(event_emitter=self.ee)

    def test_ticker_with_timestamp_and_sequence(self):
        sub = {"channel": "ticker", "sub_id": "a", "symbol": "tBTCUSD"}

        self.handler.handle(sub, [_TICKER, 1700000000000, 7])

        name, _, value = self.ee.emit.call_args[0]
        assert name == "t_ticker_update"
        assert value.bid == 0.1

    def test_trade_execution_with_sequence(self):
        sub = {"channel": "trades", "sub_id": "a", "symbol": "tBTCUSD"}

        self.handler.handle(
            sub, ["te", [1, 1700000000000, 0.5, 100.0], 8, 1700000000001]
        )

        assert self.ee.emit.call_args[0][0] == "t_trade_execution"

    def test_book_checksum_with_sequence(self):
        sub = {
            "channel": "book",
            "sub_id": "a",
            "symbol": "tBTCUSD",
            "prec": "P0",
        }

        self.handler.handle(sub, ["cs", 12345, 9, 1700000000000])

        assert self.ee.emit.call_args[0][0] == "checksum"
        assert self.ee.emit.call_args[0][2] == 12345

    def test_book_update_and_snapshot_with_timestamp(self):
        sub = {
            "channel": "book",
            "sub_id": "a",
            "symbol": "tBTCUSD",
            "prec": "P0",
        }

        self.handler.handle(sub, [[100.0, 2, 1.5], 1700000000000])
        name, _, value = self.ee.emit.call_args[0]
        assert name == "t_book_update"
        assert value.price == 100.0

        self.handler.handle(
            sub, [[[100.0, 2, 1.5], [101.0, 1, -0.5]], 1700000000000]
        )
        name, _, value = self.ee.emit.call_args[0]
        assert name == "t_book_snapshot"
        assert len(value) == 2

    def test_raw_book_update_and_snapshot_with_timestamp(self):
        sub = {
            "channel": "book",
            "sub_id": "a",
            "symbol": "tBTCUSD",
            "prec": "R0",
        }

        self.handler.handle(sub, [[555, 100.0, 1.5], 1700000000000])
        name, _, value = self.ee.emit.call_args[0]
        assert name == "t_raw_book_update"
        assert value.order_id == 555

        self.handler.handle(
            sub, [[[555, 100.0, 1.5], [556, 101.0, -0.5]], 1700000000000]
        )
        name, _, value = self.ee.emit.call_args[0]
        assert name == "t_raw_book_snapshot"
        assert len(value) == 2

    async def test_frame_with_extra_elements_reaches_the_event(self, connect):
        bucket, _, captured = make_bucket(conf_flags=WsConfFlag.SEQ_ALL)
        connect(
            FakeWebSocket(
                incoming=[
                    subscribed_frame(42, "abc"),
                    f"[42, {_TICKER}, 1700000000000, 3]",
                    '[42, "hb", 4]',
                ]
            )
        )
        bucket._websocket = FakeWebSocket()
        await bucket.subscribe("ticker", sub_id="abc", symbol="tBTCUSD")
        await bucket.start()

        updates = [e for e in captured if e[0] == "t_ticker_update"]
        assert len(updates) == 1
        assert updates[0][2].bid == 0.1
