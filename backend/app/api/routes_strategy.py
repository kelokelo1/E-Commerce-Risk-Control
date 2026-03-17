"""策略与规则配置接口。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, DbSession, require
from app.core.security import Perm
from app.db.models import AppUser
from app.domain.enums import DECISION_LABEL, EVENT_TYPE_LABEL, RISK_LEVEL_LABEL
from app.engine.feature_spec import load_dictionary
from app.engine.policy import DEFAULT_POLICY
from app.engine.rules import COMPARISON_OPS, LOGIC_OPS, OP_SYMBOL
from app.services import strategy as strategy_service

router = APIRouter(prefix="/strategy", tags=["策略配置"])


@router.get("/rules", summary="规则列表")
async def list_rules(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.RULE_READ))],
    scenario: str | None = None, enabled: bool | None = None, keyword: str | None = None,
) -> dict:
    items = await strategy_service.list_rules(db, scenario=scenario, enabled=enabled, keyword=keyword)
    return {"items": items, "total": len(items)}


@router.post("/rules", summary="新增规则")
async def create_rule(
    payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.RULE_WRITE))],
) -> dict:
    return await strategy_service.create_rule(db, data=payload, user=user)


@router.put("/rules/{rule_id}", summary="编辑规则")
async def update_rule(
    rule_id: int, payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.RULE_WRITE))],
) -> dict:
    return await strategy_service.update_rule(db, rule_id=rule_id, data=payload, user=user)


@router.post("/rules/{rule_id}/toggle", summary="启用 / 停用规则")
async def toggle_rule(
    rule_id: int, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.RULE_WRITE))],
    enabled: bool = True, reason: str | None = None,
) -> dict:
    return await strategy_service.toggle_rule(db, rule_id=rule_id, enabled=enabled, user=user, reason=reason)


@router.post("/rules/{rule_id}/retire", summary="退役规则（历史引用保留）")
async def retire_rule(
    rule_id: int, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.RULE_WRITE))],
    reason: str = "退役规则",
) -> dict:
    return await strategy_service.retire_rule(db, rule_id=rule_id, user=user, reason=reason)


@router.get("/rules/{rule_id}/revisions", summary="规则变更历史")
async def rule_revisions(
    rule_id: int, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.RULE_READ))]
) -> dict:
    from sqlalchemy import select

    from app.db.models import RuleRevision
    from app.core.timeutil import iso

    rows = (
        await db.execute(
            select(RuleRevision).where(RuleRevision.rule_id == rule_id).order_by(RuleRevision.id.desc())
        )
    ).scalars().all()
    return {
        "items": [
            {"id": r.id, "version": r.version, "changeType": r.change_type,
             "changedBy": r.changed_by, "createdAt": iso(r.created_at), "snapshot": r.snapshot}
            for r in rows
        ]
    }


@router.get("/versions", summary="策略版本列表")
async def list_versions(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.RULE_READ))]) -> dict:
    return {"items": await strategy_service.list_versions(db)}


@router.get("/versions/{version}", summary="策略版本详情（含冻结规则快照）")
async def version_detail(
    version: int, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.RULE_READ))]
) -> dict:
    return await strategy_service.version_detail(db, version)


@router.post("/publish", summary="发布策略版本")
async def publish(
    payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.RULE_PUBLISH))],
) -> dict:
    return await strategy_service.publish(
        db, user=user, name=payload.get("name"), description=payload.get("description"),
        config_override=payload.get("config"),
    )


@router.post("/rollback", summary="回滚到指定策略版本")
async def rollback(
    db: DbSession, user: Annotated[AppUser, Depends(require(Perm.RULE_PUBLISH))],
    target_version: int = 1, reason: str = "回滚策略版本",
) -> dict:
    return await strategy_service.rollback(db, target_version=target_version, user=user, reason=reason)


@router.get("/active", summary="当前生效策略")
async def active(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.RULE_READ))]) -> dict:
    row = await strategy_service.get_active(db)
    if row is None:
        return {"active": None, "defaultPolicy": DEFAULT_POLICY}
    return {"active": await strategy_service.version_detail(db, row.version), "defaultPolicy": DEFAULT_POLICY}


@router.get("/metadata", summary="条件编辑器元数据（字段 / 操作符 / 枚举）")
async def metadata(_: Annotated[AppUser, Depends(require(Perm.RULE_READ))]) -> dict:
    d = load_dictionary()
    return {
        "logicOperators": sorted(LOGIC_OPS),
        "comparisonOperators": [
            {"value": op, "symbol": OP_SYMBOL.get(op, op)} for op in sorted(COMPARISON_OPS)
        ],
        "featureFields": [
            {"name": s.name, "label": s.label, "entity": s.entity, "window": s.window,
             "valueType": s.value_type, "aggregate": s.aggregate}
            for s in d.specs.values()
        ],
        "eventFields": [
            {"name": "event_type", "label": "事件类型", "valueType": "enum",
             "values": list(EVENT_TYPE_LABEL.keys())},
            {"name": "environment", "label": "环境标识", "valueType": "string"},
            {"name": "quantity", "label": "购买数量", "valueType": "int"},
            {"name": "user_id", "label": "用户编号", "valueType": "string"},
        ],
        "featureDictionaryVersion": d.version,
        "scenarios": [{"value": "all", "label": "全部场景"}] + [
            {"value": k, "label": v} for k, v in EVENT_TYPE_LABEL.items()
        ],
        "severities": ["low", "medium", "high", "critical"],
        "decisions": DECISION_LABEL,
        "riskLevels": RISK_LEVEL_LABEL,
    }
