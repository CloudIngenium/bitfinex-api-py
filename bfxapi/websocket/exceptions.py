from typing import Any

from bfxapi.exceptions import BfxBaseException
from bfxapi.rest.exceptions import NetworkError, RefusedWriteError


class ConnectionNotOpen(BfxBaseException):
    pass


class BucketRestartLimitError(ConnectionNotOpen):
    """A subscription bucket kept failing fast and its supervisor gave up.

    A `ConnectionNotOpen`: its subscriptions deliver nothing until the client
    reconnects, which gives the bucket a fresh supervisor.
    """


class ActionRequiresAuthentication(BfxBaseException):
    pass


class ReconnectionTimeoutError(BfxBaseException):
    pass


class VersionMismatchError(BfxBaseException):
    pass


class SubIdError(BfxBaseException):
    pass


class UnknownChannelError(BfxBaseException):
    pass


class UnknownEventError(BfxBaseException):
    pass


class UnknownSubscriptionError(BfxBaseException):
    pass


class WebSocketRefusedWriteError(RefusedWriteError):
    """A confirmed WebSocket write (``confirm=True``) got its ``n``
    notification (``on-req``, ``ou-req``, ``oc-req``, ``fon-req``,
    ``foc-req``) with a STATUS other than ``SUCCESS``: Bitfinex received
    the input and refused it.

    A `bfxapi.rest.RefusedWriteError`, so one ``except`` clause catches a
    refusal over either transport, with the same attributes. Never
    `retryable` (the same input gets the same answer) and its outcome is
    never unknown (Bitfinex answered).

    Attributes:
        event: The input sent (``"on"``, ``"ou"``, ``"oc"``, ``"fon"``,
            ``"foc"``). `endpoint` is ``"ws:<event>"``.
        method: Always ``"WS"``.
        status_code: Always None (there is no HTTP status).
        parsed: The notification as a `Notification`, as the
            ``<type>-notification`` event delivers it.
        notification: The raw notification list (also `raw`).
    """

    method: str = "WS"

    def __init__(
        self, event: str, notification: list[Any], parsed: Any
    ) -> None:
        super().__init__(f"ws:{event}", notification)
        reason = f": {self.text}" if self.text else ""
        self.args = (
            f"ERR_WRITE_REFUSED: WebSocket input {event} answered "
            f"{self.notification_status}{reason}",
        )
        self.status_code = None
        self.event = event
        self.parsed = parsed


class WriteOutcomeUnknownError(NetworkError):
    """A confirmed WebSocket write (``confirm=True``) was sent but no
    notification settled it: its timeout ran out, or the socket closed or
    dropped (a reconnect included) before Bitfinex answered.

    Bitfinex may or may not have applied it. Never `retryable`: reconcile
    instead of resending (by `cid` and `cid_date` for a new order, by `id`
    for an update or cancel, by listing funding offers for a new offer). A
    `bfxapi.rest.exceptions.NetworkError` with ``outcome_unknown=True``,
    like a REST write whose reply was lost.

    Attributes:
        event: The input sent (``"on"``, ``"ou"``...).
        reason: ``"timeout"`` or ``"connection_closed"``.
        cid: The client order id of a new order or a cancel by cid,
            otherwise None.
        cid_date: The UTC date (``YYYY-MM-DD``) of that cid, otherwise None.
        id: The order or offer id of an update or cancel, otherwise None.
    """

    def __init__(
        self,
        message: str,
        *,
        event: str,
        reason: str,
        cid: int | None = None,
        cid_date: str | None = None,
        id: int | None = None,
    ) -> None:
        super().__init__(message, retryable=False, outcome_unknown=True)
        self.event = event
        self.reason = reason
        self.cid = cid
        self.cid_date = cid_date
        self.id = id
