from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from inspect import get_annotations
from typing import Any, Generic, TypeVar, cast

T = TypeVar("T", bound="_Type")

# Field names that represent monetary/financial values.
# When decimal_mode is enabled, these are converted from float to Decimal.
MONETARY_FIELDS: frozenset[str] = frozenset(
    {
        "amount",
        "amount_orig",
        "ask",
        "ask_size",
        "available_balance",
        "balance",
        "base_price",
        "bid",
        "bid_size",
        "buy",
        "collateral",
        "collateral_min",
        "current_pos",
        "daily_change",
        "daily_change_relative",
        "deriv_price",
        "exec_amount",
        "exec_price",
        "fee",
        "fees",
        "frr",
        "frr_amount_available",
        "funding",
        "funding_amount",
        "funding_amount_used",
        "funding_avail",
        "funding_below_threshold",
        "funding_required",
        "funding_required_currency",
        "funding_value",
        "funding_value_currency",
        "gross_balance",
        "high",
        "insurance_fund_balance",
        "last_price",
        "leverage",
        "low",
        "margin_balance",
        "margin_funding",
        "margin_net",
        "margin_min",
        "mark_price",
        "max_pos",
        "min_collateral",
        "max_collateral",
        "next_funding_accrued",
        "next_funding_step",
        "open_interest",
        "order_price",
        "pl",
        "pl_perc",
        "price",
        "price_avg",
        "price_liq",
        "price_trailing",
        "price_aux_limit",
        "rate",
        "rate_avg",
        "sell",
        "spot_price",
        "tradable_balance",
        "tradable_balance_base_currency",
        "tradable_balance_base_total",
        "tradable_balance_quote_currency",
        "tradable_balance_quote_total",
        "unsettled_interest",
        "user_pl",
        "user_swaps",
        "value",
        "volume",
        "withdrawal_fee",
        "yield_lend",
        "yield_loan",
        "aum",
        "aum_net",
        "bank_fees",
        "maker_fee",
        "deriv_rebate",
        "taker_fee_to_crypto",
        "taker_fee_to_stable",
        "taker_fee_to_fiat",
        "deriv_taker_fee",
        "fees_trading_total_30d",
        "funding_earnings_total_30d",
        "leo_amount_avg",
        "current_funding",
        "base_currency_balance",
        "clamp_min",
        "clamp_max",
        # WeightedAverages (auth/r/trades/calc)
        "sum_buying_spent",
        "sum_buying_amount",
        "sum_selling_spent",
        "sum_selling_amount",
        "buying_weighted_price",
        "selling_weighted_price",
        # Candle OHLC (high/low above) and Liquidation (base_price above):
        # left out, these stayed float beside Decimal siblings in decimal
        # mode, so `close - low` raised TypeError (G53).
        "open",
        "close",
        "liquidation_price",
    }
)

# Process-wide fallback, used only when a serializer runs outside any client
# scope (direct serializer use, a bare RestPublicEndpoints). A Client never
# writes it: each one scopes its own mode through `decimal_mode_scope`, so a
# second Client() can no longer flip the first one's decoding.
_decimal_mode: bool = False

_scoped_decimal_mode: ContextVar[bool | None] = ContextVar(
    "bfxapi_decimal_mode", default=None
)


def set_decimal_mode(enabled: bool) -> None:
    """Set the process-wide default for parsing outside a client scope.

    A ``Client(decimal_mode=...)`` does not read or change this default:
    its REST and WebSocket parsing always runs under its own mode.
    """
    global _decimal_mode
    _decimal_mode = enabled


@contextmanager
def decimal_mode_scope(enabled: bool | None) -> Iterator[None]:
    """Run the block with Decimal conversion on or off for this context only.

    Context-local (contextvars), so threads and asyncio tasks of different
    clients never see each other's mode. ``None`` leaves the mode in force.
    """
    if enabled is None:
        yield
        return
    token = _scoped_decimal_mode.set(enabled)
    try:
        yield
    finally:
        _scoped_decimal_mode.reset(token)


def decimal_mode_enabled() -> bool:
    """The mode in force here: the innermost scope, else the default."""
    scoped = _scoped_decimal_mode.get()
    return _decimal_mode if scoped is None else scoped


def compose(
    *decorators: Callable[[type[Any]], type[Any]],
) -> Callable[[type[Any]], type[Any]]:
    def wrapper(function: type[Any]) -> type[Any]:
        for decorator in reversed(decorators):
            function = decorator(function)
        return function

    return wrapper


def partial(cls: type[Any]) -> type[Any]:
    def __init__(self: Any, **kwargs: Any) -> None:
        # Python 3.14 (PEP 649) no longer exposes __annotations__ on an
        # instance; read the decorated class's own annotations instead.
        for annotation in get_annotations(cls).keys():
            if annotation not in kwargs:
                self.__setattr__(annotation, None)
            else:
                self.__setattr__(annotation, kwargs[annotation])

            kwargs.pop(annotation, None)

        if len(kwargs) != 0:
            raise TypeError(
                f"{cls.__name__}.__init__() got an unexpected keyword argument "
                f"'{list(kwargs.keys())[0]}'"
            )

    cls.__init__ = __init__

    return cls


class _Type:
    """
    Base class for any dataclass serializable by the _Serializer generic class.
    """


class _Serializer(Generic[T]):
    def __init__(
        self,
        name: str,
        klass: type[_Type],
        labels: list[str],
        *,
        flat: bool = False,
        optional_tail: int = 0,
        raw_fields: Iterable[str] = (),
    ) -> None:
        self.name, self.klass, self.__labels, self.__flat = (
            name,
            klass,
            labels,
            flat,
        )

        self.__optional_tail = optional_tail

        # Whether nested lists are spliced in before labelling: a shape
        # check must then count fields after flattening, not top-level ones.
        self.flat = flat

        # The fewest fields a payload may carry and still parse: every label
        # but the optional tail (a flat serializer counts after flattening).
        self.required_length = len(labels) - optional_tail

        # Labels that share a MONETARY_FIELDS name but are not money in this
        # payload (e.g. a user setting's "value"): kept as received.
        if isinstance(raw_fields, str):
            raise TypeError(
                f"{name} -> raw_fields must be an iterable of labels, "
                f"not a string ({raw_fields!r})."
            )

        self.__raw_fields = frozenset(raw_fields)

        unknown = self.__raw_fields - set(labels)
        if unknown:
            raise ValueError(
                f"{name} -> raw_fields names unknown labels: {sorted(unknown)}"
            )

    def _serialize(self, *args: Any) -> Iterable[tuple[str, Any]]:
        if self.__flat:
            args = tuple(_Serializer.__flatten(list(args)))

        # Trailing optional labels model fields Bitfinex appended to an
        # existing payload (e.g. FIRST_TRADE): a peer still sending the
        # older, shorter array is valid and yields None for the tail.
        required = len(self.__labels) - self.__optional_tail

        if required > len(args):
            raise AssertionError(
                f"{self.name} -> <labels> and <*args> "
                "arguments should contain the same amount of elements."
            )

        decimal = decimal_mode_enabled()

        for index, label in enumerate(self.__labels):
            if label != "_PLACEHOLDER":
                value = args[index] if index < len(args) else None
                # bool is an int subclass: Decimal(str(True)) would raise.
                if (
                    decimal
                    and label in MONETARY_FIELDS
                    and label not in self.__raw_fields
                    and isinstance(value, (int, float))
                    and not isinstance(value, bool)
                ):
                    value = Decimal(str(value))
                yield label, value

    def parse(self, *values: Any) -> T:
        return cast(T, self.klass(**dict(self._serialize(*values))))

    def get_labels(self) -> list[str]:
        return [label for label in self.__labels if label != "_PLACEHOLDER"]

    @classmethod
    def __flatten(cls, array: list[Any]) -> list[Any]:
        if len(array) == 0:
            return array

        if isinstance(array[0], list):
            return cls.__flatten(array[0]) + cls.__flatten(array[1:])

        return array[:1] + cls.__flatten(array[1:])


class _RecursiveSerializer(_Serializer[T], Generic[T]):
    def __init__(
        self,
        name: str,
        klass: type[_Type],
        labels: list[str],
        *,
        serializers: dict[str, _Serializer[Any]],
        flat: bool = False,
        optional_tail: int = 0,
        raw_fields: Iterable[str] = (),
    ) -> None:
        super().__init__(
            name,
            klass,
            labels,
            flat=flat,
            optional_tail=optional_tail,
            raw_fields=raw_fields,
        )

        self.serializers = serializers

    def parse(self, *values: Any) -> T:
        serialization = dict(self._serialize(*values))

        for key in serialization:
            if (
                key in self.serializers.keys()
                and serialization[key] is not None
            ):
                serialization[key] = self.serializers[key].parse(
                    *serialization[key]
                )

        return cast(T, self.klass(**serialization))


def generate_labeler_serializer(
    name: str,
    klass: type[T],
    labels: list[str],
    *,
    flat: bool = False,
    optional_tail: int = 0,
    raw_fields: Iterable[str] = (),
) -> _Serializer[T]:
    return _Serializer[T](
        name,
        klass,
        labels,
        flat=flat,
        optional_tail=optional_tail,
        raw_fields=raw_fields,
    )


def generate_recursive_serializer(
    name: str,
    klass: type[T],
    labels: list[str],
    *,
    serializers: dict[str, _Serializer[Any]],
    flat: bool = False,
    optional_tail: int = 0,
    raw_fields: Iterable[str] = (),
) -> _RecursiveSerializer[T]:
    return _RecursiveSerializer[T](
        name,
        klass,
        labels,
        serializers=serializers,
        flat=flat,
        optional_tail=optional_tail,
        raw_fields=raw_fields,
    )
