"""Events on the authenticated account channel (chanId 0).

Notification frames whose DATA cannot be typed are emitted with
``data=None`` and logged through this module's standard-library logger,
``bfxapi.websocket._handlers.auth_events_handler`` (configure it through the
root logging hierarchy), not through the client's own ``logger`` argument.

Every other account frame that does not fit its layout is skipped, never
typed half-way, and never ends the receive loop:

* an event carrying one record (``on``, ``fon``, ``wu``, ``bu``, ``miu``,
  ...) whose record is short, null, a dict or a string: WARNING, nothing
  emitted for that frame;
* a snapshot (``os``, ``ps``, ``ws``, ``fos``, ``fcs``, ``fls``) with one
  or more unreadable items: ERROR, and the whole snapshot is dropped. A
  snapshot is read as the complete state of the account; emitting only its
  readable items would tell a bot that an order, offer, credit, loan,
  position or wallet does not exist when it does. Later ``*n``/``*u``/``*c``
  events still arrive, and the next snapshot (after a reconnect) is whole;
* a stream that is not a list at all: WARNING, skipped.

Log lines name the event, the expected layout and the frame's type and
length, never its contents.
"""

import logging
from typing import Any

from pyee.base import EventEmitter

from bfxapi.types import serializers
from bfxapi.types.labeler import _Serializer, decimal_mode_scope
from bfxapi.types.notification import Notification, _Notification

_LOGGER = logging.getLogger(__name__)


class AuthEventsHandler:
    __ABBREVIATIONS = {
        "os": "order_snapshot",
        "on": "order_new",
        "ou": "order_update",
        "oc": "order_cancel",
        "ps": "position_snapshot",
        "pn": "position_new",
        "pu": "position_update",
        "pc": "position_close",
        "te": "trade_execution",
        "tu": "trade_execution_update",
        # The account's own funding trades (lending fills).
        "fte": "funding_trade_execution",
        "ftu": "funding_trade_execution_update",
        "fos": "funding_offer_snapshot",
        "fon": "funding_offer_new",
        "fou": "funding_offer_update",
        "foc": "funding_offer_cancel",
        "fcs": "funding_credit_snapshot",
        "fcn": "funding_credit_new",
        "fcu": "funding_credit_update",
        "fcc": "funding_credit_close",
        "fls": "funding_loan_snapshot",
        "fln": "funding_loan_new",
        "flu": "funding_loan_update",
        "flc": "funding_loan_close",
        "ws": "wallet_snapshot",
        "wu": "wallet_update",
        "fiu": "funding_info_update",
        "bu": "balance_update",
    }

    # Flattened for O(1) lookup per message (was O(n) iterating grouped tuples)
    _GROUPED: dict[tuple[str, ...], _Serializer[Any]] = {
        ("os", "on", "ou", "oc"): serializers.Order,
        ("ps", "pn", "pu", "pc"): serializers.Position,
        ("te", "tu"): serializers.Trade,
        ("fte", "ftu"): serializers.FundingTrade,
        ("fos", "fon", "fou", "foc"): serializers.FundingOffer,
        ("fcs", "fcn", "fcu", "fcc"): serializers.FundingCredit,
        ("fls", "fln", "flu", "flc"): serializers.FundingLoan,
        ("ws", "wu"): serializers.Wallet,
        ("fiu",): serializers.FundingInfo,
        ("bu",): serializers.BalanceInfo,
    }

    __SERIALIZERS: dict[str, _Serializer[Any]] = {
        abbr: ser for abbrs, ser in _GROUPED.items() for abbr in abbrs
    }

    def __init__(
        self, event_emitter: EventEmitter, *, decimal_mode: bool | None = None
    ) -> None:
        self.__event_emitter = event_emitter
        self.__decimal_mode = decimal_mode

    def handle(self, abbrevation: str, stream: Any) -> None:
        # Parse under the owning client's decimal mode, not a global one.
        with decimal_mode_scope(self.__decimal_mode):
            self.__dispatch(abbrevation, stream)

    def __dispatch(self, abbrevation: str, stream: Any) -> None:
        if abbrevation == "n":
            self.__notification(stream)
        elif abbrevation == "miu":
            self.__margin_info(stream)
        else:
            serializer = AuthEventsHandler.__SERIALIZERS.get(abbrevation)
            if serializer is not None:
                event = AuthEventsHandler.__ABBREVIATIONS[abbrevation]

                if not isinstance(stream, list):
                    _warn_skipped(event, serializer, stream)

                    return

                if _is_item_list(abbrevation, serializer, stream):
                    self.__items(abbrevation, event, serializer, stream)
                else:
                    record = _parse(serializer, stream)

                    if record is None:
                        _warn_skipped(event, serializer, stream)

                        return

                    # Emitted outside the parse guard: a listener's own
                    # exception is never mistaken for a malformed frame.
                    self.__event_emitter.emit(event, record)

    def __items(
        self,
        abbrevation: str,
        event: str,
        serializer: _Serializer[Any],
        stream: list[Any],
    ) -> None:
        """A list of records: a snapshot, or (rarely) a batched event."""
        parsed = [_parse(serializer, item) for item in stream]
        records = [record for record in parsed if record is not None]
        skipped = len(parsed) - len(records)

        if skipped == 0:
            # The well-formed path, unchanged (an empty snapshot included).
            self.__event_emitter.emit(event, records)

            return

        if abbrevation in _SNAPSHOTS:
            # A snapshot is the account's complete state: a partial one would
            # make a present order/offer/credit/loan/position/wallet look
            # absent. Dropped whole, loudly.
            _LOGGER.error(
                "%s: %d of %d items do not match the %s layout; snapshot "
                "dropped, not emitted partially.",
                event,
                skipped,
                len(parsed),
                serializer.name,
            )

            return

        _LOGGER.warning(
            "%s: %d of %d items do not match the %s layout; skipped.",
            event,
            skipped,
            len(parsed),
            serializer.name,
        )

        if records:
            self.__event_emitter.emit(event, records)

    def __margin_info(self, stream: Any) -> None:
        kind = (
            stream[0] if isinstance(stream, list) and len(stream) > 0 else None
        )

        serializer: _Serializer[Any]

        if kind == "base":
            event, serializer = "base_margin_info", serializers.BaseMarginInfo
        elif kind == "sym":
            event, serializer = (
                "symbol_margin_info",
                serializers.SymbolMarginInfo,
            )
        elif isinstance(stream, list) and len(stream) > 0:
            # Another margin-info kind: ignored, as it always was.
            return
        else:
            _LOGGER.warning(
                "margin_info: unreadable frame skipped (%s, length %s).",
                type(stream).__name__,
                _length(stream),
            )

            return

        record = _parse(serializer, stream)

        if record is None:
            _warn_skipped(event, serializer, stream)

            return

        self.__event_emitter.emit(event, record)

    def __notification(self, stream: Any) -> None:
        kind = (
            stream[1]
            if isinstance(stream, list)
            and len(stream) > 1
            and isinstance(stream[1], str)
            else None
        )

        event: str = "notification"
        data_serializer: _Serializer[Any] | None = None

        if kind in ("on-req", "ou-req", "oc-req"):
            event, data_serializer = f"{kind}-notification", serializers.Order

        if kind in ("fon-req", "foc-req"):
            event, data_serializer = (
                f"{kind}-notification",
                serializers.FundingOffer,
            )

        notification = AuthEventsHandler.__parse_envelope(event, stream)

        if notification is None:
            return

        if data_serializer is None:
            # Untyped notification: DATA passes through as received.
            self.__event_emitter.emit(event, notification)

            return

        if _fits(notification.data, data_serializer):
            parsed: Notification[Any] | None = None

            try:
                # The well-formed path, unchanged.
                parsed = _Notification[Any](serializer=data_serializer).parse(
                    *stream
                )
            except (TypeError, AssertionError, IndexError, KeyError):
                # Backstop for a list of the right length whose fields
                # still do not parse: handled below like any other bad DATA.
                pass

            if parsed is not None:
                # Emitted outside the try: a listener's own TypeError must
                # never be mistaken for malformed DATA.
                self.__event_emitter.emit(event, parsed)

                return

        # DATA is null, empty or malformed (e.g. a `fon-req` ERROR whose DATA
        # is null): the notification still reaches the caller, with mts,
        # type, status and text, and data=None.
        status = notification.status
        if isinstance(status, str) and status.upper() == "SUCCESS":
            # The write went through, so the order/offer exists, yet the
            # caller cannot see it: never quiet, whatever DATA looked like.
            _LOGGER.error(
                "%s: SUCCESS with unreadable DATA; the %s exists but is "
                "untyped (emitted with data=None, status=%s).",
                event,
                "offer"
                if data_serializer is serializers.FundingOffer
                else "order",
                status,
            )
        elif not _is_empty_data(notification.data):
            _LOGGER.warning(
                "%s: notification DATA does not match the %s layout; "
                "emitted with data=None (status=%s).",
                event,
                data_serializer.name,
                status,
            )

        notification.data = None

        self.__event_emitter.emit(event, notification)

    @staticmethod
    def __parse_envelope(event: str, stream: Any) -> Notification[Any] | None:
        """The notification with DATA untyped, or None if unparseable.

        A frame that is not even the 8-field notification array is logged
        (event name and shape only) and skipped, so one malformed frame never
        ends the receive loop.
        """
        try:
            return _Notification[Any](serializer=None).parse(*stream)
        except (TypeError, AssertionError, IndexError):
            _LOGGER.warning(
                "%s: unparseable notification frame skipped (%s, length %s).",
                event,
                type(stream).__name__,
                len(stream) if isinstance(stream, list) else "n/a",
            )

            return None


def _fits(data: Any, serializer: _Serializer[Any]) -> bool:
    """Whether DATA has the shape `serializer` types: a list of at least its
    required fields, possibly wrapped once (`[[...]]`) as Bitfinex sends it.

    Anything else (null, a dict, a string, a number) is never typed: a long
    enough string used to be split into characters and typed as garbage.
    """
    if not isinstance(data, list):
        return False

    if len(data) == 1 and isinstance(data[0], list):
        data = data[0]

    return _field_count(data, serializer) >= serializer.required_length


# Events whose stream is the account's complete state for that kind.
_SNAPSHOTS = frozenset({"os", "ps", "ws", "fos", "fcs", "fls"})

# What a list of the right length can still raise while it is typed (a
# field of the wrong kind, a flat serializer's deeply nested payload).
_PARSE_ERRORS = (
    TypeError,
    AssertionError,
    IndexError,
    KeyError,
    RecursionError,
)


def _field_count(values: list[Any], serializer: _Serializer[Any]) -> int:
    """How many fields `serializer` will label in `values`.

    A flat serializer splices nested lists in before labelling, so its
    `required_length` counts the leaves, not the top-level items. Counted
    without recursion: a hostile nesting depth cannot raise here.
    """
    if not serializer.flat:
        return len(values)

    count, pending = 0, [values]

    while pending:
        for value in pending.pop():
            if isinstance(value, list):
                pending.append(value)
            else:
                count += 1

    return count


def _parse(serializer: _Serializer[Any], values: Any) -> Any | None:
    """One record typed by `serializer`, or None if `values` is not one.

    The shape check turns away what used to raise (null, short, a dict, a
    string split into characters); the narrow except is the backstop for a
    list of the right length whose fields still do not parse.
    """
    if not isinstance(values, list):
        return None

    if _field_count(values, serializer) < serializer.required_length:
        return None

    try:
        return serializer.parse(*values)
    except _PARSE_ERRORS:
        return None


def _is_item_list(
    abbrevation: str, serializer: _Serializer[Any], stream: list[Any]
) -> bool:
    """Whether `stream` is a list of records rather than one record.

    A list of lists (an empty one included) always was. A snapshot is read
    as one too unless it is a single unwrapped record that fits, as the old
    shape test typed it: `[[order], None]` is then a snapshot with one bad
    item, not a malformed Order.
    """
    if all(isinstance(item, list) for item in stream):
        return True

    if abbrevation not in _SNAPSHOTS:
        return False

    if any(isinstance(item, list) for item in stream):
        return True

    return _field_count(stream, serializer) < serializer.required_length


def _length(stream: Any) -> int | str:
    return len(stream) if isinstance(stream, list) else "n/a"


def _warn_skipped(
    event: str, serializer: _Serializer[Any], stream: Any
) -> None:
    _LOGGER.warning(
        "%s: frame does not match the %s layout; skipped (%s, length %s).",
        event,
        serializer.name,
        type(stream).__name__,
        _length(stream),
    )


def _is_empty_data(data: Any) -> bool:
    """DATA with nothing to type: null, [] or [None]."""
    return data is None or (
        isinstance(data, list) and all(item is None for item in data)
    )
