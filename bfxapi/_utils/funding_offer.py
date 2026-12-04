"""Funding offer checks shared by REST and WebSocket.

REST ``auth/w/funding/offer/submit`` and the WebSocket ``fon`` input take
the same offer (rest-auth-submit-funding-offer, ws-auth-input-offer-new).
`check_funding_offer` refuses an offer that breaks a documented rule before
anything is signed or sent. It mirrors the ``fon`` checks of
CloudIngenium/bitfinex-api-node (WSv2 ``submitFundingOffer``):

- ``period``: an integer from 2 to 120 ("Minimum 2 days. Maximum 120
  days."; REST types it int32).
- ``amount``: a finite, non-zero decimal with at most 8 decimal places
  (Bitfinex's amount precision; positive offers, negative bids).
- ``rate``: a finite decimal; for ``LIMIT`` offers greater than 0. FRRDELTA
  rates are offsets (FRRDELTAFIX may be negative, FRRDELTAVAR 0 is a plain
  FRR offer), so only their finiteness is checked.
- ``flags``: ``None`` (not sent) or a non-negative integer holding only the
  documented offer flags. The flag-values page lists one offer flag,
  Hidden (64); bitfinex-api-node accepts any non-negative integer, the doc
  wins here.

The values themselves are never rewritten: what passes goes out as given.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from bfxapi.rest.exceptions import (
    FundingOfferParameterError,
    NonFiniteNumberError,
)

FUNDING_OFFER_MIN_PERIOD = 2
FUNDING_OFFER_MAX_PERIOD = 120

# Bitfinex's amount precision.
FUNDING_OFFER_AMOUNT_DECIMALS = 8

# "Offer Flags" on https://docs.bitfinex.com/docs/flag-values.
FUNDING_OFFER_FLAG_HIDDEN = 64
FUNDING_OFFER_FLAGS_MASK = FUNDING_OFFER_FLAG_HIDDEN


def _to_decimal(method: str, field: str, value: Any) -> Decimal:
    """``value`` as a Decimal; FundingOfferParameterError if it is not a
    number or numeric string, NonFiniteNumberError if NaN or infinite."""
    if isinstance(value, bool) or not isinstance(
        value, str | int | float | Decimal
    ):
        raise FundingOfferParameterError(
            f"{method}: {field} must be a decimal string or number, "
            f"got {type(value).__name__}",
            field=field,
            value=value,
        )
    try:
        # str() first: a float keeps its shortest repr (0.1, not
        # 0.1000000000000000055511151231257827).
        number = Decimal(value if isinstance(value, Decimal) else str(value))
    except InvalidOperation:
        raise FundingOfferParameterError(
            f"{method}: {field} must be a decimal string or number, "
            f"got {value!r}",
            field=field,
            value=value,
        ) from None
    if not number.is_finite():
        raise NonFiniteNumberError(
            f"{method}: {field} must be finite, got {value!r}", value=value
        )
    return number


def _decimal_places(number: Decimal) -> int:
    # Finite after _to_decimal, so the exponent is an int, never "n"/"F".
    return max(0, -int(number.normalize().as_tuple().exponent))


def check_funding_offer(
    method: str,
    *,
    type: str,
    amount: Any,
    rate: Any,
    period: Any,
    flags: Any,
) -> None:
    """Raise unless the offer meets the documented rules (module docstring).

    Raises:
        FundingOfferParameterError: a rule is broken; nothing was sent.
        NonFiniteNumberError: ``amount`` or ``rate`` is NaN or infinite.
    """
    if (
        isinstance(period, bool)
        or not isinstance(period, int)
        or not FUNDING_OFFER_MIN_PERIOD <= period <= FUNDING_OFFER_MAX_PERIOD
    ):
        raise FundingOfferParameterError(
            f"{method}: period must be an integer from "
            f"{FUNDING_OFFER_MIN_PERIOD} to {FUNDING_OFFER_MAX_PERIOD}, "
            f"got {period!r}",
            field="period",
            value=period,
        )

    amount_number = _to_decimal(method, "amount", amount)
    if amount_number.is_zero():
        raise FundingOfferParameterError(
            f"{method}: amount must be non-zero (positive offers, negative "
            f"bids), got {amount!r}",
            field="amount",
            value=amount,
        )
    if _decimal_places(amount_number) > FUNDING_OFFER_AMOUNT_DECIMALS:
        raise FundingOfferParameterError(
            f"{method}: amount must have at most "
            f"{FUNDING_OFFER_AMOUNT_DECIMALS} decimal places (Bitfinex "
            f"amount precision), got {amount!r}",
            field="amount",
            value=amount,
        )

    rate_number = _to_decimal(method, "rate", rate)
    if type == "LIMIT" and not rate_number > 0:
        raise FundingOfferParameterError(
            f"{method}: rate must be > 0 for LIMIT offers, got {rate!r}",
            field="rate",
            value=rate,
        )

    if flags is not None and (
        isinstance(flags, bool)
        or not isinstance(flags, int)
        or flags < 0
        or flags & ~FUNDING_OFFER_FLAGS_MASK
    ):
        raise FundingOfferParameterError(
            f"{method}: flags must be None or a non-negative integer of "
            f"documented offer flags (Hidden = {FUNDING_OFFER_FLAG_HIDDEN}), "
            f"got {flags!r}",
            field="flags",
            value=flags,
        )
