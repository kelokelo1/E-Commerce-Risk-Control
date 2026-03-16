"""用户画像：事实与推测分离展示。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import iso, utcnow


async def user_profile(session: AsyncSession, user_id: str) -> dict[str, Any]:
    profile = (
        await session.execute(
            text(
                "SELECT user_id, nickname, phone, email, registered_at, register_ip,"
                " register_device_id, register_source, account_status, risk_tags"
                " FROM user_profiles WHERE user_id = :uid"
            ),
            {"uid": user_id},
        )
    ).first()

    facts: dict[str, Any] = {}
    inferences: dict[str, Any] = {}

    if profile is None:
        facts["exists"] = False
        inferences["note"] = "该用户没有档案记录，可能为未注册或已清理账号"
    else:
        age_days = (utcnow() - profile[4]).total_seconds() // 86400
        facts = {
            "exists": True,
            "userId": profile[0], "nickname": profile[1], "phone": profile[2],
            "email": profile[3], "registeredAt": iso(profile[4]), "registerIp": profile[5],
            "registerDeviceId": profile[6], "registerSource": profile[7],
            "accountStatus": profile[8], "accountAgeDays": int(age_days),
            "riskTags": profile[9] or [],
        }

    counts = (
        await session.execute(
            text(
                """
                SELECT
                  (SELECT count(*) FROM risk_decisions WHERE user_id = :uid) AS decisions,
                  (SELECT count(*) FROM risk_decisions WHERE user_id = :uid AND decision = 'Reject') AS rejected,
                  (SELECT count(*) FROM risk_cases WHERE user_id = :uid) AS cases,
                  (SELECT count(*) FROM risk_cases WHERE user_id = :uid AND conclusion = 'confirmed_fraud') AS confirmed,
                  (SELECT count(*) FROM orders WHERE user_id = :uid) AS orders,
                  (SELECT count(*) FROM orders WHERE user_id = :uid AND status = 'paid') AS paid_orders,
                  (SELECT count(*) FROM refund_applications WHERE user_id = :uid) AS refunds,
                  (SELECT count(*) FROM refund_applications WHERE user_id = :uid AND status = 'refunded') AS refunded,
                  (SELECT count(*) FROM coupon_grants WHERE user_id = :uid AND status = 'granted') AS coupons
                """
            ),
            {"uid": user_id},
        )
    ).first()
    facts["behaviour"] = {
        "decisionCount": int(counts[0]), "rejectedCount": int(counts[1]),
        "caseCount": int(counts[2]), "confirmedFraudCases": int(counts[3]),
        "orderCount": int(counts[4]), "paidOrderCount": int(counts[5]),
        "refundApplyCount": int(counts[6]), "refundSuccessCount": int(counts[7]),
        "couponGrantedCount": int(counts[8]),
    }

    lists = (
        await session.execute(
            text(
                "SELECT list_type, entity_type, entity_value, reason, created_at, effective_to"
                " FROM risk_list_entries WHERE (entity_type='user' AND entity_value=:uid)"
                " ORDER BY created_at DESC LIMIT 20"
            ),
            {"uid": user_id},
        )
    ).all()
    facts["listMemberships"] = [
        {"listType": r[0], "entityType": r[1], "entityValue": r[2], "reason": r[3],
         "createdAt": iso(r[4]), "effectiveTo": iso(r[5])}
        for r in lists
    ]

    cases = (
        await session.execute(
            text(
                "SELECT case_no, event_type, risk_level, decision, score, status, conclusion,"
                " conclusion_note, created_at FROM risk_cases WHERE user_id = :uid"
                " ORDER BY created_at DESC LIMIT 20"
            ),
            {"uid": user_id},
        )
    ).all()
    facts["cases"] = [
        {"caseNo": r[0], "eventType": r[1], "riskLevel": r[2], "decision": r[3], "score": float(r[4]),
         "status": r[5], "conclusion": r[6], "conclusionNote": r[7], "createdAt": iso(r[8])}
        for r in cases
    ]

    recent = (
        await session.execute(
            text(
                "SELECT event_id, event_type, decision, risk_level, final_score, decided_at"
                " FROM risk_decisions WHERE user_id = :uid ORDER BY decided_at DESC LIMIT 15"
            ),
            {"uid": user_id},
        )
    ).all()
    facts["recentDecisions"] = [
        {"eventId": r[0], "eventType": r[1], "decision": r[2], "riskLevel": r[3],
         "finalScore": float(r[4]), "decidedAt": iso(r[5])}
        for r in recent
    ]

    # 推测部分：明确标注为规则/模型推断，不是既成事实
    if facts.get("exists"):
        b = facts["behaviour"]
        if b["confirmedFraudCases"] > 0:
            inferences["riskLevelSuggestion"] = "high"
            inferences["basis"] = [f"存在 {b['confirmedFraudCases']} 起已确认违规案件（人工结论）"]
        elif b["rejectedCount"] >= 3:
            inferences["riskLevelSuggestion"] = "medium"
            inferences["basis"] = [f"历史被拦截 {b['rejectedCount']} 次（系统规则/模型推断，未经人工确认）"]
        else:
            inferences["riskLevelSuggestion"] = "low"
            inferences["basis"] = ["无已确认违规记录"]
        inferences["disclaimer"] = "以上为系统推断，不等同于已确认事实；最终结论以人工复核为准。"

    return {
        "userId": user_id,
        "facts": facts,
        "inferences": inferences,
        "generatedAt": iso(utcnow()),
    }
