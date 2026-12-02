from decimal import Decimal
from typing import Any, Literal

from bfxapi.rest._interface import Interface
from bfxapi.rest._limits import clamp_limit
from bfxapi.rest.exceptions import GenericError
from bfxapi.types import (
    AccountSummary,
    Alert,
    AuditHistory,
    BalanceAvailable,
    BaseMarginInfo,
    DepositAddress,
    DerivativePositionCollateral,
    DerivativePositionCollateralLimits,
    FundingAutoRenew,
    FundingCredit,
    FundingInfo,
    FundingLoan,
    FundingOffer,
    FundingTrade,
    KeyPermission,
    Ledger,
    LightningNetworkInvoice,
    LoginHistory,
    Movement,
    MovementInfo,
    Notification,
    Order,
    OrderTrade,
    Position,
    PositionAudit,
    PositionClaim,
    PositionHistory,
    PositionIncrease,
    PositionIncreaseInfo,
    PositionSnapshot,
    SymbolMarginInfo,
    Trade,
    Transfer,
    UserInfo,
    Wallet,
    Withdrawal,
    serializers,
)
from bfxapi.types.labeler import decimal_mode_enabled
from bfxapi.types.notification import _Notification


def _slot(data: Any, *path: int) -> Any:
    """``data[path[0]][path[1]]...``, or None when a level is missing."""
    for index in path:
        if not isinstance(data, list) or index >= len(data):
            return None
        data = data[index]
    return data


def _money(value: Any) -> Any:
    """Numbers nested in dicts and lists as Decimal when decimal mode is on.

    The serializer converts top-level MONETARY_FIELDS only; this covers the
    per-currency maps, so they add up with the Decimal totals.
    """
    if not decimal_mode_enabled():
        return value
    if isinstance(value, dict):
        return {key: _money(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_money(item) for item in value]
    if isinstance(value, int | float) and not isinstance(value, bool):
        return Decimal(str(value))
    return value


class RestAuthEndpoints(Interface):
    def get_user_info_raw(self) -> list[Any]:
        """Authenticated identity proof without legacy model field remapping."""
        data = self._m.post("auth/r/info/user")
        if not isinstance(data, list):
            raise GenericError(
                f"Unexpected User Info response: {type(data).__name__}"
            )
        return data

    def get_user_info(self) -> UserInfo:
        return serializers.UserInfo.parse(*self._m.post("auth/r/info/user"))

    def get_login_history(self) -> list[LoginHistory]:
        return [
            serializers.LoginHistory.parse(*sub_data)
            for sub_data in self._m.post("auth/r/logins/hist")
        ]

    def get_account_summary(self) -> AccountSummary:
        """Fee rates, 30-day trading volume and fees, 30-day funding
        earnings and LEO level of the account.

        A section missing from the response comes back as None.
        """
        # Keys as sent: the volume and fee maps are keyed by currency code
        # ("USD", "vol_BFX"), which snake-casing would mangle.
        data = self._m.post("auth/r/summary", raw_keys=True)

        leo = _slot(data, 9)
        if not isinstance(leo, dict):
            leo = {}

        return serializers.AccountSummary.parse(
            _slot(data, 4, 0, 0),
            _slot(data, 4, 0, 5),
            _slot(data, 4, 1, 0),
            _slot(data, 4, 1, 1),
            _slot(data, 4, 1, 2),
            _slot(data, 4, 1, 5),
            _money(_slot(data, 5, 0)),
            _money(_slot(data, 5, 1)),
            _slot(data, 5, 2),
            _money(_slot(data, 6, 1)),
            _slot(data, 6, 2),
            leo.get("leo_lev"),
            leo.get("leo_amount_avg"),
        )

    def get_key_permissions(self) -> list[KeyPermission]:
        """Read/write permissions of the API key in use, one per scope."""
        return [
            serializers.KeyPermission.parse(*sub_data)
            for sub_data in self._m.post("auth/r/permissions")
        ]

    def get_audit_history(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[AuditHistory]:
        """Account changelog (the docs' "Changelog"); ``limit`` max 500."""
        limit = clamp_limit("get_audit_history", limit)
        return [
            serializers.AuditHistory.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/audit/hist",
                body={"start": start, "end": end, "limit": limit},
            )
        ]

    def get_alerts(self) -> list[Alert]:
        """Active price alerts. Read only: alerts are not set or deleted."""
        return [
            serializers.Alert.parse(*sub_data)
            for sub_data in self._m.post("auth/r/alerts")
        ]

    def get_balance_available_for_orders_or_offers(
        self,
        symbol: str,
        type: str,
        *,
        dir: int | None = None,
        rate: str | None = None,
        lev: str | None = None,
    ) -> BalanceAvailable:
        body = {
            "symbol": symbol,
            "type": type,
            "dir": dir,
            "rate": rate,
            "lev": lev,
        }

        return serializers.BalanceAvailable.parse(
            *self._m.post("auth/calc/order/avail", body=body)
        )

    def get_wallets(self) -> list[Wallet]:
        return [
            serializers.Wallet.parse(*sub_data)
            for sub_data in self._m.post("auth/r/wallets")
        ]

    def get_orders(
        self, *, symbol: str | None = None, ids: list[str] | None = None
    ) -> list[Order]:
        if symbol is None:
            endpoint = "auth/r/orders"
        else:
            endpoint = f"auth/r/orders/{symbol}"

        return [
            serializers.Order.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body={"id": ids})
        ]

    def submit_order(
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
    ) -> Notification[Order]:
        body = {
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
        }

        return _Notification[Order](serializers.Order).parse(
            *self._m.post("auth/w/order/submit", body=body)
        )

    def update_order(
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
    ) -> Notification[Order]:
        body = {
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
        }

        return _Notification[Order](serializers.Order).parse(
            *self._m.post("auth/w/order/update", body=body)
        )

    def cancel_order(
        self,
        *,
        id: int | None = None,
        cid: int | None = None,
        cid_date: str | None = None,
    ) -> Notification[Order]:
        return _Notification[Order](serializers.Order).parse(
            *self._m.post(
                "auth/w/order/cancel",
                body={"id": id, "cid": cid, "cid_date": cid_date},
            )
        )

    def cancel_order_multi(
        self,
        *,
        id: list[int] | None = None,
        cid: list[tuple[int, str]] | None = None,
        gid: list[int] | None = None,
        all: bool | None = None,
    ) -> Notification[list[Order]]:
        body = {"id": id, "cid": cid, "gid": gid, "all": all}

        return _Notification[list[Order]](
            serializers.Order, is_iterable=True
        ).parse(*self._m.post("auth/w/order/cancel/multi", body=body))

    def get_orders_history(
        self,
        *,
        symbol: str | None = None,
        ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Order]:
        if symbol is None:
            endpoint = "auth/r/orders/hist"
        else:
            endpoint = f"auth/r/orders/{symbol}/hist"

        limit = clamp_limit("get_orders_history", limit)
        body = {"id": ids, "start": start, "end": end, "limit": limit}

        return [
            serializers.Order.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_order_trades(self, symbol: str, id: int) -> list[OrderTrade]:
        return [
            serializers.OrderTrade.parse(*sub_data)
            for sub_data in self._m.post(f"auth/r/order/{symbol}:{id}/trades")
        ]

    def get_trades_history(
        self,
        *,
        symbol: str | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[Trade]:
        if symbol is None:
            endpoint = "auth/r/trades/hist"
        else:
            endpoint = f"auth/r/trades/{symbol}/hist"

        limit = clamp_limit("get_trades_history", limit)
        body = {"sort": sort, "start": start, "end": end, "limit": limit}

        return [
            serializers.Trade.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_ledgers(
        self,
        currency: str | None = None,
        *,
        category: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        wallet: Literal["exchange", "margin", "funding"] | None = None,
    ) -> list[Ledger]:
        if currency is None:
            endpoint = "auth/r/ledgers/hist"
        else:
            endpoint = f"auth/r/ledgers/{currency}/hist"

        limit = clamp_limit("get_ledgers", limit)
        body: dict[str, Any] = {
            "category": category,
            "start": start,
            "end": end,
            "limit": limit,
        }

        # Sent only when asked for, so the default request body is unchanged.
        if wallet is not None:
            body["wallet"] = wallet

        return [
            serializers.Ledger.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_base_margin_info(self) -> BaseMarginInfo:
        return serializers.BaseMarginInfo.parse(
            *self._m.post("auth/r/info/margin/base")
        )

    def get_symbol_margin_info(self, symbol: str) -> SymbolMarginInfo:
        return serializers.SymbolMarginInfo.parse(
            *self._m.post(f"auth/r/info/margin/{symbol}")
        )

    def get_all_symbols_margin_info(self) -> list[SymbolMarginInfo]:
        return [
            serializers.SymbolMarginInfo.parse(*sub_data)
            for sub_data in self._m.post("auth/r/info/margin/sym_all")
        ]

    def get_positions(self) -> list[Position]:
        return [
            serializers.Position.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions")
        ]

    def claim_position(
        self, id: int, *, amount: str | float | Decimal | None = None
    ) -> Notification[PositionClaim]:
        return _Notification[PositionClaim](serializers.PositionClaim).parse(
            *self._m.post(
                "auth/w/position/claim", body={"id": id, "amount": amount}
            )
        )

    def increase_position(
        self, symbol: str, amount: str | float | Decimal
    ) -> Notification[PositionIncrease]:
        return _Notification[PositionIncrease](
            serializers.PositionIncrease
        ).parse(
            *self._m.post(
                "auth/w/position/increase",
                body={"symbol": symbol, "amount": amount},
            )
        )

    def get_increase_position_info(
        self, symbol: str, amount: str | float | Decimal
    ) -> PositionIncreaseInfo:
        return serializers.PositionIncreaseInfo.parse(
            *self._m.post(
                "auth/r/position/increase/info",
                body={"symbol": symbol, "amount": amount},
            )
        )

    def get_positions_history(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[PositionHistory]:
        limit = clamp_limit("get_positions_history", limit)
        return [
            serializers.PositionHistory.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/positions/hist",
                body={"start": start, "end": end, "limit": limit},
            )
        ]

    def get_positions_snapshot(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[PositionSnapshot]:
        limit = clamp_limit("get_positions_snapshot", limit)
        return [
            serializers.PositionSnapshot.parse(*sub_data)
            for sub_data in self._m.post(
                "auth/r/positions/snap",
                body={"start": start, "end": end, "limit": limit},
            )
        ]

    def get_positions_audit(
        self,
        *,
        ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[PositionAudit]:
        # The API field is `id` (array of position ids); `ids` was ignored.
        limit = clamp_limit("get_positions_audit", limit)
        body = {"id": ids, "start": start, "end": end, "limit": limit}

        return [
            serializers.PositionAudit.parse(*sub_data)
            for sub_data in self._m.post("auth/r/positions/audit", body=body)
        ]

    def set_derivative_position_collateral(
        self, symbol: str, collateral: str | float | Decimal
    ) -> DerivativePositionCollateral:
        return serializers.DerivativePositionCollateral.parse(
            *(
                self._m.post(
                    "auth/w/deriv/collateral/set",
                    body={"symbol": symbol, "collateral": collateral},
                )[0]
            )
        )

    def get_derivative_position_collateral_limits(
        self, symbol: str
    ) -> DerivativePositionCollateralLimits:
        # The documented path is plural: `.../collateral/limits`.
        return serializers.DerivativePositionCollateralLimits.parse(
            *self._m.post(
                "auth/calc/deriv/collateral/limits", body={"symbol": symbol}
            )
        )

    def get_funding_offers(
        self, *, symbol: str | None = None
    ) -> list[FundingOffer]:
        if symbol is None:
            endpoint = "auth/r/funding/offers"
        else:
            endpoint = f"auth/r/funding/offers/{symbol}"

        return [
            serializers.FundingOffer.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def submit_funding_offer(
        self,
        type: str,
        symbol: str,
        amount: str | float | Decimal,
        rate: str | float | Decimal,
        period: int,
        *,
        flags: int | None = None,
    ) -> Notification[FundingOffer]:
        body = {
            "type": type,
            "symbol": symbol,
            "amount": amount,
            "rate": rate,
            "period": period,
            "flags": flags,
        }

        return _Notification[FundingOffer](serializers.FundingOffer).parse(
            *self._m.post("auth/w/funding/offer/submit", body=body)
        )

    def cancel_funding_offer(self, id: int) -> Notification[FundingOffer]:
        return _Notification[FundingOffer](serializers.FundingOffer).parse(
            *self._m.post("auth/w/funding/offer/cancel", body={"id": id})
        )

    def cancel_all_funding_offers(
        self, currency: str
    ) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._m.post(
                "auth/w/funding/offer/cancel/all", body={"currency": currency}
            )
        )

    def submit_funding_close(self, id: int) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._m.post("auth/w/funding/close", body={"id": id})
        )

    def toggle_auto_renew(
        self,
        status: bool | int,
        currency: str,
        *,
        amount: str | float | Decimal | None = None,
        rate: str | float | Decimal | None = None,
        period: int | None = None,
    ) -> Notification[FundingAutoRenew]:
        # The API takes status as integer 1/0 and rate as a decimal
        # percentage (0 renews at FRR), not a bool and an int.
        body = {
            "status": int(status),
            "currency": currency,
            "amount": amount,
            "rate": rate,
            "period": period,
        }

        return _Notification[FundingAutoRenew](
            serializers.FundingAutoRenew
        ).parse(*self._m.post("auth/w/funding/auto", body=body))

    def toggle_keep_funding(
        self,
        type: Literal["credit", "loan"],
        *,
        ids: list[int] | None = None,
        changes: dict[int, Literal[1, 2]] | None = None,
    ) -> Notification[Literal[None]]:
        return _Notification[Literal[None]](None).parse(
            *self._m.post(
                "auth/w/funding/keep",
                body={"type": type, "id": ids, "changes": changes},
            )
        )

    def get_funding_offers_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingOffer]:
        if symbol is None:
            endpoint = "auth/r/funding/offers/hist"
        else:
            endpoint = f"auth/r/funding/offers/{symbol}/hist"

        limit = clamp_limit("get_funding_offers_history", limit)
        return [
            serializers.FundingOffer.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_loans(
        self, *, symbol: str | None = None
    ) -> list[FundingLoan]:
        if symbol is None:
            endpoint = "auth/r/funding/loans"
        else:
            endpoint = f"auth/r/funding/loans/{symbol}"

        return [
            serializers.FundingLoan.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def get_funding_loans_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingLoan]:
        if symbol is None:
            endpoint = "auth/r/funding/loans/hist"
        else:
            endpoint = f"auth/r/funding/loans/{symbol}/hist"

        limit = clamp_limit("get_funding_loans_history", limit)
        return [
            serializers.FundingLoan.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_credits(
        self, *, symbol: str | None = None
    ) -> list[FundingCredit]:
        if symbol is None:
            endpoint = "auth/r/funding/credits"
        else:
            endpoint = f"auth/r/funding/credits/{symbol}"

        return [
            serializers.FundingCredit.parse(*sub_data)
            for sub_data in self._m.post(endpoint)
        ]

    def get_funding_credits_history(
        self,
        *,
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingCredit]:
        if symbol is None:
            endpoint = "auth/r/funding/credits/hist"
        else:
            endpoint = f"auth/r/funding/credits/{symbol}/hist"

        limit = clamp_limit("get_funding_credits_history", limit)
        return [
            serializers.FundingCredit.parse(*sub_data)
            for sub_data in self._m.post(
                endpoint, body={"start": start, "end": end, "limit": limit}
            )
        ]

    def get_funding_trades_history(
        self,
        *,
        symbol: str | None = None,
        sort: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> list[FundingTrade]:
        if symbol is None:
            endpoint = "auth/r/funding/trades/hist"
        else:
            endpoint = f"auth/r/funding/trades/{symbol}/hist"

        limit = clamp_limit("get_funding_trades_history", limit)
        body = {"sort": sort, "start": start, "end": end, "limit": limit}

        return [
            serializers.FundingTrade.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_funding_info(self, key: str) -> FundingInfo:
        return serializers.FundingInfo.parse(
            *self._m.post(f"auth/r/info/funding/{key}")
        )

    def transfer_between_wallets(
        self,
        from_wallet: str,
        to_wallet: str,
        currency: str,
        currency_to: str,
        amount: str | float | Decimal,
    ) -> Notification[Transfer]:
        body = {
            "from": from_wallet,
            "to": to_wallet,
            "currency": currency,
            "currency_to": currency_to,
            "amount": amount,
        }

        return _Notification[Transfer](serializers.Transfer).parse(
            *self._m.post("auth/w/transfer", body=body)
        )

    def submit_wallet_withdrawal(
        self,
        wallet: str,
        method: str,
        address: str,
        amount: str | float | Decimal,
    ) -> Notification[Withdrawal]:
        body = {
            "wallet": wallet,
            "method": method,
            "address": address,
            "amount": amount,
        }

        return _Notification[Withdrawal](serializers.Withdrawal).parse(
            *self._m.post("auth/w/withdraw", body=body)
        )

    def get_deposit_address(
        self, wallet: str, method: str, op_renew: bool = False
    ) -> Notification[DepositAddress]:
        return _Notification[DepositAddress](serializers.DepositAddress).parse(
            *self._m.post(
                "auth/w/deposit/address",
                body={"wallet": wallet, "method": method, "op_renew": op_renew},
            )
        )

    def generate_deposit_invoice(
        self, wallet: str, currency: str, amount: str | float | Decimal
    ) -> LightningNetworkInvoice:
        return serializers.LightningNetworkInvoice.parse(
            *self._m.post(
                "auth/w/deposit/invoice",
                body={"wallet": wallet, "currency": currency, "amount": amount},
            )
        )

    def get_movements(
        self,
        *,
        currency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        ids: list[int] | None = None,
        address: str | None = None,
    ) -> list[Movement]:
        """Past deposits and withdrawals, optionally filtered by movement
        ``ids`` or by deposit ``address``."""
        if currency is None:
            endpoint = "auth/r/movements/hist"
        else:
            endpoint = f"auth/r/movements/{currency}/hist"

        limit = clamp_limit("get_movements", limit)
        body: dict[str, Any] = {"start": start, "end": end, "limit": limit}

        # Sent only when asked for, so the default request body is unchanged.
        # The API field for the movement ids is `id`.
        if ids is not None:
            body["id"] = ids
        if address is not None:
            body["address"] = address

        return [
            serializers.Movement.parse(*sub_data)
            for sub_data in self._m.post(endpoint, body=body)
        ]

    def get_movement_info(self, id: int) -> MovementInfo:
        """Detailed information about one deposit or withdrawal."""
        return serializers.MovementInfo.parse(
            *self._m.post("auth/r/movements/info", body={"id": id})
        )
