from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from bfxapi._utils.funding_offer import check_funding_offer
from bfxapi._utils.order_multi import OrderMultiOp, order_multi_ops

_Handler = Callable[[str, Any], Awaitable[None]]

# "Websocket server allows up to 30 calculations per batch"
# (ws-auth-input-calc).
CALC_MAX_REQUESTS = 30


class BfxWebSocketInputs:
    def __init__(self, handle_websocket_input: _Handler) -> None:
        self.__handle_websocket_input = handle_websocket_input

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
    ) -> None:
        await self.__handle_websocket_input(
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
        )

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
    ) -> None:
        await self.__handle_websocket_input(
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
            },
        )

    async def cancel_order(
        self,
        *,
        id: int | None = None,
        cid: int | None = None,
        cid_date: str | None = None,
    ) -> None:
        await self.__handle_websocket_input(
            "oc", {"id": id, "cid": cid, "cid_date": cid_date}
        )

    async def cancel_order_multi(
        self,
        *,
        id: list[int] | None = None,
        cid: list[tuple[int, str]] | None = None,
        gid: list[int] | None = None,
        all: bool | None = None,
    ) -> None:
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
        order events.
        """
        await self.__handle_websocket_input(
            "ox_multi", order_multi_ops("submit_order_multi", ops)
        )

    async def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = None,
    ) -> None:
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
        """
        check_funding_offer(
            "submit_funding_offer",
            type=type,
            amount=amount,
            rate=rate,
            period=period,
            flags=flags,
        )
        await self.__handle_websocket_input(
            "fon",
            {
                "type": type,
                "symbol": symbol,
                "amount": amount,
                "rate": rate,
                "period": period,
                "flags": flags,
            },
        )

    async def cancel_funding_offer(self, id: int) -> None:
        await self.__handle_websocket_input("foc", {"id": id})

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
