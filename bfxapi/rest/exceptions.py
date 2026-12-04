"""Errors raised by the REST middleware.

Compatibility contract: every class added here subclasses the class (or
builtin) that the same failure raised before, so an existing `except`
clause keeps catching it. `UnexpectedApiError` is still a `RuntimeError`,
`InvalidResponseError` is still a `requests.exceptions.JSONDecodeError`,
`AuthenticationError` is still an `UnexpectedApiError`, `NotFoundError` is
still an `InvalidResponseError`, and `NonFiniteNumberError` and
`FundingOfferParameterError` are both a `RequestParameterError` and a
`ValueError`, and `EmptyLastReplyError` is still a `TypeError`.

One gap: before 6.7.0 a ``/last`` reader answered ``[]`` raised
`AssertionError` (the row parser found too few fields), and a non-list
answer whatever unpacking it raised; `EmptyLastReplyError` and
`UnexpectedReplyError` are neither. Bitfinex answers ``/last`` with
``null`` (the `TypeError` case above), so ``[]`` is a defensive branch.

The one deliberate exception is `RefusedWriteError`: the same failure (a
write answered HTTP 200 with an ERROR/FAILURE notification) raised nothing
before, so raising it is a breaking change. The ``refused_writes`` option of
`bfxapi.Client` (``"return"``) restores the old behaviour.
"""

import json
import re
from typing import Any

import requests

from bfxapi.exceptions import BfxBaseException


class BfxApiError(BfxBaseException):
    """Base of the errors the REST middleware raises.

    Attributes:
        code: The Bitfinex error code, when the reply carried one.
        raw: The decoded error reply, or the body text that would not
            decode.
        status_code: The HTTP status, when the error came from a response.
    """

    status_code: int | None = None

    def __init__(
        self,
        *args: object,
        code: int | None = None,
        raw: Any = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(*args)
        self.code = code
        self.raw = raw
        self.status_code = status_code


class RequestParameterError(BfxApiError):
    pass


class NonFiniteNumberError(RequestParameterError, ValueError):
    """A REST query param or JSON body held NaN or an infinity.

    Raised before the request is built, so nothing reached Bitfinex: it is
    never `retryable` and its outcome is never unknown.

    Two bases, both for compatibility. Before NaN and infinities were
    rejected locally, they went out as ``"NaN"`` / ``"Infinity"`` and a
    server rejection came back as a `RequestParameterError`; callers that
    catch that (or `BfxApiError`) keep catching this. The local check first
    raised a plain `ValueError`, so callers that catch that keep catching
    this too.

    Attributes:
        raw: The non-finite value that was rejected.
        value: The same object as `raw`, under the constructor's name.
    """

    retryable: bool = False
    outcome_unknown: bool = False

    def __init__(self, message: str, *, value: Any = None) -> None:
        super().__init__(message, raw=value)

    @property
    def value(self) -> Any:
        return self.raw


class FundingOfferParameterError(RequestParameterError, ValueError):
    """A funding offer broke a documented rule and was refused locally.

    Raised by REST ``submit_funding_offer`` and the WebSocket
    ``submit_funding_offer`` input before the request is signed or the
    frame is sent, so nothing reached Bitfinex: it is never `retryable` and
    its outcome is never unknown. The rules (period an integer from 2 to
    120, a finite non-zero amount, a LIMIT rate above 0, flags only the
    documented offer flags) live in
    `bfxapi._utils.funding_offer`.

    Two bases, like `NonFiniteNumberError`: a `RequestParameterError`, what
    the server's own parameter rejection (code 10020) raises over REST, and
    a `ValueError`, what the WebSocket inputs raise for a bad argument.

    Attributes:
        raw: The rejected value.
        value: The same object as `raw`.
        field: The offer field it came in (``"period"``, ``"amount"``,
            ``"rate"`` or ``"flags"``).
    """

    retryable: bool = False
    outcome_unknown: bool = False

    def __init__(self, message: str, *, field: str, value: Any = None) -> None:
        super().__init__(message, raw=value)
        self.field = field

    @property
    def value(self) -> Any:
        return self.raw


class GenericError(BfxApiError):
    pass


class RateLimitError(BfxApiError):
    """Raised when Bitfinex returns HTTP 429 or error code 10010.

    Attributes:
        retry_after_ms: Suggested wait time in milliseconds (the
            Retry-After header when present).
    """

    def __init__(
        self,
        message: str,
        retry_after_ms: int = 60_000,
        *,
        code: int | None = None,
        raw: Any = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, code=code, raw=raw, status_code=status_code)
        self.retry_after_ms = retry_after_ms


class InsufficientFundsError(BfxApiError):
    """Raised when Bitfinex returns error code 10001."""

    pass


class NetworkError(BfxApiError):
    """Raised on connection errors, timeouts, DNS failures, and replies that
    are not a Bitfinex answer (a non-JSON body, a 5xx with no error body).

    Attributes:
        retryable: Whether sending the same request again is safe.
        outcome_unknown: The request may have reached Bitfinex and been
            applied (a write that timed out while reading the reply, lost
            its connection mid-request, or got a 5xx with no error body).
            Such an error is never `retryable`: reconcile (by cid for
            orders, by listing offers for funding) instead of resending.
        retry_after_ms: The server's Retry-After, when it sent one.
    """

    outcome_unknown: bool = False
    retry_after_ms: int | None = None

    def __init__(
        self,
        message: str,
        retryable: bool = True,
        *,
        outcome_unknown: bool = False,
        retry_after_ms: int | None = None,
        code: int | None = None,
        raw: Any = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, code=code, raw=raw, status_code=status_code)
        self._set_transport_state(retryable, outcome_unknown, retry_after_ms)

    def _set_transport_state(
        self,
        retryable: bool,
        outcome_unknown: bool,
        retry_after_ms: int | None,
    ) -> None:
        self.outcome_unknown = outcome_unknown
        self.retryable = retryable and not outcome_unknown
        self.retry_after_ms = retry_after_ms


class UnexpectedReplyError(BfxApiError, ValueError):
    """A reply decoded as JSON but did not have the shape the endpoint
    documents (``ext/vasps`` answering an object, or no row parsing, or a
    ``/last`` section answering something other than a row).

    Still a `ValueError`, which is what the same failure raised before.

    Attributes:
        raw: The decoded reply.
    """


class EmptyLastReplyError(UnexpectedReplyError, TypeError):
    """A ``.../last`` section answered ``null`` or ``[]``: Bitfinex's reply
    (HTTP 200) for an unknown or empty key, such as a misspelt symbol or a
    funding candle without a period selector (G71).

    Still the `TypeError` that unpacking the ``null`` reply raised before,
    and an `UnexpectedReplyError` (so a `ValueError` and a `BfxApiError`).
    """


class InvalidResponseError(
    NetworkError, requests.exceptions.JSONDecodeError, json.JSONDecodeError
):
    """The reply body is not JSON (a proxy's HTML error page, an empty body).

    Still a `requests.exceptions.JSONDecodeError` (so also a `ValueError`,
    a `json.JSONDecodeError` and a `requests.RequestException`), which is
    what `response.json()` raised here before, with the same message.

    `json.JSONDecodeError` is a base of its own: with simplejson installed,
    requests' JSONDecodeError derives from simplejson's instead (G25).
    """

    def __init__(
        self,
        msg: str,
        doc: str,
        pos: int,
        *,
        retryable: bool = True,
        outcome_unknown: bool = False,
        retry_after_ms: int | None = None,
        status_code: int | None = None,
        response: requests.Response | None = None,
    ) -> None:
        requests.exceptions.JSONDecodeError.__init__(
            self, msg, doc, pos, response=response
        )
        self.code = None
        self.raw = doc
        self.status_code = status_code
        self._set_transport_state(retryable, outcome_unknown, retry_after_ms)

    def __reduce__(self) -> tuple[Any, ...]:
        # The inherited reduce replays the decode error's own args, which
        # under simplejson are (msg, doc, pos, end): one too many for this
        # constructor. Rebuild from (msg, doc, pos) and restore the
        # transport state; the live HTTP request/response are not carried
        # across a process boundary.
        state = {
            k: v
            for k, v in self.__dict__.items()
            if k not in ("request", "response")
        }
        return (type(self), (self.msg, self.doc, self.pos), state)


class NotFoundError(InvalidResponseError):
    """HTTP 404 with a body that is not JSON: Bitfinex answers an unknown
    path with an HTML error page. Usually a wrong or retired endpoint.

    Still the `InvalidResponseError` this reply raised before, with the
    same message and attributes. A 4xx was refused, so its outcome is never
    unknown; and a wrong endpoint never recovers, so it is never
    `retryable` (whatever the constructor is passed) and `is_retryable`
    is False for it, on reads and writes alike. A 404 whose body is a
    Bitfinex ``["error", code, msg]`` reply keeps that code's class.
    Mirrors the Node fork's ``NotFoundError``.
    """

    retryable: bool = False

    def _set_transport_state(
        self,
        retryable: bool,
        outcome_unknown: bool,
        retry_after_ms: int | None,
    ) -> None:
        super()._set_transport_state(False, outcome_unknown, retry_after_ms)


class UnexpectedApiError(BfxApiError, RuntimeError):
    """Bitfinex rejected the request with an error code this client does not
    map to a narrower class. Still a `RuntimeError`, as it was before."""

    pass


class AuthenticationError(UnexpectedApiError):
    """Bitfinex rejected the request's authentication: error 10111
    (``ERR_AUTH_PAYLOAD``), 10112 (``ERR_AUTH_SIG``), 10113
    (``ERR_AUTH_HMAC``), 10114 (``ERR_AUTH_NONCE``, as `NonceError`), or
    an error code this client does not otherwise map, at HTTP 401 or 403.

    Still the `UnexpectedApiError` (a `RuntimeError`) these replies raised
    before. Error 10100
    (``apikey: invalid``) still raises
    `bfxapi.exceptions.InvalidCredentialError`, as before; catch
    ``(InvalidCredentialError, AuthenticationError)`` for every auth
    failure. Mirrors the Node fork's ``AuthenticationError``.

    Attributes:
        retryable: Always False: the same key, signature or payload gets
            the same rejection, so `is_retryable` is False for it too. The
            one exception is the subclass `NonceError` (True: a fresh nonce
            fixes it). Error 11010 at HTTP 401/403 stays `ApiRateLimitError`
            (retryable), not an `AuthenticationError`.
    """

    retryable: bool = False


class NonceError(AuthenticationError):
    """Error 10114 (`nonce: small`). Bitfinex rejected the request before
    applying it, so sending it again with a fresh nonce is safe. An
    `AuthenticationError` (and so an `UnexpectedApiError`)."""

    retryable: bool = True


class ApiRateLimitError(RateLimitError, UnexpectedApiError):
    """Error 11010 (`ratelimit: error`). A `RateLimitError` that is still
    the `RuntimeError` this code raised before."""

    pass


# Notification STATUS values (upper-cased) that mean Bitfinex refused a write.
_REFUSED_STATUSES = frozenset({"ERROR", "FAILURE"})

# Bitfinex's TEXT for an order or offer no longer on the book (the same
# wording BfxPingPongBot's halt cancel treats as gone).
_GONE_PATTERN = re.compile(
    r"not found|does not exist|already cancell?ed|already completed",
    re.IGNORECASE,
)


class RefusedWriteError(BfxApiError):
    """An authenticated write (``auth/w/...``) answered HTTP 200 with a
    notification ``[MTS, TYPE, MESSAGE_ID, null, DATA, CODE, STATUS, TEXT]``
    whose STATUS is ``ERROR`` or ``FAILURE`` (any case): Bitfinex received
    the request and refused it. Before, such an answer came back as a
    `Notification` that read like a success.

    A `BfxApiError`, so callers that catch that base catch this too. It is
    never `retryable` (the same request gets the same answer) and its
    outcome is never unknown (Bitfinex answered). For ``order/multi`` only
    the top-level STATUS is read; each op's own notification inside DATA
    stays the caller's to check.

    Attributes:
        error_code: Always ``"ERR_WRITE_REFUSED"``.
        notification_status: The notification's STATUS as sent
            (``"ERROR"``, ``"failure"``...). Not the HTTP status, which
            is `status_code`.
        text: The notification's TEXT (Bitfinex's reason), ``""`` when none.
        order_gone: TEXT says the order or offer is no longer there ("Order
            not found", "... does not exist", "already cancelled",
            "already completed"; any case). A heuristic on Bitfinex's
            wording: a cancel that gets it can usually count as done.
        notification_code: The notification's CODE, None when none.
        notification_type: The notification's TYPE (``"on-req"``,
            ``"fon-req"``...), None when none.
        notification: The raw notification list, as received (also `raw`).
        endpoint: The request path, e.g. ``"auth/w/order/submit"``.
        method: Always ``"POST"``.
        code: The notification's CODE when it is an int, otherwise None.
        status_code: Always 200.
    """

    error_code: str = "ERR_WRITE_REFUSED"
    method: str = "POST"
    retryable: bool = False
    outcome_unknown: bool = False

    def __init__(self, endpoint: str, notification: list[Any]) -> None:
        status = str(notification[6])
        text = notification[7] if len(notification) > 7 else None
        text = text if isinstance(text, str) else ""
        reason = f": {text}" if text else ""
        notification_code = notification[5]
        is_code = isinstance(notification_code, int | str) and not isinstance(
            notification_code, bool
        )
        super().__init__(
            f"ERR_WRITE_REFUSED: POST {endpoint} answered {status}{reason}",
            code=(
                notification_code
                if is_code and isinstance(notification_code, int)
                else None
            ),
            raw=notification,
            status_code=200,
        )
        self.notification_status = status
        self.text = text
        self.order_gone = _GONE_PATTERN.search(text) is not None
        self.notification_code: int | str | None = (
            notification_code if is_code else None
        )
        self.notification_type: str | None = (
            notification[1] if isinstance(notification[1], str) else None
        )
        self.notification = notification
        self.endpoint = endpoint

    @classmethod
    def from_reply(
        cls, endpoint: str, reply: Any
    ) -> "RefusedWriteError | None":
        """The error for ``reply`` when it is a notification whose STATUS is
        ``ERROR`` or ``FAILURE`` (any case), otherwise None."""
        if not isinstance(reply, list) or len(reply) < 7:
            return None
        status = reply[6]
        if not isinstance(status, str):
            return None
        if status.upper() not in _REFUSED_STATUSES:
            return None
        return cls(endpoint, reply)


class LimitClampedWarning(UserWarning):
    """A ``limit`` above the endpoint's documented maximum was lowered to it.

    Issued once per reader method per process; the message names the docs
    page the maximum comes from. Filter it with the ``warnings`` module.
    """


class IgnoredLastParamWarning(DeprecationWarning):
    """``sort``, ``start``, ``end`` or ``limit`` was passed to a ``*_last``
    reader. Bitfinex ignores them on ``/last`` (it always returns the latest
    row); they are still sent, and will be removed in a future major
    version. Use the matching ``*_hist`` reader for a range. Filter it with
    the ``warnings`` module.
    """


class EmptyCalcReplyWarning(UserWarning):
    """A ``calc/*`` reader got Bitfinex's HTTP 200 "nothing" answer:
    ``calc/trade/avg`` filled nothing (``[0, 0]``: an unknown symbol, or an
    empty book) or ``calc/fx`` has no rate (``[null]``: an unknown or
    lowercase code). The value is still returned; it is not usable. Filter
    it with the ``warnings`` module (a bot polling a thin funding book may
    expect it).
    """
