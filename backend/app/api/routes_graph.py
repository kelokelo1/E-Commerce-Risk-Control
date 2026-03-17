"""画像与关联图谱接口。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, DbSession, require
from app.core.security import Perm
from app.db.models import AppUser
from app.services import graph, profile as profile_service

router = APIRouter(prefix="/graph", tags=["画像与图谱"])


@router.get("/profile/{user_id}", summary="用户画像（事实 / 推测分离）")
async def get_profile(
    user_id: str, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.GRAPH_READ))]
) -> dict:
    return await profile_service.user_profile(db, user_id)


@router.get("/neighbors", summary="实体关联图谱展开")
async def neighbors(
    _: Annotated[AppUser, Depends(require(Perm.GRAPH_READ))],
    entityType: str = "user", entityValue: str = "", depth: int = 2, limit: int = 200,
    fromTs: str | None = None, toTs: str | None = None,
) -> dict:
    return await graph.neighbors(
        entity_type=entityType, entity_value=entityValue, depth=depth, limit=limit,
        from_ts=fromTs, to_ts=toTs,
    )


@router.get("/rings", summary="团伙筛查（共享设备/IP/地址/手机号）")
async def rings(
    _: Annotated[AppUser, Depends(require(Perm.GRAPH_READ))],
    entityType: str = "user", entityValue: str = "", minShared: int = 2, limit: int = 50,
) -> dict:
    return await graph.find_rings(
        entity_type=entityType, entity_value=entityValue, min_shared=minShared, limit=limit
    )


@router.get("/stats", summary="图谱规模统计")
async def stats(_: Annotated[AppUser, Depends(require(Perm.GRAPH_READ))]) -> dict:
    return await graph.stats()
