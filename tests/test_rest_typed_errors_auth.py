"""AuthenticationError and NotFoundError (G20), mapped like the Node fork's
``createApiError`` (bfx-api-node-rest ``src/errors.ts``).

Compatibility first: each new class subclasses what the same reply raised
before, so every existing ``except`` keeps catching it.

* 10111, 10112, 10113 (and an unmapped code at HTTP 401/403) raised
  `UnexpectedApiError`; they now raise `AuthenticationError`, which is one.
* 10114 still raises `NonceError`, now also an `AuthenticationError`.
* 10100 still raises `InvalidCredentialError` (unchanged).
* An HTTP 404 with a non-JSON body (Bitfinex answers an HTML page) raised
  `InvalidResponseError`; it now raises `NotFoundError`, which is one.
"""

import json
from unittest.mock import patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

import bfxapi
import bfxapi.rest
from bfxapi.exceptions import InvalidCredentialError
from bfxapi.rest._interface.middleware import Middleware
from bfxapi.rest.exceptions import (
    ApiRateLimitError,
    AuthenticationError,
    BfxApiError,
    GenericError,
    InvalidResponseError,
    NetworkError,
    NonceError,
    NotFoundError,
    RequestParameterError,
    UnexpectedApiError,
)
from bfxapi.rest.retry import is_retryable, retry_with_backoff

POST = "bfxapi.rest._interface.middleware.requests.post"
GET = "bfxapi.rest._interface.middleware.requests.get"
HTML_404 = '<!DOCTYPE html>\n<html lang="en">\n<title>Error</title></html>'


def _response(status: int, body: str) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = body.encode()
    r.encoding = "utf-8"
    r.headers = CaseInsensitiveDict({})
    return r


def _mw() -> Middleware:
    return Middleware("https://api.example.com", api_key="k", api_secret="s")


def _raised_post(body: str, status: int, endpoint: str) -> BaseException:
    with patch(POST) as p:
        p.return_value = _response(status, body)
        with pytest.raises(BaseException) as info:
            _mw().post(endpoint, body={"a": 1})
    return info.value


def _raised_get(body: str, status: int) -> BaseException:
    with patch(GET) as g:
        g.return_value = _response(status, body)
        with pytest.raises(BaseException) as info:
            _mw().get("conf/pub:list:pair:exchange")
    return info.value


def _error(code: int, msg: str) -> str:
    return json.dumps(["error", code, msg])


class TestAuthenticationError:
    @pytest.mark.parametrize(
        ("code", "msg"),
        [
            (10111, "auth: payload"),
            (10112, "auth: signature"),
            (10113, "auth: hmac"),
        ],
    )
    def test_auth_codes(self, code, msg):
        err = _raised_post(_error(code, msg), 500, "auth/r/wallets")

        assert type(err) is AuthenticationError
        assert isinstance(err, UnexpectedApiError)
        assert isinstance(err, RuntimeError)
        assert isinstance(err, BfxApiError)
        assert err.code == code
        assert err.status_code == 500
        assert err.raw == ["error", code, msg]
        # Same text the UnexpectedApiError carried before.
        assert str(err) == (
            "The request was rejected with an unexpected error: "
            f"<['error', {code}, '{msg}']>."
        )
        assert err.retryable is False
        assert not is_retryable(err)
        assert not is_retryable(err, idempotent=True)

    @pytest.mark.parametrize("status", [401, 403])
    def test_unmapped_code_at_401_or_403(self, status):
        err = _raised_post(_error(10305, "denied"), status, "auth/r/wallets")
        assert type(err) is AuthenticationError
        assert isinstance(err, UnexpectedApiError)
        assert err.status_code == status

    def test_unmapped_code_at_other_status_is_unchanged(self):
        err = _raised_post(_error(10305, "denied"), 500, "auth/r/wallets")
        assert type(err) is UnexpectedApiError

    @pytest.mark.parametrize(
        ("code", "cls"),
        [
            (10001, GenericError),
            (10020, RequestParameterError),
        ],
    )
    def test_mapped_codes_at_403_keep_their_class(self, code, cls):
        err = _raised_post(_error(code, "x"), 403, "auth/r/wallets")
        assert type(err) is cls
        assert not isinstance(err, AuthenticationError)

    def test_nonce_is_also_an_authentication_error(self):
        err = _raised_post(
            _error(10114, "nonce: small"), 500, "auth/w/order/submit"
        )
        assert type(err) is NonceError
        assert isinstance(err, AuthenticationError)
        assert isinstance(err, UnexpectedApiError)
        # Still retryable: a fresh nonce fixes it.
        assert err.retryable is True
        assert is_retryable(err)

    def test_10100_is_still_an_invalid_credential_error(self):
        err = _raised_post(
            _error(10100, "apikey: invalid"), 500, "auth/r/wallets"
        )
        assert type(err) is InvalidCredentialError
        assert not isinstance(err, AuthenticationError)

    @pytest.mark.parametrize("status", [401, 403])
    def test_10114_at_401_or_403_is_still_a_nonce_error(self, status):
        err = _raised_post(
            _error(10114, "nonce: small"), status, "auth/w/order/submit"
        )
        assert type(err) is NonceError
        assert err.status_code == status
        assert err.retryable is True
        assert is_retryable(err)

    @pytest.mark.parametrize("status", [401, 403])
    def test_11010_at_401_or_403_is_still_an_api_rate_limit(self, status):
        err = _raised_post(
            _error(11010, "ratelimit: error"), status, "auth/r/wallets"
        )
        assert type(err) is ApiRateLimitError
        assert not isinstance(err, AuthenticationError)
        assert err.status_code == status
        assert is_retryable(err)

    def test_10100_at_401_is_still_an_invalid_credential_error(self):
        err = _raised_post(
            _error(10100, "apikey: invalid"), 401, "auth/r/wallets"
        )
        assert type(err) is InvalidCredentialError
        assert not isinstance(err, AuthenticationError)
        assert not is_retryable(err, idempotent=True)

    def test_authentication_error_retryable_is_false(self):
        assert AuthenticationError.retryable is False
        assert AuthenticationError("x").retryable is False
        assert "retryable" in (AuthenticationError.__doc__ or "")

    @pytest.mark.parametrize("code", [10111, 10112, 10113, 10114])
    def test_old_except_runtime_error_still_catches(self, code):
        with patch(POST) as p:
            p.return_value = _response(500, _error(code, "x"))
            try:
                _mw().post("auth/r/wallets")
            except RuntimeError as e:
                assert isinstance(e, AuthenticationError)
            else:  # pragma: no cover - must raise
                pytest.fail("did not raise")


class TestNotFoundError:
    def test_html_404_on_a_read(self):
        err = _raised_get(HTML_404, 404)

        assert type(err) is NotFoundError
        assert isinstance(err, InvalidResponseError)
        assert isinstance(err, NetworkError)
        assert isinstance(err, requests.exceptions.JSONDecodeError)
        assert isinstance(err, ValueError)
        assert isinstance(err, requests.RequestException)
        assert err.status_code == 404
        assert err.raw == HTML_404
        assert err.code is None
        # Same message the InvalidResponseError had.
        assert str(err) == "Expecting value: line 1 column 1 (char 0)"
        # G20b: a wrong endpoint never recovers, so it is not retryable.
        assert err.retryable is False
        assert err.outcome_unknown is False
        assert err.response is not None

    def test_html_404_on_a_write_was_refused(self):
        err = _raised_post(HTML_404, 404, "auth/w/nonexistent")
        assert type(err) is NotFoundError
        assert err.outcome_unknown is False
        assert err.retryable is False

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_not_retryable_on_reads(self, idempotent):
        err = _raised_get(HTML_404, 404)
        assert is_retryable(err, idempotent=idempotent) is False

    @pytest.mark.parametrize("idempotent", [False, True])
    def test_not_retryable_on_writes(self, idempotent):
        err = _raised_post(HTML_404, 404, "auth/w/nonexistent")
        assert is_retryable(err, idempotent=idempotent) is False

    def test_retry_with_backoff_raises_at_once(self):
        calls: list[int] = []

        def fn():
            calls.append(1)
            raise _raised_get(HTML_404, 404)

        with pytest.raises(NotFoundError):
            retry_with_backoff(fn, max_attempts=5, idempotent=True)
        assert len(calls) == 1

    def test_constructed_directly_is_not_retryable(self):
        err = NotFoundError("Expecting value", "", 0, retryable=True)
        assert err.retryable is False
        assert not is_retryable(err, idempotent=True)

    def test_a_non_json_400_stays_retryable(self):
        # Only the 404 changes; other rejected 4xx keep their state.
        err = _raised_get(HTML_404, 400)
        assert type(err) is InvalidResponseError
        assert err.retryable is True

    def test_empty_404(self):
        assert type(_raised_get("", 404)) is NotFoundError

    @pytest.mark.parametrize("status", [400, 410, 502])
    def test_other_statuses_are_unchanged(self, status):
        err = _raised_get(HTML_404, status)
        assert type(err) is InvalidResponseError

    def test_json_error_at_404_keeps_its_code_mapping(self):
        err = _raised_get(_error(10020, "symbol: invalid"), 404)
        assert type(err) is RequestParameterError

    def test_old_except_clauses_still_catch(self):
        for clause in (
            requests.exceptions.JSONDecodeError,
            ValueError,
            requests.RequestException,
            InvalidResponseError,
            NetworkError,
        ):
            with patch(GET) as g:
                g.return_value = _response(404, HTML_404)
                try:
                    _mw().get("conf/x")
                except clause as e:
                    assert isinstance(e, NotFoundError)
                else:  # pragma: no cover - must raise
                    pytest.fail("did not raise")


def test_exported_from_the_packages():
    assert bfxapi.AuthenticationError is AuthenticationError
    assert bfxapi.NotFoundError is NotFoundError
    assert bfxapi.rest.AuthenticationError is AuthenticationError
    assert bfxapi.rest.NotFoundError is NotFoundError
    assert "AuthenticationError" in bfxapi.__all__
    assert "NotFoundError" in bfxapi.__all__
    assert "AuthenticationError" in bfxapi.rest.__all__
    assert "NotFoundError" in bfxapi.rest.__all__
