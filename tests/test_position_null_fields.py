"""G44: a position's PL, PL_PERC, PRICE_LIQ and LEVERAGE may be ``null``.

Bitfinex sends them ``null`` while it has not recalculated them, typically on
the update right after a fill (ws-auth-positions: PRICE_LIQ is "'null' if the
value is not updated yet"). They must reach the caller as None in every
decoding mode: never 0 (a consumer that read null as 0 erased its P/L and
raised false risk breaches), never NaN, never a crash.
"""

import json
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
import requests
from pyee import EventEmitter

from bfxapi import Client
from bfxapi._utils.financial_json import FinancialTokenDecimal
from bfxapi.types import Position, serializers
from bfxapi.websocket._handlers.auth_events_handler import AuthEventsHandler

_NULLABLE = ("pl", "pl_perc", "price_liq", "leverage")

# A position right after a fill: the four recalculated fields are null.
_ROW = (
    '["tBTCUSD","ACTIVE",0.5,30000.5,0,0,null,null,null,null,null,142,'
    '1720000000000,1720000000001,null,0,null,10.5,1.25,{"reason":"TRADE"}]'
)

# The same position once recalculated.
_CALCULATED = (
    '["tBTCUSD","ACTIVE",0.5,30000.5,0,0,12.25,0.08,15000.5,2.5,null,142,'
    '1720000000000,1720000000002,null,0,null,10.5,1.25,{"reason":"TRADE"}]'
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


def _assert_nulls_kept(position: Position) -> None:
    assert isinstance(position, Position)
    for field in _NULLABLE:
        assert getattr(position, field) is None, field
    # The fields around them still decode.
    assert position.position_id == 142
    assert position.collateral is not None
    assert position.meta == {"reason": "TRADE"}


def _ws_positions(client: Client, abbreviation: str, body: str) -> list[Any]:
    options = client.wss._BfxWebSocketClient__decode_options
    frame = json.loads(f'[0,"{abbreviation}",{body}]', **options)
    observed: list[Any] = []
    emitter = EventEmitter()
    for event in (
        "position_snapshot",
        "position_update",
        "position_new",
        "position_close",
    ):
        emitter.on(event, observed.append)
    AuthEventsHandler(
        emitter, decimal_mode=client.wss._BfxWebSocketClient__decimal_mode
    ).handle(frame[1], frame[2])
    return observed


@pytest.mark.parametrize("mode", list(_MODES))
def test_rest_positions_keep_null_as_none(mode):
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(f"[{_ROW}]")):
        positions = client.rest.auth.get_positions()
    assert len(positions) == 1
    _assert_nulls_kept(positions[0])


@pytest.mark.parametrize("abbreviation", ["pn", "pu", "pc"])
@pytest.mark.parametrize("mode", list(_MODES))
def test_ws_position_event_keeps_null_as_none(mode, abbreviation):
    client = Client(**_MODES[mode])
    observed = _ws_positions(client, abbreviation, _ROW)
    assert len(observed) == 1
    _assert_nulls_kept(observed[0])


@pytest.mark.parametrize("mode", list(_MODES))
def test_ws_position_snapshot_keeps_null_as_none(mode):
    client = Client(**_MODES[mode])
    observed = _ws_positions(client, "ps", f"[{_ROW},{_CALCULATED}]")
    assert len(observed) == 1
    pending, calculated = observed[0]
    _assert_nulls_kept(pending)
    # A recalculated row in the same snapshot keeps its values.
    for field in _NULLABLE:
        assert getattr(calculated, field) is not None, field


@pytest.mark.parametrize(
    ("mode", "kind"),
    [
        ("float", float),
        ("decimal", Decimal),
        ("lossless", FinancialTokenDecimal),
    ],
)
def test_recalculated_values_still_decode_in_each_mode(mode, kind):
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(f"[{_CALCULATED}]")):
        (position,) = client.rest.auth.get_positions()
    assert isinstance(position.pl, kind)
    assert position.pl == Decimal("12.25")
    assert position.price_liq == Decimal("15000.5")
    assert position.leverage == Decimal("2.5")


def test_direct_parse_never_turns_null_into_zero_or_nan():
    position = serializers.Position.parse(*json.loads(_ROW))
    for field in _NULLABLE:
        value = getattr(position, field)
        assert value is None, field
        assert value != 0
