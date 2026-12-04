"""Match the ``n`` notification Bitfinex sends back for an authenticated
input to the ``confirm=True`` write waiting for it.

Each confirmed write registers a waiter BEFORE its frame goes out, so a
notification that arrives while the send is still in flight finds it. A
notification settles at most one waiter, and only one whose key it
carries:

- ``on-req``: the order array's CID (index 2) equals the cid sent; its
  SYMBOL (index 3) and AMOUNT_ORIG (index 7, at 8 decimals), when present,
  equal the ones sent; and its MTS_CREATE (index 4), when present, falls on
  one of `cid_dates_around` the send (the send date, plus the adjacent date
  within 300 s of 00:00 UTC), so yesterday's order with the same cid does
  not count. A refusal with no MTS_CREATE matches without the date.
- ``ou-req``: the order array's ID (index 0).
- ``oc-req``: the ID, or for a cancel by cid the CID plus, when present,
  the UTC date of MTS_CREATE against the ``cid_date`` sent.
- ``foc-req``: the offer array's ID (index 0).
- ``fon-req``: carries no client id. The offer array must name the symbol,
  type and period sent and the amount at 8 decimals; for a non-FRRDELTA
  offer, the rate at 8 decimals as well. The oldest such waiter wins. With
  none, a waiter whose rate equals the echoed rate only at 5 significant
  digits wins when it is the ONLY one that does (two or more: ambiguous,
  none settles).

Waiters of one type are tried oldest first, so two pending updates of the
same order settle in the order Bitfinex answers them.

The matched answer's STATUS decides: ``SUCCESS`` returns it, ``ERROR`` or
``FAILURE`` (any case, as REST) raises `WebSocketRefusedWriteError`, and
anything else (``INFO``, ``PENDING``, None, ``""``) is no verdict: it
raises `WriteOutcomeUnknownError` with ``reason="unexpected_status"``.

A notification with no data, or whose data names no pending waiter, is
ignored: it never settles some other write. That includes a refusal that
carries no order or offer array, which therefore ends as an outcome-unknown
timeout rather than a refusal (the Node client settles a lone pending
``fon``/``foc`` on one; this client does not, since the same frame from
another session of the account would then reject the wrong write).

Limits: Bitfinex sends the ``n`` frames of the account to its sessions, so
an update or cancel of the same id, or a matching funding offer, made
through REST or another socket while this one waits can settle it.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from bfxapi.rest.exceptions import _REFUSED_STATUSES
from bfxapi.types import serializers
from bfxapi.types.labeler import _Serializer, decimal_mode_scope
from bfxapi.types.notification import Notification, _Notification
from bfxapi.websocket.exceptions import (
    WebSocketRefusedWriteError,
    WriteOutcomeUnknownError,
)

Match = Literal["exact", "sig"] | None

Matcher = Callable[[list[Any]], Match]

#: How long a confirmed write waits for its notification by default.
DEFAULT_CONFIRM_TIMEOUT = 30.0

# Bitfinex's amount precision, and the precision LIMIT rates are matched at.
FUNDING_OFFER_DECIMALS = 8
# The Node client's fallback for a rounded rate echo (fundingOfferPick).
FUNDING_OFFER_RATE_SIGNIFICANT_DIGITS = 5

# How far either side of the send a new order's MTS_CREATE may fall and
# still count as the same day's cid (clock skew, a slow answer).
_CID_DATE_SLACK_S = 300.0

# FundingOffer array indices (serializers.FundingOffer).
_FO_SYMBOL, _FO_AMOUNT_ORIG, _FO_TYPE, _FO_RATE, _FO_PERIOD = 1, 5, 6, 14, 15

_SERIALIZERS: dict[str, _Serializer[Any]] = {
    "on-req": serializers.Order,
    "ou-req": serializers.Order,
    "oc-req": serializers.Order,
    "fon-req": serializers.FundingOffer,
    "foc-req": serializers.FundingOffer,
}


@dataclass(frozen=True)
class Expectation:
    """What a confirmed write waits for: the notification type, how to
    tell its answer, and the keys an outcome-unknown error reports."""

    event: str
    notification_type: str
    matcher: Matcher
    cid: int | None = None
    cid_date: str | None = None
    cid_dates: tuple[str, ...] = ()
    id: int | None = None


@dataclass(eq=False)
class _Waiter:
    expectation: Expectation
    future: "asyncio.Future[Notification[Any]]"


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(value if isinstance(value, Decimal) else str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _int(value: Any) -> int | None:
    number = _decimal(value)
    if number is None or number != number.to_integral_value():
        return None
    return int(number)


def _utc_date(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d")


def _quantize(number: Decimal, places: int) -> Decimal:
    return number.quantize(Decimal(1).scaleb(-places))


def _significant(number: Decimal, digits: int) -> Decimal:
    if number.is_zero():
        return number
    exponent = number.adjusted() - digits + 1
    return number.quantize(Decimal(1).scaleb(exponent))


def _equal_at(a: Any, b: Any, places: int) -> bool:
    da, db = _decimal(a), _decimal(b)
    if da is None or db is None:
        return False
    return _quantize(da, places) == _quantize(db, places)


def cid_dates_around(sent_at: float) -> tuple[str, ...]:
    """The UTC dates a cid sent at ``sent_at`` may be filed under: the send
    date first, then the adjacent date when the send is within the slack
    (300 s) of 00:00 UTC. Reconcile an unknown outcome on every one."""
    dates = [_utc_date(sent_at)]
    for edge in (sent_at - _CID_DATE_SLACK_S, sent_at + _CID_DATE_SLACK_S):
        if (date := _utc_date(edge)) not in dates:
            dates.append(date)
    return tuple(dates)


def match_order_new(
    cid: int,
    sent_at: float,
    *,
    symbol: str | None = None,
    amount: Any = None,
) -> Matcher:
    """An ``on-req`` for the order sent with ``cid`` at ``sent_at``. When the
    notification carries them, its SYMBOL (index 3) must be ``symbol`` and
    its AMOUNT_ORIG (index 7) ``amount`` at 8 decimals."""
    dates = cid_dates_around(sent_at)

    def matcher(data: list[Any]) -> Match:
        if len(data) < 3 or _int(data[2]) != cid:
            return None
        if symbol is not None and len(data) > 3 and data[3] is not None:
            if data[3] != symbol:
                return None
        if amount is not None and len(data) > 7 and data[7] is not None:
            if not _equal_at(data[7], amount, FUNDING_OFFER_DECIMALS):
                return None
        mts = _int(data[4]) if len(data) > 4 else None
        if mts is None:
            return "exact"
        return "exact" if _utc_date(mts / 1000) in dates else None

    return matcher


def match_order_cid(cid: int, cid_date: str) -> Matcher:
    """An ``oc-req`` for the order with ``cid`` created on ``cid_date``."""

    def matcher(data: list[Any]) -> Match:
        if len(data) < 3 or _int(data[2]) != cid:
            return None
        mts = _int(data[4]) if len(data) > 4 else None
        if mts is None:
            return "exact"
        return "exact" if _utc_date(mts / 1000) == cid_date else None

    return matcher


def match_id(id: int) -> Matcher:
    """An ``ou-req``, ``oc-req`` or ``foc-req`` for order or offer ``id``."""

    def matcher(data: list[Any]) -> Match:
        return "exact" if _int(data[0]) == id else None

    return matcher


def _rate_match(sent: Any, echo: Any) -> Match:
    ds, de = _decimal(sent), _decimal(echo)
    if ds is None or de is None:
        return None
    if _quantize(ds, FUNDING_OFFER_DECIMALS) == _quantize(
        de, FUNDING_OFFER_DECIMALS
    ):
        return "exact"
    digits = FUNDING_OFFER_RATE_SIGNIFICANT_DIGITS
    # Only an echo of at most 5 significant digits can be a rounded one; a
    # finer echo is an exact rate that differs from the one sent.
    if de != _significant(de, digits):
        return None
    return "sig" if _significant(ds, digits) == de else None


def match_funding_offer_new(
    type: str, symbol: str, amount: Any, rate: Any, period: int
) -> Matcher:
    """A ``fon-req`` for the offer sent with these parameters."""

    def matcher(data: list[Any]) -> Match:
        if len(data) <= _FO_PERIOD:
            return None
        if data[_FO_SYMBOL] != symbol or data[_FO_TYPE] != type:
            return None
        if _int(data[_FO_PERIOD]) != period:
            return None
        if not _equal_at(data[_FO_AMOUNT_ORIG], amount, FUNDING_OFFER_DECIMALS):
            return None
        if type.startswith("FRRDELTA"):
            # The echoed rate derives from FRR: not compared.
            return "exact"
        return _rate_match(rate, data[_FO_RATE])

    return matcher


def _payload(stream: list[Any]) -> list[Any] | None:
    data = stream[4] if len(stream) > 4 else None
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], list):
        data = data[0]
    return data if isinstance(data, list) and data else None


class WriteConfirmations:
    """The pending ``confirm=True`` writes of one client."""

    def __init__(self, *, decimal_mode: bool | None = None) -> None:
        self.__decimal_mode = decimal_mode
        self.__waiters: list[_Waiter] = []

    @property
    def pending(self) -> int:
        return len(self.__waiters)

    def register(self, expectation: Expectation) -> _Waiter:
        future: asyncio.Future[Notification[Any]] = (
            asyncio.get_running_loop().create_future()
        )
        waiter = _Waiter(expectation, future)
        self.__waiters.append(waiter)
        return waiter

    def discard(self, waiter: _Waiter) -> None:
        """Drop ``waiter`` (its write was not sent, or its caller left)."""
        if waiter in self.__waiters:
            self.__waiters.remove(waiter)
        if waiter.future.done() and not waiter.future.cancelled():
            # Mark a settled-but-unread outcome as retrieved.
            waiter.future.exception()
        else:
            waiter.future.cancel()

    async def wait(self, waiter: _Waiter, timeout: float) -> Notification[Any]:
        try:
            return await asyncio.wait_for(
                asyncio.shield(waiter.future), timeout
            )
        except TimeoutError:
            self.discard(waiter)
            raise self.outcome_unknown(
                waiter.expectation,
                "timeout",
                f"no {waiter.expectation.notification_type} notification "
                f"within {timeout}s",
            ) from None
        except asyncio.CancelledError:
            self.discard(waiter)
            raise

    def fail_all(self, why: str) -> None:
        """Reject every pending write as outcome-unknown (the socket that
        carried it closed or dropped)."""
        waiters, self.__waiters = self.__waiters, []
        for waiter in waiters:
            if not waiter.future.done():
                waiter.future.set_exception(
                    self.outcome_unknown(
                        waiter.expectation, "connection_closed", why
                    )
                )

    def on_notification(self, stream: Any) -> None:
        """Settle the one waiter ``stream`` (an ``n`` payload) answers."""
        if not isinstance(stream, list) or len(stream) < 7:
            return
        kind = stream[1]
        data = _payload(stream)
        if data is None:
            return
        candidates = [
            waiter
            for waiter in self.__waiters
            if waiter.expectation.notification_type == kind
        ]
        if not candidates:
            return
        waiter = self.__pick(candidates, data)
        if waiter is None:
            return
        self.__waiters.remove(waiter)
        if waiter.future.done():
            return
        parsed = self.__parse(kind, stream)
        status = stream[6]
        upper = status.upper() if isinstance(status, str) else None
        if upper == "SUCCESS":
            waiter.future.set_result(parsed)
        elif upper in _REFUSED_STATUSES:
            waiter.future.set_exception(
                WebSocketRefusedWriteError(
                    waiter.expectation.event, stream, parsed
                )
            )
        else:
            # INFO, PENDING, None, "": not a verdict either way.
            waiter.future.set_exception(
                self.outcome_unknown(
                    waiter.expectation,
                    "unexpected_status",
                    f"{kind} answered with status {status!r}",
                    status=status,
                    raw=stream,
                )
            )

    @staticmethod
    def __pick(candidates: list[_Waiter], data: list[Any]) -> _Waiter | None:
        rounded: list[_Waiter] = []
        for waiter in candidates:
            try:
                match = waiter.expectation.matcher(data)
            except Exception:
                # A malformed field (an MTS out of range...) names nobody.
                match = None
            if match == "exact":
                return waiter
            if match == "sig":
                rounded.append(waiter)
        return rounded[0] if len(rounded) == 1 else None

    def __parse(self, kind: str, stream: list[Any]) -> Notification[Any]:
        with decimal_mode_scope(self.__decimal_mode):
            try:
                return _Notification[Any](serializer=_SERIALIZERS[kind]).parse(
                    *stream
                )
            except Exception:
                # A shape the serializer does not take: the raw data still
                # settles the write.
                values = [*stream, None][:8]
                return Notification(
                    mts=values[0],
                    type=values[1],
                    message_id=values[2],
                    data=values[4],
                    code=values[5],
                    status=values[6],
                    text=values[7],
                )

    @staticmethod
    def outcome_unknown(
        expectation: Expectation,
        reason: str,
        why: str,
        *,
        status: Any = None,
        raw: Any = None,
    ) -> WriteOutcomeUnknownError:
        """The error for a write ``expectation`` describes whose outcome is
        unknown (``reason``: ``timeout``, ``connection_closed`` or
        ``unexpected_status``)."""
        return WriteOutcomeUnknownError(
            f"WebSocket input {expectation.event} sent, outcome unknown: "
            f"{why}. Reconcile before resending.",
            event=expectation.event,
            reason=reason,
            cid=expectation.cid,
            cid_date=expectation.cid_date,
            cid_dates=expectation.cid_dates,
            status=status,
            raw=raw,
            id=expectation.id,
        )
