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
  orders at one price by id ascending;
* funding books (P0-P4): ``rate:amount``; bids (amount < 0) by rate
  descending, asks (amount > 0) by rate ascending. Bitfinex does not
  document funding checksums; this layout was derived from, and verified
  against, live frames (``tests/fixtures/ws_book_checksum_2026-12-04``).
  Levels at the same rate (different periods) keep the order Bitfinex sent
  them in.

Funding raw books (R0) are not supported: Bitfinex documents no checksum
for them and none was observed live.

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
from typing import Any, Final

from bfxapi._utils.financial_json import FinancialTokenDecimal

__all__ = ["ChecksumMismatch", "ManagedOrderBook", "wire_number"]

_CHECKSUM_DEPTH: Final = 25

_PRECISIONS: Final = frozenset({"P0", "P1", "P2", "P3", "P4", "R0"})

_Entry = list[Any]


@dataclass(frozen=True)
class ChecksumMismatch:
    """Payload of the ``checksum-mismatch`` event: no book data at all.

    ``expected`` is the checksum Bitfinex sent, ``computed`` the one of the
    local book; both signed 32-bit integers, as on the wire.
    """

    symbol: str
    expected: int
    computed: int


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


class ManagedOrderBook:
    """One book channel's state, kept from its snapshot and updates.

    Feed it the frames' entries exactly as decoded (``[price, count,
    amount]``, ``[order_id, price, amount]`` or ``[rate, period, count,
    amount]``), then `verify` each checksum. A client created with
    ``manage_order_books=True`` does this for every book subscription and
    emits ``checksum-mismatch``; a consumer can also drive one by hand.

    Deletions: a trading or funding level goes with ``count == 0``, a
    trading raw-book order with ``price == 0``. A deletion of an unknown
    level is ignored, as Bitfinex's own clients do.
    """

    def __init__(self, symbol: str, prec: str = "P0") -> None:
        if not symbol.startswith(("t", "f")):
            raise ValueError(
                f"Unsupported book symbol {symbol!r}: expected a trading "
                "(t...) or funding (f...) symbol."
            )

        if prec not in _PRECISIONS:
            raise ValueError(f"Unsupported book precision {prec!r}.")

        if symbol.startswith("f") and prec == "R0":
            raise ValueError(
                "Funding raw books (R0) are not supported: Bitfinex "
                "documents no checksum for them."
            )

        self.symbol, self.prec = symbol, prec

        self.__funding = symbol.startswith("f")

        self.__raw = prec == "R0"

        # Insertion-ordered: levels at one funding rate keep arrival order.
        self.__levels: dict[Any, _Entry] = {}

    def snapshot(self, entries: Iterable[Sequence[Any]]) -> None:
        """Replace the whole book with a snapshot's entries."""
        self.__levels = {}

        for entry in entries:
            self.update(entry)

    def update(self, entry: Sequence[Any]) -> None:
        """Apply one update entry: insert, replace or delete a level."""
        if self.__funding:
            # [RATE, PERIOD, COUNT, AMOUNT]
            key: Any = (entry[0], entry[1])
            deleted = entry[2] == 0
        elif self.__raw:
            # [ORDER_ID, PRICE, AMOUNT]
            key, deleted = entry[0], entry[1] == 0
        else:
            # [PRICE, COUNT, AMOUNT]
            key, deleted = entry[0], entry[1] == 0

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

        if self.__funding:
            # Python's sort is stable: equal rates keep arrival order.
            bids = sorted((e for e in levels if e[3] < 0), key=lambda e: -e[0])
            asks = sorted((e for e in levels if e[3] > 0), key=lambda e: e[0])
        elif self.__raw:
            bids = sorted(
                (e for e in levels if e[2] > 0), key=lambda e: (-e[1], e[0])
            )
            asks = sorted(
                (e for e in levels if e[2] < 0), key=lambda e: (e[1], e[0])
            )
        else:
            bids = sorted((e for e in levels if e[2] > 0), key=lambda e: -e[0])
            asks = sorted((e for e in levels if e[2] < 0), key=lambda e: e[0])

        return bids, asks

    def checksum(self) -> int:
        """The book's checksum, as Bitfinex computes it (signed int32)."""
        bids, asks = self.__sides()

        amount = 3 if self.__funding else 2

        values: list[str] = []

        for index in range(_CHECKSUM_DEPTH):
            for side in (bids, asks):
                if index < len(side):
                    values.append(wire_number(side[index][0]))
                    values.append(wire_number(side[index][amount]))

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
