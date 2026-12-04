from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from bfxapi._utils.logging import ColorLogger
from bfxapi.exceptions import IncompleteCredentialError
from bfxapi.rest import BfxRestInterface
from bfxapi.rest._interfaces.rest_auth_endpoints import (
    DEFAULT_REFUSED_WRITES,
    RefusedWrites,
)
from bfxapi.websocket import BfxWebSocketClient

if TYPE_CHECKING:
    from bfxapi.websocket._client.bfx_websocket_client import _Credentials

REST_HOST = "https://api.bitfinex.com/v2"
WSS_HOST = "wss://api.bitfinex.com/ws/2"

PUB_REST_HOST = "https://api-pub.bitfinex.com/v2"
PUB_WSS_HOST = "wss://api-pub.bitfinex.com/ws/2"


class Client:
    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        *,
        rest_host: str = REST_HOST,
        wss_host: str = WSS_HOST,
        filters: list[str] | None = None,
        timeout: int | None = 60 * 15,
        log_filename: str | None = None,
        decimal_mode: bool = False,
        lossless_financial_decode: bool = False,
        dms: int | None = None,
        nonce_provider: Callable[[], int] | None = None,
        refused_writes: RefusedWrites = DEFAULT_REFUSED_WRITES,
        packet_watchdog_delay: float | None = None,
        manage_order_books: bool = False,
        conf_flags: Iterable[int] | int | None = None,
    ) -> None:
        """
        Args:
            decimal_mode: Parse monetary fields as Decimal. Applies to this
                client only; other Client instances keep their own mode.
            dms: Dead-man switch flag for the authenticated WebSocket
                (Bitfinex accepts 4: cancel all orders when the socket
                closes). Sent on every (re)authentication.
            nonce_provider: A callable returning the next nonce, a positive
                int, for every signed REST request and every WebSocket
                authentication of this client. Bitfinex keeps one nonce
                counter per API key and rejects a nonce that is not greater
                than the last one it accepted (error 10114, `NonceError`).
                With None (the default), REST and WebSocket share one
                process-wide monotonic microsecond generator, which is
                enough when this library is the only signer of the key.
                Use one API key per process, or pass the same shared,
                monotonic, thread-safe provider to every component that
                signs with the key (this client, your own REST or WebSocket
                code, other clients). If the provider raises or returns
                anything but a positive int, the call fails with
                `bfxapi.exceptions.NonceProviderError` before anything is
                signed or sent.
            refused_writes: What a REST write (``client.rest.auth``)
                answered HTTP 200 with a notification whose STATUS is
                ERROR or FAILURE does. ``"raise_except_cancel"`` (the
                default): it raises
                `bfxapi.rest.exceptions.RefusedWriteError`, except the
                cancels (order, funding-offer and recurring algo-order
                cancels, and a cancel-only `submit_order_multi`), which
                return the reply (an id already gone answers ERROR): every
                cancel refusal returns, as in bfx-api-node-rest#209.
                ``"raise"``: the cancels raise too, and the error's
                ``order_gone`` (only on the raised error) tells a gone id
                apart. ``"return"``: every write returns its reply (the
                Notification, or the raw reply for the ``ext/*`` writes),
                as before. The WebSocket is not affected.
            packet_watchdog_delay: Seconds without a single WebSocket frame
                (heartbeats included) after which the connection is treated
                as lost and reconnected exactly like a dropped socket. None
                (the default) turns the watchdog off. See
                `BfxWebSocketClient` for what is watched; 60 or more is
                recommended (Bitfinex heartbeats every ~15 s), and below 30
                a WARNING is logged.
            manage_order_books: Keep every book subscription locally and
                check it against Bitfinex's checksums; a mismatch emits
                ``checksum-mismatch`` (resync with ``wss.resubscribe``).
                False (the default) changes nothing. See
                `BfxWebSocketClient`.
            conf_flags: Extra WebSocket ``conf`` flags (`WsConfFlag`
                TIMESTAMP, SEQ_ALL); the checksum flag is always on. See
                `BfxWebSocketClient`.
        """
        if nonce_provider is not None and not callable(nonce_provider):
            raise TypeError(
                "nonce_provider must be a callable returning an int, "
                f"got {type(nonce_provider).__name__}."
            )
        if lossless_financial_decode and decimal_mode:
            # Two decoders for the same numbers: the lossless one would win
            # and `decimal_mode` would be dropped without a word.
            raise ValueError(
                "decimal_mode and lossless_financial_decode are mutually "
                "exclusive; lossless_financial_decode already yields Decimal."
            )

        # Per client, never process-wide: a lossless client already yields
        # Decimal from the decoder, so it opts out of the legacy conversion.
        scoped_decimal_mode = decimal_mode and not lossless_financial_decode

        credentials: _Credentials | None = None

        if api_key and api_secret:
            credentials = {
                "api_key": api_key,
                "api_secret": api_secret,
                "filters": filters,
            }
            if dms is not None:
                credentials["dms"] = dms
        elif api_key:
            raise IncompleteCredentialError(
                "You must provide both API-KEY and API-SECRET (missing API-KEY)."
            )
        elif api_secret:
            raise IncompleteCredentialError(
                "You must provide both API-KEY and API-SECRET (missing API-SECRET)."
            )

        self.rest = BfxRestInterface(
            rest_host,
            api_key,
            api_secret,
            lossless_financial_decode=lossless_financial_decode,
            decimal_mode=scoped_decimal_mode,
            nonce_provider=nonce_provider,
            refused_writes=refused_writes,
        )

        logger = ColorLogger("bfxapi", level="INFO")

        if log_filename:
            logger.register(filename=log_filename)

        self.wss = BfxWebSocketClient(
            wss_host,
            credentials=credentials,
            timeout=timeout,
            logger=logger,
            lossless_financial_decode=lossless_financial_decode,
            decimal_mode=scoped_decimal_mode,
            nonce_provider=nonce_provider,
            packet_watchdog_delay=packet_watchdog_delay,
            manage_order_books=manage_order_books,
            conf_flags=conf_flags,
        )
