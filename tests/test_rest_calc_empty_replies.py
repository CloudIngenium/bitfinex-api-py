"""G78/G79: calc/trade/avg answers [0, 0] and calc/fx answers [null] (HTTP
200) for an unknown symbol or currency; both warn instead of passing a
silent 0 or None along."""

import warnings
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from bfxapi.rest._interfaces.rest_public_endpoints import RestPublicEndpoints
from bfxapi.rest.exceptions import EmptyCalcReplyWarning


def test_warning_is_a_user_warning():
    assert issubclass(EmptyCalcReplyWarning, UserWarning)


def _endpoints(reply):
    ep = RestPublicEndpoints("https://api.example.com")
    ep._m = MagicMock()
    ep._m.post.return_value = reply
    return ep


def _trading(ep):
    return ep.get_trading_market_average_price("tNOPEXX", "1")


def _funding(ep):
    return ep.get_funding_market_average_price("fNOPE", "1", 2)


@pytest.mark.parametrize("call", [_trading, _funding])
def test_nothing_filled_warns_at_caller(call):
    ep = _endpoints([0, 0])
    with pytest.warns(
        EmptyCalcReplyWarning, match="filled nothing for '(tNOPEXX|fNOPE)'"
    ) as rec:
        result = call(ep)
    assert result.amount == 0
    assert len(rec) == 1
    assert rec[0].filename == __file__


@pytest.mark.parametrize("call", [_trading, _funding])
@pytest.mark.parametrize("reply", [[45045.97, 1], [49076.43, 406.87]])
def test_filled_reply_is_silent(call, reply):
    ep = _endpoints(reply)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = call(ep)
    assert result.amount == reply[1]


def test_nothing_filled_warns_with_decimal_zero():
    ep = _endpoints([Decimal("0"), Decimal("0")])
    with pytest.warns(EmptyCalcReplyWarning, match="filled nothing"):
        _trading(ep)


def test_fx_null_rate_warns_and_names_the_pair():
    ep = _endpoints([None])
    with pytest.warns(
        EmptyCalcReplyWarning, match=r"'btc' -> 'usd'.*case-sensitive"
    ) as rec:
        result = ep.get_fx_rate("btc", "usd")
    assert result.current_rate is None
    assert rec[0].filename == __file__


def test_fx_rate_is_silent():
    ep = _endpoints([44988.5])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ep.get_fx_rate("BTC", "USD").current_rate == 44988.5
