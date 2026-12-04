"""Events on the authenticated account channel (chanId 0).

Notification frames whose DATA cannot be typed are emitted with
``data=None`` and logged through this module's standard-library logger,
``bfxapi.websocket._handlers.auth_events_handler`` (configure it through the
root logging hierarchy), not through the client's own ``logger`` argument.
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
            if stream[0] == "base":
                self.__event_emitter.emit(
                    "base_margin_info",
                    serializers.BaseMarginInfo.parse(*stream),
                )
            elif stream[0] == "sym":
                self.__event_emitter.emit(
                    "symbol_margin_info",
                    serializers.SymbolMarginInfo.parse(*stream),
                )
        else:
            serializer = AuthEventsHandler.__SERIALIZERS.get(abbrevation)
            if serializer is not None:
                event = AuthEventsHandler.__ABBREVIATIONS[abbrevation]

                if all(isinstance(sub_stream, list) for sub_stream in stream):
                    data: Any = [
                        serializer.parse(*sub_stream) for sub_stream in stream
                    ]
                else:
                    data = serializer.parse(*stream)

                self.__event_emitter.emit(event, data)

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

    return len(data) >= serializer.required_length


def _is_empty_data(data: Any) -> bool:
    """DATA with nothing to type: null, [] or [None]."""
    return data is None or (
        isinstance(data, list) and all(item is None for item in data)
    )
