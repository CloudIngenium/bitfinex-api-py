"""A write answered HTTP 200 with an ERROR/FAILURE notification raises
RefusedWriteError (G13), per the ``refused_writes`` mode."""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from bfxapi import Client
from bfxapi.rest import BfxRestInterface
from bfxapi.rest._interfaces.rest_auth_endpoints import (
    DEFAULT_REFUSED_WRITES,
    RestAuthEndpoints,
)
from bfxapi.rest.exceptions import (
    BfxApiError,
    RateLimitError,
    RefusedWriteError,
)
from bfxapi.rest.retry import (
    async_retry_with_backoff,
    is_retryable,
    retry_with_backoff,
)
from bfxapi.types import Notification, serializers
from bfxapi.types.labeler import _Serializer

from .test_rest_auth_endpoints import _FUNDING_OFFER, _ORDER


def _blank(serializer: _Serializer[Any]) -> list[Any]:
    """A row of Nones as long as ``serializer``'s labels."""
    return [None] * len(serializer._Serializer__labels)  # type: ignore[attr-defined]


def _endpoint(mode: Any = None) -> tuple[RestAuthEndpoints, MagicMock]:
    kwargs: dict[str, Any] = {} if mode is None else {"refused_writes": mode}
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s", **kwargs
    )
    ep._m = MagicMock()
    return ep, ep._m


def _note(
    data: Any,
    status: Any,
    *,
    kind: str = "on-req",
    code: Any = None,
    text: Any = "Invalid order: not enough exchange balance",
) -> list[Any]:
    return [1609459200000, kind, None, None, data, code, status, text]


Call = Callable[[RestAuthEndpoints], Any]

# (method, endpoint, call, data for a well-formed reply)
_NON_CANCEL_WRITES: list[tuple[str, str, Call, Any]] = [
    (
        "set_settings",
        "auth/w/settings/set",
        lambda ep: ep.set_settings({"api:x": 1}),
        [1],
    ),
    (
        "delete_settings",
        "auth/w/settings/del",
        lambda ep: ep.delete_settings(["api:x"]),
        [1],
    ),
    (
        "submit_order",
        "auth/w/order/submit",
        lambda ep: ep.submit_order("EXCHANGE LIMIT", "tBTCUSD", "0.1", "1"),
        [_ORDER],
    ),
    (
        "update_order",
        "auth/w/order/update",
        lambda ep: ep.update_order(1, price="2"),
        _ORDER,
    ),
    (
        "submit_order_multi (with on)",
        "auth/w/order/multi",
        lambda ep: ep.submit_order_multi(
            [("oc", {"id": 1}), ("on", {"type": "LIMIT"})]
        ),
        [],
    ),
    (
        "claim_position",
        "auth/w/position/claim",
        lambda ep: ep.claim_position(1),
        _blank(serializers.PositionClaim),
    ),
    (
        "increase_position",
        "auth/w/position/increase",
        lambda ep: ep.increase_position("tBTCUSD", "0.1"),
        _blank(serializers.PositionIncrease),
    ),
    (
        "update_position_funding_type",
        "auth/w/position/update/funding/type",
        lambda ep: ep.update_position_funding_type("tBTCUSD", 1),
        None,
    ),
    (
        "submit_funding_offer",
        "auth/w/funding/offer/submit",
        lambda ep: ep.submit_funding_offer("LIMIT", "fUSD", "100", "0.001", 2),
        _FUNDING_OFFER,
    ),
    (
        "submit_funding_close",
        "auth/w/funding/close",
        lambda ep: ep.submit_funding_close(1),
        None,
    ),
    (
        "toggle_auto_renew",
        "auth/w/funding/auto",
        lambda ep: ep.toggle_auto_renew(1, "USD"),
        _blank(serializers.FundingAutoRenew),
    ),
    (
        "toggle_keep_funding",
        "auth/w/funding/keep",
        lambda ep: ep.toggle_keep_funding("credit", ids=[1]),
        None,
    ),
    (
        "transfer_between_wallets",
        "auth/w/transfer",
        lambda ep: ep.transfer_between_wallets(
            "exchange", "funding", "USD", "USD", "1"
        ),
        _blank(serializers.Transfer),
    ),
    (
        "submit_wallet_withdrawal",
        "auth/w/withdraw",
        lambda ep: ep.submit_wallet_withdrawal(
            "exchange", "bitcoin", "addr", "1"
        ),
        _blank(serializers.Withdrawal),
    ),
    (
        "get_deposit_address",
        "auth/w/deposit/address",
        lambda ep: ep.get_deposit_address("exchange", "bitcoin"),
        _blank(serializers.DepositAddress),
    ),
]

_CANCEL_WRITES: list[tuple[str, str, Call, Any]] = [
    (
        "cancel_order",
        "auth/w/order/cancel",
        lambda ep: ep.cancel_order(id=1),
        _ORDER,
    ),
    (
        "cancel_order_multi",
        "auth/w/order/cancel/multi",
        lambda ep: ep.cancel_order_multi(id=[1]),
        [_ORDER],
    ),
    (
        "cancel_funding_offer",
        "auth/w/funding/offer/cancel",
        lambda ep: ep.cancel_funding_offer(1),
        _FUNDING_OFFER,
    ),
    (
        "cancel_all_funding_offers",
        "auth/w/funding/offer/cancel/all",
        lambda ep: ep.cancel_all_funding_offers("USD"),
        None,
    ),
    (
        "submit_order_multi (cancel only)",
        "auth/w/order/multi",
        lambda ep: ep.submit_order_multi(
            [("oc", {"id": 1}), ("oc_multi", {"id": [2, 3]})]
        ),
        [],
    ),
]


def _ids(cases: list[tuple[str, str, Call, Any]]) -> list[str]:
    return [case[0] for case in cases]


class TestNonCancelWrites:
    @pytest.mark.parametrize(
        "name,endpoint,call,data",
        _NON_CANCEL_WRITES,
        ids=_ids(_NON_CANCEL_WRITES),
    )
    @pytest.mark.parametrize("mode", [None, "raise", "raise_except_cancel"])
    @pytest.mark.parametrize("status", ["ERROR", "FAILURE", "error", "Failure"])
    def test_refused_status_raises(
        self,
        name: str,
        endpoint: str,
        call: Call,
        data: Any,
        mode: Any,
        status: str,
    ) -> None:
        ep, m = _endpoint(mode)
        reply = _note(data, status, kind="xx-req", code=10001)
        m.post.return_value = reply

        with pytest.raises(RefusedWriteError) as caught:
            call(ep)

        err = caught.value
        assert err.endpoint == endpoint
        assert err.notification_status == status
        assert err.notification is reply
        assert err.raw is reply
        assert err.notification_code == 10001
        assert err.code == 10001
        assert err.notification_type == "xx-req"
        assert err.text == "Invalid order: not enough exchange balance"
        assert err.method == "POST"
        assert err.error_code == "ERR_WRITE_REFUSED"
        assert err.status_code == 200
        assert err.retryable is False
        assert err.outcome_unknown is False
        assert err.order_gone is False
        assert str(err) == (
            f"ERR_WRITE_REFUSED: POST {endpoint} answered {status}: "
            "Invalid order: not enough exchange balance"
        )

    @pytest.mark.parametrize(
        "name,endpoint,call,data",
        _NON_CANCEL_WRITES,
        ids=_ids(_NON_CANCEL_WRITES),
    )
    def test_return_mode_returns_the_notification(
        self, name: str, endpoint: str, call: Call, data: Any
    ) -> None:
        ep, m = _endpoint("return")
        m.post.return_value = _note(data, "ERROR")

        result = call(ep)

        assert isinstance(result, Notification)
        assert result.status == "ERROR"

    @pytest.mark.parametrize(
        "name,endpoint,call,data",
        _NON_CANCEL_WRITES,
        ids=_ids(_NON_CANCEL_WRITES),
    )
    @pytest.mark.parametrize("status", ["SUCCESS", "INFO", "PENDING", None])
    def test_other_statuses_return_as_before(
        self, name: str, endpoint: str, call: Call, data: Any, status: Any
    ) -> None:
        ep, m = _endpoint("raise")
        m.post.return_value = _note(data, status)

        result = call(ep)

        assert isinstance(result, Notification)
        assert result.status == status


class TestCancelWrites:
    @pytest.mark.parametrize(
        "name,endpoint,call,data", _CANCEL_WRITES, ids=_ids(_CANCEL_WRITES)
    )
    @pytest.mark.parametrize("mode", [None, "raise_except_cancel", "return"])
    def test_cancel_returns_the_notification(
        self, name: str, endpoint: str, call: Call, data: Any, mode: Any
    ) -> None:
        ep, m = _endpoint(mode)
        m.post.return_value = _note(data, "ERROR", text="Order not found.")

        result = call(ep)

        assert isinstance(result, Notification)
        assert result.status == "ERROR"
        assert result.text == "Order not found."

    @pytest.mark.parametrize(
        "name,endpoint,call,data", _CANCEL_WRITES, ids=_ids(_CANCEL_WRITES)
    )
    @pytest.mark.parametrize("status", ["ERROR", "failure"])
    def test_raise_mode_raises_on_cancel(
        self, name: str, endpoint: str, call: Call, data: Any, status: str
    ) -> None:
        ep, m = _endpoint("raise")
        m.post.return_value = _note(data, status, text="Order not found.")

        with pytest.raises(RefusedWriteError) as caught:
            call(ep)

        assert caught.value.endpoint == endpoint
        assert caught.value.order_gone is True

    @pytest.mark.parametrize(
        "name,endpoint,call,data", _CANCEL_WRITES, ids=_ids(_CANCEL_WRITES)
    )
    @pytest.mark.parametrize(
        "mode", [None, "raise", "raise_except_cancel", "return"]
    )
    def test_success_cancel_returns_in_every_mode(
        self, name: str, endpoint: str, call: Call, data: Any, mode: Any
    ) -> None:
        ep, m = _endpoint(mode)
        m.post.return_value = _note(data, "SUCCESS")

        assert call(ep).status == "SUCCESS"


class TestOrderMulti:
    def test_top_level_success_with_a_per_op_error_returns(self) -> None:
        ep, m = _endpoint("raise")
        m.post.return_value = _note(
            [
                _note([_ORDER], "SUCCESS", kind="on-req"),
                _note(None, "ERROR", kind="ou-req", text="Order not found."),
            ],
            "SUCCESS",
            kind="ox_multi-req",
        )

        result = ep.submit_order_multi(
            [("on", {"type": "LIMIT"}), ("ou", {"id": 1})]
        )

        assert result.status == "SUCCESS"
        assert [op.status for op in result.data] == ["SUCCESS", "ERROR"]

    def test_oc_multi_all_is_a_cancel_under_the_default(self) -> None:
        ep, m = _endpoint()
        m.post.return_value = _note(
            [], "ERROR", kind="ox_multi-req", text="Order not found."
        )

        result = ep.submit_order_multi([("oc_multi", {"all": 1})])

        assert result.status == "ERROR"

    def test_oc_multi_all_raises_under_raise(self) -> None:
        ep, m = _endpoint("raise")
        m.post.return_value = _note(
            [], "ERROR", kind="ox_multi-req", text="Order not found."
        )

        with pytest.raises(RefusedWriteError) as info:
            ep.submit_order_multi([("oc_multi", {"all": 1})])
        assert info.value.order_gone is True

    def test_top_level_error_raises_for_a_mixed_batch(self) -> None:
        ep, _ = _endpoint()
        ep._m.post.return_value = _note([], "ERROR", kind="ox_multi-req")

        with pytest.raises(RefusedWriteError):
            ep.submit_order_multi([("oc", {"id": 1}), ("ou", {"id": 2})])


class TestReplyShapes:
    @pytest.mark.parametrize(
        "reply",
        [
            None,
            [],
            {"status": "ERROR"},
            "ERROR",
            [1, "on-req", None, None, None, None],  # 6 slots: no STATUS
            [1, "on-req", None, None, None, None, 7, "x"],  # non-str STATUS
        ],
    )
    def test_non_notification_body_is_not_refused(self, reply: Any) -> None:
        assert RefusedWriteError.from_reply("auth/w/x", reply) is None

    def test_short_notification_without_text(self) -> None:
        err = RefusedWriteError.from_reply(
            "auth/w/x", [1, 5, None, None, None, True, "ERROR"]
        )
        assert err is not None
        assert err.text == ""
        assert err.notification_type is None
        assert err.notification_code is None
        assert err.code is None
        assert str(err) == "ERR_WRITE_REFUSED: POST auth/w/x answered ERROR"

    def test_string_code_is_kept_but_not_the_int_code(self) -> None:
        err = RefusedWriteError.from_reply(
            "auth/w/x", _note(None, "ERROR", code="E1")
        )
        assert err is not None
        assert err.notification_code == "E1"
        assert err.code is None

    @pytest.mark.parametrize(
        "text,gone",
        [
            ("Order not found.", True),
            ("ORDER NOT FOUND", True),
            ("Offer not found", True),
            ("Order does not exist", True),
            ("Order already cancelled", True),
            ("order already canceled", True),
            ("Order already completed", True),
            ("Invalid order: not enough exchange balance", False),
            ("", False),
            (None, False),
        ],
    )
    def test_order_gone(self, text: Any, gone: bool) -> None:
        err = RefusedWriteError.from_reply(
            "auth/w/order/cancel", _note(None, "ERROR", text=text)
        )
        assert err is not None
        assert err.order_gone is gone

    def test_is_a_bfx_api_error(self) -> None:
        err = RefusedWriteError("auth/w/x", _note(None, "ERROR"))
        assert isinstance(err, BfxApiError)


class TestRetry:
    def _err(self, text: str = "timeout connection reset") -> RefusedWriteError:
        return RefusedWriteError("auth/w/x", _note(None, "ERROR", text=text))

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_never_retryable(self, idempotent: bool) -> None:
        assert is_retryable(self._err(), idempotent=idempotent) is False

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_wrapped_by_cause_is_not_retryable(self, idempotent: bool) -> None:
        try:
            try:
                raise self._err()
            except RefusedWriteError as inner:
                raise ConnectionError("connection reset") from inner
        except ConnectionError as outer:
            assert is_retryable(outer, idempotent=idempotent) is False

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_new_failure_while_handling_a_refusal_keeps_its_verdict(
        self, idempotent: bool
    ) -> None:
        # Only __cause__ is followed: a 429 raised inside the handler of a
        # refusal (e.g. while re-reading state) is a new, retryable failure.
        try:
            try:
                raise self._err()
            except RefusedWriteError:
                raise RateLimitError("limit")  # noqa: B904
        except RateLimitError as outer:
            assert isinstance(outer.__context__, RefusedWriteError)
            assert is_retryable(outer, idempotent=idempotent) is True

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_raise_from_refusal_stays_not_retryable(
        self, idempotent: bool
    ) -> None:
        try:
            try:
                raise self._err()
            except RefusedWriteError as refusal:
                raise RateLimitError("limit") from refusal
        except RateLimitError as outer:
            assert is_retryable(outer, idempotent=idempotent) is False

    def test_unrelated_chain_still_retries(self) -> None:
        try:
            try:
                raise ValueError("x")
            except ValueError as inner:
                raise ConnectionRefusedError("refused") from inner
        except ConnectionRefusedError as outer:
            assert is_retryable(outer) is True

    def test_retry_with_backoff_calls_once(self) -> None:
        calls = MagicMock(side_effect=self._err())
        with pytest.raises(RefusedWriteError):
            retry_with_backoff(calls, max_attempts=3, idempotent=True)
        assert calls.call_count == 1

    async def test_async_retry_with_backoff_calls_once(self) -> None:
        calls = 0

        def call() -> None:
            nonlocal calls
            calls += 1
            raise self._err()

        with pytest.raises(RefusedWriteError):
            await async_retry_with_backoff(
                call, max_attempts=3, idempotent=True
            )
        assert calls == 1


class TestConstruction:
    def test_default_mode_is_raise_except_cancel(self) -> None:
        ep, _ = _endpoint()
        assert ep._refused_writes == "raise_except_cancel"

    def test_client_default_mode_is_raise_except_cancel(self) -> None:
        assert Client().rest.auth._refused_writes == "raise_except_cancel"
        assert DEFAULT_REFUSED_WRITES == "raise_except_cancel"

    def test_reexported_from_the_package(self) -> None:
        import bfxapi
        import bfxapi.rest

        assert bfxapi.RefusedWriteError is RefusedWriteError
        assert bfxapi.rest.RefusedWriteError is RefusedWriteError
        assert bfxapi.DEFAULT_REFUSED_WRITES == DEFAULT_REFUSED_WRITES
        assert bfxapi.rest.RefusedWrites is bfxapi.RefusedWrites

    def test_unknown_mode_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="refused_writes"):
            _endpoint("ignore")

    @pytest.mark.parametrize("mode", ["raise", "raise_except_cancel", "return"])
    def test_client_passes_the_mode_down(self, mode: Any) -> None:
        client = Client(refused_writes=mode)
        assert client.rest.auth._refused_writes == mode

    def test_rest_interface_passes_the_mode_down(self) -> None:
        rest = BfxRestInterface(
            "https://api.example.com", refused_writes="raise"
        )
        assert rest.auth._refused_writes == "raise"
