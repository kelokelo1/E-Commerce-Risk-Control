"""策略与规则管理：草稿编辑、校验、发布、版本历史、回滚。

发布 = 把当前启用规则快照冻结进新的 StrategyVersion；历史决策持有原版本，
后续编辑不会改写历史（PRD FR-05）。
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.core.errors import Conflict, NotFound, ValidationFailure
from app.core.timeutil import iso, utcnow
from app.db.models import AppUser, Rule, RuleRevision, StrategyVersion
from app.domain.enums import EventType
from app.engine.policy import DEFAULT_POLICY, merged_policy, validate_policy
from app.engine.rules import render_expression, validate_condition

logger = logging.getLogger("risk.strategy")


def _rule_dict(rule: Rule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "code": rule.code,
        "name": rule.name,
        "scenario": rule.scenario,
        "description": rule.description,
        "condition": rule.condition,
        "conditionExpr": rule.condition_expr or render_expression(rule.condition),
        "score": rule.score,
        "severity": rule.severity,
        "priority": rule.priority,
        "enabled": rule.enabled,
        "challengeResolvable": rule.challenge_resolvable,
        "version": rule.version,
        "retired": rule.retired,
        "createdBy": rule.created_by,
        "updatedBy": rule.updated_by,
        "createdAt": iso(rule.created_at),
        "updatedAt": iso(rule.updated_at),
    }


def _snapshot_entry(rule: Rule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "code": rule.code,
        "name": rule.name,
        "scenario": rule.scenario,
        "description": rule.description,
        "condition": rule.condition,
        "condition_expr": rule.condition_expr or render_expression(rule.condition),
        "score": rule.score,
        "severity": rule.severity,
        "priority": rule.priority,
        "enabled": rule.enabled,
        "challenge_resolvable": rule.challenge_resolvable,
        "version": rule.version,
    }


def validate_rule_payload(data: dict[str, Any]) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    if not data.get("name"):
        errors.append({"field": "name", "msg": "规则名称必填"})
    scenario = data.get("scenario", "all")
    if scenario != "all" and scenario not in {str(e) for e in EventType}:
        errors.append({"field": "scenario", "msg": f"未知场景 {scenario!r}"})
    score = data.get("score", 10)
    if isinstance(score, bool) or not isinstance(score, int) or score < 0 or score > 100:
        errors.append({"field": "score", "msg": "分值必须是 0-100 的整数（不允许负数）"})
    severity = data.get("severity", "medium")
    if severity not in ("low", "medium", "high", "critical"):
        errors.append({"field": "severity", "msg": "严重级别必须是 low/medium/high/critical"})
    condition = data.get("condition")
    if not isinstance(condition, dict) or not condition:
        errors.append({"field": "condition", "msg": "条件树不能为空"})
    else:
        try:
            validate_condition(condition)
        except ValidationFailure as exc:
            errors.append({"field": "condition", "msg": exc.message})
            for item in (exc.detail or [])[:5]:
                errors.append({"field": f"condition.{item.get('field','')}", "msg": str(item.get("msg"))})
    if errors:
        raise ValidationFailure(f"规则校验失败，共 {len(errors)} 处错误", detail=errors)
    return data


async def create_rule(session: AsyncSession, *, data: dict[str, Any], user: AppUser) -> dict[str, Any]:
    validate_rule_payload(data)
    code = data.get("code") or f"R{utcnow():%y%m%d%H%M%S}"
    exists = (await session.execute(select(Rule).where(Rule.code == code))).scalar_one_or_none()
    if exists is not None:
        raise Conflict(f"规则编码已存在: {code}")
    condition = data["condition"]
    rule = Rule(
        code=code,
        name=data["name"],
        scenario=data.get("scenario", "all"),
        description=data.get("description"),
        condition=condition,
        condition_expr=data.get("conditionExpr") or render_expression(condition),
        score=int(data.get("score", 10)),
        severity=data.get("severity", "medium"),
        priority=int(data.get("priority", 100)),
        enabled=bool(data.get("enabled", True)),
        challenge_resolvable=bool(data.get("challengeResolvable", False)),
        created_by=user.display_name,
        updated_by=user.display_name,
    )
    session.add(rule)
    await session.flush()
    session.add(
        RuleRevision(rule_id=rule.id, rule_code=rule.code, version=rule.version,
                     snapshot=_snapshot_entry(rule), changed_by=user.display_name, change_type="create")
    )
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="rule_create", object_type="rule", object_id=rule.code, after=_rule_dict(rule),
        reason=data.get("reason") or "新建风控规则",
    )
    return _rule_dict(rule)


async def update_rule(
    session: AsyncSession, *, rule_id: int, data: dict[str, Any], user: AppUser
) -> dict[str, Any]:
    rule = (await session.execute(select(Rule).where(Rule.id == rule_id))).scalar_one_or_none()
    if rule is None:
        raise NotFound(f"规则不存在: {rule_id}")
    merged = {
        "name": data.get("name", rule.name),
        "scenario": data.get("scenario", rule.scenario),
        "score": data.get("score", rule.score),
        "severity": data.get("severity", rule.severity),
        "condition": data.get("condition", rule.condition),
        "description": data.get("description", rule.description),
    }
    validate_rule_payload(merged)
    before = _rule_dict(rule)
    rule.name = merged["name"]
    rule.scenario = merged["scenario"]
    rule.score = int(merged["score"])
    rule.severity = merged["severity"]
    rule.condition = merged["condition"]
    rule.condition_expr = data.get("conditionExpr") or render_expression(merged["condition"])
    rule.description = merged["description"]
    rule.priority = int(data.get("priority", rule.priority))
    rule.enabled = bool(data.get("enabled", rule.enabled))
    rule.challenge_resolvable = bool(data.get("challengeResolvable", rule.challenge_resolvable))
    rule.version += 1
    rule.updated_by = user.display_name
    await session.flush()
    session.add(
        RuleRevision(rule_id=rule.id, rule_code=rule.code, version=rule.version,
                     snapshot=_snapshot_entry(rule), changed_by=user.display_name, change_type="update")
    )
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="rule_update", object_type="rule", object_id=rule.code,
        before=before, after=_rule_dict(rule), reason=data.get("reason") or "修改风控规则",
    )
    return _rule_dict(rule)


async def toggle_rule(session: AsyncSession, *, rule_id: int, enabled: bool, user: AppUser, reason: str | None = None) -> dict[str, Any]:
    rule = (await session.execute(select(Rule).where(Rule.id == rule_id))).scalar_one_or_none()
    if rule is None:
        raise NotFound(f"规则不存在: {rule_id}")
    before = {"enabled": rule.enabled}
    rule.enabled = enabled
    rule.version += 1
    rule.updated_by = user.display_name
    await session.flush()
    session.add(
        RuleRevision(rule_id=rule.id, rule_code=rule.code, version=rule.version,
                     snapshot=_snapshot_entry(rule), changed_by=user.display_name,
                     change_type="enable" if enabled else "disable")
    )
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="rule_toggle", object_type="rule", object_id=rule.code,
        before=before, after={"enabled": enabled}, reason=reason or ("启用规则" if enabled else "停用规则"),
    )
    return _rule_dict(rule)


async def retire_rule(session: AsyncSession, *, rule_id: int, user: AppUser, reason: str) -> dict[str, Any]:
    rule = (await session.execute(select(Rule).where(Rule.id == rule_id))).scalar_one_or_none()
    if rule is None:
        raise NotFound(f"规则不存在: {rule_id}")
    rule.retired = True
    rule.enabled = False
    rule.version += 1
    rule.updated_by = user.display_name
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="rule_retire", object_type="rule", object_id=rule.code,
        after={"retired": True}, reason=reason,
    )
    return _rule_dict(rule)


async def list_rules(
    session: AsyncSession, *, scenario: str | None = None, enabled: bool | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(Rule).where(Rule.retired.is_(False))
    if scenario:
        stmt = stmt.where(Rule.scenario == scenario)
    if enabled is not None:
        stmt = stmt.where(Rule.enabled.is_(enabled))
    if keyword:
        stmt = stmt.where(Rule.name.ilike(f"%{keyword}%") | Rule.code.ilike(f"%{keyword}%"))
    rows = (await session.execute(stmt.order_by(Rule.priority, Rule.code))).scalars().all()
    return [_rule_dict(r) for r in rows]


def _config_hash(config: dict[str, Any], rules: list[dict[str, Any]]) -> str:
    payload = json.dumps({"config": config, "rules": rules}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def publish(
    session: AsyncSession, *, user: AppUser, name: str | None = None,
    description: str | None = None, config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(Rule).where(Rule.enabled.is_(True), Rule.retired.is_(False)).order_by(Rule.priority, Rule.code)
        )
    ).scalars().all()
    if not rows:
        raise Conflict("没有启用的规则，无法发布策略版本")
    rules = [_snapshot_entry(r) for r in rows]

    current = (
        await session.execute(
            select(StrategyVersion).where(StrategyVersion.status == "published").order_by(StrategyVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()
    base_config = current.config if current else DEFAULT_POLICY
    config = merged_policy({**(base_config or {}), **(config_override or {})})
    validate_policy(config)

    next_version = (
        await session.execute(text("SELECT coalesce(max(version), 0) + 1 FROM strategy_versions"))
    ).scalar_one()
    version = StrategyVersion(
        version=int(next_version),
        name=name or f"策略版本 v{next_version}",
        description=description,
        status="published",
        config=config,
        rules_snapshot=rules,
        config_hash=_config_hash(config, rules),
        created_by=user.display_name,
        published_by=user.display_name,
        published_at=utcnow(),
    )
    session.add(version)
    if current is not None:
        current.status = "archived"
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="strategy_publish", object_type="strategy_version", object_id=str(version.version),
        before={"activeVersion": current.version if current else None},
        after={"version": version.version, "ruleCount": len(rules), "configHash": version.config_hash},
        reason=description or "发布策略版本",
    )
    return await version_detail(session, version.version)


async def rollback(session: AsyncSession, *, target_version: int, user: AppUser, reason: str) -> dict[str, Any]:
    target = (
        await session.execute(select(StrategyVersion).where(StrategyVersion.version == target_version))
    ).scalar_one_or_none()
    if target is None:
        raise NotFound(f"策略版本不存在: {target_version}")
    current = (
        await session.execute(
            select(StrategyVersion).where(StrategyVersion.status == "published").order_by(StrategyVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()
    next_version = (
        await session.execute(text("SELECT coalesce(max(version), 0) + 1 FROM strategy_versions"))
    ).scalar_one()
    new_version = StrategyVersion(
        version=int(next_version),
        name=f"回滚自 v{target_version}",
        description=reason,
        status="published",
        config=target.config,
        rules_snapshot=target.rules_snapshot,
        config_hash=target.config_hash,
        created_by=user.display_name,
        published_by=user.display_name,
        published_at=utcnow(),
        rollback_of=target_version,
    )
    session.add(new_version)
    if current is not None:
        current.status = "archived"
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="strategy_rollback", object_type="strategy_version", object_id=str(new_version.version),
        before={"activeVersion": current.version if current else None},
        after={"version": new_version.version, "rollbackOf": target_version}, reason=reason,
    )
    return await version_detail(session, new_version.version)


async def version_detail(session: AsyncSession, version: int) -> dict[str, Any]:
    row = (
        await session.execute(select(StrategyVersion).where(StrategyVersion.version == version))
    ).scalar_one_or_none()
    if row is None:
        raise NotFound(f"策略版本不存在: {version}")
    return {
        "id": row.id,
        "version": row.version,
        "name": row.name,
        "description": row.description,
        "status": row.status,
        "config": row.config,
        "ruleCount": len(row.rules_snapshot or []),
        "rules": row.rules_snapshot,
        "configHash": row.config_hash,
        "createdBy": row.created_by,
        "publishedBy": row.published_by,
        "publishedAt": iso(row.published_at),
        "rollbackOf": row.rollback_of,
        "createdAt": iso(row.created_at),
    }


async def list_versions(session: AsyncSession, limit: int = 50) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(StrategyVersion).order_by(StrategyVersion.version.desc()).limit(limit)
        )
    ).scalars().all()
    return [
        {
            "id": r.id, "version": r.version, "name": r.name, "status": r.status,
            "ruleCount": len(r.rules_snapshot or []), "configHash": r.config_hash,
            "publishedBy": r.published_by, "publishedAt": iso(r.published_at),
            "rollbackOf": r.rollback_of, "description": r.description,
        }
        for r in rows
    ]


async def get_active(session: AsyncSession) -> StrategyVersion | None:
    return (
        await session.execute(
            select(StrategyVersion).where(StrategyVersion.status == "published").order_by(StrategyVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()
