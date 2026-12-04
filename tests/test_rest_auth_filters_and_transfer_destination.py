"""G35/G36: documented filters on active orders and positions, and transfers
to another account.

- ``get_orders``: ``id`` is an int64 array, plus ``gid``, ``cid`` and
  ``cid_date`` (https://docs.bitfinex.com/reference/rest-auth-retrieve-orders).
- ``get_positions_history`` / ``get_positions_snapshot``: an ``id`` filter
  (rest-auth-positions-hist, rest-auth-positions-snap).
- ``transfer_between_wallets``: ``email_dst``, ``user_id_dst`` and
  ``tfaToken`` (rest-auth-transfer), checked as bfx-api-node-rest does (G7).

Every test asserts the exact endpoint and body the middleware receives, and
the JSON that goes on the wire; nothing reaches the network.
"""

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from bfxapi.rest._interface.middleware import _encode_body
from bfxapi.rest._interfaces.rest_auth_endpoints import RestAuthEndpoints
from bfxapi.rest.exceptions import RefusedWriteError, RequestParameterError


def _endpoint(reply: Any = None) -> tuple[RestAuthEndpoints, MagicMock]:
    ep = RestAuthEndpoints(
        "https://api.example.com", api_key="k", api_secret="s"
    )
    ep._m = MagicMock()
    ep._m.post.return_value = [] if reply is None else reply
    return ep, ep._m


def _sent(mock_m: MagicMock) -> tuple[str, Any, Any]:
    """(endpoint, body as passed, body as sent on the wire)."""
    mock_m.post.assert_called_once()
    endpoint = mock_m.post.call_args.args[0]
    body = mock_m.post.call_args.kwargs["body"]
    wire = _encode_body(body)
    return endpoint, body, None if wire is None else json.loads(wire)


def _transfer_reply(status: str = "SUCCESS") -> list[Any]:
    data = [1, "exchange", "exchange", None, "USD", "USD", None, 10.0]
    return [0, "acc_tf", None, None, data, None, status, "ok"]


class TestGetOrdersFilters:
    def test_no_filter_sends_an_empty_body(self) -> None:
        ep, m = _endpoint()
        ep.get_orders()
        endpoint, _, wire = _sent(m)
        assert endpoint == "auth/r/orders"
        # Unset filters are dropped, as ``{"id": None}`` was before.
        assert wire == {}

    def test_int_ids_go_out_as_an_int_array(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(ids=[1234567, 89])
        endpoint, body, wire = _sent(m)
        assert endpoint == "auth/r/orders"
        assert body["id"] == [1234567, 89]
        assert wire == {"id": [1234567, 89]}

    def test_digit_string_ids_still_accepted_and_sent_as_ints(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(symbol="tBTCUSD", ids=["1234567", 89])
        endpoint, _, wire = _sent(m)
        assert endpoint == "auth/r/orders/tBTCUSD"
        assert wire == {"id": [1234567, 89]}

    def test_tuple_ids_accepted(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(ids=(5,))
        assert _sent(m)[2] == {"id": [5]}

    @pytest.mark.parametrize("ids", [[], ()])
    def test_empty_ids_refused_before_sending(self, ids: Any) -> None:
        # ``"id": []`` may read as no filter and list every active order.
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="at least one"):
            ep.get_orders(ids=ids)
        m.post.assert_not_called()

    @pytest.mark.parametrize(
        "ids",
        [
            ["abc"],
            ["12a"],
            [" 12"],
            ["-1"],
            [0],
            [-5],
            [True],
            [1.5],
            [None],
            [2**63],
            "123",
            b"123",
            123,
        ],
    )
    def test_bad_ids_raise_before_sending(self, ids: Any) -> None:
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="ids"):
            ep.get_orders(ids=ids)
        m.post.assert_not_called()

    def test_gid_filter(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(gid=7)
        endpoint, _, wire = _sent(m)
        assert endpoint == "auth/r/orders"
        assert wire == {"gid": 7}

    def test_cid_with_cid_date(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(symbol="tETHUSD", cid=123, cid_date="2026-12-01")
        endpoint, _, wire = _sent(m)
        assert endpoint == "auth/r/orders/tETHUSD"
        assert wire == {"cid": 123, "cid_date": "2026-12-01"}

    def test_all_filters_together(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(ids=[1], gid=2, cid=3, cid_date="2026-01-31")
        assert _sent(m)[2] == {
            "id": [1],
            "gid": 2,
            "cid": 3,
            "cid_date": "2026-01-31",
        }

    @pytest.mark.parametrize(
        "kwargs",
        [{"cid": 123}, {"cid_date": "2026-12-01"}],
    )
    def test_cid_and_cid_date_go_together(self, kwargs: Any) -> None:
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="cid and cid_date"):
            ep.get_orders(**kwargs)
        m.post.assert_not_called()

    @pytest.mark.parametrize("cid_date", ["2026/12/01", "20261201", "x", 1])
    def test_cid_date_must_be_a_day(self, cid_date: Any) -> None:
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="YYYY-MM-DD"):
            ep.get_orders(cid=1, cid_date=cid_date)
        m.post.assert_not_called()

    @pytest.mark.parametrize(
        "cid_date", ["2026-02-30", "2026-13-01", "2026-00-10", "2025-02-29"]
    )
    def test_cid_date_must_be_a_real_calendar_date(self, cid_date: str) -> None:
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="real calendar date"):
            ep.get_orders(cid=1, cid_date=cid_date)
        m.post.assert_not_called()

    def test_leap_day_cid_date_accepted(self) -> None:
        ep, m = _endpoint()
        ep.get_orders(cid=1, cid_date="2028-02-29")
        assert _sent(m)[2] == {"cid": 1, "cid_date": "2028-02-29"}

    @pytest.mark.parametrize("name", ["gid", "cid"])
    def test_digit_string_gid_cid_sent_as_numbers(self, name: str) -> None:
        ep, m = _endpoint()
        kwargs: dict[str, Any] = {name: "123"}
        if name == "cid":
            kwargs["cid_date"] = "2026-12-01"
        ep.get_orders(**kwargs)
        assert _sent(m)[2][name] == 123

    @pytest.mark.parametrize("name", ["gid", "cid"])
    @pytest.mark.parametrize(
        "value", [0, -1, True, 1.5, "abc", "-1", " 1", "", 2**63, [1]]
    )
    def test_bad_gid_cid_raise_before_sending(
        self, name: str, value: Any
    ) -> None:
        ep, m = _endpoint()
        kwargs: dict[str, Any] = {name: value}
        if name == "cid":
            kwargs["cid_date"] = "2026-12-01"
        with pytest.raises(RequestParameterError, match=name):
            ep.get_orders(**kwargs)
        m.post.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get_positions_history", "auth/r/positions/hist"),
        ("get_positions_snapshot", "auth/r/positions/snap"),
    ],
)
class TestPositionIdFilter:
    def test_without_id_body_is_unchanged(self, method: str, path: str) -> None:
        ep, m = _endpoint()
        getattr(ep, method)(start="1", end="2", limit=5)
        endpoint, body, wire = _sent(m)
        assert endpoint == path
        assert body == {"start": "1", "end": "2", "limit": 5}
        assert wire == {"start": "1", "end": "2", "limit": 5}

    @pytest.mark.parametrize("given", [123456, "123456"])
    def test_id_sent_as_a_number(
        self, method: str, path: str, given: Any
    ) -> None:
        ep, m = _endpoint()
        getattr(ep, method)(id=given, limit=10)
        endpoint, _, wire = _sent(m)
        assert endpoint == path
        assert wire == {"id": 123456, "limit": 10}

    def test_id_with_the_range(self, method: str, path: str) -> None:
        ep, m = _endpoint()
        getattr(ep, method)(id=9, start="100", end="200")
        assert _sent(m)[2] == {"id": 9, "start": "100", "end": "200"}

    @pytest.mark.parametrize(
        "bad", [0, -1, True, 1.0, "1.0", "abc", "", [1], 2**63]
    )
    def test_bad_id_raises_before_sending(
        self, method: str, path: str, bad: Any
    ) -> None:
        ep, m = _endpoint()
        with pytest.raises(RequestParameterError, match="id must be"):
            getattr(ep, method)(id=bad)
        m.post.assert_not_called()


class TestTransferDestination:
    _ARGS = ("exchange", "exchange", "USD", "USD", "10")
    _BASE = {
        "from": "exchange",
        "to": "exchange",
        "currency": "USD",
        "currency_to": "USD",
        "amount": "10",
    }

    def _transfer(self, **kwargs: Any) -> tuple[str, Any, Any]:
        ep, m = _endpoint(_transfer_reply())
        ep.transfer_between_wallets(*self._ARGS, **kwargs)
        return _sent(m)

    def test_own_wallets_body_is_unchanged(self) -> None:
        endpoint, body, wire = self._transfer()
        assert endpoint == "auth/w/transfer"
        assert body == self._BASE
        assert wire == self._BASE

    def test_email_dst_trimmed(self) -> None:
        _, _, wire = self._transfer(email_dst="  sub@example.com ")
        assert wire == {**self._BASE, "email_dst": "sub@example.com"}

    @pytest.mark.parametrize("given", [42, "42", 2**31 - 1])
    def test_user_id_dst_sent_as_a_number(self, given: Any) -> None:
        _, _, wire = self._transfer(user_id_dst=given)
        assert wire == {**self._BASE, "user_id_dst": int(given)}

    def test_otp_tfa_token(self) -> None:
        token = {"method": "otp", "token": "123456"}
        _, _, wire = self._transfer(user_id_dst=42, tfa_token=token)
        assert wire == {**self._BASE, "user_id_dst": 42, "tfaToken": token}

    def test_u2f_tfa_token_goes_out_as_plain_json(self) -> None:
        response = {
            "id": "abc",
            "response": {
                "authenticatorData": "AAA",
                "clientDataJSON": "BBB",
                "signature": "CCC",
                "userHandle": None,
            },
            "flag": True,
        }
        token = {"method": "u2f", "response": response}
        _, _, wire = self._transfer(email_dst="a@b.co", tfa_token=token)
        # Plain JSON: None stays null and a bool stays a bool.
        assert wire["tfaToken"] == token
        assert wire["email_dst"] == "a@b.co"

    @pytest.mark.parametrize(
        "email", ["", "nope", "a@", "@b", "a b@c.d", 5, ["a@b.c"]]
    )
    def test_bad_email_raises_without_echoing_it(self, email: Any) -> None:
        ep, m = _endpoint(_transfer_reply())
        with pytest.raises(RequestParameterError, match="email_dst") as info:
            ep.transfer_between_wallets(*self._ARGS, email_dst=email)
        m.post.assert_not_called()
        if isinstance(email, str) and email:
            assert email not in str(info.value)

    @pytest.mark.parametrize(
        "user_id", [0, -1, True, 1.5, "x", "", 2**31, str(2**31)]
    )
    def test_bad_user_id_raises(self, user_id: Any) -> None:
        ep, m = _endpoint(_transfer_reply())
        with pytest.raises(RequestParameterError, match="user_id_dst"):
            ep.transfer_between_wallets(*self._ARGS, user_id_dst=user_id)
        m.post.assert_not_called()

    def test_both_destinations_raise(self) -> None:
        ep, m = _endpoint(_transfer_reply())
        with pytest.raises(RequestParameterError, match="mutually") as info:
            ep.transfer_between_wallets(
                *self._ARGS, email_dst="a@b.co", user_id_dst=1
            )
        m.post.assert_not_called()
        assert "a@b.co" not in str(info.value)

    def test_tfa_token_needs_a_destination(self) -> None:
        ep, m = _endpoint(_transfer_reply())
        with pytest.raises(RequestParameterError, match="another account"):
            ep.transfer_between_wallets(
                *self._ARGS, tfa_token={"method": "otp", "token": "123456"}
            )
        m.post.assert_not_called()

    @pytest.mark.parametrize(
        ("token", "match"),
        [
            ("123456", "mapping"),
            ({"method": "otp"}, "6-digit"),
            ({"method": "otp", "token": 123456}, "6-digit"),
            ({"method": "otp", "token": "12345"}, "6-digit"),
            ({"method": "otp", "token": "1234567"}, "6-digit"),
            ({"method": "u2f"}, "WebAuthn"),
            ({"method": "u2f", "response": "x"}, "WebAuthn"),
            ({"method": "sms", "token": "123456"}, "'otp' or 'u2f'"),
            ({}, "'otp' or 'u2f'"),
        ],
    )
    def test_bad_tfa_token_raises_without_echoing_it(
        self, token: Any, match: str
    ) -> None:
        ep, m = _endpoint(_transfer_reply())
        with pytest.raises(RequestParameterError, match=match) as info:
            ep.transfer_between_wallets(
                *self._ARGS, user_id_dst=1, tfa_token=token
            )
        m.post.assert_not_called()
        assert "12345" not in str(info.value)

    def test_refused_transfer_to_another_account_still_raises(self) -> None:
        ep, m = _endpoint(_transfer_reply("ERROR"))
        with pytest.raises(RefusedWriteError):
            ep.transfer_between_wallets(*self._ARGS, user_id_dst=42)
        endpoint, _, wire = _sent(m)
        assert endpoint == "auth/w/transfer"
        assert wire["user_id_dst"] == 42
