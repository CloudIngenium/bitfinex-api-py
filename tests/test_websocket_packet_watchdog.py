"""Opt-in packet watchdog (G28): a connection that delivers no frame at all
(heartbeats included) for ``packet_watchdog_delay`` seconds is treated as a
dropped socket and goes through the client's own reconnect.

The client runs its real message loop over `FakeWebSocket`s, so the watchdog
fires on the same path a live silence would, with small real delays.
"""

import asyncio
import json
import logging
import math
from types import SimpleNamespace

import pytest

from bfxapi import Client
from bfxapi.websocket._client import bfx_websocket_client, packet_watchdog
from bfxapi.websocket._client.bfx_websocket_bucket import BfxWebSocketBucket
from bfxapi.websocket._client.bfx_websocket_client import (
    BfxWebSocketClient,
    _Delay,
)
from bfxapi.websocket._client.packet_watchdog import (
    WatchedFrames,
    abort_transport,
    validate_packet_watchdog_delay,
)
from bfxapi.websocket._event_emitter import BfxEventEmitter
from bfxapi.websocket.exceptions import (
    PacketWatchdogTimeout,
    SubscriptionRejectedError,
    WriteOutcomeUnknownError,
)

from .conftest import FakeWebSocket, settle

_HOST = "wss://example.invalid/ws/2"

_AUTH_OK = json.dumps({"event": "auth", "status": "OK", "userId": 1})

_HB = json.dumps([0, "hb"])

_DELAY = 0.15

_LOGGER = "tests.packet_watchdog"


def _credentials():
    return {"api_key": "k", "api_secret": "s", "filters": None}


class _Transport:
    def __init__(self) -> None:
        self.aborted = 0

    def abort(self) -> None:
        self.aborted += 1


def _socket(**kwargs) -> FakeWebSocket:
    websocket = FakeWebSocket(**kwargs)
    websocket.transport = _Transport()
    return websocket


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(_Delay, "next", lambda self: 0.0)
    monkeypatch.setattr(_Delay, "peek", lambda self: 0.0)


@pytest.fixture
async def running(connect_each):
    """A client over held-open fake sockets, closed at teardown."""
    started: list = []

    async def _start(credentials=True, factory=None, **kwargs):
        sockets = connect_each(
            factory or (lambda: _socket(hold=True, incoming=[_AUTH_OK]))
        )
        client = BfxWebSocketClient(
            _HOST,
            credentials=_credentials() if credentials else None,
            logger=logging.getLogger(_LOGGER),
            **kwargs,
        )
        events: dict[str, int] = {}
        for name in ("open", "authenticated", "disconnected"):
            client.on(
                name,
                lambda *_a, _name=name: events.__setitem__(
                    _name, events.get(_name, 0) + 1
                ),
            )
        task = asyncio.create_task(client.start())
        started.append((client, task))
        await settle(lambda: client.open and bool(sockets))
        return client, sockets, events, task

    yield _start

    for client, task in started:
        await client.close()
        await asyncio.wait_for(task, 2)


class TestValidation:
    @pytest.mark.parametrize("delay", [None, 60, 0.5, 1e-3])
    def test_none_and_positive_numbers_are_accepted(self, delay):
        expected = None if delay is None else float(delay)
        assert validate_packet_watchdog_delay(delay) == expected
        BfxWebSocketClient(_HOST, packet_watchdog_delay=delay)

    @pytest.mark.parametrize(
        "delay", [0, 0.0, -1, math.nan, math.inf, -math.inf]
    )
    def test_zero_negative_and_non_finite_are_refused(self, delay):
        with pytest.raises(ValueError, match="packet_watchdog_delay"):
            BfxWebSocketClient(_HOST, packet_watchdog_delay=delay)

    @pytest.mark.parametrize("delay", ["60", True, False, [60]])
    def test_non_numbers_are_refused(self, delay):
        with pytest.raises(TypeError, match="packet_watchdog_delay"):
            BfxWebSocketClient(_HOST, packet_watchdog_delay=delay)

    def test_the_bucket_validates_too(self):
        with pytest.raises(ValueError, match="packet_watchdog_delay"):
            BfxWebSocketBucket(
                _HOST, BfxEventEmitter(loop=None), packet_watchdog_delay=-5
            )

    def test_the_client_facade_passes_it_through(self):
        with pytest.raises(ValueError, match="packet_watchdog_delay"):
            Client(packet_watchdog_delay=0)

        client = Client(packet_watchdog_delay=60)
        assert client.wss._BfxWebSocketClient__packet_watchdog_delay == 60.0


class TestDelayFloor:
    def _floor_warnings(self, caplog):
        return [
            record
            for record in caplog.records
            if record.levelno == logging.WARNING
            and "below the recommended minimum" in record.getMessage()
        ]

    def test_the_floor_is_twice_the_heartbeat(self):
        assert packet_watchdog._MIN_RECOMMENDED_DELAY == 30.0

    @pytest.mark.parametrize("delay", [_DELAY, 15, 29.9])
    def test_a_short_delay_is_accepted_with_a_warning(self, delay, caplog):
        caplog.set_level(logging.WARNING, logger=_LOGGER)

        client = BfxWebSocketClient(
            _HOST,
            logger=logging.getLogger(_LOGGER),
            packet_watchdog_delay=delay,
        )

        assert client._BfxWebSocketClient__packet_watchdog_delay == delay
        (warning,) = self._floor_warnings(caplog)
        message = warning.getMessage()
        assert f"{float(delay):g}s" in message
        assert "30s" in message
        assert "between two heartbeats" in message

    @pytest.mark.parametrize("delay", [None, 30, 60])
    def test_no_warning_at_or_above_the_floor(self, delay, caplog):
        caplog.set_level(logging.WARNING, logger=_LOGGER)

        BfxWebSocketClient(
            _HOST,
            logger=logging.getLogger(_LOGGER),
            packet_watchdog_delay=delay,
        )

        assert self._floor_warnings(caplog) == []


class TestDefaultOff:
    def test_the_default_reads_the_socket_itself(self):
        client = BfxWebSocketClient(_HOST, credentials=_credentials())
        websocket = object()
        assert client._BfxWebSocketClient__frames(websocket) is websocket

        bucket = BfxWebSocketBucket(_HOST, BfxEventEmitter(loop=None))
        assert bucket._BfxWebSocketBucket__frames(websocket) is websocket

    async def test_silence_never_reconnects_without_it(self, running):
        client, sockets, events, _ = await running()
        await settle(lambda: client.authentication)

        await asyncio.sleep(_DELAY * 3)

        assert len(sockets) == 1
        assert sockets[0].transport.aborted == 0
        assert events == {"open": 1, "authenticated": 1}


class TestMainSocket:
    async def test_silence_reconnects_through_the_drop_path(
        self, running, no_backoff, caplog
    ):
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        client, sockets, events, task = await running(
            packet_watchdog_delay=_DELAY
        )

        await settle(lambda: len(sockets) >= 2, timeout=_DELAY * 20)
        await settle(lambda: client.authentication)

        # The dead socket is dropped at once, not closed with a handshake.
        assert sockets[0].transport.aborted == 1
        # The same events a dropped socket gives: the client comes back
        # (open, authenticated again) and never says it disconnected.
        assert events["open"] >= 2
        assert events["authenticated"] >= 2
        assert "disconnected" not in events
        assert not task.done()

        warnings = [
            record
            for record in caplog.records
            if record.levelno == logging.WARNING
            and "No frame received" in record.getMessage()
        ]
        assert warnings
        assert f"{_DELAY:g}s" in warnings[0].getMessage()
        assert any(
            record.levelno == logging.ERROR
            and "Connection lost" in record.getMessage()
            for record in caplog.records
        )

    async def test_frames_and_heartbeats_keep_it_quiet(
        self, running, no_backoff
    ):
        client, sockets, events, _ = await running(packet_watchdog_delay=_DELAY)
        heartbeats: list = []
        client.on("heartbeat", lambda sub: heartbeats.append(sub))

        loop = asyncio.get_running_loop()
        end = loop.time() + _DELAY * 4
        while loop.time() < end:
            sockets[0].deliver(_HB)
            await asyncio.sleep(_DELAY / 4)

        assert len(sockets) == 1
        assert sockets[0].transport.aborted == 0
        assert len(heartbeats) >= 10
        assert events == {"open": 1, "authenticated": 1}

    async def test_a_pending_confirmed_write_becomes_outcome_unknown(
        self, running, no_backoff
    ):
        client, sockets, _, _ = await running(packet_watchdog_delay=_DELAY)
        await settle(lambda: client.authentication)

        write = asyncio.create_task(
            client.inputs.cancel_funding_offer(
                8, confirm=True, confirm_timeout=30
            )
        )

        with pytest.raises(WriteOutcomeUnknownError) as caught:
            await asyncio.wait_for(write, _DELAY * 20)
        assert caught.value.reason == "connection_closed"

        # Not resent on the new socket.
        await settle(lambda: len(sockets) >= 2)
        assert not any(
            isinstance(frame, list) and frame[1] == "foc"
            for frame in sockets[1].events
        )

    async def test_an_unauthenticated_socket_is_not_watched(
        self, running, no_backoff
    ):
        _, sockets, events, _ = await running(
            credentials=False,
            factory=lambda: _socket(hold=True),
            packet_watchdog_delay=_DELAY,
        )

        await asyncio.sleep(_DELAY * 3)

        assert len(sockets) == 1
        assert sockets[0].transport.aborted == 0
        assert events == {"open": 1}

    async def test_a_silent_connection_does_not_reset_the_backoff(
        self, running, no_backoff, monkeypatch
    ):
        # Up for longer than the stability bar only because the watchdog
        # waited: the silence is not uptime, so the backoff keeps growing.
        # The bar sits just under the delay: counted as uptime, the silence
        # alone would clear it, while what is left once it is subtracted
        # (scheduling slack) stays far below it even on a loaded runner.
        monkeypatch.setattr(
            bfx_websocket_client, "_STABLE_CONNECTION_TIME", _DELAY * 0.9
        )
        resets: list = []
        monkeypatch.setattr(_Delay, "reset", lambda self: resets.append(1))

        _, sockets, _, _ = await running(packet_watchdog_delay=_DELAY)

        await settle(lambda: len(sockets) >= 3, timeout=_DELAY * 30)

        assert resets == []

    async def test_close_ends_a_watched_client_cleanly(self, running):
        client, sockets, events, task = await running(
            packet_watchdog_delay=_DELAY
        )
        await settle(lambda: client.authentication)

        await client.close()
        await asyncio.wait_for(task, 2)

        assert events.get("disconnected") == 1
        assert len(sockets) == 1

    async def test_close_while_silent_ends_without_a_watchdog_reconnect(
        self, running, no_backoff, caplog
    ):
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        client, sockets, events, task = await running(
            packet_watchdog_delay=_DELAY
        )
        await settle(lambda: client.authentication)

        # Most of the delay already spent in silence when close() lands.
        await asyncio.sleep(_DELAY * 0.7)

        await client.close()
        await asyncio.wait_for(task, 2)

        # Past the point the watchdog would have fired.
        await asyncio.sleep(_DELAY * 2)

        assert len(sockets) == 1
        assert sockets[0].transport.aborted == 0
        assert events.get("disconnected") == 1
        assert not any(
            "No frame received" in record.getMessage()
            for record in caplog.records
        )


class TestBuckets:
    async def test_a_silent_bucket_is_brought_back_and_resubscribed(
        self, running, no_backoff, caplog
    ):
        caplog.set_level(logging.WARNING, logger=_LOGGER)

        def factory():
            # The first socket is the client's own; every later one is a
            # bucket that confirms its subscriptions and then goes silent.
            return _socket(confirms=True)

        client, sockets, _, _ = await running(
            credentials=False, factory=factory, packet_watchdog_delay=_DELAY
        )

        await client.subscribe("ticker", symbol="tBTCUSD", sub_id="t1")
        await settle(lambda: len(sockets) >= 3, timeout=_DELAY * 20)

        assert sockets[1].transport.aborted == 1
        # The fresh bucket socket subscribes again.
        await settle(
            lambda: any(
                isinstance(frame, dict)
                and frame.get("event") == "subscribe"
                and frame.get("subId") == "t1"
                for frame in sockets[2].events
            )
        )
        # The client's own (unauthenticated) socket was never touched.
        assert sockets[0].transport.aborted == 0
        assert any(
            "PacketWatchdogTimeout" in record.getMessage()
            and f"{_DELAY:g}s" in record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
        )

    async def test_an_empty_bucket_is_not_watched(self, connect):
        websocket = connect(_socket(hold=True))
        bucket = BfxWebSocketBucket(
            _HOST, BfxEventEmitter(loop=None), packet_watchdog_delay=_DELAY
        )
        task = asyncio.create_task(bucket.start())
        await settle(lambda: bucket.open)

        await asyncio.sleep(_DELAY * 3)

        assert not task.done()
        assert websocket.transport.aborted == 0

        await bucket.close()
        await asyncio.wait_for(task, 2)

    def test_silence_is_not_bucket_uptime(self):
        bucket = BfxWebSocketBucket(_HOST, BfxEventEmitter(loop=None))
        baseline = bucket._uptime()
        bucket._silent_for = 100.0
        assert bucket._uptime() == pytest.approx(baseline - 100.0, abs=1.0)


def _rejection(sub_id: str, channel: str = "ticker") -> str:
    # What Bitfinex answers a subscribe it refuses with: it echoes subId
    # (captured 2026-12-04, docs/evidence/ws-subscribe-error-2026-12-04.json).
    return json.dumps(
        {
            "event": "error",
            "msg": "Subscription failed (generic)",
            "code": 10300,
            "channel": channel,
            "subId": sub_id,
        }
    )


def _subscribes(websocket: FakeWebSocket) -> list[str]:
    return [
        frame["subId"]
        for frame in websocket.events
        if isinstance(frame, dict) and frame.get("event") == "subscribe"
    ]


class TestRejectedSubscriptions:
    async def test_a_rejected_only_bucket_is_not_armed_and_never_reconnects(
        self, running, no_backoff, caplog
    ):
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        # Bucket sockets hold open and never confirm: the only answer the
        # subscribe gets is the rejection.
        client, sockets, _, _ = await running(
            credentials=False,
            factory=lambda: _socket(hold=True),
            packet_watchdog_delay=_DELAY,
        )
        errors: list = []
        client.on("error", errors.append)

        await client.subscribe("ticker", symbol="tBTCUSD", sub_id="t1")
        await settle(lambda: len(sockets) == 2)

        sockets[1].deliver(_rejection("t1"))
        await settle(lambda: bool(errors))

        # Well past the delay: an armed bucket would have fired twice.
        await asyncio.sleep(_DELAY * 4)

        assert len(sockets) == 2
        assert sockets[1].transport.aborted == 0
        assert _subscribes(sockets[1]) == ["t1"]

        (error,) = errors
        assert isinstance(error, SubscriptionRejectedError)
        assert (error.sub_id, error.channel) == ("t1", "ticker")
        assert (error.code, error.msg) == (
            10300,
            "Subscription failed (generic)",
        )

        rejected = [
            record
            for record in caplog.records
            if record.levelno == logging.ERROR
            and "rejected subscription" in record.getMessage()
        ]
        assert len(rejected) == 1
        message = rejected[0].getMessage()
        assert "'t1'" in message and "'ticker'" in message
        assert "10300" in message
        assert not any(
            "No frame received" in record.getMessage()
            or "PacketWatchdogTimeout" in record.getMessage()
            for record in caplog.records
        )

    async def test_a_rejected_subscription_is_not_resent_on_recover(
        self, connect_each
    ):
        sockets = connect_each(lambda: _socket(hold=True))
        emitter = BfxEventEmitter(loop=None)
        errors: list = []
        emitter.on("error", errors.append)
        bucket = BfxWebSocketBucket(
            _HOST,
            emitter,
            packet_watchdog_delay=60,
            logger=logging.getLogger(_LOGGER),
        )

        first = asyncio.create_task(bucket.start())
        await settle(lambda: bucket.open)
        await bucket.subscribe("ticker", sub_id="t1", symbol="tBTCUSD")
        await bucket.subscribe("trades", sub_id="t2", symbol="tETHUSD")

        sockets[0].deliver(_rejection("t1"))
        await settle(lambda: bucket.count == 1)

        assert bucket.ids == ["t2"]
        assert not bucket.has("t1")
        assert len(errors) == 1

        # The socket drops; a fresh one resubscribes what is left.
        sockets[0].fail(OSError("dropped"))
        with pytest.raises(OSError):
            await asyncio.wait_for(first, 2)

        second = asyncio.create_task(bucket.start())
        await settle(lambda: len(sockets) == 2 and bucket.open)
        await settle(lambda: bool(_subscribes(sockets[1])))

        assert _subscribes(sockets[1]) == ["t2"]

        await bucket.close()
        await asyncio.wait_for(second, 2)

    async def test_an_unrelated_error_is_left_alone(self, connect):
        websocket = connect(_socket(hold=True))
        emitter = BfxEventEmitter(loop=None)
        errors: list = []
        emitter.on("error", errors.append)
        bucket = BfxWebSocketBucket(_HOST, emitter)

        task = asyncio.create_task(bucket.start())
        await settle(lambda: bucket.open)
        await bucket.subscribe("ticker", sub_id="t1", symbol="tBTCUSD")

        # No subId, and a subId this bucket never sent.
        websocket.deliver(json.dumps({"event": "error", "code": 10305}))
        websocket.deliver(_rejection("other"))
        await asyncio.sleep(0.05)

        assert bucket.ids == ["t1"]
        assert errors == []

        await bucket.close()
        await asyncio.wait_for(task, 2)

    async def test_a_cancelled_then_rejected_subscription_is_silent(
        self, connect
    ):
        websocket = connect(_socket(hold=True))
        emitter = BfxEventEmitter(loop=None)
        errors: list = []
        emitter.on("error", errors.append)
        bucket = BfxWebSocketBucket(_HOST, emitter)

        task = asyncio.create_task(bucket.start())
        await settle(lambda: bucket.open)
        await bucket.subscribe("ticker", sub_id="t1", symbol="tBTCUSD")
        await bucket.unsubscribe("t1")

        websocket.deliver(_rejection("t1"))
        await asyncio.sleep(0.05)

        assert bucket.count == 0
        assert bucket._BfxWebSocketBucket__cancellations == set()
        assert errors == []

        await bucket.close()
        await asyncio.wait_for(task, 2)


async def _source(frames, *, end=True, error=None, hold=None):
    for frame in frames:
        yield frame
    if hold is not None:
        await hold.wait()
    if error is not None:
        raise error


class TestWatchedFrames:
    def _watch(self, source, armed=lambda: True, delay=_DELAY):
        record = SimpleNamespace(silence=[], aborted=0)
        watched = WatchedFrames(
            source,
            delay,
            armed=armed,
            on_silence=record.silence.append,
            abort=lambda: setattr(record, "aborted", record.aborted + 1),
        )
        return watched, record

    async def test_passes_frames_through_and_ends_with_the_source(self):
        watched, record = self._watch(_source(["a", "b"]))
        assert [frame async for frame in watched] == ["a", "b"]
        assert record.silence == [] and record.aborted == 0

    async def test_a_source_error_propagates_unchanged(self):
        watched, _ = self._watch(_source(["a"], error=KeyError("x")))
        with pytest.raises(KeyError):
            async for _ in watched:
                pass

    async def test_fires_after_the_delay(self):
        watched, record = self._watch(_source([], hold=asyncio.Event()))
        with pytest.raises(PacketWatchdogTimeout) as caught:
            await anext(watched)
        assert caught.value.delay == _DELAY
        assert caught.value.rcvd is None and caught.value.sent is None
        assert f"{_DELAY:g}s" in str(caught.value)
        assert record.silence == [_DELAY] and record.aborted == 1

    async def test_disarmed_it_waits_and_loses_no_frame(self):
        armed = SimpleNamespace(value=False)
        queue: asyncio.Queue = asyncio.Queue()

        async def source():
            while True:
                yield await queue.get()

        watched, record = self._watch(source(), armed=lambda: armed.value)
        reader = asyncio.create_task(anext(watched))
        await asyncio.sleep(_DELAY * 2.5)
        assert not reader.done()

        queue.put_nowait("late")
        assert await asyncio.wait_for(reader, 1) == "late"
        assert record.silence == []

        armed.value = True
        with pytest.raises(PacketWatchdogTimeout):
            await anext(watched)

    async def test_a_cancelled_reader_cancels_its_read(self):
        cancelled = asyncio.Event()

        async def source():
            try:
                await asyncio.Event().wait()
                yield "never"
            except asyncio.CancelledError:
                cancelled.set()
                raise

        watched, _ = self._watch(source(), delay=10)
        reader = asyncio.create_task(anext(watched))
        await asyncio.sleep(0.01)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        await asyncio.wait_for(cancelled.wait(), 1)


class TestAbortTransport:
    def test_aborts_a_transport(self):
        websocket = SimpleNamespace(transport=_Transport())
        abort_transport(websocket)
        assert websocket.transport.aborted == 1

    def test_a_socket_without_a_transport_is_left_alone(self, caplog):
        caplog.set_level(logging.DEBUG, logger=_LOGGER)

        abort_transport(object(), logging.getLogger(_LOGGER))

        assert any(
            record.levelno == logging.DEBUG
            and "no transport to abort" in record.getMessage()
            for record in caplog.records
        )

    def test_a_transport_abort_logs_nothing(self, caplog):
        caplog.set_level(logging.DEBUG, logger=_LOGGER)

        abort_transport(
            SimpleNamespace(transport=_Transport()),
            logging.getLogger(_LOGGER),
        )

        assert caplog.records == []
