"""Funding offer pre-send checks (REST and WebSocket) and the WS calc cap."""

import itertools
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bfxapi.rest._interfaces.rest_auth_endpoints import RestAuthEndpoints
from bfxapi.rest.exceptions import (
    FundingOfferParameterError,
    NonFiniteNumberError,
    RequestParameterError,
)
from bfxapi.websocket._client.bfx_websocket_inputs import (
    CALC_MAX_REQUESTS,
    BfxWebSocketInputs,
)

_VALID: dict[str, Any] = {
    "type": "LIMIT",
    "symbol": "fUSD",
    "amount": "100",
    "rate": "0.0002",
    "period": 2,
}


def _offer(**overrides: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Positional-ish args and the flags kwarg for submit_funding_offer."""
    args = {**_VALID, **{k: v for k, v in overrides.items() if k != "flags"}}
    kwargs = {"flags": overrides["flags"]} if "flags" in overrides else {}
    return args, kwargs


def _rest_submit(**overrides: Any) -> MagicMock:
    """Submit over REST with a mocked middleware; the middleware mock."""
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s"
    )
    ep._m = MagicMock()
    ep._m.post.return_value = [
        0,
        "fon-req",
        None,
        None,
        [None] * 21,
        None,
        "SUCCESS",
        "ok",
    ]
    args, kwargs = _offer(**overrides)
    ep.submit_funding_offer(**args, **kwargs)
    return ep._m


async def _ws_submit(**overrides: Any) -> AsyncMock:
    """Submit over the WS inputs; the input handler mock."""
    handler = AsyncMock(return_value=None)
    args, kwargs = _offer(**overrides)
    await BfxWebSocketInputs(handler).submit_funding_offer(**args, **kwargs)
    return handler


async def _assert_accepted(**overrides: Any) -> None:
    _rest_submit(**overrides).post.assert_called_once()
    (await _ws_submit(**overrides)).assert_awaited_once()


async def _assert_refused(
    field: str | None,
    error: type[Exception] = FundingOfferParameterError,
    **overrides: Any,
) -> None:
    """Both transports raise ``error`` and send nothing."""
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s"
    )
    ep._m = MagicMock()
    args, kwargs = _offer(**overrides)
    with pytest.raises(error) as rest_error:
        ep.submit_funding_offer(**args, **kwargs)
    ep._m.post.assert_not_called()

    handler = AsyncMock(return_value=None)
    with pytest.raises(error) as ws_error:
        await BfxWebSocketInputs(handler).submit_funding_offer(**args, **kwargs)
    handler.assert_not_awaited()

    for caught in (rest_error.value, ws_error.value):
        assert isinstance(caught, RequestParameterError)
        assert isinstance(caught, ValueError)
        assert "submit_funding_offer" in str(caught)
        if field is not None:
            assert isinstance(caught, FundingOfferParameterError)
            assert caught.field == field
            assert caught.value is overrides[field]
            assert caught.retryable is False
            assert caught.outcome_unknown is False


class TestPeriod:
    @pytest.mark.parametrize("period", [2, 30, 120])
    async def test_accepts_2_to_120(self, period: int) -> None:
        await _assert_accepted(period=period)

    @pytest.mark.parametrize("period", [1, 121, 0, -2])
    async def test_refuses_out_of_range(self, period: int) -> None:
        await _assert_refused("period", period=period)

    @pytest.mark.parametrize("period", [30.0, "30", Decimal(30), True, None])
    async def test_refuses_non_integers(self, period: Any) -> None:
        await _assert_refused("period", period=period)


class TestAmount:
    @pytest.mark.parametrize(
        "amount",
        [
            "0.00000001",
            "-0.00000001",
            "123.12345678",
            "-123.12345678",
            "1.100000000",
            "1E+3",
            Decimal("1E-8"),
            1e-08,
            0.1,
            50,
            # Past 8 decimals Bitfinex rounds server-side (introduction,
            # Amount Precision), so these are not refused locally.
            "0.000000001",
            "-0.000000001",
            "1222.2148312188",
            Decimal("1E-9"),
            1e-09,
            0.123456789,
        ],
    )
    async def test_accepts_any_finite_non_zero_amount(
        self, amount: Any
    ) -> None:
        await _assert_accepted(amount=amount)

    async def test_more_than_8_decimals_goes_out_unchanged(self) -> None:
        """A 10-dp amount is neither refused nor rounded: Bitfinex rounds
        it to the 8th decimal server-side."""
        amount = "1222.2148312188"
        m = _rest_submit(amount=amount)
        assert m.post.call_args.kwargs["body"]["amount"] is amount
        handler = await _ws_submit(amount=amount)
        assert handler.await_args is not None
        assert handler.await_args.args[1]["amount"] is amount

    @pytest.mark.parametrize("amount", ["0", "0.000000000", 0, Decimal("-0")])
    async def test_refuses_zero(self, amount: Any) -> None:
        await _assert_refused("amount", amount=amount)

    @pytest.mark.parametrize("amount", ["abc", "", None, True, [1]])
    async def test_refuses_non_numbers(self, amount: Any) -> None:
        await _assert_refused("amount", amount=amount)

    @pytest.mark.parametrize("amount", ["NaN", float("inf"), Decimal("-Inf")])
    async def test_non_finite_raises_non_finite_number_error(
        self, amount: Any
    ) -> None:
        await _assert_refused(None, NonFiniteNumberError, amount=amount)


class TestRate:
    @pytest.mark.parametrize(
        "rate", ["0.00000001", "1E-20", "0.0002000001", 0.0002, Decimal(1)]
    )
    async def test_limit_accepts_above_zero(self, rate: Any) -> None:
        await _assert_accepted(type="LIMIT", rate=rate)

    @pytest.mark.parametrize(
        "rate", ["0", "0.000000000", 0, "-0.00000001", Decimal("-1")]
    )
    async def test_limit_refuses_zero_and_below(self, rate: Any) -> None:
        await _assert_refused("rate", type="LIMIT", rate=rate)

    @pytest.mark.parametrize(
        ("type_", "rate"),
        [
            ("FRRDELTAVAR", "0"),
            ("FRRDELTAVAR", "0.0001"),
            ("FRRDELTAFIX", "-0.0001"),
            ("FRRDELTAFIX", "0"),
        ],
    )
    async def test_frrdelta_offsets_may_be_zero_or_negative(
        self, type_: str, rate: str
    ) -> None:
        await _assert_accepted(type=type_, rate=rate)

    @pytest.mark.parametrize("type_", ["LIMIT", "FRRDELTAVAR"])
    async def test_refuses_non_numbers(self, type_: str) -> None:
        await _assert_refused("rate", type=type_, rate="abc")

    async def test_non_finite_raises_non_finite_number_error(self) -> None:
        await _assert_refused(
            None, NonFiniteNumberError, type="FRRDELTAVAR", rate="NaN"
        )


class TestFlags:
    @pytest.mark.parametrize("flags", [None, 0, 64])
    async def test_accepts_none_zero_and_hidden(self, flags: Any) -> None:
        await _assert_accepted(flags=flags)

    @pytest.mark.parametrize(
        "flags", [-1, -64, 1, 63, 65, 128, 4096, 32768, 4160]
    )
    async def test_refuses_undocumented_bits(self, flags: int) -> None:
        await _assert_refused("flags", flags=flags)

    @pytest.mark.parametrize("flags", [True, 64.0, "64"])
    async def test_refuses_non_integers(self, flags: Any) -> None:
        await _assert_refused("flags", flags=flags)


async def test_period_is_checked_before_amount() -> None:
    await _assert_refused("period", period=1, amount="0")


async def test_accepted_offer_goes_out_unchanged() -> None:
    m = _rest_submit(amount=0.1, rate="0.0002000001", period=120, flags=64)
    m.post.assert_called_once_with(
        "auth/w/funding/offer/submit",
        body={
            "type": "LIMIT",
            "symbol": "fUSD",
            "amount": 0.1,
            "rate": "0.0002000001",
            "period": 120,
            "flags": 64,
        },
    )


def test_rest_refusal_signs_nothing() -> None:
    """A refused offer never reaches the nonce provider, the signature or
    the HTTP call."""
    counter = itertools.count(1)
    nonce_provider = MagicMock(side_effect=lambda: next(counter))
    ep = RestAuthEndpoints(
        "https://api.example.com",
        api_key="k",
        api_secret="s",
        nonce_provider=nonce_provider,
    )
    with (
        patch("bfxapi.rest._interface.middleware.requests.post") as post,
        patch("bfxapi.rest._interface.middleware.hmac.new") as sign,
    ):
        with pytest.raises(FundingOfferParameterError):
            ep.submit_funding_offer("LIMIT", "fUSD", "100", "0.0002", 121)
    nonce_provider.assert_not_called()
    sign.assert_not_called()
    post.assert_not_called()


class TestCalc:
    async def test_accepts_30_requests(self) -> None:
        handler = AsyncMock(return_value=None)
        keys = [f"wallet_funding_C{i}" for i in range(CALC_MAX_REQUESTS)]
        await BfxWebSocketInputs(handler).calc(*keys)
        handler.assert_awaited_once_with("calc", [[k] for k in keys])

    async def test_refuses_31_requests_and_sends_nothing(self) -> None:
        handler = AsyncMock(return_value=None)
        keys = [f"wallet_funding_C{i}" for i in range(CALC_MAX_REQUESTS + 1)]
        with pytest.raises(
            ValueError, match="at most 30 requests per message, got 31"
        ):
            await BfxWebSocketInputs(handler).calc(*keys)
        handler.assert_not_awaited()

    def test_limit_is_the_documented_30(self) -> None:
        assert CALC_MAX_REQUESTS == 30
