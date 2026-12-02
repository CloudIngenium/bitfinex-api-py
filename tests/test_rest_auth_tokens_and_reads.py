"""Auth token pair and the reads the Node fork has (G21).

Each method mirrors bfx-api-node-rest ``src/rest2.ts``: same endpoint, same
body, same semantics. Bitfinex is never called: the middleware is a mock,
or ``requests.post`` is when a test goes through the real middleware.
"""

import json
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

import bfxapi.types
from bfxapi._utils.json_encoder import _PlainJSON
from bfxapi.rest._interfaces.rest_auth_endpoints import RestAuthEndpoints
from bfxapi.rest.exceptions import (
    RefusedWriteError,
    RequestParameterError,
    UnexpectedReplyError,
)
from bfxapi.types import (
    CoreSetting,
    LightningInvoicePayment,
    WalletHistory,
    WeightedAverages,
)
from bfxapi.types.labeler import decimal_mode_scope


def _endpoint(mode: Any = None) -> tuple[RestAuthEndpoints, MagicMock]:
    kwargs: dict[str, Any] = {} if mode is None else {"refused_writes": mode}
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s", **kwargs
    )
    ep._m = MagicMock()
    return ep, ep._m


def _refusal() -> list[Any]:
    return [1, "token-req", None, None, None, 10001, "ERROR", "denied"]


TOKEN = "pub:api:665b6328-cc1e-4627-8caf-9ea5ddb8dfb0-caps:a:o:f-write"


class TestGenerateToken:
    def test_minimal_body(self):
        ep, m = _endpoint()
        m.post.return_value = [TOKEN]

        assert ep.generate_token("api") == TOKEN
        m.post.assert_called_once_with(
            "auth/w/token",
            body={
                "scope": "api",
                "ttl": None,
                "caps": None,
                "writePermission": None,
                "_cust_ip": None,
            },
        )

    def test_full_body(self):
        ep, m = _endpoint()
        m.post.return_value = [TOKEN]

        ep.generate_token(
            "api",
            ttl=300,
            caps=["a", "o", "f"],
            write_permission=True,
            cust_ip="203.0.113.7",
        )
        body = m.post.call_args.kwargs["body"]
        assert body["ttl"] == 300
        assert body["caps"] == ["a", "o", "f"]
        assert body["_cust_ip"] == "203.0.113.7"
        # A documented JSON boolean: sent as true, not 1.
        assert isinstance(body["writePermission"], _PlainJSON)
        assert body["writePermission"].value is True

    def test_scope_is_required(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.generate_token("")
        m.post.assert_not_called()

    @pytest.mark.parametrize("reply", [[], {}, [1], None, "x"])
    def test_unexpected_reply_raises(self, reply):
        ep, m = _endpoint()
        m.post.return_value = reply
        with pytest.raises(UnexpectedReplyError):
            ep.generate_token("api")

    @pytest.mark.parametrize(
        ("reply", "shape"),
        [
            ([[TOKEN]], "list of length 1"),
            ({"token": TOKEN}, "dict"),
            (TOKEN, "str"),
        ],
    )
    def test_unexpected_reply_message_hides_the_token(self, reply, shape):
        ep, m = _endpoint()
        m.post.return_value = reply
        with pytest.raises(UnexpectedReplyError) as info:
            ep.generate_token("api")
        assert TOKEN not in str(info.value)
        assert "665b6328" not in str(info.value)
        assert str(info.value) == f"Unexpected token reply: {shape}"
        assert info.value.raw == reply

    def test_a_refused_notification_raises(self):
        ep, m = _endpoint()
        m.post.return_value = _refusal()
        with pytest.raises(RefusedWriteError) as info:
            ep.generate_token("api")
        assert info.value.endpoint == "auth/w/token"


class TestInvalidateAuthToken:
    def test_body_and_reply(self):
        ep, m = _endpoint()
        m.post.return_value = [1]

        assert ep.invalidate_auth_token(TOKEN) == [1]
        m.post.assert_called_once_with(
            "auth/w/token/del", body={"token": TOKEN}
        )

    def test_token_is_required(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.invalidate_auth_token("")
        m.post.assert_not_called()

    def test_a_refused_notification_raises(self):
        ep, m = _endpoint()
        m.post.return_value = _refusal()
        with pytest.raises(RefusedWriteError) as info:
            ep.invalidate_auth_token(TOKEN)
        assert info.value.endpoint == "auth/w/token/del"

    def test_return_mode_returns_the_reply(self):
        ep, m = _endpoint("return")
        m.post.return_value = _refusal()
        assert ep.invalidate_auth_token(TOKEN) == _refusal()


_WALLET_HIST_ROW = ["exchange", "USD", 100.5, 0, 90.25, None, 1700000000000]


class TestWalletsHistory:
    def test_rows_and_body(self):
        ep, m = _endpoint()
        m.post.return_value = [_WALLET_HIST_ROW]

        rows = ep.get_wallets_history(currency="USD", end=1700000000001)

        m.post.assert_called_once_with(
            "auth/r/wallets/hist",
            body={"currency": "USD", "end": 1700000000001},
        )
        assert rows == [
            WalletHistory(
                wallet_type="exchange",
                currency="USD",
                balance=100.5,
                unsettled_interest=0,
                available_balance=90.25,
                mts_update=1700000000000,
            )
        ]

    def test_no_args_sends_nones(self):
        ep, m = _endpoint()
        m.post.return_value = []
        assert ep.get_wallets_history() == []
        m.post.assert_called_once_with(
            "auth/r/wallets/hist", body={"currency": None, "end": None}
        )

    def test_decimal_mode(self):
        ep, m = _endpoint()
        m.post.return_value = [_WALLET_HIST_ROW]
        with decimal_mode_scope(True):
            row = ep.get_wallets_history()[0]
        assert row.balance == Decimal("100.5")
        assert row.available_balance == Decimal("90.25")


class TestCoreSettings:
    def test_rows_and_body(self):
        ep, m = _endpoint()
        m.post.return_value = [["notify_email", 1], ["hidden", ["a", "b"]]]

        rows = ep.get_core_settings(["notify_email", "hidden"])

        m.post.assert_called_once_with(
            "auth/r/settings/core",
            body={"keys": ["notify_email", "hidden"]},
            raw_keys=True,
        )
        assert rows == [
            CoreSetting(key="notify_email", value=1),
            CoreSetting(key="hidden", value=["a", "b"]),
        ]

    def test_decimal_mode_keeps_values_as_received(self):
        ep, m = _endpoint()
        m.post.return_value = [["notify_email", 1], ["hidden", True]]

        with decimal_mode_scope(True):
            rows = ep.get_core_settings(["notify_email", "hidden"])

        assert rows == [
            CoreSetting(key="notify_email", value=1),
            CoreSetting(key="hidden", value=True),
        ]
        assert type(rows[0].value) is int
        assert rows[1].value is True


_AVERAGES = [12, 1000.0, 0.5, None, 900.0, 0.45, None, 2000.0, 2000.5, None]
_AVERAGES += [1600000000000, 1700000000000]


class TestWeightedAverages:
    def test_row_and_body(self):
        ep, m = _endpoint()
        m.post.return_value = _AVERAGES

        avg = ep.get_weighted_averages(
            symbol="tBTCUSD", start=1, end=2, limit=3
        )

        m.post.assert_called_once_with(
            "auth/r/trades/calc",
            body={"symbol": "tBTCUSD", "start": 1, "end": 2, "limit": 3},
        )
        assert avg == WeightedAverages(
            trade_count=12,
            sum_buying_spent=1000.0,
            sum_buying_amount=0.5,
            sum_selling_spent=900.0,
            sum_selling_amount=0.45,
            buying_weighted_price=2000.0,
            selling_weighted_price=2000.5,
            first_trade_mts=1600000000000,
            last_trade_mts=1700000000000,
        )

    def test_decimal_mode_converts_the_money_fields(self):
        ep, m = _endpoint()
        m.post.return_value = _AVERAGES
        with decimal_mode_scope(True):
            avg = ep.get_weighted_averages()
        assert avg.sum_buying_spent == Decimal("1000.0")
        assert avg.selling_weighted_price == Decimal("2000.5")
        assert avg.trade_count == 12

    def test_a_short_reply_raises(self):
        ep, m = _endpoint()
        m.post.return_value = [1, 2]
        with pytest.raises(AssertionError):
            ep.get_weighted_averages()


class TestPerformance:
    def test_passes_params_and_returns_the_reply(self):
        ep, m = _endpoint()
        m.post.return_value = [[1700000000000, 1.5]]

        assert ep.get_performance({"limit": 5}) == [[1700000000000, 1.5]]
        m.post.assert_called_once_with(
            "auth/r/stats/perf:1D/hist", body={"limit": 5}, raw_keys=True
        )

    def test_no_params_sends_an_empty_body(self):
        ep, m = _endpoint()
        m.post.return_value = []
        ep.get_performance()
        m.post.assert_called_once_with(
            "auth/r/stats/perf:1D/hist", body={}, raw_keys=True
        )


_PAYMENT = {
    "payment_hash": "abc",
    "created_at": 1700000000000,
    "invoice_expiry": 1700000600000,
    "invoice": "lnbc1...",
    "recipient_pub_key": "02ab",
    "memo": "coffee",
    "amount": "0.0001",
    "bfx_amount": "0.0001",
    "state": "completed",
}


class TestLnxInvoicePayments:
    def test_list_by_user(self):
        ep, m = _endpoint()
        m.post.return_value = {"payments": [_PAYMENT]}

        rows = ep.get_lnx_invoice_payments("getPaymentsByUser", offset=10)

        m.post.assert_called_once_with(
            "auth/r/ext/invoice/payments",
            body={"action": "getPaymentsByUser", "query": {"offset": 10}},
        )
        assert rows == [LightningInvoicePayment(**_PAYMENT)]

    def test_invoices_by_user(self):
        ep, m = _endpoint()
        m.post.return_value = {"invoices": [_PAYMENT, _PAYMENT]}
        assert len(ep.get_lnx_invoice_payments("getInvoicesByUser")) == 2
        assert m.post.call_args.kwargs["body"]["query"] == {}

    def test_by_id_wraps_the_single_object(self):
        ep, m = _endpoint()
        m.post.return_value = _PAYMENT

        rows = ep.get_lnx_invoice_payments("getInvoiceById", txid="abc")

        m.post.assert_called_once_with(
            "auth/r/ext/invoice/payments",
            body={"action": "getInvoiceById", "query": {"txid": "abc"}},
        )
        assert rows == [LightningInvoicePayment(**_PAYMENT)]

    def test_optional_fields_may_be_missing(self):
        ep, m = _endpoint()
        payment = {
            k: v
            for k, v in _PAYMENT.items()
            if k not in ("memo", "invoice_expiry")
        }
        m.post.return_value = payment
        row = ep.get_lnx_invoice_payments("getPaymentById", txid="abc")[0]
        assert row.memo is None
        assert row.invoice_expiry is None

    def test_by_id_requires_txid(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.get_lnx_invoice_payments("getPaymentById")
        m.post.assert_not_called()

    def test_unknown_action_is_rejected(self):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.get_lnx_invoice_payments("payInvoice")  # type: ignore[arg-type]
        m.post.assert_not_called()

    @pytest.mark.parametrize(
        ("action", "key"),
        [("getPaymentsByUser", "payments"), ("getInvoicesByUser", "invoices")],
    )
    def test_list_accepts_the_wrapped_and_the_bare_list(self, action, key):
        ep, m = _endpoint()
        expected = [LightningInvoicePayment(**_PAYMENT)] * 2

        m.post.return_value = {key: [_PAYMENT, _PAYMENT]}
        assert ep.get_lnx_invoice_payments(action) == expected

        m.post.return_value = [_PAYMENT, _PAYMENT]
        assert ep.get_lnx_invoice_payments(action) == expected

    def test_an_empty_bare_list_is_no_rows(self):
        ep, m = _endpoint()
        m.post.return_value = []
        assert ep.get_lnx_invoice_payments("getPaymentsByUser") == []

    @pytest.mark.parametrize(
        "reply", [[1], [_PAYMENT, "x"], "x", {"payments": "x"}, {}, None]
    )
    def test_unexpected_reply_raises(self, reply):
        ep, m = _endpoint()
        m.post.return_value = reply
        with pytest.raises(UnexpectedReplyError):
            ep.get_lnx_invoice_payments("getPaymentsByUser")


class TestRecurringAlgoOrderReads:
    def test_detail(self):
        ep, m = _endpoint()
        m.post.return_value = {"algoOrderId": "a1b2-c3d4_e5"}

        assert ep.get_recurring_algo_order("a1b2-c3d4_e5") == {
            "algoOrderId": "a1b2-c3d4_e5"
        }
        m.post.assert_called_once_with(
            "auth/r/ext/recurring-ao/detail/a1b2-c3d4_e5",
            body={},
            raw_keys=True,
        )

    @pytest.mark.parametrize("bad", ["", "a/b", "../x", "a b", "a?b"])
    def test_detail_rejects_a_bad_id(self, bad):
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError):
            ep.get_recurring_algo_order(bad)
        m.post.assert_not_called()

    def test_list(self):
        ep, m = _endpoint()
        m.post.return_value = []
        ep.get_recurring_algo_orders({"status": "active"})
        m.post.assert_called_once_with(
            "auth/r/ext/recurring-ao/list",
            body={"status": "active"},
            raw_keys=True,
        )

    def test_child_orders(self):
        ep, m = _endpoint()
        m.post.return_value = []
        ep.get_recurring_ao_orders({"limit": 5})
        m.post.assert_called_once_with(
            "auth/r/ext/recurring-ao/order/list",
            body={"limit": 5},
            raw_keys=True,
        )

    def test_no_params_sends_an_empty_body(self):
        ep, m = _endpoint()
        m.post.return_value = []
        ep.get_recurring_algo_orders()
        ep.get_recurring_ao_orders()
        assert [c.kwargs["body"] for c in m.post.call_args_list] == [{}, {}]


_POST = "bfxapi.rest._interface.middleware.requests.post"
_CAMEL_BODY = '[{"algoOrderId": "a1", "nextRun": {"orderType": "LIMIT"}}]'


def _camel_response() -> requests.Response:
    r = requests.Response()
    r.status_code = 200
    r._content = _CAMEL_BODY.encode()
    r.encoding = "utf-8"
    r.headers = CaseInsensitiveDict({})
    return r


class TestAsReceivedThroughTheMiddleware:
    """The "as received" reads keep object keys camelCase end to end: the
    middleware's default decoder would snake-case them."""

    @pytest.mark.parametrize(
        "call",
        [
            lambda ep: ep.get_performance({"limit": 5}),
            lambda ep: ep.get_recurring_algo_order("a1"),
            lambda ep: ep.get_recurring_algo_orders({"status": "active"}),
            lambda ep: ep.get_recurring_ao_orders({"limit": 5}),
        ],
    )
    def test_keys_stay_camel_case(self, call):
        ep = RestAuthEndpoints(
            "https://api.example.com", api_key="k", api_secret="s"
        )
        with patch(_POST) as post:
            post.return_value = _camel_response()
            reply = call(ep)

        assert reply == [
            {"algoOrderId": "a1", "nextRun": {"orderType": "LIMIT"}}
        ]
        post.assert_called_once()

    def test_params_go_out_with_the_wire_encoding(self):
        ep = RestAuthEndpoints(
            "https://api.example.com", api_key="k", api_secret="s"
        )
        with patch(_POST) as post:
            post.return_value = _camel_response()
            ep.get_recurring_algo_orders(
                {"active": True, "rate": 0.5, "skip": None}
            )

        sent = json.loads(post.call_args.kwargs["data"])
        assert sent == {"active": 1, "rate": "0.5"}


@pytest.mark.parametrize(
    "name",
    [
        "CoreSetting",
        "LightningInvoicePayment",
        "WalletHistory",
        "WeightedAverages",
    ],
)
def test_new_types_are_exported(name):
    assert name in bfxapi.types.__all__
    assert getattr(bfxapi.types, name) is not None
