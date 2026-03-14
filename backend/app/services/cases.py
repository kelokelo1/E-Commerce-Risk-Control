"""案件流转：建案、领取、释放、转派、处置、归档。

并发协作（PRD FR-09）：
- 领取使用「状态 + revision」乐观锁，两名审核员同时领取只有一个成功，另一个收到 409 冲突；
- 处置必须填写原因与二次确认；任一处置动作失败则案件不进入「已处置」；
- 已归档案件不可覆盖历史结论，复核走新的操作链。
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.core.errors import CaseStateError, Conflict, NotFound, PermissionDenied
from app.core.metrics import cases_by_status, cases_pending, disposal_total
from app.core.timeutil import iso, utcnow
from app.db.models import AppUser, CaseAction, CaseEvent, RiskCase, RiskDecision
from app.domain.enums import ActionStatus, CaseConclusion, CaseStatus, Decision, RiskLevel
from app.services import business as business_service

logger = logging.getLogger("risk.cases")

DISPOSABLE_STATUSES = {CaseStatus.PENDING, CaseStatus.REVIEWING}


def new_case_no() -> str:
    return f"RC{utcnow():%Y%m%d}{secrets.token_hex(3).upper()}"


async def create_case(
    session: AsyncSession,
    *,
    decision: RiskDecision,
    scenario_tag: str | None = None,
    tags: list[str] | None = None,
) -> RiskCase:
    """为中高风险决策建案。同一 decision 只建一次（唯一约束兜底）。"""
    existing = (
        await session.execute(select(RiskCase).where(RiskCase.decision_id == decision.decision_id))
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    case = RiskCase(
        case_no=new_case_no(),
        decision_id=decision.decision_id,
        event_id=decision.event_id,
        event_type=decision.event_type,
        user_id=decision.user_id,
        scenario_tag=scenario_tag,
        risk_level=decision.risk_level,
        decision=decision.decision,
        score=decision.final_score,
        status=CaseStatus.PENDING,
        priority=10 if decision.risk_level == RiskLevel.HIGH else 50,
        evidence_frozen={
            "decisionId": decision.decision_id,
            "strategyVersion": decision.strategy_version,
            "strategyVersionId": decision.strategy_version_id,
            "featureVersion": decision.feature_version,
            "modelVersion": decision.model_version,
            "finalScore": float(decision.final_score),
            "ruleScore": float(decision.rule_score),
            "modelScore": float(decision.model_score) if decision.model_score is not None else None,
            "scoreSource": decision.score_source,
            "ruleHits": decision.rule_hits,
            "listEvidence": decision.list_evidence,
            "modelEvidence": decision.model_evidence,
            "featureSnapshot": decision.feature_snapshot,
            "reasons": decision.reasons,
            "arbitration": decision.arbitration,
            "frozenAt": iso(utcnow()),
            "note": "该快照为决策时冻结证据，与实时画像可能不同",
        },
        tags=tags or [],
    )
    session.add(case)
    await session.flush()
    session.add(
        CaseEvent(
            case_id=case.id,
            action="created",
            operator_name="system",
            note=f"事件 {decision.event_id} 判定为 {decision.decision}（{decision.final_score} 分）自动建案",
            detail={"decisionId": decision.decision_id, "score": float(decision.final_score)},
        )
    )
    await session.flush()
    decision.case_id = case.case_no
    logger.info("已创建风控案件 %s (decision=%s)", case.case_no, decision.decision_id)
    return case


async def claim_case(session: AsyncSession, *, case_id: int, user: AppUser) -> RiskCase:
    """领取案件。使用条件更新实现乐观并发控制。"""
    case = await _get(session, case_id)
    if case.status not in DISPOSABLE_STATUSES:
        raise CaseStateError(f"案件当前状态为 {case.status}，不可领取")
    if case.assignee_id == user.id and case.status == CaseStatus.REVIEWING:
        return case
    if case.assignee_id is not None:
        raise Conflict(f"案件已被「{case.assignee_name}」领取，请刷新后重试")

    result = await session.execute(
        text(
            """
            UPDATE risk_cases
               SET status = 'reviewing', assignee_id = :uid, assignee_name = :uname,
                   claimed_at = now(), revision = revision + 1, updated_at = now()
             WHERE id = :cid AND status = 'pending' AND assignee_id IS NULL
            """
        ),
        {"uid": user.id, "uname": user.display_name, "cid": case_id},
    )
    if result.rowcount == 0:
        raise Conflict("案件已被其他审核员领取，请刷新后重试")
    session.add(
        CaseEvent(case_id=case_id, action="claimed", operator_id=user.id,
                  operator_name=user.display_name, note="领取案件")
    )
    await session.flush()
    await session.refresh(case)
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="case_claim", object_type="risk_case", object_id=case.case_no,
        after={"status": "reviewing", "assignee": user.display_name}, reason="领取案件复核",
    )
    return case


async def release_case(session: AsyncSession, *, case_id: int, user: AppUser, note: str | None = None) -> RiskCase:
    case = await _get(session, case_id)
    if case.status != CaseStatus.REVIEWING:
        raise CaseStateError(f"案件当前状态为 {case.status}，不可释放")
    if case.assignee_id != user.id and user.role != "admin":
        raise PermissionDenied("只有领取人本人或管理员可以释放案件")
    case.status = CaseStatus.PENDING
    case.assignee_id = None
    case.assignee_name = None
    case.claimed_at = None
    case.revision += 1
    session.add(
        CaseEvent(case_id=case_id, action="released", operator_id=user.id,
                  operator_name=user.display_name, note=note or "释放案件")
    )
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="case_release", object_type="risk_case", object_id=case.case_no,
        before={"assignee": user.display_name}, after={"assignee": None}, reason=note,
    )
    return case


async def transfer_case(
    session: AsyncSession, *, case_id: int, user: AppUser, target_user_id: int, note: str | None = None
) -> RiskCase:
    case = await _get(session, case_id)
    if case.status not in DISPOSABLE_STATUSES:
        raise CaseStateError(f"案件当前状态为 {case.status}，不可转派")
    if case.assignee_id is not None and case.assignee_id != user.id and user.role != "admin":
        raise PermissionDenied("只有领取人本人或管理员可以转派案件")
    target = (await session.execute(select(AppUser).where(AppUser.id == target_user_id))).scalar_one_or_none()
    if target is None or not target.is_active:
        raise NotFound("目标审核员不存在或已停用")
    before = {"assignee": case.assignee_name}
    case.assignee_id = target.id
    case.assignee_name = target.display_name
    case.status = CaseStatus.REVIEWING
    case.claimed_at = case.claimed_at or utcnow()
    case.revision += 1
    session.add(
        CaseEvent(case_id=case_id, action="transferred", operator_id=user.id,
                  operator_name=user.display_name, note=note or f"转派给 {target.display_name}",
                  detail={"from": before["assignee"], "to": target.display_name})
    )
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="case_transfer", object_type="risk_case", object_id=case.case_no,
        before=before, after={"assignee": target.display_name}, reason=note,
    )
    return case


async def dispose_case(
    session: AsyncSession,
    *,
    case_id: int,
    user: AppUser,
    conclusion: str,
    note: str,
    actions: list[dict[str, Any]],
    confirmed: bool,
    context: dict[str, Any] | None = None,
    llm_review_id: int | None = None,
) -> RiskCase:
    """执行人工复核结论与全部处置动作。

    只有全部动作执行成功（或幂等空操作）才把案件标记为已处置；
    任何动作失败时保留失败原因与重试轨迹，案件仍停留在审核中。
    """
    if not confirmed:
        raise Conflict("处置操作需要二次确认（confirmed=true）")
    if conclusion not in {str(c) for c in CaseConclusion}:
        raise Conflict(f"不支持的处理结论: {conclusion}")
    if not note or len(note.strip()) < 5:
        raise Conflict("处置原因备注至少 5 个字符，作为审计依据")
    if not actions:
        raise Conflict("至少需要选择一个处置动作")

    case = await _get(session, case_id)
    if case.status == CaseStatus.ARCHIVED:
        raise CaseStateError("案件已归档，不可直接覆盖历史结论；请发起复核流程生成新的操作链")
    if case.status == CaseStatus.DISPOSED:
        raise CaseStateError("案件已处置完成，如需变更请先归档后发起复核")
    if case.assignee_id is not None and case.assignee_id != user.id and user.role != "admin":
        raise PermissionDenied("只有案件领取人可以提交处置结论")
    if case.status == CaseStatus.PENDING:
        case.status = CaseStatus.REVIEWING
        case.assignee_id = user.id
        case.assignee_name = user.display_name
        case.claimed_at = utcnow()

    ctx = dict(context or {})
    events = (
        await session.execute(
            text("SELECT payload FROM risk_events WHERE event_id = :eid"), {"eid": case.event_id}
        )
    ).first()
    if events is not None and events[0]:
        payload = events[0]
        for key in ("order_id", "coupon_id", "refund_id", "payment_id"):
            ctx.setdefault(key, payload.get(key))

    results: list[dict[str, Any]] = []
    all_ok = True
    for spec in actions:
        action_type = spec.get("actionType") or spec.get("action_type")
        target_type = spec.get("targetType") or spec.get("target_type")
        target_value = spec.get("targetValue") or spec.get("target_value")
        idem = spec.get("idempotencyKey") or f"{case.case_no}:{action_type}:{target_value or '-'}"
        existing = (
            await session.execute(select(CaseAction).where(CaseAction.idempotency_key == idem))
        ).scalar_one_or_none()
        if existing is not None and existing.status == ActionStatus.SUCCESS:
            results.append({**existing.result, "actionType": action_type, "idempotentReplay": True})
            continue
        row = existing or CaseAction(
            case_id=case.id, action_type=action_type, target_type=target_type,
            target_value=target_value, idempotency_key=idem,
            operator_id=user.id, operator_name=user.display_name,
            # 显式初始化：Python 侧 default 要到 flush 才生效，直接做 += 会得到 None
            attempts=0, status=ActionStatus.PENDING, result={}, history=[],
        )
        if existing is None:
            session.add(row)
        row.attempts = int(row.attempts or 0) + 1
        row.status = ActionStatus.RUNNING
        await session.flush()
        try:
            outcome = await business_service.execute_disposal(
                session, action_type=action_type, case=case, target_type=target_type,
                target_value=target_value, context={**ctx, "reason": note}, operator_name=user.display_name,
            )
        except Exception as exc:  # noqa: BLE001 - 单动作失败要保留可重试状态
            outcome = {
                "applied": False, "status": str(ActionStatus.FAILED),
                "detail": {"reason": str(exc)}, "before": {}, "after": {},
            }
            logger.exception("处置动作失败 case=%s action=%s", case.case_no, action_type)
        row.status = outcome["status"]
        row.result = {
            "actionType": action_type,
            "applied": outcome["applied"],
            "detail": outcome["detail"],
            "before": outcome["before"],
            "after": outcome["after"],
        }
        row.history = [
            *(row.history or []),
            {"attempt": row.attempts, "status": outcome["status"], "at": iso(utcnow()),
             "operator": user.display_name, "detail": outcome["detail"]},
        ]
        row.last_error = None if outcome["status"] != ActionStatus.FAILED else str(outcome["detail"].get("reason"))
        row.executed_at = utcnow()
        disposal_total.labels(action_type=str(action_type), status=str(outcome["status"])).inc()
        if outcome["status"] == ActionStatus.FAILED:
            all_ok = False
        results.append({**row.result, "idempotentReplay": False, "targetType": target_type,
                        "targetValue": target_value, "attempts": row.attempts})
        await session.flush()

    case.conclusion = conclusion
    case.conclusion_note = note
    case.disposed_by = user.id
    case.disposed_by_name = user.display_name
    case.disposed_at = utcnow()
    case.revision += 1
    if all_ok:
        case.status = CaseStatus.DISPOSED
    session.add(
        CaseEvent(
            case_id=case.id, action="disposed" if all_ok else "dispose_partial_failed",
            operator_id=user.id, operator_name=user.display_name, note=note,
            detail={"conclusion": conclusion, "actions": results, "llmReviewId": llm_review_id},
        )
    )
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="case_dispose", object_type="risk_case", object_id=case.case_no,
        before={"status": str(CaseStatus.REVIEWING)}, 
        after={"status": str(case.status), "conclusion": conclusion,
               "actions": [{"actionType": r.get("actionType"), "status": r.get("detail", {}).get("reason") or "ok"} for r in results]},
        reason=note, result="success" if all_ok else "partial_failure",
    )
    if not all_ok:
        raise PartialDisposalFailure(
            "部分处置动作执行失败，案件未标记为已处置；可查看失败原因后重试", case, results
        )
    await refresh_metrics(session)
    return case


class PartialDisposalFailure(Conflict):
    code = "DISPOSAL_PARTIAL_FAILURE"

    def __init__(self, message: str, case: RiskCase, results: list[dict[str, Any]]):
        super().__init__(message, detail={"caseNo": case.case_no, "actions": results})
        self.case = case
        self.results = results


async def archive_case(session: AsyncSession, *, case_id: int, user: AppUser, note: str | None = None) -> RiskCase:
    case = await _get(session, case_id)
    if case.status not in (CaseStatus.DISPOSED, CaseStatus.REVIEWING):
        raise CaseStateError(f"案件当前状态为 {case.status}，不可归档")
    if case.status == CaseStatus.REVIEWING and not case.conclusion:
        raise CaseStateError("案件尚未录入复核结论，不能归档")
    before = {"status": str(case.status)}
    case.status = CaseStatus.ARCHIVED
    case.archived_at = utcnow()
    case.revision += 1
    session.add(
        CaseEvent(case_id=case.id, action="archived", operator_id=user.id,
                  operator_name=user.display_name, note=note or "归档案件")
    )
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="case_archive", object_type="risk_case", object_id=case.case_no,
        before=before, after={"status": "archived"}, reason=note,
    )
    await refresh_metrics(session)
    return case


async def _get(session: AsyncSession, case_id: int) -> RiskCase:
    case = (await session.execute(select(RiskCase).where(RiskCase.id == case_id))).scalar_one_or_none()
    if case is None:
        raise NotFound(f"案件不存在: {case_id}")
    return case


async def get_by_no(session: AsyncSession, case_no: str) -> RiskCase:
    case = (await session.execute(select(RiskCase).where(RiskCase.case_no == case_no))).scalar_one_or_none()
    if case is None:
        raise NotFound(f"案件不存在: {case_no}")
    return case


async def list_cases(
    session: AsyncSession,
    *,
    risk_level: str | None = None,
    event_type: str | None = None,
    status: str | None = None,
    assignee_id: int | None = None,
    decision: str | None = None,
    user_id: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    conds = []
    params: dict[str, Any] = {}
    if risk_level:
        conds.append("risk_level = :risk_level")
        params["risk_level"] = risk_level
    if event_type:
        conds.append("event_type = :event_type")
        params["event_type"] = event_type
    if status:
        conds.append("status = :status")
        params["status"] = status
    if assignee_id is not None:
        conds.append("assignee_id = :assignee_id")
        params["assignee_id"] = assignee_id
    if decision:
        conds.append("decision = :decision")
        params["decision"] = decision
    if user_id:
        conds.append("user_id = :user_id")
        params["user_id"] = user_id
    if created_from:
        conds.append("created_at >= :created_from")
        params["created_from"] = created_from
    if created_to:
        conds.append("created_at <= :created_to")
        params["created_to"] = created_to
    where = ("WHERE " + " AND ".join(conds)) if conds else ""

    total = (
        await session.execute(text(f"SELECT count(*) FROM risk_cases {where}"), params)
    ).scalar_one()
    params.update({"limit": page_size, "offset": (page - 1) * page_size})
    rows = (
        await session.execute(
            text(
                f"""SELECT id, case_no, decision_id, event_id, event_type, user_id, scenario_tag,
                           risk_level, decision, score, status, priority, assignee_id, assignee_name,
                           claimed_at, conclusion, conclusion_note, disposed_by_name, disposed_at,
                           archived_at, created_at, updated_at, tags
                      FROM risk_cases {where}
                     ORDER BY priority ASC, created_at DESC
                     LIMIT :limit OFFSET :offset"""
            ),
            params,
        )
    ).all()
    items = [
        {
            "id": r[0], "caseNo": r[1], "decisionId": r[2], "eventId": r[3], "eventType": r[4],
            "userId": r[5], "scenarioTag": r[6], "riskLevel": r[7], "decision": r[8],
            "score": float(r[9]), "status": r[10], "priority": r[11], "assigneeId": r[12],
            "assigneeName": r[13], "claimedAt": iso(r[14]), "conclusion": r[15],
            "conclusionNote": r[16], "disposedByName": r[17], "disposedAt": iso(r[18]),
            "archivedAt": iso(r[19]), "createdAt": iso(r[20]), "updatedAt": iso(r[21]), "tags": r[22],
        }
        for r in rows
    ]
    return {"total": int(total), "page": page, "pageSize": page_size, "items": items}


async def case_detail(session: AsyncSession, case_no: str) -> dict[str, Any]:
    case = await get_by_no(session, case_no)
    # 显式重新查询处置动作与操作链：
    # case.actions 关系可能在本次请求中被缓存（新增动作尚未反映），直接查库更可靠。
    action_rows = (
        await session.execute(
            select(CaseAction).where(CaseAction.case_id == case.id).order_by(CaseAction.id)
        )
    ).scalars().all()
    events = (
        await session.execute(
            text(
                "SELECT action, operator_name, note, detail, created_at FROM case_events "
                "WHERE case_id = :cid ORDER BY id ASC"
            ),
            {"cid": case.id},
        )
    ).all()
    return {
        "id": case.id,
        "caseNo": case.case_no,
        "decisionId": case.decision_id,
        "eventId": case.event_id,
        "eventType": case.event_type,
        "userId": case.user_id,
        "scenarioTag": case.scenario_tag,
        "riskLevel": case.risk_level,
        "decision": case.decision,
        "score": float(case.score),
        "status": str(case.status),
        "priority": case.priority,
        "assigneeId": case.assignee_id,
        "assigneeName": case.assignee_name,
        "claimedAt": iso(case.claimed_at),
        "conclusion": case.conclusion,
        "conclusionNote": case.conclusion_note,
        "disposedByName": case.disposed_by_name,
        "disposedAt": iso(case.disposed_at),
        "archivedAt": iso(case.archived_at),
        "createdAt": iso(case.created_at),
        "updatedAt": iso(case.updated_at),
        "revision": case.revision,
        "tags": case.tags,
        "evidenceFrozen": case.evidence_frozen,
        "actions": [
            {
                "id": a.id, "actionType": a.action_type, "targetType": a.target_type,
                "targetValue": a.target_value, "status": str(a.status), "attempts": a.attempts,
                "maxAttempts": a.max_attempts, "lastError": a.last_error, "result": a.result,
                "history": a.history, "operatorName": a.operator_name,
                "executedAt": iso(a.executed_at),
            }
            for a in action_rows
        ],
        "timeline": [
            {"action": e[0], "operatorName": e[1], "note": e[2], "detail": e[3], "at": iso(e[4])}
            for e in events
        ],
    }


async def refresh_metrics(session: AsyncSession) -> None:
    rows = (
        await session.execute(text("SELECT status, count(*) FROM risk_cases GROUP BY status"))
    ).all()
    total_pending = 0
    for status, count in rows:
        cases_by_status.labels(status=str(status)).set(int(count))
        if status == CaseStatus.PENDING:
            total_pending = int(count)
    cases_pending.set(total_pending)
