"""审核工作台接口。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import CurrentUser, DbSession, require
from app.core.errors import RiskError
from app.core.security import Perm
from app.db.models import AppUser
from app.domain.enums import CASE_CONCLUSION_LABEL, CASE_STATUS_LABEL, EVENT_TYPE_LABEL, RISK_LEVEL_LABEL
from app.services import cases as case_service
from app.services import profile as profile_service

router = APIRouter(prefix="/cases", tags=["审核工作台"])


@router.get("", summary="案件列表（多维筛选 + 分页）")
async def list_cases(
    db: DbSession,
    _: Annotated[AppUser, Depends(require(Perm.CASE_READ))],
    risk_level: str | None = None,
    event_type: str | None = None,
    status: str | None = None,
    decision: str | None = None,
    user_id: str | None = None,
    assignee_id: int | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
) -> dict:
    result = await case_service.list_cases(
        db, risk_level=risk_level, event_type=event_type, status=status, decision=decision,
        user_id=user_id, assignee_id=assignee_id, created_from=created_from, created_to=created_to,
        page=page, page_size=page_size,
    )
    result["enums"] = {
        "riskLevel": RISK_LEVEL_LABEL, "status": CASE_STATUS_LABEL,
        "eventType": EVENT_TYPE_LABEL, "conclusion": CASE_CONCLUSION_LABEL,
    }
    return result


@router.get("/{case_no}", summary="案件详情（冻结证据 + 处置时间线）")
async def case_detail(
    case_no: str, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.CASE_READ))]
) -> dict:
    detail = await case_service.case_detail(db, case_no)
    detail["profile"] = await profile_service.user_profile(db, detail["userId"])
    return detail


@router.get("/{case_no}/profile", summary="涉事用户实时画像")
async def case_profile(
    case_no: str, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.CASE_READ))]
) -> dict:
    case = await case_service.get_by_no(db, case_no)
    return await profile_service.user_profile(db, case.user_id)


@router.post("/{case_no}/claim", summary="领取案件（并发冲突返回 409）")
async def claim(case_no: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.CASE_CLAIM))]) -> dict:
    case = await case_service.get_by_no(db, case_no)
    await case_service.claim_case(db, case_id=case.id, user=user)
    return await case_service.case_detail(db, case_no)


@router.post("/{case_no}/release", summary="释放案件")
async def release(
    case_no: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.CASE_CLAIM))],
    note: str | None = None,
) -> dict:
    case = await case_service.get_by_no(db, case_no)
    await case_service.release_case(db, case_id=case.id, user=user, note=note)
    return await case_service.case_detail(db, case_no)


@router.post("/{case_no}/transfer", summary="转派案件")
async def transfer(
    case_no: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.CASE_CLAIM))],
    target_user_id: int = Query(...), note: str | None = None,
) -> dict:
    case = await case_service.get_by_no(db, case_no)
    await case_service.transfer_case(db, case_id=case.id, user=user, target_user_id=target_user_id, note=note)
    return await case_service.case_detail(db, case_no)


@router.post("/{case_no}/dispose", summary="提交复核结论与处置动作（需二次确认）")
async def dispose(
    case_no: str, payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.CASE_DISPOSE))],
) -> dict:
    case = await case_service.get_by_no(db, case_no)
    try:
        await case_service.dispose_case(
            db, case_id=case.id, user=user,
            conclusion=payload.get("conclusion", ""),
            note=payload.get("note", ""),
            actions=payload.get("actions") or [],
            confirmed=bool(payload.get("confirmed")),
            context=payload.get("context") or {},
            llm_review_id=payload.get("llmReviewId"),
        )
    except case_service.PartialDisposalFailure as exc:
        detail = await case_service.case_detail(db, case_no)
        raise RiskError(exc.message, detail={**exc.to_payload()["error"], "case": detail}) from exc
    return await case_service.case_detail(db, case_no)


@router.post("/{case_no}/llm-review", summary="LLM 辅助研判（真实远程调用，不自动处置）")
async def llm_review(
    case_no: str, db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.LLM_USE))],
) -> dict:
    """基于案件已有证据调用远程 LLM 生成研判摘要与疑点。

    约束：LLM 不参与放行/拒绝判定，不修改规则，不执行任何处置动作；
    未配置 API Key 时返回 503；超时/限流/格式非法一律显式失败，不做本地降级。
    """
    from app.services import llm as llm_service

    case = await case_service.get_by_no(db, case_no)
    return await llm_service.review_case(db, case=case, user=user)


@router.get("/{case_no}/llm-reviews", summary="LLM 研判历史")
async def llm_reviews(
    case_no: str, db: DbSession,
    _: Annotated[AppUser, Depends(require(Perm.LLM_USE))],
) -> dict:
    from app.services import llm as llm_service

    case = await case_service.get_by_no(db, case_no)
    return {"items": await llm_service.list_reviews(db, case.id)}


@router.post("/{case_no}/archive", summary="归档案件")
async def archive(
    case_no: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.CASE_ARCHIVE))],
    note: str | None = None,
) -> dict:
    case = await case_service.get_by_no(db, case_no)
    await case_service.archive_case(db, case_id=case.id, user=user, note=note)
    return await case_service.case_detail(db, case_no)
