"""Redis 连接管理（滑动窗口特征、幂等、挑战凭据）。"""
from __future__ import annotations

import logging

import redis.asyncio as aioredis

from app.core.config import settings

logger = logging.getLogger("risk.redis")
_client: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    global _client
    if _client is None:
        # 说明：
        # - socket/connect 超时较短，依赖故障时快速失败而不是挂住请求；
        # - retry_on_error 覆盖 ConnectionError/TimeoutError：容器重启等场景下
        #   连接会失效，自动重建连接比把内部异常暴露成 500 更合理；
        # - health_check_interval 保留空闲连接保活。
        _client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            max_connections=64,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
            health_check_interval=30,
            retry_on_timeout=True,
            retry_on_error=[ConnectionError, TimeoutError, OSError],
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def redis_healthy() -> bool:
    try:
        return bool(await get_redis().ping())
    except Exception:  # noqa: BLE001 - 健康检查必须吞掉连接异常并返回 False
        return False
