"""Challenge 验证接口。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, require
from app.core.errors import PermissionDenied
from app.core.security import Perm, Role, require_permission
from app.db.models import Challenge
from app.domain.enums import Decision
from app.engine.pipeline import DecisionPipeline
from app.services import challenge as challenge_service

router = APIRouter(prefix="/challenges", tags=["二次验证"])


class VerifyRequest(BaseModel):
    challengeId: str = Field(min_length=4)
    otp: str = Field(min_length=4, max_length=10)
    userId: str | None = Field(default=None, description="被验证用户编号；审核员代验证时可指定")


@router.get("/{challenge_id}", summary="查询挑战状态")
async def get_challenge(
    challenge_id: str, db: DbSession, user: Annotated[object, Depends(require(Perm.CASE_READ))]
) -> dict:
    row = (
        await db.execute(select(Challenge).where(Challenge.challenge_id == challenge_id))
    ).scalar_one_or_none()
    if row is None:
        from app.core.errors import NotFound

        raise NotFound(f"挑战不存在: {challenge_id}")
    return await challenge_service.to_public(db, row)


@router.post("/verify", summary="提交验证码完成挑战（一次性、绑定用户与事件）")
async def verify(payload: VerifyRequest, db: DbSession, user: CurrentUser) -> dict:
    # 验证码提交需要案件读取权限；被验证用户身份必须显式指定，
    # 服务端据此校验「挑战归属」，杜绝跨用户提交（仅靠前端传 userId 不构成授权）。
    require_permission(user.role, Perm.CASE_READ)
    target_user_id = payload.userId
    if target_user_id is None:
        raise PermissionDenied("必须显式指定 userId（挑战与被验证用户绑定，不接受隐式推断）")

    row = (
        await db.execute(select(Challenge).where(Challenge.challenge_id == payload.challengeId))
    ).scalar_one_or_none()
    if row is None:
        from app.core.errors import NotFound

        raise NotFound(f"挑战不存在: {payload.challengeId}")

    challenge = await challenge_service.verify_challenge(
        db, challenge_id=payload.challengeId, otp=payload.otp, user_id=target_user_id
    )

    # 受控复核：解除「身份不确定类」风险，其它证据保留
    pipeline = DecisionPipeline()
    recheck = await _recheck(db, challenge, pipeline)
    await challenge_service.write_audit_entry(db, challenge, user, recheck)
    return {
        "challenge": await challenge_service.to_public(db, challenge),
        "recheck": recheck,
        "finalDecisionId": challenge.final_decision_id,
    }


async def _recheck(db, challenge: Challenge, pipeline: DecisionPipeline) -> dict:
    from app.services.challenge import perform_recheck

    return await perform_recheck(db, challenge=challenge, pipeline=pipeline)


@router.get("", summary="挑战列表（待验证 / 已结束）")
async def list_challenges(
    db: DbSession, _: Annotated[object, Depends(require(Perm.CASE_READ))],
    status: str | None = None, limit: int = 50,
) -> dict:
    stmt = select(Challenge).order_by(Challenge.id.desc()).limit(min(limit, 200))
    if status:
        stmt = stmt.where(Challenge.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return {"items": [await challenge_service.to_public(db, r) for r in rows]}
