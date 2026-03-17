"""认证与账号接口。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, require
from app.core.audit import write_audit
from app.core.errors import AuthError
from app.core.security import (
    Perm, ROLE_LABEL, ROLE_PERMISSIONS, create_access_token,
    hash_password_async, verify_password_async,
)
from app.core.timeutil import iso, utcnow
from app.db.models import AppUser

router = APIRouter(prefix="/auth", tags=["认证"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/login", summary="登录并签发访问令牌")
async def login(payload: LoginRequest, db: DbSession) -> dict:
    user = (
        await db.execute(select(AppUser).where(AppUser.username == payload.username))
    ).scalar_one_or_none()
    if user is None or not user.is_active or not await verify_password_async(payload.password, user.password_hash):
        # 统一错误信息，避免账号枚举
        raise AuthError("用户名或密码错误")
    user.last_login_at = utcnow()
    token, expires_at = create_access_token(
        subject=user.username, role=user.role, display_name=user.display_name
    )
    await write_audit(
        db, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="login", object_type="app_user", object_id=user.username,
        after={"lastLoginAt": iso(utcnow())},
    )
    return {
        "accessToken": token,
        "expiresAt": expires_at,
        "user": {
            "id": user.id,
            "username": user.username,
            "displayName": user.display_name,
            "role": user.role,
            "roleLabel": ROLE_LABEL.get(user.role, user.role),
            "permissions": sorted(ROLE_PERMISSIONS.get(user.role, set())),
        },
    }


@router.get("/me", summary="当前登录账号与权限点")
async def me(user: CurrentUser) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "displayName": user.display_name,
        "role": user.role,
        "roleLabel": ROLE_LABEL.get(user.role, user.role),
        "permissions": sorted(ROLE_PERMISSIONS.get(user.role, set())),
        "lastLoginAt": iso(user.last_login_at),
    }


@router.post("/change-password", summary="修改自己的登录口令")
async def change_password(payload: ChangePasswordRequest, db: DbSession, user: CurrentUser) -> dict:
    if not await verify_password_async(payload.old_password, user.password_hash):
        raise AuthError("原口令不正确")
    user.password_hash = await hash_password_async(payload.new_password)
    await write_audit(
        db, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="change_password", object_type="app_user", object_id=user.username,
        reason="用户自助修改口令",
    )
    return {"ok": True}


@router.get("/users", summary="账号列表（管理员）")
async def list_users(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.ADMIN_USER))]) -> dict:
    rows = (await db.execute(select(AppUser).order_by(AppUser.id))).scalars().all()
    return {
        "items": [
            {
                "id": u.id, "username": u.username, "displayName": u.display_name,
                "role": u.role, "roleLabel": ROLE_LABEL.get(u.role, u.role),
                "isActive": u.is_active, "lastLoginAt": iso(u.last_login_at),
            }
            for u in rows
        ]
    }
