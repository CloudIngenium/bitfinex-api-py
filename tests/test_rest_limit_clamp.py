"""A ``limit`` above an endpoint's documented maximum is clamped (gap G6).

The maxima come from docs.bitfinex.com (the ``.md`` render of each page,
read 2026-12-02). Every call is stopped at the transport, so nothing here
reaches Bitfinex.
"""

import numbers
import warnings
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest

from bfxapi.rest import _limits
from bfxapi.rest._interfaces.rest_auth_endpoints import RestAuthEndpoints
from bfxapi.rest._interfaces.rest_public_endpoints import RestPublicEndpoints
from bfxapi.rest.exceptions import LimitClampedWarning

_DOCS = "https://docs.bitfinex.com/reference/"


class _Stop(Exception):
    """Raised by the fake transport once the request is captured."""


# (method, positional args, documented max, docs slug)
_PUBLIC: list[tuple[str, tuple[Any, ...], int, str]] = [
    ("get_tickers_history", (["tBTCUSD"],), 250, "rest-public-tickers-history"),
    ("get_t_trades", ("tBTCUSD",), 10000, "rest-public-trades"),
    ("get_f_trades", ("fUSD",), 10000, "rest-public-trades"),
    (
        "get_stats_hist",
        ("pos.size:1m:tBTCUSD:long",),
        10000,
        "rest-public-stats",
    ),
    (
        "get_stats_last",
        ("pos.size:1m:tBTCUSD:long",),
        10000,
        "rest-public-stats",
    ),
    ("get_candles_hist", ("tBTCUSD",), 10000, "rest-public-candles"),
    ("get_candles_last", ("tBTCUSD",), 10000, "rest-public-candles"),
    (
        "get_derivatives_status_history",
        ("tBTCF0:USTF0",),
        5000,
        "rest-public-derivatives-status-history",
    ),
    ("get_liquidations", (), 500, "rest-public-liquidations"),
    (
        "get_leaderboards_hist",
        ("vol:1D:tBTCUSD",),
        10000,
        "rest-public-rankings",
    ),
    (
        "get_leaderboards_last",
        ("vol:1D:tBTCUSD",),
        10000,
        "rest-public-rankings",
    ),
    ("get_funding_stats", ("fUSD",), 250, "rest-public-funding-stats"),
]

_AUTH: list[tuple[str, tuple[Any, ...], int, str]] = [
    ("get_audit_history", (), 500, "rest-auth-audit-hist"),
    ("get_orders_history", (), 2500, "rest-auth-orders-history"),
    ("get_trades_history", (), 10000, "rest-auth-trades"),
    ("get_ledgers", ("USD",), 2500, "rest-auth-ledgers"),
    ("get_positions_history", (), 100, "rest-auth-positions-hist"),
    ("get_positions_snapshot", (), 500, "rest-auth-positions-snap"),
    ("get_positions_audit", (), 500, "rest-auth-positions-audit"),
    ("get_funding_offers_history", (), 500, "rest-auth-funding-offers-hist"),
    ("get_funding_loans_history", (), 500, "rest-auth-funding-loans-hist"),
    ("get_funding_credits_history", (), 500, "rest-auth-funding-credits-hist"),
    ("get_funding_trades_history", (), 10000, "rest-auth-funding-trades-hist"),
    ("get_movements", (), 1000, "rest-auth-movements"),
    ("get_login_history", (), 250, "rest-auth-logins-hist"),
    ("get_otc_orders_history", ("tBTCUSD",), 500, "otc-orders-history"),
]


def _public() -> tuple[RestPublicEndpoints, MagicMock]:
    ep = RestPublicEndpoints("https://api.example.com")
    ep._m = MagicMock()
    ep._m.get.side_effect = _Stop
    return ep, ep._m.get


def _auth() -> tuple[RestAuthEndpoints, MagicMock]:
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s"
    )
    ep._m = MagicMock()
    ep._m.post.side_effect = _Stop
    return ep, ep._m.post


def _sent_limit(transport: MagicMock) -> Any:
    kwargs = transport.call_args.kwargs
    payload = kwargs["params"] if "params" in kwargs else kwargs["body"]
    return payload["limit"]


def _call(case: str, method: str, args: tuple[Any, ...], limit: Any) -> Any:
    ep, transport = _public() if case == "public" else _auth()
    with pytest.raises(_Stop):
        getattr(ep, method)(*args, limit=limit)
    return _sent_limit(transport)


_CASES = [("public", *row) for row in _PUBLIC] + [
    ("auth", *row) for row in _AUTH
]
_IDS = [row[1] for row in _CASES]


@pytest.fixture(autouse=True)
def _fresh_warning_ledger():
    _limits._reset_warned()
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        yield
    _limits._reset_warned()


def _clamp_warnings(record: list[warnings.WarningMessage]) -> list[str]:
    return [
        str(w.message)
        for w in record
        if issubclass(w.category, LimitClampedWarning)
    ]


@pytest.mark.parametrize(
    ("case", "method", "args", "maximum", "slug"), _CASES, ids=_IDS
)
class TestDocumentedMaxima:
    def test_table_matches_docs(self, case, method, args, maximum, slug):
        cap = _limits.LIMIT_MAXIMA[method]
        assert cap.maximum == maximum
        assert cap.doc == _DOCS + slug

    def test_over_max_is_clamped_with_one_warning(
        self, case, method, args, maximum, slug
    ):
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            first = _call(case, method, args, maximum + 1)
            second = _call(case, method, args, maximum * 10)

        assert first == maximum
        assert second == maximum
        messages = _clamp_warnings(record)
        assert len(messages) == 1
        assert method in messages[0]
        assert _DOCS + slug in messages[0]

    def test_at_max_and_below_are_sent_unchanged(
        self, case, method, args, maximum, slug
    ):
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            assert _call(case, method, args, maximum) == maximum
            assert _call(case, method, args, 1) == 1
            assert _call(case, method, args, None) is None

        assert _clamp_warnings(record) == []


def test_seed_candles_are_clamped_through_candles_hist():
    ep, transport = _public()
    with pytest.warns(LimitClampedWarning) as record:
        with pytest.raises(_Stop):
            ep.get_seed_candles("tBTCUSD", limit=20000)

    assert _sent_limit(transport) == 10000
    # The delegating reader's frames are skipped too.
    assert record[0].filename == __file__


def test_every_table_entry_is_a_real_reader_with_a_limit():
    import inspect

    for method in _limits.LIMIT_MAXIMA:
        owner = (
            RestPublicEndpoints
            if hasattr(RestPublicEndpoints, method)
            else RestAuthEndpoints
        )
        assert "limit" in inspect.signature(getattr(owner, method)).parameters
    assert set(_limits.LIMIT_MAXIMA) == {row[1] for row in _CASES}


class _IntegralLike:
    """A minimal non-``int`` integer, like ``numpy.int64``: registered as
    ``numbers.Integral`` and convertible through ``__index__`` only."""

    def __init__(self, value: int) -> None:
        self._value = value

    def __index__(self) -> int:
        return self._value

    def __repr__(self) -> str:
        return f"_IntegralLike({self._value})"


numbers.Integral.register(_IntegralLike)


class TestClampLimit:
    def test_numeric_string_stays_a_string(self):
        with pytest.warns(LimitClampedWarning):
            assert _limits.clamp_limit("get_t_trades", "20000") == "10000"
        assert _limits.clamp_limit("get_t_trades", "25") == "25"

    def test_decimal_and_float_are_clamped_to_an_int(self):
        with pytest.warns(LimitClampedWarning):
            assert (
                _limits.clamp_limit("get_t_trades", Decimal("20000")) == 10000
            )
        assert _limits.clamp_limit("get_t_trades", 20000.0) == 10000

    def test_integral_that_is_not_an_int_is_clamped_to_a_plain_int(self):
        """numpy-style integers are ``numbers.Integral`` but not ``int``."""
        with pytest.warns(LimitClampedWarning):
            clamped = _limits.clamp_limit("get_t_trades", _IntegralLike(20000))
        assert clamped == 10000
        assert type(clamped) is int

        small = _IntegralLike(25)
        assert _limits.clamp_limit("get_t_trades", small) is small

    def test_error_filter_raises_on_every_call_until_a_warning_is_shown(self):
        """With an "error" filter the first warning raises; the method must
        not be marked as warned, or later calls would clamp silently."""
        with warnings.catch_warnings():
            warnings.simplefilter("error", LimitClampedWarning)
            with pytest.raises(LimitClampedWarning):
                _limits.clamp_limit("get_t_trades", 20000)
            with pytest.raises(LimitClampedWarning):
                _limits.clamp_limit("get_t_trades", 20000)

        # Once a warning is actually issued, the once-per-method rule holds.
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            _limits.clamp_limit("get_t_trades", 20000)
            _limits.clamp_limit("get_t_trades", 20000)
        assert len(_clamp_warnings(record)) == 1

    @pytest.mark.parametrize(
        "value",
        ["abc", "", True, float("inf"), float("nan"), Decimal("NaN"), [1], {}],
        ids=repr,
    )
    def test_non_numeric_or_non_finite_passes_through(self, value):
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            assert _limits.clamp_limit("get_t_trades", value) is value

        assert _clamp_warnings(record) == []

    def test_warning_is_once_per_method(self):
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            _limits.clamp_limit("get_t_trades", 20000)
            _limits.clamp_limit("get_t_trades", 30000)
            _limits.clamp_limit("get_movements", 2000)

        assert len(_clamp_warnings(record)) == 2

    def test_warning_points_at_the_caller(self):
        ep, _ = _public()
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            with pytest.raises(_Stop):
                ep.get_t_trades("tBTCUSD", limit=20000)

        (warning,) = [
            w for w in record if issubclass(w.category, LimitClampedWarning)
        ]
        assert warning.filename == __file__

    def test_warning_is_a_user_warning(self):
        assert issubclass(LimitClampedWarning, UserWarning)

    def test_unknown_method_is_a_programming_error(self):
        with pytest.raises(KeyError):
            _limits.clamp_limit("get_nothing", 5)

    def test_caller_params_are_not_mutated(self):
        """The public trades reader builds its own dict, so the caller's
        value object survives. A list/dict passed as limit is returned as is
        (identity), never edited."""
        value = {"limit": 20000}
        assert _limits.clamp_limit("get_t_trades", value) is value
        assert value == {"limit": 20000}
