import logging
from typing import Any

from pyee.base import EventEmitter

from bfxapi.types import serializers
from bfxapi.types.labeler import decimal_mode_scope
from bfxapi.websocket.order_book import ChecksumMismatch, ManagedOrderBook
from bfxapi.websocket.subscriptions import (
    Book,
    Candles,
    Status,
    Subscription,
    Ticker,
    Trades,
)

_CHECKSUM = "cs"

_LOGGER = logging.getLogger(__name__)

_TRADE_EVENTS: dict[str, str] = {
    "te": "t_trade_execution",
    "tu": "t_trade_execution_update",
    "fte": "f_trade_execution",
    "ftu": "f_trade_execution_update",
}


class PublicChannelsHandler:
    def __init__(
        self,
        event_emitter: EventEmitter,
        *,
        decimal_mode: bool | None = None,
        manage_order_books: bool = False,
    ) -> None:
        self.__event_emitter = event_emitter
        self.__decimal_mode = decimal_mode
        self.__manage_order_books = manage_order_books
        # sub_id -> book; only ever filled with manage_order_books=True.
        self.__order_books: dict[str, ManagedOrderBook] = {}
        self.__unmanaged: set[str] = set()

    def order_book(self, sub_id: str) -> ManagedOrderBook | None:
        """A copy of the managed book of `sub_id`, None if there is none."""
        book = self.__order_books.get(sub_id)

        return book.copy() if book is not None else None

    def forget_order_books(self, sub_ids: list[str] | None = None) -> None:
        """Drop the managed books of `sub_ids` (all of them with None)."""
        if sub_ids is None:
            self.__order_books.clear()
            self.__unmanaged.clear()
            return

        for sub_id in sub_ids:
            self.__order_books.pop(sub_id, None)
            self.__unmanaged.discard(sub_id)

    def handle(self, subscription: Subscription, stream: list[Any]) -> None:
        # Parse under the owning client's decimal mode, not a global one.
        with decimal_mode_scope(self.__decimal_mode):
            self.__dispatch(subscription, stream)

    def __dispatch(self, subscription: Subscription, stream: list[Any]) -> None:
        if subscription["channel"] == "ticker":
            self.__ticker_channel_handler(subscription, stream)
        elif subscription["channel"] == "trades":
            self.__trades_channel_handler(subscription, stream)
        elif subscription["channel"] == "book":
            if self.__manage_order_books:
                self.__guarded_manage_order_book(subscription, stream)

            if stream[0] == _CHECKSUM:
                self.__checksum_handler(subscription, stream[1])
            else:
                if subscription["prec"] != "R0":
                    self.__book_channel_handler(subscription, stream)
                else:
                    self.__raw_book_channel_handler(subscription, stream)
        elif subscription["channel"] == "candles":
            self.__candles_channel_handler(subscription, stream)
        elif subscription["channel"] == "status":
            self.__status_channel_handler(subscription, stream)

    def __ticker_channel_handler(
        self, subscription: Ticker, stream: list[Any]
    ) -> None:
        if subscription["symbol"].startswith("t"):
            self.__event_emitter.emit(
                "t_ticker_update",
                subscription,
                serializers.TradingPairTicker.parse(*stream[0]),
            )
            return

        if subscription["symbol"].startswith("f"):
            self.__event_emitter.emit(
                "f_ticker_update",
                subscription,
                serializers.FundingCurrencyTicker.parse(*stream[0]),
            )
            return

    def __trades_channel_handler(
        self, subscription: Trades, stream: list[Any]
    ) -> None:
        if isinstance(stream[0], str) and (event := stream[0]) in _TRADE_EVENTS:
            if subscription["symbol"].startswith("t"):
                self.__event_emitter.emit(
                    _TRADE_EVENTS[event],
                    subscription,
                    serializers.TradingPairTrade.parse(*stream[1]),
                )
                return

            if subscription["symbol"].startswith("f"):
                self.__event_emitter.emit(
                    _TRADE_EVENTS[event],
                    subscription,
                    serializers.FundingCurrencyTrade.parse(*stream[1]),
                )
                return

        if subscription["symbol"].startswith("t"):
            self.__event_emitter.emit(
                "t_trades_snapshot",
                subscription,
                [
                    serializers.TradingPairTrade.parse(*sub_stream)
                    for sub_stream in stream[0]
                ],
            )
            return

        if subscription["symbol"].startswith("f"):
            self.__event_emitter.emit(
                "f_trades_snapshot",
                subscription,
                [
                    serializers.FundingCurrencyTrade.parse(*sub_stream)
                    for sub_stream in stream[0]
                ],
            )
            return

    def __book_channel_handler(
        self, subscription: Book, stream: list[Any]
    ) -> None:
        if subscription["symbol"].startswith("t"):
            if all(isinstance(sub_stream, list) for sub_stream in stream[0]):
                self.__event_emitter.emit(
                    "t_book_snapshot",
                    subscription,
                    [
                        serializers.TradingPairBook.parse(*sub_stream)
                        for sub_stream in stream[0]
                    ],
                )
                return

            self.__event_emitter.emit(
                "t_book_update",
                subscription,
                serializers.TradingPairBook.parse(*stream[0]),
            )
            return

        if subscription["symbol"].startswith("f"):
            if all(isinstance(sub_stream, list) for sub_stream in stream[0]):
                self.__event_emitter.emit(
                    "f_book_snapshot",
                    subscription,
                    [
                        serializers.FundingCurrencyBook.parse(*sub_stream)
                        for sub_stream in stream[0]
                    ],
                )
                return

            self.__event_emitter.emit(
                "f_book_update",
                subscription,
                serializers.FundingCurrencyBook.parse(*stream[0]),
            )
            return

    def __raw_book_channel_handler(
        self, subscription: Book, stream: list[Any]
    ) -> None:
        if subscription["symbol"].startswith("t"):
            if all(isinstance(sub_stream, list) for sub_stream in stream[0]):
                self.__event_emitter.emit(
                    "t_raw_book_snapshot",
                    subscription,
                    [
                        serializers.TradingPairRawBook.parse(*sub_stream)
                        for sub_stream in stream[0]
                    ],
                )
                return

            self.__event_emitter.emit(
                "t_raw_book_update",
                subscription,
                serializers.TradingPairRawBook.parse(*stream[0]),
            )
            return

        if subscription["symbol"].startswith("f"):
            if all(isinstance(sub_stream, list) for sub_stream in stream[0]):
                self.__event_emitter.emit(
                    "f_raw_book_snapshot",
                    subscription,
                    [
                        serializers.FundingCurrencyRawBook.parse(*sub_stream)
                        for sub_stream in stream[0]
                    ],
                )
                return

            self.__event_emitter.emit(
                "f_raw_book_update",
                subscription,
                serializers.FundingCurrencyRawBook.parse(*stream[0]),
            )
            return

    def __candles_channel_handler(
        self, subscription: Candles, stream: list[Any]
    ) -> None:
        if all(isinstance(sub_stream, list) for sub_stream in stream[0]):
            self.__event_emitter.emit(
                "candles_snapshot",
                subscription,
                [
                    serializers.Candle.parse(*sub_stream)
                    for sub_stream in stream[0]
                ],
            )
            return

        self.__event_emitter.emit(
            "candles_update", subscription, serializers.Candle.parse(*stream[0])
        )

    def __status_channel_handler(
        self, subscription: Status, stream: list[Any]
    ) -> None:
        if subscription["key"].startswith("deriv:"):
            self.__event_emitter.emit(
                "derivatives_status_update",
                subscription,
                serializers.DerivativesStatus.parse(*stream[0]),
            )
            return

        if subscription["key"].startswith("liq:"):
            # A frame can carry several liquidations (a cascade): one event
            # per entry, never only the first.
            for entry in stream[0]:
                self.__event_emitter.emit(
                    "liquidation_feed_update",
                    subscription,
                    serializers.Liquidation.parse(*entry),
                )
            return

    def __guarded_manage_order_book(
        self, subscription: Book, stream: list[Any]
    ) -> None:
        """Book keeping never breaks the frame's normal events.

        A failure (an entry the book cannot read, say) is logged with its
        traceback, the book is dropped until its next snapshot (an unknown
        state is never verified), and ``checksum-mismatch`` fires with
        ``reason="book-error"`` so the consumer resyncs. The caller then
        goes on to the frame's usual events either way.
        """
        try:
            self.__manage_order_book(subscription, stream)
        except Exception:
            sub_id, symbol = subscription["sub_id"], subscription["symbol"]

            _LOGGER.exception(
                f"Managed order book {sub_id!r} ({symbol}) failed on a frame: "
                "dropped until its next snapshot; resubscribe to resync."
            )

            self.__order_books.pop(sub_id, None)

            self.__event_emitter.emit(
                "checksum-mismatch",
                subscription,
                ChecksumMismatch(symbol, None, None, reason="book-error"),
            )

    def __manage_order_book(
        self, subscription: Book, stream: list[Any]
    ) -> None:
        """Keep the subscription's book and check it against every `cs`.

        Fed the frames as decoded (before any Decimal conversion), so the
        checksum hashes the numbers Bitfinex sent. A mismatch emits
        ``checksum-mismatch`` on every checksum that disagrees, until the
        consumer resyncs (``resubscribe``): the next snapshot replaces the
        book.
        """
        sub_id, symbol = subscription["sub_id"], subscription["symbol"]

        if stream[0] == _CHECKSUM:
            book = self.__order_books.get(sub_id)

            if book is not None and (mismatch := book.verify(stream[1])):
                _LOGGER.warning(
                    f"Order book checksum mismatch on {symbol} (sub_id "
                    f"{sub_id!r}): expected {mismatch.expected}, computed "
                    f"{mismatch.computed}; resubscribe to resync."
                )

                self.__event_emitter.emit(
                    "checksum-mismatch", subscription, mismatch
                )
            return

        if all(isinstance(entry, list) for entry in stream[0]):
            try:
                book = ManagedOrderBook(symbol, subscription["prec"])
            except ValueError as error:
                if sub_id not in self.__unmanaged:
                    self.__unmanaged.add(sub_id)

                    _LOGGER.warning(f"Book {sub_id!r} is not managed: {error}")
                return

            book.snapshot(stream[0])

            self.__order_books[sub_id] = book
            return

        if (book := self.__order_books.get(sub_id)) is not None:
            book.update(stream[0])

    def __checksum_handler(self, subscription: Book, value: int) -> None:
        self.__event_emitter.emit("checksum", subscription, value & 0xFFFFFFFF)
