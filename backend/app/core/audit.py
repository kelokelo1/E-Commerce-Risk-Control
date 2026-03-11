"""审计日志：追加写 + 哈希链完整性校验。

威胁边界（PRD FR-14 / D-09）：
- 应用账号对 audit_logs 只有 INSERT / SELECT 权限，无 UPDATE / DELETE（见 infra/postgres/init/02_grants.sql）；
- 哈希链可以检测任何行被篡改或删除（含 DBA 在表内直接改动），但**不能**抵御宿主机管理员
  连同整条链一起重写；要抵御该威胁需要独立可信锚或 WORM 存储，本版本不宣称具备该能力。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jsonutil import json_safe
from app.core.timeutil import iso, utcnow

logger = logging.getLogger("risk.audit")

GENESIS_HASH = "0" * 64
_CHAIN_LOCK_KEY = 0x5249534B  # "RISK"


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + _canonical(payload)).encode("utf-8")).hexdigest()


async def write_audit(
    session: AsyncSession,
    *,
    actor_id: int | None,
    actor_name: str,
    actor_role: str,
    action: str,
    object_type: str,
    object_id: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
    trace_id: str | None = None,
    result: str = "success",
    created_at: datetime | None = None,
) -> dict[str, Any]:
    """在调用方事务内追加一条审计记录，返回 {seq, hash}。"""
    # 事务级咨询锁保证 seq 与 prev_hash 的分配串行化，避免链分叉
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CHAIN_LOCK_KEY})
    row = (
        await session.execute(
            text("SELECT seq, hash FROM audit_logs ORDER BY seq DESC LIMIT 1")
        )
    ).first()
    prev_seq, prev_hash = (row[0], row[1]) if row else (0, GENESIS_HASH)
    seq = prev_seq + 1
    ts = created_at or utcnow()
    # 统一清洗：NaN / Infinity 不能写入 JSONB，否则审计写入会直接失败
    payload = json_safe({
        "seq": seq,
        "actorId": actor_id,
        "actorName": actor_name,
        "actorRole": actor_role,
        "action": action,
        "objectType": object_type,
        "objectId": object_id,
        "before": before,
        "after": after,
        "reason": reason,
        "traceId": trace_id,
        "result": result,
        "createdAt": iso(ts),
    })
    digest = compute_hash(prev_hash, payload)
    await session.execute(
        text(
            """
            INSERT INTO audit_logs
              (seq, actor_id, actor_name, actor_role, action, object_type, object_id,
               before, after, reason, trace_id, result, prev_hash, hash, created_at)
            VALUES
              (:seq, :actor_id, :actor_name, :actor_role, :action, :object_type, :object_id,
               CAST(:before AS JSONB), CAST(:after AS JSONB), :reason, :trace_id, :result,
               :prev_hash, :hash, :created_at)
            """
        ),
        {
            "seq": seq,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "actor_role": actor_role,
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "before": json.dumps(json_safe(before), ensure_ascii=False, default=str) if before is not None else None,
            "after": json.dumps(json_safe(after), ensure_ascii=False, default=str) if after is not None else None,
            "reason": reason,
            "trace_id": trace_id,
            "result": result,
            "prev_hash": prev_hash,
            "hash": digest,
            "created_at": ts,
        },
    )
    return {"seq": seq, "hash": digest, "prevHash": prev_hash}


async def verify_chain(session: AsyncSession, *, limit: int | None = None) -> dict[str, Any]:
    """从头重算哈希链，返回首个断裂位置（若有）。"""
    sql = "SELECT seq, actor_id, actor_name, actor_role, action, object_type, object_id, before, after, reason, trace_id, result, prev_hash, hash, created_at FROM audit_logs ORDER BY seq ASC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = (await session.execute(text(sql))).all()
    prev_hash = GENESIS_HASH
    checked = 0
    for row in rows:
        (
            seq, actor_id, actor_name, actor_role, action, object_type, object_id,
            before, after, reason, trace_id, result, row_prev, row_hash, created_at,
        ) = row
        payload = {
            "seq": seq,
            "actorId": actor_id,
            "actorName": actor_name,
            "actorRole": actor_role,
            "action": action,
            "objectType": object_type,
            "objectId": object_id,
            "before": before,
            "after": after,
            "reason": reason,
            "traceId": trace_id,
            "result": result,
            "createdAt": iso(created_at),
        }
        expected = compute_hash(prev_hash, payload)
        if row_prev != prev_hash:
            return {
                "intact": False,
                "checked": checked,
                "brokenAtSeq": seq,
                "reason": "prev_hash 与上一条记录的 hash 不一致（可能存在删除或重排）",
                "expected": prev_hash,
                "actual": row_prev,
            }
        if expected != row_hash:
            return {
                "intact": False,
                "checked": checked,
                "brokenAtSeq": seq,
                "reason": "记录内容与哈希不匹配（内容被篡改）",
                "expected": expected,
                "actual": row_hash,
            }
        prev_hash = row_hash
        checked += 1
    return {
        "intact": True,
        "checked": checked,
        "headHash": prev_hash,
        "threatBoundary": (
            "哈希链可检测应用层或数据库内的记录篡改与删除；"
            "无法抵御宿主机管理员连同整条链一起重写。"
        ),
    }
