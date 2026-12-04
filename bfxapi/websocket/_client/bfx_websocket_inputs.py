import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any, Literal, cast, overload

from bfxapi._utils.funding_offer import check_funding_offer
from bfxapi._utils.order_multi import OrderMultiOp, order_multi_ops
from bfxapi.rest.exceptions import FundingOfferParameterError
from bfxapi.types.dataclasses import FundingOffer, Order
from bfxapi.types.notification import Notification

from .write_confirmations import (
    DEFAULT_CONFIRM_TIMEOUT,
    FUNDING_OFFER_DECIMALS,
    Expectation,
    cid_dates_around,
    match_funding_offer_new,
    match_id,
    match_order_cid,
    match_order_new,
)

_Handler = Callable[[str, Any], Awaitable[None]]

_Confirm = Callable[
    [str, Any, Expectation, float], Awaitable[Notification[Any]]
]

# "Websocket server allows up to 30 calculations per batch"
# (ws-auth-input-calc).
CALC_MAX_REQUESTS = 30

_CID_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_last_cid = 0


def _now() -> float:
    """Wall-clock seconds; a seam so tests can stand at 00:00 UTC."""
    return time.time()


def _new_cid() -> int:
    """A cid for a confirmed order sent without one: the epoch milliseconds,
    bumped past the last one this process handed out so two orders in the
    same millisecond never share it."""
    global _last_cid
    _last_cid = max(_last_cid + 1, int(_now() * 1000))
    return _last_cid


class BfxWebSocketInputs:
    """The authenticated inputs (orders, funding offers, calc).

    Every input returns once its frame is sent, as before, and Bitfinex
    answers it later with an ``n`` notification (``on-req``,
    ``ou-req``...). ``submit_order``, ``update_order``, ``cancel_order``,
    ``submit_funding_offer`` and ``cancel_funding_offer`` also take
    ``confirm=True``: the call then waits for that notification and
    returns it (a `Notification`) on SUCCESS, raises
    `WebSocketRefusedWriteError` when Bitfinex refuses, and raises
    `WriteOutcomeUnknownError` when ``confirm_timeout`` seconds pass, or
    the socket closes, with no answer. A confirmed write is never resent.
    How each answer is matched: `bfxapi.websocket._client.
    write_confirmations`.
    """

    def __init__(
        self,
        handle_websocket_input: _Handler,
        confirm_websocket_input: _Confirm | None = None,
    ) -> None:
        self.__handle_websocket_input = handle_websocket_input
        self.__confirm_websocket_input = confirm_websocket_input

    async def __send(
        self,
        event: str,
        data: Any,
        expectation: Expectation | None,
        timeout: float,
    ) -> Notification[Any] | None:
        if expectation is None:
            await self.__handle_websocket_input(event, data)
            return None
        if self.__confirm_websocket_input is None:
            raise RuntimeError(
                "confirm=True needs a client that matches notifications"
            )
        return await self.__confirm_websocket_input(
            event, data, expectation, timeout
        )

    @overload
    async def submit_order(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        price: str | float | Decimal,
        *,
        lev: int | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_oco_stop: str | float | Decimal | None = ...,
        gid: int | None = ...,
        cid: int | None = ...,
        flags: int | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: Literal[False] = ...,
        confirm_timeout: float = ...,
    ) -> None: ...

    @overload
    async def submit_order(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        price: str | float | Decimal,
        *,
        lev: int | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_oco_stop: str | float | Decimal | None = ...,
        gid: int | None = ...,
        cid: int | None = ...,
        flags: int | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: Literal[True],
        confirm_timeout: float = ...,
    ) -> Notification[Order]: ...

    @overload
    async def submit_order(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        price: str | float | Decimal,
        *,
        lev: int | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_oco_stop: str | float | Decimal | None = ...,
        gid: int | None = ...,
        cid: int | None = ...,
        flags: int | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: bool = ...,
        confirm_timeout: float = ...,
    ) -> Notification[Order] | None: ...

    async def submit_order(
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
        confirm: bool = False,
        confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    ) -> Notification[Order] | None:
        """Send an ``on`` input (ws-auth-input-order-new).

        With ``confirm=True``, waits for the ``on-req`` notification whose
        order carries this ``cid`` (and, when present, this ``symbol``,
        this ``amount`` at 8 decimals and an MTS_CREATE on one of the
        cid's UTC dates). Without a ``cid`` one is generated (epoch
        milliseconds, unique in this process) and sent; it is on the
        returned order and on a `WriteOutcomeUnknownError`, whose
        ``cid_dates`` lists every UTC date to reconcile it on (two when
        the send is within 300 s of 00:00 UTC).
        """
        expectation: Expectation | None = None
        if confirm:
            if cid is None:
                cid = _new_cid()
            sent_at = _now()
            cid_dates = cid_dates_around(sent_at)
            expectation = Expectation(
                event="on",
                notification_type="on-req",
                matcher=match_order_new(
                    cid, sent_at, symbol=symbol, amount=amount
                ),
                cid=cid,
                cid_date=cid_dates[0],
                cid_dates=cid_dates,
            )
        result = await self.__send(
            "on",
            {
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
            },
            expectation,
            confirm_timeout,
        )
        return cast(Notification[Order] | None, result)

    @overload
    async def update_order(
        self,
        id: int,
        *,
        amount: str | float | Decimal | None = ...,
        price: str | float | Decimal | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        gid: int | None = ...,
        flags: int | None = ...,
        lev: int | None = ...,
        delta: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: Literal[False] = ...,
        confirm_timeout: float = ...,
    ) -> None: ...

    @overload
    async def update_order(
        self,
        id: int,
        *,
        amount: str | float | Decimal | None = ...,
        price: str | float | Decimal | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        gid: int | None = ...,
        flags: int | None = ...,
        lev: int | None = ...,
        delta: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: Literal[True],
        confirm_timeout: float = ...,
    ) -> Notification[Order]: ...

    @overload
    async def update_order(
        self,
        id: int,
        *,
        amount: str | float | Decimal | None = ...,
        price: str | float | Decimal | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        gid: int | None = ...,
        flags: int | None = ...,
        lev: int | None = ...,
        delta: str | float | Decimal | None = ...,
        price_aux_limit: str | float | Decimal | None = ...,
        price_trailing: str | float | Decimal | None = ...,
        tif: str | None = ...,
        meta: dict[str, Any] | None = ...,
        confirm: bool = ...,
        confirm_timeout: float = ...,
    ) -> Notification[Order] | None: ...

    async def update_order(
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
        confirm: bool = False,
        confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    ) -> Notification[Order] | None:
        """Send an ``ou`` input (ws-auth-input-order-update).

        ``meta`` is the order metadata object, as on ``submit_order``
        (e.g. ``{"make_visible": 1}`` or ``{"protect_selfmatch": 1}``);
        left out of the input when None.

        With ``confirm=True``, waits for the ``ou-req`` notification of
        order ``id``.
        """
        expectation = (
            Expectation(
                event="ou",
                notification_type="ou-req",
                matcher=match_id(id),
                id=id,
            )
            if confirm
            else None
        )
        result = await self.__send(
            "ou",
            {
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
            },
            expectation,
            confirm_timeout,
        )
        return cast(Notification[Order] | None, result)

    @overload
    async def cancel_order(
        self,
        *,
        id: int | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        confirm: Literal[False] = ...,
        confirm_timeout: float = ...,
    ) -> None: ...

    @overload
    async def cancel_order(
        self,
        *,
        id: int | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        confirm: Literal[True],
        confirm_timeout: float = ...,
    ) -> Notification[Order]: ...

    @overload
    async def cancel_order(
        self,
        *,
        id: int | None = ...,
        cid: int | None = ...,
        cid_date: str | None = ...,
        confirm: bool = ...,
        confirm_timeout: float = ...,
    ) -> Notification[Order] | None: ...

    async def cancel_order(
        self,
        *,
        id: int | None = None,
        cid: int | None = None,
        cid_date: str | None = None,
        confirm: bool = False,
        confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    ) -> Notification[Order] | None:
        """Send an ``oc`` input (ws-auth-input-order-cancel).

        With ``confirm=True``, waits for the ``oc-req`` notification of
        order ``id``, or, without an ``id``, of the order with ``cid``
        created on ``cid_date`` (``YYYY-MM-DD``, UTC). Raises ValueError
        and sends nothing when ``confirm=True`` names neither.
        """
        expectation: Expectation | None = None
        if confirm:
            if id is not None:
                expectation = Expectation(
                    event="oc",
                    notification_type="oc-req",
                    matcher=match_id(id),
                    id=id,
                )
            elif (
                cid is not None
                and cid_date is not None
                and _CID_DATE.match(cid_date)
            ):
                expectation = Expectation(
                    event="oc",
                    notification_type="oc-req",
                    matcher=match_order_cid(cid, cid_date),
                    cid=cid,
                    cid_date=cid_date,
                    cid_dates=(cid_date,),
                )
            else:
                raise ValueError(
                    "cancel_order(confirm=True) needs an id, or a cid and "
                    "its cid_date (YYYY-MM-DD) to match the answer by"
                )
        result = await self.__send(
            "oc",
            {"id": id, "cid": cid, "cid_date": cid_date},
            expectation,
            confirm_timeout,
        )
        return cast(Notification[Order] | None, result)

    async def cancel_order_multi(
        self,
        *,
        id: list[int] | None = None,
        cid: list[tuple[int, str]] | None = None,
        gid: list[int] | None = None,
        all: bool | None = None,
    ) -> None:
        """Send an ``oc_multi`` input. Not confirmable: Bitfinex answers it
        with one notification per cancelled order, none naming the batch.
        """
        await self.__handle_websocket_input(
            "oc_multi", {"id": id, "cid": cid, "gid": gid, "all": all}
        )

    async def submit_order_multi(
        self, ops: Sequence[tuple[OrderMultiOp, Mapping[str, Any]]]
    ) -> None:
        """Send 1 to 75 order operations as one ``ox_multi`` input.

        Each op is ``(name, params)``, as in REST ``submit_order_multi``:
        ``"on"`` submits (the `submit_order` fields), ``"oc"`` cancels
        (``id``, or ``cid`` and ``cid_date``), ``"oc_multi"`` cancels many
        (``id``/``cid``/``gid`` lists or ``all``) and ``"ou"`` updates (the
        `update_order` fields). A ``None`` param is dropped, as in the other
        inputs.

        Raises ValueError and sends nothing when the batch is empty or over
        75 ops, an op is unknown or its params are not a mapping. Returning
        means the frame was sent, not that any op was applied: Bitfinex
        confirms or refuses each op through its own ``n`` notification and
        order events. Not confirmable (no ``confirm=``).
        """
        await self.__handle_websocket_input(
            "ox_multi", order_multi_ops("submit_order_multi", ops)
        )

    @overload
    async def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = ...,
        confirm: Literal[False] = ...,
        confirm_timeout: float = ...,
    ) -> None: ...

    @overload
    async def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = ...,
        confirm: Literal[True],
        confirm_timeout: float = ...,
    ) -> Notification[FundingOffer]: ...

    @overload
    async def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = ...,
        confirm: bool = ...,
        confirm_timeout: float = ...,
    ) -> Notification[FundingOffer] | None: ...

    async def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = None,
        confirm: bool = False,
        confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    ) -> Notification[FundingOffer] | None:
        """Send a ``fon`` input (ws-auth-input-offer-new).

        Raises FundingOfferParameterError (a RequestParameterError and a
        ValueError) and sends nothing when ``period`` is not an integer from
        2 to 120, ``amount`` is zero or not a number, a ``LIMIT`` offer's
        ``rate`` is not above 0, or ``flags`` holds anything but the
        documented offer flags (Hidden, 64); and NonFiniteNumberError when
        ``amount`` or ``rate`` is NaN or infinite. An amount with more than
        8 decimals is sent as given: Bitfinex rounds it to the 8th decimal
        server-side. See `bfxapi._utils.funding_offer`. Returning means the
        frame was sent: Bitfinex confirms or refuses the offer in a
        ``fon-req`` notification.

        With ``confirm=True``, waits for that ``fon-req``. It carries no
        client id, so it is matched on the offer it echoes: symbol, type,
        period, amount at 8 decimals and, for a non-FRRDELTA offer, the
        rate at 8 decimals (or, failing every such match, at 5 significant
        digits when exactly one pending offer matches that way). ``flags``
        is not compared. Two identical offers in flight settle oldest
        first. A non-FRRDELTA rate with more than 8 decimals raises
        FundingOfferParameterError and sends nothing, since its answer
        could not be told from a neighbouring rate's.
        """
        check_funding_offer(
            "submit_funding_offer",
            type=type,
            amount=amount,
            rate=rate,
            period=period,
            flags=flags,
        )
        expectation: Expectation | None = None
        if confirm:
            # Normalized: trailing zeros (0.000100000000) add no precision.
            exponent = Decimal(str(rate)).normalize().as_tuple().exponent
            if (
                not type.startswith("FRRDELTA")
                and isinstance(exponent, int)
                and -exponent > FUNDING_OFFER_DECIMALS
            ):
                raise FundingOfferParameterError(
                    "submit_funding_offer(confirm=True): rate must have at "
                    f"most {FUNDING_OFFER_DECIMALS} decimal places (the "
                    f"answer is matched at that precision), got {rate!r}",
                    field="rate",
                    value=rate,
                )
            expectation = Expectation(
                event="fon",
                notification_type="fon-req",
                matcher=match_funding_offer_new(
                    type, symbol, amount, rate, period
                ),
            )
        result = await self.__send(
            "fon",
            {
                "type": type,
                "symbol": symbol,
                "amount": amount,
                "rate": rate,
                "period": period,
                "flags": flags,
            },
            expectation,
            confirm_timeout,
        )
        return cast(Notification[FundingOffer] | None, result)

    @overload
    async def cancel_funding_offer(
        self,
        id: int,
        *,
        confirm: Literal[False] = ...,
        confirm_timeout: float = ...,
    ) -> None: ...

    @overload
    async def cancel_funding_offer(
        self,
        id: int,
        *,
        confirm: Literal[True],
        confirm_timeout: float = ...,
    ) -> Notification[FundingOffer]: ...

    @overload
    async def cancel_funding_offer(
        self,
        id: int,
        *,
        confirm: bool = ...,
        confirm_timeout: float = ...,
    ) -> Notification[FundingOffer] | None: ...

    async def cancel_funding_offer(
        self,
        id: int,
        *,
        confirm: bool = False,
        confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    ) -> Notification[FundingOffer] | None:
        """Send a ``foc`` input (ws-auth-input-offer-cancel).

        With ``confirm=True``, waits for the ``foc-req`` notification of
        offer ``id``.
        """
        expectation = (
            Expectation(
                event="foc",
                notification_type="foc-req",
                matcher=match_id(id),
                id=id,
            )
            if confirm
            else None
        )
        result = await self.__send(
            "foc", {"id": id}, expectation, confirm_timeout
        )
        return cast(Notification[FundingOffer] | None, result)

    async def calc(self, *args: str) -> None:
        """Send one ``calc`` input asking for each request string in ``args``
        (``margin_base``, ``margin_sym_<SYMBOL>``, ``funding_sym_<SYMBOL>``,
        ``position_<SYMBOL>``, ``wallet_<TYPE>_<CURRENCY>``, ``balance``;
        ws-auth-input-calc).

        Raises ValueError and sends nothing when ``args`` holds more than 30
        requests: "Websocket server allows up to 30 calculations per
        batch". Split a larger set across calls.

        Not paced: the doc also says "The Websocket server performs a
        maximum of 8 calculations per second per client", which it states
        as the rate the server works through calculations, naming no
        rejection for going over it; and no input of this client is paced.
        Expect the ``miu``/``fiu``/
        ``pu``/``wu``/``bu`` updates of a large batch, or of batches sent in
        quick succession, to arrive over several seconds.
        """
        if len(args) > CALC_MAX_REQUESTS:
            raise ValueError(
                f"calc takes at most {CALC_MAX_REQUESTS} requests per "
                f"message, got {len(args)}"
            )
        await self.__handle_websocket_input(
            "calc", list(map(lambda arg: [arg], args))
        )
