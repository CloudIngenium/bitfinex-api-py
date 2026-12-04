"""The ``conf`` flags of the Bitfinex WebSocket API.

TIMESTAMP, SEQ_ALL, OB_CHECKSUM and BULK_UPDATES are from
https://docs.bitfinex.com/docs/ws-general (Configuration). DEC_S and TIME_S
are not on that page: their values are the legacy flags of bitfinex-api-node
(``WSv2.flags``). Both are refused by `resolve_conf_flags`.
"""

from collections.abc import Iterable
from enum import IntFlag


class WsConfFlag(IntFlag):
    DEC_S = 8
    TIME_S = 32
    TIMESTAMP = 32_768
    SEQ_ALL = 65_536
    OB_CHECKSUM = 131_072
    BULK_UPDATES = 536_870_912


#: Always sent: the checksum event and the managed order books need it.
CHECKSUM_FLAG = int(WsConfFlag.OB_CHECKSUM)

#: The opt-in flags the client parses correctly. TIMESTAMP and SEQ_ALL only
#: append elements after the data, and every handler reads by position.
SUPPORTED_CONF_FLAGS = int(WsConfFlag.TIMESTAMP | WsConfFlag.SEQ_ALL)


def resolve_conf_flags(conf_flags: Iterable[int] | int | None) -> int:
    """The ``flags`` value of the ``conf`` message: the checksum flag OR-ed
    with `conf_flags`. Raises ValueError for a flag the client cannot parse
    (DEC_S, TIME_S and BULK_UPDATES change the shape of the messages) and
    TypeError for a value that is not an int."""
    if conf_flags is None:
        extra = 0
    elif isinstance(conf_flags, int):
        extra = int(conf_flags)
    else:
        extra = 0
        for flag in conf_flags:
            if not isinstance(flag, int):
                raise TypeError(f"conf_flags entries must be int, got {flag!r}")
            extra |= int(flag)

    if extra < 0:
        raise ValueError(f"conf_flags must not be negative, got {extra}")

    if unsupported := extra & ~(SUPPORTED_CONF_FLAGS | CHECKSUM_FLAG):
        raise ValueError(
            f"conf_flags {unsupported} is not supported: only WsConfFlag."
            "TIMESTAMP and WsConfFlag.SEQ_ALL can be added (OB_CHECKSUM is "
            "always on). DEC_S and TIME_S turn numbers and dates into "
            "strings, and BULK_UPDATES sends several book entries per "
            "message; the client parses none of them."
        )

    return CHECKSUM_FLAG | extra
