"""画像与关联实体图谱（Neo4j）。

每条边都记录来源事件编号、首次/最近出现时间与次数，可回溯到具体事件（PRD FR-11）。
默认限制展开层数与节点数量，并在结果中显式提示是否发生截断，避免无提示遗漏证据。
"""
from __future__ import annotations

import logging
from typing import Any

from neo4j import AsyncSession as Neo4jSession

from app.core.config import settings
from app.core.errors import DependencyUnavailable

logger = logging.getLogger("risk.graph")

REL_BY_EVENT = {
    "login": [("user", "USED_DEVICE", "device"), ("user", "USED_IP", "ip")],
    "coupon_receive": [
        ("user", "USED_DEVICE", "device"), ("user", "USED_IP", "ip"),
        ("user", "RECEIVED_COUPON", "coupon"),
    ],
    "order_create": [
        ("user", "USED_DEVICE", "device"), ("user", "USED_IP", "ip"),
        ("user", "PLACED_ORDER", "order"), ("user", "HAS_PHONE", "phone"),
        ("user", "SHIP_TO", "address"), ("order", "SHIP_TO", "address"),
        ("order", "CONTACT_PHONE", "phone"),
    ],
    "order_pay": [
        ("user", "USED_DEVICE", "device"), ("user", "USED_IP", "ip"),
        ("user", "PAID_ORDER", "order"),
    ],
    "after_sale_apply": [
        ("user", "USED_DEVICE", "device"), ("user", "USED_IP", "ip"),
        ("refund", "REFUND_OF", "order"), ("user", "APPLIED_REFUND", "refund"),
        ("user", "HAS_PHONE", "phone"), ("user", "SHIP_TO", "address"),
        ("refund", "SHIP_TO", "address"), ("refund", "CONTACT_PHONE", "phone"),
    ],
}

KIND_LABEL = {
    "user": "用户", "device": "设备", "ip": "IP", "phone": "手机号",
    "address": "收货地址", "order": "订单", "coupon": "优惠券", "refund": "退款单",
}


def node_id(kind: str, value: str) -> str:
    return f"{kind}:{value}"


def _raw_session():
    from app.core.neo4j_client import get_driver

    if not settings.graph_enabled:
        raise DependencyUnavailable("图谱功能已关闭（GRAPH_ENABLED=false）")
    return get_driver().session()


async def sync_decision(payload: dict[str, Any]) -> dict[str, Any]:
    """把一次决策涉及的全部实体写入图谱（由 Outbox 消费者调用）。"""
    entities: dict[str, str] = payload.get("entities") or {}
    event_id = payload.get("eventId")
    event_type = payload.get("eventType")
    user_id = payload.get("userId")
    decision = payload.get("decision")
    ts = payload.get("decidedAt")
    relations = REL_BY_EVENT.get(str(event_type), [])
    if not relations or not user_id:
        return {"synced": 0}

    pairs: list[tuple[str, str, str, str]] = []
    for left_kind, rel, right_kind in relations:
        left_value = user_id if left_kind == "user" else entities.get(left_kind)
        right_value = user_id if right_kind == "user" else entities.get(right_kind)
        if left_value and right_value:
            pairs.append((node_id(left_kind, str(left_value)), rel, node_id(right_kind, str(right_value)), right_kind))
    if not pairs:
        return {"synced": 0}

    rows = [
        {
            "src": s, "dst": d, "rel": rel,
            "srcKind": s.split(":", 1)[0], "dstKind": k,
            "srcValue": s.split(":", 1)[1], "dstValue": d.split(":", 1)[1],
            "eventId": event_id, "decision": decision, "ts": ts, "eventType": str(event_type),
        }
        for s, rel, d, k in pairs
    ]

    query = """
    UNWIND $rows AS row
    MERGE (a:Entity {id: row.src})
      ON CREATE SET a.kind = row.srcKind, a.value = row.srcValue, a.firstSeen = row.ts, a.lastSeen = row.ts
      ON MATCH  SET a.lastSeen = row.ts
    MERGE (b:Entity {id: row.dst})
      ON CREATE SET b.kind = row.dstKind, b.value = row.dstValue, b.firstSeen = row.ts, b.lastSeen = row.ts
      ON MATCH  SET b.lastSeen = row.ts
    MERGE (a)-[r:RELATED {rel: row.rel}]->(b)
      ON CREATE SET r.firstSeen = row.ts, r.lastSeen = row.ts, r.count = 1,
                    r.sources = [row.eventId], r.lastEventType = row.eventType
      ON MATCH  SET r.lastSeen = row.ts, r.count = r.count + 1,
                    r.sources = CASE WHEN row.eventId IN r.sources THEN r.sources
                                     ELSE r.sources + row.eventId END,
                    r.lastEventType = row.eventType
    RETURN count(r) AS rels
    """
    try:
        async with _raw_session() as session:
            result = await session.run(query, rows=rows)
            record = await result.single()
        return {"synced": int(record["rels"]) if record else 0}
    except DependencyUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("图谱同步失败: %s", exc)
        raise DependencyUnavailable(f"图谱服务不可用: {exc}") from exc


async def upsert_profiles(payloads: list[dict[str, Any]]) -> int:
    """批量写入用户/设备/手机号等基础实体（种子数据与资料更新）。"""
    if not payloads:
        return 0
    query = """
    UNWIND $rows AS row
    MERGE (a:Entity {id: row.id})
      ON CREATE SET a.kind = row.kind, a.value = row.value, a.firstSeen = row.ts, a.lastSeen = row.ts, a.label = row.label
      ON MATCH  SET a.label = coalesce(row.label, a.label), a.lastSeen = row.ts
    RETURN count(a) AS n
    """
    async with _raw_session() as session:
        result = await session.run(query, rows=payloads)
        record = await result.single()
    return int(record["n"]) if record else 0


async def neighbors(
    *, entity_type: str, entity_value: str, depth: int = 2, limit: int = 200,
    from_ts: str | None = None, to_ts: str | None = None,
) -> dict[str, Any]:
    """展开实体关联网络。

    逐条关系展平返回（而不是返回嵌套 map），避免不同驱动版本对 Cypher map 投影的
    处理差异导致字段缺失；同时天然给出边的方向。
    """
    depth = max(1, min(depth, 3))
    limit = max(1, min(limit, 500))
    query = f"""
    MATCH path = (root:Entity {{id: $root}})-[pathRels:RELATED*1..{depth}]-(n:Entity)
    WHERE ($from IS NULL OR all(r IN pathRels WHERE r.lastSeen >= $from))
      AND ($to   IS NULL OR all(r IN pathRels WHERE r.firstSeen <= $to))
    UNWIND relationships(path) AS r
    WITH DISTINCT r, startNode(r) AS src, endNode(r) AS dst
    WHERE src:Entity AND dst:Entity
    RETURN src.id AS srcId, src.kind AS srcKind, src.value AS srcValue,
           src.firstSeen AS srcFirstSeen, src.lastSeen AS srcLastSeen,
           dst.id AS dstId, dst.kind AS dstKind, dst.value AS dstValue,
           dst.firstSeen AS dstFirstSeen, dst.lastSeen AS dstLastSeen,
           coalesce(r.rel, 'RELATED') AS rel,
           coalesce(r.count, 1) AS relCount,
           r.firstSeen AS relFirstSeen,
           r.lastSeen AS relLastSeen,
           coalesce(r.sources, []) AS relSources
    LIMIT $limit
    """
    query_nodes = """
    MATCH (root:Entity {id: $root}) RETURN root.id AS id, root.kind AS kind, root.value AS value
    """
    async with _raw_session() as session:
        root_record = await (await session.run(query_nodes, root=node_id(entity_type, entity_value))).single()
        if root_record is None:
            return {"root": None, "nodes": [], "edges": [], "truncated": False, "note": "图谱中尚无该实体"}
        result = await session.run(
            query, root=node_id(entity_type, entity_value), limit=limit, **{"from": from_ts, "to": to_ts}
        )
        records = [dict(r) async for r in result]

    nodes: dict[str, dict[str, Any]] = {
        f"{entity_type}:{entity_value}": {
            "id": f"{entity_type}:{entity_value}", "kind": entity_type, "value": entity_value,
            "label": KIND_LABEL.get(entity_type, entity_type), "isRoot": True,
        }
    }
    edges: dict[str, dict[str, Any]] = {}
    for rec in records:
        for prefix in ("src", "dst"):
            nid = rec.get(f"{prefix}Id")
            if not nid or nid in nodes:
                continue
            kind = rec.get(f"{prefix}Kind") or "unknown"
            nodes[nid] = {
                "id": nid, "kind": kind, "value": rec.get(f"{prefix}Value") or "",
                "label": KIND_LABEL.get(kind, kind),
                "firstSeen": rec.get(f"{prefix}FirstSeen"),
                "lastSeen": rec.get(f"{prefix}LastSeen"),
                "isRoot": False,
            }
        src_id, dst_id = rec.get("srcId"), rec.get("dstId")
        key = f"{src_id}->{dst_id}:{rec.get('rel')}"
        if key not in edges:
            edges[key] = {
                "source": src_id, "target": dst_id,
                "rel": rec.get("rel") or "RELATED",
                "count": int(rec.get("relCount") or 1),
                "firstSeen": rec.get("relFirstSeen"),
                "lastSeen": rec.get("relLastSeen"),
                "sources": list(rec.get("relSources") or [])[:5],
            }
    truncated = len(records) >= limit
    return {
        "root": node_id(entity_type, entity_value),
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "truncated": truncated,
        "note": f"结果达到上限 {limit}，可能发生截断；请缩小时间范围或降低展开层数" if truncated else None,
        "depth": depth,
    }


async def find_rings(
    *, entity_type: str, entity_value: str, min_shared: int = 2, limit: int = 50
) -> dict[str, Any]:
    """团伙筛查：找出与该实体共享其它实体（设备/IP/地址/手机号）的关联账号。

    单个共享 IP 不等于欺诈——结果中同时返回共同邻居的性质，交由人工判断。
    """
    query = """
    MATCH (root:Entity {id: $root})-[r1:RELATED]-(shared:Entity)-[r2:RELATED]-(other:Entity)
    WHERE shared.kind IN ['device','ip','address','phone']
      AND other.kind = 'user' AND other.id <> $root
    WITH other, shared, r1, r2
    RETURN other.id AS userId, other.value AS userValue,
           collect(DISTINCT {kind: shared.kind, value: shared.value,
                             count: r2.count, firstSeen: r2.firstSeen, lastSeen: r2.lastSeen,
                             sources: r2.sources}) AS sharedEntities
    ORDER BY size(sharedEntities) DESC
    LIMIT $limit
    """
    async with _raw_session() as session:
        result = await session.run(
            query, root=node_id(entity_type, entity_value), limit=limit
        )
        records = [dict(r) async for r in result]
    rings = []
    for rec in records:
        shared = [s for s in (rec.get("sharedEntities") or []) if isinstance(s, dict)]
        if len(shared) < min_shared:
            continue
        rings.append(
            {
                "userId": rec.get("userId"), "userValue": rec.get("userValue"),
                "sharedCount": len(shared), "sharedEntities": shared,
            }
        )
    return {
        "entity": node_id(entity_type, entity_value),
        "minShared": min_shared,
        "candidates": rings,
        "note": "共享单一 IP 或单一地址不构成已确认欺诈事实，需结合行为特征与人工核查判断。",
    }


async def stats() -> dict[str, Any]:
    async with _raw_session() as session:
        record = await (
            await session.run(
                "MATCH (n:Entity) WITH count(n) AS nodes "
                "MATCH ()-[r:RELATED]->() RETURN nodes, count(r) AS rels"
            )
        ).single()
    if record is None:
        return {"nodes": 0, "relationships": 0}
    return {"nodes": int(record["nodes"]), "relationships": int(record["rels"])}


async def reset() -> None:
    async with _raw_session() as session:
        await session.run("MATCH (n) DETACH DELETE n")
