import dataclasses
import datetime
import re
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast, get_args

from bfxapi._utils.funding_offer import check_funding_offer
from bfxapi._utils.json_encoder import (
    _NonFiniteNumber,
    _plain_decimal,
    _PlainJSON,
)
from bfxapi._utils.order_multi import (
    ORDER_MULTI_CANCEL_OPS,
    OrderMultiOp,
    order_multi_ops,
)
from bfxapi.rest._interface import Interface
from bfxapi.rest._limits import clamp_limit
from bfxapi.rest.exceptions import (
    GenericError,
    NonFiniteNumberError,
    RefusedWriteError,
    RequestParameterError,
    UnexpectedReplyError,
)
from bfxapi.types import (
    AccountSummary,
    Alert,
    AuditHistory,
    BalanceAvailable,
    BaseMarginInfo,
    CoreSetting,
    DepositAddress,
    DepositAddressEntry,
    DerivativePositionCollateral,
    DerivativePositionCollateralLimits,
    FundingAutoRenew,
    FundingCredit,
    FundingInfo,
    FundingLoan,
    FundingOffer,
    FundingTrade,
    KeyPermission,
    Ledger,
    LightningInvoicePayment,
    LightningNetworkInvoice,
    LoginHistory,
    Movement,
    MovementInfo,
    Notification,
    Order,
    OrderTrade,
    OtcOrder,
    Position,
    PositionAudit,
    PositionClaim,
    PositionHistory,
    PositionIncrease,
    PositionIncreaseInfo,
    PositionSnapshot,
    SymbolMarginInfo,
    Trade,
    Transfer,
    UserInfo,
    UserSetting,
    Wallet,
    WalletHistory,
    WeightedAverages,
    Withdrawal,
    serializers,
)
from bfxapi.types.labeler import decimal_mode_enabled
from bfxapi.types.notification import _Notification


def _slot(data: Any, *path: int) -> Any:
    """``data[path[0]][path[1]]...``, or None when a level is missing."""
    for index in path:
        if not isinstance(data, list) or index >= len(data):
            return None
        data = data[index]
    return data


def _plain_bool(value: bool | None) -> _PlainJSON | None:
    """A field Bitfinex documents as a JSON boolean: sent as true/false.

    The body encoder sends a bare bool as 1/0 (the convention of fields such
    as ``all`` in cancel order multi); the marker opts this one field out.
    None stays None, so the field is still dropped when unset.
    """
    return None if value is None else _PlainJSON(value)


def _alert_price(price: str | float | Decimal) -> str:
    """``price`` as the alert-key segment.

    A ``str`` goes in unchanged: callers copy it from ``Alert.info`` or the
    alert key, which already print it as Bitfinex does. A float, int or
    Decimal is normalised the way alert keys print numbers (``600.0`` ->
    ``600``). NaN or an infinity, numeric or as a string (``"nan"``,
    ``"inf"``), raises NonFiniteNumberError.
    """
    try:
        if isinstance(price, str):
            try:
                number = Decimal(price.strip())
            except InvalidOperation:
                return price
            if not number.is_finite():
                raise _NonFiniteNumber(number)
            return price
        if isinstance(price, int) and not isinstance(price, bool):
            return str(price)
        return _plain_decimal(price)
    except _NonFiniteNumber as e:
        raise NonFiniteNumberError(str(e), value=e.value) from e


def _orders(data: Any) -> list[Order]:
    """The orders of one order multi-op notification, always as a list.

    An ``on``/``oc_multi`` reply carries a list of order arrays, an ``oc``
    reply may carry one bare order array, and a failed op carries none.
    """
    if not isinstance(data, list) or len(data) == 0:
        return []
    if all(isinstance(row, list) for row in data):
        return [serializers.Order.parse(*row) for row in data]
    return [serializers.Order.parse(*data)]


def _money(value: Any) -> Any:
    """Numbers nested in dicts and lists as Decimal when decimal mode is on.

    The serializer converts top-level MONETARY_FIELDS only; this covers the
    per-currency maps, so they add up with the Decimal totals.
    """
    if not decimal_mode_enabled():
        return value
    if isinstance(value, dict):
        return {key: _money(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_money(item) for item in value]
    if isinstance(value, int | float) and not isinstance(value, bool):
        return Decimal(str(value))
    return value


RefusedWrites = Literal["raise", "raise_except_cancel", "return"]

DEFAULT_REFUSED_WRITES: RefusedWrites = "raise_except_cancel"

_REFUSED_WRITES_MODES: frozenset[str] = frozenset(get_args(RefusedWrites))

LnxInvoicePaymentsAction = Literal[
    "getPaymentsByUser",
    "getInvoicesByUser",
    "getInvoiceById",
    "getPaymentById",
]

_LNX_ACTIONS: frozenset[str] = frozenset(get_args(LnxInvoicePaymentsAction))

# A path segment the caller supplies: no "/", "?", "#", "..", or spaces.
_PATH_ID = re.compile(r"[A-Za-z0-9_-]+")


def _check_path_id(name: str, value: Any) -> None:
    """Raise RequestParameterError unless ``value`` is a safe path id."""
    if not isinstance(value, str) or not _PATH_ID.fullmatch(value):
        raise RequestParameterError(
            f"{name} must match {_PATH_ID.pattern}, got {value!r}"
        )


_DIGITS = re.compile(r"[0-9]+")

# Order and position ids are int64; ``user_id_dst`` is an int32
# (rest-auth-transfer).
_INT64_MAX = 2**63 - 1
_INT32_MAX = 2**31 - 1


def _positive_int(name: str, value: Any, *, maximum: int = _INT64_MAX) -> int:
    """``value`` as an int: a positive int (not a bool) or a string of
    ASCII digits naming one, at most ``maximum``.

    Raises RequestParameterError otherwise, before anything is sent.
    """
    number: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and _DIGITS.fullmatch(value):
        number = int(value)
    if number is None or not 0 < number <= maximum:
        raise RequestParameterError(
            f"{name} must be a positive integer, got {value!r}"
        )
    return number


def _order_ids(ids: Sequence[int | str]) -> list[int]:
    """Order ids as the int64 array Bitfinex documents for ``id``.

    An empty list raises: Bitfinex may read ``"id": []`` as no filter and
    answer with every active order, the opposite of what was asked.
    """
    if isinstance(ids, str | bytes) or not isinstance(ids, Sequence):
        raise RequestParameterError(
            f"ids must be a list of order ids, got {type(ids).__name__}"
        )
    if len(ids) == 0:
        raise RequestParameterError(
            "ids must name at least one order id; pass None for every order"
        )
    return [_positive_int(f"ids[{i}]", value) for i, value in enumerate(ids)]


def _with_position_id(body: dict[str, Any], id: Any) -> dict[str, Any]:
    """``body`` plus the position ``id`` as an int, when one is given:
    without one the body is the one sent before ``id`` was supported."""
    if id is None:
        return body
    return {**body, "id": _positive_int("id", id)}


# A Bitfinex cid date: the UTC day the cid was set on.
_CID_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _check_cid_date(cid_date: Any) -> None:
    """Raise RequestParameterError unless ``cid_date`` is ``YYYY-MM-DD``
    and a real calendar date (``2026-02-30`` is refused)."""
    if not (isinstance(cid_date, str) and _CID_DATE.fullmatch(cid_date)):
        raise RequestParameterError(
            f"cid_date must be YYYY-MM-DD, got {cid_date!r}"
        )
    try:
        datetime.date.fromisoformat(cid_date)
    except ValueError:
        raise RequestParameterError(
            f"cid_date must be a real calendar date, got {cid_date!r}"
        ) from None


_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")

_OTP = re.compile(r"[0-9]{6}")


def _transfer_destination(
    email_dst: str | None,
    user_id_dst: int | str | None,
    tfa_token: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The body keys of a transfer to another account; {} for none.

    Mirrors bfx-api-node-rest's ``transfer`` (G7): ``email_dst`` is an
    email address, ``user_id_dst`` a positive int32, the two are mutually
    exclusive (the docs do not say which wins, and the destination of a
    money move must be unambiguous), and ``tfa_token`` only goes with one
    of them, shaped ``{"method": "otp", "token": "<6 digits>"}`` or
    ``{"method": "u2f", "response": {...}}``. No message echoes the email
    or a token value.
    """
    extra: dict[str, Any] = {}
    if email_dst is not None:
        value: object = email_dst
        if not isinstance(value, str) or not _EMAIL.fullmatch(value.strip()):
            got = (
                "a string that is not one"
                if isinstance(value, str)
                else type(value).__name__
            )
            raise RequestParameterError(
                "email_dst must be an email address (the destination sub- "
                f"or master-account), got {got}"
            )
        extra["email_dst"] = value.strip()
    if user_id_dst is not None:
        extra["user_id_dst"] = _positive_int(
            "user_id_dst", user_id_dst, maximum=_INT32_MAX
        )
    if email_dst is not None and user_id_dst is not None:
        raise RequestParameterError(
            "email_dst and user_id_dst are mutually exclusive; pass only "
            "one destination account"
        )
    if tfa_token is None:
        return extra
    if not extra:
        raise RequestParameterError(
            "tfa_token applies only to a transfer to another account "
            "(email_dst or user_id_dst)"
        )
    token: object = tfa_token
    if not isinstance(token, Mapping):
        raise RequestParameterError(
            "tfa_token must be a mapping {'method': 'otp', 'token': ...} "
            "or {'method': 'u2f', 'response': {...}}"
        )
    method = token.get("method")
    if method == "otp":
        otp = token.get("token")
        if not isinstance(otp, str) or not _OTP.fullmatch(otp):
            raise RequestParameterError(
                "tfa_token['token'] must be the 6-digit OTP as a string "
                "when method is 'otp'"
            )
    elif method == "u2f":
        if not isinstance(token.get("response"), Mapping):
            raise RequestParameterError(
                "tfa_token['response'] must be the WebAuthn assertion "
                "mapping when method is 'u2f'"
            )
    else:
        raise RequestParameterError(
            "tfa_token['method'] must be 'otp' or 'u2f'"
        )
    # Plain JSON: the nested assertion goes out as given, not through the
    # order-field encoding (which drops None and turns bools into 1/0).
    extra["tfaToken"] = _PlainJSON(dict(token))
    return extra


class RestAuthEndpoints(Interface):
    def __init__(
        self,
        host: str,
        api_key: str | None = None,
        api_secret: str | None = None,
        *,
        lossless_financial_decode: bool = False,
        decimal_mode: bool | None = None,
        nonce_provider: Callable[[], int] | None = None,
        refused_writes: RefusedWrites = DEFAULT_REFUSED_WRITES,
    ):
        """
        Args:
            refused_writes: What a write answered with a notification whose
                STATUS is ERROR or FAILURE does. ``"raise"``: every such
                write raises `RefusedWriteError`. ``"raise_except_cancel"``
                (default): the same, except the cancels (`cancel_order`,
                `cancel_order_multi`, `cancel_funding_offer`,
                `cancel_all_funding_offers`, `cancel_recurring_algo_order`,
                and `submit_order_multi` when every op is
                ``oc``/``oc_multi``), which return the reply as before: Bitfinex answers ERROR ("Order not
                found") for an id already filled or cancelled, which a
                caller usually treats as done. Every cancel refusal
                returns under the default, as in bfx-api-node-rest#209.
                ``"return"``: no write raises, the behaviour before
                `RefusedWriteError`. ``order_gone`` exists only on the
                raised error; a returned Notification carries just its
                ``status`` and ``text``.
        """
        if refused_writes not in _REFUSED_WRITES_MODES:
            raise ValueError(
                f"refused_writes must be one of "
                f"{sorted(_REFUSED_WRITES_MODES)}, got {refused_writes!r}"
            )
        super().__init__(
            host,
            api_key,
            api_secret,
            lossless_financial_decode=lossless_financial_decode,
            decimal_mode=decimal_mode,
            nonce_provider=nonce_provider,
        )
        self._refused_writes: RefusedWrites = refused_writes

    def _write(
        self,
        endpoint: str,
        body: Any | None = None,
        *,
        cancel: bool = False,
        raw_keys: bool = False,
    ) -> Any:
        """POST a write; the reply (a notification, or for the ``ext/*``
        writes whatever Bitfinex answers).

        Raises `RefusedWriteError` when the reply's top-level STATUS is
        ERROR or FAILURE, unless ``refused_writes`` lets it through
        (``"return"``, or ``"raise_except_cancel"`` for a ``cancel``).
        ``raw_keys`` keeps the reply's object keys as received, for a
        write whose reply shape Bitfinex does not document.
        """
        if raw_keys:
            reply = self._m.post(endpoint, body=body, raw_keys=True)
        else:
            reply = self._m.post(endpoint, body=body)
        if self._refused_writes == "return" or (
            cancel and self._refused_writes == "raise_except_cancel"
        ):
            return reply
        refused = RefusedWriteError.from_reply(endpoint, reply)
        if refused is not None:
            raise refused
        return reply

    def get_user_info_raw(self) -> list[Any]:
        """Authenticated identity proof without legacy model field remapping."""
        data = self._m.post("auth/r/info/user")
        if not isinstance(data, list):
            raise GenericError(
                f"Unexpected User Info response: {type(data).__name__}"
            )
        return data

    def get_user_info(self) -> UserInfo:
        return serializers.UserInfo.parse(*self._m.post("auth/r/info/user"))

    def get_login_history(
        self,
        *,
        start: int | str | None = None,
        end: int | str | None = None,
        limit: int | None = None,
    ) -> list[LoginHistory]:
        """Past logins; ``limit`` max 250. ``start``/``end`` in ms."""
        limit = clamp_limit("get_login_history", limit)
        return [
            serializers.LoginHistory.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/logins/hist",
                body={"start": start, "end": end, "limit": limit},
            )
        ]

    def get_account_summary(self) -> AccountSummary:
        """Fee rates, 30-day trading volume and fees, 30-day funding
        earnings and LEO level of the account.

        A section missing from the response comes back as None.
        """
        # Keys as sent: the volume and fee maps are keyed by currency code
        # ("USD", "vol_BFX"), which snake-casing would mangle.
        data = self._m.post("auth/r/summary", raw_keys=True)

        leo = _slot(data, 9)
        if not isinstance(leo, dict):
            leo = {}

        return serializers.AccountSummary.parse(
            _slot(data, 4, 0, 0),
            _slot(data, 4, 0, 5),
            _slot(data, 4, 1, 0),
            _slot(data, 4, 1, 1),
            _slot(data, 4, 1, 2),
            _slot(data, 4, 1, 5),
            _money(_slot(data, 5, 0)),
            _money(_slot(data, 5, 1)),
            _slot(data, 5, 2),
            _money(_slot(data, 6, 1)),
            _slot(data, 6, 2),
            leo.get("leo_lev"),
            leo.get("leo_amount_avg"),
        )

    def get_key_permissions(self) -> list[KeyPermission]:
        """Read/write permissions of the API key in use, one per scope."""
        return [
            serializers.KeyPermission.parse(*sub_data)
            for sub_data in self._m.post("auth/r/permissions")
        ]

    def get_audit_history(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[AuditHistory]:
        """Account changelog (the docs' "Changelog"); ``limit`` max 500."""
        limit = clamp_limit("get_audit_history", limit)
        return [
            serializers.AuditHistory.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/audit/hist",
                body={"start": start, "end": end, "limit": limit},
            )
        ]

    def get_alerts(self) -> list[Alert]:
        """Active price alerts (see ``set_alert`` and ``delete_alert``)."""
        return [
            serializers.Alert.parse(*sub_data)
            for sub_data in self._m.post("auth/r/alerts")
        ]

    def set_alert(
        self,
        type: str,
        symbol: str,
        price: str | float | Decimal,
        *,
        count: int | None = None,
    ) -> Alert:
        """Set a price alert. ``type`` is ``"price"``; ``count`` is how many
        times the alert may fire (Bitfinex's default is 100)."""
        body = {"type": type, "symbol": symbol, "price": price, "count": count}

        return serializers.Alert.parse(
            *self._m.post("auth/w/alert/set", body=body)
        )

    def delete_alert(self, symbol: str, price: str | float | Decimal) -> bool:
        """Delete the price alert on ``symbol`` at ``price``.

        Alert keys (``Alert.info``, ``"price:tETHUSD:220"``) carry the price
        as a plain number, so ``price`` is normalised to match: ``600``,
        ``600.0``, ``"600.0"`` and ``Decimal("600.0")`` all address
        ``price:...:600``. A string that is not a number goes in as written.
        """
        data = self._m.post(
            f"auth/w/alert/price:{symbol}:{_alert_price(price)}/del"
        )
        if (
            not isinstance(data, list)
            or len(data) == 0
            or not isinstance(data[0], bool)
        ):
            raise GenericError(f"Unexpected Alert Delete response: {data!r}")
        return data[0]

    def get_settings(self, keys: list[str]) -> list[UserSetting]:
        """Custom settings stored under ``keys`` (``api:...``)."""
        # Keys as sent: the values are caller-defined objects.
        return [
            serializers.UserSetting.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/settings", body={"keys": keys}, raw_keys=True
            )
        ]

    def set_settings(self, settings: dict[str, Any]) -> Notification[list[Any]]:
        """Create or overwrite custom settings; every key must match
        ``/^api:[A-Za-z0-9_-]*$/``. ``data`` is ``[number_of_settings]``.

        Values go out as plain JSON, not through the order-field encoding:
        bools stay ``true``/``false``, numbers stay numbers (a Decimal as an
        int or float; one a float cannot hold exactly raises ValueError).
        A top-level key whose value is None is dropped, as before; None
        nested inside a value stays ``null``. NaN or an infinity raises
        NonFiniteNumberError (a ValueError) before the request is sent.
        """
        body = {
            "settings": _PlainJSON(
                {
                    key: value
                    for key, value in settings.items()
                    if value is not None
                }
            )
        }
        return _Notification[list[Any]](None).parse(
            *self._write("auth/w/settings/set", body=body)
        )

    def delete_settings(self, keys: list[str]) -> Notification[list[Any]]:
        """Delete the custom settings stored under ``keys``."""
        # The page's field table names the field "Settings"; its request
        # sample and the official bfx-api-node-rest client send "keys".
        return _Notification[list[Any]](None).parse(
            *self._write("auth/w/settings/del", body={"keys": keys})
        )

    def get_balance_available_for_orders_or_offers(
        self,
        symbol: str,
        type: str,
        *,
        dir: int | None = None,
        rate: str | None = None,
        lev: str | None = None,
    ) -> BalanceAvailable:
        body = {
            "symbol": symbol,
            "type": type,
            "dir": dir,
            "rate": rate,
            "lev": lev,
        }

        return serializers.BalanceAvailable.parse(
            *self._m.post("auth/calc/order/avail", body=body)
        )

    def get_wallets(self) -> list[Wallet]:
        return [
            serializers.Wallet.parse(*sub_data)
            for sub_data in self._m.post("auth/r/wallets")
        ]

    def get_orders(
        self,
        *,
        symbol: str | None = None,
        ids: Sequence[int | str] | None = None,
        gid: int | str | None = None,
        cid: int | str | None = None,
        cid_date: str | None = None,
    ) -> list[Order]:
        """Active orders, optionally narrowed to one pair, some order ids,
        a group id, or a client id.

        Args:
            symbol: Requests ``auth/r/orders/{symbol}``; None for every pair.
            ids: Order ids (``id``, an int64 array). Ints are the documented
                type; strings of digits (``"1234567"``) are still accepted,
                as the old ``list[str]`` annotation invited, and are sent
                as JSON numbers. An empty list raises (pass None for every
                order). Anything else raises.
            gid: Group id filter: a positive int, or a digit string sent
                as a number.
            cid: Client id filter, checked like ``gid``; Bitfinex needs
                ``cid_date`` with it.
            cid_date: The cid's UTC day, ``YYYY-MM-DD`` and a real calendar
                date; only with ``cid``.

        Raises:
            RequestParameterError: an empty ``ids``, an id, ``gid`` or
                ``cid`` that is not a positive integer, ``cid`` without
                ``cid_date`` (or the reverse), or a ``cid_date`` not shaped
                ``YYYY-MM-DD`` or not a real date; nothing is sent.

        https://docs.bitfinex.com/reference/rest-auth-retrieve-orders
        """
        if (cid is None) != (cid_date is None):
            raise RequestParameterError(
                "cid and cid_date go together: Bitfinex filters by client "
                "id only with the cid's date"
            )
        if cid_date is not None:
            _check_cid_date(cid_date)
        if symbol is None:
            endpoint = "auth/r/orders"
        else:
            endpoint = f"auth/r/orders/{symbol}"

        body = {
            "id": None if ids is None else _order_ids(ids),
            "gid": None if gid is None else _positive_int("gid", gid),
            "cid": None if cid is None else _positive_int("cid", cid),
            "cid_date": cid_date,
        }
        return [
            serializers.Order.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def submit_order(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        price: str | float | Decimal,
        *,
        lev: int | None = None,
        price_trailing: str | float | Decimal | None = None,
        price_aux_limit: str | float | Decimal | None = None,
        price_oco_stop: str | float | Decimal | None = None,
        gid: int | None = None,
        cid: int | None = None,
        flags: int | None = None,
        tif: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Notification[Order]:
        body = {
            "type": type,
            "symbol": symbol,
            "amount": amount,
            "price": price,
            "lev": lev,
            "price_trailing": price_trailing,
            "price_aux_limit": price_aux_limit,
            "price_oco_stop": price_oco_stop,
            "gid": gid,
            "cid": cid,
            "flags": flags,
            "tif": tif,
            "meta": meta,
        }

        return _Notification[Order](serializers.Order).parse(
            *self._write("auth/w/order/submit", body=body)
        )

    def update_order(
        self,
        id: int,
        *,
        amount: str | float | Decimal | None = None,
        price: str | float | Decimal | None = None,
        cid: int | None = None,
        cid_date: str | None = None,
        gid: int | None = None,
        flags: int | None = None,
        lev: int | None = None,
        delta: str | float | Decimal | None = None,
        price_aux_limit: str | float | Decimal | None = None,
        price_trailing: str | float | Decimal | None = None,
        tif: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Notification[Order]:
        """Update an open order (``auth/w/order/update``).

        ``meta`` is the order metadata object, as on ``submit_order``
        (e.g. ``{"aff_code": "..."}`` or ``{"make_visible": 1}``); left
        out of the body when None.

        https://docs.bitfinex.com/reference/rest-auth-update-order
        """
        body = {
            "id": id,
            "amount": amount,
            "price": price,
            "cid": cid,
            "cid_date": cid_date,
            "gid": gid,
            "flags": flags,
            "lev": lev,
            "delta": delta,
            "price_aux_limit": price_aux_limit,
            "price_trailing": price_trailing,
            "tif": tif,
            "meta": meta,
        }

        return _Notification[Order](serializers.Order).parse(
            *self._write("auth/w/order/update", body=body)
        )

    def cancel_order(
        self,
        *,
        id: int | None = None,
        cid: int | None = None,
        cid_date: str | None = None,
    ) -> Notification[Order]:
        return _Notification[Order](serializers.Order).parse(
            *self._write(
                "auth/w/order/cancel",
                body={"id": id, "cid": cid, "cid_date": cid_date},
                cancel=True,
            )
        )

    def cancel_order_multi(
        self,
        *,
        id: list[int] | None = None,
        cid: list[tuple[int, str]] | None = None,
        gid: list[int] | None = None,
        all: bool | None = None,
    ) -> Notification[list[Order]]:
        body = {"id": id, "cid": cid, "gid": gid, "all": all}

        return _Notification[list[Order]](
            serializers.Order, is_iterable=True
        ).parse(
            *self._write("auth/w/order/cancel/multi", body=body, cancel=True)
        )

    def submit_order_multi(
        self, ops: Sequence[tuple[OrderMultiOp, Mapping[str, Any]]]
    ) -> Notification[list[Notification[list[Order]]]]:
        """Send 1 to 75 order operations in one request.

        Each op is ``(name, params)``: ``"on"`` submits (the
        ``submit_order`` fields), ``"oc"`` cancels (``id``, or ``cid`` and
        ``cid_date``), ``"oc_multi"`` cancels many (``id``/``cid``/``gid``
        lists or ``all``) and ``"ou"`` updates (the ``update_order``
        fields). ``data`` holds one notification per op, its ``data``
        always a list of orders (empty when the op carried none).

        Only the top-level STATUS can raise `RefusedWriteError`; each op's
        own STATUS stays the caller's to check. A batch of only ``oc`` /
        ``oc_multi`` ops counts as a cancel for ``refused_writes``.
        """
        wire_ops = order_multi_ops("submit_order_multi", ops)
        body = {"ops": wire_ops}

        notification = _Notification[list[Any]](None).parse(
            *self._write(
                "auth/w/order/multi",
                body=body,
                cancel=all(op[0] in ORDER_MULTI_CANCEL_OPS for op in wire_ops),
            )
        )

        results: list[Notification[list[Order]]] = []
        for sub_data in notification.data or []:
            sub = _Notification[list[Any]](None).parse(*sub_data)
            sub.data = _orders(sub.data)
            results.append(cast(Notification[list[Order]], sub))

        notification.data = results

        return cast(Notification[list[Notification[list[Order]]]], notification)

    def get_orders_history(
        self,
        *,
        symbol: str | None = None,
        ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Order]:
        if symbol is None:
            endpoint = "auth/r/orders/hist"
        else:
            endpoint = f"auth/r/orders/{symbol}/hist"

        limit = clamp_limit("get_orders_history", limit)
        body = {"id": ids, "start": start, "end": end, "limit": limit}

        return [
            serializers.Order.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_otc_orders_history(
        self,
        symbol: str,
        *,
        ids: list[int] | None = None,
        start: int | str | None = None,
        end: int | str | None = None,
        limit: int | None = None,
    ) -> list[OtcOrder]:
        """Historic OTC orders on ``symbol``; ``limit`` max 500."""
        limit = clamp_limit("get_otc_orders_history", limit)
        body = {"id": ids, "start": start, "end": end, "limit": limit}

        return [
            serializers.OtcOrder.parse(*sub_data)
            for sub_data in self._m.post(
                f"auth/r/orders/otc/{symbol}/hist", body=body
            )
        ]

    def get_order_trades(self, symbol: str, id: int) -> list[OrderTrade]:
        return [
            serializers.OrderTrade.parse(*sub_data)
            for sub_data in self._m.post(f"auth/r/order/{symbol}:{id}/trades")
        ]

    def get_trades_history(
        self,
        *,
        symbol: str | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Trade]:
        if symbol is None:
            endpoint = "auth/r/trades/hist"
        else:
            endpoint = f"auth/r/trades/{symbol}/hist"

        limit = clamp_limit("get_trades_history", limit)
        body = {"sort": sort, "start": start, "end": end, "limit": limit}

        return [
            serializers.Trade.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_ledgers(
        self,
        currency: str | None = None,
        *,
        category: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        wallet: Literal["exchange", "margin", "funding"] | None = None,
    ) -> list[Ledger]:
        if currency is None:
            endpoint = "auth/r/ledgers/hist"
        else:
            endpoint = f"auth/r/ledgers/{currency}/hist"

        limit = clamp_limit("get_ledgers", limit)
        body: dict[str, Any] = {
            "category": category,
            "start": start,
            "end": end,
            "limit": limit,
        }

        # Sent only when asked for, so the default request body is unchanged.
        if wallet is not None:
            body["wallet"] = wallet

        return [
            serializers.Ledger.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_base_margin_info(self) -> BaseMarginInfo:
        return serializers.BaseMarginInfo.parse(
            *self._m.post("auth/r/info/margin/base")
        )

    def get_symbol_margin_info(self, symbol: str) -> SymbolMarginInfo:
        return serializers.SymbolMarginInfo.parse(
            *self._m.post(f"auth/r/info/margin/{symbol}")
        )

    def get_all_symbols_margin_info(self) -> list[SymbolMarginInfo]:
        return [
            serializers.SymbolMarginInfo.parse(*sub_data)
            for sub_data in self._m.post("auth/r/info/margin/sym_all")
        ]

    def get_positions(self) -> list[Position]:
        return [
            serializers.Position.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions")
        ]

    def claim_position(
        self, id: int, *, amount: str | float | Decimal | None = None
    ) -> Notification[PositionClaim]:
        return _Notification[PositionClaim](serializers.PositionClaim).parse(
            *self._write(
                "auth/w/position/claim", body={"id": id, "amount": amount}
            )
        )

    def increase_position(
        self, symbol: str, amount: str | float | Decimal
    ) -> Notification[PositionIncrease]:
        return _Notification[PositionIncrease](
            serializers.PositionIncrease
        ).parse(
            *self._write(
                "auth/w/position/increase",
                body={"symbol": symbol, "amount": amount},
            )
        )

    def update_position_funding_type(
        self, symbol: str, type: Literal[0, 1]
    ) -> Notification[Literal[None]]:
        """Switch the funding of ``symbol``'s margin position between daily
        (``type=0``) and term (``type=1``) funding.

        A write: answers a ``puft-req`` notification with no DATA, and
        raises `RefusedWriteError` when Bitfinex refuses it. ``type`` must
        be the int 0 or 1 (not a bool), checked before anything is sent.
        https://docs.bitfinex.com/reference/update-position-funding-type
        """
        value: object = type
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value not in (0, 1)
        ):
            raise ValueError(
                f"type must be 0 (daily) or 1 (term), got {value!r}"
            )
        return _Notification[Literal[None]](None).parse(
            *self._write(
                "auth/w/position/update/funding/type",
                body={"symbol": symbol, "type": type},
            )
        )

    def get_increase_position_info(
        self, symbol: str, amount: str | float | Decimal
    ) -> PositionIncreaseInfo:
        return serializers.PositionIncreaseInfo.parse(
            *self._m.post(
                "auth/r/position/increase/info",
                body={"symbol": symbol, "amount": amount},
            )
        )

    def get_positions_history(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        id: int | str | None = None,
    ) -> list[PositionHistory]:
        """Closed positions; ``limit`` max 100.

        ``id``: one position id (an int, or a string of digits), sent as a
        number and only when given; anything else raises
        RequestParameterError before the request.
        https://docs.bitfinex.com/reference/rest-auth-positions-hist
        """
        limit = clamp_limit("get_positions_history", limit)
        body = _with_position_id(
            {"start": start, "end": end, "limit": limit}, id
        )
        return [
            serializers.PositionHistory.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions/hist", body=body)
        ]

    def get_positions_snapshot(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        id: int | str | None = None,
    ) -> list[PositionSnapshot]:
        """Active positions as of a past time; ``limit`` max 500.

        ``id``: one position id (an int, or a string of digits), sent as a
        number and only when given; anything else raises
        RequestParameterError before the request.
        https://docs.bitfinex.com/reference/rest-auth-positions-snap
        """
        limit = clamp_limit("get_positions_snapshot", limit)
        body = _with_position_id(
            {"start": start, "end": end, "limit": limit}, id
        )
        return [
            serializers.PositionSnapshot.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions/snap", body=body)
        ]

    def get_positions_audit(
        self,
        *,
        ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[PositionAudit]:
        # The API field is `id` (array of position ids); `ids` was ignored.
        limit = clamp_limit("get_positions_audit", limit)
        body = {"id": ids, "start": start, "end": end, "limit": limit}

        return [
            serializers.PositionAudit.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions/audit", body=body)
        ]

    def set_derivative_position_collateral(
        self, symbol: str, collateral: str | float | Decimal
    ) -> DerivativePositionCollateral:
        return serializers.DerivativePositionCollateral.parse(
            *(
                self._m.post(
                    "auth/w/deriv/collateral/set",
                    body={"symbol": symbol, "collateral": collateral},
                )[0]
            )
        )

    def get_derivative_position_collateral_limits(
        self, symbol: str
    ) -> DerivativePositionCollateralLimits:
        # The documented path is plural: `.../collateral/limits`.
        return serializers.DerivativePositionCollateralLimits.parse(
            *self._m.post(
                "auth/calc/deriv/collateral/limits", body={"symbol": symbol}
            )
        )

    def get_funding_offers(
        self, *, symbol: str | None = None
    ) -> list[FundingOffer]:
        if symbol is None:
            endpoint = "auth/r/funding/offers"
        else:
            endpoint = f"auth/r/funding/offers/{symbol}"

        return [
            serializers.FundingOffer.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = None,
    ) -> Notification[FundingOffer]:
        """Submit a funding offer (rest-auth-submit-funding-offer).

        Raises:
            FundingOfferParameterError: (a RequestParameterError and a
                ValueError) ``period`` is not an integer from 2 to 120,
                ``amount`` is zero or not a number, a ``LIMIT`` offer's
                ``rate`` is not above 0, or ``flags`` holds anything but the
                documented offer flags (Hidden, 64). Nothing is signed or
                sent. An amount with more than 8 decimals is sent as given:
                Bitfinex rounds it to the 8th decimal server-side. See
                `bfxapi._utils.funding_offer`.
            NonFiniteNumberError: ``amount`` or ``rate`` is NaN or
                infinite; nothing is signed or sent.
        """
        check_funding_offer(
            "submit_funding_offer",
            type=type,
            amount=amount,
            rate=rate,
            period=period,
            flags=flags,
        )
        body = {
            "type": type,
            "symbol": symbol,
            "amount": amount,
            "rate": rate,
            "period": period,
            "flags": flags,
        }

        return _Notification[FundingOffer](serializers.FundingOffer).parse(
            *self._write("auth/w/funding/offer/submit", body=body)
        )

    def cancel_funding_offer(self, id: int) -> Notification[FundingOffer]:
        return _Notification[FundingOffer](serializers.FundingOffer).parse(
            *self._write(
                "auth/w/funding/offer/cancel", body={"id": id}, cancel=True
            )
        )

    def cancel_all_funding_offers(
        self, currency: str
    ) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._write(
                "auth/w/funding/offer/cancel/all",
                body={"currency": currency},
                cancel=True,
            )
        )

    def submit_funding_close(self, id: int) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._write("auth/w/funding/close", body={"id": id})
        )

    def toggle_auto_renew(
        self,
        status: bool | int,
        currency: str,
        *,
        amount: str | float | Decimal | None = None,
        rate: str | float | Decimal | None = None,
        period: int | None = None,
    ) -> Notification[FundingAutoRenew]:
        # The API takes status as integer 1/0 and rate as a decimal
        # percentage (0 renews at FRR), not a bool and an int.
        body = {
            "status": int(status),
            "currency": currency,
            "amount": amount,
            "rate": rate,
            "period": period,
        }

        return _Notification[FundingAutoRenew](
            serializers.FundingAutoRenew
        ).parse(*self._write("auth/w/funding/auto", body=body))

    def toggle_keep_funding(
        self,
        type: Literal["credit", "loan"],
        *,
        ids: list[int] | None = None,
        changes: dict[int, Literal[1, 2]] | None = None,
    ) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._write(
                "auth/w/funding/keep",
                body={"type": type, "id": ids, "changes": changes},
            )
        )

    def get_funding_offers_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingOffer]:
        if symbol is None:
            endpoint = "auth/r/funding/offers/hist"
        else:
            endpoint = f"auth/r/funding/offers/{symbol}/hist"

        limit = clamp_limit("get_funding_offers_history", limit)
        return [
            serializers.FundingOffer.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_loans(
        self, *, symbol: str | None = None
    ) -> list[FundingLoan]:
        if symbol is None:
            endpoint = "auth/r/funding/loans"
        else:
            endpoint = f"auth/r/funding/loans/{symbol}"

        return [
            serializers.FundingLoan.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def get_funding_loans_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingLoan]:
        if symbol is None:
            endpoint = "auth/r/funding/loans/hist"
        else:
            endpoint = f"auth/r/funding/loans/{symbol}/hist"

        limit = clamp_limit("get_funding_loans_history", limit)
        return [
            serializers.FundingLoan.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_credits(
        self, *, symbol: str | None = None
    ) -> list[FundingCredit]:
        if symbol is None:
            endpoint = "auth/r/funding/credits"
        else:
            endpoint = f"auth/r/funding/credits/{symbol}"

        return [
            serializers.FundingCredit.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def get_funding_credits_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingCredit]:
        if symbol is None:
            endpoint = "auth/r/funding/credits/hist"
        else:
            endpoint = f"auth/r/funding/credits/{symbol}/hist"

        limit = clamp_limit("get_funding_credits_history", limit)
        return [
            serializers.FundingCredit.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_trades_history(
        self,
        *,
        symbol: str | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingTrade]:
        if symbol is None:
            endpoint = "auth/r/funding/trades/hist"
        else:
            endpoint = f"auth/r/funding/trades/{symbol}/hist"

        limit = clamp_limit("get_funding_trades_history", limit)
        body = {"sort": sort, "start": start, "end": end, "limit": limit}

        return [
            serializers.FundingTrade.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_funding_info(self, key: str) -> FundingInfo:
        return serializers.FundingInfo.parse(
            *self._m.post(f"auth/r/info/funding/{key}")
        )

    def transfer_between_wallets(
        self,
        from_wallet: str,
        to_wallet: str,
        currency: str,
        currency_to: str,
        amount: str | float | Decimal,
        *,
        email_dst: str | None = None,
        user_id_dst: int | str | None = None,
        tfa_token: Mapping[str, Any] | None = None,
    ) -> Notification[Transfer]:
        """Move ``amount`` between wallets, or to another account.

        Args:
            email_dst: Send to the sub- or master-account with this email
                address (``email_dst``, trimmed; only when given).
            user_id_dst: Send to the sub- or master-account with this user
                id (``user_id_dst``, a positive int32; an int or a string
                of digits, sent as a number). Pass ``email_dst`` or
                ``user_id_dst``, never both.
            tfa_token: 2FA for a transfer to another account, sent as the
                ``tfaToken`` field. Bitfinex requires it when the client
                authenticates with an auth token instead of an API key:
                ``{"method": "otp", "token": "123456"}`` or
                ``{"method": "u2f", "response": {...}}``. Sent as given
                (plain JSON), never logged.

        With none of the three the body is the one sent before they existed.

        Raises:
            RequestParameterError: a malformed ``email_dst`` or
                ``user_id_dst``, both of them, a ``tfa_token`` without a
                destination account, or one of the wrong shape; nothing is
                sent and no message echoes the email or the token.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).

        https://docs.bitfinex.com/reference/rest-auth-transfer
        """
        body: dict[str, Any] = {
            "from": from_wallet,
            "to": to_wallet,
            "currency": currency,
            "currency_to": currency_to,
            "amount": amount,
            **_transfer_destination(email_dst, user_id_dst, tfa_token),
        }

        return _Notification[Transfer](serializers.Transfer).parse(
            *self._write("auth/w/transfer", body=body)
        )

    def submit_wallet_withdrawal(
        self,
        wallet: str,
        method: str,
        address: str,
        amount: str | float | Decimal,
        *,
        payment_id: str | None = None,
        fee_deduct: int | None = None,
        note: str | None = None,
        travel_rule_tos: bool | None = None,
        vasp_did: str | None = None,
        vasp_name: str | None = None,
        beneficiary_self: bool | None = None,
        dest_firstname: str | None = None,
        dest_lastname: str | None = None,
        dest_corp_name: str | None = None,
    ) -> Notification[Withdrawal]:
        """Request a withdrawal.

        Travel rule details are optional: set ``travel_rule_tos`` to send
        them, name the receiving VASP with ``vasp_did``/``vasp_name`` (DIDs
        from ``rest.public.get_vasps()``), and either set
        ``beneficiary_self`` or give ``dest_firstname`` + ``dest_lastname``
        or ``dest_corp_name``.
        """
        body: dict[str, Any] = {
            "wallet": wallet,
            "method": method,
            "address": address,
            "amount": amount,
        }

        optional: dict[str, Any] = {
            "payment_id": payment_id,
            "fee_deduct": fee_deduct,
            "note": note,
            # Documented as JSON booleans, so sent as true/false rather
            # than the 1/0 the body encoder gives other bool fields.
            "travel_rule_tos": _plain_bool(travel_rule_tos),
            "vasp_did": vasp_did,
            "vasp_name": vasp_name,
            "beneficiary_self": _plain_bool(beneficiary_self),
            "dest_firstname": dest_firstname,
            "dest_lastname": dest_lastname,
            "dest_corp_name": dest_corp_name,
        }

        # Sent only when asked for, so the default request body is unchanged.
        body.update({k: v for k, v in optional.items() if v is not None})

        return _Notification[Withdrawal](serializers.Withdrawal).parse(
            *self._write("auth/w/withdraw", body=body)
        )

    def get_deposit_address(
        self, wallet: str, method: str, op_renew: bool = False
    ) -> Notification[DepositAddress]:
        return _Notification[DepositAddress](serializers.DepositAddress).parse(
            *self._write(
                "auth/w/deposit/address",
                body={"wallet": wallet, "method": method, "op_renew": op_renew},
            )
        )

    def get_deposit_addresses(
        self,
        method: str,
        *,
        page: int | None = None,
        page_size: int | None = None,
    ) -> list[DepositAddressEntry]:
        """Every deposit address of ``method`` (e.g. ``"bitcoin"``).

        ``page`` defaults to 1; ``page_size`` is 20 to 100 (default 20).
        """
        body: dict[str, Any] = {"method": method}

        # Sent only when asked for, so the default request body is unchanged.
        if page is not None:
            body["page"] = page
        if page_size is not None:
            body["pageSize"] = page_size

        return [
            serializers.DepositAddressEntry.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/deposit/address/all", body=body
            )
        ]

    def generate_deposit_invoice(
        self, wallet: str, currency: str, amount: str | float | Decimal
    ) -> LightningNetworkInvoice:
        return serializers.LightningNetworkInvoice.parse(
            *self._m.post(
                "auth/w/deposit/invoice",
                body={"wallet": wallet, "currency": currency, "amount": amount},
            )
        )

    def get_movements(
        self,
        *,
        currency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        ids: list[int] | None = None,
        address: str | None = None,
    ) -> list[Movement]:
        """Past deposits and withdrawals, optionally filtered by movement
        ``ids`` or by deposit ``address``."""
        if currency is None:
            endpoint = "auth/r/movements/hist"
        else:
            endpoint = f"auth/r/movements/{currency}/hist"

        limit = clamp_limit("get_movements", limit)
        body: dict[str, Any] = {"start": start, "end": end, "limit": limit}

        # Sent only when asked for, so the default request body is unchanged.
        # The API field for the movement ids is `id`.
        if ids is not None:
            body["id"] = ids
        if address is not None:
            body["address"] = address

        return [
            serializers.Movement.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_movement_info(self, id: int) -> MovementInfo:
        """Detailed information about one deposit or withdrawal."""
        return serializers.MovementInfo.parse(
            *self._m.post("auth/r/movements/info", body={"id": id})
        )

    def get_wallets_history(
        self, *, currency: str | None = None, end: int | None = None
    ) -> list[WalletHistory]:
        """Wallet balances as they stood at ``end`` (ms; default now),
        optionally for one ``currency``. Node: ``walletsHistory``."""
        return [
            serializers.WalletHistory.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/wallets/hist",
                body={"currency": currency, "end": end},
            )
        ]

    def get_core_settings(self, keys: list[str]) -> list[CoreSetting]:
        """Core (platform) settings stored under ``keys``. Node:
        ``getCoreSettings``."""
        # Keys as sent: the values are platform-defined. Built without a
        # serializer: "value" is a monetary label, and decimal mode would turn
        # a setting's number into a Decimal and fail on a boolean.
        return [
            CoreSetting(key=row[0], value=row[1])
            for row in self._m.post(
                "auth/r/settings/core", body={"keys": keys}, raw_keys=True
            )
        ]

    def get_weighted_averages(
        self,
        *,
        symbol: str | None = None,
        start: int | None = None,
        end: int | None = None,
        limit: int | None = None,
    ) -> WeightedAverages:
        """Weighted average buy and sell prices of the account's trades on
        ``symbol`` between ``start`` and ``end`` (ms). Node:
        ``getWeightedAverages``."""
        body = {"symbol": symbol, "start": start, "end": end, "limit": limit}
        return serializers.WeightedAverages.parse(
            *self._m.post("auth/r/trades/calc", body=body)
        )

    def get_performance(self, params: Mapping[str, Any] | None = None) -> Any:
        """Daily account performance history (``auth/r/stats/perf:1D/hist``),
        as received, object keys included: Bitfinex documents no shape for
        it. ``params`` is the body, with the client's usual wire encoding
        (booleans as 1/0, floats and Decimals as strings, None values
        dropped). Node: ``performance``."""
        return self._m.post(
            "auth/r/stats/perf:1D/hist",
            body=dict(params or {}),
            raw_keys=True,
        )

    def get_lnx_invoice_payments(
        self,
        action: LnxInvoicePaymentsAction,
        *,
        txid: str | None = None,
        offset: int | None = None,
    ) -> list[LightningInvoicePayment]:
        """Lightning Network invoices or payments
        (``auth/r/ext/invoice/payments``). Node: ``lnxInvoicePayments``.

        ``getInvoicesByUser`` / ``getPaymentsByUser`` list them (``offset``
        pages) from an ``{"invoices": [...]}`` / ``{"payments": [...]}``
        reply or a bare list of objects; ``getInvoiceById`` /
        ``getPaymentById`` read one by its payment hash ``txid`` (required)
        and come back as a one-item list.

        Raises:
            RequestParameterError: an unknown ``action``, or a by-id action
                without ``txid``; nothing is sent.
            UnexpectedReplyError: the reply has not the documented shape.
        """
        if action not in _LNX_ACTIONS:
            raise RequestParameterError(
                f"action must be one of {sorted(_LNX_ACTIONS)}, got {action!r}"
            )
        by_id = action in ("getInvoiceById", "getPaymentById")
        if by_id and not txid:
            raise RequestParameterError(f"{action} requires txid")

        query: dict[str, Any] = {}
        if txid is not None:
            query["txid"] = txid
        if offset is not None:
            query["offset"] = offset

        reply = self._m.post(
            "auth/r/ext/invoice/payments",
            body={"action": action, "query": query},
        )

        if by_id:
            rows: Any = [reply]
        elif isinstance(reply, list):
            rows = reply
        else:
            key = "invoices" if action == "getInvoicesByUser" else "payments"
            rows = reply.get(key) if isinstance(reply, dict) else None

        if not isinstance(rows, list) or not all(
            isinstance(row, dict) for row in rows
        ):
            raise UnexpectedReplyError(
                f"Unexpected {action} reply: {reply!r}", raw=reply
            )
        return [_lnx_invoice_payment(row) for row in rows]

    def get_recurring_algo_order(self, algo_order_id: str) -> Any:
        """One recurring algorithmic order, as received, object keys
        included. Node: ``getRecurringAlgoOrder``.

        Raises:
            RequestParameterError: ``algo_order_id`` is empty or holds a
                character other than letters, digits, ``-`` and ``_``; it
                is a path segment, so nothing is sent.
        """
        _check_path_id("algo_order_id", algo_order_id)
        return self._m.post(
            f"auth/r/ext/recurring-ao/detail/{algo_order_id}",
            body={},
            raw_keys=True,
        )

    def get_recurring_algo_orders(
        self, params: Mapping[str, Any] | None = None
    ) -> Any:
        """Recurring algorithmic orders, as received, object keys included.
        ``params`` (e.g. ``{"status": "active"}``) is the body, with the
        client's usual wire encoding (booleans as 1/0, floats and Decimals
        as strings, None values dropped). Node: ``getRecurringAlgoOrders``."""
        return self._m.post(
            "auth/r/ext/recurring-ao/list",
            body=dict(params or {}),
            raw_keys=True,
        )

    def get_recurring_ao_orders(
        self, params: Mapping[str, Any] | None = None
    ) -> Any:
        """Orders the recurring algorithmic orders placed, as received,
        object keys included. ``params`` (e.g. ``{"limit": 5}``) is the
        body, with the client's usual wire encoding (booleans as 1/0, floats
        and Decimals as strings, None values dropped). Node:
        ``getRecurringAoOrders``."""
        return self._m.post(
            "auth/r/ext/recurring-ao/order/list",
            body=dict(params or {}),
            raw_keys=True,
        )

    def submit_recurring_algo_order(self, order: Mapping[str, Any]) -> Any:
        """Create a recurring algorithmic order
        (``auth/w/ext/recurring-ao/create``). Node:
        ``submitRecurringAlgoOrder``.

        ``order`` is the body as Bitfinex names its fields (camelCase),
        with the client's usual wire encoding (booleans as 1/0, floats and
        Decimals as strings, None values dropped). Returns the reply as
        received, object keys included: Bitfinex documents no shape for it.

        Raises:
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).
        """
        return self._write(
            "auth/w/ext/recurring-ao/create", body=dict(order), raw_keys=True
        )

    def update_recurring_algo_order(
        self, algo_order_id: str, order: Mapping[str, Any] | None = None
    ) -> Any:
        """Update a recurring algorithmic order
        (``auth/w/ext/recurring-ao/update/{algo_order_id}``). Node:
        ``updateRecurringAlgoOrder``.

        The body is ``order`` plus ``algoOrderId``, as Node sends it, with
        the client's usual wire encoding. Returns the reply as received,
        object keys included: Bitfinex documents no shape for it.

        Raises:
            RequestParameterError: ``algo_order_id`` is empty or holds a
                character other than letters, digits, ``-`` and ``_`` (it
                is a path segment), or ``order`` carries a different
                ``algoOrderId``; nothing is sent.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).
        """
        _check_path_id("algo_order_id", algo_order_id)
        body = dict(order or {})
        if body.get("algoOrderId", algo_order_id) != algo_order_id:
            raise RequestParameterError(
                f"order['algoOrderId'] {body['algoOrderId']!r} does not "
                f"match algo_order_id {algo_order_id!r}"
            )
        body["algoOrderId"] = algo_order_id
        return self._write(
            f"auth/w/ext/recurring-ao/update/{algo_order_id}",
            body=body,
            raw_keys=True,
        )

    def cancel_recurring_algo_order(self, algo_order_id: str) -> Any:
        """Cancel a recurring algorithmic order
        (``auth/w/ext/recurring-ao/cancel/{algo_order_id}``). Node:
        ``cancelRecurringAlgoOrder``.

        Returns the reply as received, object keys included: Bitfinex
        documents no shape for it. A cancel: under the default
        ``refused_writes`` (``"raise_except_cancel"``) a refusal (an id
        already gone answers ERROR) returns the reply instead of raising.

        Raises:
            RequestParameterError: ``algo_order_id`` is empty or holds a
                character other than letters, digits, ``-`` and ``_``; it
                is a path segment, so nothing is sent.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification and ``refused_writes`` is ``"raise"``.
        """
        _check_path_id("algo_order_id", algo_order_id)
        return self._write(
            f"auth/w/ext/recurring-ao/cancel/{algo_order_id}",
            body={},
            cancel=True,
            raw_keys=True,
        )

    def currency_conversion(
        self, ccy1: str, ccy2: str, amount: str | float | Decimal
    ) -> Any:
        """Convert ``amount`` of ``ccy1`` into ``ccy2``
        (``auth/w/ext/currency/conversion``). Node: ``currencyConversion``.

        Body ``{"ccy1", "ccy2", "amount"}``; a float or Decimal
        ``amount`` goes out as a decimal string, a str as given. Returns the reply as received, object keys
        included: Bitfinex documents no shape for it.

        Raises:
            RequestParameterError: ``ccy1`` or ``ccy2`` is empty, or
                ``amount`` is None; nothing is sent.
            NonFiniteNumberError: ``amount`` is NaN or infinite; nothing is
                sent.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).
        """
        if not ccy1 or not ccy2:
            raise RequestParameterError("ccy1 and ccy2 params are required")
        if amount is None:
            raise RequestParameterError("amount param is required")
        return self._write(
            "auth/w/ext/currency/conversion",
            body={"ccy1": ccy1, "ccy2": ccy2, "amount": amount},
            raw_keys=True,
        )

    def generate_token(
        self,
        scope: str,
        *,
        ttl: int | None = None,
        caps: list[str] | None = None,
        write_permission: bool | None = None,
        cust_ip: str | None = None,
    ) -> str:
        """Generate an auth token (``auth/w/token``). Node:
        ``generateToken``.

        Args:
            scope: Token scope; Bitfinex documents ``"api"``.
            ttl: Lifetime in seconds (Bitfinex's default is 120).
            caps: Permissions, among ``a``, ``o``, ``f``, ``s``, ``w``,
                ``wd``, ``bp``.
            write_permission: Grant write access for ``caps`` (required
                for ``wd``). Sent as a JSON boolean.
            cust_ip: The user's IP address (``_cust_ip``).

        Returns:
            The token string.

        Raises:
            RequestParameterError: ``scope`` is empty; nothing is sent.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).
            UnexpectedReplyError: the reply is not ``[TOKEN]``.
        """
        if not scope:
            raise RequestParameterError("scope param is required")
        body = {
            "scope": scope,
            "ttl": ttl,
            "caps": caps,
            "writePermission": _plain_bool(write_permission),
            "_cust_ip": cust_ip,
        }
        reply = self._write("auth/w/token", body=body)
        if (
            not isinstance(reply, list)
            or len(reply) == 0
            or not isinstance(reply[0], str)
        ):
            # The reply may hold a token: the message names only its shape.
            shape = type(reply).__name__
            if isinstance(reply, list | tuple):
                shape += f" of length {len(reply)}"
            raise UnexpectedReplyError(
                f"Unexpected token reply: {shape}", raw=reply
            )
        return reply[0]

    def invalidate_auth_token(self, token: str) -> Any:
        """Invalidate (revoke) an auth token (``auth/w/token/del``). Node:
        ``invalidateAuthToken``.

        Returns the reply as received: Bitfinex documents no shape for it.

        Raises:
            RequestParameterError: ``token`` is empty; nothing is sent.
            RefusedWriteError: Bitfinex answered with an ERROR/FAILURE
                notification (per ``refused_writes``).
        """
        if not token:
            raise RequestParameterError("token param is required")
        return self._write("auth/w/token/del", body={"token": token})


def _lnx_invoice_payment(row: dict[str, Any]) -> LightningInvoicePayment:
    """One documented invoice/payment object; unknown keys are ignored and
    a missing key reads as None."""
    values: dict[str, Any] = {
        field.name: row.get(field.name)
        for field in dataclasses.fields(LightningInvoicePayment)
    }
    return LightningInvoicePayment(**values)
