"""Managed order books with Bitfinex checksum verification (opt-in).

Bitfinex sends ``[CHAN_ID, "cs", CHECKSUM]`` on book channels (the library
always asks for it with the ``OB_CHECKSUM`` conf flag, 131072). CHECKSUM is
the CRC-32, as a signed 32-bit integer, of the top 25 bids and the top 25
asks interleaved (bid 0, ask 0, bid 1, ask 1, ...) and joined with ``:``,
each level contributing two numbers (docs.bitfinex.com/docs/ws-websocket-
checksum):

* trading books (P0-P4): ``price:amount``; bids by price descending, asks by
  price ascending;
* trading raw books (R0): ``order_id:amount``; ordered by price as above,
  orders at one price by id ascending.

Funding books (``f...``, any precision) are not supported: Bitfinex does
not document their checksum layout, and the layout inferred from live
frames did not hold (docs/evidence/ws-book-checksum-2026-12-04.json).

The CRC covers the numbers as Bitfinex wrote them on the wire, so each one
is turned back into that text: a lossless decode keeps the token itself; a
float is formatted the way Bitfinex (JavaScript ``Number#toString``) wrote
it, e.g. ``1e-7`` and ``0.000001``, ``-500`` for ``-500.0``.
"""

import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Any, Final, Literal

from bfxapi._utils.financial_json import FinancialTokenDecimal

__all__ = ["ChecksumMismatch", "ManagedOrderBook", "wire_number"]

_CHECKSUM_DEPTH: Final = 25

_PRECISIONS: Final = frozenset({"P0", "P1", "P2", "P3", "P4", "R0"})

_Entry = list[Any]


@dataclass(frozen=True)
class ChecksumMismatch:
    """Payload of the ``checksum-mismatch`` event: no book data at all.

    ``reason="checksum"``: ``expected`` is the checksum Bitfinex sent,
    ``computed`` the one of the local book; both signed 32-bit integers, as
    on the wire. ``reason="book-error"``: the managed book failed on a
    frame and was dropped until its next snapshot; both are None. Either
    way the consumer should resync (``resubscribe``).
    """

    symbol: str
    expected: int | None
    computed: int | None
    reason: Literal["checksum", "book-error"] = "checksum"


def _js_number(value: float) -> str:
    """``value`` as JavaScript's ``Number#toString`` writes it.

    Python's ``repr`` and JavaScript both produce the shortest digit string
    that round-trips; only the layout differs (``1e-07`` vs ``1e-7``,
    ``1e+16`` vs ``10000000000000000``).
    """
    if not isfinite(value):
        raise ValueError(f"Not a finite book number: {value!r}")

    if value == 0:
        return "0"

    _, digit_tuple, exponent = Decimal(repr(abs(value))).as_tuple()

    all_digits = "".join(map(str, digit_tuple))

    digits = all_digits.rstrip("0")

    # n: where the decimal point falls, counted from the first digit.
    k, n = len(digits), len(all_digits) + int(exponent)

    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = f"{digits[:n]}.{digits[n:]}"
    elif -6 < n <= 0:
        text = f"0.{'0' * -n}{digits}"
    else:
        mantissa = digits[0] + (f".{digits[1:]}" if k > 1 else "")
        text = f"{mantissa}e{'+' if n - 1 >= 0 else '-'}{abs(n - 1)}"

    return f"-{text}" if value < 0 else text


def wire_number(value: Any) -> str:
    """The text Bitfinex sent for a decoded book number.

    A `FinancialTokenDecimal` (``lossless_financial_decode=True``) yields its
    original token unchanged; a ``str`` is taken as wire text already; an
    int is written as an int; a float, or any other Decimal (e.g. from
    ``decimal_mode``), is written the way Bitfinex writes that float.
    """
    if isinstance(value, bool):
        raise TypeError("A bool is not a book number.")

    if isinstance(value, FinancialTokenDecimal):
        return value.source_token

    if isinstance(value, str):
        return value

    if isinstance(value, int):
        return str(value)

    if isinstance(value, float | Decimal):
        return _js_number(float(value))

    raise TypeError(f"Not a book number: {type(value).__name__}")


def _as_int32(value: int) -> int:
    """A 32-bit value as a signed int32, the way Bitfinex sends `cs`."""
    value &= 0xFFFFFFFF

    return value - (1 << 32) if value >= 1 << 31 else value


def _signed_crc32(text: str) -> int:
    return _as_int32(zlib.crc32(text.encode("utf-8")))


def _numeric(value: Any) -> Any:
    """A value to compare and key on: wire text (``str``) becomes Decimal.

    The entry itself keeps the original value, so the checksum still hashes
    the token; only ordering, keying and deletion tests use this.
    """
    if isinstance(value, str):
        return Decimal(value)

    return value


class ManagedOrderBook:
    """One trading book channel's state, kept from its snapshot and updates.

    Feed it the frames' entries exactly as decoded (``[price, count,
    amount]``, or ``[order_id, price, amount]`` for a raw ``R0`` book; wire
    text ``str`` values are accepted too), then `verify` each checksum. A
    client created with ``manage_order_books=True`` does this for every
    trading book subscription and emits ``checksum-mismatch``; a consumer
    can also drive one by hand.

    Deletions: a level goes with ``count == 0``, a raw-book order with
    ``price == 0``. A deletion of an unknown level is ignored, as Bitfinex's
    own clients do.

    Funding books (``f...``) raise ValueError: Bitfinex does not document
    their checksum layout.
    """

    def __init__(self, symbol: str, prec: str = "P0") -> None:
        if symbol.startswith("f"):
            raise ValueError(
                f"Funding book {symbol!r} is not supported: Bitfinex does not "
                "document the funding checksum layout, so it cannot be "
                "verified."
            )

        if not symbol.startswith("t"):
            raise ValueError(
                f"Unsupported book symbol {symbol!r}: expected a trading "
                "(t...) symbol."
            )

        if prec not in _PRECISIONS:
            raise ValueError(f"Unsupported book precision {prec!r}.")

        self.symbol, self.prec = symbol, prec

        self.__raw = prec == "R0"

        self.__levels: dict[Any, _Entry] = {}

    def snapshot(self, entries: Iterable[Sequence[Any]]) -> None:
        """Replace the whole book with a snapshot's entries."""
        self.__levels = {}

        for entry in entries:
            self.update(entry)

    def update(self, entry: Sequence[Any]) -> None:
        """Apply one update entry: insert, replace or delete a level."""
        # [ORDER_ID, PRICE, AMOUNT] (R0) or [PRICE, COUNT, AMOUNT]: either
        # way the key is entry[0] and a zero entry[1] deletes it.
        key, deleted = _numeric(entry[0]), _numeric(entry[1]) == 0

        if deleted:
            self.__levels.pop(key, None)
        else:
            self.__levels[key] = list(entry)

    def clear(self) -> None:
        self.__levels = {}

    def __len__(self) -> int:
        return len(self.__levels)

    def bids(self) -> list[_Entry]:
        """The bids, best first (copies)."""
        return [list(entry) for entry in self.__sides()[0]]

    def asks(self) -> list[_Entry]:
        """The asks, best first (copies)."""
        return [list(entry) for entry in self.__sides()[1]]

    def copy(self) -> "ManagedOrderBook":
        clone = ManagedOrderBook(self.symbol, self.prec)

        clone.snapshot(list(self.__levels.values()))

        return clone

    def __sides(self) -> tuple[list[_Entry], list[_Entry]]:
        levels = list(self.__levels.values())

        def amount(entry: _Entry) -> Any:
            return _numeric(entry[2])

        if self.__raw:
            # By price, then order id ascending.
            def bid_key(entry: _Entry) -> Any:
                return (-_numeric(entry[1]), _numeric(entry[0]))

            def ask_key(entry: _Entry) -> Any:
                return (_numeric(entry[1]), _numeric(entry[0]))
        else:

            def bid_key(entry: _Entry) -> Any:
                return -_numeric(entry[0])

            def ask_key(entry: _Entry) -> Any:
                return _numeric(entry[0])

        bids = sorted((e for e in levels if amount(e) > 0), key=bid_key)
        asks = sorted((e for e in levels if amount(e) < 0), key=ask_key)

        return bids, asks

    def checksum(self) -> int:
        """The book's checksum, as Bitfinex computes it (signed int32)."""
        bids, asks = self.__sides()

        values: list[str] = []

        for index in range(_CHECKSUM_DEPTH):
            for side in (bids, asks):
                if index < len(side):
                    values.append(wire_number(side[index][0]))
                    values.append(wire_number(side[index][2]))

        return _signed_crc32(":".join(values))

    def verify(self, expected: int) -> ChecksumMismatch | None:
        """None when the book matches ``expected``, else the mismatch.

        ``expected`` is taken as Bitfinex sends it (signed) or as the
        library's ``checksum`` event carries it (unsigned).
        """
        expected = _as_int32(expected)

        computed = self.checksum()

        if computed == expected:
            return None

        return ChecksumMismatch(self.symbol, expected, computed)
