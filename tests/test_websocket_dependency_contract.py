"""What the client relies on from websockets 17 and pyee 16 (G38).

The bump from websockets 16.1 / pyee 13.0 changed four things the client
touches. Each class pins how the client behaves across one of them, on a real
loopback server wherever the wire is what changed:

* websockets 17.2: leaving `connect()` with an exception now closes with 1011
  (internal error) where 16.x sent 1000. A restart the exchange announced
  (20051, or 20061 on a bucket) is not an error of ours, so the client and its
  buckets hang up with 1000 themselves, as they always did. A real failure (a
  version mismatch, a cancelled task) now tells the server 1011.
* websockets 17.4: the ConnectionClosed a dead connection raises is chained to
  its cause. Classification reads `rcvd` only, so a keepalive timeout (no close
  frame received) still reconnects.
* pyee 16.0.1: an async listener's failure reaches "error" even when the
  exception is falsey; it used to be dropped.
* pyee 16.1: `Handler` is no longer exported. The library owns its own, so
  `on` still hands back the listener it was given.
"""

import asyncio
import contextlib
import json
from functools import partial

import pytest
import websockets.asyncio.client
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, ConnectionClosedError

from bfxapi.websocket._client import bfx_websocket_client as mod
from bfxapi.websocket._client.bfx_websocket_bucket import BfxWebSocketBucket
from bfxapi.websocket._client.bfx_websocket_client import (
    BfxWebSocketClient,
    _Delay,
)
from bfxapi.websocket._event_emitter import BfxEventEmitter, Handler
from bfxapi.websocket.exceptions import VersionMismatchError

_VERSION = json.dumps({"event": "info", "version": 2})


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(_Delay, "next", lambda self: 0.0)
    monkeypatch.setattr(_Delay, "peek", lambda self: 0.0)


def _port(server) -> int:
    return int(server.sockets[0].getsockname()[1])


async def _until_closed(ws) -> int | None:
    """Drain `ws` until the peer hangs up; return the code it sent."""
    # A close other than 1000/1001 ends the iteration with an exception.
    with contextlib.suppress(ConnectionClosed):
        async for _ in ws:
            pass

    return ws.close_code


class TestAServerRestartIsNotAnInternalError:
    async def test_the_client_closes_a_20051_with_1000(self, no_backoff):
        codes: list[int | None] = []
        handshakes = 0

        async def handler(ws):
            nonlocal handshakes
            handshakes += 1
            await ws.send(_VERSION)
            if handshakes == 1:
                await ws.send(json.dumps({"event": "info", "code": 20051}))
                codes.append(await _until_closed(ws))
                return
            await ws.close(1000, "bye")

        async with serve(handler, "127.0.0.1", 0) as server:
            client = BfxWebSocketClient(f"ws://127.0.0.1:{_port(server)}")
            await asyncio.wait_for(client.start(), 5)

        assert handshakes == 2, "the client did not come back after 20051"
        assert codes == [1000], "a restart was reported as an internal error"

    @pytest.mark.parametrize("code", [20051, 20061])
    async def test_a_bucket_closes_a_restart_with_1000(self, code):
        received: list[int | None] = []

        async def handler(ws):
            await ws.send(json.dumps({"event": "info", "code": code}))
            received.append(await _until_closed(ws))

        async with serve(handler, "127.0.0.1", 0) as server:
            bucket = BfxWebSocketBucket(
                f"ws://127.0.0.1:{_port(server)}", BfxEventEmitter()
            )

            with pytest.raises(ConnectionClosedError) as raised:
                await asyncio.wait_for(bucket.start(), 5)

            await asyncio.sleep(0)

        # Still a restart for the supervisor, whatever went on the wire.
        assert raised.value.rcvd is not None
        assert raised.value.rcvd.code == 1012
        assert received == [1000]


class TestARealFailureSaysSo:
    """websockets 17.2: the server now hears 1011 when the client fails."""

    async def test_a_version_mismatch_closes_with_1011(self):
        received: list[int | None] = []

        async def handler(ws):
            await ws.send(json.dumps({"event": "info", "version": 3}))
            received.append(await _until_closed(ws))

        async with serve(handler, "127.0.0.1", 0) as server:
            client = BfxWebSocketClient(f"ws://127.0.0.1:{_port(server)}")

            with pytest.raises(VersionMismatchError):
                await asyncio.wait_for(client.start(), 5)

        assert received == [1011]

    async def test_a_cancelled_client_closes_with_1011(self):
        received: list[int | None] = []

        async def handler(ws):
            await ws.send(_VERSION)
            received.append(await _until_closed(ws))

        async with serve(handler, "127.0.0.1", 0) as server:
            client = BfxWebSocketClient(f"ws://127.0.0.1:{_port(server)}")
            # "open": the handshake is over and the client is reading.
            opened = asyncio.Event()
            client.on("open", opened.set)
            task = asyncio.create_task(client.start())
            await asyncio.wait_for(opened.wait(), 5)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            await asyncio.sleep(0.05)

        assert received == [1011]

    async def test_the_owners_close_code_is_what_the_server_hears(self):
        received: list[tuple[int | None, str | None]] = []

        async def handler(ws):
            await ws.send(_VERSION)
            await _until_closed(ws)
            received.append((ws.close_code, ws.close_reason))

        disconnected: list[tuple[int | None, str]] = []

        async with serve(handler, "127.0.0.1", 0) as server:
            client = BfxWebSocketClient(f"ws://127.0.0.1:{_port(server)}")
            client.on("disconnected", lambda c, r: disconnected.append((c, r)))
            opened = asyncio.Event()
            client.on("open", opened.set)
            task = asyncio.create_task(client.start())
            await asyncio.wait_for(opened.wait(), 5)

            await client.close(1001, "shutting down")
            await asyncio.wait_for(task, 5)

        assert received == [(1001, "shutting down")]
        assert disconnected == [(1001, "shutting down")]


class TestAKeepaliveTimeoutStillReconnects:
    """websockets 17.4 chains the close to its cause; `rcvd` is still None."""

    async def test_a_server_that_stops_answering_pings_is_redialled(
        self, monkeypatch, no_backoff
    ):
        handshakes = 0
        received: list[tuple[int | None, str | None]] = []

        async def handler(ws):
            nonlocal handshakes
            handshakes += 1
            await ws.send(_VERSION)
            if handshakes == 1:
                # Stop reading: no pong goes back, so the client's keepalive
                # times out without ever receiving a close frame. Then read
                # what it sent on the way out.
                ws.transport.pause_reading()
                await asyncio.sleep(0.5)
                ws.transport.resume_reading()
                await _until_closed(ws)
                received.append((ws.close_code, ws.close_reason))
                return
            await ws.close(1000, "bye")

        monkeypatch.setattr(
            mod.websockets.asyncio.client,
            "connect",
            partial(
                websockets.asyncio.client.connect,
                ping_interval=0.05,
                ping_timeout=0.05,
                close_timeout=0.1,
            ),
        )

        async with serve(handler, "127.0.0.1", 0) as server:
            client = BfxWebSocketClient(f"ws://127.0.0.1:{_port(server)}")
            await asyncio.wait_for(client.start(), 5)

        assert received == [(1011, "keepalive ping timeout")]
        assert handshakes == 2, "a keepalive timeout ended the client"


class TestAsyncListenerFailures:
    """pyee runs coroutine listeners as tasks and reports what they raise."""

    async def test_an_async_listener_error_reaches_error(self):
        emitter = BfxEventEmitter()
        errors: list[BaseException] = []
        emitter.on("error", errors.append)

        boom = RuntimeError("listener failed")

        async def listener(_data):
            raise boom

        emitter.on("t_ticker_update", listener)
        emitter.emit("t_ticker_update", {})
        await emitter.wait_for_complete()

        assert errors == [boom]

    async def test_a_falsey_exception_is_not_dropped(self):
        """pyee before 16.0.1 tested `if exc:` and lost these silently."""

        class Falsey(Exception):
            def __bool__(self) -> bool:
                return False

        emitter = BfxEventEmitter()
        errors: list[BaseException] = []
        emitter.on("error", errors.append)

        falsey = Falsey()

        async def listener(_data):
            raise falsey

        emitter.on("t_ticker_update", listener)
        emitter.emit("t_ticker_update", {})
        await emitter.wait_for_complete()

        assert errors == [falsey]


class TestTheHandlerType:
    def test_the_library_owns_its_handler_typevar(self):
        assert Handler.__bound__ is not None

    def test_on_hands_back_the_listener_it_was_given(self):
        client = BfxWebSocketClient("wss://example.invalid")

        def listener() -> None: ...

        assert client.on("open", listener) is listener
        assert client.on("open")(listener) is listener
