import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterable, Iterable
from logging import Logger
from typing import Any, cast

import websockets.asyncio.client
from pyee import EventEmitter
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from bfxapi._utils.financial_json import financial_decode_options
from bfxapi._utils.json_decoder import JSONDecoder
from bfxapi.websocket._connection import Connection
from bfxapi.websocket._handlers import PublicChannelsHandler
from bfxapi.websocket.conf_flags import resolve_conf_flags
from bfxapi.websocket.exceptions import SubscriptionRejectedError
from bfxapi.websocket.order_book import ManagedOrderBook
from bfxapi.websocket.subscriptions import Subscription

from .packet_watchdog import (
    WatchedFrames,
    abort_transport,
    validate_packet_watchdog_delay,
)

_SERVICE_RESTART = 1012

_DEFAULT_LOGGER = Logger("bfxapi.websocket._client", level=0)

_RESTART_CODES: dict[int | None, str] = {
    20051: "Stop/Restart WebSocket Server (please reconnect).",
    20061: "Maintenance ended (please resubscribe all channels).",
}


def _subscribe_frame(
    channel: str, sub_id: str | None = None, **kwargs: Any
) -> dict[str, Any]:
    return {
        **kwargs,
        "event": "subscribe",
        "channel": channel,
        "subId": sub_id or str(uuid.uuid4()),
    }


def _strip(message: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    return {key: value for key, value in message.items() if key not in keys}


class BfxWebSocketBucket(Connection):
    __MAXIMUM_SUBSCRIPTIONS_AMOUNT = 25

    # Read by the client's bucket supervisor. `_closing` tells a close the
    # client asked for from one the server forced; `_connections` grows on
    # every socket that opened, and `_opened_at` says when the last one did,
    # so only a restart that then STAYED up resets the supervisor's backoff.
    _closing: bool = False

    _connections: int = 0

    _opened_at: float = 0.0

    # Seconds at the end of the last socket's life that were silence (set
    # when the packet watchdog fires): not uptime, so a socket that only
    # stayed "up" frozen never resets the supervisor's backoff.
    _silent_for: float = 0.0

    def __init__(
        self,
        host: str,
        event_emitter: EventEmitter,
        *,
        lossless_financial_decode: bool = False,
        decimal_mode: bool | None = None,
        packet_watchdog_delay: float | None = None,
        manage_order_books: bool = False,
        conf_flags: Iterable[int] | int | None = None,
        logger: Logger = _DEFAULT_LOGGER,
    ) -> None:
        self.__conf_flags = resolve_conf_flags(conf_flags)
        self.__packet_watchdog_delay = validate_packet_watchdog_delay(
            packet_watchdog_delay
        )

        self.__logger = logger

        super().__init__(host)
        self.__decode_options = financial_decode_options(
            lossless_financial_decode
        )

        self.__event_emitter = event_emitter
        self.__pendings: list[dict[str, Any]] = []
        self.__subscriptions: dict[int, Subscription] = {}
        self.__cancellations: set[str] = set()

        self.__condition = asyncio.locks.Condition()

        self.__handler = PublicChannelsHandler(
            event_emitter=self.__event_emitter,
            decimal_mode=decimal_mode,
            manage_order_books=manage_order_books,
        )

    @property
    def count(self) -> int:
        return len(self.__pendings) + len(self.__subscriptions)

    @property
    def is_full(self) -> bool:
        return self.count == BfxWebSocketBucket.__MAXIMUM_SUBSCRIPTIONS_AMOUNT

    @property
    def ids(self) -> list[str]:
        return [pending["subId"] for pending in self.__pendings] + [
            subscription["sub_id"]
            for subscription in self.__subscriptions.values()
        ]

    async def start(self) -> None:
        # A bucket closed on purpose stays closed: only its owner (the
        # client, when it starts a new session) clears `_closing`. Clearing it
        # here let a supervisor that woke after `close()` bring it back.
        if self._closing:
            return

        async with websockets.asyncio.client.connect(self._host) as websocket:
            self._websocket = websocket

            if self._closing:
                # close() arrived during the handshake.
                return

            self._connections += 1

            self._opened_at = time.monotonic()

            self._silent_for = 0.0

            await self.__recover_state()

            # Every waiter: the client's readiness wait and any subscribe()
            # waiting for this bucket can be waiting at once.
            async with self.__condition:
                self.__condition.notify_all()

            async for _message in self.__frames(websocket):
                message = json.loads(
                    _message, cls=JSONDecoder, **self.__decode_options
                )

                if isinstance(message, dict):
                    if message["event"] == "subscribed":
                        await self.__on_subscribed(message)
                    elif message["event"] == "error":
                        self.__on_error(message)
                    elif message["event"] == "info" and (
                        reason := _RESTART_CODES.get(message.get("code"))
                    ):
                        # 20051 (server restart) and 20061 (maintenance end,
                        # after which Bitfinex advises resubscribing every
                        # channel): end this socket as a restart, so the
                        # client reconnects it and __recover_state
                        # resubscribes everything on a fresh connection.
                        # Closed with 1000 first: websockets 17.2+ would
                        # send 1011 (internal error) for the exception.
                        await websocket.close()

                        raise ConnectionClosedError(
                            rcvd=Close(_SERVICE_RESTART, reason), sent=None
                        )

                if isinstance(message, list):
                    if (chan_id := cast(int, message[0])) and (
                        subscription := self.__subscriptions.get(chan_id)
                    ):
                        if message[1] == Connection._HEARTBEAT:
                            # Opt-in liveness signal (upstream issue #252);
                            # never reaches the channel handlers.
                            self.__event_emitter.emit("heartbeat", subscription)
                        else:
                            self.__handler.handle(subscription, message[1:])

    def __frames(self, websocket: Any) -> AsyncIterable[Any]:
        """The socket's frames, watched when the packet watchdog is on.

        Armed only while the bucket holds a subscription (confirmed or
        pending): every subscribed channel heartbeats, an empty socket does
        not. When it fires the supervisor sees a dropped socket (and logs it
        at WARNING, delay included) and brings the bucket back.
        """
        if self.__packet_watchdog_delay is None:
            return cast(AsyncIterable[Any], websocket)

        return WatchedFrames(
            websocket,
            self.__packet_watchdog_delay,
            armed=lambda: self.count > 0 and not self._closing,
            on_silence=self.__on_silence,
            abort=lambda: abort_transport(websocket, self.__logger),
        )

    def __on_silence(self, delay: float) -> None:
        self._silent_for = delay

    def __on_error(self, message: dict[str, Any]) -> None:
        """A subscribe Bitfinex refused: drop it from the pendings.

        Left pending it was never confirmed and never cleared: resent on
        every reconnect, refused every time, and (with the packet watchdog
        on) a bucket holding only refused subscriptions stayed armed, went
        silent and reconnected forever. An error with no sub_id, or one this
        bucket did not send, is left alone.
        """
        if not isinstance(sub_id := message.get("sub_id"), str):
            return

        if sub_id in self.__cancellations:
            # Cancelled while pending, then refused: the "subscribed" its
            # cancellation waited for will never come, and the owner has
            # already let it go.
            self.__cancellations.discard(sub_id)

            return

        pending = next(
            (
                pending
                for pending in self.__pendings
                if pending["subId"] == sub_id
            ),
            None,
        )

        if pending is None:
            return

        self.__pendings.remove(pending)

        channel = cast(str | None, pending.get("channel"))

        code, msg = message.get("code"), message.get("msg")

        self.__logger.error(
            f"Bitfinex rejected subscription {sub_id!r} to channel "
            f"{channel!r} (code {code}: {msg}): it is dropped and will not "
            "be resent."
        )

        self.__event_emitter.emit(
            "error",
            SubscriptionRejectedError(sub_id, channel, code, msg, raw=message),
        )

    async def __on_subscribed(self, message: dict[str, Any]) -> None:
        chan_id = cast(int, message["chan_id"])

        sub_id = cast(str, message["sub_id"])

        self.__pendings = [
            pending for pending in self.__pendings if pending["subId"] != sub_id
        ]

        if sub_id in self.__cancellations:
            # Unsubscribed while still pending. The subscribe frame was
            # already on the wire, so the server opened the channel anyway -
            # and this confirmation is the first moment a chan_id exists to
            # close it with. Without this the channel streams forever into a
            # consumer that believes it cancelled the subscription.
            self.__cancellations.discard(sub_id)

            await self._websocket.send(
                message=json.dumps({"event": "unsubscribe", "chanId": chan_id})
            )

            return

        subscription = cast(
            Subscription,
            _strip(message, keys=["chan_id", "event", "pair", "currency"]),
        )

        self.__subscriptions[chan_id] = subscription

        self.__event_emitter.emit("subscribed", subscription)

    async def __recover_state(self) -> None:
        # A cancellation waits for a confirmation that can only arrive on the
        # socket that has just gone; the pending it referred to was dropped
        # when it was recorded, so nothing re-requests it either.
        self.__cancellations.clear()

        # Managed books belong to the socket that has just gone: each one is
        # rebuilt from the snapshot its resubscription brings.
        self.__handler.forget_order_books()

        # Every confirmed subscription becomes pending BEFORE anything is
        # sent. The server can hang up mid-recovery (20051, maintenance): a
        # subscription popped and not yet re-sent was lost for good, while a
        # pending one is re-sent on the next restart until it is confirmed.
        for chan_id in list(self.__subscriptions.keys()):
            subscription: dict[str, Any] = dict(
                self.__subscriptions.pop(chan_id)
            )

            self.__pendings.append(
                _subscribe_frame(
                    cast(str, subscription.pop("channel")),
                    cast(str, subscription.pop("sub_id")),
                    **subscription,
                )
            )

        for pending in list(self.__pendings):
            await self._websocket.send(message=json.dumps(pending))

        await self.__set_config(self.__conf_flags)

    async def __set_config(self, flags: int) -> None:
        await self._websocket.send(
            json.dumps({"event": "conf", "flags": flags})
        )

    @Connection._require_websocket_connection  # type: ignore[arg-type]
    async def subscribe(
        self, channel: str, sub_id: str | None = None, **kwargs: Any
    ) -> None:
        subscription = _subscribe_frame(channel, sub_id, **kwargs)

        self.__pendings.append(subscription)

        await self._websocket.send(message=json.dumps(subscription))

    @Connection._require_websocket_connection
    async def unsubscribe(self, sub_id: str) -> None:
        for pending in self.__pendings:
            if pending["subId"] == sub_id:
                # No chan_id exists yet, so there is nothing to unsubscribe
                # from: drop the request here and close the channel the moment
                # the server confirms it (see __on_subscribed).
                self.__pendings.remove(pending)

                self.__cancellations.add(sub_id)

                return

        for chan_id, subscription in list(self.__subscriptions.items()):
            if subscription["sub_id"] == sub_id:
                unsubscription = {"event": "unsubscribe", "chanId": chan_id}

                del self.__subscriptions[chan_id]

                self.__handler.forget_order_books([sub_id])

                await self._websocket.send(message=json.dumps(unsubscription))

    @Connection._require_websocket_connection
    async def resubscribe(self, sub_id: str) -> None:
        # Only confirmed subscriptions are reissued. A pending one is already
        # being established and its frame has not been answered yet: sending
        # it again would open two channels under a single sub_id.
        for subscription in list(self.__subscriptions.values()):
            if subscription["sub_id"] == sub_id:
                await self.unsubscribe(sub_id)

                await self.subscribe(**subscription)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        # Works in any state: a bucket between sockets (its supervisor asleep,
        # or mid-handshake) must still be told to stay down.
        self._closing = True

        if self.open:
            await self._websocket.close(code, reason)

    def has(self, sub_id: str) -> bool:
        # `ids` counts pendings, so a duplicate `subscribe` is refused from the
        # instant the frame is sent. `has` counted only confirmed ones, which
        # left a sub_id that was simultaneously "taken" (SubIdError) and
        # "unknown" (UnknownSubscriptionError) - unusable and uncancellable.
        # The window is not a few milliseconds either: __recover_state moves
        # EVERY subscription back to pending, so after each reconnection the
        # whole set is unreachable until the server has confirmed it.
        if any(pending["subId"] == sub_id for pending in self.__pendings):
            return True

        return any(
            subscription["sub_id"] == sub_id
            for subscription in self.__subscriptions.values()
        )

    def order_book(self, sub_id: str) -> ManagedOrderBook | None:
        """A copy of the managed book of `sub_id` (manage_order_books)."""
        return self.__handler.order_book(sub_id)

    def _uptime(self) -> float:
        """Seconds since the last socket opened (or, once it is gone, until
        now): what the supervisor reads right after it dropped."""
        return time.monotonic() - self._opened_at - self._silent_for

    async def wait(self) -> None:
        async with self.__condition:
            await self.__condition.wait_for(lambda: self.open)
