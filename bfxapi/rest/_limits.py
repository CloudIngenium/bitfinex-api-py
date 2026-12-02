"""Documented ``limit`` maxima of the REST readers.

A ``limit`` above an endpoint's documented maximum is lowered to that
maximum, with one :class:`LimitClampedWarning` per reader method per
process. A caller asking for "as many as possible" still gets the most the
endpoint documents, and nothing that worked before starts raising.

A value that is not a finite number (``None``, a ``bool``, a non-numeric
string, NaN/infinity, a container) is returned as is: Bitfinex, or the
request encoder, answers for it exactly as before. A numeric string stays a
string.

Sources: the ``.md`` render of each docs.bitfinex.com page, read 2026-12-02.
"""

import math
import numbers
import operator
import os
import threading
import warnings
from decimal import Decimal, InvalidOperation
from typing import Final, NamedTuple, TypeVar, cast

from bfxapi.rest.exceptions import LimitClampedWarning

_T = TypeVar("_T")

_DOCS = "https://docs.bitfinex.com/reference/"

# .../bfxapi/ — the frames a clamp warning skips to reach the caller.
_PACKAGE_DIR: Final[str] = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ""
)


class LimitCap(NamedTuple):
    maximum: int
    doc: str


def _cap(maximum: int, slug: str) -> LimitCap:
    return LimitCap(maximum, _DOCS + slug)


LIMIT_MAXIMA: Final[dict[str, LimitCap]] = {
    # Public
    "get_tickers_history": _cap(250, "rest-public-tickers-history"),
    "get_t_trades": _cap(10000, "rest-public-trades"),
    "get_f_trades": _cap(10000, "rest-public-trades"),
    "get_stats_hist": _cap(10000, "rest-public-stats"),
    "get_stats_last": _cap(10000, "rest-public-stats"),
    "get_candles_hist": _cap(10000, "rest-public-candles"),
    "get_candles_last": _cap(10000, "rest-public-candles"),
    "get_derivatives_status_history": _cap(
        5000, "rest-public-derivatives-status-history"
    ),
    "get_liquidations": _cap(500, "rest-public-liquidations"),
    "get_leaderboards_hist": _cap(10000, "rest-public-rankings"),
    "get_leaderboards_last": _cap(10000, "rest-public-rankings"),
    "get_funding_stats": _cap(250, "rest-public-funding-stats"),
    # Authenticated
    "get_audit_history": _cap(500, "rest-auth-audit-hist"),
    "get_orders_history": _cap(2500, "rest-auth-orders-history"),
    "get_trades_history": _cap(10000, "rest-auth-trades"),
    "get_ledgers": _cap(2500, "rest-auth-ledgers"),
    "get_positions_history": _cap(100, "rest-auth-positions-hist"),
    "get_positions_snapshot": _cap(500, "rest-auth-positions-snap"),
    "get_positions_audit": _cap(500, "rest-auth-positions-audit"),
    "get_funding_offers_history": _cap(500, "rest-auth-funding-offers-hist"),
    "get_funding_loans_history": _cap(500, "rest-auth-funding-loans-hist"),
    "get_funding_credits_history": _cap(500, "rest-auth-funding-credits-hist"),
    "get_funding_trades_history": _cap(10000, "rest-auth-funding-trades-hist"),
    "get_movements": _cap(1000, "rest-auth-movements"),
    "get_login_history": _cap(250, "rest-auth-logins-hist"),
    "get_otc_orders_history": _cap(500, "otc-orders-history"),
}

_warned: set[str] = set()

_lock = threading.Lock()


def _as_finite_number(value: object) -> Decimal | float | None:
    if isinstance(value, bool):
        return None

    number: Decimal | float
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, numbers.Integral):
        # int, and integers that are not int (numpy.int64 and the like).
        number = Decimal(operator.index(value))
    elif isinstance(value, float):
        number = value
    elif isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            return None
    else:
        return None

    if isinstance(number, Decimal):
        return number if number.is_finite() else None

    return number if math.isfinite(number) else None


def clamp_limit(method: str, limit: _T) -> _T:
    """Return ``limit``, lowered to ``method``'s documented maximum.

    Raises ``KeyError`` for a method with no entry in ``LIMIT_MAXIMA``.
    """
    cap = LIMIT_MAXIMA[method]

    number = _as_finite_number(limit)

    if number is None or number <= cap.maximum:
        return limit

    with _lock:
        first = method not in _warned

    if first:
        # The method is marked only once warn() returns: under an "error"
        # filter warn() raises, and marking first would make every later
        # call clamp silently. Two threads can both see `first` and warn
        # twice; a duplicate warning under a race is acceptable.
        warnings.warn(
            f"{method}: limit {limit!r} exceeds the documented maximum "
            f"{cap.maximum}; sending {cap.maximum} instead ({cap.doc}). "
            "This warning is shown once per method.",
            LimitClampedWarning,
            # Point at the caller's line, past every bfxapi frame (the
            # endpoint method, its decimal-scope wrapper, a delegating
            # reader such as get_seed_candles).
            stacklevel=2,
            skip_file_prefixes=(_PACKAGE_DIR,),
        )

        with _lock:
            _warned.add(method)

    clamped = str(cap.maximum) if isinstance(limit, str) else cap.maximum

    return cast(_T, clamped)


def _reset_warned() -> None:
    """Re-arm the once-per-method warning (tests only)."""
    with _lock:
        _warned.clear()
