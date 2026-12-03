"""UserInfo slots and Movement money annotations, per the Bitfinex docs.

UserInfo indexes follow docs.bitfinex.com/reference/rest-auth-info-user:
its field table and its example response agree on every slot except 32, 42
and 53, which the table names (IS_SECURITIES_AIFC, HIGH_NET_WORTH,
PERMITTED_BENEFICIARY) and the example labels PLACEHOLDER; those three rest on
the table alone. Before this, seven labels sat two to nine slots off
(``ppt_enabled`` read index 23, COMPETITION_ENABLED; ``ctxtswitch_disabled``
read 47, VERIFICATION_LEVEL_SUBMITTED). No slot has been checked against a
live response.

The endpoint is authenticated, so ROW is the docs example, with the slots it
leaves null filled with distinct values so a misread index is visible.
"""

import dataclasses as std_dataclasses
from decimal import Decimal
from inspect import get_annotations
from typing import Any

import pytest

from bfxapi.types import dataclasses, serializers
from bfxapi.types.labeler import decimal_mode_scope

# Doc index -> (label, value placed in ROW).
DOCUMENTED: dict[int, tuple[str, Any]] = {
    0: ("id", 123456),
    1: ("email", "email@email.com"),
    2: ("username", "AccountName"),
    3: ("mts_account_create", 1613492801000),
    4: ("verified", 1),
    5: ("verification_level", 3),
    7: ("timezone", "Lisbon"),
    8: ("locale", "en"),
    9: ("company", "bitfinex"),
    10: ("email_verified", 1),
    12: ("subaccount_type", "sub-type"),
    14: ("mts_master_account_create", 1613492802000),
    15: ("group_id", 79),
    16: ("master_account_id", 654321),
    17: ("inherit_master_account_verification", 1),
    18: ("is_group_master", 0),
    19: ("group_withdraw_enabled", 1),
    21: ("ppt_enabled", 1),
    22: ("merchant_enabled", 0),
    23: ("competition_enabled", 1),
    26: ("two_factors_authentication_modes", ["u2f", "otp"]),
    28: ("is_securities_master", 0),
    29: ("securities_enabled", 1),
    30: ("is_securities_investor_accredited", 0),
    31: ("is_securities_el_salvador", 1),
    32: ("is_securities_aifc", 1),
    38: ("allow_disable_ctxswitch", 1),
    39: ("ctxtswitch_disabled", 0),
    42: ("high_net_worth", 1),
    44: ("time_last_login", "2022-09-06T12:14:14.600Z"),
    47: ("verification_level_submitted", 2),
    49: ("comp_countries", ["FR", "FR_Paris"]),
    50: ("compl_countries_resid", ["FR"]),
    51: ("compl_account_type", "individual"),
    53: ("permitted_beneficiary", 1),
    54: ("is_merchant_enterprise", 1),
}

PLACEHOLDERS = {6, 11, 13, 20, 24, 25, 27, 33, 34, 35, 36, 37, 40, 41, 43, 45}
PLACEHOLDERS |= {46, 48, 52}


def _row() -> list[Any]:
    row: list[Any] = [f"placeholder-{i}" for i in range(55)]
    for index, (_, value) in DOCUMENTED.items():
        row[index] = value
    return row


class TestUserInfo:
    def test_every_documented_index_decodes_to_its_label(self) -> None:
        result = serializers.UserInfo.parse(*_row())
        for index, (label, value) in DOCUMENTED.items():
            assert getattr(result, label) == value, f"index {index} -> {label}"

    def test_no_placeholder_leaks_into_a_field(self) -> None:
        result = serializers.UserInfo.parse(*_row())
        for field in std_dataclasses.fields(result):
            value = getattr(result, field.name)
            assert not (
                isinstance(value, str) and value.startswith("placeholder")
            )

    def test_slots_cover_the_doc_exactly(self) -> None:
        assert set(DOCUMENTED) | PLACEHOLDERS == set(range(55))
        assert not set(DOCUMENTED) & PLACEHOLDERS
        assert {label for label, _ in DOCUMENTED.values()} == {
            f.name for f in std_dataclasses.fields(dataclasses.UserInfo)
        }

    def test_the_docs_example_nulls_decode_to_none(self) -> None:
        row = _row()
        for index in (12, 21, 23, 29, 30, 31, 32, 42, 47, 51, 53):
            row[index] = None
        result = serializers.UserInfo.parse(*row)
        assert result.subaccount_type is None
        assert result.ppt_enabled is None
        assert result.verification_level_submitted is None
        assert result.compl_account_type is None

    def test_new_fields_are_last_and_optional(self) -> None:
        names = [f.name for f in std_dataclasses.fields(dataclasses.UserInfo)]
        assert names[-8:] == [
            "subaccount_type",
            "is_securities_investor_accredited",
            "is_securities_el_salvador",
            "is_securities_aifc",
            "high_net_worth",
            "verification_level_submitted",
            "compl_account_type",
            "permitted_beneficiary",
        ]
        # Positional construction from before these fields existed still works.
        legacy = dataclasses.UserInfo(*[None] * (len(names) - 8))
        assert legacy.permitted_beneficiary is None

    def test_time_last_login_is_annotated_as_a_string(self) -> None:
        assert get_annotations(dataclasses.UserInfo)["time_last_login"] is str

    def test_decimal_mode_leaves_user_info_alone(self) -> None:
        with decimal_mode_scope(True):
            result = serializers.UserInfo.parse(*_row())
        assert result.verification_level == 3
        assert isinstance(result.verification_level, int)


def _movement_row(amount: float, fees: float) -> list[Any]:
    row: list[Any] = [None] * 22
    row[0], row[1], row[2] = 13105603, "ETH", "ETHEREUM"
    row[5], row[6], row[9] = 1569348774000, 1569348774000, "COMPLETED"
    row[12], row[13] = amount, fees
    row[16], row[17], row[20] = "0xDEST", None, "0xTX"
    return row


class TestMovementMoney:
    def test_amount_and_fees_are_annotated_like_other_money(self) -> None:
        annotations = get_annotations(dataclasses.Movement)
        money = get_annotations(dataclasses.MovementInfo)
        assert annotations["amount"] is float
        assert annotations["fees"] is float
        assert annotations["amount"] is money["amount"]
        assert annotations["fees"] is money["fees"]

    def test_float_mode_keeps_fractions_and_sign(self) -> None:
        with decimal_mode_scope(False):
            result = serializers.Movement.parse(
                *_movement_row(0.26300954, -0.00135)
            )
        assert result.amount == 0.26300954
        assert result.fees == -0.00135

    @pytest.mark.parametrize(
        ("amount", "fees", "want_amount", "want_fees"),
        [
            (0.26300954, -0.00135, "0.26300954", "-0.00135"),
            (-0.24, -0.00135, "-0.24", "-0.00135"),
            (5, 0, "5", "0"),
        ],
    )
    def test_decimal_mode_yields_exact_decimals(
        self, amount: float, fees: float, want_amount: str, want_fees: str
    ) -> None:
        with decimal_mode_scope(True):
            result = serializers.Movement.parse(*_movement_row(amount, fees))
        assert isinstance(result.amount, Decimal)
        assert isinstance(result.fees, Decimal)
        assert result.amount == Decimal(want_amount)
        assert result.fees == Decimal(want_fees)
