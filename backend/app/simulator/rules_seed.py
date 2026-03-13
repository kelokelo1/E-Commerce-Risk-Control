"""默认风控规则集与策略配置。

分值设计遵循「单点证据不足、多点聚集才拦截」的原则：
单一共享 IP / 单次异常最多 30 分（不足以拦截），
聚集类证据（同设备多账号、同地址多账号、同地址多次高额退款）才是决定性证据。
"""
from __future__ import annotations

from typing import Any

from app.engine.policy import DEFAULT_POLICY


def _leaf(field: str, operator: str, value: Any = None) -> dict[str, Any]:
    node: dict[str, Any] = {"field": field, "operator": operator}
    if value is not None:
        node["value"] = value
    return node


def _and(*children: dict[str, Any]) -> dict[str, Any]:
    return {"op": "AND", "children": list(children)}


# (code, name, scenario, score, severity, priority, description, condition, challenge_resolvable)
RULE_SEEDS: list[dict[str, Any]] = [
    # ---------------------------------------------------------- 登录
    {
        "code": "R-LOGIN-NEW-DEVICE", "name": "登录使用全新设备", "scenario": "login",
        "score": 30, "severity": "medium", "priority": 10, "challenge_resolvable": True,
        "description": "账号在近 24 小时内首次出现的设备上登录，属于身份不确定性风险，可通过二次验证解除",
        "condition": _leaf("device_new_flag", "eq", 1),
    },
    {
        "code": "R-LOGIN-ENV-RISK", "name": "登录环境存在模拟器/注入风险", "scenario": "login",
        "score": 30, "severity": "medium", "priority": 20, "challenge_resolvable": True,
        "description": "设备环境指纹包含模拟器、越狱、注入或代理特征，属于身份不确定性风险",
        "condition": _leaf("device_env_risk_score", "gte", 25),
    },
    {
        "code": "R-LOGIN-FAIL-BURST", "name": "短时间连续登录失败", "scenario": "login",
        "score": 25, "severity": "high", "priority": 30, "challenge_resolvable": True,
        "description": "近 1 小时同账号登录失败达到 3 次，疑似撞库，可通过二次验证解除",
        "condition": _leaf("user_fail_login_cnt_1h", "gte", 3),
    },
    {
        "code": "R-LOGIN-IP-CLUSTER", "name": "同 IP 短时间大量账号登录", "scenario": "login",
        "score": 20, "severity": "medium", "priority": 40, "challenge_resolvable": False,
        "description": "近 1 小时同一 IP 有 8 个以上账号登录（单独不构成欺诈，仅作为信号）",
        "condition": _leaf("ip_user_cnt_1h", "gte", 8),
    },
    # ---------------------------------------------------------- 领券
    {
        "code": "R-COUPON-DEVICE-USER-CLUSTER", "name": "同设备多账号集中领券", "scenario": "coupon_receive",
        "score": 40, "severity": "critical", "priority": 10, "challenge_resolvable": False,
        "description": "近 1 小时同一设备指纹下有 5 个及以上账号领取优惠券，典型羊毛党设备农场特征",
        "condition": _leaf("device_coupon_user_cnt_1h", "gte", 5),
    },
    {
        "code": "R-COUPON-DEVICE-VELOCITY", "name": "同设备领券频次异常", "scenario": "coupon_receive",
        "score": 25, "severity": "high", "priority": 20, "challenge_resolvable": False,
        "description": "近 1 小时同一设备领券次数达到 3 次",
        "condition": _leaf("device_coupon_cnt_1h", "gte", 3),
    },
    {
        "code": "R-COUPON-IP-CLUSTER", "name": "同 IP 批量领券", "scenario": "coupon_receive",
        "score": 25, "severity": "high", "priority": 30, "challenge_resolvable": False,
        "description": "近 1 小时同一 IP 领券次数达到 8 次，疑似代理 IP 批量刷券",
        "condition": _leaf("ip_coupon_cnt_1h", "gte", 8),
    },
    {
        "code": "R-COUPON-ENV-RISK", "name": "领券设备环境异常", "scenario": "coupon_receive",
        "score": 30, "severity": "high", "priority": 40, "challenge_resolvable": False,
        "description": "领券设备存在模拟器、越狱或注入特征",
        "condition": _leaf("device_env_risk_score", "gte", 60),
    },
    {
        "code": "R-COUPON-NEW-ACCOUNT", "name": "新注册账号领取高额券", "scenario": "coupon_receive",
        "score": 15, "severity": "medium", "priority": 50, "challenge_resolvable": False,
        "description": "账号注册不满 1 天即参与领券活动",
        "condition": _leaf("account_age_days", "lte", 1),
    },
    # ---------------------------------------------------------- 下单
    {
        "code": "R-ORDER-ADDRESS-CLUSTER", "name": "同收货地址多账号下单", "scenario": "order_create",
        "score": 30, "severity": "critical", "priority": 10, "challenge_resolvable": False,
        "description": "近 30 天同一收货地址关联 4 个及以上下单账号，典型黄牛囤货特征",
        "condition": _leaf("address_user_cnt_30d", "gte", 4),
    },
    {
        "code": "R-ORDER-DEVICE-USER-CLUSTER", "name": "同设备多账号下单", "scenario": "order_create",
        "score": 25, "severity": "high", "priority": 20, "challenge_resolvable": False,
        "description": "近 24 小时同一设备有 5 个及以上账号下单",
        "condition": _leaf("device_user_cnt_24h", "gte", 5),
    },
    {
        "code": "R-ORDER-DEVICE-VELOCITY", "name": "同设备下单频次异常", "scenario": "order_create",
        "score": 20, "severity": "high", "priority": 30, "challenge_resolvable": False,
        "description": "近 1 小时同一设备下单达到 3 次",
        "condition": _leaf("device_order_cnt_1h", "gte", 3),
    },
    {
        "code": "R-ORDER-BULK-PURCHASE", "name": "单笔超量购买", "scenario": "order_create",
        "score": 10, "severity": "medium", "priority": 40, "challenge_resolvable": False,
        "description": "单笔订单购买数量达到 3 件及以上（单独不构成欺诈）",
        "condition": _leaf("quantity", "gte", 3),
    },
    {
        "code": "R-ORDER-NEW-ACCOUNT-HIGH-VALUE", "name": "新账号高额下单", "scenario": "order_create",
        "score": 20, "severity": "high", "priority": 50, "challenge_resolvable": False,
        "description": "注册不满 1 天的账号单笔订单金额达到 1000 元",
        "condition": _and(_leaf("account_age_days", "lte", 1), _leaf("event_amount", "gte", 1000)),
    },
    {
        "code": "R-ORDER-IP-CLUSTER", "name": "同 IP 短时间多账号下单", "scenario": "order_create",
        "score": 20, "severity": "medium", "priority": 60, "challenge_resolvable": False,
        "description": "近 1 小时同一 IP 有 5 个及以上账号下单",
        "condition": _leaf("ip_user_cnt_1h", "gte", 5),
    },
    # ---------------------------------------------------------- 支付
    {
        "code": "R-PAY-DEVICE-USER-CLUSTER", "name": "同设备多账号支付", "scenario": "order_pay",
        "score": 25, "severity": "high", "priority": 10, "challenge_resolvable": False,
        "description": "近 24 小时同一设备有 5 个及以上账号发起支付",
        "condition": _leaf("device_user_cnt_24h", "gte", 5),
    },
    {
        "code": "R-PAY-USER-VELOCITY", "name": "同账号短时间多次支付", "scenario": "order_pay",
        "score": 20, "severity": "medium", "priority": 20, "challenge_resolvable": False,
        "description": "近 1 小时同一账号支付次数达到 2 次",
        "condition": _leaf("user_pay_cnt_1h", "gte", 2),
    },
    {
        "code": "R-PAY-NEW-ACCOUNT-HIGH-VALUE", "name": "新账号高额支付", "scenario": "order_pay",
        "score": 25, "severity": "high", "priority": 30, "challenge_resolvable": False,
        "description": "注册不满 1 天的账号单笔支付金额达到 1000 元",
        "condition": _and(_leaf("account_age_days", "lte", 1), _leaf("event_amount", "gte", 1000)),
    },
    # ---------------------------------------------------------- 售后
    {
        "code": "R-REFUND-ADDRESS-CLUSTER", "name": "同收货地址多账号退款聚集", "scenario": "after_sale_apply",
        "score": 35, "severity": "critical", "priority": 10, "challenge_resolvable": False,
        "description": "近 30 天同一收货地址已发生 3 次及以上退款成功，疑似职业退款欺诈",
        "condition": _leaf("address_refund_cnt_30d", "gte", 3),
    },
    {
        "code": "R-REFUND-ADDRESS-HIGH-VALUE", "name": "同地址高额退款历史", "scenario": "after_sale_apply",
        "score": 25, "severity": "high", "priority": 20, "challenge_resolvable": False,
        "description": "近 30 天同一收货地址发生 2 次及以上单笔 500 元以上退款成功",
        "condition": _leaf("address_high_value_refund_cnt_30d", "gte", 2),
    },
    {
        "code": "R-REFUND-USER-VELOCITY", "name": "同账号高频退款申请", "scenario": "after_sale_apply",
        "score": 20, "severity": "high", "priority": 30, "challenge_resolvable": False,
        "description": "近 24 小时同一账号发起 2 次及以上退款申请",
        "condition": _leaf("user_refund_apply_cnt_24h", "gte", 2),
    },
    {
        "code": "R-REFUND-RATE-ABNORMAL", "name": "退款申请率异常", "scenario": "after_sale_apply",
        "score": 20, "severity": "high", "priority": 40, "challenge_resolvable": False,
        "description": "近 30 天退款申请数占已支付订单数比例达到 50%（分母为零时不参与判定）",
        "condition": _leaf("user_refund_apply_rate_30d", "gte", 0.5),
    },
    {
        "code": "R-REFUND-HIGH-VALUE", "name": "高额退款申请", "scenario": "after_sale_apply",
        "score": 15, "severity": "medium", "priority": 50, "challenge_resolvable": False,
        "description": "单笔退款申请金额达到 3000 元",
        "condition": _leaf("event_amount", "gte", 3000),
    },
]

GLOBAL_RULES: list[dict[str, Any]] = [
    {
        "code": "R-GLOBAL-GRAY-LIST", "name": "命中灰名单", "scenario": "all",
        "score": 15, "severity": "medium", "priority": 200, "challenge_resolvable": False,
        "description": "事件涉及的任一实体命中灰名单，按策略配置计入风险信号分",
        "condition": _leaf("gray_list_hit_cnt", "gte", 1),
    },
    {
        "code": "R-GLOBAL-IP-MASS-CLUSTER", "name": "同 IP 大规模账号聚集", "scenario": "all",
        "score": 25, "severity": "high", "priority": 210, "challenge_resolvable": False,
        "description": "近 24 小时同一 IP 有 8 个及以上账号活动（共享网络需结合其它证据判断）",
        "condition": _leaf("ip_user_cnt_24h", "gte", 8),
    },
]

ALL_RULE_SEEDS = RULE_SEEDS + GLOBAL_RULES


def default_policy() -> dict[str, Any]:
    import copy

    return copy.deepcopy(DEFAULT_POLICY)
