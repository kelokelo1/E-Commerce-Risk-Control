"""名单库维护：CRUD、批量导入（预检查 / 重复提示 / 逐行错误 / 结果汇总）。"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.core.errors import Conflict, NotFound, ValidationFailure
from app.core.timeutil import iso, to_utc, utcnow
from app.db.models import AppUser, ListImportBatch, RiskListEntry
from app.domain.enums import EntityType, ListType

MAX_IMPORT_ROWS = 5000


def _entry_dict(row: RiskListEntry) -> dict[str, Any]:
    return {
        "id": row.id,
        "listType": row.list_type,
        "entityType": row.entity_type,
        "entityValue": row.entity_value,
        "reason": row.reason,
        "source": row.source,
        "effectiveFrom": iso(row.effective_from),
        "effectiveTo": iso(row.effective_to),
        "enabled": row.enabled,
        "hitCount": row.hit_count,
        "createdBy": row.created_by,
        "importBatchId": row.import_batch_id,
        "createdAt": iso(row.created_at),
        "updatedAt": iso(row.updated_at),
    }


async def create_entry(session: AsyncSession, *, data: dict[str, Any], user: AppUser) -> dict[str, Any]:
    list_type = data.get("listType")
    entity_type = data.get("entityType")
    value = (data.get("entityValue") or "").strip()
    if list_type not in {str(x) for x in ListType}:
        raise ValidationFailure(f"非法名单类型: {list_type!r}")
    if entity_type not in {str(x) for x in EntityType}:
        raise ValidationFailure(f"非法实体类型: {entity_type!r}")
    if not value:
        raise ValidationFailure("实体取值不能为空")
    if entity_type == "ip":
        import ipaddress

        try:
            ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValidationFailure(f"非法 IP: {value!r}") from exc
    if entity_type == "phone":
        digits = "".join(c for c in value if c.isdigit())
        if len(digits) < 7:
            raise ValidationFailure(f"非法手机号: {value!r}")

    exists = (
        await session.execute(
            select(RiskListEntry).where(
                RiskListEntry.list_type == list_type,
                RiskListEntry.entity_type == entity_type,
                RiskListEntry.entity_value == value,
            )
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise Conflict(f"该 {entity_type}={value} 已存在于{list_type}名单中")

    row = RiskListEntry(
        list_type=list_type, entity_type=entity_type, entity_value=value,
        reason=data.get("reason"), source=data.get("source") or "manual",
        effective_from=to_utc(data["effectiveFrom"]) if data.get("effectiveFrom") else None,
        effective_to=to_utc(data["effectiveTo"]) if data.get("effectiveTo") else None,
        enabled=bool(data.get("enabled", True)), created_by=user.display_name,
    )
    session.add(row)
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="list_create", object_type="risk_list_entry", object_id=str(row.id),
        after=_entry_dict(row), reason=data.get("reason") or "新增名单条目",
    )
    return _entry_dict(row)


async def update_entry(session: AsyncSession, *, entry_id: int, data: dict[str, Any], user: AppUser) -> dict[str, Any]:
    row = (await session.execute(select(RiskListEntry).where(RiskListEntry.id == entry_id))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"名单条目不存在: {entry_id}")
    before = _entry_dict(row)
    for field, column in (
        ("reason", "reason"), ("source", "source"), ("enabled", "enabled"),
        ("effectiveFrom", "effective_from"), ("effectiveTo", "effective_to"),
    ):
        if field in data:
            value = data[field]
            if field.startswith("effective") and value:
                value = to_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
            setattr(row, column, value)
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="list_update", object_type="risk_list_entry", object_id=str(row.id),
        before=before, after=_entry_dict(row), reason=data.get("reason") or "修改名单条目",
    )
    return _entry_dict(row)


async def delete_entry(session: AsyncSession, *, entry_id: int, user: AppUser, reason: str) -> None:
    row = (await session.execute(select(RiskListEntry).where(RiskListEntry.id == entry_id))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"名单条目不存在: {entry_id}")
    before = _entry_dict(row)
    await session.delete(row)
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="list_delete", object_type="risk_list_entry", object_id=str(entry_id),
        before=before, reason=reason,
    )


async def query_entries(
    session: AsyncSession, *, list_type: str | None = None, entity_type: str | None = None,
    keyword: str | None = None, enabled: bool | None = None, page: int = 1, page_size: int = 20,
) -> dict[str, Any]:
    conds, params = [], {}
    if list_type:
        conds.append("list_type = :lt"); params["lt"] = list_type
    if entity_type:
        conds.append("entity_type = :et"); params["et"] = entity_type
    if enabled is not None:
        conds.append("enabled = :en"); params["en"] = enabled
    if keyword:
        conds.append("(entity_value ILIKE :kw OR reason ILIKE :kw)")
        params["kw"] = f"%{keyword}%"
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    total = (await session.execute(text(f"SELECT count(*) FROM risk_list_entries {where}"), params)).scalar_one()
    params.update({"limit": page_size, "offset": (page - 1) * page_size})
    rows = (
        await session.execute(
            text(
                f"""SELECT id, list_type, entity_type, entity_value, reason, source,
                           effective_from, effective_to, enabled, hit_count, created_by,
                           import_batch_id, created_at, updated_at
                      FROM risk_list_entries {where}
                     ORDER BY list_type, entity_type, id DESC LIMIT :limit OFFSET :offset"""
            ),
            params,
        )
    ).all()
    items = [
        {
            "id": r[0], "listType": r[1], "entityType": r[2], "entityValue": r[3], "reason": r[4],
            "source": r[5], "effectiveFrom": iso(r[6]), "effectiveTo": iso(r[7]), "enabled": r[8],
            "hitCount": r[9], "createdBy": r[10], "importBatchId": r[11],
            "createdAt": iso(r[12]), "updatedAt": iso(r[13]),
        }
        for r in rows
    ]
    stats = (
        await session.execute(
            text("SELECT list_type, count(*) FROM risk_list_entries GROUP BY list_type")
        )
    ).all()
    return {
        "total": int(total), "page": page, "pageSize": page_size, "items": items,
        "stats": {r[0]: int(r[1]) for r in stats},
    }


def parse_import_csv(content: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析 CSV。返回 (合法行, 错误行)，逐行给出可定位反馈。"""
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(content.strip()))
    if not reader.fieldnames:
        return [], [{"line": 0, "msg": "CSV 缺少表头，需要 entityValue 列"}]
    fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    if "entityvalue" not in fields:
        return [], [{"line": 1, "msg": f"CSV 必须包含 entityValue 列，当前表头: {reader.fieldnames}"}]
    for idx, raw in enumerate(reader, start=2):
        if idx - 1 > MAX_IMPORT_ROWS:
            errors.append({"line": idx, "msg": f"超过单次导入上限 {MAX_IMPORT_ROWS} 行，其余行已忽略"})
            break
        normalized = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        value = normalized.get("entityvalue", "")
        if not value:
            errors.append({"line": idx, "msg": "entityValue 为空", "raw": raw})
            continue
        valid.append(
            {
                "line": idx,
                "entityValue": value,
                "entityType": normalized.get("entitytype") or normalized.get("type") or "",
                "listType": normalized.get("listtype") or "",
                "reason": normalized.get("reason") or "",
                "effectiveTo": normalized.get("effectiveto") or "",
            }
        )
    return valid, errors


async def import_entries(
    session: AsyncSession, *, content: str, list_type: str, entity_type: str,
    user: AppUser, dry_run: bool = False,
) -> dict[str, Any]:
    if list_type not in {str(x) for x in ListType}:
        raise ValidationFailure(f"非法名单类型: {list_type!r}")
    if entity_type not in {str(x) for x in EntityType}:
        raise ValidationFailure(f"非法实体类型: {entity_type!r}")
    parsed, errors = parse_import_csv(content)
    if not parsed and not errors:
        raise ValidationFailure("CSV 中没有可导入的数据行")

    batch = ListImportBatch(
        list_type=list_type, entity_type=entity_type, total_rows=len(parsed) + len(errors),
        dry_run=dry_run, created_by=user.display_name,
    )
    session.add(batch)
    await session.flush()

    inserted = duplicates = failed = 0
    preview: list[dict[str, Any]] = []
    for item in parsed:
        value = item["entityValue"]
        if entity_type == "ip":
            import ipaddress

            try:
                ipaddress.ip_address(value)
            except ValueError:
                failed += 1
                errors.append({"line": item["line"], "msg": f"非法 IP: {value!r}"})
                continue
        exists = (
            await session.execute(
                select(RiskListEntry.id).where(
                    RiskListEntry.list_type == list_type,
                    RiskListEntry.entity_type == entity_type,
                    RiskListEntry.entity_value == value,
                )
            )
        ).first()
        if exists:
            duplicates += 1
            preview.append({"line": item["line"], "entityValue": value, "result": "duplicate"})
            continue
        if dry_run:
            inserted += 1
            preview.append({"line": item["line"], "entityValue": value, "result": "would_insert"})
            continue
        row = RiskListEntry(
            list_type=list_type, entity_type=entity_type, entity_value=value,
            reason=item["reason"] or f"批量导入（批次 {batch.id}）",
            source="import", created_by=user.display_name, import_batch_id=batch.id,
            effective_to=(
                to_utc(datetime.fromisoformat(item["effectiveTo"].replace("Z", "+00:00")))
                if item["effectiveTo"] else None
            ),
        )
        session.add(row)
        inserted += 1
        preview.append({"line": item["line"], "entityValue": value, "result": "inserted"})

    batch.inserted = inserted
    batch.duplicates = duplicates
    batch.failed = failed + len([e for e in errors if e.get("line", 0) > 0 and "msg" in e])
    batch.errors = errors[:200]
    await session.flush()

    if not dry_run and inserted:
        await write_audit(
            session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
            action="list_import", object_type="list_import_batch", object_id=str(batch.id),
            after={"listType": list_type, "entityType": entity_type, "inserted": inserted,
                   "duplicates": duplicates, "failed": batch.failed},
            reason=f"批量导入{list_type}名单（{entity_type}）",
        )
    return {
        "batchId": batch.id,
        "dryRun": dry_run,
        "listType": list_type,
        "entityType": entity_type,
        "totalRows": batch.total_rows,
        "inserted": inserted,
        "duplicates": duplicates,
        "failed": failed,
        "errors": errors[:200],
        "preview": preview[:50],
        "precheck": {
            "validRows": len(parsed),
            "invalidRows": len(errors),
            "duplicateRows": duplicates,
            "message": "预检查完成，未写入数据库" if dry_run else "导入完成",
        },
    }
