"""审计与系统运行接口。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.api.deps import CurrentUser, DbSession, require
from app.core.audit import verify_chain
from app.core.security import Perm
from app.core.timeutil import iso
from app.db.models import AppUser

router = APIRouter(prefix="/audit", tags=["审计与运维"])


@router.get("", summary="审计日志查询")
async def query_audit(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.AUDIT_READ))],
    action: str | None = None, actor: str | None = None, objectType: str | None = None,
    createdFrom: datetime | None = None, createdTo: datetime | None = None,
    page: int = 1, pageSize: int = 50,
) -> dict:
    conds, params = [], {}
    if action:
        conds.append("action = :action"); params["action"] = action
    if actor:
        conds.append("actor_name ILIKE :actor"); params["actor"] = f"%{actor}%"
    if objectType:
        conds.append("object_type = :ot"); params["ot"] = objectType
    if createdFrom:
        conds.append("created_at >= :cf"); params["cf"] = createdFrom
    if createdTo:
        conds.append("created_at <= :ct"); params["ct"] = createdTo
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    total = (await db.execute(text(f"SELECT count(*) FROM audit_logs {where}"), params)).scalar_one()
    params.update({"limit": pageSize, "offset": (page - 1) * pageSize})
    rows = (
        await db.execute(
            text(
                f"""SELECT seq, actor_name, actor_role, action, object_type, object_id,
                           before, after, reason, trace_id, result, prev_hash, hash, created_at
                      FROM audit_logs {where} ORDER BY seq DESC LIMIT :limit OFFSET :offset"""
            ),
            params,
        )
    ).all()
    return {
        "total": int(total), "page": page, "pageSize": pageSize,
        "items": [
            {
                "seq": r[0], "actorName": r[1], "actorRole": r[2], "action": r[3],
                "objectType": r[4], "objectId": r[5], "before": r[6], "after": r[7],
                "reason": r[8], "traceId": r[9], "result": r[10],
                "prevHash": r[11], "hash": r[12], "createdAt": iso(r[13]),
            }
            for r in rows
        ],
    }


@router.get("/verify", summary="校验审计哈希链完整性")
async def verify(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.AUDIT_READ))]) -> dict:
    return await verify_chain(db)


@router.get("/actions", summary="审计动作字典")
async def actions(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.AUDIT_READ))]) -> dict:
    rows = (await db.execute(text("SELECT action, count(*) FROM audit_logs GROUP BY action ORDER BY 2 DESC"))).all()
    return {"items": [{"action": r[0], "count": int(r[1])} for r in rows]}


@router.get("/system", summary="系统运行状态")
async def system_status(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.AUDIT_READ))]) -> dict:
    from app.core.config import settings
    from app.core.db import db_healthy
    from app.core.neo4j_client import neo4j_healthy
    from app.core.redis_client import redis_healthy
    from app.workers.consumer import kafka_health

    tables = (
        await db.execute(
            text(
                "SELECT relname, n_live_tup FROM pg_stat_user_tables "
                "ORDER BY n_live_tup DESC LIMIT 20"
            )
        )
    ).all()
    outbox = (
        await db.execute(
            text("SELECT status, count(*) FROM evidence_outbox GROUP BY status")
        )
    ).all()
    return {
        "env": settings.app_env,
        "dependencies": {
            "postgres": "up" if await db_healthy() else "down",
            "redis": "up" if await redis_healthy() else "down",
            "neo4j": "up" if await neo4j_healthy() else "down",
            "kafka": await kafka_health(),
        },
        "tables": [{"name": r[0], "rows": int(r[1])} for r in tables],
        "outbox": {r[0]: int(r[1]) for r in outbox},
        "links": {
            "grafana": f"http://localhost:{settings.app_port == 8000 and 3000 or 3000}",
            "prometheus": "http://localhost:19090",
            "neo4jBrowser": "http://localhost:7474",
            "mailpit": "http://localhost:8025",
            "apiDocs": "/docs",
        },
    }
