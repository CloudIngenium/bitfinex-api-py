"""G53: decimal mode converts every price of a Candle and a Liquidation.

``open``, ``close`` and ``liquidation_price`` were missing from
MONETARY_FIELDS, so in decimal mode they stayed float beside Decimal
siblings (``high``/``low``, ``base_price``) and ``close - low`` raised
``TypeError: unsupported operand type(s) for -: 'float' and 'decimal.Decimal'``.
"""

import typing
from decimal import Decimal

import pytest

from bfxapi.types import dataclasses, serializers
from bfxapi.types.labeler import decimal_mode_scope

# Docs example row (rest-public-candles): MTS, OPEN, CLOSE, HIGH, LOW, VOLUME.
CANDLE_ROW = [1678465320000, 20097, 20094, 20097, 20094, 0.07870586]

# Illustrative row in the rest-public-liquidations layout (leading "pos"
# slot; the docs call the last field PRICE_ACQUIRED), not the docs example.
LIQUIDATION_ROW = [
    "pos",
    145400868,
    1609144352338,
    None,
    "tBTCF0:USTF0",
    -0.00030526,
    25969,
    None,
    1,
    1,
    None,
    26213,
]


@pytest.fixture
def decimal_on():
    with decimal_mode_scope(True):
        yield


class TestCandle:
    def test_every_price_is_decimal(self, decimal_on):
        candle = serializers.Candle.parse(*CANDLE_ROW)
        for name in ("open", "close", "high", "low", "volume"):
            assert isinstance(getattr(candle, name), Decimal), name
        assert candle.close - candle.low == Decimal(0)
        assert candle.open == Decimal("20097")

    def test_float_mode_unchanged(self):
        with decimal_mode_scope(False):
            candle = serializers.Candle.parse(*CANDLE_ROW)
        assert candle.close == 20094
        assert not isinstance(candle.close, Decimal)

    def test_price_annotations_are_float(self):
        hints = typing.get_type_hints(dataclasses.Candle)
        for name in ("open", "close", "high", "low"):
            assert hints[name] is float, name


class TestLiquidation:
    def test_every_price_is_decimal(self, decimal_on):
        liq = serializers.Liquidation.parse(*LIQUIDATION_ROW)
        assert isinstance(liq.base_price, Decimal)
        assert isinstance(liq.liquidation_price, Decimal)
        assert liq.liquidation_price - liq.base_price == Decimal("244")

    def test_float_mode_unchanged(self):
        with decimal_mode_scope(False):
            liq = serializers.Liquidation.parse(*LIQUIDATION_ROW)
        assert liq.liquidation_price == 26213
        assert not isinstance(liq.liquidation_price, Decimal)
