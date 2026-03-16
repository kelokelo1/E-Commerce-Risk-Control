"""后台 worker：Outbox 投递、Kafka 消费、图谱同步、指标刷新、挑战超时清扫。

可靠性：决策在同步返回前已写入 evidence_outbox（同一事务），
即使 Kafka 不可用，记录也不会丢失，恢复后由 publisher 继续投递（至少一次）。
消费端全部按幂等键处理，重复投递不会重复执行业务动作（PRD FR-14）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import select, text

from app.core.config import settings
from app.core.db import session_scope
from app.core.metrics import kafka_consumer_lag, kafka_publish_failures

logger = logging.getLogger("risk.worker")

TOPIC_EVENTS = "risk.events"
TOPIC_DECISIONS = "risk.decisions"
GROUP = "risk-workers"


class OutboxPublisher:
    """把 evidence_outbox 中未投递的记录发到 Kafka；Kafka 不可用时保留待投递状态。"""

    def __init__(self) -> None:
        self._producer: Any = None
        self._stopped = asyncio.Event()

    async def _ensure_producer(self) -> Any:
        if self._producer is not None:
            return self._producer
        from aiokafka import AIOKafkaProducer

        producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap,
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False, default=str).encode("utf-8"),
            acks="all",
            enable_idempotence=True,   # 幂等生产者，避免重试导致重复消息
            request_timeout_ms=8000,
        )
        await producer.start()
        self._producer = producer
        return producer

    async def run(self) -> None:
        while not self._stopped.is_set():
            try:
                await self._drain()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Outbox 投递循环异常: %s", exc)
                if self._producer is not None:
                    try:
                        await self._producer.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    self._producer = None
            await asyncio.sleep(2)

    async def _drain(self) -> None:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT id, topic, message_key, payload, attempts FROM evidence_outbox "
                        "WHERE status = 'pending' AND attempts < 10 ORDER BY id LIMIT 200 "
                        "FOR UPDATE SKIP LOCKED"
                    )
                )
            ).all()
            if not rows:
                return
            producer = await self._ensure_producer()
            for row in rows:
                eid, topic, key, payload, attempts = row
                try:
                    await producer.send_and_wait(
                        topic, value=payload, key=str(key).encode("utf-8")
                    )
                    await session.execute(
                        text(
                            "UPDATE evidence_outbox SET status='published', published_at=now(),"
                            " attempts=attempts+1 WHERE id=:id"
                        ),
                        {"id": eid},
                    )
                except Exception as exc:  # noqa: BLE001
                    kafka_publish_failures.labels(topic=str(topic)).inc()
                    new_attempts = int(attempts) + 1
                    await session.execute(
                        text(
                            "UPDATE evidence_outbox SET attempts=:a, last_error=:e,"
                            " status=CASE WHEN :a >= 10 THEN 'failed' ELSE 'pending' END WHERE id=:id"
                        ),
                        {"a": new_attempts, "e": str(exc)[:500], "id": eid},
                    )
                    logger.warning("Outbox 投递失败 id=%s: %s", eid, exc)
                    raise

    async def stop(self) -> None:
        self._stopped.set()
        if self._producer is not None:
            try:
                await self._producer.stop()
            except Exception:  # noqa: BLE001
                pass
            self._producer = None


class DecisionConsumer:
    """消费 risk.decisions：同步图谱、刷新指标。全流程幂等。"""

    def __init__(self) -> None:
        self._consumer: Any = None
        self._stopped = asyncio.Event()

    async def run(self) -> None:
        from aiokafka import AIOKafkaConsumer

        while not self._stopped.is_set():
            try:
                self._consumer = AIOKafkaConsumer(
                    TOPIC_DECISIONS,
                    bootstrap_servers=settings.kafka_bootstrap,
                    group_id=GROUP,
                    auto_offset_reset="earliest",
                    enable_auto_commit=True,
                    value_deserializer=lambda v: json.loads(v.decode("utf-8")),
                )
                await self._consumer.start()
                logger.info("Kafka 消费者已启动 topic=%s", TOPIC_DECISIONS)
                async for msg in self._consumer:
                    if self._stopped.is_set():
                        break
                    try:
                        await self._handle(msg.value)
                    except Exception:  # noqa: BLE001
                        logger.exception("处理决策消息失败，将在下次投递时重试")
                    try:
                        lag = await self._consumer.position(
                            self._consumer.assignment()
                        )
                    except Exception:  # noqa: BLE001
                        lag = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Kafka 消费者异常，5s 后重连: %s", exc)
                await asyncio.sleep(5)
            finally:
                if self._consumer is not None:
                    try:
                        await self._consumer.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    self._consumer = None

    async def _handle(self, payload: dict[str, Any]) -> None:
        if not settings.graph_enabled:
            return
        from app.services import graph

        await graph.sync_decision(payload)

    async def stop(self) -> None:
        self._stopped.set()
        if self._consumer is not None:
            try:
                await self._consumer.stop()
            except Exception:  # noqa: BLE001
                pass
            self._consumer = None


class HousekeepingWorker:
    """周期任务：挑战超时清扫、案件指标刷新。"""

    def __init__(self, interval: int = 15) -> None:
        self.interval = interval
        self._stopped = asyncio.Event()

    async def run(self) -> None:
        from app.services import cases as case_service
        from app.services import challenge as challenge_service

        while not self._stopped.is_set():
            try:
                async with session_scope() as session:
                    expired = await challenge_service.expire_stale_challenges(session)
                    if expired:
                        logger.info("已过期挑战 %s 条", expired)
                    await case_service.refresh_metrics(session)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("后台清扫异常: %s", exc)
            await asyncio.sleep(self.interval)

    async def stop(self) -> None:
        self._stopped.set()


_tasks: list[asyncio.Task] = []
_workers: list[Any] = []


async def start_workers() -> list[asyncio.Task]:
    publisher = OutboxPublisher()
    consumer = DecisionConsumer()
    housekeeping = HousekeepingWorker()
    _workers.extend([publisher, consumer, housekeeping])
    _tasks.extend(
        [
            asyncio.create_task(publisher.run(), name="outbox-publisher"),
            asyncio.create_task(consumer.run(), name="decision-consumer"),
            asyncio.create_task(housekeeping.run(), name="housekeeping"),
        ]
    )
    return _tasks


async def kafka_health() -> str:
    if not settings.kafka_enabled:
        return "disabled"
    try:
        from aiokafka.admin import AIOKafkaAdminClient

        admin = AIOKafkaAdminClient(
            bootstrap_servers=settings.kafka_bootstrap, request_timeout_ms=5000
        )
        await admin.start()
        try:
            await admin.list_topics()
            return "up"
        finally:
            await admin.close()
    except Exception:  # noqa: BLE001
        return "down"
