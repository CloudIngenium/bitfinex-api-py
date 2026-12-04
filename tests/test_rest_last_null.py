"""G71: a ``/last`` section answering ``null`` raises EmptyLastReplyError.
G76: decimal mode keeps DerivativesStatus.next_funding_step an int.

Recorded 2026-12-04 against api-pub.bitfinex.com: an unknown or empty key
gets HTTP 200 with the body ``null`` from every ``/last`` section, e.g.
``candles/trade:1m:tNOPEXX/last``, ``candles/trade:1D:fUSD/last`` (funding
candle without a period selector), ``stats1/pos.size:1m:tNOPEXX:long/last``
and ``rankings/vol:3h:tNOPEXX/last``. ``parse(*None)`` used to raise a bare
TypeError.
"""

from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from bfxapi import EmptyLastReplyError
from bfxapi.rest._interfaces.rest_public_endpoints import RestPublicEndpoints
from bfxapi.rest.exceptions import UnexpectedReplyError
from bfxapi.types import serializers
from bfxapi.types.labeler import decimal_mode_scope


def _endpoint(reply):
    ep = RestPublicEndpoints("https://api.example.com")
    ep._m = MagicMock()
    ep._m.get.return_value = reply
    return ep


CALLS = [
    ("get_candles_last", ("tNOPEXX",), "candles/trade:1m:tNOPEXX/last"),
    (
        "get_stats_last",
        ("pos.size:1m:tNOPEXX:long",),
        "stats1/pos.size:1m:tNOPEXX:long/last",
    ),
    (
        "get_leaderboards_last",
        ("vol:3h:tNOPEXX",),
        "rankings/vol:3h:tNOPEXX/last",
    ),
]


@pytest.mark.parametrize("reply", [None, []])
@pytest.mark.parametrize(("method", "args", "path"), CALLS)
def test_empty_reply_raises_empty_last_reply_error(method, args, path, reply):
    ep = _endpoint(reply)
    with pytest.raises(EmptyLastReplyError) as info:
        getattr(ep, method)(*args)
    assert path in str(info.value)
    assert "unknown or empty key" in str(info.value)
    assert info.value.raw == reply
    # Still the TypeError unpacking null raised before (exceptions.py
    # compatibility contract), and an UnexpectedReplyError / ValueError.
    assert isinstance(info.value, TypeError)
    assert isinstance(info.value, UnexpectedReplyError)
    assert isinstance(info.value, ValueError)


def test_old_except_type_error_still_catches():
    ep = _endpoint(None)
    try:
        ep.get_candles_last("tNOPEXX")
    except TypeError:
        pass
    else:  # pragma: no cover
        pytest.fail("expected a TypeError")


@pytest.mark.parametrize(("method", "args", "path"), CALLS)
def test_non_list_reply_raises(method, args, path):
    ep = _endpoint({"error": "x"})
    with pytest.raises(UnexpectedReplyError) as info:
        getattr(ep, method)(*args)
    assert not isinstance(info.value, EmptyLastReplyError)
    assert "got dict" in str(info.value)
    assert "unknown or empty key" not in str(info.value)


def test_funding_candle_without_selector_names_the_path():
    ep = _endpoint(None)
    with pytest.raises(EmptyLastReplyError, match="trade:1D:fUSD/last"):
        ep.get_candles_last("fUSD", tf="1D")


def test_row_still_parses():
    ep = _endpoint([1678465320000, 20097, 20094, 20097, 20094, 0.0787])
    candle = ep.get_candles_last("tBTCUSD")
    assert candle.close == 20094


# rest-public-derivatives-status-history layout, NEXT_FUNDING_STEP = 6312
# (live value 2026-12-04). Same row shape as test_get_derivatives_status.
DERIV_ROW = (
    [None] * 2
    + [10000, 10100]
    + [None] * 2
    # _PH, next_funding_evt_mts, next_funding_accrued, next_funding_step,
    # _PH, current_funding
    + [None, 1609459200000, 0.0002, 6312, None, 0.001]
    + [None] * 2
    + [10050]
    + [None] * 2
    + [100000]
    + [None] * 2
    + [None, -0.001, 0.001]
)


def test_next_funding_step_stays_int_in_decimal_mode():
    with decimal_mode_scope(True):
        status = serializers.DerivativesStatus.parse(*DERIV_ROW)
    assert status.next_funding_step == 6312
    assert type(status.next_funding_step) is int
    assert isinstance(status.next_funding_accrued, Decimal)
