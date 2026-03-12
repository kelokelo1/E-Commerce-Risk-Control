"""规则条件树：校验、求值、表达式渲染。

安全约束：条件使用受限 JSON 结构表达，只允许白名单内的字段与操作符，
不提供任何脚本执行入口（PRD FR-05）。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.core.errors import ValidationFailure
from app.engine.feature_spec import FeatureSpec, load_dictionary
from app.domain.enums import EventType

LOGIC_OPS = {"AND", "OR", "NOT"}
COMPARISON_OPS = {
    "eq", "ne", "gt", "gte", "lt", "lte",
    "in", "not_in", "contains", "not_contains", "exists", "not_exists",
}
OP_SYMBOL = {
    "eq": "==", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=",
    "in": "in", "not_in": "not in", "contains": "contains",
    "not_contains": "not contains", "exists": "exists", "not_exists": "not exists",
}
NUMERIC_OPS = {"gt", "gte", "lt", "lte"}
COLLECTION_OPS = {"in", "not_in", "contains", "not_contains"}
NULLARY_OPS = {"exists", "not_exists"}
MAX_DEPTH = 5
MAX_NODES = 60

# 事件维度可用字段（非特征字段，直接来自事件本身）
EVENT_FIELDS = {
    "event_type": {"type": "enum", "values": [str(e) for e in EventType]},
    "environment": {"type": "string"},
    "protocol_version": {"type": "string"},
    "user_id": {"type": "string"},
    "quantity": {"type": "int"},
}


@dataclass
class RuleHit:
    rule_id: int
    code: str
    name: str
    scenario: str
    score: int
    severity: str
    condition: dict
    condition_expr: str
    description: str | None
    actual_values: dict[str, Any]
    reason: str
    version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "ruleId": self.rule_id,
            "code": self.code,
            "name": self.name,
            "scenario": self.scenario,
            "score": self.score,
            "severity": self.severity,
            "conditionExpr": self.condition_expr,
            "description": self.description,
            "actualValues": {
                k: (float(v) if isinstance(v, Decimal) else v) for k, v in self.actual_values.items()
            },
            "reason": self.reason,
            "version": self.version,
        }


class RuleValidationError(ValidationFailure):
    code = "RULE_VALIDATION_FAILED"


def _spec_index() -> dict[str, FeatureSpec]:
    return load_dictionary().specs


def validate_condition(node: Any, *, _depth: int = 1, _counter: list[int] | None = None) -> None:
    """递归校验条件树；任何非法结构抛出 RuleValidationError（含字段级明细）。"""
    if _counter is None:
        _counter = [0]
    _counter[0] += 1
    if _counter[0] > MAX_NODES:
        raise RuleValidationError(f"条件节点数超过上限 {MAX_NODES}")
    if _depth > MAX_DEPTH:
        raise RuleValidationError(f"条件嵌套深度超过上限 {MAX_DEPTH}")
    if not isinstance(node, dict):
        raise RuleValidationError("条件节点必须是对象", detail=[{"field": "condition", "msg": "not an object"}])

    if "op" in node:
        op = str(node["op"]).upper()
        if op not in LOGIC_OPS:
            raise RuleValidationError(
                f"不支持的逻辑操作符 {node['op']!r}",
                detail=[{"field": "condition.op", "msg": f"允许值: {sorted(LOGIC_OPS)}"}],
            )
        children = node.get("children")
        if not isinstance(children, list) or not children:
            raise RuleValidationError("逻辑节点必须包含非空 children 数组")
        if op == "NOT" and len(children) != 1:
            raise RuleValidationError("NOT 节点必须且只能包含一个子条件")
        for child in children:
            validate_condition(child, _depth=_depth + 1, _counter=_counter)
        return

    field = node.get("field")
    operator = node.get("operator")
    if not field or not isinstance(field, str):
        raise RuleValidationError("叶子条件必须包含 field")
    if operator not in COMPARISON_OPS:
        raise RuleValidationError(
            f"不支持的操作符 {operator!r}",
            detail=[{"field": "condition.operator", "msg": f"允许值: {sorted(COMPARISON_OPS)}"}],
        )
    specs = _spec_index()
    spec = specs.get(field)
    event_field = EVENT_FIELDS.get(field)
    if spec is None and event_field is None:
        raise RuleValidationError(
            f"未知特征字段 {field!r}",
            detail=[{"field": field, "msg": "字段不在特征字典中"}],
        )
    value_type = spec.value_type if spec else str(event_field.get("type", "string"))  # type: ignore[union-attr]

    if operator in NULLARY_OPS:
        return
    if "value" not in node:
        raise RuleValidationError(f"操作符 {operator} 必须提供 value")
    value = node["value"]
    if operator in COLLECTION_OPS:
        if not isinstance(value, (list, tuple, str)):
            raise RuleValidationError(f"操作符 {operator} 的 value 必须是数组或字符串")
        items = [value] if isinstance(value, str) else list(value)
        if not items:
            raise RuleValidationError(f"操作符 {operator} 的 value 不能为空")
        if operator == "contains" or operator == "not_contains":
            if not isinstance(value, (list, str)):
                raise RuleValidationError("contains 仅支持集合或字符串字段")
        if value_type in ("int", "decimal", "ratio"):
            for item in items:
                if not isinstance(item, (int, float, Decimal)) or isinstance(item, bool):
                    raise RuleValidationError(
                        f"字段 {field} 为数值型，集合元素必须是数字（收到 {item!r}）"
                    )
    else:
        if value_type in ("int", "decimal", "ratio"):
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
                raise RuleValidationError(f"字段 {field} 为数值型，比较值必须是数字（收到 {value!r}）")
        if operator in NUMERIC_OPS and value_type not in ("int", "decimal", "ratio"):
            raise RuleValidationError(f"字段 {field} 类型为 {value_type}，不支持大小比较操作符 {operator}")
        if value_type == "enum" and spec is None:
            allowed = event_field.get("values", [])  # type: ignore[union-attr]
            if value not in allowed:
                raise RuleValidationError(f"字段 {field} 的取值必须是 {allowed} 之一（收到 {value!r}）")


def render_expression(node: dict) -> str:
    """渲染为人类可读表达式（只读展示，不用于执行）。"""
    if "op" in node:
        op = str(node["op"]).upper()
        parts = [render_expression(c) for c in node.get("children", [])]
        if op == "NOT":
            return f"NOT ({parts[0]})" if parts else "NOT ()"
        joiner = f" {op} "
        return "(" + joiner.join(parts) + ")"
    field = node.get("field")
    operator = node.get("operator")
    if operator in NULLARY_OPS:
        return f"{field} {OP_SYMBOL.get(operator, operator)}"
    value = node.get("value")
    if isinstance(value, list):
        rendered = "[" + ", ".join(repr(v) for v in value) + "]"
    elif isinstance(value, str):
        rendered = f"'{value}'"
    else:
        rendered = str(value)
    return f"{field} {OP_SYMBOL.get(operator, operator)} {rendered}"


def _collect_fields(node: dict, acc: set[str]) -> None:
    if "op" in node:
        for child in node.get("children", []):
            _collect_fields(child, acc)
        return
    if node.get("field"):
        acc.add(str(node["field"]))


def condition_fields(node: dict) -> set[str]:
    acc: set[str] = set()
    _collect_fields(node, acc)
    return acc


def _cmp(field: str, operator: str, expected: Any, actual: Any) -> bool:
    if operator == "exists":
        return actual is not None
    if operator == "not_exists":
        return actual is None
    if actual is None:
        return operator == "ne"

    if operator in COLLECTION_OPS:
        items = [expected] if isinstance(expected, str) else list(expected or [])
        if operator in ("in", "not_in"):
            hit = any(_loose_eq(actual, item) for item in items)
            return hit if operator == "in" else not hit
        # contains / not_contains：字符串做子串匹配，集合做成员匹配，标量退化为等值匹配
        if isinstance(actual, str):
            hit = any(str(item) in actual for item in items)
        elif isinstance(actual, (list, tuple, set)):
            hit = any(any(_loose_eq(x, item) for item in items) for x in actual)
        else:
            hit = any(_loose_eq(actual, item) for item in items)
        return hit if operator == "contains" else not hit

    try:
        if operator == "eq":
            return _loose_eq(actual, expected)
        if operator == "ne":
            return not _loose_eq(actual, expected)
        left, right = Decimal(str(actual)), Decimal(str(expected))
    except Exception:  # noqa: BLE001
        left, right = str(actual), str(expected)  # type: ignore[assignment]
    if operator == "gt":
        return left > right  # type: ignore[operator]
    if operator == "gte":
        return left >= right  # type: ignore[operator]
    if operator == "lt":
        return left < right  # type: ignore[operator]
    if operator == "lte":
        return left <= right  # type: ignore[operator]
    return False


def _loose_eq(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return bool(actual) == bool(expected)
    if isinstance(actual, (int, float, Decimal)) or isinstance(expected, (int, float, Decimal)):
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except Exception:  # noqa: BLE001
            return False
    return str(actual) == str(expected)


def evaluate(node: dict, context: dict[str, Any], *, _used: dict[str, Any] | None = None) -> bool:
    """对特征上下文求值。context 中不存在的字段视为 None（不伪装成 0）。"""
    if _used is None:
        _used = {}
    if "op" in node:
        op = str(node["op"]).upper()
        children = node.get("children", [])
        if op == "AND":
            return all(evaluate(c, context, _used=_used) for c in children)
        if op == "OR":
            return any(evaluate(c, context, _used=_used) for c in children)
        if op == "NOT":
            return not evaluate(children[0], context, _used=_used)
        return False
    field = str(node["field"])
    actual = context.get(field)
    _used[field] = actual
    return _cmp(field, str(node["operator"]), node.get("value"), actual)
