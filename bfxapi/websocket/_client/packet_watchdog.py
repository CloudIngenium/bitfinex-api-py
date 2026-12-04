"""Opt-in packet watchdog (G28): a connection that stops delivering frames is
treated as lost.

What it does NOT need to cover: a dead TCP flow or a half-open socket. The
client and every bucket call `websockets.asyncio.client.connect()` with its
defaults, so websockets' own keepalive is on (`ping_interval=20`,
`ping_timeout=20` in websockets 17.x): a peer that stops answering pings is
turned into a dropped connection, and a reconnect, within about 40 s.

What it covers is the narrower case keepalive cannot see: an
application-level stall, where the TCP connection and the WebSocket pings
still work but Bitfinex stops sending data and heartbeats. Bitfinex sends a
heartbeat (`[CHANNEL_ID, "hb"]`) about every 15 s on every subscribed
channel and on the account channel, so silence past a generous delay (60 s
or more is recommended; below `_MIN_RECOMMENDED_DELAY` a WARNING is logged)
means the connection is no longer serving. Port of `packetWDDelay` in
bitfinex-api-node (`src/transports/ws2.ts`).

Known unknown: whether Bitfinex keeps heartbeating during a maintenance
window (info 20060 to 20061) is not confirmed. If it does not, a window
longer than the delay makes the watchdog reconnect during maintenance.
"""

import asyncio
import logging
import math
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from logging import Logger
from numbers import Real
from typing import Any

from bfxapi.websocket.exceptions import PacketWatchdogTimeout

# Monotonic: a wall-clock jump never fires (or holds off) the watchdog.
_clock = time.monotonic

_END = object()

# Twice Bitfinex's ~15 s heartbeat interval. A shorter delay is accepted
# but warned about: one late heartbeat is enough to reconnect a healthy
# connection.
_MIN_RECOMMENDED_DELAY = 30.0

_LOGGER = logging.getLogger(__name__)


def validate_packet_watchdog_delay(
    delay: object, logger: Logger | None = None
) -> float | None:
    """Return `delay` as seconds, or None (the watchdog is off).

    Raises TypeError for a non-number (a bool included) and ValueError for
    zero, a negative number, NaN or infinity. With a `logger`, a delay
    below `_MIN_RECOMMENDED_DELAY` is accepted with a WARNING on it.
    """
    if delay is None:
        return None

    if isinstance(delay, bool) or not isinstance(delay, Real):
        raise TypeError(
            "packet_watchdog_delay must be a number of seconds or None, "
            f"got {type(delay).__name__}."
        )

    seconds = float(delay)

    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(
            "packet_watchdog_delay must be a positive, finite number of "
            f"seconds, got {delay!r}."
        )

    if logger is not None and seconds < _MIN_RECOMMENDED_DELAY:
        logger.warning(
            f"packet_watchdog_delay={seconds:g}s is below the recommended "
            f"minimum of {_MIN_RECOMMENDED_DELAY:g}s (twice Bitfinex's ~15 s "
            "heartbeat): a healthy connection can be reconnected between "
            "two heartbeats. 60 s or more is recommended."
        )

    return seconds


class WatchedFrames:
    """Iterate a socket's frames; raise `PacketWatchdogTimeout` once none
    has arrived for `delay` seconds.

    The timer starts when iteration starts and restarts on every frame, of
    any kind. When it runs out while `armed()` is False (nothing on the
    connection is expected to talk yet) it just restarts. When it fires,
    `on_silence()` runs, `abort` drops the transport (so the close that
    follows does not wait out a closing handshake on a dead connection) and
    the iteration raises: the caller sees a lost connection.

    The read in flight is one task that survives a timeout that does not
    fire, so no frame is ever lost to the watchdog.
    """

    def __init__(
        self,
        source: AsyncIterable[Any],
        delay: float,
        *,
        armed: Callable[[], bool],
        on_silence: Callable[[float], None],
        abort: Callable[[], None],
    ) -> None:
        self.__iterator: AsyncIterator[Any] = aiter(source)
        self.__delay = delay
        self.__armed = armed
        self.__on_silence = on_silence
        self.__abort = abort
        self.__last = _clock()
        self.__pending: asyncio.Task[Any] | None = None

    def __aiter__(self) -> "WatchedFrames":
        return self

    async def __next(self) -> Any:
        try:
            return await anext(self.__iterator)
        except StopAsyncIteration:
            return _END

    async def __anext__(self) -> Any:
        if self.__pending is None:
            self.__pending = asyncio.ensure_future(self.__next())

        pending = self.__pending

        try:
            while not pending.done():
                if (left := self.__last + self.__delay - _clock()) > 0:
                    await asyncio.wait({pending}, timeout=left)

                    continue

                if not self.__armed():
                    self.__last = _clock()

                    continue

                self.__pending = None
                pending.cancel()

                self.__on_silence(self.__delay)
                self.__abort()

                raise PacketWatchdogTimeout(self.__delay)
        except asyncio.CancelledError:
            # The reader itself was cancelled (a close, a supervisor that is
            # stopped): the read must not outlive it.
            self.__pending = None
            pending.cancel()

            raise

        self.__pending = None

        # A drop or an error of the socket itself propagates unchanged.
        if (frame := pending.result()) is _END:
            raise StopAsyncIteration

        self.__last = _clock()

        return frame


def abort_transport(websocket: Any, logger: Logger | None = None) -> None:
    """Drop the socket's TCP connection at once, if it has one.

    A dead connection never answers a close frame: without this the
    `async with connect(...)` exit would wait out the whole close timeout
    (10 s by default) before the reconnect can begin.
    """
    if (transport := getattr(websocket, "transport", None)) is not None:
        transport.abort()

        return

    (logger or _LOGGER).debug(
        "Packet watchdog: the socket has no transport to abort; the close "
        "that follows waits for its own timeout."
    )
