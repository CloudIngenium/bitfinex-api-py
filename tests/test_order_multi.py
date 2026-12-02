from types import MappingProxyType
from typing import Any

import pytest

from bfxapi._utils.order_multi import (
    ORDER_MULTI_CANCEL_OPS,
    ORDER_MULTI_MAX_OPS,
    ORDER_MULTI_OPS,
    order_multi_ops,
)

_METHOD = "some_method"


@pytest.mark.parametrize(
    ("ops", "wire"),
    [
        ([("on", {"type": "LIMIT"})], [["on", {"type": "LIMIT"}]]),
        ([("oc", {"id": 1})], [["oc", {"id": 1}]]),
        ([("oc_multi", {"all": 1})], [["oc_multi", {"all": 1}]]),
        ([("ou", {"id": 1, "price": "2"})], [["ou", {"id": 1, "price": "2"}]]),
        ([("oc", MappingProxyType({"id": 1}))], [["oc", {"id": 1}]]),
        ((["oc", {"id": 1}],), [["oc", {"id": 1}]]),
        ([("oc", {"id": 1})] * ORDER_MULTI_MAX_OPS, [["oc", {"id": 1}]] * 75),
    ],
)
def test_valid_ops_become_the_wire_list(ops: Any, wire: list[list[Any]]):
    result = order_multi_ops(_METHOD, ops)
    assert result == wire
    assert all(type(params) is dict for _, params in result)


@pytest.mark.parametrize(
    ("ops", "match"),
    [
        ([], "takes 1 to 75 ops, got 0"),
        ([("oc", {"id": 1})] * 76, "takes 1 to 75 ops, got 76"),
        ([("oc_all", {})], "unknown op 'oc_all'"),
        ([("oc", [("id", 1)])], "op 'oc' params must be a mapping, got list"),
        ([("oc", {"id": 1}), ("oc",)], r"op 1 must be a \(name, params\) pair"),
        ([("oc", {"id": 1}, "x")], r"op 0 must be a \(name, params\) pair"),
        (["oc"], r"op 0 must be a \(name, params\) pair"),
        ([{"oc": {"id": 1}}], r"op 0 must be a \(name, params\) pair"),
        ([None], r"op 0 must be a \(name, params\) pair"),
    ],
)
def test_invalid_ops_raise_naming_the_method(ops: Any, match: str):
    with pytest.raises(ValueError, match=match) as info:
        order_multi_ops(_METHOD, ops)
    assert str(info.value).startswith(_METHOD)


def test_op_sets():
    assert ORDER_MULTI_OPS == {"on", "oc", "oc_multi", "ou"}
    assert ORDER_MULTI_CANCEL_OPS == {"oc", "oc_multi"}
    assert ORDER_MULTI_CANCEL_OPS <= ORDER_MULTI_OPS
