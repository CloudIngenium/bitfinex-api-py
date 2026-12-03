"""Recurring algo-order writes and currency conversion (G24).

Each method mirrors bfx-api-node-rest ``src/rest2.ts``: same endpoint, same
verb, same body field names. Bitfinex is never called: the middleware is a
mock, or ``requests.post`` is when a test goes through the real middleware.
"""

import json
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from bfxapi.rest._interfaces.rest_auth_endpoints import RestAuthEndpoints
from bfxapi.rest.exceptions import (
    NetworkError,
    NonFiniteNumberError,
    RefusedWriteError,
    RequestParameterError,
)
from bfxapi.rest.retry import is_retryable


def _endpoint(mode: Any = None) -> tuple[RestAuthEndpoints, MagicMock]:
    kwargs: dict[str, Any] = {} if mode is None else {"refused_writes": mode}
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s", **kwargs
    )
    ep._m = MagicMock()
    return ep, ep._m


def _refusal() -> list[Any]:
    return [1, "ao-req", None, None, None, 10001, "ERROR", "denied"]


AO_ID = "a1b2-c3d4_e5"
BAD_IDS = ["", "a/b", "../x", "a b", "a?b", "a#b", "a\n", "١٢"]


class TestSubmitRecurringAlgoOrder:
    def test_path_and_body(self):
        ep, m = _endpoint()
        m.post.return_value = {"algoOrderId": AO_ID}
        order = {"symbol": "tBTCUSD", "amount": "0.01", "recurrence": "daily"}

        assert ep.submit_recurring_algo_order(order) == {"algoOrderId": AO_ID}
        m.post.assert_called_once_with(
            "auth/w/ext/recurring-ao/create", body=order, raw_keys=True
        )

    def test_the_caller_mapping_is_not_sent_as_is(self):
        ep, m = _endpoint()
        m.post.return_value = {}
        order = {"symbol": "tBTCUSD"}
        ep.submit_recurring_algo_order(order)
        assert m.post.call_args.kwargs["body"] is not order


class TestUpdateRecurringAlgoOrder:
    def test_path_and_body_carry_the_id(self):
        ep, m = _endpoint()
        m.post.return_value = {"algoOrderId": AO_ID}

        ep.update_recurring_algo_order(AO_ID, {"amount": "0.02"})
        m.post.assert_called_once_with(
            f"auth/w/ext/recurring-ao/update/{AO_ID}",
            body={"amount": "0.02", "algoOrderId": AO_ID},
            raw_keys=True,
        )

    def test_matching_id_in_the_order_is_accepted(self):
        ep, m = _endpoint()
        m.post.return_value = {}
        ep.update_recurring_algo_order(
            AO_ID, {"algoOrderId": AO_ID, "status": "paused"}
        )
        assert m.post.call_args.kwargs["body"] == {
            "algoOrderId": AO_ID,
            "status": "paused",
        }

    def test_no_order_sends_only_the_id(self):
        ep, m = _endpoint()
        m.post.return_value = {}
        ep.update_recurring_algo_order(AO_ID)
        assert m.post.call_args.kwargs["body"] == {"algoOrderId": AO_ID}

    def test_a_conflicting_id_is_refused_before_sending(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.update_recurring_algo_order(AO_ID, {"algoOrderId": "other"})
        m.post.assert_not_called()

    def test_a_none_id_in_the_order_is_a_conflict(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.update_recurring_algo_order(AO_ID, {"algoOrderId": None})
        m.post.assert_not_called()

    @pytest.mark.parametrize("bad", [*BAD_IDS, None, 123, True])
    def test_rejects_a_bad_id(self, bad):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.update_recurring_algo_order(bad, {"amount": "1"})
        m.post.assert_not_called()


class TestCancelRecurringAlgoOrder:
    def test_path_and_body(self):
        ep, m = _endpoint()
        m.post.return_value = {"algoOrderId": AO_ID, "status": "cancelled"}

        assert ep.cancel_recurring_algo_order(AO_ID) == {
            "algoOrderId": AO_ID,
            "status": "cancelled",
        }
        m.post.assert_called_once_with(
            f"auth/w/ext/recurring-ao/cancel/{AO_ID}", body={}, raw_keys=True
        )

    @pytest.mark.parametrize("bad", [*BAD_IDS, None, 123, True])
    def test_rejects_a_bad_id(self, bad):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.cancel_recurring_algo_order(bad)
        m.post.assert_not_called()


class TestCurrencyConversion:
    @pytest.mark.parametrize("amount", ["10.5", 10.5, Decimal("10.5")])
    def test_path_and_body(self, amount):
        ep, m = _endpoint()
        m.post.return_value = [1]

        assert ep.currency_conversion("USD", "UST", amount) == [1]
        m.post.assert_called_once_with(
            "auth/w/ext/currency/conversion",
            body={"ccy1": "USD", "ccy2": "UST", "amount": amount},
            raw_keys=True,
        )

    @pytest.mark.parametrize(
        ("ccy1", "ccy2", "amount"),
        [("", "UST", "1"), ("USD", "", "1"), ("USD", "UST", None)],
    )
    def test_required_params(self, ccy1, ccy2, amount):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.currency_conversion(ccy1, ccy2, amount)
        m.post.assert_not_called()


_CANCEL = (
    f"auth/w/ext/recurring-ao/cancel/{AO_ID}",
    lambda ep: ep.cancel_recurring_algo_order(AO_ID),
)
_NON_CANCEL = [
    (
        "auth/w/ext/recurring-ao/create",
        lambda ep: ep.submit_recurring_algo_order({"symbol": "tBTCUSD"}),
    ),
    (
        f"auth/w/ext/recurring-ao/update/{AO_ID}",
        lambda ep: ep.update_recurring_algo_order(AO_ID, {"amount": "1"}),
    ),
    (
        "auth/w/ext/currency/conversion",
        lambda ep: ep.currency_conversion("USD", "UST", "1"),
    ),
]
_NON_CANCEL_IDS = ["create", "update", "conversion"]
_WRITES = [*_NON_CANCEL, _CANCEL]
_IDS = [*_NON_CANCEL_IDS, "cancel"]


class TestRefusedWrites:
    @pytest.mark.parametrize(
        ("endpoint", "call"), _NON_CANCEL, ids=_NON_CANCEL_IDS
    )
    @pytest.mark.parametrize("mode", [None, "raise", "raise_except_cancel"])
    def test_a_refused_notification_raises(self, endpoint, call, mode):
        ep, m = _endpoint(mode)
        m.post.return_value = _refusal()
        with pytest.raises(RefusedWriteError) as info:
            call(ep)
        assert info.value.endpoint == endpoint
        assert info.value.outcome_unknown is False
        assert info.value.retryable is False
        m.post.assert_called_once()

    @pytest.mark.parametrize("mode", [None, "raise_except_cancel"])
    def test_a_refused_cancel_returns_under_the_default(self, mode):
        ep, m = _endpoint(mode)
        m.post.return_value = _refusal()
        assert _CANCEL[1](ep) == _refusal()
        m.post.assert_called_once()

    def test_a_refused_cancel_raises_in_raise_mode(self):
        ep, m = _endpoint("raise")
        m.post.return_value = _refusal()
        with pytest.raises(RefusedWriteError) as info:
            _CANCEL[1](ep)
        assert info.value.endpoint == _CANCEL[0]

    @pytest.mark.parametrize(("endpoint", "call"), _WRITES, ids=_IDS)
    def test_return_mode_returns_the_reply(self, endpoint, call):
        ep, m = _endpoint("return")
        m.post.return_value = _refusal()
        assert call(ep) == _refusal()

    @pytest.mark.parametrize(("endpoint", "call"), _WRITES, ids=_IDS)
    def test_an_object_reply_is_not_a_refusal(self, endpoint, call):
        ep, m = _endpoint("raise")
        m.post.return_value = {"status": "ERROR"}
        assert call(ep) == {"status": "ERROR"}


_POST = "bfxapi.rest._interface.middleware.requests.post"
_CAMEL_BODY = '{"algoOrderId": "a1", "nextRun": {"orderType": "LIMIT"}}'


def _response(body: str, status: int = 200) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = body.encode()
    r.encoding = "utf-8"
    r.headers = CaseInsensitiveDict({})
    return r


def _real() -> RestAuthEndpoints:
    return RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s"
    )


class TestThroughTheMiddleware:
    @pytest.mark.parametrize(("endpoint", "call"), _WRITES, ids=_IDS)
    def test_keys_stay_camel_case(self, endpoint, call):
        with patch(_POST) as post:
            post.return_value = _response(_CAMEL_BODY)
            reply = call(_real())

        assert reply == {"algoOrderId": "a1", "nextRun": {"orderType": "LIMIT"}}
        post.assert_called_once()
        assert post.call_args.kwargs["url"] == (
            f"https://api.example.com/{endpoint}"
        )

    @pytest.mark.parametrize(
        ("endpoint", "call"), _NON_CANCEL, ids=_NON_CANCEL_IDS
    )
    def test_a_refused_notification_raises(self, endpoint, call):
        refusal = '[1, "ao-req", null, null, null, 10001, "ERROR", "denied"]'
        with patch(_POST) as post:
            post.return_value = _response(refusal)
            with pytest.raises(RefusedWriteError) as info:
                call(_real())
        assert info.value.endpoint == endpoint
        post.assert_called_once()

    @pytest.mark.parametrize(("endpoint", "call"), _WRITES, ids=_IDS)
    def test_a_read_timeout_is_outcome_unknown(self, endpoint, call):
        with patch(_POST) as post:
            post.side_effect = requests.exceptions.ReadTimeout("slow")
            with pytest.raises(NetworkError) as info:
                call(_real())
        assert info.value.outcome_unknown is True
        assert info.value.retryable is False
        assert is_retryable(info.value) is False
        post.assert_called_once()

    def test_conversion_body_on_the_wire(self):
        with patch(_POST) as post:
            post.return_value = _response("[1]")
            _real().currency_conversion("USD", "UST", 10.5)
        sent = json.loads(post.call_args.kwargs["data"])
        assert sent == {"ccy1": "USD", "ccy2": "UST", "amount": "10.5"}

    def test_update_body_on_the_wire(self):
        with patch(_POST) as post:
            post.return_value = _response("{}")
            _real().update_recurring_algo_order(
                AO_ID, {"amount": Decimal("0.02"), "note": None}
            )
        sent = json.loads(post.call_args.kwargs["data"])
        assert sent == {"amount": "0.02", "algoOrderId": AO_ID}

    @pytest.mark.parametrize("amount", [float("nan"), float("inf")])
    def test_non_finite_amount_is_never_sent(self, amount):
        with patch(_POST) as post:
            with pytest.raises(NonFiniteNumberError):
                _real().currency_conversion("USD", "UST", amount)
        post.assert_not_called()

    def test_credentials_stay_out_of_errors(self):
        ep = RestAuthEndpoints(
            "https://api.example.com",
            api_key="key-SENTINEL",
            api_secret="secret-SENTINEL",
        )
        with patch(_POST) as post:
            post.side_effect = requests.exceptions.ReadTimeout("slow")
            with pytest.raises(NetworkError) as info:
                ep.currency_conversion("USD", "UST", "1")
        assert "SENTINEL" not in str(info.value)
        assert "SENTINEL" not in repr(info.value)
