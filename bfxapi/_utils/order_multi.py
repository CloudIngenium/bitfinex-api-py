"""Order multi-op validation shared by REST and WebSocket.

REST ``auth/w/order/multi`` and the WebSocket ``ox_multi`` input take the
same batch: 1 to 75 ``[op, params]`` pairs, op one of ``on``/``oc``/
``oc_multi``/``ou`` (rest-auth-order-multi, ws-auth-input-order-multi-op).
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args

OrderMultiOp = Literal["on", "oc", "oc_multi", "ou"]

ORDER_MULTI_OPS: frozenset[str] = frozenset(get_args(OrderMultiOp))

# "Max 75 operations per request" (rest-auth-order-multi and
# ws-auth-input-order-multi-op).
ORDER_MULTI_MAX_OPS = 75


def order_multi_ops(
    method: str, ops: Sequence[tuple[OrderMultiOp, Mapping[str, Any]]]
) -> list[list[Any]]:
    """``ops`` as the wire's ``[[op, {params}], ...]`` list.

    Raises ValueError, naming ``method``, before anything is sent when the
    batch is empty or over 75 ops, an op is unknown or its params are not
    a mapping. Each mapping is copied into a dict: the JSON encoder adapts
    dicts and lists only.
    """
    if not 1 <= len(ops) <= ORDER_MULTI_MAX_OPS:
        raise ValueError(
            f"{method} takes 1 to {ORDER_MULTI_MAX_OPS} ops, got {len(ops)}"
        )
    for name, params in ops:
        if name not in ORDER_MULTI_OPS:
            raise ValueError(
                f"{method}: unknown op {name!r}; expected one "
                f"of {sorted(ORDER_MULTI_OPS)}"
            )
        if not isinstance(params, Mapping):
            raise ValueError(
                f"{method}: op {name!r} params must be a "
                f"mapping, got {type(params).__name__}"
            )
    return [[name, dict(params)] for name, params in ops]
