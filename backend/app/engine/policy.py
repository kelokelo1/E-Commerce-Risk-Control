"""策略配置默认值与校验。策略版本发布时把该配置冻结进 StrategyVersion.config。"""
from __future__ import annotations

from typing import Any

from app.core.errors import ValidationFailure
from app.domain.enums import EventType

DEFAULT_POLICY: dict[str, Any] = {
    "thresholds": {"lowMax": 59, "mediumMax": 79},
    "grayListScore": 12,
    "fusion": "max",                 # 规则分与模型分融合方式：max（模型低分不会抵消已命中的高风险规则）
    "requireModel": False,           # True 时模型不可用将直接判定依赖故障并暂停业务
    "modelMinCoverage": 0.0,
    "challenge": {
        "enabled": True,
        "scenarios": [
            str(EventType.LOGIN),
            str(EventType.COUPON_RECEIVE),
            str(EventType.ORDER_CREATE),
            str(EventType.ORDER_PAY),
        ],
        "ttlSeconds": 300,
        "maxAttempts": 5,
        "maxRounds": 1,
        "onFailure": "review",       # 失败/超时转为人工审核
        "onTimeout": "review",
        "blockCriticalSeverity": True,  # severity=critical 的规则命中不得用挑战绕过
    },
    "lateToleranceSeconds": 300,     # 超过该迟到阈值的事件标记 is_late 并按事件时间计算特征
    "scoreCap": 100,
    "hardRejectSeverity": "critical",
}

CHALLENGE_ELIGIBLE_SEVERITIES = {"low", "medium", "high"}


def merged_policy(override: dict[str, Any] | None) -> dict[str, Any]:
    import copy

    base = copy.deepcopy(DEFAULT_POLICY)
    if override:
        _deep_update(base, override)
    return base


def _deep_update(base: dict[str, Any], override: dict[str, Any]) -> None:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = value


def validate_policy(policy: dict[str, Any]) -> None:
    errors: list[dict[str, str]] = []
    th = policy.get("thresholds") or {}
    low_max = th.get("lowMax")
    medium_max = th.get("mediumMax")
    if not isinstance(low_max, int) or not isinstance(medium_max, int):
        errors.append({"field": "thresholds", "msg": "阈值必须是整数"})
    else:
        if not (0 <= low_max < medium_max <= 100):
            errors.append(
                {"field": "thresholds", "msg": f"阈值必须满足 0 <= lowMax < mediumMax <= 100，收到 {low_max}/{medium_max}"}
            )
    gray = policy.get("grayListScore")
    if not isinstance(gray, int) or gray < 0 or gray > 100:
        errors.append({"field": "grayListScore", "msg": "灰名单分值必须为 0-100 的整数"})
    ch = policy.get("challenge") or {}
    if ch.get("enabled"):
        scenarios = ch.get("scenarios") or []
        unknown = [s for s in scenarios if s not in {str(e) for e in EventType}]
        if unknown:
            errors.append({"field": "challenge.scenarios", "msg": f"未知事件场景 {unknown}"})
        if not isinstance(ch.get("ttlSeconds"), int) or not (30 <= ch["ttlSeconds"] <= 3600):
            errors.append({"field": "challenge.ttlSeconds", "msg": "挑战有效期必须在 30-3600 秒之间"})
        if not isinstance(ch.get("maxAttempts"), int) or not (1 <= ch["maxAttempts"] <= 10):
            errors.append({"field": "challenge.maxAttempts", "msg": "最大尝试次数必须在 1-10 之间"})
        if ch.get("onFailure") not in ("review", "reject"):
            errors.append({"field": "challenge.onFailure", "msg": "失败去向只能是 review 或 reject"})
    if policy.get("fusion") not in ("max", "rule_only", "model_only", "weighted"):
        errors.append({"field": "fusion", "msg": "融合方式必须是 max/rule_only/model_only/weighted 之一"})
    if errors:
        raise ValidationFailure(f"策略配置校验失败，共 {len(errors)} 处错误", detail=errors)


def level_of(score: float, policy: dict[str, Any]) -> str:
    th = policy["thresholds"]
    if score <= th["lowMax"]:
        return "low"
    if score <= th["mediumMax"]:
        return "medium"
    return "high"
