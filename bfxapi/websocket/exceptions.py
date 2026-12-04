from typing import Any

from websockets.exceptions import ConnectionClosedError

from bfxapi.exceptions import BfxBaseException
from bfxapi.rest.exceptions import NetworkError, RefusedWriteError


class PacketWatchdogTimeout(ConnectionClosedError):
    """No frame of any kind (heartbeats included) arrived on a watched
    connection for `delay` seconds (``packet_watchdog_delay``).

    A `websockets.exceptions.ConnectionClosedError` with no close frame
    received or sent: the client takes exactly the path a dropped socket
    takes (the reconnect, its backoff, confirmed writes failing as
    outcome-unknown). It never reaches the owner by itself.
    """

    def __init__(self, delay: float) -> None:
        super().__init__(rcvd=None, sent=None)
        self.delay = delay

    def __str__(self) -> str:
        return (
            f"no frame received for {self.delay:g}s (packet watchdog): "
            "the connection is treated as lost"
        )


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


class SubscriptionRejectedError(BfxBaseException):
    """Bitfinex answered a subscribe with ``{"event": "error", ...}``.

    Delivered on the ``error`` event, never raised: the subscription is
    dropped (it is no longer pending, and a reconnect does not resend it).

    Attributes:
        sub_id: The rejected subscription's ``sub_id``.
        channel: The channel it asked for (``"ticker"``, ``"book"``...).
        code: Bitfinex's error code (e.g. 10300), or None.
        msg: Bitfinex's error message, or None.
        raw: The decoded error frame.
    """

    def __init__(
        self,
        sub_id: str,
        channel: str | None,
        code: int | None,
        msg: str | None,
        raw: Any = None,
    ) -> None:
        super().__init__(
            f"Bitfinex rejected subscription {sub_id!r} to channel "
            f"{channel!r} (code {code}: {msg})."
        )
        self.sub_id = sub_id
        self.channel = channel
        self.code = code
        self.msg = msg
        self.raw = raw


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
        reason: ``"timeout"``, ``"connection_closed"`` (the socket ended
            while waiting, or the send itself raised a connection-closed
            error, so the frame may already be on the wire) or
            ``"unexpected_status"`` (the matched notification's STATUS was
            neither SUCCESS nor ERROR/FAILURE; see `status`).
        status: That STATUS as received (``"INFO"``, None...); None for
            the other reasons.
        cid: The client order id of a new order or a cancel by cid,
            otherwise None.
        cid_date: The UTC date (``YYYY-MM-DD``) the cid was sent on (a new
            order) or given (a cancel), otherwise None.
        cid_dates: Every UTC date the cid may be filed under: `cid_date`,
            plus the adjacent date when a new order was sent within 300 s
            of 00:00 UTC. Reconcile on every date in it. Empty without a
            cid.
        id: The order or offer id of an update or cancel, otherwise None.
        raw: The notification, for ``"unexpected_status"``; else None.
    """

    def __init__(
        self,
        message: str,
        *,
        event: str,
        reason: str,
        cid: int | None = None,
        cid_date: str | None = None,
        cid_dates: tuple[str, ...] = (),
        id: int | None = None,
        status: Any = None,
        raw: Any = None,
    ) -> None:
        super().__init__(
            message, retryable=False, outcome_unknown=True, raw=raw
        )
        self.event = event
        self.reason = reason
        self.status = status
        self.cid = cid
        self.cid_date = cid_date
        self.cid_dates = cid_dates
        self.id = id
