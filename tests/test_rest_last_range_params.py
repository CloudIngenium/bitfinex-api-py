"""G75: ``/last`` ignores sort/start/end/limit; passing them warns."""

import warnings
from unittest.mock import MagicMock

import pytest

from bfxapi.rest._interfaces.rest_public_endpoints import RestPublicEndpoints

_CANDLE = [1796426160000, 44305, 44699, 44699, 44272, 0.5181338]
_STAT = [1796426160000, 91083.1]
_LEADER = [1796426160000, None, "user", 1, None, None, 12.5, None, None, None]

CASES = [
    ("get_candles_last", ("tBTCUSD",), _CANDLE, "get_candles_hist"),
    ("get_stats_last", ("pos.size:1m:tBTCUSD:long",), _STAT, "get_stats_hist"),
    (
        "get_leaderboards_last",
        ("vol:1D:tBTCUSD",),
        _LEADER,
        "get_leaderboards_hist",
    ),
]


def _endpoints(reply):
    ep = RestPublicEndpoints("https://api.example.com")
    ep._m = MagicMock()
    ep._m.get.return_value = reply
    return ep


@pytest.mark.parametrize("method,args,reply,hist", CASES)
def test_no_range_args_no_warning(method, args, reply, hist):
    ep = _endpoints(reply)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        getattr(ep, method)(*args)


@pytest.mark.parametrize("method,args,reply,hist", CASES)
def test_range_args_warn_and_are_still_sent(method, args, reply, hist):
    ep = _endpoints(reply)
    with pytest.warns(DeprecationWarning) as record:
        getattr(ep, method)(*args, start="1", sort=1)
    messages = [str(w.message) for w in record]
    assert len(messages) == 1
    assert messages[0].startswith(f"{method}: sort, start are ignored")
    assert hist in messages[0]
    # The warning points at the caller, not at the package.
    assert record[0].filename == __file__
    params = ep._m.get.call_args.kwargs["params"]
    assert params == {"sort": 1, "start": "1", "end": None, "limit": None}


@pytest.mark.parametrize("method,args,reply,hist", CASES)
def test_single_arg_message_and_limit_still_clamped(method, args, reply, hist):
    ep = _endpoints(reply)
    with pytest.warns(DeprecationWarning, match=f"{method}: limit is ignored"):
        getattr(ep, method)(*args, limit=20000)
    assert ep._m.get.call_args.kwargs["params"]["limit"] == 10000
