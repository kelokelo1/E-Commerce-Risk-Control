"""模拟电商业务服务接口：可由业务方直接驱动，也可由演示脚本调用。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.api.deps import BusinessCaller, CurrentUser, DbSession, require
from app.core.security import Perm
from app.core.timeutil import iso
from app.db.models import AppUser

router = APIRouter(prefix="/business", tags=["模拟电商业务"])


@router.get("/state/{event_id}", summary="按事件编号查询业务状态变化")
async def state(
    event_id: str, db: DbSession, _: Annotated[object, Depends(require(Perm.BUSINESS_READ))]
) -> dict:
    from app.services import business as business_service

    row = (
        await db.execute(
            text(
                "SELECT decision_id, event_type, decision FROM risk_decisions WHERE event_id = :eid"
            ),
            {"eid": event_id},
        )
    ).first()
    if row is None:
        return {"eventId": event_id, "found": False, "note": "该事件尚无决策记录"}
    return {
        "eventId": event_id,
        "found": True,
        "decisionId": row[0],
        "eventType": row[1],
        "decision": row[2],
        "businessState": await business_service.business_state(
            db, event_type=row[1], decision_id=row[0]
        ),
    }


@router.get("/orders", summary="订单列表")
async def orders(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.BUSINESS_READ))],
    userId: str | None = None, status: str | None = None, limit: int = 50,
) -> dict:
    conds, params = [], {"limit": min(limit, 200)}
    if userId:
        conds.append("user_id = :uid"); params["uid"] = userId
    if status:
        conds.append("status = :st"); params["st"] = status
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = (
        await db.execute(
            text(
                f"""SELECT order_id, user_id, sku, quantity, amount, currency, status,
                           receiver_phone, receiver_address, created_event_time, paid_at,
                           cancelled_at, decision_id FROM orders {where}
                     ORDER BY id DESC LIMIT :limit"""
            ),
            params,
        )
    ).all()
    return {
        "items": [
            {
                "orderId": r[0], "userId": r[1], "sku": r[2], "quantity": r[3],
                "amount": float(r[4]), "currency": r[5], "status": r[6],
                "receiverPhone": r[7], "receiverAddress": r[8],
                "createdEventTime": iso(r[9]), "paidAt": iso(r[10]), "cancelledAt": iso(r[11]),
                "decisionId": r[12],
            }
            for r in rows
        ]
    }


@router.get("/refunds", summary="退款申请列表")
async def refunds(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.BUSINESS_READ))],
    userId: str | None = None, status: str | None = None, limit: int = 50,
) -> dict:
    conds, params = [], {"limit": min(limit, 200)}
    if userId:
        conds.append("user_id = :uid"); params["uid"] = userId
    if status:
        conds.append("status = :st"); params["st"] = status
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = (
        await db.execute(
            text(
                f"""SELECT refund_id, order_id, user_id, amount, currency, reason_code, status,
                           receiver_phone, receiver_address, refunded_at, rejected_at, decision_id
                      FROM refund_applications {where} ORDER BY id DESC LIMIT :limit"""
            ),
            params,
        )
    ).all()
    return {
        "items": [
            {
                "refundId": r[0], "orderId": r[1], "userId": r[2], "amount": float(r[3]),
                "currency": r[4], "reasonCode": r[5], "status": r[6], "receiverPhone": r[7],
                "receiverAddress": r[8], "refundedAt": iso(r[9]), "rejectedAt": iso(r[10]),
                "decisionId": r[11],
            }
            for r in rows
        ]
    }


@router.get("/coupons", summary="领券记录列表")
async def coupons(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.BUSINESS_READ))],
    userId: str | None = None, status: str | None = None, limit: int = 50,
) -> dict:
    conds, params = [], {"limit": min(limit, 200)}
    if userId:
        conds.append("user_id = :uid"); params["uid"] = userId
    if status:
        conds.append("status = :st"); params["st"] = status
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = (
        await db.execute(
            text(
                f"""SELECT coupon_id, user_id, template_code, status, granted_at, revoked_at,
                           device_id, ip, decision_id FROM coupon_grants {where}
                     ORDER BY id DESC LIMIT :limit"""
            ),
            params,
        )
    ).all()
    return {
        "items": [
            {
                "couponId": r[0], "userId": r[1], "templateCode": r[2], "status": r[3],
                "grantedAt": iso(r[4]), "revokedAt": iso(r[5]), "deviceId": r[6], "ip": r[7],
                "decisionId": r[8],
            }
            for r in rows
        ]
    }


@router.post("/users", summary="新增或更新模拟用户档案")
async def upsert_user(
    payload: dict[str, Any], db: DbSession,
    _: Annotated[AppUser, Depends(require(Perm.BUSINESS_READ))],
) -> dict:
    """维护用户基础资料（注册时间、注册 IP、注册设备、来源）。

    这是"同 IP 注册账号数""账号年龄"等特征的权威来源。
    PRD 明确要求通过资料接口维护，而不是为此新增第六类风控事件。
    """
    from datetime import datetime as _dt

    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.core.errors import ValidationFailure
    from app.db.models import UserProfile

    uid = (payload.get("userId") or "").strip()
    if not uid:
        raise ValidationFailure("userId 必填")
    registered_raw = payload.get("registeredAt")
    if registered_raw:
        try:
            registered_at = _dt.fromisoformat(str(registered_raw).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationFailure(f"registeredAt 不是合法的 ISO8601 时间: {registered_raw!r}") from exc
    else:
        registered_at = None

    values = {
        "user_id": uid,
        "nickname": payload.get("nickname") or uid,
        "phone": payload.get("phone"),
        "email": payload.get("email"),
        "registered_at": registered_at,
        "register_ip": payload.get("registerIp"),
        "register_device_id": payload.get("registerDeviceId"),
        "register_source": payload.get("registerSource") or "organic",
        "account_status": payload.get("accountStatus") or "active",
        "risk_tags": payload.get("riskTags") or [],
        "is_synthetic": True,
    }
    stmt = pg_insert(UserProfile).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id"],
        set_={k: v for k, v in values.items() if k != "user_id" and v is not None},
    )
    await db.execute(stmt)
    return {"ok": True, "userId": uid}


@router.get("/users", summary="模拟用户档案列表")
async def users(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.BUSINESS_READ))],
    keyword: str | None = None, limit: int = 50,
) -> dict:
    conds, params = [], {"limit": min(limit, 300)}
    if keyword:
        conds.append("(user_id ILIKE :kw OR nickname ILIKE :kw OR phone ILIKE :kw)")
        params["kw"] = f"%{keyword}%"
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = (
        await db.execute(
            text(
                f"""SELECT user_id, nickname, phone, registered_at, register_ip, register_source,
                           account_status, risk_tags FROM user_profiles {where}
                     ORDER BY id DESC LIMIT :limit"""
            ),
            params,
        )
    ).all()
    return {
        "items": [
            {"userId": r[0], "nickname": r[1], "phone": r[2], "registeredAt": iso(r[3]),
             "registerIp": r[4], "registerSource": r[5], "accountStatus": r[6], "riskTags": r[7]}
            for r in rows
        ]
    }
