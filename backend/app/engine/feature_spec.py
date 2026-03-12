"""特征字典装载与「事件 → 窗口特征」写入绑定表。

绑定表是特征计算的唯一事实来源：新增特征时同时补充字典 JSON 与本表，
单元测试会校验两者一致，防止文档与实现漂移。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.timeutil import parse_window
from app.domain.enums import EventType

DICT_PATH = Path(__file__).resolve().parents[1] / "domain" / "feature_dictionary.json"


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    label: str
    entity: str
    window: str | None
    source: str
    formula: str
    aggregate: str
    value_type: str
    null_value: Any = 0
    numerator: str | None = None
    denominator: str | None = None

    @property
    def window_seconds(self) -> int | None:
        if not self.window or self.window == "none":
            return None
        return int(parse_window(self.window).total_seconds())

    @property
    def is_ratio(self) -> bool:
        return self.aggregate == "ratio"

    @property
    def is_windowed(self) -> bool:
        return self.window_seconds is not None and self.aggregate in ("count", "distinct", "sum")


@dataclass(frozen=True)
class WindowBinding:
    """描述某个事件类型会把哪些窗口特征推进缓存。"""

    feature: str
    entity: str          # user | device | ip | phone | address
    dedupe: str          # event_id | user_id | order_id | coupon_id | refund_id | payment_id
    amount: str | None = None
    events: tuple[str, ...] = ()
    when: str | None = None      # login_fail | high_value_refund


class FeatureDictionary:
    def __init__(self, payload: dict[str, Any]):
        self.version: str = payload["version"]
        self.description: str = payload.get("description", "")
        self.null_behavior: str = payload.get("nullBehavior", "")
        self.dedup_rule: str = payload.get("dedupRule", "")
        self.specs: dict[str, FeatureSpec] = {}
        for item in payload["features"]:
            spec = FeatureSpec(
                name=item["name"],
                label=item["label"],
                entity=item["entity"],
                window=item.get("window"),
                source=item["source"],
                formula=item["formula"],
                aggregate=item["aggregate"],
                value_type=item["valueType"],
                null_value=item.get("nullValue", 0),
                numerator=item.get("numerator"),
                denominator=item.get("denominator"),
            )
            self.specs[spec.name] = spec

    def get(self, name: str) -> FeatureSpec | None:
        return self.specs.get(name)

    def names(self) -> list[str]:
        return list(self.specs.keys())

    def to_public(self) -> dict[str, Any]:
        """供前端「特征字典」页展示。"""
        return {
            "version": self.version,
            "description": self.description,
            "nullBehavior": self.null_behavior,
            "dedupRule": self.dedup_rule,
            "features": [
                {
                    "name": s.name,
                    "label": s.label,
                    "entity": s.entity,
                    "window": s.window,
                    "source": s.source,
                    "formula": s.formula,
                    "aggregate": s.aggregate,
                    "valueType": s.value_type,
                    "nullValue": s.null_value,
                }
                for s in self.specs.values()
            ],
        }


@lru_cache
def load_dictionary() -> FeatureDictionary:
    with DICT_PATH.open("r", encoding="utf-8") as fh:
        return FeatureDictionary(json.load(fh))


E = EventType

# 事件 → 窗口特征写入绑定。dedupe 决定窗口内如何去重。
BINDINGS: tuple[WindowBinding, ...] = (
    # ---------------- 用户维度：事件总量 ----------------
    WindowBinding("user_event_cnt_1h", "user", "event_id", events=tuple(E)),
    WindowBinding("user_event_cnt_24h", "user", "event_id", events=tuple(E)),
    # ---------------- 用户维度：领券 ----------------
    WindowBinding("user_coupon_cnt_1h", "user", "coupon_id", events=(E.COUPON_RECEIVE,)),
    WindowBinding("user_coupon_cnt_24h", "user", "coupon_id", events=(E.COUPON_RECEIVE,)),
    # ---------------- 用户维度：下单 / 支付 ----------------
    WindowBinding("user_order_cnt_1h", "user", "order_id", events=(E.ORDER_CREATE,)),
    WindowBinding("user_order_cnt_24h", "user", "order_id", events=(E.ORDER_CREATE,)),
    WindowBinding("user_pay_cnt_1h", "user", "order_id", events=(E.ORDER_PAY,)),
    WindowBinding(
        "user_order_amount_24h", "user", "order_id", amount="order_amount", events=(E.ORDER_CREATE,)
    ),
    # ---------------- 用户维度：售后 ----------------
    WindowBinding("user_refund_apply_cnt_24h", "user", "refund_id", events=(E.AFTER_SALE_APPLY,)),
    WindowBinding("user_refund_apply_cnt_30d", "user", "refund_id", events=(E.AFTER_SALE_APPLY,)),
    WindowBinding(
        "user_refund_amount_30d",
        "user",
        "refund_id",
        amount="refund_amount",
        events=(E.AFTER_SALE_APPLY,),
    ),
    WindowBinding("user_paid_order_cnt_30d", "user", "order_id", events=(E.ORDER_PAY,)),
    # ---------------- 用户维度：登录失败 ----------------
    WindowBinding(
        "user_fail_login_cnt_1h", "user", "event_id", events=(E.LOGIN,), when="login_fail"
    ),
    # ---------------- 设备维度 ----------------
    WindowBinding("device_user_cnt_24h", "device", "user_id", events=tuple(E)),
    WindowBinding("device_user_cnt_7d", "device", "user_id", events=tuple(E)),
    WindowBinding("device_event_cnt_10m", "device", "event_id", events=tuple(E)),
    WindowBinding("device_order_cnt_1h", "device", "order_id", events=(E.ORDER_CREATE,)),
    WindowBinding("device_coupon_cnt_1h", "device", "coupon_id", events=(E.COUPON_RECEIVE,)),
    WindowBinding("device_coupon_user_cnt_1h", "device", "user_id", events=(E.COUPON_RECEIVE,)),
    # ---------------- IP 维度 ----------------
    WindowBinding("ip_user_cnt_24h", "ip", "user_id", events=tuple(E)),
    WindowBinding("ip_user_cnt_1h", "ip", "user_id", events=tuple(E)),
    WindowBinding("ip_event_cnt_10m", "ip", "event_id", events=tuple(E)),
    WindowBinding("ip_coupon_cnt_1h", "ip", "coupon_id", events=(E.COUPON_RECEIVE,)),
    WindowBinding("ip_order_cnt_1h", "ip", "order_id", events=(E.ORDER_CREATE,)),
    # ---------------- 手机号维度（收货手机号） ----------------
    WindowBinding(
        "phone_refund_apply_cnt_24h", "phone", "refund_id", events=(E.AFTER_SALE_APPLY,)
    ),
    WindowBinding("phone_order_cnt_24h", "phone", "order_id", events=(E.ORDER_CREATE,)),
    WindowBinding(
        "phone_refund_success_cnt_30d", "phone", "refund_id", when="refund_success", events=()
    ),
    WindowBinding("phone_paid_order_cnt_30d", "phone", "order_id", events=(E.ORDER_PAY,)),
    # ---------------- 地址维度 ----------------
    WindowBinding("address_user_cnt_30d", "address", "user_id", events=(E.ORDER_CREATE,)),
    WindowBinding("address_order_cnt_30d", "address", "order_id", events=(E.ORDER_CREATE,)),
    WindowBinding(
        "address_refund_cnt_30d", "address", "refund_id", when="refund_success", events=()
    ),
    WindowBinding(
        "address_high_value_refund_cnt_30d",
        "address",
        "refund_id",
        when="high_value_refund_success",
        events=(),
    ),
)

BINDINGS_BY_EVENT: dict[str, list[WindowBinding]] = {}
for _b in BINDINGS:
    for _ev in _b.events:
        BINDINGS_BY_EVENT.setdefault(str(_ev), []).append(_b)

# 注册 IP 特征有独立数据源（user_profiles.register_ip）
REGISTER_IP_FEATURE = "ip_register_user_cnt_30d"

# 事件内直接派生的特征
EVENT_DERIVED = ("event_amount", "event_hour_of_day", "device_env_risk_score")
# 需要查库的资料型特征
PROFILE_FEATURES = (
    "account_age_days",
    "user_case_history_cnt",
    "user_blacklist_history_cnt",
    "device_new_flag",
    "ip_risk_flag",
    "gray_list_hit_cnt",
    "ip_register_user_cnt_30d",
)

DEVICE_ENV_WEIGHTS = {"emulator": 40, "root": 25, "hook": 25, "vpn": 15, "new_device": 10}


def validate_bindings() -> list[str]:
    """返回字典与绑定表之间的漂移问题列表（空列表表示一致）。"""
    problems: list[str] = []
    d = load_dictionary()
    bound = {b.feature for b in BINDINGS}
    for spec in d.specs.values():
        if spec.is_windowed and spec.name not in bound:
            problems.append(f"字典声明窗口特征但缺少写入绑定: {spec.name}")
        if not spec.is_windowed and spec.name in bound:
            problems.append(f"特征 {spec.name} 非窗口特征却配置了写入绑定")
    for name in bound:
        if d.get(name) is None:
            problems.append(f"绑定表引用了字典中不存在的特征: {name}")
    for spec in d.specs.values():
        if spec.is_ratio:
            if not spec.numerator or not spec.denominator:
                problems.append(f"比率特征缺少分子/分母定义: {spec.name}")
            else:
                for ref in (spec.numerator, spec.denominator):
                    if d.get(ref) is None:
                        problems.append(f"比率特征 {spec.name} 引用了未知特征 {ref}")
    return problems
