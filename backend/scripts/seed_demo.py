"""初始化演示数据：账号、商品、券、规则与策略、场景数据集、图谱。

用法：
    python -m scripts.seed_demo              # 幂等：已有数据则跳过业务数据生成
    python -m scripts.seed_demo --reset      # 清空并重建（会删除全部业务与风控数据）
    python -m scripts.seed_demo --scale 2    # 放大场景规模

设计说明：
- 全部事件都通过真实的决策流水线提交，不直接写业务表，保证「演示数据」与
  「线上路径」一致（PRD U-01：不能以静态页面或固定返回值通过验收）。
- 随机种子固定，可复现。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.db import session_scope
from app.core.security import Role, hash_password
from app.core.timeutil import utcnow
from app.db.base import Base
from app.db.models import (
    AppUser,
    CouponTemplate,
    DatasetSample,
    Product,
    RiskListEntry,
    Rule,
    RuleRevision,
    StrategyVersion,
    UserProfile,
)
from app.domain.events import parse_event
from app.engine.pipeline import DecisionPipeline
from app.engine.rules import render_expression
from app.simulator.generator import COUPONS, PRODUCTS, DemoDatasetBuilder
from app.simulator.rules_seed import ALL_RULE_SEEDS, default_policy

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("seed")

DATASET_VERSION = "ds-demo-v1"

DEMO_ACCOUNTS = [
    ("reviewer", "风控审核员·李审", Role.REVIEWER, "seed_reviewer_password"),
    ("strategist", "风控策略师·王策", Role.STRATEGIST, "seed_strategist_password"),
    ("admin", "系统管理员·赵管", Role.ADMIN, "seed_admin_password"),
]


async def reset_all(engine) -> None:
    print(">>> 清空既有数据")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                TRUNCATE TABLE
                  audit_logs, case_events, case_actions, risk_cases,
                  evidence_outbox, idempotency_records, risk_decisions, risk_events,
                  challenges, llm_reviews, backtest_runs, simulation_runs, dataset_samples,
                  payments, refund_applications, orders, coupon_grants, login_authorizations,
                  risk_list_entries, list_import_batches, rule_revisions, rules, strategy_versions,
                  system_configs, user_profiles, products, coupon_templates,
                  app_users
                  -- 注意：model_versions 不在重置范围内。
                  -- 模型版本是部署产物（对应磁盘上的训练产物），不是演示数据；
                  -- 清空它会导致「模型产物已加载但注册表为空」，前端模型页显示为"还没有训练过模型"，
                  -- 而历史决策又引用着已消失的版本号。
                RESTART IDENTITY CASCADE
                """
            )
        )


async def ensure_grants(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO risk_app")
        )
        await conn.execute(text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO risk_app"))
        await conn.execute(text("REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM risk_app"))
        await conn.execute(text("GRANT SELECT, INSERT ON audit_logs TO risk_app"))


async def seed_catalog(session) -> None:
    for p in PRODUCTS:
        session.add(
            Product(
                sku=p["sku"], name=p["name"], category=p["category"], price=p["price"],
                currency="CNY", high_value=p["high_value"], stock=p["stock"], per_user_limit=3,
            )
        )
    for c in COUPONS:
        session.add(
            CouponTemplate(
                code=c["code"], name=c["name"], face_value=c["face_value"],
                currency="CNY", threshold=c["threshold"], high_value=c["high_value"],
                total_quota=100000, issued_count=0,
            )
        )
    await session.flush()
    print(f">>> 商品 {len(PRODUCTS)} 个 / 优惠券模板 {len(COUPONS)} 个")


async def seed_accounts(session) -> None:
    for username, display, role, pwd_attr in DEMO_ACCOUNTS:
        session.add(
            AppUser(
                username=username, display_name=display, role=str(role),
                password_hash=hash_password(getattr(settings, pwd_attr)),
                email=f"{username}@risk.local", is_active=True,
            )
        )
    await session.flush()
    print(f">>> 演示账号 {len(DEMO_ACCOUNTS)} 个（reviewer / strategist / admin）")


async def seed_rules(session) -> int:
    for spec in ALL_RULE_SEEDS:
        rule = Rule(
            code=spec["code"], name=spec["name"], scenario=spec["scenario"],
            description=spec["description"], condition=spec["condition"],
            condition_expr=render_expression(spec["condition"]), score=spec["score"],
            severity=spec["severity"], priority=spec["priority"], enabled=True,
            challenge_resolvable=spec.get("challenge_resolvable", False),
            created_by="系统初始化", updated_by="系统初始化",
        )
        session.add(rule)
        await session.flush()
        session.add(
            RuleRevision(
                rule_id=rule.id, rule_code=rule.code, version=rule.version,
                snapshot={
                    "id": rule.id, "code": rule.code, "name": rule.name, "scenario": rule.scenario,
                    "condition": rule.condition, "condition_expr": rule.condition_expr,
                    "score": rule.score, "severity": rule.severity, "priority": rule.priority,
                    "enabled": rule.enabled, "challenge_resolvable": rule.challenge_resolvable,
                    "version": rule.version,
                },
                changed_by="系统初始化", change_type="create",
            )
        )
    await session.flush()
    print(f">>> 规则 {len(ALL_RULE_SEEDS)} 条")
    return len(ALL_RULE_SEEDS)


async def seed_lists(session) -> None:
    entries = [
        ("white", "user", "U20260001", "家庭共享网络正常用户，人工确认无风险", "manual"),
        ("white", "ip", "198.51.100.13", "公司办公出口 IP，多员工正常使用", "manual"),
        ("gray", "device", "DEV-GRAY-0001", "历史存在异常环境特征，暂无确凿违规证据", "manual"),
        ("black", "ip", "203.0.113.200", "已确认的代理 IP 池出口", "import"),
    ]
    for list_type, entity_type, value, reason, source in entries:
        session.add(
            RiskListEntry(
                list_type=list_type, entity_type=entity_type, entity_value=value,
                reason=reason, source=source, enabled=True, created_by="系统初始化",
            )
        )
    await session.flush()
    print(f">>> 名单 {len(entries)} 条（白名单 2 / 灰名单 1 / 黑名单 1）")


async def publish_v1(session) -> None:
    """走与线上一致的发布逻辑生成基线策略版本（含规则冻结快照）。"""
    from app.services import strategy as strategy_service

    admin = AppUser(id=None, username="_system", display_name="系统初始化", role=Role.ADMIN)  # type: ignore[arg-type]
    result = await strategy_service.publish(
        session, user=admin, name="基线策略 v1",
        description="系统初始化发布的基线策略版本（含登录/领券/下单/支付/售后与全局规则）",
        config_override=default_policy(),
    )
    print(f">>> 策略版本 v{result['version']} 已发布，包含 {result['ruleCount']} 条启用规则")


async def seed_profiles(session, users) -> None:
    for u in users:
        session.add(
            UserProfile(
                user_id=u.user_id, nickname=u.nickname, phone=u.phone, email=u.email,
                registered_at=u.registered_at, register_ip=u.register_ip,
                register_device_id=u.register_device_id, register_source=u.register_source,
                account_status="active", risk_tags=[], is_synthetic=True,
            )
        )
    await session.flush()
    print(f">>> 用户档案 {len(users)} 个")


async def submit_events(events, settled_refund_ids: set[str]) -> dict:
    """按事件时间顺序通过真实流水线提交全部事件。"""
    pipeline = DecisionPipeline()
    stats = {"submitted": 0, "failed": 0, "byDecision": {}, "byEventType": {}}
    settlement_queue: list[tuple[str, object]] = []
    settled: set[str] = set()

    for ev in events:
        payload = dict(ev.payload)
        try:
            event = parse_event(payload)
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            print(f"    !! 事件校验失败 {payload.get('eventId')}: {exc}")
            continue
        try:
            async with session_scope() as session:
                outcome = await pipeline.decide(
                    session, event=event, caller="demo-seeder",
                    idempotency_key=payload["eventId"], environment="prod-demo",
                )
            decision = outcome.payload["decision"]["decision"]
            stats["submitted"] += 1
            stats["byDecision"][decision] = stats["byDecision"].get(decision, 0) + 1
            stats["byEventType"][str(event.event_type)] = stats["byEventType"].get(str(event.event_type), 0) + 1
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            print(f"    !! 事件处理失败 {payload.get('eventId')}: {exc}")
            continue

        # 历史欺诈退款：申请事件处理后立即结算为「退款成功」，形成既成事实
        rid = payload.get("refundId")
        if rid and rid in settled_refund_ids and rid not in settled:
            settled.add(rid)
            settlement_queue.append((rid, ev.event_time))
            refunded_at = ev.event_time + timedelta(days=1)
            async with session_scope() as session:
                await session.execute(
                    text(
                        "UPDATE refund_applications SET status='refunded', refunded_at=:t,"
                        " rejected_at=NULL, reject_reason=NULL WHERE refund_id=:rid"
                    ),
                    {"t": refunded_at, "rid": rid},
                )
            # 「退款成功」不对应五类风控事件，必须显式同步进滑动窗口，
            # 否则「同地址多次退款成功」这类特征在在线热路径上恒为 0
            from decimal import Decimal as _Decimal

            from app.engine.features import get_feature_engine

            # 注意：生成器构造的载荷使用接口入参的 camelCase 键名
            await get_feature_engine().record_business_transition(
                kind="refund_settled",
                event_time=refunded_at,
                refund_id=rid,
                address=payload.get("receiverAddress"),
                phone=payload.get("receiverPhone"),
                amount=_Decimal(str(payload["refundAmount"]["value"])),
            )
    print(
        f">>> 事件提交完成：成功 {stats['submitted']} / 失败 {stats['failed']}，"
        f"历史退款结算 {len(settled)} 笔"
    )
    print(f"    决策分布: {stats['byDecision']}")
    return stats


async def write_dataset(labels: dict[str, tuple[int, str, str]]) -> int:
    """把生成场景的事件写入带标签数据集（供模型训练与回测）。"""
    written = 0
    async with session_scope() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT d.event_id, d.event_type, d.user_id, e.event_time, d.feature_snapshot,"
                    " e.payload FROM risk_decisions d JOIN risk_events e ON e.event_id = d.event_id"
                )
            )
        ).all()
        for event_id, event_type, user_id, event_time, snapshot, payload in rows:
            meta = labels.get(event_id)
            if meta is None:
                continue
            label, scenario_tag, label_source = meta
            values = (snapshot or {}).get("values") or {}
            session.add(
                DatasetSample(
                    dataset_version=DATASET_VERSION, sample_key=f"{DATASET_VERSION}:{event_id}",
                    event_id=event_id, event_type=event_type, user_id=user_id,
                    event_time=event_time, scenario_tag=scenario_tag, label=label,
                    label_source=label_source, split="train" if label == 0 else "train",
                    features={**values, "__event__": payload},
                )
            )
            written += 1
    print(f">>> 数据集 {DATASET_VERSION} 写入 {written} 条带标签样本")
    return written


async def sync_graph() -> None:
    from app.services import graph

    try:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT decision_id, event_id, event_type, user_id, decision, risk_level,"
                        " final_score, environment, decided_at FROM risk_decisions"
                    )
                )
            ).all()
            events = (
                await session.execute(text("SELECT event_id, payload FROM risk_events"))
            ).all()
        payload_map = {r[0]: r[1] for r in events}
        synced = 0
        for row in rows:
            payload = payload_map.get(row[1]) or {}
            entities = {
                "device": payload.get("device_id"),
                "ip": payload.get("ip"),
                "phone": payload.get("receiver_phone"),
                "address": payload.get("receiver_address"),
                "order": payload.get("order_id"),
                "coupon": payload.get("coupon_id"),
                "refund": payload.get("refund_id"),
            }
            await graph.sync_decision({
                "decisionId": row[0], "eventId": row[1], "eventType": row[2], "userId": row[3],
                "decision": row[4], "riskLevel": row[5], "finalScore": float(row[6]),
                "environment": row[7], "entities": {k: v for k, v in entities.items() if v},
                "decidedAt": row[8].isoformat(),
            })
            synced += 1
        stats = await graph.stats()
        print(f">>> 图谱同步 {synced} 条决策，节点 {stats['nodes']} 个 / 关系 {stats['relationships']} 条")
    except Exception as exc:  # noqa: BLE001
        print(f">>> 图谱同步跳过（{exc}）")


async def main(reset: bool, scale: int) -> None:
    engine = create_async_engine(settings.owner_database_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_grants(engine)

    if reset:
        await reset_all(engine)

    async with session_scope() as session:
        existing = (await session.execute(text("SELECT count(*) FROM risk_decisions"))).scalar_one()
        if existing:
            print(f">>> 已存在 {existing} 条决策，跳过业务数据生成（使用 --reset 重建）")
            await engine.dispose()
            return
        await seed_catalog(session)
        await seed_accounts(session)
        await seed_lists(session)
        await seed_rules(session)
        await publish_v1(session)

    builder = DemoDatasetBuilder(seed=20260928)
    for _ in range(max(1, scale)):
        users, events, settled = builder.build()
        break
    async with session_scope() as session:
        await seed_profiles(session, users)

    labels = {e.payload["eventId"]: (e.label, e.scenario_tag, e.label_source) for e in events}
    print(f">>> 生成场景事件 {len(events)} 条（含四类风险场景与正常对照）")
    stats = await submit_events(events, set(settled))
    await write_dataset(labels)
    await sync_graph()

    async with session_scope() as session:
        summary = (
            await session.execute(
                text(
                    """
                    SELECT
                      (SELECT count(*) FROM risk_events) AS events,
                      (SELECT count(*) FROM risk_decisions) AS decisions,
                      (SELECT count(*) FROM risk_cases) AS cases,
                      (SELECT count(*) FROM challenges) AS challenges,
                      (SELECT count(*) FROM orders) AS orders,
                      (SELECT count(*) FROM refund_applications) AS refunds,
                      (SELECT count(*) FROM coupon_grants) AS coupons,
                      (SELECT count(*) FROM audit_logs) AS audits,
                      (SELECT count(*) FROM user_profiles) AS users
                    """
                )
            )
        ).first()
    print(">>> 初始化完成")
    print(f"    事件 {summary[0]} / 决策 {summary[1]} / 案件 {summary[2]} / 挑战 {summary[3]}")
    print(f"    订单 {summary[4]} / 退款申请 {summary[5]} / 领券 {summary[6]} / 审计 {summary[7]} / 用户 {summary[8]}")
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="清空既有数据后重建")
    parser.add_argument("--scale", type=int, default=1, help="场景规模倍数（当前用于文档与后续扩展）")
    args = parser.parse_args()
    asyncio.run(main(args.reset, args.scale))
