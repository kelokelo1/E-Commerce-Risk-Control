"""决策仲裁：把名单结果、规则分、模型分融合为最终动作。

融合口径（PRD D-05，可在策略配置中调整，默认 max）：
  1. 黑名单命中 → Reject（短路，不捏造规则/模型执行记录，score 采用约定值 100 并标注来源）
  2. 仅白名单命中 → Pass
  3. 常规：ruleScore = min(100, Σ命中规则分值 + 灰名单信号分)
          combined = max(ruleScore, modelScore)
  分级：0-59 低 / 60-79 中 / 80-100 高（阈值来自策略配置，已校验无重叠无缺口）
  动作：低 → Pass；中 → 具备挑战资格时 Challenge，否则 Review；高 → Reject
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.enums import Decision, RiskLevel
from app.engine.lists import ListMatchResult
from app.engine.model import ModelPrediction
from app.engine.policy import level_of
from app.engine.rules import RuleHit

BLACKLIST_CONVENTION_SCORE = 100.0
WHITELIST_CONVENTION_SCORE = 0.0


@dataclass
class ArbitrationResult:
    decision: str
    risk_level: str
    final_score: float
    rule_score: float
    raw_rule_score: float
    gray_list_score: float
    model_score: float | None
    score_source: str
    reasons: list[dict[str, Any]] = field(default_factory=list)
    challenge_eligible: bool = False
    challenge_block_reason: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "riskLevel": self.risk_level,
            "finalScore": round(self.final_score, 2),
            "ruleScore": round(self.rule_score, 2),
            "rawRuleScore": round(self.raw_rule_score, 2),
            "grayListScore": round(self.gray_list_score, 2),
            "modelScore": round(self.model_score, 2) if self.model_score is not None else None,
            "scoreSource": self.score_source,
            "reasons": self.reasons,
            "challengeEligible": self.challenge_eligible,
            "challengeBlockReason": self.challenge_block_reason,
            "detail": self.detail,
        }


def _reason(code: str, text: str, *, weight: float | None = None, source: str = "rule") -> dict[str, Any]:
    return {"code": code, "text": text, "weight": weight, "source": source}


def arbitrate(
    *,
    event_type: str,
    lists: ListMatchResult,
    rule_hits: list[RuleHit],
    model: ModelPrediction,
    policy: dict[str, Any],
    challenge_round: int = 0,
    challenge_available: bool = True,
) -> ArbitrationResult:
    score_cap = float(policy.get("scoreCap", 100))
    reasons: list[dict[str, Any]] = []

    # ---------------- 1. 名单直达 ----------------
    if lists.black_hit:
        black_hits = [h for h in lists.hits if h.list_type == "black"]
        for hit in black_hits:
            reasons.append(
                _reason(
                    "LIST_BLACK",
                    f"命中黑名单：{hit.entity_type}={hit.entity_value}"
                    + (f"（原因：{hit.reason}）" if hit.reason else ""),
                    weight=None,
                    source="list",
                )
            )
        reasons.append(
            _reason(
                "LIST_BLACK_DECISION",
                f"共命中 {len(black_hits)} 条黑名单记录，按约定直接判定为拦截"
                f"（该情形下综合分记 {BLACKLIST_CONVENTION_SCORE:.0f} 分并标注来源为 blacklist，不执行规则评分与模型推理）",
                weight=BLACKLIST_CONVENTION_SCORE,
                source="system",
            )
        )
        return ArbitrationResult(
            decision=Decision.REJECT,
            risk_level=RiskLevel.HIGH,
            final_score=BLACKLIST_CONVENTION_SCORE,
            rule_score=0.0,
            raw_rule_score=0.0,
            gray_list_score=0.0,
            model_score=None,
            score_source="blacklist",
            reasons=reasons,
            challenge_eligible=False,
            challenge_block_reason="blacklist_direct_reject",
            detail={
                "note": "黑名单直达拦截，未执行规则评分与模型推理",
                "blacklistScoreConvention": BLACKLIST_CONVENTION_SCORE,
                "executed": {"lists": True, "rules": False, "model": False},
            },
        )

    if lists.white_hit:
        for hit in lists.hits:
            if hit.list_type == "white":
                reasons.append(
                    _reason(
                        "LIST_WHITE",
                        f"命中白名单：{hit.entity_type}={hit.entity_value}"
                        + (f"（原因：{hit.reason}）" if hit.reason else ""),
                        weight=0.0,
                        source="list",
                    )
                )
        return ArbitrationResult(
            decision=Decision.PASS,
            risk_level=RiskLevel.LOW,
            final_score=WHITELIST_CONVENTION_SCORE,
            rule_score=0.0,
            raw_rule_score=0.0,
            gray_list_score=0.0,
            model_score=None,
            score_source="whitelist",
            reasons=reasons,
            challenge_eligible=False,
            challenge_block_reason="whitelist_direct_pass",
            detail={
                "note": "白名单直达放行（未命中黑名单），未执行规则评分与模型推理",
                "whitelistScoreConvention": WHITELIST_CONVENTION_SCORE,
                "executed": {"lists": True, "rules": False, "model": False},
            },
        )

    # ---------------- 2. 规则分 ----------------
    raw_rule_score = float(sum(h.score for h in rule_hits))
    rule_score = min(raw_rule_score, score_cap)
    for hit in rule_hits:
        reasons.append(
            _reason(
                f"RULE:{hit.code}",
                f"{hit.name}（{hit.condition_expr}）→ 命中，贡献 {hit.score} 分",
                weight=float(hit.score),
                source="rule",
            )
        )
    if raw_rule_score > score_cap:
        reasons.append(
            _reason(
                "RULE_SCORE_CAPPED",
                f"规则累计分 {raw_rule_score:.0f} 超过上限 {score_cap:.0f}，已封顶（原始分保留用于追溯）",
                weight=0.0,
                source="system",
            )
        )

    # ---------------- 3. 灰名单信号分（显式配置，不硬编码隐形加分）----------------
    gray_unit = float(policy.get("grayListScore", 0))
    gray_score = min(gray_unit * lists.gray_hit_count, score_cap) if gray_unit else 0.0
    if gray_score:
        dims = sorted({f"{h.entity_type}={h.entity_value}" for h in lists.hits if h.list_type == "gray"})
        reasons.append(
            _reason(
                "LIST_GRAY",
                f"命中灰名单 {len(dims)} 个维度（{', '.join(dims)}），按策略配置每条贡献 {gray_unit:.0f} 分",
                weight=gray_score,
                source="list",
            )
        )

    # ---------------- 4. 模型分与融合 ----------------
    model_score = model.score if model.status == "ok" else None
    if model.status == "ok" and model_score is not None:
        reasons.append(
            _reason(
                "MODEL",
                f"风险模型 {model.version} 输出风险分 {model_score:.1f}",
                weight=model_score,
                source="model",
            )
        )
    elif model.status != "ok":
        reasons.append(
            _reason(
                "MODEL_UNAVAILABLE",
                f"风险模型不可用（{model.status}）：{model.error or '未发布'}；本次综合分仅由规则与名单得出",
                weight=None,
                source="model",
            )
        )

    fusion = policy.get("fusion", "max")
    rule_plus_gray = min(rule_score + gray_score, score_cap)
    if fusion == "model_only" and model_score is not None:
        combined = model_score
        score_source = "model_only"
    elif fusion == "rule_only" or model_score is None:
        combined = rule_plus_gray
        score_source = "rule_only" if model_score is None else "rule_only"
    else:
        combined = max(rule_plus_gray, model_score)
        score_source = "rule_and_model"
    combined = max(0.0, min(combined, score_cap))

    if model_score is not None and combined > rule_plus_gray:
        reasons.append(
            _reason(
                "FUSION_MODEL_DOMINANT",
                f"融合方式 {fusion}：模型分 {model_score:.1f} 高于规则分 {rule_plus_gray:.1f}，取模型分作为综合分",
                weight=model_score - rule_plus_gray,
                source="system",
            )
        )
    elif model_score is not None and rule_plus_gray > model_score:
        reasons.append(
            _reason(
                "FUSION_RULE_DOMINANT",
                f"融合方式 {fusion}：规则分 {rule_plus_gray:.1f} 高于模型分 {model_score:.1f}，取规则分作为综合分",
                weight=rule_plus_gray - model_score,
                source="system",
            )
        )

    # ---------------- 5. 分级与动作 ----------------
    level = level_of(combined, policy)
    challenge_cfg = policy.get("challenge") or {}
    challenge_eligible = False
    block_reason: str | None = None

    if level == RiskLevel.LOW:
        decision = Decision.PASS
        reasons.append(_reason("LEVEL_LOW", f"综合分 {combined:.0f} 处于低风险区间，放行", source="system"))
    elif level == RiskLevel.MEDIUM:
        if not challenge_cfg.get("enabled", True):
            decision = Decision.REVIEW
            block_reason = "challenge_disabled"
        elif event_type not in (challenge_cfg.get("scenarios") or []):
            decision = Decision.REVIEW
            block_reason = f"scenario_not_challengeable:{event_type}"
        elif not challenge_available:
            decision = Decision.REVIEW
            block_reason = "no_available_challenge_channel"
        elif challenge_round >= int(challenge_cfg.get("maxRounds", 1)):
            decision = Decision.REVIEW
            block_reason = "challenge_rounds_exhausted"
        elif challenge_cfg.get("blockCriticalSeverity", True) and any(
            h.severity == "critical" for h in rule_hits
        ):
            decision = Decision.REVIEW
            block_reason = "critical_severity_rule_hit"
        else:
            decision = Decision.CHALLENGE
            challenge_eligible = True
        reasons.append(
            _reason(
                "LEVEL_MEDIUM",
                f"综合分 {combined:.0f} 处于中风险区间，"
                + ("触发二次验证" if decision == Decision.CHALLENGE else f"转人工审核（{block_reason}）"),
                source="system",
            )
        )
    else:
        decision = Decision.REJECT
        reasons.append(
            _reason("LEVEL_HIGH", f"综合分 {combined:.0f} 处于高风险区间，直接拦截并自动建案", source="system")
        )

    return ArbitrationResult(
        decision=decision,
        risk_level=level,
        final_score=combined,
        rule_score=rule_plus_gray,
        raw_rule_score=raw_rule_score,
        gray_list_score=gray_score,
        model_score=model_score,
        score_source=score_source,
        reasons=reasons,
        challenge_eligible=challenge_eligible,
        challenge_block_reason=block_reason,
        detail={
            "fusion": fusion,
            "thresholds": policy.get("thresholds"),
            "hitRuleCount": len(rule_hits),
            "modelStatus": model.status,
            "executed": {"lists": True, "rules": True, "model": model.status == "ok"},
        },
    )
