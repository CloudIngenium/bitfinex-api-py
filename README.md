# bitfinex-api-py

[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/bitfinex-api-py)](https://pypi.org/project/bitfinex-api-py/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![GitHub Action](https://github.com/JCBauza/bitfinex-api-py/actions/workflows/build.yml/badge.svg)

Official implementation of the [Bitfinex APIs (V2)](https://docs.bitfinex.com/docs) for `Python 3.12+`.

### Features

* Support for 75+ REST endpoints (a list of available endpoints can be found [here](https://docs.bitfinex.com/reference))
* New WebSocket client to ensure fast, secure and persistent connections
* Full support for Bitfinex notifications (including custom notifications)
* Native support for type hinting and type checking with [`mypy`](https://github.com/python/mypy)

## Installation

```console
python3 -m pip install bitfinex-api-py
```

If you intend to use mypy type hints in your project, use:
```console
python3 -m pip install bitfinex-api-py[typing]
```

---

# Quickstart

```python
from bfxapi import Client, REST_HOST

from bfxapi.types import Notification, Order

bfx = Client(
    rest_host=REST_HOST,
    api_key="<YOUR BFX API-KEY>",
    api_secret="<YOUR BFX API-SECRET>"
)

notification: Notification[Order] = bfx.rest.auth.submit_order(
    type="EXCHANGE LIMIT", symbol="tBTCUSD", amount=0.165212, price=30264.0)

order: Order = notification.data

if notification.status == "SUCCESS":
    print(f"Successful new order for {order.symbol} at {order.price}$.")

if notification.status == "ERROR":
    raise Exception(f"Something went wrong: {notification.text}")
```

On the WebSocket, the `*-req-notification` events (`on-req-notification`, `fon-req-notification`, ...) are typed `Notification[Order | None]` / `Notification[FundingOffer | None]`: `notification.data` is `None` whenever Bitfinex sends no readable DATA (typically an `ERROR`), so read `status` and `text` before `data` (see [Creating a new order](#creating-a-new-order)).

Any other account frame that does not fit its layout is skipped and logged on the `bfxapi.websocket._handlers.auth_events_handler` logger (event name, layout, frame length and cause, such as `short` or an exception class name, never its contents), and the socket keeps running. A record event (`order_new`, `funding_offer_update`, `wallet_update`, `base_margin_info`, ...) with an unreadable record is not emitted (WARNING). A snapshot (`order_snapshot`, `position_snapshot`, `wallet_snapshot`, `funding_offer_snapshot`, `funding_credit_snapshot`, `funding_loan_snapshot`) that is not a list, or has even one unreadable item, is **not emitted at all** (ERROR): a snapshot is the account's complete state, and a partial one would make an existing order, offer, credit, loan, position or wallet look absent. The `*-new`/`*-update`/`*-close` events keep arriving, but Bitfinex sends each snapshot once per connection: the dropped one is **not re-sent until the connection is re-established**, and the client reconnects only when the connection itself drops, never because a snapshot was dropped. So the client emits `snapshot-dropped` instead, with a `SnapshotDropped` that carries no account data: `snapshot` (`"fos"`), `event` (`"funding_offer_snapshot"`), `items` and `skipped` (both `None` when the stream was not a list). Resync from it, for example through the REST equivalent:

```python
import asyncio

from bfxapi.websocket import SnapshotDropped

@bfx.wss.on("snapshot-dropped")
async def on_snapshot_dropped(dropped: SnapshotDropped):
    if dropped.snapshot == "fos":
        # The REST client is blocking: keep it off the event loop.
        offers = await asyncio.to_thread(bfx.rest.auth.get_funding_offers)
        # `offers` was read before any `funding_offer_new/update/cancel` that arrives
        # during the fetch: buffer those events and re-apply them on top of `offers`,
        # or the older REST state overwrites the newer one. Reconnecting avoids the race.
        ...  # replace the bot's offer state with `offers`
    elif dropped.snapshot == "fcs":
        credits = await asyncio.to_thread(bfx.rest.auth.get_funding_credits)
        ...
    # or close and start the socket again to get every snapshot afresh.
```

## Authenticating in your account

To authenticate in your account, you must provide a valid API-KEY and API-SECRET:
```python
bfx = Client(
    [...],
    api_key=os.getenv("BFX_API_KEY"),
    api_secret=os.getenv("BFX_API_SECRET")
)
```

### Nonces: one signer per key, or one shared nonce source

Bitfinex keeps one nonce counter per API key and rejects any request whose nonce is not greater than the last one it accepted (error `10114`, raised as `bfxapi.rest.exceptions.NonceError`).
The client's REST requests and its WebSocket authentication share one process-wide monotonic nonce generator, so they never collide with each other.
Anything else that signs with the same key (your own REST or WebSocket code, another `Client` in another process) has its own counter and can collide with them.

Either use **one API key per process**, or inject **one shared, monotonic, thread-safe `nonce_provider`** into every component that signs with that key:

```python
bfx = Client(
    [...],
    api_key=os.getenv("BFX_API_KEY"),
    api_secret=os.getenv("BFX_API_SECRET"),
    nonce_provider=shared_nonce_source,  # () -> int, strictly increasing
)
```

A provider must always return a value above any nonce the key has already used, not only above its own last value.
The default generator issues microsecond nonces (about `1.7e15`), so switching a key that has already signed with it to a millisecond provider fails every signed call with `10114` until the provider catches up.

A stale nonce surfaces differently per transport: on REST it raises `bfxapi.rest.exceptions.NonceError`; on WebSocket, Bitfinex rejects the auth message and the client raises `bfxapi.exceptions.InvalidCredentialError` ("Can't authenticate…").

If the provider raises or returns anything but a positive `int`, the call fails with `bfxapi.exceptions.NonceProviderError` before anything is signed.
On REST, nothing is sent to Bitfinex.
On WebSocket, the socket has already connected and the `open` event has fired; only the auth message is held back.
The error also ends the WebSocket client for good: it is not an error the client reconnects on, so `start()` raises it.

### Warning

Remember to not share your API-KEYs and API-SECRETs with anyone. \
Everyone who owns one of your API-KEYs and API-SECRETs will have full access to your account. \
We suggest saving your credentials in a local `.env` file and accessing them as environment variables.

_Revoke your API-KEYs and API-SECRETs immediately if you think they might have been stolen._

> **NOTE:** A guide on how to create, edit and revoke API-KEYs and API-SECRETs can be found [here](https://support.bitfinex.com/hc/en-us/articles/115003363429-How-to-create-and-revoke-a-Bitfinex-API-Key).

## Next

* [WebSocket client documentation](#websocket-client-documentation)
    - [Advanced features](#advanced-features)
    - [Examples](#examples)
* [How to contribute](#how-to-contribute)

---

# WebSocket client documentation

1. [Instantiating the client](#instantiating-the-client)
    * [Authentication](#authentication)
2. [Running the client](#running-the-client)
    * [Closing the connection](#closing-the-connection)
3. [Subscribing to public channels](#subscribing-to-public-channels)
    * [Unsubscribing from a public channel](#unsubscribing-from-a-public-channel)
    * [Setting a custom `sub_id`](#setting-a-custom-sub_id)
4. [Listening to events](#listening-to-events)

### Advanced features
* [Using custom notifications](#using-custom-notifications)

### Examples
* [Creating a new order](#creating-a-new-order)

## Instantiating the client

```python
bfx = Client(wss_host=PUB_WSS_HOST)
```

`Client::wss` contains an instance of `BfxWebSocketClient` (core implementation of the WebSocket client). \
The `wss_host` argument is used to indicate the URL to which the WebSocket client should connect. \
The `bfxapi` package exports 2 constants to quickly set this URL:

Constant | URL | When to use
:--- | :--- | :---
WSS_HOST | wss://api.bitfinex.com/ws/2 | Suitable for all situations, supports authentication.
PUB_WSS_HOST | wss://api-pub.bitfinex.com/ws/2 | For public uses only, doesn't support authentication.

PUB_WSS_HOST is recommended over WSS_HOST for applications that don't require authentication.

> **NOTE:** The `wss_host` parameter is optional, and the default value is WSS_HOST.

### Authentication

To learn how to authenticate in your account, have a look at [Authenticating in your account](#authenticating-in-your-account).

If authentication is successful, the client will emit the `authenticated` event. \
All operations that require authentication will fail if run before the emission of this event. \
The `data` argument contains information about the authentication, such as the `userId`, the `auth_id`, etc...

```python
@bfx.wss.on("authenticated")
def on_authenticated(data: Dict[str, Any]):
    print(f"Successful login for user <{data['userId']}>.")
```

`data` can also be useful for checking if an API-KEY has certain permissions:

```python
@bfx.wss.on("authenticated")
def on_authenticated(data: Dict[str, Any]):
    if not data["caps"]["orders"]["read"]:
        raise Exception("This application requires read permissions on orders.")

    if not data["caps"]["positions"]["write"]:
        raise Exception("This application requires write permissions on positions.")
```

## Running the client

The client can be run using `BfxWebSocketClient::run`:
```python
bfx.wss.run()
```

If an event loop is already running, users can start the client with `BfxWebSocketClient::start`:
```python
await bfx.wss.start()
```

If the client succeeds in connecting to the server, it will emit the `open` event. \
This is the right place for all bootstrap activities, such as subscribing to public channels. \
To learn more about events and public channels, see [Listening to events](#listening-to-events) and [Subscribing to public channels](#subscribing-to-public-channels).

```python
@bfx.wss.on("open")
async def on_open():
    await bfx.wss.subscribe("ticker", symbol="tBTCUSD")
```

### Closing the connection

Users can close the connection with the WebSocket server using `BfxWebSocketClient::close`:
```python
await bfx.wss.close()
```

A custom [close code number](https://www.iana.org/assignments/websocket/websocket.xhtml#close-code-number), along with a verbose reason, can be given as parameters:
```python
await bfx.wss.close(code=1001, reason="Going Away")
```

After closing the connection, the client will emit the `disconnected` event:
```python
@bfx.wss.on("disconnected")
def on_disconnected(code: int, reason: str):
    if code == 1000 or code == 1001:
        print("Closing the connection without errors!")
```

## Subscribing to public channels

Users can subscribe to public channels using `BfxWebSocketClient::subscribe`:
```python
await bfx.wss.subscribe("ticker", symbol="tBTCUSD")
```

On each successful subscription, the client will emit the `subscribed` event:
```python
@bfx.wss.on("subscribed")
def on_subscribed(subscription: subscriptions.Subscription):
    if subscription["channel"] == "ticker":
        print(f"{subscription['symbol']}: {subscription['sub_id']}") # tBTCUSD: f2757df2-7e11-4244-9bb7-a53b7343bef8
```

### Refused subscriptions

Bitfinex refuses a subscribe it cannot serve (an unknown symbol, code `10300`; a duplicate, code `10301`) with an `error` frame that echoes the `subId` ([captured 2026-12-04](docs/evidence/ws-subscribe-error-2026-12-04.json)). The client drops that subscription, logs it at ERROR and emits a `SubscriptionRejectedError` (with `sub_id`, `channel`, `code` and `msg`) on the `error` event; the client's default `error` listener also logs it at CRITICAL. A refused subscription is never resent on a reconnect. After a refusal its `sub_id` is no longer known: `unsubscribe` and `resubscribe` raise `UnknownSubscriptionError`, and the id can be reused. This applies whether or not the packet watchdog is on.

### Unsubscribing from a public channel

It is possible to unsubscribe from a public channel at any time. \
Unsubscribing from a public channel prevents the client from receiving any more data from it. \
This can be done using `BfxWebSocketClient::unsubscribe`, and passing the `sub_id` of the public channel you want to unsubscribe from:

```python
await bfx.wss.unsubscribe(sub_id="f2757df2-7e11-4244-9bb7-a53b7343bef8")
```

### Setting a custom `sub_id`

The client generates a random `sub_id` for each subscription. \
These values must be unique, as the client uses them to identify subscriptions. \
However, it is possible to force this value by passing a custom `sub_id` to `BfxWebSocketClient::subscribe`:

```python
await bfx.wss.subscribe("candles", key="trade:1m:tBTCUSD", sub_id="507f1f77bcf86cd799439011")
```

## Listening to events

Whenever the WebSocket client receives data, it will emit a specific event. \
Users can either ignore those events or listen for them by registering callback functions. \
These callback functions can also be asynchronous; in fact the client fully supports coroutines ([`asyncio`](https://docs.python.org/3/library/asyncio.html)).

To add a listener for a specific event, users can use the decorator `BfxWebSocketClient::on`:
```python
@bfx.wss.on("candles_update")
def on_candles_update(sub: subscriptions.Candles, candle: Candle):
    print(f"Candle update for key <{sub['key']}>: {candle}")
```

The same can be done without using decorators:
```python
bfx.wss.on("candles_update", callback=on_candles_update)
```

### Heartbeats

Bitfinex sends `[CHANNEL_ID, "hb"]` on every channel every 15 seconds ([docs, "Heartbeating"](https://docs.bitfinex.com/docs/ws-general)). \
The client emits each one as the `heartbeat` event, so an application can watch the liveness of a channel. \
The listener receives the channel's subscription, or `None` for the account channel (channel 0). \
Heartbeats never reach the other events, and registering no listener changes nothing:
```python
@bfx.wss.on("heartbeat")
def on_heartbeat(sub: subscriptions.Subscription | None):
    print("account channel alive" if sub is None else f"{sub['sub_id']} alive")
```

### Packet watchdog: reconnecting a silent connection

A dead TCP flow or a half-open socket is already handled without it: the client and every bucket call `websockets.asyncio.client.connect()` with its defaults, so websockets' keepalive (`ping_interval=20`, `ping_timeout=20` in websockets 17.x) turns a peer that stops answering pings into a dropped connection, and a reconnect, within about 40 s. \
The watchdog covers the narrower case keepalive cannot see: an application-level stall, where TCP and the WebSocket pings still work but Bitfinex stops sending data and heartbeats. \
`packet_watchdog_delay` (seconds, on `Client` or `BfxWebSocketClient`; `None`, the default, turns it off) treats a connection that delivered **no frame of any kind, heartbeats included**, for that long as lost:
```python
bfx = Client(api_key=API_KEY, api_secret=API_SECRET, packet_watchdog_delay=60)
```
- **What is watched:** the client's own socket when the client has credentials (the account channel heartbeats), and every subscription bucket socket that holds at least one subscription. An unauthenticated client's own socket carries no traffic once it has said hello, so it is not watched.
- **What happens when it fires:** a WARNING names the delay, the socket's TCP connection is dropped at once, and the client takes the path a dropped socket takes: the same reconnect and backoff, `open` and `authenticated` again (no `disconnected`), every snapshot re-sent, and every `confirm=True` write still waiting fails with `WriteOutcomeUnknownError` (`reason="connection_closed"`), never resent. A silent bucket is reconnected by its supervisor and resubscribes. The silence does not count as uptime, so a connection that keeps going silent never resets the backoff.
- **Choosing the delay:** Bitfinex sends a heartbeat about every 15 s; use 60 s or more. A delay below 30 s (twice the heartbeat) is accepted but logs a WARNING when the client is built, since a healthy connection can then be reconnected between two heartbeats. Zero, a negative number, NaN, infinity or a non-number raises `ValueError`/`TypeError` when the client is built.
- **Limits:** the watchdog is per connection, not per channel: one channel that goes quiet while another on the same bucket socket keeps talking is not detected (watch the `heartbeat` event for that). Sequence-number auditing (Bitfinex's `SEQ_ALL` flag, `seqAudit` in bitfinex-api-node) is not implemented.
- **Known unknown:** whether Bitfinex keeps sending heartbeats during a maintenance window (info `20060` to `20061`) is not confirmed. If it does not, a window longer than the delay makes the watchdog reconnect during maintenance.
- **Refused subscriptions** are dropped, so a bucket that holds only refused subscriptions is not watched (see [Refused subscriptions](#refused-subscriptions)).

### Managed order books and checksums

The client always asks Bitfinex for book checksums (`conf` flag `131072`, `OB_CHECKSUM`) and passes each one on as the `checksum` event. With `manage_order_books=True` (on `Client` or `BfxWebSocketClient`; off by default, and then nothing changes) it also keeps every **trading** book subscription locally and checks it against each checksum:
```python
import time

bfx = Client(manage_order_books=True)

RESYNC_EVERY = 30.0  # seconds: at most one resync per subscription
last_resync: dict[str, float] = {}

@bfx.wss.on("checksum-mismatch")
async def on_checksum_mismatch(subscription, mismatch):
    # mismatch: ChecksumMismatch(symbol, expected, computed, reason), no book data
    sub_id, now = subscription["sub_id"], time.monotonic()
    if now - last_resync.get(sub_id, float("-inf")) < RESYNC_EVERY:
        return  # a resync is already under way, or the book keeps diverging
    last_resync[sub_id] = now
    await bfx.wss.resubscribe(sub_id)

book = bfx.wss.get_order_book(sub_id)  # a copy: .bids(), .asks(), .checksum()
```
The debounce matters: `checksum-mismatch` fires on every checksum that disagrees (about every 1–3 s on a busy pair), and the checksums that arrive before the resubscription's snapshot disagree too. A resync on every one would unsubscribe and resubscribe the channel over and over. A book that keeps diverging would also keep the connection churning, so cap it and alert instead.
- **Books:** trading books, `P0`-`P4` and raw `R0`. Deletions: a level with `count == 0`, a raw order with `price == 0`. Each snapshot replaces the book, so `resubscribe` (or a reconnection) resyncs it.
- **On a mismatch:** a WARNING is logged and `checksum-mismatch` fires (`reason="checksum"`), on every checksum that disagrees, until the consumer resyncs; the `checksum` event is still delivered. The client never resubscribes or reconnects by itself.
- **If the book itself fails on a frame** (an entry it cannot read): an ERROR with the traceback is logged, the book is dropped until its next snapshot, and `checksum-mismatch` fires with `reason="book-error"` (`expected` and `computed` are `None`). The frame's usual events are still delivered and the socket stays up.
- **Exact numbers:** Bitfinex hashes its numbers as it wrote them (`1e-8`, `0.00000327`, `1760711561.6837175`), so the book rebuilds that text: the original token with `lossless_financial_decode=True`, else the float written the way Bitfinex writes it. Verified against real frames in every decode mode (`tests/fixtures/ws_book_checksum_2026-12-04`, `docs/evidence/ws-book-checksum-2026-12-04.json`).
- **Standalone:** `bfxapi.websocket.ManagedOrderBook(symbol, prec)` can be fed by hand (`snapshot(entries)`, `update(entry)`, `verify(cs)` returns `None` or a `ChecksumMismatch`). Entries may hold wire text (`str`); they are ordered by their numeric value and hashed as written.
- **Limits:** **funding books (`f...`, any precision) are not managed**: a WARNING says so once per subscription, no `checksum-mismatch` fires for them, and `ManagedOrderBook("fUSD")` raises `ValueError`. Bitfinex does not document the funding checksum layout, and the one inferred from live frames (`rate:amount`, levels keyed by rate and period) failed review against more live data. On `P4` books, a bid and an ask at the same rate and period collapse into one level (0/9 and 0/15 checksums matched). Levels at an equal rate that an update inserts land in an order the book cannot predict (12 of 13 such checksums mismatched). Only snapshot-only ties had matched. `resubscribe` keeps the `sub_id`, and `t_book_snapshot` fires once per `sub_id`, so a resync rebuilds the managed book but does not re-emit the snapshot event.

## Extra `conf` flags (timestamps, sequence numbers)

The checksum flag is always sent. `conf_flags` (on `Client` or `BfxWebSocketClient`) adds more to the same `conf` message of every public connection and reconnection:
```python
from bfxapi import Client
from bfxapi.websocket import WsConfFlag

bfx = Client(conf_flags=[WsConfFlag.TIMESTAMP, WsConfFlag.SEQ_ALL])
```
Without it the payload is unchanged (`flags: 131072`). Only `TIMESTAMP` and `SEQ_ALL` are accepted: they append elements after the data, which the handlers ignore (the timestamp and sequence number are not exposed as event fields). `BULK_UPDATES` (several book entries per message, which the book handlers would read as a snapshot), `DEC_S` and `TIME_S` (numbers and dates as strings) change the message shape, so they raise `ValueError`.

## Positions: `None` means "not recalculated yet"

A `Position` (REST `get_positions`, WS `position_snapshot`/`position_new`/`position_update`/`position_close`) may carry `pl`, `pl_perc`, `price_liq` and `leverage` as `None`. \
Bitfinex sends them `null` while it has not recalculated them, typically on the update right after a fill ([ws-auth-positions](https://docs.bitfinex.com/reference/ws-auth-positions): PRICE_LIQ is "'null' if the value is not updated yet"; PL, PL_PERC and LEVERAGE arrive `null` the same way). \
`leverage` is documented for derivative positions only: on a margin position it may stay `None` on every update, so do not wait for it. \
The client keeps `None` in every decoding mode (default, `decimal_mode`, `lossless_financial_decode`). \
**Never read it as 0**: doing so erases the position's P/L for that update and can trip false risk breaches. Carry the last known value forward, or send `calc` with `position_<SYMBOL>` to get a recalculated update.

## REST `limit` maxima

A REST reader that takes `limit` lowers a value above the maximum its docs page states (e.g. 2500 for `get_ledgers`, 10000 for `get_t_trades`) to that maximum. \
The first time this happens for a method, the client issues a `bfxapi.rest.exceptions.LimitClampedWarning` that names the docs page; filter it with the `warnings` module. \
A value that is not a finite number is sent unchanged. \
Since the client sends the documented maximum, a pagination loop that stops on a short page must compare the returned length against that maximum (or against `min(limit, maximum)`), not against the `limit` it asked for.

## REST `calc` readers: the "nothing" answer

Bitfinex answers `calc/trade/avg` with `[0, 0]` for an unknown symbol or an empty book, and `calc/fx` with `[null]` for an unknown or lowercase currency code, both with HTTP 200 and no error. \
`get_trading_market_average_price`, `get_funding_market_average_price` and `get_fx_rate` still return that value, and issue a `bfxapi.rest.exceptions.EmptyCalcReplyWarning`; filter it with the `warnings` module. \
Check `amount` (what the book can fill, which can be less than asked) before using an average, and `current_rate` for `None`.

## Travel Rule: choosing the receiving VASP

`bfx.rest.public.get_vasps()` (public `GET /v2/ext/vasps`) lists the virtual asset service providers Bitfinex knows, as `Vasp(id, name)`. \
`id` is the provider's DID: pass it as `vasp_did`, and `name` as `vasp_name`, to `bfx.rest.auth.submit_wallet_withdrawal`. \
A row without a string `id` and `name` is skipped with a `UserWarning`, so the list can miss a provider. \
A reply that is not a list, or a non-empty list in which no row is valid, raises `UnexpectedReplyError` (a `ValueError`); its `raw` holds the reply.

```python
vasp = next(v for v in bfx.rest.public.get_vasps() if v.name == "Kraken")

bfx.rest.auth.submit_wallet_withdrawal(
    "exchange", "bitcoin", address, "0.01",
    travel_rule_tos=True, vasp_did=vasp.id, vasp_name=vasp.name,
    beneficiary_self=True,
)
```

## Several order operations in one input (`ox_multi`)

**Requires user authentication.**

`bfx.wss.inputs.submit_order_multi` sends 1 to 75 `(op, params)` pairs as one `ox_multi` input, like `bfx.rest.auth.submit_order_multi`: \
`"on"` submits an order, `"oc"` cancels one, `"oc_multi"` cancels many and `"ou"` updates one. \
An empty batch, more than 75 ops, an unknown op or params that are not a mapping raise `ValueError` and send nothing. \
Each op is confirmed or refused by its own `n` notification and order events; the call returning only means the frame was sent.

```python
await bfx.wss.inputs.submit_order_multi([
    ("on", {"type": "EXCHANGE LIMIT", "symbol": "tBTCUSD", "amount": "0.1", "price": "30000"}),
    ("oc", {"id": 123456}),
    ("ou", {"id": 654321, "price": "31000"}),
])
```

## Waiting for Bitfinex's answer to a write (`confirm=True`)

**Requires user authentication.**

By default every input returns as soon as its frame is sent, and Bitfinex answers it later with an `n` notification (`on-req`, `ou-req`, `oc-req`, `fon-req`, `foc-req`). \
`update_order` (REST and WS) also takes `meta` (e.g. `{"make_visible": 1}`), sent as the order's `meta` object and left out when `None` ([rest-auth-update-order](https://docs.bitfinex.com/reference/rest-auth-update-order)). \
`submit_order`, `update_order`, `cancel_order`, `submit_funding_offer` and `cancel_funding_offer` also take `confirm=True` (and `confirm_timeout`, 30 seconds by default). The call then waits for the notification that answers this write:

* `SUCCESS`: it returns the `Notification` (`Notification[Order]` or `Notification[FundingOffer]`).
* `ERROR` or `FAILURE` (any case): it raises `bfxapi.websocket.exceptions.WebSocketRefusedWriteError`, a `bfxapi.rest.RefusedWriteError` with the same attributes (`text`, `notification_status`, `order_gone`...).
* any other status (`INFO`, `PENDING`, empty, missing...): it raises `WriteOutcomeUnknownError` with `reason="unexpected_status"`; its `status` and `raw` attributes carry what arrived.
* no answer within `confirm_timeout` (`reason="timeout"`), or the socket closes or drops first, or the send itself raises a connection-closed error, since the frame may already be on the wire (`reason="connection_closed"`): it raises `WriteOutcomeUnknownError` (a `NetworkError` with `outcome_unknown=True`, never `retryable`). Bitfinex may or may not have applied the write: reconcile instead of resending. Its `id` attribute, or its `cid` and `cid_dates`, name what to look for: reconcile a cid on every date in `cid_dates` (an order sent within 300 seconds of 00:00 UTC may be filed under the adjacent date too; `cid_date` stays the send date). The client never resends a write. Anything else the send raises (`ActionRequiresAuthentication`, `ConnectionNotOpen`...) is raised unchanged, as without `confirm`.

```python
from bfxapi.websocket.exceptions import WebSocketRefusedWriteError, WriteOutcomeUnknownError

try:
    notification = await bfx.wss.inputs.submit_order(
        type="EXCHANGE LIMIT", symbol="tBTCUSD", amount="0.1", price="30000",
        cid=1733300000000, confirm=True)
    print(notification.data.id)
except WebSocketRefusedWriteError as error:
    print(f"Refused: {error.text}")
except WriteOutcomeUnknownError as error:
    print(f"Unknown: reconcile cid {error.cid} on each of {error.cid_dates}")
```

How an answer is matched to its write:

| Write | Notification | Matched on |
|---|---|---|
| `submit_order` | `on-req` | the order's `cid` (generated, from epoch milliseconds, when none is given), the UTC date of its creation time (either date near midnight) and, when the notification carries them, the symbol and the original amount (8 decimals) |
| `update_order` | `ou-req` | the order `id` |
| `cancel_order` | `oc-req` | the order `id`, or `cid` plus `cid_date` (one of them is required) |
| `submit_funding_offer` | `fon-req` | symbol, type, period, amount (8 decimals) and, except for `FRRDELTA*` offers, the rate (8 decimals; a lone 5-significant-digit match also counts) |
| `cancel_funding_offer` | `foc-req` | the offer `id` |

A notification that names no pending write, or carries no order or offer data, settles nothing (a refusal like that ends in the timeout). \
Limits: Bitfinex sends an account's notifications to all of its sessions, so an update or cancel of the same id, or an identical funding offer, made over REST or another socket at the same time can answer a waiting write. \
`fon-req` carries no client id: two identical offers in flight settle oldest first, and with `confirm=True` a LIMIT rate with more than 8 decimals raises `FundingOfferParameterError` and sends nothing. \
A socket authenticated with a `filters` list that lacks `"notify"` raises `ValueError` for `confirm=True` and sends nothing: the answer would never arrive. \
`submit_order_multi`, `cancel_order_multi` and `calc` take no `confirm`.

# Advanced features

## Using custom notifications

**Using custom notifications requires user authentication.**

Users can send custom notifications using `BfxWebSocketClient::notify`:
```python
await bfx.wss.notify({ "foo": 1 })
```

Any data can be sent along with a custom notification.

Custom notifications are broadcast by the server on all user's open connections. \
So, each custom notification will be sent to every online client of the current user. \
Whenever a client receives a custom notification, it will emit the `notification` event:
```python
@bfx.wss.on("notification")
def on_notification(notification: Notification[Any]):
    print(notification.data) # { "foo": 1 }
```

# Examples

## Creating a new order

```python
import os

from bfxapi import Client, WSS_HOST

from bfxapi.types import Notification, Order

bfx = Client(
    wss_host=WSS_HOST,
    api_key=os.getenv("BFX_API_KEY"),
    api_secret=os.getenv("BFX_API_SECRET")
)

@bfx.wss.on("authenticated")
async def on_authenticated(_):
    await bfx.wss.inputs.submit_order(
        type="EXCHANGE LIMIT", symbol="tBTCUSD", amount=0.165212, price=30264.0)

@bfx.wss.on("order_new")
def on_order_new(order: Order):
    print(f"Successful new order for {order.symbol} at {order.price}$.")

@bfx.wss.on("on-req-notification")
def on_notification(notification: Notification[Order | None]):
    # Read status and text first: data is None when Bitfinex sends no
    # readable DATA, which is typical of an ERROR.
    if notification.status == "ERROR":
        raise Exception(f"Something went wrong: {notification.text}")

bfx.wss.run()
```

On every `*-req-notification` event (`on-req`, `ou-req`, `oc-req`, `fon-req`, `foc-req`), `notification.data` is `None` when Bitfinex sends no readable DATA, typically with an `ERROR` status; `mts`, `type` and `status` are always set; `text` is `None` when Bitfinex sends none, as on many `SUCCESS` replies (e.g. a funding-offer cancel). Such a notification is still emitted, never dropped. DATA that is present but unreadable logs a WARNING, and a `SUCCESS` with unreadable DATA logs an ERROR (the order or offer exists, but untyped). These messages go to the standard-library logger `bfxapi.websocket._handlers.auth_events_handler` (configure it through the root `logging` hierarchy), not to the client's own `logger`.

---

# How to contribute

All contributions are welcome! :D

A guide on how to install and set up `bitfinex-api-py`'s source code can be found [here](#installation-and-setup). \
Before opening any pull requests, please have a look at [Before Opening a PR](#before-opening-a-pr). \
Contributors must uphold the [Contributor Covenant code of conduct](https://github.com/JCBauza/bitfinex-api-py/blob/master/CODE_OF_CONDUCT.md).

### Index

1. [Installation and setup](#installation-and-setup)
    * [Cloning the repository](#cloning-the-repository)
    * [Installing the dependencies](#installing-the-dependencies)
    * [Set up the pre-commit hooks (optional)](#set-up-the-pre-commit-hooks-optional)
2. [Before opening a PR](#before-opening-a-pr)
    * [Tip](#tip)
3. [License](#license)

## Installation and setup

A brief guide on how to install and set up the project in your Python 3.12+ environment.

### Cloning the repository

```console
git clone https://github.com/JCBauza/bitfinex-api-py.git
```

### Installing the dependencies

```console
python3 -m pip install -e ".[dev]"
```

This installs the package in editable mode along with all development dependencies, including [mypy](https://github.com/python/mypy), [ruff](https://github.com/astral-sh/ruff), [pytest](https://github.com/pytest-dev/pytest), and [pre-commit](https://github.com/pre-commit/pre-commit).

All done, your Python 3.12+ environment should now be able to run `bitfinex-api-py`'s source code.

### Set up the pre-commit hooks (optional)

**Do not skip this paragraph if you intend to contribute to the project.**

This repository includes a pre-commit configuration file that runs [ruff](https://github.com/astral-sh/ruff) for both linting and formatting.

To set up pre-commit use:
```console
python3 -m pre-commit install
```

This will ensure that ruff is run on each git commit.

[Visit this page to learn more about git hooks and pre-commit.](https://pre-commit.com/#introduction)

#### Manually triggering the pre-commit hooks

You can also manually trigger the execution of all hooks with:
```console
python3 -m pre-commit run --all-files
```

## Before opening a PR

**We won't accept your PR or we'll request changes if the following requirements aren't met.**

Wheter you're submitting a bug fix, a new feature or a documentation change, you should first discuss it in an issue.

You must be able to check off all tasks listed in [PULL_REQUEST_TEMPLATE](https://raw.githubusercontent.com/JCBauza/bitfinex-api-py/master/.github/PULL_REQUEST_TEMPLATE.md) before opening a pull request.

### Tip

Setting up the project's pre-commit hooks will help automate this process ([more](#set-up-the-pre-commit-hooks-optional)).

## License

```
Copyright 2023 Bitfinex

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```
