from typing import get_args, get_type_hints
from unittest.mock import MagicMock

import pytest

from bfxapi.rest._interfaces.rest_public_endpoints import (
    RestPublicEndpoints,
    _candle_key,
)
from bfxapi.rest.exceptions import UnexpectedReplyError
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
)
from bfxapi.websocket.subscriptions import Book


def _make_endpoint() -> tuple[RestPublicEndpoints, MagicMock]:
    ep = RestPublicEndpoints("https://api.example.com")
    ep._m = MagicMock()
    return ep, ep._m


class TestPlatformStatus:
    def test_get_platform_status(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [1]
        result = ep.get_platform_status()
        mock_m.get.assert_called_once_with("platform/status")
        assert isinstance(result, PlatformStatus)
        assert result.status == 1


class TestConf:
    def test_conf(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [["BTC", "ETH"]]
        result = ep.conf("pub:list:currency")
        mock_m.get.assert_called_once_with("conf/pub:list:currency")
        assert result == ["BTC", "ETH"]


_SPOT_PAIR_ROW = [
    "BTCUSD",
    [
        1358182043000,
        None,
        None,
        "0.00004",
        "2000.0",
        None,
        None,
        None,
        0.1,
        0.05,
        None,
        None,
    ],
]

_FUTURES_PAIR_ROW = [
    "BTCF0:USTF0",
    [
        1562164542332,
        None,
        None,
        "0.00004",
        "100.0",
        None,
        None,
        None,
        0.01,
        0.005,
    ],
]


class TestPairsInfo:
    def test_get_pairs_info_includes_futures_by_default(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[_SPOT_PAIR_ROW], [_FUTURES_PAIR_ROW]]
        result = ep.get_pairs_info()
        mock_m.get.assert_called_once_with(
            "conf/pub:info:pair,pub:info:pair:futures"
        )
        assert set(result) == {"BTCUSD", "BTCF0:USTF0"}
        assert isinstance(result["BTCUSD"], PairInfo)
        assert result["BTCUSD"].min_order_size == "0.00004"
        assert result["BTCUSD"].first_trade == 1358182043000
        assert result["BTCF0:USTF0"].initial_margin == 0.01

    def test_get_pairs_info_spot_only(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[_SPOT_PAIR_ROW]]
        result = ep.get_pairs_info(include_futures=False)
        mock_m.get.assert_called_once_with("conf/pub:info:pair")
        assert set(result) == {"BTCUSD"}

    def test_get_pairs_info_tolerates_null_first_trade(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                [
                    "AAVE:USD",
                    [
                        None,
                        None,
                        None,
                        "0.02",
                        "5000.0",
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    ],
                ]
            ]
        ]
        result = ep.get_pairs_info(include_futures=False)
        assert result["AAVE:USD"].first_trade is None
        assert result["AAVE:USD"].max_order_size == "5000.0"

    def test_get_pairs_info_empty_blocks(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[], []]
        assert ep.get_pairs_info() == {}


class TestTickers:
    def test_get_tickers_trading(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "tBTCUSD",
                10000,
                1.5,
                10001,
                2.0,
                100,
                0.01,
                10000,
                50000,
                10500,
                9500,
            ]
        ]
        result = ep.get_tickers(["tBTCUSD"])
        mock_m.get.assert_called_once_with(
            "tickers", params={"symbols": "tBTCUSD"}
        )
        assert "tBTCUSD" in result
        assert isinstance(result["tBTCUSD"], TradingPairTicker)

    def test_get_tickers_funding(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "fUSD",
                0.0002,
                0.00025,
                30,
                1000000,
                0.0002,
                2,
                500000,
                0.0001,
                0.0003,
                100000,
                50000,
                0.001,
                0.0,
                None,
                None,
                500000,
            ]
        ]
        result = ep.get_tickers(["fUSD"])
        assert "fUSD" in result
        assert isinstance(result["fUSD"], FundingCurrencyTicker)

    def test_get_t_ticker(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            10000,
            1.5,
            10001,
            2.0,
            100,
            0.01,
            10000,
            50000,
            10500,
            9500,
        ]
        result = ep.get_t_ticker("tBTCUSD")
        mock_m.get.assert_called_once_with("ticker/tBTCUSD")
        assert isinstance(result, TradingPairTicker)

    def test_get_f_ticker(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            0.0002,
            0.00025,
            30,
            1000000,
            0.0002,
            2,
            500000,
            0.0001,
            0.0003,
            100000,
            50000,
            0.001,
            0.0,
            None,
            None,
            500000,
        ]
        result = ep.get_f_ticker("fUSD")
        mock_m.get.assert_called_once_with("ticker/fUSD")
        assert isinstance(result, FundingCurrencyTicker)

    def test_get_t_ticker_exposes_first_trade(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            83724,
            2.07,
            83738,
            1.76,
            -454,
            -0.0053,
            83736,
            1218.39,
            85172,
            83157,
            1358182043000,
        ]
        result = ep.get_t_ticker("tBTCUSD")
        assert result.low == 83157
        assert result.first_trade == 1358182043000

    def test_get_f_ticker_exposes_first_trade(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            0.0003,
            0.00027,
            120,
            17038346.04,
            0.00014,
            2,
            3628970.04,
            -0.00014,
            -0.4839,
            0.00015,
            358211627.47,
            0.00035,
            0.000028,
            None,
            None,
            120625392.51,
            1469734163000,
        ]
        result = ep.get_f_ticker("fUSD")
        assert result.frr_amount_available == 120625392.51
        assert result.first_trade == 1469734163000

    def test_get_tickers_carries_first_trade(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "tBTCUSD",
                10000,
                1.5,
                10001,
                2.0,
                100,
                0.01,
                10000,
                50000,
                10500,
                9500,
                1358182043000,
            ]
        ]
        result = ep.get_tickers(["tBTCUSD"])
        assert result["tBTCUSD"].first_trade == 1358182043000

    def test_get_t_tickers_with_list(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "tBTCUSD",
                10000,
                1.5,
                10001,
                2.0,
                100,
                0.01,
                10000,
                50000,
                10500,
                9500,
            ]
        ]
        result = ep.get_t_tickers(["tBTCUSD"])
        assert "tBTCUSD" in result

    def test_get_f_tickers_with_list(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "fUSD",
                0.0002,
                0.00025,
                30,
                1000000,
                0.0002,
                2,
                500000,
                0.0001,
                0.0003,
                100000,
                50000,
                0.001,
                0.0,
                None,
                None,
                500000,
            ]
        ]
        result = ep.get_f_tickers(["fUSD"])
        assert "fUSD" in result


class TestTickersHistory:
    def test_get_tickers_history(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                "tBTCUSD",
                10000,
                None,
                10001,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                1609459200000,
            ]
        ]
        result = ep.get_tickers_history(["tBTCUSD"])
        mock_m.get.assert_called_once_with(
            "tickers/hist",
            params={
                "symbols": "tBTCUSD",
                "start": None,
                "end": None,
                "limit": None,
            },
        )
        assert len(result) == 1
        assert isinstance(result[0], TickersHistory)


class TestTrades:
    def test_get_t_trades(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[123456, 1609459200000, 0.5, 10000]]
        result = ep.get_t_trades("tBTCUSD")
        mock_m.get.assert_called_once_with(
            "trades/tBTCUSD/hist",
            params={"limit": None, "start": None, "end": None, "sort": None},
        )
        assert len(result) == 1
        assert isinstance(result[0], TradingPairTrade)

    def test_get_f_trades(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[123456, 1609459200000, 1000, 0.0002, 30]]
        result = ep.get_f_trades("fUSD")
        mock_m.get.assert_called_once_with(
            "trades/fUSD/hist",
            params={"limit": None, "start": None, "end": None, "sort": None},
        )
        assert len(result) == 1
        assert isinstance(result[0], FundingCurrencyTrade)

    def test_get_t_trades_with_params(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_t_trades("tBTCUSD", limit=10, sort=-1)
        call_kwargs = mock_m.get.call_args
        assert call_kwargs.kwargs["params"]["limit"] == 10
        assert call_kwargs.kwargs["params"]["sort"] == -1


class TestBook:
    def test_get_t_book(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[10000, 2, 1.5]]
        result = ep.get_t_book("tBTCUSD", "P0")
        mock_m.get.assert_called_once_with(
            "book/tBTCUSD/P0", params={"len": None}
        )
        assert len(result) == 1
        assert isinstance(result[0], TradingPairBook)

    def test_get_f_book(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[0.0002, 30, 2, 1000]]
        result = ep.get_f_book("fUSD", "P0")
        mock_m.get.assert_called_once_with("book/fUSD/P0", params={"len": None})
        assert len(result) == 1
        assert isinstance(result[0], FundingCurrencyBook)

    def test_get_t_raw_book(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[12345, 10000, 1.5]]
        result = ep.get_t_raw_book("tBTCUSD")
        mock_m.get.assert_called_once_with(
            "book/tBTCUSD/R0", params={"len": None}
        )
        assert len(result) == 1
        assert isinstance(result[0], TradingPairRawBook)

    def test_get_f_raw_book(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[12345, 30, 0.0002, 1000]]
        result = ep.get_f_raw_book("fUSD")
        mock_m.get.assert_called_once_with("book/fUSD/R0", params={"len": None})
        assert len(result) == 1
        assert isinstance(result[0], FundingCurrencyRawBook)

    def test_get_t_book_with_len(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_t_book("tBTCUSD", "P1", len=25)
        mock_m.get.assert_called_once_with(
            "book/tBTCUSD/P1", params={"len": 25}
        )


class TestStats:
    def test_get_stats_hist(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [[1609459200000, 100]]
        result = ep.get_stats_hist("pos.size:1m:tBTCUSD:long")
        mock_m.get.assert_called_once()
        assert len(result) == 1
        assert isinstance(result[0], Statistic)

    def test_get_stats_last(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [1609459200000, 100]
        result = ep.get_stats_last("pos.size:1m:tBTCUSD:long")
        assert isinstance(result, Statistic)


class TestCandles:
    def test_get_candles_hist(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [1609459200000, 10000, 10100, 10200, 9900, 500]
        ]
        result = ep.get_candles_hist("tBTCUSD")
        mock_m.get.assert_called_once()
        assert len(result) == 1
        assert isinstance(result[0], Candle)

    def test_get_candles_last(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            1609459200000,
            10000,
            10100,
            10200,
            9900,
            500,
        ]
        result = ep.get_candles_last("tBTCUSD")
        assert isinstance(result, Candle)

    def test_get_candles_hist_with_params(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_candles_hist("tBTCUSD", tf="1h", limit=100, sort=-1)
        call_args = mock_m.get.call_args
        assert "candles/trade:1h:tBTCUSD/hist" in call_args.args

    def test_get_candles_hist_single_period(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_candles_hist("fUSD", tf="1D", period=30)
        assert "candles/trade:1D:fUSD:p30/hist" in mock_m.get.call_args.args

    def test_get_candles_hist_aggregated_range(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_candles_hist(
            "fUSD", tf="1D", aggregation=30, period_start=2, period_end=30
        )
        assert (
            "candles/trade:1D:fUSD:a30:p2:p30/hist" in mock_m.get.call_args.args
        )

    def test_get_candles_hist_aggregation_prefers_range_over_period(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_candles_hist(
            "fUSD",
            tf="1D",
            period=2,
            aggregation=30,
            period_start=2,
            period_end=30,
        )
        assert (
            "candles/trade:1D:fUSD:a30:p2:p30/hist" in mock_m.get.call_args.args
        )

    def test_get_candles_hist_aggregation_without_range_raises(self):
        # Bitfinex answers a malformed selector with an empty array, so an
        # incomplete aggregate would look exactly like "no data". Fail loudly.
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        for kwargs in (
            {"aggregation": 30},
            {"aggregation": 30, "period_start": 2},
            {"aggregation": 30, "period_end": 30},
        ):
            with pytest.raises(ValueError, match="period_start and period_end"):
                ep.get_candles_hist("fUSD", tf="1D", **kwargs)
        mock_m.get.assert_not_called()

    def test_get_candles_last_accepts_the_selectors(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            1609459200000,
            10000,
            10100,
            10200,
            9900,
            500,
        ]
        ep.get_candles_last(
            "fUSD", tf="1D", aggregation=30, period_start=2, period_end=30
        )
        assert (
            "candles/trade:1D:fUSD:a30:p2:p30/last" in mock_m.get.call_args.args
        )

    def test_candle_key_is_unchanged_without_selectors(self):
        # Regression: adding the selectors must not alter the trading-pair key.
        assert (
            _candle_key("1m", "tBTCUSD", None, None, None, None)
            == "trade:1m:tBTCUSD"
        )

    def test_get_seed_candles(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [1609459200000, 10000, 10100, 10200, 9900, 500]
        ]
        result = ep.get_seed_candles("tBTCUSD", tf="5m")
        assert len(result) == 1
        assert isinstance(result[0], Candle)


class TestDerivatives:
    def test_get_derivatives_status(self):
        ep, mock_m = _make_endpoint()
        # 23 labels: key + mts, _PH, deriv_price, spot_price, _PH, insurance,
        # _PH, next_funding_evt_mts, next_funding_accrued, next_funding_step,
        # _PH, current_funding, _PH, _PH, mark_price, _PH, _PH, open_interest,
        # _PH, _PH, _PH, clamp_min, clamp_max
        mock_m.get.return_value = [
            ["tBTCF0:USTF0"]
            + [None] * 2
            + [10000, 10100]
            + [None] * 2
            + [None, 0.0001, 0.0002, None, None, 0.001]
            + [None] * 2
            + [10050]
            + [None] * 2
            + [100000]
            + [None] * 2
            + [None, -0.001, 0.001]
        ]
        result = ep.get_derivatives_status(["tBTCF0:USTF0"])
        mock_m.get.assert_called_once_with(
            "status/deriv", params={"keys": "tBTCF0:USTF0"}
        )
        assert "tBTCF0:USTF0" in result
        assert isinstance(result["tBTCF0:USTF0"], DerivativesStatus)

    def test_get_derivatives_status_all(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_derivatives_status("ALL")
        mock_m.get.assert_called_once_with(
            "status/deriv", params={"keys": "ALL"}
        )

    def test_get_derivatives_status_history(self):
        ep, mock_m = _make_endpoint()
        # 23 labels (no key prefix for history)
        mock_m.get.return_value = [
            [
                1609459200000,
                None,
                10000,
                10100,
                None,
                None,
                None,
                0.0001,
                0.0002,
                None,
                None,
                0.001,
                None,
                None,
                10050,
                None,
                None,
                100000,
                None,
                None,
                None,
                -0.001,
                0.001,
            ]
        ]
        result = ep.get_derivatives_status_history("tBTCF0:USTF0")
        assert len(result) == 1
        assert isinstance(result[0], DerivativesStatus)


class TestLiquidations:
    def test_get_liquidations(self):
        ep, mock_m = _make_endpoint()
        # 12 labels: _PH, pos_id, mts, _PH, symbol, amount, base_price,
        #            _PH, is_match, is_market_sold, _PH, liquidation_price
        mock_m.get.return_value = [
            [
                [
                    None,
                    12345,
                    1609459200000,
                    None,
                    "tBTCUSD",
                    0.5,
                    10000,
                    None,
                    1,
                    0,
                    None,
                    9800,
                ]
            ]
        ]
        result = ep.get_liquidations()
        mock_m.get.assert_called_once()
        assert len(result) == 1
        assert isinstance(result[0], Liquidation)

    def test_get_liquidations_keeps_every_entry(self):
        def entry(pos_id: int, symbol: str) -> list[object]:
            return [
                None,
                pos_id,
                1609459200000,
                None,
                symbol,
                0.5,
                10000,
                None,
                1,
                0,
                None,
                9800,
            ]

        ep, mock_m = _make_endpoint()
        # Two rows; the first wraps a cascade of two liquidations.
        mock_m.get.return_value = [
            [entry(1, "tBTCUSD"), entry(2, "tETHUSD")],
            [entry(3, "tLTCUSD")],
        ]
        result = ep.get_liquidations()
        assert [r.pos_id for r in result] == [1, 2, 3]
        assert [r.symbol for r in result] == ["tBTCUSD", "tETHUSD", "tLTCUSD"]
        assert all(isinstance(r, Liquidation) for r in result)


class TestLeaderboards:
    def test_get_leaderboards_hist(self):
        ep, mock_m = _make_endpoint()
        # 10 labels: mts, _PH, username, ranking, _PH, _PH, value, _PH, _PH, twitter_handle
        mock_m.get.return_value = [
            [
                1609459200000,
                None,
                "username",
                1,
                None,
                None,
                100000,
                None,
                None,
                "@user",
            ]
        ]
        result = ep.get_leaderboards_hist("plu_diff:1M:tGLOBAL:USD")
        assert len(result) == 1
        assert isinstance(result[0], Leaderboard)

    def test_get_leaderboards_last(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            1609459200000,
            None,
            "username",
            1,
            None,
            None,
            100000,
            None,
            None,
            "@user",
        ]
        result = ep.get_leaderboards_last("plu_diff:1M:tGLOBAL:USD")
        assert isinstance(result, Leaderboard)


class TestFundingStats:
    def test_get_funding_stats(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            [
                1609459200000,
                None,
                None,
                0.0002,
                0.00025,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
            ]
        ]
        result = ep.get_funding_stats("fUSD")
        mock_m.get.assert_called_once()
        assert len(result) == 1
        assert isinstance(result[0], FundingStatistic)


class TestMarketAveragePrice:
    def test_get_trading_market_average_price(self):
        ep, mock_m = _make_endpoint()
        mock_m.post.return_value = [10050.5, 0.5]
        result = ep.get_trading_market_average_price("tBTCUSD", "0.5")
        mock_m.post.assert_called_once_with(
            "calc/trade/avg",
            params={"symbol": "tBTCUSD", "amount": "0.5"},
        )
        assert isinstance(result, TradingMarketAveragePrice)

    def test_get_trading_market_average_price_with_limit(self):
        ep, mock_m = _make_endpoint()
        mock_m.post.return_value = [10050.5, 0.5]
        ep.get_trading_market_average_price("tBTCUSD", "0.5", price_limit=10100)
        # The docs name the trading price cap `rate_limit` too.
        mock_m.post.assert_called_once_with(
            "calc/trade/avg",
            params={
                "symbol": "tBTCUSD",
                "amount": "0.5",
                "rate_limit": "10100",
            },
        )

    def test_get_funding_market_average_price(self):
        ep, mock_m = _make_endpoint()
        mock_m.post.return_value = [0.0002, 1000]
        result = ep.get_funding_market_average_price("fUSD", "1000", 30)
        mock_m.post.assert_called_once_with(
            "calc/trade/avg",
            params={"symbol": "fUSD", "amount": "1000", "period": "30"},
        )
        assert isinstance(result, FundingMarketAveragePrice)


class TestBookLength:
    """docs.bitfinex.com/reference/rest-public-book: ``len`` is one of 1,
    25, 100, 250 (read 2026-12-02); the WS book subscription already allows
    the same four."""

    @pytest.mark.parametrize(
        "method",
        ["get_t_book", "get_f_book", "get_t_raw_book", "get_f_raw_book"],
    )
    def test_len_annotation_lists_every_documented_length(self, method):
        hint = get_type_hints(getattr(RestPublicEndpoints, method))["len"]
        (literal, _none) = get_args(hint)
        assert set(get_args(literal)) == {1, 25, 100, 250}

    def test_len_250_is_sent(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        ep.get_t_book("tBTCUSD", "P0", len=250)
        mock_m.get.assert_called_once_with(
            "book/tBTCUSD/P0", params={"len": 250}
        )

    def test_websocket_book_subscription_lists_the_same_lengths(self):
        hint = get_type_hints(Book)["len"]
        assert set(get_args(hint)) == {"1", "25", "100", "250"}


class TestFxRate:
    def test_get_fx_rate(self):
        ep, mock_m = _make_endpoint()
        mock_m.post.return_value = [1.085]
        result = ep.get_fx_rate("EUR", "USD")
        mock_m.post.assert_called_once_with(
            "calc/fx", body={"ccy1": "EUR", "ccy2": "USD"}
        )
        assert isinstance(result, FxRate)


# First three rows of GET https://api-pub.bitfinex.com/v2/ext/vasps,
# captured unauthenticated on 2026-12-02 (2305 rows, every one exactly
# {"id": str, "name": str}).
_VASPS_REPLY = [
    {"id": "did:ethr:0xdf41ef7dcb92ab5aed72e284db3766ace5026948", "name": "1Money (US)"},
    {"id": "did:ethr:0xfeb4f99829a9acdf52979abee87e83addf22a7e1", "name": "1xBet"},
    {"id": "did:ethr:0x5d598bbc15fd01dce280ac65d8d3a9b8b748d202", "name": "1xSlots"},
]  # fmt: skip


class TestVasps:
    def test_get_vasps(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = _VASPS_REPLY
        result = ep.get_vasps()
        mock_m.get.assert_called_once_with("ext/vasps")
        assert result == [
            Vasp(
                id="did:ethr:0xdf41ef7dcb92ab5aed72e284db3766ace5026948",
                name="1Money (US)",
            ),
            Vasp(
                id="did:ethr:0xfeb4f99829a9acdf52979abee87e83addf22a7e1",
                name="1xBet",
            ),
            Vasp(
                id="did:ethr:0x5d598bbc15fd01dce280ac65d8d3a9b8b748d202",
                name="1xSlots",
            ),
        ]

    def test_get_vasps_empty(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = []
        assert ep.get_vasps() == []

    def test_get_vasps_ignores_extra_keys(self):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [
            {"id": "did:ethr:0x1", "name": "X", "country": "PA"}
        ]
        assert ep.get_vasps() == [Vasp(id="did:ethr:0x1", name="X")]

    @pytest.mark.parametrize(
        "reply",
        [
            {"id": "did:ethr:0x1", "name": "X"},
            "did:ethr:0x1",
            None,
        ],
    )
    def test_get_vasps_rejects_a_reply_that_is_not_a_list(self, reply):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = reply
        with pytest.raises(UnexpectedReplyError, match="ext/vasps") as info:
            ep.get_vasps()
        assert info.value.raw is reply

    @pytest.mark.parametrize(
        "bad_row",
        [
            ["did:ethr:0x1", "X"],
            {"name": "X"},
            {"id": "did:ethr:0x1"},
            {"id": None, "name": "X"},
            {"id": "did:ethr:0x1", "name": 7},
        ],
    )
    def test_get_vasps_skips_a_bad_row_with_a_warning(self, bad_row):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = [_VASPS_REPLY[0], bad_row, _VASPS_REPLY[1]]
        with pytest.warns(UserWarning, match=r"ext/vasps: skipped row 1\b"):
            result = ep.get_vasps()
        assert [v.name for v in result] == ["1Money (US)", "1xBet"]

    @pytest.mark.parametrize(
        "reply",
        [
            [["did:ethr:0x1", "X"]],
            [{"name": "X"}, {"id": None, "name": "X"}],
        ],
    )
    def test_get_vasps_raises_when_no_row_parses(self, reply):
        ep, mock_m = _make_endpoint()
        mock_m.get.return_value = reply
        with (
            pytest.warns(UserWarning, match=r"skipped row \d") as caught,
            pytest.raises(UnexpectedReplyError, match="none of the") as info,
        ):
            ep.get_vasps()
        assert info.value.raw is reply
        assert [
            f"skipped row {i}:" in str(w.message) for i, w in enumerate(caught)
        ] == [True] * len(reply)

    def test_unexpected_reply_error_keeps_old_bases(self):
        from bfxapi import UnexpectedReplyError as Exported
        from bfxapi.rest import UnexpectedReplyError as RestExported
        from bfxapi.rest.exceptions import BfxApiError

        assert Exported is UnexpectedReplyError is RestExported
        assert issubclass(UnexpectedReplyError, ValueError)
        assert issubclass(UnexpectedReplyError, BfxApiError)

    def test_client_routes_get_vasps_to_the_public_path(self):
        from unittest.mock import patch

        from bfxapi import Client

        with patch(
            "bfxapi.rest._interface.middleware.Middleware.get",
            return_value=[_VASPS_REPLY[0]],
        ) as get:
            result = Client().rest.public.get_vasps()
        get.assert_called_once_with("ext/vasps")
        assert result[0].name == "1Money (US)"
