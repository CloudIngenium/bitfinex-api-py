"""Decimal mode converts money only: bools and non-money values stay raw.

Before the fix, a bool in a MONETARY_FIELDS slot passed the
``isinstance(v, (int, float))`` check and ``Decimal(str(True))`` raised
``decimal.InvalidOperation``; and ``UserSetting.value`` (``get_settings``),
labelled "value" like real money fields, came back as a Decimal.
"""

from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from bfxapi import Client
from bfxapi.types import dataclasses, serializers
from bfxapi.types.labeler import (
    decimal_mode_scope,
    generate_labeler_serializer,
    generate_recursive_serializer,
)


@pytest.fixture
def decimal_on():
    with decimal_mode_scope(True):
        yield


class TestBoolInMonetaryField:
    @pytest.mark.parametrize("flag", [True, False])
    def test_bool_stays_bool(self, decimal_on, flag):
        s = generate_labeler_serializer(
            name="Statistic",
            klass=dataclasses.Statistic,
            labels=["mts", "value"],
        )
        result = s.parse(1, flag)
        assert result.value is flag

    def test_bool_beside_money_in_one_row(self, decimal_on):
        row = ["exchange", "USD", 10.5, True, 9.25, None, None]
        wallet = serializers.Wallet.parse(*row)
        assert wallet.balance == Decimal("10.5")
        assert isinstance(wallet.balance, Decimal)
        assert wallet.unsettled_interest is True
        assert wallet.available_balance == Decimal("9.25")


class TestUserSettingValueIsRaw:
    @pytest.mark.parametrize(
        "value",
        [
            7,
            0.1,
            True,
            False,
            "finex",
            {"camelKey": 2, "nested": [1.5, True]},
            [1, 2.5],
            None,
        ],
    )
    def test_value_round_trips_unchanged(self, decimal_on, value):
        result = serializers.UserSetting.parse("api:key", value)
        assert result.key == "api:key"
        assert result.value == value
        assert type(result.value) is type(value)

    def test_get_settings_through_a_decimal_client(self):
        client = Client("k", "s", decimal_mode=True)
        client.rest.auth._m = MagicMock()
        client.rest.auth._m.post.return_value = [
            ["api:n", 3],
            ["api:f", 2.5],
            ["api:b", True],
            ["api:s", "x"],
            ["api:d", {"a": 1.5}],
        ]
        values = [s.value for s in client.rest.auth.get_settings(["api:n"])]
        assert values == [3, 2.5, True, "x", {"a": 1.5}]
        assert [type(v) for v in values] == [int, float, bool, str, dict]


class TestMoneyValueStillDecimal:
    def test_statistic_value_becomes_decimal(self, decimal_on):
        result = serializers.Statistic.parse(1700000000000, 1234.5)
        assert isinstance(result.value, Decimal)
        assert result.value == Decimal("1234.5")

    def test_leaderboard_value_becomes_decimal(self, decimal_on):
        row = [1700000000000, None, "user", 1, None, None, 99.75, None, None]
        result = serializers.Leaderboard.parse(*row, "handle")
        assert isinstance(result.value, Decimal)
        assert result.value == Decimal("99.75")

    def test_plain_mode_leaves_numbers_as_floats(self):
        with decimal_mode_scope(False):
            result = serializers.Statistic.parse(1700000000000, 1234.5)
        assert isinstance(result.value, float)


class TestRawFieldsValidation:
    def test_plain_string_is_rejected(self):
        with pytest.raises(TypeError, match="not a string"):
            generate_labeler_serializer(
                name="UserSetting",
                klass=dataclasses.UserSetting,
                labels=["key", "value"],
                raw_fields="value",
            )

    def test_unknown_label_is_rejected(self):
        with pytest.raises(ValueError, match="unknown labels"):
            generate_labeler_serializer(
                name="UserSetting",
                klass=dataclasses.UserSetting,
                labels=["key", "value"],
                raw_fields=["valeu"],
            )

    def test_recursive_serializer_honours_raw_fields(self, decimal_on):
        s = generate_recursive_serializer(
            name="UserSetting",
            klass=dataclasses.UserSetting,
            labels=["key", "value"],
            serializers={},
            raw_fields=["value"],
        )
        out = s.parse("api:x", 3)
        assert out.value == 3
        assert type(out.value) is int
