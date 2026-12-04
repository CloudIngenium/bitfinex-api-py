"""Confirmed WebSocket writes (G26): ``confirm=True`` waits for the ``n``
notification Bitfinex answers an input with, and only the one it answers.

The client runs its real message loop over a `FakeWebSocket`, so a
notification takes the same path a live one does.
"""

import asyncio
import json
import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from websockets.exceptions import ConnectionClosedError

from bfxapi.rest.exceptions import (
    FundingOfferParameterError,
    NetworkError,
    RefusedWriteError,
)
from bfxapi.types.dataclasses import FundingOffer, Order
from bfxapi.websocket._client import bfx_websocket_inputs
from bfxapi.websocket._client.bfx_websocket_client import (
    BfxWebSocketClient,
    _Delay,
)
from bfxapi.websocket._client.bfx_websocket_inputs import BfxWebSocketInputs
from bfxapi.websocket._client.write_confirmations import (
    Expectation,
    WriteConfirmations,
    cid_dates_around,
    match_funding_offer_new,
    match_id,
    match_order_cid,
    match_order_new,
)
from bfxapi.websocket.exceptions import (
    ActionRequiresAuthentication,
    WebSocketRefusedWriteError,
    WriteOutcomeUnknownError,
)

from .conftest import FakeWebSocket, settle

_HOST = "wss://example.invalid/ws/2"

_AUTH_OK = json.dumps({"event": "auth", "status": "OK", "userId": 1})


def _credentials(filters=None):
    return {"api_key": "k", "api_secret": "s", "filters": filters}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _order(id=None, cid=None, mts=None, symbol="tBTCUSD", amount=1) -> list:
    row: list = [None] * 32
    row[0], row[1], row[2], row[3], row[4] = id, None, cid, symbol, mts
    row[6], row[7], row[8] = amount, amount, "EXCHANGE LIMIT"
    row[13], row[16] = "ACTIVE", 30000
    return row


def _offer(
    id=None,
    symbol="fUSD",
    amount=100,
    type="LIMIT",
    rate=0.0002,
    period=2,
) -> list:
    row: list = [None] * 21
    row[0], row[1], row[2], row[3] = id, symbol, _now_ms(), _now_ms()
    row[4], row[5], row[6] = amount, amount, type
    row[9], row[10], row[14], row[15] = 0, "ACTIVE", rate, period
    return row


def _n(kind: str, data, status="SUCCESS", text="ok") -> str:
    return json.dumps(
        [0, "n", [_now_ms(), kind, None, None, data, None, status, text]]
    )


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(_Delay, "next", lambda self: 0.0)
    monkeypatch.setattr(_Delay, "peek", lambda self: 0.0)


@pytest.fixture
async def running(connect_each):
    """A client authenticated over a held-open fake socket."""
    started: list = []

    async def _start(filters=None, **kwargs):
        sockets = connect_each(
            lambda: FakeWebSocket(hold=True, incoming=[_AUTH_OK])
        )
        client = BfxWebSocketClient(
            _HOST, credentials=_credentials(filters), **kwargs
        )
        task = asyncio.create_task(client.start())
        started.append((client, task))
        await settle(lambda: client.authentication and bool(sockets))
        return client, sockets

    yield _start

    for client, task in started:
        await client.close()
        await asyncio.wait_for(task, 2)


def _inputs(socket: FakeWebSocket) -> list[str]:
    """The input names sent on ``socket`` (the auth frame is a dict)."""
    return [frame[1] for frame in socket.events if isinstance(frame, list)]


def _pending(client: BfxWebSocketClient) -> int:
    return client._BfxWebSocketClient__confirmations.pending


async def _sent(socket: FakeWebSocket, count: int) -> list:
    await settle(lambda: len(socket.events) >= count)
    return socket.events


class TestDefaultPathUnchanged:
    async def test_an_unconfirmed_write_returns_none_and_waits_for_nothing(
        self, running
    ):
        client, sockets = await running()

        result = await client.inputs.submit_order(
            "EXCHANGE LIMIT", "tBTCUSD", "0.1", "30000"
        )

        assert result is None
        assert _pending(client) == 0
        frame = sockets[0].events[-1]
        assert frame[:3] == [0, "on", None]
        assert frame[3]["symbol"] == "tBTCUSD"
        assert "cid" not in frame[3]

    async def test_every_unconfirmed_write_returns_none(self, running):
        client, sockets = await running()
        inputs = client.inputs

        assert await inputs.update_order(1, price="1") is None
        assert await inputs.cancel_order(id=1) is None
        assert (
            await inputs.submit_funding_offer("LIMIT", "fUSD", "100", "0.1", 2)
            is None
        )
        assert await inputs.cancel_funding_offer(1) is None
        assert _pending(client) == 0
        assert [frame[1] for frame in sockets[0].events[-4:]] == [
            "ou",
            "oc",
            "fon",
            "foc",
        ]

    async def test_an_unconfirmed_write_ignores_notifications(self, running):
        client, sockets = await running()
        seen: list = []
        client.on("on-req-notification", seen.append)

        await client.inputs.submit_order("LIMIT", "tBTCUSD", "1", "1", cid=5)
        sockets[0].deliver(_n("on-req", _order(1, 5, _now_ms())))

        await settle(lambda: len(seen) == 1)
        assert seen[0].data.cid == 5


class TestNewOrder:
    async def test_success_returns_the_notification(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "EXCHANGE LIMIT",
                "tBTCUSD",
                "0.1",
                "30000",
                cid=42,
                confirm=True,
            )
        )
        events = await _sent(sockets[0], 2)
        assert events[-1][3]["cid"] == 42

        sockets[0].deliver(_n("on-req", _order(7, 42, _now_ms(), amount=0.1)))
        notification = await asyncio.wait_for(write, 2)

        assert notification.status == "SUCCESS"
        assert isinstance(notification.data, Order)
        assert notification.data.id == 7
        assert notification.data.cid == 42
        assert _pending(client) == 0

    async def test_the_notification_event_still_fires(self, running):
        client, sockets = await running()
        seen: list = []
        client.on("on-req-notification", seen.append)

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=3, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("on-req", _order(1, 3, _now_ms())))

        await asyncio.wait_for(write, 2)
        await settle(lambda: len(seen) == 1)

    async def test_a_cid_is_generated_when_none_is_given(self, running):
        client, sockets = await running()

        first = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", confirm=True
            )
        )
        second = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", confirm=True
            )
        )
        events = await _sent(sockets[0], 3)
        cids = [frame[3]["cid"] for frame in events[-2:]]
        assert isinstance(cids[0], int) and cids[1] > cids[0]

        for cid in reversed(cids):
            sockets[0].deliver(_n("on-req", _order(cid, cid, _now_ms())))

        results = await asyncio.wait_for(asyncio.gather(first, second), 2)
        assert [r.data.cid for r in results] == cids

    async def test_an_error_raises_a_refused_write(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=9, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(
            _n(
                "on-req",
                _order(None, 9, None),
                status="ERROR",
                text="Invalid order: not enough balance",
            )
        )

        with pytest.raises(WebSocketRefusedWriteError) as caught:
            await asyncio.wait_for(write, 2)

        error = caught.value
        assert isinstance(error, RefusedWriteError)
        assert error.event == "on"
        assert error.endpoint == "ws:on"
        assert error.method == "WS"
        assert error.status_code is None
        assert error.notification_status == "ERROR"
        assert error.notification_type == "on-req"
        assert error.text == "Invalid order: not enough balance"
        assert error.parsed.data.cid == 9
        assert not error.retryable and not error.outcome_unknown
        assert str(error) == (
            "ERR_WRITE_REFUSED: WebSocket input on answered ERROR: "
            "Invalid order: not enough balance"
        )
        assert _pending(client) == 0

    async def test_a_failure_status_is_a_refusal_too(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=9, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(
            _n("on-req", _order(None, 9, None), status="FAILURE", text="")
        )

        with pytest.raises(WebSocketRefusedWriteError, match="FAILURE$"):
            await asyncio.wait_for(write, 2)

    async def test_a_timeout_is_an_unknown_outcome_and_is_not_resent(
        self, running
    ):
        client, sockets = await running()

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await client.inputs.submit_order(
                "LIMIT",
                "tBTCUSD",
                "1",
                "1",
                cid=11,
                confirm=True,
                confirm_timeout=0.05,
            )

        error = caught.value
        assert isinstance(error, NetworkError)
        assert error.outcome_unknown and not error.retryable
        assert error.reason == "timeout"
        assert error.event == "on"
        assert error.cid == 11
        assert error.cid_date == time.strftime("%Y-%m-%d", time.gmtime())
        assert "Reconcile" in str(error)
        assert _inputs(sockets[0]).count("on") == 1
        assert _pending(client) == 0

    async def test_a_late_answer_after_the_timeout_settles_nothing(
        self, running
    ):
        client, sockets = await running()

        with pytest.raises(WriteOutcomeUnknownError):
            await client.inputs.submit_order(
                "LIMIT",
                "tBTCUSD",
                "1",
                "1",
                cid=12,
                confirm=True,
                confirm_timeout=0.01,
            )

        seen: list = []
        client.on("on-req-notification", seen.append)
        sockets[0].deliver(_n("on-req", _order(1, 12, _now_ms())))
        await settle(lambda: len(seen) == 1)

    @pytest.mark.parametrize("status", ["INFO", None, "", "PENDING"])
    async def test_an_unexpected_status_is_an_unknown_outcome(
        self, running, status
    ):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=13, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(
            _n("on-req", _order(5, 13, _now_ms()), status=status, text="hm")
        )

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await asyncio.wait_for(write, 2)

        error = caught.value
        assert not isinstance(error, RefusedWriteError)
        assert error.reason == "unexpected_status"
        assert error.status == status
        assert error.cid == 13
        assert error.raw[1] == "on-req"
        assert not error.retryable and error.outcome_unknown
        assert _pending(client) == 0

    @pytest.mark.parametrize("status", ["error", "Failure"])
    async def test_a_refusal_status_is_case_insensitive(self, running, status):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=14, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("on-req", _order(None, 14, None), status=status))

        with pytest.raises(WebSocketRefusedWriteError):
            await asyncio.wait_for(write, 2)

    @pytest.mark.parametrize(
        ("now", "dates"),
        [
            (
                "2026-12-03T23:59:59.9",
                ("2026-12-03", "2026-12-04"),
            ),
            (
                "2026-12-04T00:00:00.1",
                ("2026-12-04", "2026-12-03"),
            ),
            ("2026-12-04T12:00:00", ("2026-12-04",)),
        ],
    )
    async def test_cid_dates_near_midnight(
        self, running, monkeypatch, now, dates
    ):
        sent_at = datetime.fromisoformat(now).replace(tzinfo=UTC).timestamp()
        monkeypatch.setattr(bfx_websocket_inputs, "_now", lambda: sent_at)
        assert cid_dates_around(sent_at) == dates
        client, sockets = await running()

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await client.inputs.submit_order(
                "LIMIT",
                "tBTCUSD",
                "1",
                "1",
                cid=15,
                confirm=True,
                confirm_timeout=0.01,
            )

        assert caught.value.cid_dates == dates
        assert caught.value.cid_date == dates[0]

    async def test_an_answer_on_the_adjacent_date_settles(
        self, running, monkeypatch
    ):
        sent_at = (
            datetime.fromisoformat("2026-12-03T23:59:59.9")
            .replace(tzinfo=UTC)
            .timestamp()
        )
        monkeypatch.setattr(bfx_websocket_inputs, "_now", lambda: sent_at)
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=16, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        next_day_ms = int((sent_at + 1) * 1000)
        sockets[0].deliver(_n("on-req", _order(9, 16, next_day_ms)))

        assert (await asyncio.wait_for(write, 2)).data.id == 9

    async def test_a_send_that_closes_is_an_unknown_outcome(self, running):
        client, sockets = await running()

        async def closed(_frame):
            raise ConnectionClosedError(None, None)

        client._websocket.send = closed

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=17, confirm=True
            )

        error = caught.value
        assert error.reason == "connection_closed"
        assert error.cid == 17 and error.cid_dates
        assert isinstance(error.__cause__, ConnectionClosedError)
        assert _pending(client) == 0

    async def test_an_unconfirmed_send_that_closes_raises_unchanged(
        self, running
    ):
        client, sockets = await running()

        async def closed(_frame):
            raise ConnectionClosedError(None, None)

        client._websocket.send = closed

        with pytest.raises(ConnectionClosedError):
            await client.inputs.submit_order("LIMIT", "tBTCUSD", "1", "1")


class TestMatching:
    async def test_two_concurrent_orders_each_get_their_own_answer(
        self, running
    ):
        client, sockets = await running()

        first = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=1, confirm=True
            )
        )
        second = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=2, confirm=True
            )
        )
        await _sent(sockets[0], 3)

        # Answered out of order: the cid decides, not the arrival.
        sockets[0].deliver(_n("on-req", _order(20, 2, _now_ms())))
        sockets[0].deliver(
            _n("on-req", _order(None, 1, None), status="ERROR", text="no")
        )

        assert (await asyncio.wait_for(second, 2)).data.id == 20
        with pytest.raises(WebSocketRefusedWriteError):
            await asyncio.wait_for(first, 2)

    async def test_two_updates_settle_by_order_id(self, running):
        client, sockets = await running()

        first = asyncio.create_task(
            client.inputs.update_order(100, price="1", confirm=True)
        )
        second = asyncio.create_task(
            client.inputs.update_order(200, price="2", confirm=True)
        )
        await _sent(sockets[0], 3)

        sockets[0].deliver(_n("ou-req", _order(200, None, _now_ms())))
        sockets[0].deliver(_n("ou-req", _order(100, None, _now_ms())))

        assert (await asyncio.wait_for(first, 2)).data.id == 100
        assert (await asyncio.wait_for(second, 2)).data.id == 200

    async def test_confirmed_update_with_meta_sends_it_and_settles(
        self, running
    ):
        """G46: meta rides the ``ou`` frame and does not disturb the
        confirmation; an update without meta leaves the key out."""
        client, sockets = await running()

        with_meta = asyncio.create_task(
            client.inputs.update_order(
                300, price="1", meta={"make_visible": 1}, confirm=True
            )
        )
        without_meta = asyncio.create_task(
            client.inputs.update_order(301, price="2", confirm=True)
        )
        events = await _sent(sockets[0], 3)

        frames = [e for e in events if isinstance(e, list)]
        assert [f[1] for f in frames] == ["ou", "ou"]
        assert frames[0][3]["meta"] == {"make_visible": 1}
        assert frames[0][3]["id"] == 300
        assert "meta" not in frames[1][3]

        sockets[0].deliver(_n("ou-req", _order(300, None, _now_ms())))
        sockets[0].deliver(_n("ou-req", _order(301, None, _now_ms())))

        assert (await asyncio.wait_for(with_meta, 2)).data.id == 300
        assert (await asyncio.wait_for(without_meta, 2)).data.id == 301
        assert _pending(client) == 0

    async def test_unmatched_notifications_are_ignored(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_order(
                "LIMIT", "tBTCUSD", "1", "1", cid=7, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        socket = sockets[0]

        three_days_ago = _now_ms() - 3 * 86_400_000
        for frame in (
            _n("on-req", _order(1, 8, _now_ms())),  # another cid
            _n("on-req", _order(1, 7, three_days_ago)),  # same cid, old day
            _n("on-req", _order(1, 7, _now_ms(), symbol="tETHUSD")),
            _n("on-req", _order(1, 7, _now_ms(), amount=2)),
            _n("on-req", _order(1, 7, _now_ms(), symbol="tETHUSD"), "ERROR"),
            _n("ou-req", _order(7, 7, _now_ms())),  # another type
        ):
            socket.deliver(frame)

        seen: list = []
        client.on("notification", seen.append)
        socket.deliver(
            json.dumps(
                [0, "n", [1, "ucm-test", None, None, {}, None, "SUCCESS", ""]]
            )
        )
        await settle(lambda: len(seen) == 1)

        assert not write.done()
        assert _pending(client) == 1

        socket.deliver(_n("on-req", _order(77, 7, _now_ms())))
        assert (await asyncio.wait_for(write, 2)).data.id == 77

    @pytest.mark.parametrize(
        "stream",
        [
            None,
            ["short"],
            [1, "on-req", None, None, None, None, "ERROR", "x"],
            [1, "on-req", None, None, [], None, "ERROR", "x"],
            [1, "on-req", None, None, [1, 2], None, "ERROR", "x"],
            [1, "on-req", None, None, "x", None, "ERROR", "x"],
        ],
    )
    async def test_a_malformed_answer_settles_nothing(self, stream):
        confirmations = WriteConfirmations()
        waiter = confirmations.register(
            Expectation("on", "on-req", match_order_new(2, time.time()), cid=2)
        )

        confirmations.on_notification(stream)

        assert not waiter.future.done()
        assert confirmations.pending == 1

    async def test_an_answer_the_serializer_rejects_still_settles(self):
        confirmations = WriteConfirmations()
        waiter = confirmations.register(
            Expectation("ou", "ou-req", match_id(5), id=5)
        )

        # Too short for the Order serializer, but it names order 5.
        confirmations.on_notification(
            [1, "ou-req", None, None, [5, None, None], None, "ERROR", "no"]
        )

        with pytest.raises(WebSocketRefusedWriteError) as caught:
            await waiter.future
        assert caught.value.parsed.data == [5, None, None]
        assert caught.value.parsed.text == "no"


class TestCancelOrder:
    async def test_by_id(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.cancel_order(id=31, confirm=True)
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("oc-req", [_order(31, None, _now_ms())]))

        assert (await asyncio.wait_for(write, 2)).data.id == 31

    async def test_by_cid_and_date(self, running):
        client, sockets = await running()
        today = time.strftime("%Y-%m-%d", time.gmtime())

        write = asyncio.create_task(
            client.inputs.cancel_order(cid=4, cid_date=today, confirm=True)
        )
        await _sent(sockets[0], 2)
        old = _now_ms() - 3 * 86_400_000
        sockets[0].deliver(_n("oc-req", _order(1, 4, old)))
        sockets[0].deliver(_n("oc-req", _order(2, 4, _now_ms())))

        assert (await asyncio.wait_for(write, 2)).data.id == 2

    @pytest.mark.parametrize(
        "kwargs",
        [{}, {"cid": 4}, {"cid": 4, "cid_date": "yesterday"}],
    )
    async def test_needs_a_key_and_sends_nothing(self, running, kwargs):
        client, sockets = await running()
        before = len(sockets[0].events)

        with pytest.raises(ValueError, match="needs an id"):
            await client.inputs.cancel_order(**kwargs, confirm=True)

        assert len(sockets[0].events) == before
        assert _pending(client) == 0


class TestFundingOffers:
    async def test_new_offer_matched_on_its_parameters(self, running):
        client, sockets = await running()

        first = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "LIMIT", "fUSD", "100", "0.0002", 2, confirm=True
            )
        )
        second = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "LIMIT", "fUSD", "100", "0.0003", 2, confirm=True
            )
        )
        await _sent(sockets[0], 3)

        sockets[0].deliver(_n("fon-req", _offer(2, rate=0.0003)))
        sockets[0].deliver(_n("fon-req", _offer(1, rate=0.0002)))

        one = await asyncio.wait_for(first, 2)
        two = await asyncio.wait_for(second, 2)
        assert isinstance(one.data, FundingOffer)
        assert (one.data.id, two.data.id) == (1, 2)

    async def test_an_offer_elsewhere_is_ignored(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "LIMIT", "fUSD", Decimal("100"), 0.0002, 2, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        for other in (
            _offer(1, symbol="fBTC"),
            _offer(1, type="FRRDELTAVAR"),
            _offer(1, period=30),
            _offer(1, amount=101),
            _offer(1, rate=0.00021),
            _offer(1, rate=0.00020001),
        ):
            sockets[0].deliver(_n("fon-req", other))
        await asyncio.sleep(0.02)

        assert not write.done()
        sockets[0].deliver(
            _n("fon-req", _offer(None), status="ERROR", text="Invalid offer")
        )
        with pytest.raises(WebSocketRefusedWriteError, match="Invalid offer"):
            await asyncio.wait_for(write, 2)

    async def test_a_rounded_rate_echo_settles_a_lone_candidate(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "LIMIT", "fUSD", "100", "0.00123456", 2, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("fon-req", _offer(3, rate=0.0012346)))

        assert (await asyncio.wait_for(write, 2)).data.id == 3

    async def test_a_rounded_rate_echo_matching_two_settles_none(self, running):
        client, sockets = await running()

        writes = [
            asyncio.create_task(
                client.inputs.submit_funding_offer(
                    "LIMIT", "fUSD", "100", rate, 2, confirm=True
                )
            )
            for rate in ("0.00123456", "0.00123457")
        ]
        await _sent(sockets[0], 3)
        sockets[0].deliver(_n("fon-req", _offer(3, rate=0.0012346)))
        await asyncio.sleep(0.02)

        assert not any(write.done() for write in writes)
        sockets[0].deliver(_n("fon-req", _offer(4, rate=0.00123457)))
        assert (await asyncio.wait_for(writes[1], 2)).data.id == 4
        assert not writes[0].done()

    async def test_an_frr_delta_rate_is_not_compared(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "FRRDELTAVAR", "fUSD", "100", "0", 2, confirm=True
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(
            _n("fon-req", _offer(9, type="FRRDELTAVAR", rate=0.00031))
        )

        assert (await asyncio.wait_for(write, 2)).data.id == 9

    async def test_a_limit_rate_finer_than_8_decimals_is_refused(self, running):
        client, sockets = await running()
        before = len(sockets[0].events)

        with pytest.raises(FundingOfferParameterError, match="8 decimal"):
            await client.inputs.submit_funding_offer(
                "LIMIT", "fUSD", "100", "0.000000001", 2, confirm=True
            )

        assert len(sockets[0].events) == before

    async def test_trailing_zeros_past_8_decimals_are_accepted(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.submit_funding_offer(
                "LIMIT",
                "fUSD",
                "100",
                Decimal("0.000100000000"),
                2,
                confirm=True,
            )
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("fon-req", _offer(5, rate=0.0001)))

        assert (await asyncio.wait_for(write, 2)).data.id == 5

    async def test_cancel_by_offer_id(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.cancel_funding_offer(55, confirm=True)
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("foc-req", _offer(56)))
        sockets[0].deliver(
            _n("foc-req", _offer(55), status="ERROR", text="Offer not found")
        )

        with pytest.raises(WebSocketRefusedWriteError) as caught:
            await asyncio.wait_for(write, 2)
        assert caught.value.order_gone

    async def test_cancel_success(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.cancel_funding_offer(55, confirm=True)
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("foc-req", _offer(55)))

        assert (await asyncio.wait_for(write, 2)).data.id == 55


class TestConnectionEnd:
    async def test_close_rejects_pending_writes(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.update_order(8, price="1", confirm=True)
        )
        await _sent(sockets[0], 2)
        await client.close()

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await asyncio.wait_for(write, 2)
        assert caught.value.reason == "connection_closed"
        assert caught.value.id == 8
        assert _pending(client) == 0

    async def test_a_dropped_socket_rejects_pending_writes(
        self, running, no_backoff
    ):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.cancel_funding_offer(8, confirm=True)
        )
        await _sent(sockets[0], 2)
        sockets[0].fail(ConnectionClosedError(rcvd=None, sent=None))

        with pytest.raises(WriteOutcomeUnknownError, match="connection"):
            await asyncio.wait_for(write, 2)

        # The client reconnects; the write is not resent on the new socket.
        await settle(lambda: len(sockets) == 2)
        assert "foc" not in _inputs(sockets[1])

    async def test_a_send_that_fails_leaves_nothing_waiting(self):
        client = BfxWebSocketClient(_HOST, credentials=_credentials())

        with pytest.raises(ActionRequiresAuthentication):
            await client.inputs.cancel_order(id=1, confirm=True)

        assert _pending(client) == 0

    async def test_a_cancelled_caller_leaves_nothing_waiting(self, running):
        client, sockets = await running()

        write = asyncio.create_task(
            client.inputs.cancel_order(id=1, confirm=True)
        )
        await _sent(sockets[0], 2)
        write.cancel()

        with pytest.raises(asyncio.CancelledError):
            await write
        assert _pending(client) == 0


class TestGuards:
    async def test_a_filter_without_notify_refuses_to_confirm(self, running):
        client, sockets = await running(filters=["trading"])
        before = len(sockets[0].events)

        with pytest.raises(ValueError, match="'notify' auth filter"):
            await client.inputs.cancel_order(id=1, confirm=True)

        assert len(sockets[0].events) == before

    async def test_a_filter_with_notify_confirms(self, running):
        client, sockets = await running(filters=["trading", "notify"])

        write = asyncio.create_task(
            client.inputs.cancel_order(id=1, confirm=True)
        )
        await _sent(sockets[0], 2)
        sockets[0].deliver(_n("oc-req", _order(1, None, _now_ms())))

        assert (await asyncio.wait_for(write, 2)).data.id == 1

    async def test_inputs_without_a_confirming_client(self):
        async def handler(event, data):
            return None

        inputs = BfxWebSocketInputs(handler)

        with pytest.raises(RuntimeError, match="confirm=True"):
            await inputs.cancel_funding_offer(1, confirm=True)


class TestConfirmationsUnit:
    async def test_discard_reads_a_settled_outcome(self):
        confirmations = WriteConfirmations()
        waiter = confirmations.register(
            Expectation("oc", "oc-req", match_id(1), id=1)
        )
        confirmations.fail_all("gone")

        confirmations.discard(waiter)

        assert confirmations.pending == 0

    async def test_fail_all_skips_a_settled_waiter(self):
        confirmations = WriteConfirmations()
        waiter = confirmations.register(
            Expectation("oc", "oc-req", match_id(1), id=1)
        )
        waiter.future.cancel()

        confirmations.fail_all("gone")

        assert confirmations.pending == 0

    async def test_a_waiter_already_done_is_dropped_on_its_answer(self):
        confirmations = WriteConfirmations()
        waiter = confirmations.register(
            Expectation("oc", "oc-req", match_id(1), id=1)
        )
        waiter.future.cancel()

        confirmations.on_notification(
            [1, "oc-req", None, None, _order(1), None, "SUCCESS", ""]
        )

        assert confirmations.pending == 0

    async def test_a_matcher_that_raises_matches_nothing(self):
        confirmations = WriteConfirmations()

        def boom(data):
            raise OverflowError

        waiter = confirmations.register(Expectation("oc", "oc-req", boom))
        confirmations.on_notification(
            [1, "oc-req", None, None, _order(1), None, "SUCCESS", ""]
        )

        assert not waiter.future.done()

    def test_matchers_on_odd_fields(self):
        assert match_id(1)(["x"]) is None
        assert match_id(1)([1.5]) is None
        assert match_id(1)([True]) is None
        assert match_id(1)([Decimal("1")]) == "exact"
        assert match_order_new(1, time.time())([None, None, 1]) == "exact"
        assert match_order_cid(1, "2026-01-01")([None, None, 1]) == "exact"
        assert match_order_cid(1, "2026-01-01")([None]) is None
        offer = match_funding_offer_new("LIMIT", "fUSD", "1", "0.1", 2)
        assert offer(_offer(amount=1, rate=0.1)) == "exact"
        assert offer([1, "fUSD"]) is None
        assert offer(_offer(amount=1, rate="nan")) is None
        assert offer(_offer(amount=1, rate=None)) is None
        assert offer(_offer(amount=None, rate=0.1)) is None
        assert offer(_offer(amount=1, rate=0)) is None
        zero = match_funding_offer_new("LIMIT", "fUSD", "1", "0", 2)
        assert zero(_offer(amount=1, rate=0)) == "exact"
