"""G51: the position types match the rows the Bitfinex docs show.

The docs' own example rows (docs.bitfinex.com: ws-auth-positions,
rest-auth-positions-audit, rest-auth-position-claim) carry ``null`` at
MTS_CREATE, MTS_UPDATE, TYPE and COLLATERAL_MIN, and the claim sends META
as a JSON string. The parser already passed them through unchanged; these
tests pin that, in every decoding mode, so the annotations stay honest.
"""

import json
from decimal import Decimal
from inspect import get_annotations
from typing import Any
from unittest.mock import patch

import pytest
import requests
from pyee import EventEmitter

from bfxapi import Client
from bfxapi.types import Position, PositionAudit, PositionClaim
from bfxapi.types.notification import Notification
from bfxapi.websocket._handlers.auth_events_handler import AuthEventsHandler

_META = '{"reason":"TRADE","order_id":1,"liq_stage":null}'

# ws-auth-positions `ps` example, verbatim apart from META.
_PS = (
    '["tETHUST","ACTIVE",0.2,153.71,0,0,null,null,null,null,null,142420429,'
    f"null,null,null,0,null,0,null,{_META}]"
)

# rest-auth-positions-audit example.
_AUDIT = (
    '["tETHUSD","ACTIVE",0.9682,182.76,0,0,null,null,null,null,null,142358085,'
    f"1574088504000,1574088504000,null,null,null,0,null,{_META}]"
)

# rest-auth-position-claim example: META is a JSON *string*.
_CLAIM_META = '{"reason": "TRADE", "order_id": 31089337681}'
_CLAIM = (
    '[1568650414540,"pm-req",null,null,["tBTCUSD","ACTIVE",-0.001,10119,0,0,'
    "null,null,null,null,null,142031891,1568650294000,1568650294000,null,0,"
    f'null,0,null,{json.dumps(_CLAIM_META)}],null,"SUCCESS",null]'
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


@pytest.mark.parametrize("mode", list(_MODES))
def test_ws_ps_snapshot_row_keeps_null_timestamps_and_collateral_min(mode):
    client = Client(**_MODES[mode])
    options = client.wss._BfxWebSocketClient__decode_options
    frame = json.loads(f'[0,"ps",[{_PS}]]', **options)
    observed: list[Any] = []
    emitter = EventEmitter()
    emitter.on("position_snapshot", observed.append)
    AuthEventsHandler(
        emitter, decimal_mode=client.wss._BfxWebSocketClient__decimal_mode
    ).handle(frame[1], frame[2])

    (position,) = observed[0]
    assert isinstance(position, Position)
    assert position.mts_create is None
    assert position.mts_update is None
    assert position.collateral_min is None
    assert position.type == 0
    assert position.position_id == 142420429


@pytest.mark.parametrize("mode", list(_MODES))
def test_rest_positions_audit_row_keeps_null_type_and_collateral_min(mode):
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(f"[{_AUDIT}]")):
        (audit,) = client.rest.auth.get_positions_audit()

    assert isinstance(audit, PositionAudit)
    assert audit.type is None
    assert audit.collateral_min is None
    assert audit.collateral == 0
    assert audit.mts_create == 1574088504000


@pytest.mark.parametrize("mode", list(_MODES))
def test_rest_claim_keeps_null_min_collateral_and_string_meta(mode):
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(_CLAIM)):
        notification = client.rest.auth.claim_position(142031891)

    claim = notification.data
    assert isinstance(claim, PositionClaim)
    assert claim.min_collateral is None
    assert claim.collateral == 0
    assert claim.meta == _CLAIM_META
    assert claim.pos_type == 0


@pytest.mark.parametrize("mode", list(_MODES))
def test_rest_claim_collateral_is_a_number_not_a_string(mode):
    client = Client("k", "s", **_MODES[mode])
    # COLLATERAL is the `0` right before MIN_COLLATERAL (null) and META.
    body = _CLAIM.replace(',0,null,"{', ',0.5,null,"{', 1)
    assert body != _CLAIM
    with patch("requests.post", return_value=_response(body)):
        claim = client.rest.auth.claim_position(142031891).data
    assert not isinstance(claim.collateral, str)
    assert isinstance(claim.collateral, (float, Decimal))
    assert claim.collateral == Decimal("0.5")


# The annotations are the change: nothing in the parser reads them, so pin
# them directly or a revert goes unnoticed.
@pytest.mark.parametrize(
    ("klass", "field", "annotation"),
    [
        (Position, "mts_create", int | None),
        (Position, "mts_update", int | None),
        (Position, "collateral_min", float | None),
        (PositionAudit, "type", int | None),
        (PositionAudit, "collateral_min", float | None),
        (PositionClaim, "collateral", float),
        (PositionClaim, "min_collateral", float | None),
        (PositionClaim, "meta", dict[str, Any] | str),
    ],
)
def test_annotation_matches_the_docs(klass, field, annotation):
    assert get_annotations(klass)[field] == annotation


@pytest.mark.parametrize("mode", list(_MODES))
def test_rest_claim_notification_text_null_is_none(mode):
    # G52: the claim example sends TEXT `null` on SUCCESS.
    client = Client("k", "s", **_MODES[mode])
    with patch("requests.post", return_value=_response(_CLAIM)):
        notification = client.rest.auth.claim_position(142031891)
    assert notification.status == "SUCCESS"
    assert notification.text is None


def test_notification_text_annotation_is_optional():
    assert get_annotations(Notification)["text"] == str | None
