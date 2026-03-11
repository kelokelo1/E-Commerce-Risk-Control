"""Neo4j 图数据库连接池（关联实体图谱）。"""
from __future__ import annotations

import logging

from neo4j import AsyncDriver, AsyncGraphDatabase

from app.core.config import settings

logger = logging.getLogger("risk.neo4j")
_driver: AsyncDriver | None = None


def get_driver() -> AsyncDriver:
    global _driver
    if _driver is None:
        _driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            max_connection_pool_size=32,
            connection_timeout=5.0,
        )
    return _driver


async def close_driver() -> None:
    global _driver
    if _driver is not None:
        await _driver.close()
        _driver = None


async def neo4j_healthy() -> bool:
    if not settings.graph_enabled:
        return False
    try:
        await get_driver().verify_connectivity()
        return True
    except Exception:  # noqa: BLE001
        return False


async def ensure_constraints() -> None:
    stmts = [
        "CREATE CONSTRAINT entity_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.id IS UNIQUE",
        "CREATE INDEX entity_kind IF NOT EXISTS FOR (n:Entity) ON (n.kind)",
    ]
    async with get_driver().session() as session:
        for stmt in stmts:
            await session.run(stmt)
