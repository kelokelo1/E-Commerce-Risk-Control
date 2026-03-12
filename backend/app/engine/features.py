"""实时特征计算引擎。

两条计算路径，结果必须一致（验收 AC-02 的「手算对照」由 SQL 路径提供）：
1. compute()      —— Redis 有序集合滑动窗口，线上热路径，O(log N) 写入 + O(log N) 读取。
2. recompute()    —— 直接对 risk_events / 业务表做区间聚合，用于回放、回测与一致性校验。

窗口语义统一为事件时间左开右闭 (t-W, t]，当前事件计入一次；未来事件不进入过去时点。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from app.core.config import settings
from app.core.errors import DependencyUnavailable
from app.core.metrics import feature_latency
from app.core.redis_client import get_redis
from app.core.timeutil import epoch_ms, iso, parse_window
from app.engine.feature_spec import (
    DEVICE_ENV_WEIGHTS,
    BINDINGS_BY_EVENT,
    FeatureSpec,
    WindowBinding,
    load_dictionary,
)

logger = logging.getLogger("risk.features")

Z_PREFIX = "rc:z"        # rc:z:{feature}:{entity_value} -> ZSET(dedupe_key -> ts_ms)
H_PREFIX = "rc:h"        # rc:h:{feature}:{entity_value} -> HASH(dedupe_key -> payload)
FIRST_PREFIX = "rc:first"  # rc:first:{kind}:{value} -> 首次出现毫秒时间戳
PROFILE_PREFIX = "rc:prof"

ENTITY_FIELD = {
    "user": "user_id",
    "device": "device_id",
    "ip": "ip",
    "phone": "phone",
    "address": "address",
}


@dataclass
class EventContext:
    """特征计算所需的全部输入，可完全由已持久化的事件重建（保证可复现）。"""

    event_type: str
    event_id: str
    user_id: str
    event_time: datetime
    device_id: str | None = None
    ip: str | None = None
    phone: str | None = None
    address: str | None = None
    amount: Decimal | None = None
    device_env: dict[str, Any] = field(default_factory=dict)
    doc_ids: dict[str, str] = field(default_factory=dict)
    environment: str = "prod-demo"
    login_failed: bool = False
    precomputed: dict[str, Any] = field(default_factory=dict)

    def entity_value(self, kind: str) -> str | None:
        return getattr(self, ENTITY_FIELD[kind], None)

    def dedupe_value(self, key: str) -> str | None:
        if key == "event_id":
            return self.event_id
        if key == "user_id":
            return self.user_id
        return self.doc_ids.get(key)


@dataclass
class FeatureSnapshot:
    version: str
    values: dict[str, Any]
    validity: dict[str, str]
    windows: dict[str, dict[str, Any]]
    computed_at: datetime
    latency_ms: float
    source: str = "redis"

    def to_dict(self) -> dict[str, Any]:
        return {
            "featureVersion": self.version,
            "computedAt": iso(self.computed_at),
            "source": self.source,
            "latencyMs": round(self.latency_ms, 3),
            "values": {k: (float(v) if isinstance(v, Decimal) else v) for k, v in self.values.items()},
            "validity": self.validity,
            "windows": self.windows,
        }


def _zkey(feature: str, entity_value: str) -> str:
    return f"{Z_PREFIX}:{feature}:{entity_value}"


def _hkey(feature: str, entity_value: str) -> str:
    return f"{H_PREFIX}:{feature}:{entity_value}"


def device_env_risk(env: dict[str, Any], *, is_new_device: bool) -> int:
    score = 0
    for flag, weight in DEVICE_ENV_WEIGHTS.items():
        if flag == "new_device":
            continue
        if env.get(flag):
            score += weight
    if is_new_device:
        score += DEVICE_ENV_WEIGHTS["new_device"]
    return min(score, 100)


class FeatureEngine:
    def __init__(self) -> None:
        self.dict = load_dictionary()

    # ================================================================ 写入
    async def record(self, ctx: EventContext) -> int:
        """把一次事件推进所有相关窗口。返回写入的特征条数。

        Redis 不可用时必须显式抛出依赖故障（503 / 可重试），
        不能把驱动内部异常直接暴露成 500，也不能静默跳过特征写入。
        """
        redis = get_redis()
        bindings = BINDINGS_BY_EVENT.get(ctx.event_type, [])
        ts = epoch_ms(ctx.event_time)
        pipe = redis.pipeline(transaction=False)
        written = 0
        for b in bindings:
            if not self._predicate_ok(b, ctx):
                continue
            entity_value = ctx.entity_value(b.entity)
            if not entity_value:
                continue
            dedupe = ctx.dedupe_value(b.dedupe)
            if not dedupe:
                continue
            spec = self.dict.get(b.feature)
            if spec is None or not spec.is_windowed:
                continue
            zkey, hkey = _zkey(b.feature, entity_value), _hkey(b.feature, entity_value)
            pipe.zadd(zkey, {dedupe: ts})
            if b.amount:
                amount = ctx.amount if ctx.amount is not None else Decimal(0)
                pipe.hset(hkey, dedupe, str(amount))
            ttl = max(spec.window_seconds or 0, 60) * 2
            pipe.expire(zkey, ttl)
            if b.amount:
                pipe.expire(hkey, ttl)
            written += 1
        # 记录首次出现时间（设备/IP）
        for kind, value in (("device", ctx.device_id), ("ip", ctx.ip), ("user", ctx.user_id)):
            if value:
                key = f"{FIRST_PREFIX}:{kind}:{value}"
                await redis.set(key, ts, nx=True, ex=90 * 86400)
        try:
            if written:
                await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            raise DependencyUnavailable(
                "特征缓存 Redis 写入失败，本次事件未处理（可重试）", detail=str(exc)
            ) from exc
        return written

    # ================================================================ 业务状态变更 → 特征窗口
    async def record_business_transition(
        self,
        *,
        kind: str,
        event_time: datetime,
        refund_id: str | None = None,
        order_id: str | None = None,
        address: str | None = None,
        phone: str | None = None,
        amount: Decimal | None = None,
    ) -> int:
        """把「业务状态变更」推进特征窗口。

        为什么需要这个入口：有些特征的来源是业务状态而不是风控事件——
        例如「同收货地址近 30 天退款成功次数」依赖退款**结算成功**这一动作，
        而它并不对应五类风控事件中的任何一类。

        早期实现只在事件写入时更新窗口，且依赖一个从未被赋值的
        ctx.precomputed["refund_settled"] 开关，结果是
        address_refund_cnt_30d / address_high_value_refund_cnt_30d /
        phone_refund_success_cnt_30d / phone_paid_order_cnt_30d
        这四个特征在 Redis 热路径上恒为 0（恶意退款场景的关键证据因此从未生效），
        而 SQL 重算路径直接查业务表却能得到正确值——两条路径静默不一致。
        """
        redis = get_redis()
        ts = epoch_ms(event_time)
        writes: list[tuple[str, str, str, Decimal | None]] = []

        if kind == "refund_settled" and refund_id:
            if address:
                writes.append(("address_refund_cnt_30d", address, refund_id, None))
                if amount is not None and amount >= Decimal(500):
                    writes.append(("address_high_value_refund_cnt_30d", address, refund_id, None))
            if phone:
                writes.append(("phone_refund_success_cnt_30d", phone, refund_id, None))
        elif kind == "order_paid" and order_id:
            if phone:
                writes.append(("phone_paid_order_cnt_30d", phone, order_id, None))
        else:
            return 0

        pipe = redis.pipeline(transaction=False)
        count = 0
        for feature, entity_value, dedupe, payload in writes:
            spec = self.dict.get(feature)
            if spec is None or not spec.is_windowed:
                continue
            zkey, hkey = _zkey(feature, entity_value), _hkey(feature, entity_value)
            pipe.zadd(zkey, {dedupe: ts})
            if payload is not None:
                pipe.hset(hkey, dedupe, str(payload))
            ttl = max(spec.window_seconds or 0, 60) * 2
            pipe.expire(zkey, ttl)
            count += 1
        if count:
            try:
                await pipe.execute()
            except Exception as exc:  # noqa: BLE001
                raise DependencyUnavailable(
                    f"业务状态变更写入特征缓存失败（kind={kind}）", detail=str(exc)
                ) from exc
        return count

    async def undo(self, ctx: EventContext) -> int:
        """定向补偿：数据库事务失败时撤销本次事件对窗口的写入。

        单据级去重键（event_id / order_id / coupon_id / refund_id / payment_id）可直接删除；
        用户级去重键（如 device_user_cnt_24h 的成员是 user_id）必须先确认窗口内
        没有该用户在同一实体上的其它事件，否则会误删他人贡献。
        """
        from sqlalchemy import text

        from app.core.db import session_scope

        redis = get_redis()
        bindings = BINDINGS_BY_EVENT.get(ctx.event_type, [])
        doc_scoped = {"event_id", "order_id", "coupon_id", "refund_id", "payment_id"}
        removed = 0
        pending_user_scoped: list[tuple[str, str, str, str]] = []

        for b in bindings:
            if not self._predicate_ok(b, ctx):
                continue
            entity_value = ctx.entity_value(b.entity)
            dedupe = ctx.dedupe_value(b.dedupe)
            if not entity_value or not dedupe:
                continue
            spec = self.dict.get(b.feature)
            if spec is None or not spec.is_windowed:
                continue
            if b.dedupe in doc_scoped:
                zkey, hkey = _zkey(b.feature, entity_value), _hkey(b.feature, entity_value)
                await redis.zrem(zkey, dedupe)
                await redis.hdel(hkey, dedupe)
                removed += 1
            else:
                pending_user_scoped.append((b.feature, entity_value, dedupe, b.entity))

        if pending_user_scoped:
            async with session_scope() as session:
                for feature, entity_value, member, entity_kind in pending_user_scoped:
                    spec = self.dict.get(feature)
                    entity_pred = {
                        "user": "user_id = :ev",
                        "device": "device_id = :ev",
                        "ip": "ip = :ev",
                        "phone": "payload->>'receiver_phone' = :ev",
                        "address": "payload->>'receiver_address' = :ev",
                    }[entity_kind]
                    other = (
                        await session.execute(
                            text(
                                f"SELECT count(*) FROM risk_events "  # noqa: S608
                                f"WHERE {entity_pred} AND user_id = :member AND event_id <> :eid "
                                f"AND event_time > :lo AND event_time <= :hi"
                            ),
                            {
                                "ev": entity_value,
                                "member": member,
                                "eid": ctx.event_id,
                                "lo": ctx.event_time - parse_window(spec.window or "1h"),
                                "hi": ctx.event_time,
                            },
                        )
                    ).scalar_one()
                    if int(other or 0) == 0:
                        await redis.zrem(_zkey(feature, entity_value), member)
                        removed += 1
        logger.warning("已撤销事件 %s 的特征写入 %s 项", ctx.event_id, removed)
        return removed

    def _predicate_ok(self, b: WindowBinding, ctx: EventContext) -> bool:
        if b.when == "login_fail":
            return ctx.login_failed
        if b.when == "refund_success":
            return bool(ctx.precomputed.get("refund_settled"))
        if b.when == "high_value_refund_success":
            return bool(ctx.precomputed.get("refund_settled")) and (ctx.amount or 0) >= Decimal(500)
        return True

    # ================================================================ 读取
    async def compute(self, ctx: EventContext, session: Any | None = None) -> FeatureSnapshot:
        """计算特征快照。

        session 为可选的请求级数据库会话：传入后资料型特征复用该会话，
        避免单个事件为多项特征各开一条数据库连接（并发下会打满连接池）。
        """
        started = time.perf_counter()
        values: dict[str, Any] = {}
        validity: dict[str, str] = {}
        windows: dict[str, dict[str, Any]] = {}

        redis = get_redis()
        try:
            await redis.ping()
        except Exception as exc:  # noqa: BLE001
            # 连接可能已失效（例如依赖容器重启），重置客户端后由调用方重试
            from app.core.redis_client import close_redis

            await close_redis()
            raise DependencyUnavailable("特征缓存 Redis 不可用，已暂停受影响业务", detail=str(exc)) from exc

        now_ms = epoch_ms(ctx.event_time)

        # 1) 窗口特征
        windowed = [s for s in self.dict.specs.values() if s.is_windowed]
        pipe = redis.pipeline(transaction=False)
        reads: list[tuple[FeatureSpec, str, int, int]] = []
        for spec in windowed:
            entity_value = ctx.entity_value(spec.entity)
            if not entity_value:
                values[spec.name] = spec.null_value
                validity[spec.name] = "not_applicable"
                windows[spec.name] = self._window_meta(spec, ctx, entity_value)
                continue
            window_s = spec.window_seconds or 0
            low = now_ms - window_s * 1000
            reads.append((spec, entity_value, low, now_ms))
            pipe.zremrangebyscore(_zkey(spec.name, entity_value), "-inf", low)
            pipe.zrangebyscore(_zkey(spec.name, entity_value), f"({low}", now_ms)
            if spec.aggregate == "sum":
                pipe.hgetall(_hkey(spec.name, entity_value))
        results = await pipe.execute() if reads else []

        idx = 0
        sum_members: list[tuple[FeatureSpec, str, list[str]]] = []
        for spec, entity_value, low, high in reads:
            idx += 1  # zremrangebyscore 的结果
            members = results[idx]
            idx += 1
            if spec.aggregate == "sum":
                idx += 1  # hgetall 结果稍后取
                sum_members.append((spec, entity_value, members))
            else:
                values[spec.name] = len(members)
                validity[spec.name] = "valid"
            windows[spec.name] = self._window_meta(spec, ctx, entity_value)

        # 求和特征需要按窗口内的成员过滤聚合哈希
        non_empty = [item for item in sum_members if item[2]]
        for spec, _entity_value, members in sum_members:
            if not members:
                # 窗口内没有贡献成员：金额合计为 0，无需访问聚合哈希
                values[spec.name] = 0.0
                validity[spec.name] = "valid"
        if non_empty:
            hpipe = redis.pipeline(transaction=False)
            for spec, entity_value, members in non_empty:
                hpipe.hmget(_hkey(spec.name, entity_value), *members)
            hres = await hpipe.execute()
            for (spec, _entity_value, members), payloads in zip(non_empty, hres, strict=True):
                total = Decimal(0)
                for p in payloads:
                    if p is None:
                        continue
                    try:
                        total += Decimal(str(p))
                    except Exception:  # noqa: BLE001 - 单条脏数据不应导致整体失败
                        logger.warning("特征 %s 存在非法金额负载: %r", spec.name, p)
                values[spec.name] = float(total.quantize(Decimal("0.01")))
                validity[spec.name] = "valid"

        # 2) 事件内派生特征
        values["event_amount"] = float(ctx.amount or 0)
        values["event_hour_of_day"] = (ctx.event_time.hour + 8) % 24
        is_new_device = await self._is_new(ctx, "device", ctx.device_id, now_ms, session)
        values["device_env_risk_score"] = device_env_risk(ctx.device_env or {}, is_new_device=is_new_device)
        values["device_new_flag"] = 1 if is_new_device else 0
        for name in ("event_amount", "event_hour_of_day", "device_env_risk_score", "device_new_flag"):
            validity[name] = "valid"
            windows[name] = {"window": "none", "from": None, "to": iso(ctx.event_time)}

        # 3) 资料型 / 外部注入特征
        values["gray_list_hit_cnt"] = int(ctx.precomputed.get("gray_list_hit_cnt", 0))
        validity["gray_list_hit_cnt"] = "valid"
        values["ip_risk_flag"] = int(ctx.precomputed.get("ip_risk_flag", 0))
        validity["ip_risk_flag"] = "valid"

        profile = await self._profile_features(ctx, session)
        values.update(profile)

        # 4) 比率特征（分母为零 → null + not_applicable，不伪装成 0）
        for spec in self.dict.specs.values():
            if not spec.is_ratio:
                continue
            num = values.get(spec.numerator or "", 0) or 0
            den = values.get(spec.denominator or "", 0) or 0
            if den in (0, None):
                values[spec.name] = None
                validity[spec.name] = "not_applicable"
            else:
                values[spec.name] = round(float(num) / float(den), 6)
                validity[spec.name] = "valid"

        latency = (time.perf_counter() - started) * 1000
        feature_latency.observe(latency / 1000)
        return FeatureSnapshot(
            version=self.dict.version,
            values=values,
            validity=validity,
            windows=windows,
            computed_at=ctx.event_time,
            latency_ms=latency,
            source="redis",
        )

    def _window_meta(self, spec: FeatureSpec, ctx: EventContext, entity_value: str | None) -> dict[str, Any]:
        window_s = spec.window_seconds
        if window_s is None:
            return {"window": "none", "from": None, "to": iso(ctx.event_time), "entityValue": entity_value}
        low = ctx.event_time.timestamp() - window_s
        from datetime import timedelta, timezone

        return {
            "window": spec.window,
            "from": iso(datetime.fromtimestamp(low, tz=timezone.utc)),
            "to": iso(ctx.event_time),
            "boundary": "(t-W, t]",
            "entityValue": entity_value,
        }

    async def _is_new(
        self, ctx: EventContext, kind: str, value: str | None, now_ms: int,
        session: Any | None = None,
    ) -> bool:
        if not value:
            return False
        redis = get_redis()
        key = f"{FIRST_PREFIX}:{kind}:{value}"
        raw = await redis.get(key)
        first_ms: int | None
        if raw is not None:
            try:
                first_ms = int(raw)
            except ValueError:
                first_ms = None
        else:
            first_ms = await self._first_seen_from_store(kind, value, ctx, session)
            if first_ms is not None:
                await redis.set(key, first_ms, ex=90 * 86400)
        if first_ms is None:
            return True
        if first_ms > now_ms:
            return True
        return (now_ms - first_ms) < 24 * 3600 * 1000

    async def _first_seen_from_store(
        self, kind: str, value: str, ctx: EventContext, session: Any | None = None
    ) -> int | None:
        column = {"device": "device_id", "ip": "ip", "user": "user_id"}[kind]
        sql = text(
            f"SELECT min(event_time) AS first_seen FROM risk_events "  # noqa: S608 - 列名来自白名单
            f"WHERE {column} = :value AND event_time <= :t"
        )
        params = {"value": value, "t": ctx.event_time}
        if session is not None:
            # 复用请求会话：另开连接会显著抬高并发下的连接池争用
            row = (await session.execute(sql, params)).first()
        else:
            from app.core.db import session_scope

            async with session_scope() as own_session:
                row = (await own_session.execute(sql, params)).first()
        if row is None or row[0] is None:
            return None
        return epoch_ms(row[0])

    async def _profile_features(self, ctx: EventContext, session: Any | None = None) -> dict[str, Any]:
        """资料型特征：账号年龄、历史案件、历史拉黑、同 IP 注册数。

        合并为单条 SQL，并优先复用请求级会话。
        早期实现拆成 4 次串行查询、且每次都用 session_scope() 另开一条连接
        （连同 _first_seen_from_store，单个事件最多占用 4 条连接），
        并发下直接把连接池打满，实测吞吐被钉在 ~19/s。
        """
        sql = text(
            """
            SELECT
              up.registered_at,
              up.register_ip,
              (SELECT count(*) FROM user_profiles u2
                WHERE u2.register_ip = up.register_ip
                  AND up.register_ip IS NOT NULL
                  AND u2.registered_at > CAST(:t AS timestamptz) - interval '30 days'
                  AND u2.registered_at <= CAST(:t AS timestamptz)) AS ip_register_cnt,
              (SELECT count(*) FROM risk_cases c
                WHERE c.user_id = :uid AND c.conclusion = 'confirmed_fraud') AS confirmed_cases,
              (SELECT count(*) FROM audit_logs a
                WHERE a.action = 'blacklist_user' AND a.object_id = :uid
                  AND a.result = 'success') AS blacklist_cnt
              FROM user_profiles up WHERE up.user_id = :uid
            """
        )
        params = {"uid": ctx.user_id, "t": ctx.event_time}
        if session is not None:
            row = (await session.execute(sql, params)).first()
        else:
            from app.core.db import session_scope

            async with session_scope() as own_session:
                row = (await own_session.execute(sql, params)).first()

        out: dict[str, Any] = {}
        if row is None:
            out["account_age_days"] = None
            out["ip_register_user_cnt_30d"] = 0
            out["user_case_history_cnt"] = 0
            out["user_blacklist_history_cnt"] = 0
            out["profile_status"] = "unknown_user"
            return out
        registered_at, register_ip, ip_cnt, confirmed_cases, blacklist_cnt = row
        out["account_age_days"] = max(
            0, int((ctx.event_time - registered_at).total_seconds() // 86400)
        )
        out["ip_register_user_cnt_30d"] = int(ip_cnt or 0) if register_ip else 0
        out["user_case_history_cnt"] = int(confirmed_cases or 0)
        out["user_blacklist_history_cnt"] = int(blacklist_cnt or 0)
        return out

    # ================================================================ SQL 重算（校验 / 回放）
    async def recompute(self, ctx: EventContext) -> FeatureSnapshot:
        """完全基于持久化数据重算，不读取 Redis。用于一致性校验与离线回放。"""
        from app.core.db import session_scope

        started = time.perf_counter()
        values: dict[str, Any] = {}
        validity: dict[str, str] = {}
        windows: dict[str, dict[str, Any]] = {}
        t = ctx.event_time

        async with session_scope() as session:
            for spec in self.dict.specs.values():
                if spec.is_windowed:
                    value, ok = await self._sql_window(session, spec, ctx, t)
                    values[spec.name] = value
                    validity[spec.name] = "valid" if ok else "not_applicable"
                    windows[spec.name] = self._window_meta(spec, ctx, ctx.entity_value(spec.entity))
                elif spec.name in ("user_case_history_cnt", "account_age_days",
                                   "user_blacklist_history_cnt", "ip_register_user_cnt_30d"):
                    prof = await self._profile_features(ctx)
                    values[spec.name] = prof.get(spec.name, spec.null_value)
                    validity[spec.name] = "not_applicable" if values[spec.name] is None else "valid"
                    windows[spec.name] = {"window": "none", "from": None, "to": iso(t)}
                elif spec.name == "device_env_risk_score":
                    is_new = await self._sql_is_new(session, "device", ctx.device_id, t)
                    values[spec.name] = device_env_risk(ctx.device_env or {}, is_new_device=is_new)
                    validity[spec.name] = "valid"
                elif spec.name == "device_new_flag":
                    is_new = await self._sql_is_new(session, "device", ctx.device_id, t)
                    values[spec.name] = 1 if is_new else 0
                    validity[spec.name] = "valid"
                elif spec.name == "event_amount":
                    values[spec.name] = float(ctx.amount or 0)
                    validity[spec.name] = "valid"
                elif spec.name == "event_hour_of_day":
                    values[spec.name] = (t.hour + 8) % 24
                    validity[spec.name] = "valid"
                elif spec.name in ("gray_list_hit_cnt", "ip_risk_flag"):
                    values[spec.name] = int(ctx.precomputed.get(spec.name, 0))
                    validity[spec.name] = "valid"
        # 比率
        for spec in self.dict.specs.values():
            if not spec.is_ratio:
                continue
            num = values.get(spec.numerator or "") or 0
            den = values.get(spec.denominator or "") or 0
            if not den:
                values[spec.name] = None
                validity[spec.name] = "not_applicable"
            else:
                values[spec.name] = round(float(num) / float(den), 6)
                validity[spec.name] = "valid"

        latency = (time.perf_counter() - started) * 1000
        return FeatureSnapshot(
            version=self.dict.version,
            values=values,
            validity=validity,
            windows=windows,
            computed_at=t,
            latency_ms=latency,
            source="sql",
        )

    async def _sql_is_new(self, session, kind: str, value: str | None, t: datetime) -> bool:
        if not value:
            return False
        column = {"device": "device_id", "ip": "ip", "user": "user_id"}[kind]
        first = (
            await session.execute(
                text(
                    f"SELECT min(event_time) FROM risk_events "  # noqa: S608
                    f"WHERE {column} = :v AND event_time <= :t"
                ),
                {"v": value, "t": t},
            )
        ).scalar_one()
        if first is None:
            return True
        return (t - first).total_seconds() < 86400

    def _current_contributes(self, binding: WindowBinding | None, ctx: EventContext) -> bool:
        """当前事件是否应为该窗口贡献一次计数。

        窗口语义为 (t-W, t] 且「当前有效事件计入一次」，因此在线路径先写后读。
        离线 SQL 重算时当前事件尚未落库，必须显式并入，否则两条路径会差一次。
        """
        if binding is None:
            return False
        if binding.events and ctx.event_type not in binding.events:
            return False
        if not self._predicate_ok(binding, ctx):
            return False
        if not ctx.entity_value(binding.entity):
            return False
        return bool(ctx.dedupe_value(binding.dedupe))

    async def _sql_window(self, session, spec: FeatureSpec, ctx: EventContext, t: datetime) -> tuple[Any, bool]:
        """用一条聚合 SQL 重算单个窗口特征（含当前事件）。"""
        entity_value = ctx.entity_value(spec.entity)
        if not entity_value:
            return spec.null_value, False
        window_s = spec.window_seconds or 0
        low = t.timestamp() - window_s
        from datetime import datetime, timezone

        low_dt = datetime.fromtimestamp(low, tz=timezone.utc)

        entity_pred = {
            "user": "user_id = :ev",
            "device": "device_id = :ev",
            "ip": "ip = :ev",
            "phone": "payload->>'receiver_phone' = :ev",
            "address": "payload->>'receiver_address' = :ev",
        }[spec.entity]

        # 找到该特征对应的写入绑定以取得去重键与事件类型；找不到说明当前事件类型不写这个特征
        binding: WindowBinding | None = None
        for b in BINDINGS_BY_EVENT.get(ctx.event_type, []):
            if b.feature == spec.name:
                binding = b
                break
        effective = binding or WindowBinding(spec.name, spec.entity, self._default_dedupe(spec.name), events=())

        dedupe_expr = {
            "event_id": "event_id",
            "user_id": "user_id",
            "order_id": "payload->>'order_id'",
            "coupon_id": "payload->>'coupon_id'",
            "refund_id": "payload->>'refund_id'",
            "payment_id": "payload->>'payment_id'",
        }[effective.dedupe]

        params: dict[str, Any] = {"ev": entity_value, "lo": low_dt, "hi": t}
        event_filter = ""
        if effective.events:
            event_filter = " AND event_type = ANY(:types)"
            params["types"] = list(effective.events)

        include_current = self._current_contributes(binding, ctx)
        params["include_current"] = include_current
        params["cur_dedupe"] = ctx.dedupe_value(effective.dedupe) or ""
        params["cur_amount"] = float(ctx.amount or 0)

        if spec.aggregate == "sum":
            amount_expr = {
                "order_amount": "(payload->'amount'->>'value')::numeric",
                "refund_amount": "(payload->'refund_amount'->>'value')::numeric",
            }[effective.amount or "order_amount"]
            sql = (
                "SELECT coalesce(sum(v), 0) FROM ("
                "  SELECT DISTINCT ON (d) d, v FROM ("
                f"    SELECT {dedupe_expr} AS d, {amount_expr} AS v, 1 AS pri FROM risk_events"
                f"     WHERE {entity_pred} AND event_time > :lo AND event_time <= :hi{event_filter}"
                "    UNION ALL"
                "    SELECT CAST(:cur_dedupe AS text) AS d, CAST(:cur_amount AS numeric) AS v, 0 AS pri"
                "     WHERE :include_current"
                "  ) u ORDER BY d, pri ASC"
                ") s"
            )
        else:
            sql = (
                "SELECT count(DISTINCT d) FROM ("
                f"  SELECT {dedupe_expr} AS d FROM risk_events"
                f"   WHERE {entity_pred} AND event_time > :lo AND event_time <= :hi{event_filter}"
                "  UNION ALL"
                "  SELECT CAST(:cur_dedupe AS text) WHERE :include_current"
                ") s"
            )

        # 售后成功类特征的数据源是业务表而非事件表
        if spec.name in ("phone_refund_success_cnt_30d", "address_refund_cnt_30d",
                         "address_high_value_refund_cnt_30d"):
            col = "receiver_phone" if spec.name.startswith("phone") else "receiver_address"
            extra = " AND amount >= 500" if "high_value" in spec.name else ""
            sql = (
                f"SELECT count(DISTINCT refund_id) FROM refund_applications "  # noqa: S608
                f"WHERE {col} = :ev AND status = 'refunded' AND refunded_at > :lo AND refunded_at <= :hi{extra}"
            )
        elif spec.name == "phone_paid_order_cnt_30d":
            sql = (
                "SELECT count(DISTINCT order_id) FROM orders WHERE receiver_phone = :ev "
                "AND status = 'paid' AND paid_at > :lo AND paid_at <= :hi"
            )
        elif spec.name == "user_paid_order_cnt_30d":
            sql = (
                "SELECT count(DISTINCT order_id) FROM orders WHERE user_id = :ev "
                "AND status = 'paid' AND paid_at > :lo AND paid_at <= :hi"
            )

        try:
            value = (await session.execute(text(sql), params)).scalar_one()
        except Exception as exc:  # noqa: BLE001
            logger.error("SQL 重算特征 %s 失败: %s", spec.name, exc)
            return spec.null_value, False
        if spec.aggregate == "sum":
            return float(Decimal(str(value or 0)).quantize(Decimal("0.01"))), True
        return int(value or 0), True

    @staticmethod
    def _default_dedupe(feature: str) -> str:
        for token, key in (
            ("coupon", "coupon_id"),
            ("refund", "refund_id"),
            ("pay", "payment_id"),
            ("order", "order_id"),
            ("_user_cnt", "user_id"),
            ("coupon_user_cnt", "user_id"),
            ("user_cnt", "user_id"),
        ):
            if token in feature:
                return key
        return "event_id"

    # ================================================================ 冷启动重建
    async def rebuild_from_store(self, environment: str | None = None, batch: int = 2000) -> dict[str, Any]:
        """依据已持久化事件重放滑动窗口，用于缓存丢失/重启后恢复。"""
        from app.core.db import session_scope

        redis = get_redis()
        cleared = 0
        cursor = 0
        async for key in redis.scan_iter(match=f"{Z_PREFIX}:*", count=500):
            await redis.delete(key)
            cleared += 1
        async for key in redis.scan_iter(match=f"{H_PREFIX}:*", count=500):
            await redis.delete(key)
            cleared += 1
        async for key in redis.scan_iter(match=f"{FIRST_PREFIX}:*", count=500):
            await redis.delete(key)
            cleared += 1

        replayed = 0
        async with session_scope() as session:
            sql = "SELECT event_id, event_type, user_id, event_time, device_id, ip, payload, environment FROM risk_events"
            params: dict[str, Any] = {}
            if environment:
                sql += " WHERE environment = :env"
                params["env"] = environment
            sql += " ORDER BY event_time ASC, id ASC"
            result = await session.stream(text(sql), params)
            async for row in result:
                ctx = context_from_row(row)
                await self.record(ctx)
                replayed += 1
        logger.info("特征窗口重建完成: cleared=%s replayed=%s", cleared, replayed)
        return {"clearedKeys": cleared, "replayedEvents": replayed, "featureVersion": self.dict.version}


def context_from_row(row: Any) -> EventContext:
    """从 risk_events 行重建 EventContext。"""
    payload = row[6] if not isinstance(row, dict) else row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    event_type = row[1] if not isinstance(row, dict) else row["event_type"]
    amount = None
    if payload.get("amount"):
        amount = Decimal(str(payload["amount"]["value"]))
    elif payload.get("refund_amount"):
        amount = Decimal(str(payload["refund_amount"]["value"]))
    doc_ids: dict[str, str] = {}
    for key in ("order_id", "coupon_id", "refund_id", "payment_id"):
        if payload.get(key):
            doc_ids[key] = str(payload[key])
    return EventContext(
        event_type=str(event_type),
        event_id=row[0] if not isinstance(row, dict) else row["event_id"],
        user_id=row[2] if not isinstance(row, dict) else row["user_id"],
        event_time=row[3] if not isinstance(row, dict) else row["event_time"],
        device_id=row[4] if not isinstance(row, dict) else row["device_id"],
        ip=row[5] if not isinstance(row, dict) else row["ip"],
        phone=payload.get("receiver_phone"),
        address=payload.get("receiver_address"),
        amount=amount,
        device_env=payload.get("device_env") or {},
        doc_ids=doc_ids,
        environment=(row[7] if not isinstance(row, dict) else row["environment"]) or "prod-demo",
        login_failed=payload.get("login_result") == "fail",
    )


_engine: FeatureEngine | None = None


def get_feature_engine() -> FeatureEngine:
    global _engine
    if _engine is None:
        _engine = FeatureEngine()
    return _engine
