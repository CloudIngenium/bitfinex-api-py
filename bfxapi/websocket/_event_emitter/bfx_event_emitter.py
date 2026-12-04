from asyncio import AbstractEventLoop
from collections import defaultdict
from collections.abc import Callable
from typing import Any, TypeVar, overload

from pyee.asyncio import AsyncIOEventEmitter

from bfxapi.websocket.exceptions import UnknownEventError

# A listener, typed so `on` hands back exactly what it was given. pyee 16.1
# stopped exporting its own `Handler` (it is now a per-method type parameter),
# so the library owns this one, with the bound pyee's had.
Handler = TypeVar("Handler", bound=Callable[..., Any])

_ONCE_PER_CONNECTION = [
    "open",
    "authenticated",
    "order_snapshot",
    "position_snapshot",
    "funding_offer_snapshot",
    "funding_credit_snapshot",
    "funding_loan_snapshot",
    "wallet_snapshot",
]

_ONCE_PER_SUBSCRIPTION = [
    "subscribed",
    "t_trades_snapshot",
    "f_trades_snapshot",
    "t_book_snapshot",
    "f_book_snapshot",
    "t_raw_book_snapshot",
    "f_raw_book_snapshot",
    "candles_snapshot",
]

_COMMON = [
    "disconnected",
    # A failure the client recovered from but the consumer must hear about,
    # e.g. a subscription bucket that died and is being restarted.
    "error",
    # Bitfinex info 20060 / 20061: pause activity until maintenance ends.
    "maintenance_start",
    "maintenance_end",
    # A channel heartbeat `[chanId, "hb"]`, which Bitfinex sends every 15 s
    # (docs.bitfinex.com/docs/ws-general, "Heartbeating"). Opt-in: the
    # listener gets the channel's subscription, or None for the account
    # channel (chanId 0).
    "heartbeat",
    "t_ticker_update",
    "f_ticker_update",
    "t_trade_execution",
    "t_trade_execution_update",
    "f_trade_execution",
    "f_trade_execution_update",
    "t_book_update",
    "f_book_update",
    "t_raw_book_update",
    "f_raw_book_update",
    "candles_update",
    "derivatives_status_update",
    "liquidation_feed_update",
    "checksum",
    # Opt-in (manage_order_books=True): a book's local checksum disagreed
    # with Bitfinex's, or the book failed on a frame. The listener gets the
    # subscription and a ChecksumMismatch (symbol, expected, computed,
    # reason; no book data; expected and computed are None when reason is
    # "book-error") and should resync with
    # `resubscribe(subscription["sub_id"])`.
    "checksum-mismatch",
    "order_new",
    "order_update",
    "order_cancel",
    "position_new",
    "position_update",
    "position_close",
    "funding_offer_new",
    "funding_offer_update",
    "funding_offer_cancel",
    "funding_credit_new",
    "funding_credit_update",
    "funding_credit_close",
    "funding_loan_new",
    "funding_loan_update",
    "funding_loan_close",
    "trade_execution",
    "trade_execution_update",
    "funding_trade_execution",
    "funding_trade_execution_update",
    "wallet_update",
    "base_margin_info",
    "symbol_margin_info",
    "funding_info_update",
    "balance_update",
    "notification",
    "on-req-notification",
    "ou-req-notification",
    "oc-req-notification",
    "fon-req-notification",
    "foc-req-notification",
    # An account snapshot (os/ps/ws/fos/fcs/fls) arrived unreadable and was
    # dropped whole: the listener gets a SnapshotDropped (no account data)
    # and should resync, since Bitfinex will not re-send it on this
    # connection.
    "snapshot-dropped",
]


class BfxEventEmitter(AsyncIOEventEmitter):
    _EVENTS = _ONCE_PER_CONNECTION + _ONCE_PER_SUBSCRIPTION + _COMMON

    def __init__(self, loop: AbstractEventLoop | None = None) -> None:
        super().__init__(loop)

        self._connection: list[str] = []

        self._subscriptions: dict[str, list[str]] = defaultdict(lambda: [])

    def reset_connection_scope(self) -> None:
        """Re-arm the once-per-* events for a newly established connection.

        `_ONCE_PER_CONNECTION` and `_ONCE_PER_SUBSCRIPTION` deduplicate
        against ledgers that are only ever appended to, so in practice the
        scope is once per *client*, not once per connection. After the first
        reconnection the client stops delivering `open`, `authenticated` and
        every snapshot - wallet, order, position, funding offer/credit/loan,
        book, candles - while continuing to deliver the updates built on top
        of them.

        That is the worst shape this failure can take: the socket is healthy,
        updates keep arriving, and the consumer applies them to a
        pre-disconnect snapshot it is never told to replace.

        The reconnection re-subscribes under the same sub_id and the server
        answers with a fresh `subscribed` and fresh snapshots, so the
        per-subscription ledger is cleared along with the per-connection one.
        """
        self._connection = []

        self._subscriptions = defaultdict(lambda: [])

    def reset_subscription_scope(self, sub_ids: list[str]) -> None:
        """Re-arm the once-per-subscription events of `sub_ids` only.

        A bucket socket reconnects on its own while the client's socket stays
        up, so the server re-confirms and re-snapshots just that bucket's
        subscriptions; the rest of the ledger must stay untouched.
        """
        for sub_id in sub_ids:
            self._subscriptions.pop(sub_id, None)

    def emit(self, event: str, *args: Any, **kwargs: Any) -> bool:
        if event in _ONCE_PER_CONNECTION:
            if event in self._connection:
                return self._has_listeners(event)

            self._connection += [event]

        if event in _ONCE_PER_SUBSCRIPTION:
            sub_id = args[0]["sub_id"]

            if event in self._subscriptions[sub_id]:
                return self._has_listeners(event)

            self._subscriptions[sub_id] += [event]

        return super().emit(event, *args, **kwargs)

    @overload
    def on(self, event: str) -> Callable[[Handler], Handler]: ...

    @overload
    def on(self, event: str, f: Handler) -> Handler: ...

    def on(
        self, event: str, f: Handler | None = None
    ) -> Handler | Callable[[Handler], Handler]:
        if event not in BfxEventEmitter._EVENTS:
            raise UnknownEventError(
                f"Can't register to unknown event: <{event}> (to get a full "
                "list of available events see https://docs.bitfinex.com/)."
            )

        if f is None:
            return super().on(event)

        return super().on(event, f)

    def _has_listeners(self, event: str) -> bool:
        with self._lock:
            listeners = self._events.get(event)

        return bool(listeners)
