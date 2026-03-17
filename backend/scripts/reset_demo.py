"""把演示环境恢复到干净状态：清空 PostgreSQL 业务数据、Redis 特征缓存、Neo4j 图谱，然后重新生成演示数据。

用法：python -m scripts.reset_demo
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.core.db import session_scope
from app.core.redis_client import close_redis, get_redis
from app.core.config import settings


async def main() -> None:
    # 1) Redis：清空特征滑动窗口与幂等缓存
    try:
        redis = get_redis()
        before = await redis.dbsize()
        await redis.flushdb()
        print(f">>> Redis 已清空（原有 {before} 个键）")
        await close_redis()
    except Exception as exc:  # noqa: BLE001
        print(f">>> Redis 清理失败：{exc}", file=sys.stderr)

    # 2) Neo4j：清空图谱（演示数据会重新同步）
    if settings.graph_enabled:
        try:
            from app.services import graph

            await graph.reset()
            print(">>> Neo4j 图谱已清空")
        except Exception as exc:  # noqa: BLE001
            print(f">>> Neo4j 清理失败：{exc}", file=sys.stderr)

    # 3) PostgreSQL：交给 seed_demo --reset 处理
    async with session_scope() as session:
        n = (await session.execute(text("SELECT count(*) FROM risk_decisions"))).scalar_one()
        print(f">>> 当前决策记录 {n} 条（下一步由 seed_demo --reset 清空并重建）")


if __name__ == "__main__":
    asyncio.run(main())
