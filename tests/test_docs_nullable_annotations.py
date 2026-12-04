"""G54, G55, G58: Order, funding, Wallet and Movement fields are optional
where the Bitfinex docs examples send ``null``.

Each row below is a docs.bitfinex.com example, verbatim apart from JSON
quoting (some pages use single quotes) and the dropped ``//`` comments.
The parser already passed ``null`` through as None; these tests pin that
through the real serializers, in every decoding mode, and pin the
annotations so a revert cannot go unnoticed.
"""

import json
from decimal import Decimal
from typing import Any, get_type_hints
from unittest.mock import patch

import pytest
import requests
from pyee import EventEmitter

from bfxapi import Client
from bfxapi.types import (
    FundingCredit,
    FundingLoan,
    FundingOffer,
    Movement,
    Order,
    Wallet,
)
from bfxapi.websocket._handlers.auth_events_handler import AuthEventsHandler

# rest-auth-retrieve-orders: GID [1], TYPE_PREV [9], MTS_TIF [10],
# PLACED_ID [25] and META [31] are null.
_ORDER = (
    '[33950998275,null,1573476747887,"tETHUSD",1573476748000,1573476748000,'
    '-0.5,-0.5,"LIMIT",null,null,null,0,"ACTIVE",null,null,220,0,0,0,'
    'null,null,null,0,0,null,null,null,"BFX",null,null,null]'
)

# rest-auth-funding-offers-hist: TYPE [6], FLAGS [9], RENEW [19] are null.
_OFFER_HIST = (
    '[653170899,"fUSD",1574072620000,1574072620000,0,-57.9,null,null,null,'
    'null,"EXECUTED at 0.0368% (57.9)",null,null,null,0.000369,2,0,0,null,'
    "null,null]"
)

# rest-auth-funding-offers: HIDDEN [17] is null.
_OFFER = (
    '[652606505,"fETH",1574000611000,1574000611000,0.29797676,0.29797676,'
    '"LIMIT",null,null,0,"ACTIVE",null,null,null,0.0002,2,0,null,null,0,'
    "null]"
)

# rest-auth-funding-loans-hist: FLAGS [6], RATE_TYPE [8], NOTIFY [15].
_LOAN_HIST = (
    '[3027653,"fUST",-1,1702649922000,1702649922000,402.10731456,null,'
    '"CLOSED",null,null,null,0,2,1702649922000,1702649958000,null,0,null,0,'
    "null,0]"
)

# rest-auth-funding-loans: FLAGS [6] and HIDDEN [16] are null.
_LOAN = (
    '[2995368,"fUST",0,1574077517000,1574077517000,100,null,"ACTIVE",'
    '"FIXED",null,null,0.0024,2,1574077517000,1574077517000,0,null,null,0,'
    "null,0]"
)

# rest-auth-funding-credits-hist: FLAGS [6] and NOTIFY [15] are null.
_CREDIT_HIST = (
    '[171988300,"fUSD",1,1574230085000,1574402835000,50.70511182,null,'
    '"CLOSED (expired)","FIXED",null,null,0.00024799,2,1574230085000,'
    '1574403364000,null,0,null,0,null,0,"tEOSUSD"]'
)

# rest-auth-funding-credits: FLAGS [6] and HIDDEN [16] are null.
_CREDIT = (
    '[26222883,"fUST",1,1574013661000,1574079687000,350,null,"ACTIVE",'
    '"FIXED",null,null,0.0024,2,1574013661000,1574078487000,0,null,null,0,'
    'null,0,"tBTCUST"]'
)

# ws-auth-wallets `ws` example: BALANCE_AVAILABLE [4], DESCRIPTION [5] and
# META [6] are null.
_WALLET_WS = '["exchange","SAN",19.76,0,null,null,null]'

# rest-auth-movements deposit example: WITHDRAW_TRANSACTION_NOTE [21].
_MOVEMENT = (
    '[13105603,"ETH","ETHEREUM",null,null,1569348774000,1569348774000,null,'
    'null,"COMPLETED",null,null,"0.26300954","-0.00135",null,null,'
    '"DESTINATION_ADDRESS",null,null,null,"TRANSACTION_ID",null]'
)

_MODES: dict[str, dict[str, Any]] = {
    "float": {},
    "decimal": {"decimal_mode": True},
    "lossless": {"lossless_financial_decode": True},
}


def _response(body: str) -> requests.Response:
    result = requests.Response()
    result.status_code = 200
    result._content = body.encode()
    result.encoding = "utf-8"
    return result


def _rest(mode: str, row: str, call: str) -> Any:
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(f"[{row}]")):
        (item,) = getattr(client.rest.auth, call)()
    return item


@pytest.mark.parametrize("mode", list(_MODES))
def test_order_row_keeps_nulls(mode):
    order = _rest(mode, _ORDER, "get_orders")
    assert isinstance(order, Order)
    assert order.gid is None
    assert order.type_prev is None
    assert order.mts_tif is None
    assert order.placed_id is None
    assert order.meta is None
    assert order.id == 33950998275
    assert order.routing == "BFX"


@pytest.mark.parametrize("mode", list(_MODES))
def test_funding_offer_rows_keep_nulls(mode):
    hist = _rest(mode, _OFFER_HIST, "get_funding_offers_history")
    assert isinstance(hist, FundingOffer)
    assert hist.offer_type is None
    assert hist.flags is None
    assert hist.renew is None
    assert hist.hidden == 0

    active = _rest(mode, _OFFER, "get_funding_offers")
    assert isinstance(active, FundingOffer)
    assert active.hidden is None
    assert active.offer_type == "LIMIT"
    assert active.renew == 0


@pytest.mark.parametrize("mode", list(_MODES))
def test_funding_loan_rows_keep_nulls(mode):
    hist = _rest(mode, _LOAN_HIST, "get_funding_loans_history")
    assert isinstance(hist, FundingLoan)
    assert hist.flags is None
    assert hist.rate_type is None
    assert hist.notify is None
    assert hist.hidden == 0

    active = _rest(mode, _LOAN, "get_funding_loans")
    assert isinstance(active, FundingLoan)
    assert active.flags is None
    assert active.hidden is None
    assert active.rate_type == "FIXED"


@pytest.mark.parametrize("mode", list(_MODES))
def test_funding_credit_rows_keep_nulls(mode):
    hist = _rest(mode, _CREDIT_HIST, "get_funding_credits_history")
    assert isinstance(hist, FundingCredit)
    assert hist.flags is None
    assert hist.notify is None
    assert hist.position_pair == "tEOSUSD"

    active = _rest(mode, _CREDIT, "get_funding_credits")
    assert isinstance(active, FundingCredit)
    assert active.flags is None
    assert active.hidden is None


@pytest.mark.parametrize("mode", list(_MODES))
def test_ws_wallet_snapshot_row_keeps_nulls(mode):
    client = Client(**_MODES[mode])
    options = client.wss._BfxWebSocketClient__decode_options
    frame = json.loads(f'[0,"ws",[{_WALLET_WS}]]', **options)
    observed: list[Any] = []
    emitter = EventEmitter()
    emitter.on("wallet_snapshot", observed.append)
    AuthEventsHandler(
        emitter, decimal_mode=client.wss._BfxWebSocketClient__decimal_mode
    ).handle(frame[1], frame[2])

    (wallet,) = observed[0]
    assert isinstance(wallet, Wallet)
    assert wallet.available_balance is None
    assert wallet.last_change is None
    assert wallet.trade_details is None
    assert Decimal(str(wallet.balance)) == Decimal("19.76")


@pytest.mark.parametrize("mode", list(_MODES))
def test_movement_deposit_row_has_no_withdraw_note(mode):
    movement = _rest(mode, _MOVEMENT, "get_movements")
    assert isinstance(movement, Movement)
    assert movement.withdraw_transaction_note is None
    assert movement.transaction_id == "TRANSACTION_ID"


# The annotations are the change: nothing in the parser reads them, so pin
# them directly.
@pytest.mark.parametrize(
    ("klass", "field", "annotation"),
    [
        (Order, "gid", int | None),
        (Order, "type_prev", str | None),
        (Order, "mts_tif", int | None),
        (Order, "placed_id", int | None),
        (Order, "meta", dict[str, Any] | None),
        (Order, "flags", int),
        (Order, "hidden", int),
        (FundingOffer, "offer_type", str | None),
        (FundingOffer, "flags", int | None),
        (FundingOffer, "hidden", int | None),
        (FundingOffer, "renew", int | None),
        (FundingOffer, "notify", int),
        (FundingLoan, "flags", int | None),
        (FundingLoan, "rate_type", str | None),
        (FundingLoan, "notify", int | None),
        (FundingLoan, "hidden", int | None),
        (FundingLoan, "renew", int),
        (FundingCredit, "flags", int | None),
        (FundingCredit, "notify", int | None),
        (FundingCredit, "hidden", int | None),
        (FundingCredit, "rate_type", str),
        (FundingCredit, "renew", int),
        (Wallet, "available_balance", float | None),
        (Wallet, "last_change", str | None),
        (Wallet, "trade_details", dict[str, Any] | None),
        (Wallet, "balance", float),
        (Movement, "withdraw_transaction_note", str | None),
        (Movement, "amount", float),
        (Movement, "fees", float),
        (Movement, "id", str),
    ],
)
def test_annotation_matches_the_docs(klass, field, annotation):
    assert get_type_hints(klass)[field] == annotation
