"""FastAPI 依赖：身份解析、权限校验、追踪 ID。"""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.errors import AuthError, PermissionDenied
from app.core.logging import set_trace_id
from app.core.security import decode_access_token, require_permission, verify_service_token
from app.db.models import AppUser

DbSession = Annotated[AsyncSession, Depends(get_db)]


async def trace_middleware_trace(request: Request) -> str:
    return request.headers.get("x-trace-id") or f"tr_{uuid.uuid4().hex[:16]}"


async def current_user(
    db: DbSession,
    authorization: Annotated[str | None, Header()] = None,
) -> AppUser:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("缺少 Bearer 访问令牌")
    token = authorization.split(" ", 1)[1].strip()
    claims = decode_access_token(token)
    username = claims.get("sub")
    user = (await db.execute(select(AppUser).where(AppUser.username == username))).scalar_one_or_none()
    if user is None or not user.is_active:
        raise AuthError("账号不存在或已停用")
    set_trace_id(claims.get("jti"))
    return user


CurrentUser = Annotated[AppUser, Depends(current_user)]


def require(permission: str):
    """权限依赖工厂。服务端逐接口校验，前端隐藏按钮不构成授权。"""

    async def _checker(user: CurrentUser) -> AppUser:
        require_permission(user.role, permission)
        return user

    return _checker


async def business_caller(
    x_service_token: Annotated[str | None, Header()] = None,
    x_caller: Annotated[str | None, Header()] = None,
) -> str:
    """模拟电商调用方身份（服务令牌）。不能直接写风控案件与审计。"""
    if not x_service_token or not verify_service_token(x_service_token):
        raise PermissionDenied("服务身份校验失败：缺少或错误的 X-Service-Token")
    return x_caller or "business-service"


BusinessCaller = Annotated[str, Depends(business_caller)]


def pagination(page: int = 1, page_size: int = 20) -> dict[str, int]:
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    return {"page": page, "page_size": page_size}


Pagination = Annotated[dict, Depends(pagination)]
