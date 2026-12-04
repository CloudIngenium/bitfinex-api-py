import warnings
from decimal import Decimal
from typing import Any, Literal, cast

from bfxapi._utils.json_encoder import _NonFiniteNumber, _plain_decimal
from bfxapi.rest._interface import Interface
from bfxapi.rest._limits import _PACKAGE_DIR, clamp_limit
from bfxapi.rest.exceptions import (
    EmptyCalcReplyWarning,
    EmptyLastReplyError,
    IgnoredLastParamWarning,
    NonFiniteNumberError,
    UnexpectedReplyError,
)
from bfxapi.types import (
    Candle,
    DerivativesStatus,
    FundingCurrencyBook,
    FundingCurrencyRawBook,
    FundingCurrencyTicker,
    FundingCurrencyTrade,
    FundingMarketAveragePrice,
    FundingStatistic,
    FxRate,
    Leaderboard,
    Liquidation,
    PairInfo,
    PlatformStatus,
    Statistic,
    TickersHistory,
    TradingMarketAveragePrice,
    TradingPairBook,
    TradingPairRawBook,
    TradingPairTicker,
    TradingPairTrade,
    Vasp,
    serializers,
)

# Number of price points a book reply may hold: docs.bitfinex.com/reference/
# rest-public-book lists "1", "25", "100", "250" (read 2026-12-02).
_BookLength = Literal[1, 25, 100, 250]


def _candle_key(
    tf: str,
    symbol: str,
    period: int | None,
    aggregation: int | None,
    period_start: int | None,
    period_end: int | None,
) -> str:
    """Build the ``trade:<tf>:<symbol>[:selector]`` candle key.

    Bitfinex accepts two funding selector forms: a single period (``:p30``) or
    an aggregate over a range (``:a30:p2:p30``). The aggregate form needs all
    three values — an aggregation without a range yields a key the API answers
    with an empty array, so raise instead of issuing it.
    """
    key = f"trade:{tf}:{symbol}"

    if aggregation is not None:
        if period_start is None or period_end is None:
            raise ValueError(
                "aggregation requires both period_start and period_end"
            )
        return f"{key}:a{aggregation}:p{period_start}:p{period_end}"

    if period is not None:
        return f"{key}:p{period}"

    return key


def _query_value(value: str | int | float | Decimal) -> str:
    # str() would send 0.00001 as "1e-05"; floats and Decimals go out as
    # plain decimals instead. Strings, ints and bools keep their str().
    if isinstance(value, float | Decimal):
        try:
            return _plain_decimal(value)
        except _NonFiniteNumber as e:
            raise NonFiniteNumberError(str(e), value=e.value) from e
    return str(value)


def _query(**values: str | int | float | Decimal | None) -> dict[str, str]:
    """Query-string params: None dropped, numbers sent as plain decimals.

    Raises NonFiniteNumberError (a RequestParameterError and a ValueError)
    for a NaN or infinite float/Decimal, before any request.
    """
    return {
        key: _query_value(value)
        for key, value in values.items()
        if value is not None
    }


def _last_row(path: str, data: Any) -> list[Any]:
    """The single row a ``.../last`` section returns.

    Bitfinex answers ``/last`` for an unknown or empty key (a misspelt
    symbol, a funding candle without a period selector) with HTTP 200 and
    the body ``null``, where ``/hist`` answers ``[]``. Raises
    `EmptyLastReplyError` (still a `TypeError`, and an
    `UnexpectedReplyError`) for ``null`` or ``[]``, and
    `UnexpectedReplyError` for any other non-list reply, instead of an
    error from unpacking it that names no endpoint.
    """
    if data is None or data == []:
        raise EmptyLastReplyError(
            f"{path}: expected a row, got {data!r} (unknown or empty key)",
            raw=data,
        )
    if not isinstance(data, list):
        raise UnexpectedReplyError(
            f"{path}: expected a row, got {type(data).__name__}",
            raw=data,
        )
    return data


def _warn_nothing_filled(symbol: str, filled: Any) -> None:
    """Warn when ``calc/trade/avg`` filled nothing.

    Bitfinex answers ``[0, 0]`` with HTTP 200 for an unknown symbol
    (checked 2026-12-04 with ``tNOPEXX`` and ``fNOPE``) or a book with
    nothing to fill; the average it carries is not usable.
    """
    if filled == 0:
        warnings.warn(
            f"calc/trade/avg: Bitfinex filled nothing for {symbol!r} (an "
            f"unknown symbol, or an empty book); the average is not usable",
            EmptyCalcReplyWarning,
            stacklevel=2,
            skip_file_prefixes=(_PACKAGE_DIR,),
        )


def _warn_ignored_last_params(method: str, params: dict[str, Any]) -> None:
    """Warn that ``/last`` ignores the range arguments a caller passed.

    Bitfinex answers ``.../last`` with the latest row whatever ``sort``,
    ``start``, ``end`` or ``limit`` say (checked 2026-12-04: ``start`` and
    ``end`` in 2023 still return the current candle). They are still sent,
    so the request does not change; they will be removed in a future major
    version. Use the matching ``..._hist`` method for a range.
    """
    given = [name for name, value in params.items() if value is not None]
    if given:
        names = (
            given[0]
            if len(given) == 1
            else f"{', '.join(given[:-1])} and {given[-1]}"
        )
        warnings.warn(
            f"{method}: {names} {'is' if len(given) == 1 else 'are'} "
            f"ignored by Bitfinex on /last (it always returns the latest "
            f"row); {'this argument' if len(given) == 1 else 'these arguments'}"
            f" will be removed in a future major version; use "
            f"{method.removesuffix('_last')}_hist for a range",
            IgnoredLastParamWarning,
            stacklevel=2,
            skip_file_prefixes=(_PACKAGE_DIR,),
        )


class RestPublicEndpoints(Interface):
    """Public (unauthenticated) REST endpoints.

    Built through ``Client``, every call parses under that Client's
    ``decimal_mode``. Constructed directly with ``decimal_mode=None`` (the
    default), the group sets no decimal-mode scope of its own: each call
    parses under whatever scope is active where it is made. Called from a
    handler of a WebSocket data event (channel updates and account events,
    which the WebSocket handlers emit inside their own
    ``decimal_mode_scope``), that is the emitting Client's ``decimal_mode``;
    an async handler inherits it too, but work handed to an executor does
    not. Called from a lifecycle event (``open``, ``authenticated``,
    ``subscribed``, ``disconnected``, ...) or anywhere else, it is the
    process-wide default from ``set_decimal_mode``. Pass
    ``decimal_mode=True/False`` to pin it.
    """

    def conf(self, config: str) -> Any:
        return self._m.get(f"conf/{config}")[0]

    def get_platform_status(self) -> PlatformStatus:
        return serializers.PlatformStatus.parse(*self._m.get("platform/status"))

    def get_pairs_info(
        self, *, include_futures: bool = True
    ) -> dict[str, PairInfo]:
        """Trading-pair metadata from ``pub:info:pair``.

        Carries each pair's minimum and maximum order size, its margin
        requirements and — since the 2026-09-23 API update — the timestamp
        of its first trade.

        :param include_futures: also request ``pub:info:pair:futures``.
        :return: pair symbol (e.g. ``"BTCUSD"``) mapped to its PairInfo.
        """
        config = "pub:info:pair"

        if include_futures:
            config += ",pub:info:pair:futures"

        blocks = cast(list[list[Any]], self._m.get(f"conf/{config}"))

        return {
            cast(str, sub_data[0]): serializers.PairInfo.parse(*sub_data)
            for block in blocks
            for sub_data in block
        }

    def get_tickers(
        self, symbols: list[str]
    ) -> dict[str, TradingPairTicker | FundingCurrencyTicker]:
        data = self._m.get("tickers", params={"symbols": ",".join(symbols)})

        parsers = {
            "t": serializers.TradingPairTicker.parse,
            "f": serializers.FundingCurrencyTicker.parse,
        }

        return {
            symbol: cast(
                TradingPairTicker | FundingCurrencyTicker,
                parsers[symbol[0]](*sub_data),
            )
            for sub_data in data
            if (symbol := sub_data.pop(0))
        }

    def get_t_tickers(
        self, symbols: list[str] | Literal["ALL"]
    ) -> dict[str, TradingPairTicker]:
        if isinstance(symbols, str) and symbols == "ALL":
            return {
                symbol: cast(TradingPairTicker, sub_data)
                for symbol, sub_data in self.get_tickers(["ALL"]).items()
                if symbol.startswith("t")
            }

        data = self.get_tickers(list(symbols))

        return cast(dict[str, TradingPairTicker], data)

    def get_f_tickers(
        self, symbols: list[str] | Literal["ALL"]
    ) -> dict[str, FundingCurrencyTicker]:
        if isinstance(symbols, str) and symbols == "ALL":
            return {
                symbol: cast(FundingCurrencyTicker, sub_data)
                for symbol, sub_data in self.get_tickers(["ALL"]).items()
                if symbol.startswith("f")
            }

        data = self.get_tickers(list(symbols))

        return cast(dict[str, FundingCurrencyTicker], data)

    def get_t_ticker(self, symbol: str) -> TradingPairTicker:
        return serializers.TradingPairTicker.parse(
            *self._m.get(f"ticker/{symbol}")
        )

    def get_f_ticker(self, symbol: str) -> FundingCurrencyTicker:
        return serializers.FundingCurrencyTicker.parse(
            *self._m.get(f"ticker/{symbol}")
        )

    def get_tickers_history(
        self,
        symbols: list[str],
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[TickersHistory]:
        return [
            serializers.TickersHistory.parse(*sub_data)
            for sub_data in self._m.get(
                "tickers/hist",
                params={
                    "symbols": ",".join(symbols),
                    "start": start,
                    "end": end,
                    "limit": clamp_limit("get_tickers_history", limit),
                },
            )
        ]

    def get_t_trades(
        self,
        pair: str,
        *,
        limit: int | None = None,
        start: str | None = None,
        end: str | None = None,
        sort: int | None = None,
    ) -> list[TradingPairTrade]:
        params = {
            "limit": clamp_limit("get_t_trades", limit),
            "start": start,
            "end": end,
            "sort": sort,
        }
        data = self._m.get(f"trades/{pair}/hist", params=params)
        return [
            serializers.TradingPairTrade.parse(*sub_data) for sub_data in data
        ]

    def get_f_trades(
        self,
        currency: str,
        *,
        limit: int | None = None,
        start: str | None = None,
        end: str | None = None,
        sort: int | None = None,
    ) -> list[FundingCurrencyTrade]:
        params = {
            "limit": clamp_limit("get_f_trades", limit),
            "start": start,
            "end": end,
            "sort": sort,
        }
        data = self._m.get(f"trades/{currency}/hist", params=params)
        return [
            serializers.FundingCurrencyTrade.parse(*sub_data)
            for sub_data in data
        ]

    def get_t_book(
        self,
        pair: str,
        precision: Literal["P0", "P1", "P2", "P3", "P4"],
        *,
        len: _BookLength | None = None,
    ) -> list[TradingPairBook]:
        return [
            serializers.TradingPairBook.parse(*sub_data)
            for sub_data in self._m.get(
                f"book/{pair}/{precision}", params={"len": len}
            )
        ]

    def get_f_book(
        self,
        currency: str,
        precision: Literal["P0", "P1", "P2", "P3", "P4"],
        *,
        len: _BookLength | None = None,
    ) -> list[FundingCurrencyBook]:
        return [
            serializers.FundingCurrencyBook.parse(*sub_data)
            for sub_data in self._m.get(
                f"book/{currency}/{precision}", params={"len": len}
            )
        ]

    def get_t_raw_book(
        self, pair: str, *, len: _BookLength | None = None
    ) -> list[TradingPairRawBook]:
        return [
            serializers.TradingPairRawBook.parse(*sub_data)
            for sub_data in self._m.get(f"book/{pair}/R0", params={"len": len})
        ]

    def get_f_raw_book(
        self, currency: str, *, len: _BookLength | None = None
    ) -> list[FundingCurrencyRawBook]:
        return [
            serializers.FundingCurrencyRawBook.parse(*sub_data)
            for sub_data in self._m.get(
                f"book/{currency}/R0", params={"len": len}
            )
        ]

    def get_stats_hist(
        self,
        resource: str,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Statistic]:
        limit = clamp_limit("get_stats_hist", limit)
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        data = self._m.get(f"stats1/{resource}/hist", params=params)
        return [serializers.Statistic.parse(*sub_data) for sub_data in data]

    def get_stats_last(
        self,
        resource: str,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> Statistic:
        """Latest statistic row. ``sort``, ``start``, ``end`` and ``limit``
        are ignored by Bitfinex and deprecated (`IgnoredLastParamWarning`);
        use :meth:`get_stats_hist` for a range."""
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        _warn_ignored_last_params("get_stats_last", params)
        params["limit"] = clamp_limit("get_stats_last", limit)
        path = f"stats1/{resource}/last"
        data = self._m.get(path, params=params)
        return serializers.Statistic.parse(*_last_row(path, data))

    def get_candles_hist(
        self,
        symbol: str,
        tf: str = "1m",
        *,
        period: int | None = None,
        aggregation: int | None = None,
        period_start: int | None = None,
        period_end: int | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Candle]:
        """Historical candles.

        Funding symbols need a period selector appended to the candle key.
        Pass ``period`` for a single period, or ``aggregation`` together with
        ``period_start``/``period_end`` for an aggregated range — do not splice
        the suffix into ``symbol`` yourself. Bitfinex answers a malformed
        selector with an empty array rather than an error, so a typo here is
        indistinguishable from "no data". (``/last`` answers ``null``
        instead; :meth:`get_candles_last` raises `EmptyLastReplyError`.)
        """
        key = _candle_key(
            tf, symbol, period, aggregation, period_start, period_end
        )
        limit = clamp_limit("get_candles_hist", limit)
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        data = self._m.get(f"candles/{key}/hist", params=params)
        return [serializers.Candle.parse(*sub_data) for sub_data in data]

    def get_candles_last(
        self,
        symbol: str,
        tf: str = "1m",
        *,
        period: int | None = None,
        aggregation: int | None = None,
        period_start: int | None = None,
        period_end: int | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> Candle:
        """Most recent candle. See :meth:`get_candles_hist` for the period
        selector arguments. ``sort``, ``start``, ``end`` and ``limit`` are
        ignored by Bitfinex and deprecated (`IgnoredLastParamWarning`); use
        :meth:`get_candles_hist` for a range.

        Raises `EmptyLastReplyError` (a `TypeError` and an
        `UnexpectedReplyError`) when Bitfinex answers ``null``: an unknown
        symbol, or a funding candle without a period selector."""
        key = _candle_key(
            tf, symbol, period, aggregation, period_start, period_end
        )
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        _warn_ignored_last_params("get_candles_last", params)
        params["limit"] = clamp_limit("get_candles_last", limit)
        path = f"candles/{key}/last"
        data = self._m.get(path, params=params)
        return serializers.Candle.parse(*_last_row(path, data))

    def get_derivatives_status(
        self, keys: list[str] | Literal["ALL"]
    ) -> dict[str, DerivativesStatus]:
        if keys == "ALL":
            params = {"keys": "ALL"}
        else:
            params = {"keys": ",".join(keys)}

        data = self._m.get("status/deriv", params=params)

        return {
            key: serializers.DerivativesStatus.parse(*sub_data)
            for sub_data in data
            if (key := sub_data.pop(0))
        }

    def get_derivatives_status_history(
        self,
        key: str,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[DerivativesStatus]:
        limit = clamp_limit("get_derivatives_status_history", limit)
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        data = self._m.get(f"status/deriv/{key}/hist", params=params)
        return [
            serializers.DerivativesStatus.parse(*sub_data) for sub_data in data
        ]

    def get_liquidations(
        self,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Liquidation]:
        limit = clamp_limit("get_liquidations", limit)
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        data = self._m.get("liquidations/hist", params=params)
        # Each row wraps a list of liquidations; keep every entry.
        return [
            serializers.Liquidation.parse(*entry)
            for sub_data in data
            for entry in sub_data
        ]

    def get_seed_candles(
        self,
        symbol: str,
        tf: str = "1m",
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Candle]:
        return self.get_candles_hist(
            symbol, tf, sort=sort, start=start, end=end, limit=limit
        )

    def get_leaderboards_hist(
        self,
        resource: str,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Leaderboard]:
        limit = clamp_limit("get_leaderboards_hist", limit)
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        data = self._m.get(f"rankings/{resource}/hist", params=params)
        return [serializers.Leaderboard.parse(*sub_data) for sub_data in data]

    def get_leaderboards_last(
        self,
        resource: str,
        *,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> Leaderboard:
        """Latest leaderboard row. ``sort``, ``start``, ``end`` and
        ``limit`` are ignored by Bitfinex and deprecated
        (`IgnoredLastParamWarning`); use :meth:`get_leaderboards_hist` for a
        range."""
        params = {"sort": sort, "start": start, "end": end, "limit": limit}
        _warn_ignored_last_params("get_leaderboards_last", params)
        params["limit"] = clamp_limit("get_leaderboards_last", limit)
        path = f"rankings/{resource}/last"
        data = self._m.get(path, params=params)
        return serializers.Leaderboard.parse(*_last_row(path, data))

    def get_funding_stats(
        self,
        symbol: str,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingStatistic]:
        limit = clamp_limit("get_funding_stats", limit)
        params = {"start": start, "end": end, "limit": limit}
        data = self._m.get(f"funding/stats/{symbol}/hist", params=params)
        return [
            serializers.FundingStatistic.parse(*sub_data) for sub_data in data
        ]

    def get_trading_market_average_price(
        self,
        symbol: str,
        amount: str | float | Decimal,
        *,
        price_limit: str | float | Decimal | None = None,
    ) -> TradingMarketAveragePrice:
        """Average execution price for a market order of ``amount``.

        ``amount`` in the result is the part the book can fill, which can be
        less than asked. Bitfinex answers ``[0, 0]`` (HTTP 200) for an
        unknown symbol or an empty book; that warns
        (`EmptyCalcReplyWarning`), and ``price_avg`` is then not a price.
        """
        # The docs send these as query-string params, and name the price
        # cap `rate_limit` for trading pairs too.
        result = serializers.TradingMarketAveragePrice.parse(
            *self._m.post(
                "calc/trade/avg",
                params=_query(
                    symbol=symbol, amount=amount, rate_limit=price_limit
                ),
            )
        )
        _warn_nothing_filled(symbol, result.amount)
        return result

    def get_funding_market_average_price(
        self,
        symbol: str,
        amount: str | float | Decimal,
        period: int,
        *,
        rate_limit: str | float | Decimal | None = None,
    ) -> FundingMarketAveragePrice:
        """Average rate for a funding order of ``amount``; as
        :meth:`get_trading_market_average_price`, a ``[0, 0]`` answer
        (unknown currency or empty book) warns (`EmptyCalcReplyWarning`) and
        ``rate_avg`` is then not a rate."""
        result = serializers.FundingMarketAveragePrice.parse(
            *self._m.post(
                "calc/trade/avg",
                params=_query(
                    symbol=symbol,
                    amount=amount,
                    period=period,
                    rate_limit=rate_limit,
                ),
            )
        )
        _warn_nothing_filled(symbol, result.amount)
        return result

    def get_fx_rate(self, ccy1: str, ccy2: str) -> FxRate:
        """Exchange rate from ``ccy1`` to ``ccy2``.

        Currency codes are case-sensitive (``"BTC"``, not ``"btc"``).
        Bitfinex answers ``[null]`` (HTTP 200) for an unknown or
        lowercase code; that warns (`EmptyCalcReplyWarning`) and
        ``current_rate`` is ``None``, although it is typed ``float``.
        """
        result = serializers.FxRate.parse(
            *self._m.post("calc/fx", body={"ccy1": ccy1, "ccy2": ccy2})
        )
        if result.current_rate is None:
            warnings.warn(
                f"calc/fx: Bitfinex returned no rate for {ccy1!r} -> "
                f"{ccy2!r} (an unknown currency, or a lowercase code: codes "
                f"are case-sensitive); current_rate is None",
                EmptyCalcReplyWarning,
                stacklevel=2,
                skip_file_prefixes=(_PACKAGE_DIR,),
            )
        return result

    def get_vasps(self) -> list[Vasp]:
        """Virtual asset service providers known to Bitfinex.

        Public, unauthenticated. Pick the destination provider here for a
        Travel Rule withdrawal: its ``id`` (a DID) is ``vasp_did`` and its
        ``name`` is ``vasp_name`` in ``submit_wallet_withdrawal``.

        Each row is an object with a string ``id`` and ``name``; other keys
        are ignored. A row without them is skipped with a `UserWarning`
        naming its index. Raises `UnexpectedReplyError` (a `ValueError`)
        when the reply is not a list, or is a non-empty list in which no
        row parses.
        """
        data = self._m.get("ext/vasps")

        if not isinstance(data, list):
            raise UnexpectedReplyError(
                f"ext/vasps: expected a list, got {type(data).__name__}",
                raw=data,
            )

        vasps: list[Vasp] = []
        for index, row in enumerate(data):
            if not (
                isinstance(row, dict)
                and isinstance(row.get("id"), str)
                and isinstance(row.get("name"), str)
            ):
                warnings.warn(
                    f"ext/vasps: skipped row {index}: expected an object "
                    f"with string 'id' and 'name', got {row!r}",
                    UserWarning,
                    stacklevel=2,
                    skip_file_prefixes=(_PACKAGE_DIR,),
                )
                continue
            vasps.append(serializers.Vasp.parse(row["id"], row["name"]))

        if data and not vasps:
            raise UnexpectedReplyError(
                f"ext/vasps: none of the {len(data)} rows is an object with "
                "string 'id' and 'name'",
                raw=data,
            )
        return vasps
