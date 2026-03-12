"""多维名单库匹配与确定性冲突裁决。

冲突规则（PRD D-04，已固化为唯一实现，不依赖数据库返回顺序）：
  黑名单 > 白名单 > 灰名单
  - 黑名单命中：直接 Reject，短路后续评分；
  - 仅白名单命中（无黑名单）：直接 Pass；
  - 灰名单命中：不直接决定动作，作为显式风险信号参与评分（分值为策略配置项）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import to_utc
from app.db.models import RiskListEntry
from app.domain.enums import EntityType, ListType

PRIORITY = {ListType.BLACK: 3, ListType.WHITE: 2, ListType.GRAY: 1}

ENTITY_ALIASES = {
    EntityType.USER: ("user", "userId", "user_id"),
    EntityType.PHONE: ("phone", "receiverPhone", "receiver_phone", "mobile"),
    EntityType.IP: ("ip", "clientIp", "client_ip"),
    EntityType.DEVICE: ("device", "deviceId", "device_id"),
    EntityType.ADDRESS: ("address", "receiverAddress", "receiver_address"),
}


@dataclass
class ListHit:
    list_type: str
    entity_type: str
    entity_value: str
    entry_id: int
    reason: str | None
    source: str
    effective_from: datetime | None
    effective_to: datetime | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "listType": self.list_type,
            "entityType": self.entity_type,
            "entityValue": self.entity_value,
            "entryId": self.entry_id,
            "reason": self.reason,
            "source": self.source,
            "effectiveFrom": self.effective_from.isoformat() if self.effective_from else None,
            "effectiveTo": self.effective_to.isoformat() if self.effective_to else None,
        }


@dataclass
class ListMatchResult:
    hits: list[ListHit] = field(default_factory=list)
    black_hit: bool = False
    white_hit: bool = False
    gray_hit: bool = False
    decided_action: str | None = None       # Reject | Pass | None
    conflict_resolution: str = "none"
    latency_ms: float = 0.0

    @property
    def gray_hit_count(self) -> int:
        return len({(h.entity_type, h.entity_value) for h in self.hits if h.list_type == ListType.GRAY})

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": [h.to_dict() for h in self.hits],
            "blackHit": self.black_hit,
            "whiteHit": self.white_hit,
            "grayHit": self.gray_hit,
            "decidedAction": self.decided_action,
            "conflictResolution": self.conflict_resolution,
            "grayHitCount": self.gray_hit_count,
            "latencyMs": round(self.latency_ms, 3),
        }


def collect_entities(entities: dict[str, str | None]) -> dict[str, str]:
    """把事件上下文归一化为 {entity_type: value}，空值忽略。"""
    out: dict[str, str] = {}
    for etype, aliases in ENTITY_ALIASES.items():
        for alias in aliases:
            value = entities.get(alias)
            if value:
                out[str(etype)] = str(value).strip()
                break
    return out


async def match_lists(
    session: AsyncSession, entities: dict[str, str | None], *, at: datetime | None = None
) -> ListMatchResult:
    started = time.perf_counter()
    normalized = collect_entities(entities)
    result = ListMatchResult()
    if not normalized:
        result.latency_ms = (time.perf_counter() - started) * 1000
        return result

    now = to_utc(at) if at else None
    pairs = [(etype, value) for etype, value in normalized.items()]
    stmt = select(RiskListEntry).where(
        RiskListEntry.enabled.is_(True),
        RiskListEntry.entity_type.in_([p[0] for p in pairs]),
    )
    rows = (await session.execute(stmt)).scalars().all()
    wanted = set(pairs)

    for row in rows:
        if (row.entity_type, row.entity_value) not in wanted:
            continue
        if now is not None:
            if row.effective_from and to_utc(row.effective_from) > now:
                continue
            if row.effective_to and to_utc(row.effective_to) <= now:
                continue
        result.hits.append(
            ListHit(
                list_type=row.list_type,
                entity_type=row.entity_type,
                entity_value=row.entity_value,
                entry_id=row.id,
                reason=row.reason,
                source=row.source,
                effective_from=row.effective_from,
                effective_to=row.effective_to,
            )
        )

    # 确定性排序，避免数据库返回顺序影响结论
    result.hits.sort(
        key=lambda h: (-PRIORITY.get(h.list_type, 0), h.entity_type, h.entity_value, h.entry_id)
    )
    result.black_hit = any(h.list_type == ListType.BLACK for h in result.hits)
    result.white_hit = any(h.list_type == ListType.WHITE for h in result.hits)
    result.gray_hit = any(h.list_type == ListType.GRAY for h in result.hits)

    if result.black_hit:
        result.decided_action = "Reject"
        result.conflict_resolution = "blacklist_priority"
    elif result.white_hit:
        result.decided_action = "Pass"
        result.conflict_resolution = "whitelist_only"
    elif result.gray_hit:
        result.decided_action = None
        result.conflict_resolution = "graylist_signal_only"
    result.latency_ms = (time.perf_counter() - started) * 1000
    return result
