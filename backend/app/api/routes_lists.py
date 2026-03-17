"""名单库接口（含批量导入预检查）。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from app.api.deps import CurrentUser, DbSession, require
from app.core.errors import ValidationFailure
from app.core.security import Perm
from app.db.models import AppUser
from app.domain.enums import ENTITY_TYPE_LABEL, LIST_TYPE_LABEL
from app.services import lists as list_service

router = APIRouter(prefix="/lists", tags=["名单库"])


@router.get("", summary="名单查询")
async def query(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.LIST_READ))],
    listType: str | None = None, entityType: str | None = None, keyword: str | None = None,
    enabled: bool | None = None, page: int = 1, pageSize: int = 20,
) -> dict:
    result = await list_service.query_entries(
        db, list_type=listType, entity_type=entityType, keyword=keyword, enabled=enabled,
        page=page, page_size=pageSize,
    )
    result["enums"] = {"listType": LIST_TYPE_LABEL, "entityType": ENTITY_TYPE_LABEL}
    return result


@router.post("", summary="新增名单条目")
async def create(
    payload: dict[str, Any], db: DbSession, user: Annotated[AppUser, Depends(require(Perm.LIST_WRITE))]
) -> dict:
    return await list_service.create_entry(db, data=payload, user=user)


@router.put("/{entry_id}", summary="编辑名单条目")
async def update(
    entry_id: int, payload: dict[str, Any], db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.LIST_WRITE))],
) -> dict:
    return await list_service.update_entry(db, entry_id=entry_id, data=payload, user=user)


@router.delete("/{entry_id}", summary="移除名单条目")
async def delete(
    entry_id: int, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.LIST_WRITE))],
    reason: str = "人工移除",
) -> dict:
    await list_service.delete_entry(db, entry_id=entry_id, user=user, reason=reason)
    return {"ok": True}


@router.post("/import", summary="批量导入（dryRun=true 时仅预检查）")
async def import_entries(
    request: Request,
    db: DbSession,
    user: Annotated[AppUser, Depends(require(Perm.LIST_WRITE))],
    listType: str | None = Form(None),
    entityType: str | None = Form(None),
    dryRun: bool | None = Form(None),
    content: str | None = Form(None),
    file: UploadFile | None = File(None),
) -> dict:
    """同时接受 multipart/form-data（文件上传）与 application/json，便于脚本与前端调用。"""
    text_content = content
    if (request.headers.get("content-type") or "").startswith("application/json"):
        body = await request.json()
        listType = body.get("listType") or listType
        entityType = body.get("entityType") or entityType
        dryRun = bool(body.get("dryRun")) if body.get("dryRun") is not None else bool(dryRun)
        text_content = body.get("content") or text_content
    if file is not None:
        raw = await file.read()
        text_content = raw.decode("utf-8-sig", errors="replace")
    if not listType or not entityType:
        raise ValidationFailure("必须指定 listType 与 entityType")
    if not text_content:
        raise ValidationFailure("请提供 CSV 内容（content 字段或上传 file）")
    return await list_service.import_entries(
        db, content=text_content, list_type=listType, entity_type=entityType,
        user=user, dry_run=bool(dryRun),
    )


@router.get("/import/template", summary="下载导入模板")
async def import_template() -> dict:
    return {
        "filename": "risk_list_import_template.csv",
        "content": "entityValue,entityType,listType,reason,effectiveTo\n13800000000,phone,black,恶意退款,2026-12-31T23:59:59+08:00\n",
        "columns": [
            {"name": "entityValue", "required": True, "desc": "实体取值（用户编号/手机号/IP/设备号/地址）"},
            {"name": "entityType", "required": False, "desc": "可省略，以导入时选择的实体类型为准"},
            {"name": "listType", "required": False, "desc": "可省略，以导入时选择的名单类型为准"},
            {"name": "reason", "required": False, "desc": "加入原因，将写入审计"},
            {"name": "effectiveTo", "required": False, "desc": "失效时间（ISO8601，可留空表示长期有效）"},
        ],
    }
