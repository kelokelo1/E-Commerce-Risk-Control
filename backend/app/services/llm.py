"""LLM 辅助研判（可选功能）。

硬性约束（PRD FR-15 / U-05）：
- 只调用真实的远程 OpenAI 兼容接口；**没有本地模型、模板或规则输出替代成功结果**；
- 未配置 API Key 时功能明确为「未配置」，接口返回 503，不做任何降级；
- 超时、限流、配额不足、返回格式非法都必须显式失败并记录，可人工重试；
- LLM 不参与放行/拒绝、不修改规则、不执行处置；
- 输入按必要性脱敏：不发送 API Key，不发送与案件无关的个人资料。
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import LLMFailure, LLMNotConfigured
from app.core.metrics import llm_calls
from app.db.models import AppUser, LlmReview, RiskCase

logger = logging.getLogger("risk.llm")

PROMPT_VERSION = "pr-v1.0"

# 允许的建议动作编码：必须与系统的处置动作类型一致，否则建议无法被执行
ALLOWED_ACTIONS = (
    "pass_action", "reject_action", "cancel_order", "reject_refund", "approve_refund",
    "blacklist_user", "ban_device", "blacklist_ip", "blacklist_address", "blacklist_phone",
    "revoke_coupon", "freeze_account",
)

SYSTEM_PROMPT = f"""你是电商风控案件研判助手。你只能基于用户提供的案件证据作答，
不得引入外部事实，不得给出自动执行动作的指令。

严格输出 JSON，字段如下：
{{
  "summary": "不超过 200 字的案情摘要",
  "suspiciousPoints": [{{"point": "疑点描述", "evidenceRef": "引用的证据字段名"}}],
  "uncertainPoints": [{{"point": "无法从证据确认的推断", "reason": "缺失的信息"}}],
  "suggestedConclusion": "confirmed_fraud | false_positive | insufficient | need_more_info",
  "suggestedActions": [{{"actionType": "动作编码", "rationale": "依据"}}],
  "confidence": 0.0
}}

硬性约束：
1. suspiciousPoints 里的每一条必须能用 evidenceRef 指回输入证据中的字段路径；没有证据支持的推断
   必须放进 uncertainPoints，并说明缺失了什么信息。
2. suggestedActions.actionType 只能取以下值之一，不得自创动作名：
   {", ".join(ALLOWED_ACTIONS)}
3. 不要给出"立刻执行""已为你封禁"这类执行性表述——你只做研判建议，处置由人工确认后执行。
4. confidence 是你对本次研判结论的把握程度（0-1），证据不足时应低于 0.6。"""

ALLOWED_CONCLUSIONS = {"confirmed_fraud", "false_positive", "insufficient", "need_more_info"}


def build_evidence(case: RiskCase, profile: dict[str, Any] | None) -> dict[str, Any]:
    """构造最小必要证据集合并脱敏。"""
    frozen = case.evidence_frozen or {}
    snapshot = frozen.get("featureSnapshot") or {}
    values = (snapshot.get("values") or {}) if isinstance(snapshot, dict) else {}
    key_features = {
        k: values.get(k)
        for k in (
            "device_user_cnt_24h", "device_order_cnt_1h", "device_coupon_cnt_1h",
            "device_env_risk_score", "ip_user_cnt_24h", "ip_coupon_cnt_1h",
            "address_user_cnt_30d", "address_refund_cnt_30d",
            "user_refund_apply_cnt_24h", "user_refund_apply_rate_30d",
            "phone_refund_apply_rate_24h", "account_age_days", "gray_list_hit_cnt",
        )
    }
    payload = {
        "case": {
            "caseNo": case.case_no,
            "eventType": case.event_type,
            "riskLevel": case.risk_level,
            "decision": case.decision,
            "score": float(case.score),
            "scenarioTag": case.scenario_tag,
        },
        "ruleHits": [
            {"code": h.get("code"), "name": h.get("name"), "score": h.get("score"),
             "severity": h.get("severity"), "conditionExpr": h.get("conditionExpr"),
             "actualValues": h.get("actualValues")}
            for h in (frozen.get("ruleHits") or [])[:10]
        ],
        "listEvidence": [
            {"listType": h.get("listType"), "entityType": h.get("entityType"),
             "reason": h.get("reason")}
            for h in (frozen.get("listEvidence") or [])[:10]
        ],
        "modelEvidence": {
            "version": (frozen.get("modelEvidence") or {}).get("version"),
            "score": (frozen.get("modelEvidence") or {}).get("score"),
            "explanation": (frozen.get("modelEvidence") or {}).get("explanation", [])[:6],
        },
        "keyFeatures": key_features,
        "reasons": [r.get("text") for r in (frozen.get("reasons") or [])][:12],
        "profileFacts": {
            "accountAgeDays": (profile or {}).get("facts", {}).get("accountAgeDays"),
            "confirmedFraudCases": (profile or {}).get("facts", {}).get("behaviour", {}).get("confirmedFraudCases"),
            "rejectedCount": (profile or {}).get("facts", {}).get("behaviour", {}).get("rejectedCount"),
            "orderCount": (profile or {}).get("facts", {}).get("behaviour", {}).get("orderCount"),
        },
    }
    return payload


def validate_output(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise LLMFailure("LLM 返回内容不是合法 JSON 对象")
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise LLMFailure("LLM 返回缺少 summary 字段")
    conclusion = payload.get("suggestedConclusion")
    if conclusion not in ALLOWED_CONCLUSIONS:
        raise LLMFailure(f"LLM 返回的 suggestedConclusion 非法: {conclusion!r}")
    for key in ("suspiciousPoints", "uncertainPoints", "suggestedActions"):
        if not isinstance(payload.get(key), list):
            raise LLMFailure(f"LLM 返回字段 {key} 必须是数组")
    confidence = payload.get("confidence")
    if not isinstance(confidence, (int, float)) or not (0 <= float(confidence) <= 1):
        raise LLMFailure("LLM 返回的 confidence 必须是 0-1 之间的数字")
    return payload


async def review_case(session: AsyncSession, *, case: RiskCase, user: AppUser) -> dict[str, Any]:
    if not settings.llm_configured:
        llm_calls.labels(status="not_configured").inc()
        raise LLMNotConfigured(
            "LLM 辅助研判未配置：请在 .env 中设置 LLM_ENABLED=true 与 LLM_API_KEY。"
            "本系统不会使用本地模型或模板替代真实调用。"
        )

    from app.services.profile import user_profile

    profile = await user_profile(session, case.user_id)
    evidence = build_evidence(case, profile)
    started = time.perf_counter()
    status = "success"
    error: str | None = None
    usage: dict[str, Any] = {}
    content: dict[str, Any] = {}

    try:
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            resp = await client.post(
                f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.llm_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.llm_model,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": "案件证据（JSON）：\n"
                            + json.dumps(evidence, ensure_ascii=False, default=str),
                        },
                    ],
                },
            )
        if resp.status_code == 429:
            status = "rate_limited"
            raise LLMFailure(f"LLM 服务限流（HTTP 429）：{resp.text[:300]}")
        if resp.status_code >= 400:
            status = "error"
            raise LLMFailure(f"LLM 服务返回 HTTP {resp.status_code}：{resp.text[:300]}")
        body = resp.json()
        usage = body.get("usage") or {}
        raw = body["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            status = "invalid_output"
            raise LLMFailure(f"LLM 返回内容不是合法 JSON：{raw[:300]}") from exc
        content = validate_output(parsed)
    except LLMNotConfigured:
        raise
    except LLMFailure as exc:
        error = str(exc)
        if status == "success":
            status = "error"
    except httpx.TimeoutException as exc:
        status, error = "timeout", f"LLM 调用超时（{settings.llm_timeout_seconds}s）"
    except Exception as exc:  # noqa: BLE001
        status, error = "error", f"LLM 调用失败：{exc}"

    duration_ms = int((time.perf_counter() - started) * 1000)
    llm_calls.labels(status=status).inc()
    record = LlmReview(
        case_id=case.id,
        provider=settings.llm_base_url,
        model=settings.llm_model,
        prompt_version=PROMPT_VERSION,
        status=status,
        request_meta={
            "evidenceKeys": sorted(evidence.keys()),
            "promptVersion": PROMPT_VERSION,
            "temperature": 0.1,
            "note": "输入已按必要性裁剪；未发送 API Key 与无关个人资料",
        },
        response=content,
        error=error,
        usage=usage,
        duration_ms=duration_ms,
        requested_by=user.display_name,
    )
    session.add(record)
    await session.flush()

    if status != "success":
        raise LLMFailure(error or "LLM 调用失败", detail={"reviewId": record.id, "status": status})

    return {
        "reviewId": record.id,
        "status": status,
        "model": settings.llm_model,
        "provider": settings.llm_base_url,
        "promptVersion": PROMPT_VERSION,
        "durationMs": duration_ms,
        "usage": usage,
        "result": content,
        "disclaimer": "LLM 结论仅为辅助研判，不参与放行/拒绝判定，也不会自动执行任何处置动作。",
    }


async def list_reviews(session: AsyncSession, case_id: int) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(LlmReview).where(LlmReview.case_id == case_id).order_by(LlmReview.id.desc())
        )
    ).scalars().all()
    return [
        {
            "id": r.id, "status": r.status, "model": r.model, "promptVersion": r.prompt_version,
            "response": r.response, "error": r.error, "usage": r.usage, "durationMs": r.duration_ms,
            "requestedBy": r.requested_by, "createdAt": r.created_at.isoformat(),
        }
        for r in rows
    ]
