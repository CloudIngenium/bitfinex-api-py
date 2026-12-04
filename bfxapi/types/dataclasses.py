from dataclasses import dataclass
from typing import Any

from .labeler import _Type

# region Dataclass definitions for types of public use


@dataclass
class PlatformStatus(_Type):
    status: int


@dataclass
class PairInfo(_Type):
    """One entry of the ``pub:info:pair`` / ``pub:info:pair:futures``
    platform configuration.

    ``min_order_size`` and ``max_order_size`` are returned by the API as
    decimal *strings*; they are kept verbatim rather than coerced, so no
    precision is lost before the caller decides how to parse them.
    """

    pair: str
    #: Millisecond timestamp of the pair's first trade, or None when the
    #: pair is newly listed and has no executed trades yet.
    first_trade: int | None
    min_order_size: str
    max_order_size: str
    #: Only populated for margin and derivative pairs.
    initial_margin: float | None
    min_margin: float | None


@dataclass
class TradingPairTicker(_Type):
    bid: float
    bid_size: float
    ask: float
    ask_size: float
    daily_change: float
    daily_change_relative: float
    last_price: float
    volume: float
    high: float
    low: float
    # Millisecond timestamp of the pair's first trade. None when the pair is
    # newly listed with no executed trades, or when the API omits the field.
    first_trade: int | None = None


@dataclass
class FundingCurrencyTicker(_Type):
    frr: float
    bid: float
    bid_period: int
    bid_size: float
    ask: float
    ask_period: int
    ask_size: float
    daily_change: float
    daily_change_relative: float
    last_price: float
    volume: float
    high: float
    low: float
    frr_amount_available: float
    # Millisecond timestamp of the currency's first trade. None when newly
    # listed with no executed trades, or when the API omits the field.
    first_trade: int | None = None


@dataclass
class TickersHistory(_Type):
    symbol: str
    bid: float
    ask: float
    mts: int


@dataclass
class TradingPairTrade(_Type):
    id: int
    mts: int
    amount: float
    price: float


@dataclass
class FundingCurrencyTrade(_Type):
    id: int
    mts: int
    amount: float
    rate: float
    period: int


@dataclass
class TradingPairBook(_Type):
    price: float
    count: int
    amount: float


@dataclass
class FundingCurrencyBook(_Type):
    rate: float
    period: int
    count: int
    amount: float


@dataclass
class TradingPairRawBook(_Type):
    order_id: int
    price: float
    amount: float


@dataclass
class FundingCurrencyRawBook(_Type):
    offer_id: int
    period: int
    rate: float
    amount: float


@dataclass
class Statistic(_Type):
    mts: int
    value: float


@dataclass
class Candle(_Type):
    mts: int
    # Prices: float per the docs (rest-public-candles), Decimal in decimal mode.
    open: float
    close: float
    high: float
    low: float
    volume: float


@dataclass
class DerivativesStatus(_Type):
    mts: int
    deriv_price: float
    spot_price: float
    insurance_fund_balance: float
    next_funding_evt_mts: int
    next_funding_accrued: float
    next_funding_step: int
    current_funding: float
    mark_price: float
    open_interest: float
    clamp_min: float
    clamp_max: float


@dataclass
class Liquidation(_Type):
    pos_id: int
    mts: int
    symbol: str
    amount: float
    base_price: float
    is_match: int
    is_market_sold: int
    liquidation_price: float


@dataclass
class Leaderboard(_Type):
    mts: int
    username: str
    ranking: int
    value: float
    twitter_handle: str | None


@dataclass
class FundingStatistic(_Type):
    mts: int
    frr: float
    avg_period: float
    funding_amount: float
    funding_amount_used: float
    funding_below_threshold: float


@dataclass
class TradingMarketAveragePrice(_Type):
    price_avg: float
    amount: float


@dataclass
class FundingMarketAveragePrice(_Type):
    rate_avg: float
    amount: float


@dataclass
class FxRate(_Type):
    current_rate: float


@dataclass
class Vasp(_Type):
    """One virtual asset service provider of ``GET /v2/ext/vasps``.

    ``id`` is the provider's DID (``did:ethr:0x...``): pass it as
    ``vasp_did`` and ``name`` as ``vasp_name`` to
    ``submit_wallet_withdrawal`` for a Travel Rule withdrawal.
    """

    id: str
    name: str


# endregion

# region Dataclass definitions for types of auth use


@dataclass
class UserInfo(_Type):
    id: int
    email: str
    username: str
    mts_account_create: int
    verified: int
    verification_level: int
    timezone: str
    locale: str
    company: str
    email_verified: int
    mts_master_account_create: int
    group_id: int
    master_account_id: int
    inherit_master_account_verification: int
    is_group_master: int
    group_withdraw_enabled: int
    ppt_enabled: int
    merchant_enabled: int
    competition_enabled: int
    two_factors_authentication_modes: list[str]
    is_securities_master: int
    securities_enabled: int
    allow_disable_ctxswitch: int
    # A string on the wire ("2022-09-06T12:14:14.600Z" in the docs example).
    time_last_login: str
    ctxtswitch_disabled: int
    comp_countries: list[str]
    compl_countries_resid: list[str]
    is_merchant_enterprise: int
    # Fields mapped after the first release: last here, with defaults, so
    # positional construction keeps working. Indexes per
    # docs.bitfinex.com/reference/rest-auth-info-user.
    subaccount_type: Any = None  # 12; the doc types it "TBD"
    is_securities_investor_accredited: int | None = None  # 30
    is_securities_el_salvador: int | None = None  # 31
    is_securities_aifc: int | None = None  # 32
    high_net_worth: int | None = None  # 42
    verification_level_submitted: int | None = None  # 47
    compl_account_type: str | None = None  # 51; "individual" or "corporate"
    permitted_beneficiary: int | None = None  # 53


@dataclass
class LoginHistory(_Type):
    id: int
    time: int
    ip: str
    extra_info: dict[str, Any]


@dataclass
class BalanceAvailable(_Type):
    amount: float


@dataclass
class Order(_Type):
    id: int
    #: None outside a group (rest-auth-retrieve-orders example, [1]).
    gid: int | None
    cid: int
    symbol: str
    mts_create: int
    mts_update: int
    amount: float
    amount_orig: float
    order_type: str
    #: None until the order type changes (rest-auth-retrieve-orders and
    #: rest-auth-orders-history examples, [9]).
    type_prev: str | None
    #: None without a TIF (rest-auth-retrieve-orders and
    #: rest-auth-orders-history examples, [10]).
    mts_tif: int | None
    flags: int
    order_status: str
    price: float
    price_avg: float
    price_trailing: float
    price_aux_limit: float
    notify: int
    hidden: int
    #: None unless another order (OCO) placed it (rest-auth-retrieve-orders
    #: and rest-auth-orders-history examples, [25]).
    placed_id: int | None
    routing: str
    #: None when there is no meta (rest-auth-retrieve-orders and
    #: rest-auth-orders-history examples, [31]).
    meta: dict[str, Any] | None


@dataclass
class Position(_Type):
    """One margin or derivatives position (REST ``auth/r/positions``,
    WS ``ps``/``pn``/``pu``/``pc``).

    ``pl``, ``pl_perc``, ``price_liq`` and ``leverage`` are None while
    Bitfinex has not recalculated them, typically on the update right
    after a fill (the docs name PRICE_LIQ ``null`` "if the value is not
    updated yet"; PL, PL_PERC and LEVERAGE arrive ``null`` the same way).
    None means "unknown", never zero: carry the last known value forward,
    or request a ``calc`` (``position_<SYMBOL>``), before any P/L or risk
    arithmetic. Reading None as 0 erases the position's P/L.
    ``leverage`` is documented for derivative positions only: on a margin
    position it may stay None on every update.
    """

    symbol: str
    status: str
    amount: float
    base_price: float
    margin_funding: float
    margin_funding_type: int
    #: None until recalculated (see the class docstring).
    pl: float | None
    #: None until recalculated (see the class docstring).
    pl_perc: float | None
    #: None until recalculated (see the class docstring).
    price_liq: float | None
    #: None until recalculated (see the class docstring).
    leverage: float | None
    position_id: int
    #: None on WS rows (the docs' ``ps`` and ``pu`` examples); REST
    #: ``auth/r/positions`` sends it.
    mts_create: int | None
    #: None on WS rows (the docs' ``ps`` and ``pu`` examples); REST
    #: ``auth/r/positions`` sends it.
    mts_update: int | None
    type: int
    collateral: float
    #: None on a ``ps`` snapshot row (the docs' ``ps`` example).
    collateral_min: float | None
    meta: dict[str, Any]


@dataclass
class Trade(_Type):
    id: int
    symbol: str
    mts_create: int
    order_id: int
    exec_amount: float
    exec_price: float
    order_type: str
    order_price: float
    maker: int
    fee: float
    fee_currency: str
    cid: int


@dataclass()
class FundingTrade(_Type):
    id: int
    currency: str
    mts_create: int
    offer_id: int
    amount: float
    rate: float
    period: int


@dataclass
class OrderTrade(_Type):
    id: int
    symbol: str
    mts_create: int
    order_id: int
    exec_amount: float
    exec_price: float
    maker: int
    fee: float
    fee_currency: str
    cid: int


@dataclass
class Ledger(_Type):
    id: int
    currency: str
    mts: int
    amount: float
    balance: float
    description: str
    # Index 2 on the wire: exchange, margin, funding or contribution. Last
    # here, with a default, so positional construction keeps working.
    wallet: str | None = None


@dataclass
class FundingOffer(_Type):
    id: int
    symbol: str
    mts_create: int
    mts_update: int
    amount: float
    amount_orig: float
    #: None on history rows (rest-auth-funding-offers-hist example, [6]).
    offer_type: str | None
    #: None on history rows (rest-auth-funding-offers-hist example, [9]).
    flags: int | None
    offer_status: str
    rate: float
    period: int
    notify: int
    #: None on active rows (rest-auth-funding-offers example, [17]).
    hidden: int | None
    #: None on history rows (rest-auth-funding-offers-hist example, [19]).
    renew: int | None


@dataclass
class FundingCredit(_Type):
    id: int
    symbol: str
    side: int
    mts_create: int
    mts_update: int
    amount: float
    #: None in the rest-auth-funding-credits and -credits-hist examples, [6].
    flags: int | None
    status: str
    rate_type: str
    rate: float
    period: int
    mts_opening: int
    mts_last_payout: int
    #: None on history rows (rest-auth-funding-credits-hist example, [15]).
    notify: int | None
    #: None on active rows (rest-auth-funding-credits example, [16]).
    hidden: int | None
    renew: int
    no_close: int
    position_pair: str


@dataclass
class FundingLoan(_Type):
    id: int
    symbol: str
    side: int
    mts_create: int
    mts_update: int
    amount: float
    #: None in the rest-auth-funding-loans and -loans-hist examples, [6].
    flags: int | None
    status: str
    #: None on history rows (rest-auth-funding-loans-hist example, [8]).
    rate_type: str | None
    rate: float
    period: int
    mts_opening: int
    mts_last_payout: int
    #: None on history rows (rest-auth-funding-loans-hist example, [15]).
    notify: int | None
    #: None on active rows (rest-auth-funding-loans example, [16]).
    hidden: int | None
    renew: int
    no_close: int


@dataclass
class FundingAutoRenew(_Type):
    currency: str
    period: int
    rate: float
    threshold: float


@dataclass()
class FundingInfo(_Type):
    symbol: str
    yield_loan: float
    yield_lend: float
    duration_loan: float
    duration_lend: float


@dataclass
class Wallet(_Type):
    wallet_type: str
    currency: str
    balance: float
    unsettled_interest: float
    #: None until Bitfinex calculates it (ws-auth-wallets: "Float / Null";
    #: null in its `ws` and `wu` examples, [4]).
    available_balance: float | None
    #: None on a `ws` snapshot row (ws-auth-wallets example, [5]).
    last_change: str | None
    #: None when there is no metadata (rest-auth-wallets: "Optional object";
    #: ws-auth-wallets: "can be null", null in its `ws` example, [6]).
    trade_details: dict[str, Any] | None


@dataclass
class Transfer(_Type):
    mts: int
    wallet_from: str
    wallet_to: str
    currency: str
    currency_to: str
    amount: int


@dataclass
class Withdrawal(_Type):
    withdrawal_id: int
    method: str
    payment_id: str
    wallet: str
    amount: float
    withdrawal_fee: float


@dataclass
class DepositAddress(_Type):
    method: str
    currency_code: str
    address: str
    pool_address: str


@dataclass
class LightningNetworkInvoice(_Type):
    invoice_hash: str
    invoice: str
    amount: str


@dataclass
class Movement(_Type):
    id: str
    currency: str
    currency_name: str
    mts_start: int
    mts_update: int
    status: str
    amount: float
    fees: float
    destination_address: str
    transaction_id: str
    #: None on deposits (rest-auth-movements deposit example, [21]).
    withdraw_transaction_note: str | None
    # Index 17 on the wire (PAYMENT_ID, when relevant). Last here, with a
    # default, so positional construction keeps working.
    payment_id: str | None = None


@dataclass
class MovementInfo(_Type):
    """Detailed view of one deposit or withdrawal (``auth/r/movements/info``).

    Field names keep Movement's spelling where they overlap (``mts_start``,
    ``mts_update``); the bank fields are only populated for wire movements.
    """

    id: int
    currency: str
    currency_method: str
    remark: str | None
    mts_start: int
    mts_update: int
    status: str
    amount: float
    fees: float
    destination_address: str | None
    memo: str | None
    transaction_id: str | None
    movement_note: str | None
    bank_fees: float | None
    bank_router_id: int | None
    external_bank_mov_id: str | None
    external_bank_mov_status: str | None
    external_bank_mov_description: str | None
    external_bank_acc_info: dict[str, Any] | None


@dataclass
class SymbolMarginInfo(_Type):
    symbol: str
    tradable_balance: float
    gross_balance: float
    buy: float
    sell: float


@dataclass
class BaseMarginInfo(_Type):
    user_pl: float
    user_swaps: float
    margin_balance: float
    margin_net: float
    margin_min: float


@dataclass
class PositionClaim(_Type):
    symbol: str
    position_status: str
    amount: float
    base_price: float
    margin_funding: float
    margin_funding_type: int
    position_id: int
    mts_create: int
    mts_update: int
    pos_type: int
    #: A number on the wire (the docs' example sends ``0``), not a string.
    collateral: float
    #: None in the docs' rest-auth-position-claim example.
    min_collateral: float | None
    #: The docs type it "JSON str" and the claim example sends a JSON
    #: string; it is passed through as sent, never parsed.
    meta: dict[str, Any] | str


@dataclass
class PositionIncreaseInfo(_Type):
    max_pos: int
    current_pos: float
    base_currency_balance: float
    tradable_balance_quote_currency: float
    tradable_balance_quote_total: float
    tradable_balance_base_currency: float
    tradable_balance_base_total: float
    funding_avail: float
    funding_value: float
    funding_required: float
    funding_value_currency: str
    funding_required_currency: str


@dataclass
class PositionIncrease(_Type):
    symbol: str
    amount: float
    base_price: float


@dataclass
class PositionHistory(_Type):
    symbol: str
    status: str
    amount: float
    base_price: float
    funding: float
    funding_type: int
    position_id: int
    mts_create: int
    mts_update: int


@dataclass
class PositionSnapshot(_Type):
    symbol: str
    status: str
    amount: float
    base_price: float
    funding: float
    funding_type: int
    position_id: int
    mts_create: int
    mts_update: int


@dataclass
class PositionAudit(_Type):
    symbol: str
    status: str
    amount: float
    base_price: float
    funding: float
    funding_type: int
    position_id: int
    mts_create: int
    mts_update: int
    #: None MEANS A MARGIN POSITION here, not "unknown" (rest-auth-positions-
    #: audit: 'null' = Margin, 1 = Derivatives); Position/PositionClaim use 0.
    type: int | None
    collateral: float
    #: None in the docs' rest-auth-positions-audit example.
    collateral_min: float | None
    meta: dict[str, Any]


@dataclass
class DerivativePositionCollateral(_Type):
    status: int


@dataclass
class DerivativePositionCollateralLimits(_Type):
    min_collateral: float
    max_collateral: float


@dataclass
class BalanceInfo(_Type):
    aum: float
    aum_net: float


@dataclass
class AccountSummary(_Type):
    """Fee rates, 30-day volume, fees, funding earnings and LEO level
    (``auth/r/summary``).

    The nested response is read by position: maker rates from ``[4][0]``,
    taker rates from ``[4][1]``, volume and fees from ``[5]``, funding
    earnings from ``[6]`` and the LEO object from ``[9]``.
    """

    maker_fee: float | None
    deriv_rebate: float | None
    taker_fee_to_crypto: float | None
    taker_fee_to_stable: float | None
    taker_fee_to_fiat: float | None
    deriv_taker_fee: float | None
    #: One object per currency plus a ``"Total (USD)"`` entry.
    trade_vol_30d: list[dict[str, Any]] | None
    fees_trading_30d: dict[str, float] | None
    fees_trading_total_30d: float | None
    funding_earnings_30d: dict[str, float] | None
    funding_earnings_total_30d: float | None
    leo_lev: int | None
    leo_amount_avg: float | None


@dataclass
class KeyPermission(_Type):
    #: account, history, orders, positions, funding, settings, wallets,
    #: withdraw, ui_withdraw or bfxpay.
    scope: str
    #: 1 when the key may read this scope, else 0.
    read: int
    #: 1 when the key may write this scope, else 0.
    write: int


@dataclass
class AuditHistory(_Type):
    """One account changelog entry (``auth/r/audit/hist``)."""

    mts_create: int
    log: str
    ip: str | None
    #: Documented as an object; the documented example sends the browser's
    #: user-agent string, so it is passed through untouched.
    user_agent: Any


@dataclass
class Alert(_Type):
    #: ``"type:pair:price"``, e.g. ``"price:tETHUSD:220"``.
    info: str
    type: str
    pair: str
    price: float
    #: Starts at 100 and drops each time the alert fires; removed at 0.
    countdown: int


@dataclass
class UserSetting(_Type):
    """One custom user setting (``auth/r/settings``)."""

    #: Matches ``/^api:[A-Za-z0-9_-]*$/``.
    key: str
    #: Whatever was stored under ``key``, passed through untouched.
    #: ``set_settings`` stores values as plain JSON, so bools, numbers and
    #: nulls written through it come back as JSON values, not as 1/0 or
    #: number strings.
    value: Any


@dataclass
class DepositAddressEntry(_Type):
    """One entry of ``auth/r/deposit/address/all``."""

    #: The address, or the tag/memo/payment ID for currencies that use one.
    address: str
    #: e.g. ``"exchange"``, ``"margin"``, ``"funding"``.
    wallet_type: str


@dataclass
class OtcOrder(_Type):
    """One historic OTC order (``auth/r/orders/otc/{symbol}/hist``)."""

    id: int
    symbol: str
    mts_create: int
    mts_update: int
    #: 1 when the user initiated the order, 0 when the counter party did.
    initiator: int
    initiator_nickname: str
    counter_party_nickname: str
    #: Positive means buy, negative means sell.
    amount: float
    price: float
    #: PENDING, CANCELED, REJECTED or COMPLETED.
    status: str
    #: Millisecond timestamp of automatic cancellation; None when absent.
    tif: int | None


@dataclass
class WalletHistory(_Type):
    """One historic wallet balance (``auth/r/wallets/hist``); the Node
    fork's ``WalletHist``."""

    wallet_type: str
    currency: str
    balance: float
    unsettled_interest: float
    available_balance: float
    mts_update: int


@dataclass
class CoreSetting(_Type):
    """One core (platform) setting (``auth/r/settings/core``); the Node
    fork's ``CoreSettings``."""

    key: str
    #: The setting's value as received (a string, number or list).
    value: Any


@dataclass
class WeightedAverages(_Type):
    """Weighted average buy and sell prices of the account's trades on one
    symbol (``auth/r/trades/calc``); the Node fork's ``WeightedAverages``.
    """

    trade_count: int
    sum_buying_spent: float
    sum_buying_amount: float
    sum_selling_spent: float
    sum_selling_amount: float
    buying_weighted_price: float
    selling_weighted_price: float
    first_trade_mts: int
    last_trade_mts: int


@dataclass
class LightningInvoicePayment(_Type):
    """One Lightning Network invoice or payment
    (``auth/r/ext/invoice/payments``)."""

    payment_hash: str
    created_at: int
    #: Optional in the docs; None when absent.
    invoice_expiry: int | None
    invoice: str
    recipient_pub_key: str
    #: Optional in the docs; None when absent.
    memo: str | None
    #: As received (Bitfinex documents no number type).
    amount: Any
    #: As received (Bitfinex documents no number type).
    bfx_amount: Any
    state: str


# endregion
