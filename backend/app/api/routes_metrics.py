"""态势大盘与监控接口。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, DbSession, require
from app.core.security import Perm
from app.db.models import AppUser
from app.engine.feature_spec import load_dictionary, validate_bindings
from app.services import metrics_service

router = APIRouter(prefix="/metrics", tags=["态势大盘"])


@router.get("/dashboard", summary="风控态势大盘数据")
async def dashboard(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.METRIC_READ))],
    hours: int = 24, environment: str | None = None, bucketMinutes: int = 60,
    timeBasis: str = "event_time",
) -> dict:
    return await metrics_service.dashboard(
        db, hours=max(1, min(hours, 24 * 30)), environment=environment,
        bucket_minutes=max(1, min(bucketMinutes, 1440)), time_basis=timeBasis,
    )


@router.get("/recent-decisions", summary="实时事件滚屏数据")
async def recent(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.METRIC_READ))], limit: int = 30
) -> dict:
    return {"items": await metrics_service.recent_decisions(db, limit=min(limit, 200))}


@router.get("/consistency", summary="数据一致性自检（决策/证据/Outbox）")
async def consistency(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.METRIC_READ))], hours: int = 24
) -> dict:
    return await metrics_service.drift_check(db, hours=max(1, min(hours, 24 * 30)))


@router.get("/feature-dictionary", summary="特征字典（含实现一致性检查）")
async def feature_dictionary(_: Annotated[AppUser, Depends(require(Perm.METRIC_READ))]) -> dict:
    d = load_dictionary()
    problems = validate_bindings()
    return {
        **d.to_public(),
        "consistency": {"ok": not problems, "problems": problems},
    }
