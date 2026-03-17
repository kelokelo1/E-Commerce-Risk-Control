"""系统管理与演示数据运维接口。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.api.deps import CurrentUser, DbSession, require
from app.core.audit import write_audit
from app.core.config import settings
from app.core.security import Perm
from app.db.models import AppUser, SystemConfig
from sqlalchemy import select

router = APIRouter(prefix="/admin", tags=["系统管理"])


@router.get("/configs", summary="运行配置")
async def configs(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.ADMIN_CONFIG))]) -> dict:
    rows = (await db.execute(select(SystemConfig).order_by(SystemConfig.key))).scalars().all()
    return {
        "items": [
            {"key": c.key, "value": c.value, "description": c.description,
             "updatedBy": c.updated_by, "updatedAt": c.updated_at.isoformat()}
            for c in rows
        ],
        "env": {
            "appEnv": settings.app_env,
            "featureCacheTtlSeconds": settings.feature_cache_ttl_seconds,
            "idempotencyTtlSeconds": settings.idempotency_ttl_seconds,
            "kafkaEnabled": settings.kafka_enabled,
            "graphEnabled": settings.graph_enabled,
            "challengeEmailEnabled": settings.challenge_email_enabled,
            "llmEnabled": settings.llm_enabled,
            "llmConfigured": settings.llm_configured,
        },
    }


@router.put("/configs/{key}", summary="更新运行配置")
async def set_config(
    key: str, payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.ADMIN_CONFIG))],
) -> dict:
    row = (await db.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
    before = row.value if row else None
    if row is None:
        row = SystemConfig(key=key, value=payload.get("value", {}), description=payload.get("description"))
        db.add(row)
    else:
        row.value = payload.get("value", row.value)
        if payload.get("description"):
            row.description = payload["description"]
    row.updated_by = user.display_name
    await db.flush()
    await write_audit(
        db, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="config_update", object_type="system_config", object_id=key,
        before={"value": before}, after={"value": row.value}, reason=payload.get("reason") or "更新运行配置",
    )
    return {"key": row.key, "value": row.value}


@router.get("/outbox", summary="可靠投递队列状态")
async def outbox(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.ADMIN_CONFIG))]) -> dict:
    rows = (
        await db.execute(
            text(
                "SELECT status, count(*), max(created_at) FROM evidence_outbox GROUP BY status"
            )
        )
    ).all()
    failed = (
        await db.execute(
            text(
                "SELECT id, topic, message_key, attempts, last_error FROM evidence_outbox "
                "WHERE status='failed' ORDER BY id DESC LIMIT 20"
            )
        )
    ).all()
    return {
        "byStatus": [{"status": r[0], "count": int(r[1]), "latestAt": r[2].isoformat() if r[2] else None} for r in rows],
        "failed": [
            {"id": f[0], "topic": f[1], "messageKey": f[2], "attempts": f[3], "lastError": f[4]}
            for f in failed
        ],
    }


@router.post("/outbox/retry", summary="重投失败的异步消息")
async def retry_outbox(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.ADMIN_CONFIG))]
) -> dict:
    result = await db.execute(
        text("UPDATE evidence_outbox SET status='pending', attempts=0 WHERE status='failed'")
    )
    return {"requeued": result.rowcount}


@router.post("/rebuild-features", summary="按持久化事件重建滑动窗口缓存")
async def rebuild_features(
    db: DbSession, user: Annotated[AppUser, Depends(require(Perm.ADMIN_CONFIG))],
    environment: str | None = None,
) -> dict:
    from app.engine.features import get_feature_engine

    result = await get_feature_engine().rebuild_from_store(environment)
    await write_audit(
        db, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="feature_rebuild", object_type="feature_cache", object_id=environment or "all",
        after=result, reason="按持久化事件重建特征窗口缓存",
    )
    return result
