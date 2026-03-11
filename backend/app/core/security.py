"""认证与授权：JWT 访问令牌、口令哈希、一次性验证码哈希、服务身份、角色权限矩阵。

关于哈希算法的选择（重要）：
- **账号口令**使用 bcrypt（自适应成本，抗离线爆破），仅用于登录/改密这类低频路径。
- **一次性验证码（OTP）**使用 HMAC-SHA256，而不是 bcrypt。原因有二：
  1. 正确性：6 位数字验证码的取值空间只有 10^6，bcrypt 对这样的小空间并不能阻止离线爆破，
     真正的防线是「短有效期 + 尝试次数限制 + 与挑战绑定」；用服务端密钥做 HMAC 已经足够，
     且不会因为成本因子把在线验证拖慢。
  2. 性能：bcrypt 的 C 实现**持有 GIL**，把它丢进线程池仍然会阻塞事件循环。
     实测 55ms/次会把决策接口的吞吐钉死在 ~18 req/s。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import settings
from app.core.errors import AuthError, PermissionDenied
from app.core.timeutil import utcnow

ALGORITHM = "HS256"


# ---------------------------------------------------------------- 口令与一次性凭据
def _bcrypt_hash(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def _bcrypt_check(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def hash_password(plain: str) -> str:
    """账号口令哈希（bcrypt，强制最小长度）。"""
    if len(plain) < 8:
        raise ValueError("口令长度至少 8 位")
    return _bcrypt_hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return _bcrypt_check(plain, hashed)


def _otp_key() -> bytes:
    return f"risk-otp::{settings.app_secret_key}".encode("utf-8")


def hash_secret(plain: str) -> str:
    """一次性验证码哈希（HMAC-SHA256，常数时间比较）。

    不存明文，也不使用 bcrypt：见模块文档中对正确性与性能的说明。
    """
    return hmac.new(_otp_key(), plain.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_secret(plain: str, hashed: str) -> bool:
    if not plain or not hashed:
        return False
    return hmac.compare_digest(hash_secret(plain), hashed)


# ---------------------------------------------------------------- 异步包装
# bcrypt 的 C 实现持有 GIL，放进线程池仍然会阻塞事件循环（实测 55ms/次，
# 会把并发吞吐钉死在 ~18 req/s）。这里仍然用线程池，是为了让「等待」可被调度，
# 但要清楚它的真实代价；口令校验只出现在登录这类低频路径上，可接受。
async def hash_password_async(plain: str) -> str:
    import asyncio

    return await asyncio.to_thread(hash_password, plain)


async def verify_password_async(plain: str, hashed: str) -> bool:
    import asyncio

    return await asyncio.to_thread(verify_password, plain, hashed)


async def hash_secret_async(plain: str) -> str:
    """HMAC 计算是微秒级的，直接在事件循环里执行即可，无需线程池。"""
    return hash_secret(plain)


async def verify_secret_async(plain: str, hashed: str) -> bool:
    return verify_secret(plain, hashed)


# ---------------------------------------------------------------- 令牌
def create_access_token(
    *, subject: str, role: str, display_name: str, extra: dict[str, Any] | None = None
) -> tuple[str, int]:
    now = utcnow()
    expires = now + timedelta(minutes=settings.access_token_ttl_minutes)
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "name": display_name,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "jti": secrets.token_hex(8),
    }
    if extra:
        payload.update(extra)
    token = jwt.encode(payload, settings.app_secret_key, algorithm=ALGORITHM)
    return token, int(expires.timestamp())


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.app_secret_key, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("访问令牌已过期，请重新登录") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("访问令牌无效") from exc


def verify_service_token(token: str) -> bool:
    return hmac.compare_digest(token or "", settings.seed_business_token)


# ---------------------------------------------------------------- 角色与权限
class Role:
    REVIEWER = "reviewer"
    STRATEGIST = "strategist"
    ADMIN = "admin"
    BUSINESS = "business"


ROLE_LABEL = {
    Role.REVIEWER: "风控审核员",
    Role.STRATEGIST: "风控策略师",
    Role.ADMIN: "系统管理员",
    Role.BUSINESS: "模拟电商调用方",
}


class Perm:
    """权限点。前端隐藏按钮不构成授权，服务端必须逐接口校验。"""

    EVENT_SUBMIT = "event:submit"
    CASE_READ = "case:read"
    CASE_CLAIM = "case:claim"
    CASE_DISPOSE = "case:dispose"
    CASE_ARCHIVE = "case:archive"
    RULE_READ = "rule:read"
    RULE_WRITE = "rule:write"
    RULE_PUBLISH = "rule:publish"
    LIST_READ = "list:read"
    LIST_WRITE = "list:write"
    MODEL_READ = "model:read"
    MODEL_WRITE = "model:write"
    MODEL_PUBLISH = "model:publish"
    SIMULATE = "simulate:run"
    BACKTEST = "backtest:run"
    METRIC_READ = "metric:read"
    GRAPH_READ = "graph:read"
    AUDIT_READ = "audit:read"
    ADMIN_CONFIG = "admin:config"
    ADMIN_USER = "admin:user"
    BUSINESS_READ = "business:read"
    BUSINESS_RESET = "business:reset"
    LLM_USE = "llm:use"


ROLE_PERMISSIONS: dict[str, set[str]] = {
    Role.REVIEWER: {
        Perm.EVENT_SUBMIT, Perm.CASE_READ, Perm.CASE_CLAIM, Perm.CASE_DISPOSE, Perm.CASE_ARCHIVE,
        Perm.RULE_READ, Perm.LIST_READ, Perm.METRIC_READ, Perm.GRAPH_READ, Perm.SIMULATE,
        Perm.MODEL_READ, Perm.BUSINESS_READ, Perm.LLM_USE,
    },
    Role.STRATEGIST: {
        Perm.EVENT_SUBMIT, Perm.CASE_READ, Perm.RULE_READ, Perm.RULE_WRITE, Perm.RULE_PUBLISH,
        Perm.LIST_READ, Perm.LIST_WRITE, Perm.MODEL_READ, Perm.MODEL_WRITE, Perm.MODEL_PUBLISH,
        Perm.SIMULATE, Perm.BACKTEST, Perm.METRIC_READ, Perm.GRAPH_READ, Perm.BUSINESS_READ,
        Perm.LLM_USE,
    },
    Role.ADMIN: {
        # 管理员默认不具备业务处置权：不越过业务权限边界
        Perm.EVENT_SUBMIT, Perm.CASE_READ, Perm.RULE_READ, Perm.LIST_READ, Perm.MODEL_READ,
        Perm.METRIC_READ, Perm.GRAPH_READ, Perm.AUDIT_READ, Perm.ADMIN_CONFIG, Perm.ADMIN_USER,
        Perm.BUSINESS_READ, Perm.BUSINESS_RESET, Perm.SIMULATE,
    },
    Role.BUSINESS: {Perm.EVENT_SUBMIT, Perm.BUSINESS_READ},
}


def has_permission(role: str, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get(role, set())


def require_permission(role: str, permission: str) -> None:
    if not has_permission(role, permission):
        raise PermissionDenied(
            f"角色「{ROLE_LABEL.get(role, role)}」无权执行该操作（需要权限点 {permission}）"
        )
