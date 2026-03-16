"""态势大盘统计。每个指标都附带口径说明，避免口径歧义（PRD FR-13）。

口径约定：
- 事件量 = 去重后的有效接入事件数（risk_decisions 一行对应一个事件）；非法请求与依赖故障另计。
- 初始拦截率 = 初始决策为 Reject 的事件数 / 成功获得初始决策的事件数。
- Challenge 的后续流转另记「最终结果」指标，不会把同一事件重复计入初始分母。
- 规则排行按去重事件的命中次数统计；一次事件可命中多条规则，命中次数之和可能大于事件量。
- 预估防护金额为**估算值**，按币种分开，不做跨币种相加，且明确区别于「已实际挽回」。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailure
from app.core.timeutil import iso, utcnow

SCOPE_NOTE = {
    "eventVolume": "去重后的有效接入事件数（成功获得初始决策的事件）",
    "rejectRate": "初始 Reject 事件数 / 成功获得初始决策的事件数",
    "ruleRanking": "按去重事件的命中次数统计，命中次数之和可能大于事件量",
    "protectedAmount": "预估值，非实际挽回；按币种分开，不跨币种相加",
    "challengeRate": "Challenge 事件中验证通过的比例（最终结果口径，不计入初始分母）",
}


async def _scalar(session: AsyncSession, sql: str, params: dict[str, Any] | None = None) -> Any:
    return (await session.execute(text(sql), params or {})).scalar_one()


async def dashboard(
    session: AsyncSession, *, hours: int = 24, environment: str | None = None,
    bucket_minutes: int = 60, time_basis: str = "event_time",
) -> dict[str, Any]:
    """态势大盘。

    time_basis：
      - event_time（默认）：按**业务发生时间**统计，反映真实业务节奏（演示数据集含 30 天历史）
      - decided_at：按**系统决策时间**统计，反映系统实际处理节奏
    两种口径在返回值中显式标注，避免把「历史回放」误读成「实时流量」。
    """
    if time_basis not in ("event_time", "decided_at"):
        raise ValidationFailure("timeBasis 只能是 event_time 或 decided_at")
    since = utcnow() - timedelta(hours=hours)
    env_filter = " AND d.environment = :env" if environment else ""
    params: dict[str, Any] = {"since": since}
    if environment:
        params["env"] = environment

    tcol = "e.event_time" if time_basis == "event_time" else "d.decided_at"
    base = (
        f"FROM risk_decisions d JOIN risk_events e ON e.event_id = d.event_id "
        f"WHERE {tcol} >= :since{env_filter}"
    )
    base_plain = f"FROM risk_decisions d WHERE ({tcol} >= :since){env_filter.replace('d.', 'd.')}"

    total_events = int(await _scalar(session, f"SELECT count(*) {base}", params))

    decision_rows = (
        await session.execute(
            text(f"SELECT d.decision, count(*) {base} GROUP BY d.decision"), params
        )
    ).all()
    decision_dist = {r[0]: int(r[1]) for r in decision_rows}

    level_rows = (
        await session.execute(
            text(f"SELECT d.risk_level, count(*) {base} GROUP BY d.risk_level"), params
        )
    ).all()
    level_dist = {r[0]: int(r[1]) for r in level_rows}

    scenario_rows = (
        await session.execute(
            text(f"SELECT d.event_type, count(*) {base} GROUP BY d.event_type"), params
        )
    ).all()
    scenario_dist = {r[0]: int(r[1]) for r in scenario_rows}

    rejected = decision_dist.get("Reject", 0)
    reject_rate = round(rejected / total_events, 4) if total_events else None

    # 趋势：按时间桶（用 make_interval(mins => n) 避免 asyncpg 对 interval 参数的编码差异）
    trend_rows = (
        await session.execute(
            text(
                f"""
                SELECT date_bin(make_interval(mins => :bucket_minutes), {tcol}, TIMESTAMPTZ '2000-01-01') AS bucket,
                       count(*) AS total,
                       count(*) FILTER (WHERE d.decision = 'Reject') AS rejected,
                       count(*) FILTER (WHERE d.decision = 'Review') AS review,
                       count(*) FILTER (WHERE d.decision = 'Challenge') AS challenge,
                       count(*) FILTER (WHERE d.decision = 'Pass') AS passed,
                       coalesce(avg(d.latency_ms), 0) AS avg_latency
                  {base}
                 GROUP BY bucket ORDER BY bucket ASC
                """
            ),
            {**params, "bucket_minutes": max(1, int(bucket_minutes))},
        )
    ).all()
    trend = [
        {
            "bucket": iso(r[0]),
            "total": int(r[1]),
            "rejected": int(r[2]),
            "review": int(r[3]),
            "challenge": int(r[4]),
            "passed": int(r[5]),
            "rejectRate": round(int(r[2]) / int(r[1]), 4) if int(r[1]) else None,
            "avgLatencyMs": round(float(r[6]), 2),
        }
        for r in trend_rows
    ]

    # 规则排行（展开 JSONB 命中的规则编码，按去重事件计数）
    rule_rows = (
        await session.execute(
            text(
                f"""
                SELECT hit->>'code' AS code,
                       max(hit->>'name') AS name,
                       count(DISTINCT d.decision_id) AS hits,
                       sum((hit->>'score')::numeric) AS score_sum,
                       max(hit->>'severity') AS severity
                  FROM risk_decisions d
                  JOIN risk_events e ON e.event_id = d.event_id,
                       jsonb_array_elements(d.rule_hits) AS hit
                 WHERE {tcol} >= :since{env_filter}
                 GROUP BY code ORDER BY hits DESC LIMIT 15
                """
            ),
            params,
        )
    ).all()
    rule_ranking = [
        {
            "code": r[0], "name": r[1], "hits": int(r[2]),
            "scoreSum": float(r[3] or 0), "severity": r[4],
            "shareOfEvents": round(int(r[2]) / total_events, 4) if total_events else None,
        }
        for r in rule_rows
    ]

    # 预估防护金额（按币种，去重业务单据）
    amount_rows = (
        await session.execute(
            text(
                f"""
                SELECT currency, sum(amount) AS amount, count(DISTINCT doc_id) AS docs FROM (
                    SELECT o.currency AS currency, o.amount AS amount, o.order_id AS doc_id
                      FROM orders o
                      JOIN risk_decisions d ON d.decision_id = o.decision_id
                      JOIN risk_events e ON e.event_id = d.event_id
                     WHERE o.status IN ('rejected','cancelled') AND {tcol} >= :since{env_filter}
                    UNION ALL
                    SELECT ct.currency AS currency, ct.face_value AS amount, cg.coupon_id AS doc_id
                      FROM coupon_grants cg
                      JOIN coupon_templates ct ON ct.code = cg.template_code
                      JOIN risk_decisions d ON d.decision_id = cg.decision_id
                      JOIN risk_events e ON e.event_id = d.event_id
                     WHERE cg.status = 'rejected' AND {tcol} >= :since{env_filter}
                    UNION ALL
                    SELECT r.currency AS currency, r.amount AS amount, r.refund_id AS doc_id
                      FROM refund_applications r
                      JOIN risk_decisions d ON d.decision_id = r.decision_id
                      JOIN risk_events e ON e.event_id = d.event_id
                     WHERE r.status = 'rejected' AND {tcol} >= :since{env_filter}
                ) t GROUP BY currency
                """
            ),
            {**params, "env": environment} if environment else params,
        )
    ).all()
    protected = [
        {"currency": r[0], "amount": float(r[1] or 0), "documentCount": int(r[2])} for r in amount_rows
    ]

    # 挑战指标
    ch_rows = (
        await session.execute(
            text(
                "SELECT status, count(*) FROM challenges WHERE created_at >= :since GROUP BY status"
            ),
            params,
        )
    ).all()
    ch_dist = {r[0]: int(r[1]) for r in ch_rows}
    ch_total = sum(ch_dist.values())
    challenge_rate = round(ch_dist.get("verified", 0) / ch_total, 4) if ch_total else None

    # 审核积压
    case_rows = (
        await session.execute(text("SELECT status, count(*) FROM risk_cases GROUP BY status"))
    ).all()
    case_dist = {r[0]: int(r[1]) for r in case_rows}

    # 延迟分位
    latency = (
        await session.execute(
            text(
                f"SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY d.latency_ms), "
                f"percentile_cont(0.95) WITHIN GROUP (ORDER BY d.latency_ms), "
                f"percentile_cont(0.99) WITHIN GROUP (ORDER BY d.latency_ms) {base}"
            ),
            params,
        )
    ).first()

    # 非法请求与依赖故障单独统计
    invalid = int(
        await _scalar(
            session,
            "SELECT count(*) FROM audit_logs WHERE action = 'event_invalid' AND created_at >= :since"
            if environment is None
            else "SELECT count(*) FROM audit_logs WHERE action = 'event_invalid' AND created_at >= :since",
            params,
        )
    )

    return {
        "window": {
            "hours": hours, "from": iso(since), "to": iso(utcnow()),
            "environment": environment, "timeBasis": time_basis,
            "timeBasisNote": (
                "按业务发生时间统计，可反映含历史回放在内的真实业务节奏"
                if time_basis == "event_time" else "按系统决策时间统计，反映系统实际处理节奏"
            ),
        },
        "scopeNotes": SCOPE_NOTE,
        "cards": {
            "totalEvents": total_events,
            "rejected": rejected,
            "reviewPending": case_dist.get("pending", 0),
            "reviewing": case_dist.get("reviewing", 0),
            "challengeTotal": ch_total,
            "invalidRequests": invalid,
        },
        "rejectRate": reject_rate,
        "challengeSuccessRate": challenge_rate,
        "decisionDistribution": decision_dist,
        "riskLevelDistribution": level_dist,
        "scenarioDistribution": scenario_dist,
        "challengeDistribution": ch_dist,
        "caseDistribution": case_dist,
        "ruleRanking": rule_ranking,
        "protectedAmount": protected,
        "latency": {
            "p50Ms": round(float(latency[0]), 2) if latency and latency[0] is not None else None,
            "p95Ms": round(float(latency[1]), 2) if latency and latency[1] is not None else None,
            "p99Ms": round(float(latency[2]), 2) if latency and latency[2] is not None else None,
        },
        "trend": trend,
    }


async def recent_decisions(session: AsyncSession, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT decision_id, event_id, event_type, user_id, decision, risk_level,
                       final_score, case_id, decided_at, latency_ms
                  FROM risk_decisions ORDER BY decided_at DESC LIMIT :limit
                """
            ),
            {"limit": limit},
        )
    ).all()
    return [
        {
            "decisionId": r[0], "eventId": r[1], "eventType": r[2], "userId": r[3],
            "decision": r[4], "riskLevel": r[5], "finalScore": float(r[6]),
            "caseId": r[7], "decidedAt": iso(r[8]), "latencyMs": float(r[9]),
        }
        for r in rows
    ]


async def drift_check(session: AsyncSession, *, hours: int = 24) -> dict[str, Any]:
    """一致性自检：决策数、证据完整性、outbox 积压。"""
    since = utcnow() - timedelta(hours=hours)
    decisions = int(await _scalar(session, "SELECT count(*) FROM risk_decisions WHERE decided_at >= :since", {"since": since}))
    events = int(await _scalar(session, "SELECT count(*) FROM risk_events WHERE received_at >= :since", {"since": since}))
    missing_evidence = int(
        await _scalar(
            session,
            "SELECT count(*) FROM risk_decisions WHERE decided_at >= :since AND "
            "(feature_snapshot = '{}'::jsonb OR jsonb_array_length(reasons) = 0)",
            {"since": since},
        )
    )
    outbox_pending = int(await _scalar(session, "SELECT count(*) FROM evidence_outbox WHERE status = 'pending'"))
    outbox_failed = int(await _scalar(session, "SELECT count(*) FROM evidence_outbox WHERE status = 'failed'"))
    return {
        "events": events,
        "decisions": decisions,
        "missingEvidence": missing_evidence,
        "outboxPending": outbox_pending,
        "outboxFailed": outbox_failed,
        "healthy": missing_evidence == 0 and outbox_failed == 0,
    }
