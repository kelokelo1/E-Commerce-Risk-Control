"""模拟电商业务服务：真实持久化状态 + 可执行处置动作。

约束（PRD FR-02 / FR-10）：
- Challenge 与 Review 不得提前发券、扣款或完成退款；
- 已完成支付或已完成的退款不得伪装成「取消未支付订单」，返回 SKIPPED 并说明原因；
- 每个处置动作幂等，记录执行结果、重试轨迹与业务状态前后变化。
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.core.timeutil import utcnow
from app.db.models import (
    CouponGrant,
    CouponTemplate,
    LoginAuthorization,
    Order,
    Payment,
    Product,
    RefundApplication,
    RiskListEntry,
    UserProfile,
)
from app.domain.enums import (
    ActionStatus,
    BusinessOrderStatus,
    CouponGrantStatus,
    Decision,
    DisposalActionType,
    EventType,
    LoginAuthStatus,
    RefundStatus,
)
from app.engine.features import EventContext

logger = logging.getLogger("risk.business")


# ------------------------------------------------------------------ 业务动作映射
def default_business_action(event_type: str, decision: str) -> str:
    """五类事件 → 业务动作名。"""
    if event_type == EventType.LOGIN:
        return "登录授权" if decision == Decision.PASS else "拒绝登录"
    if event_type == EventType.COUPON_RECEIVE:
        return "发放优惠券" if decision == Decision.PASS else "拒绝发券"
    if event_type == EventType.ORDER_CREATE:
        return "创建订单" if decision == Decision.PASS else "拒绝下单"
    if event_type == EventType.ORDER_PAY:
        return "允许支付" if decision == Decision.PASS else "拒绝支付"
    if event_type == EventType.AFTER_SALE_APPLY:
        return "受理退款申请" if decision == Decision.PASS else "驳回退款申请"
    return "未定义业务动作"


def _pending_status(event_type: str) -> str:
    return {
        EventType.LOGIN: LoginAuthStatus.PENDING,
        EventType.COUPON_RECEIVE: CouponGrantStatus.PENDING,
        EventType.ORDER_CREATE: BusinessOrderStatus.CREATED,
        EventType.ORDER_PAY: "pending",
        EventType.AFTER_SALE_APPLY: RefundStatus.APPLIED,
    }.get(event_type, "pending")


async def apply_decision(
    session: AsyncSession,
    ctx: EventContext,
    payload: dict[str, Any],
    *,
    decision: str,
    decision_id: str,
) -> dict[str, Any]:
    """把决策落到业务状态上。

    Pass          → 执行业务动作（发券 / 下单 / 支付 / 授权 / 受理退款）
    Challenge     → 业务动作挂起，等待验证通过后由复核流程恢复
    Review/Reject → 业务动作不执行；Reject 直接把业务单据置为拒绝态
    """
    now = utcnow()
    event_type = ctx.event_type
    result: dict[str, Any] = {
        "applied": False,
        "action": default_business_action(event_type, decision),
        "status": ActionStatus.PENDING,
        "businessDocument": None,
        "detail": {},
    }

    if event_type == EventType.LOGIN:
        auth = LoginAuthorization(
            auth_id=ctx.doc_ids.get("auth_id") or f"auth_{ctx.event_id}",
            user_id=ctx.user_id,
            device_id=ctx.device_id,
            ip=ctx.ip,
            decision_id=decision_id,
            event_time=ctx.event_time,
            status={
                Decision.PASS: LoginAuthStatus.AUTHORIZED,
                Decision.REJECT: LoginAuthStatus.DENIED,
            }.get(decision, LoginAuthStatus.PENDING),
            authorized_at=now if decision == Decision.PASS else None,
        )
        session.add(auth)
        result["businessDocument"] = {"type": "login_authorization", "id": auth.auth_id}
        result["status"] = ActionStatus.SUCCESS if decision == Decision.PASS else (
            ActionStatus.SKIPPED if decision != Decision.REJECT else ActionStatus.SUCCESS
        )
        result["applied"] = decision in (Decision.PASS, Decision.REJECT)
        result["detail"] = {"loginStatus": str(auth.status)}

    elif event_type == EventType.COUPON_RECEIVE:
        grant = CouponGrant(
            coupon_id=payload["coupon_id"],
            user_id=ctx.user_id,
            template_code=payload["template_code"],
            device_id=ctx.device_id,
            ip=ctx.ip,
            decision_id=decision_id,
            status={
                Decision.PASS: CouponGrantStatus.GRANTED,
                Decision.REJECT: CouponGrantStatus.REJECTED,
            }.get(decision, CouponGrantStatus.PENDING),
            granted_at=now if decision == Decision.PASS else None,
            reason=None if decision == Decision.PASS else f"风控决策：{decision}",
        )
        session.add(grant)
        if decision == Decision.PASS:
            await session.execute(
                text(
                    "UPDATE coupon_templates SET issued_count = issued_count + 1 WHERE code = :code"
                ),
                {"code": payload["template_code"]},
            )
        result["businessDocument"] = {"type": "coupon_grant", "id": payload["coupon_id"]}
        result["status"] = ActionStatus.SUCCESS
        result["applied"] = decision in (Decision.PASS, Decision.REJECT)
        result["detail"] = {"couponStatus": str(grant.status)}

    elif event_type == EventType.ORDER_CREATE:
        # 业务单据号唯一：重复的 orderId 属于调用方错误，应返回可定位的冲突而不是 500
        dup_order = (
            await session.execute(
                select(Order.order_id).where(Order.order_id == payload["order_id"])
            )
        ).first()
        if dup_order is not None:
            raise Conflict(
                f"订单号已存在: {payload['order_id']}。业务重试请使用 X-Idempotency-Key 复用原结果，"
                "或用新的业务单据号提交新事件。"
            )
        tmpl = (
            await session.execute(select(Product).where(Product.sku == payload["sku"]))
        ).scalar_one_or_none()
        amount = Decimal(str(payload["amount"]["value"]))
        order = Order(
            order_id=payload["order_id"],
            user_id=ctx.user_id,
            sku=payload["sku"],
            quantity=int(payload.get("quantity", 1)),
            amount=amount,
            currency=payload["amount"]["currency"],
            receiver_phone=ctx.phone,
            receiver_address=ctx.address,
            device_id=ctx.device_id,
            ip=ctx.ip,
            decision_id=decision_id,
            status={
                Decision.PASS: BusinessOrderStatus.CREATED,
                Decision.REJECT: BusinessOrderStatus.REJECTED,
            }.get(decision, BusinessOrderStatus.CREATED),
            cancelled_at=now if decision == Decision.REJECT else None,
            created_event_time=ctx.event_time,
        )
        session.add(order)
        result["businessDocument"] = {"type": "order", "id": order.order_id}
        result["status"] = ActionStatus.SUCCESS
        result["applied"] = decision in (Decision.PASS, Decision.REJECT)
        result["detail"] = {
            "orderStatus": str(order.status),
            "amount": float(amount),
            "currency": order.currency,
            "highValue": bool(tmpl.high_value) if tmpl else None,
        }

    elif event_type == EventType.ORDER_PAY:
        order = (
            await session.execute(select(Order).where(Order.order_id == payload["order_id"]))
        ).scalar_one_or_none()
        if order is None:
            raise NotFound(f"支付事件引用的订单不存在: {payload['order_id']}")
        payment = Payment(
            payment_id=payload["payment_id"],
            order_id=payload["order_id"],
            user_id=ctx.user_id,
            amount=Decimal(str(payload["amount"]["value"])),
            currency=payload["amount"]["currency"],
            channel=payload.get("channel", "wallet"),
            decision_id=decision_id,
            status="paid" if decision == Decision.PASS else (
                "rejected" if decision == Decision.REJECT else "pending"
            ),
            paid_at=now if decision == Decision.PASS else None,
            event_time=ctx.event_time,
        )
        session.add(payment)
        if decision == Decision.PASS:
            order.status = BusinessOrderStatus.PAID
            order.paid_at = now
            # 支付事件本身不携带收货手机号（手机号在订单上），
            # 因此「同收货手机号近 30 天已支付订单数」必须在这里显式同步进窗口
            if order.receiver_phone:
                from app.engine.features import get_feature_engine

                await get_feature_engine().record_business_transition(
                    kind="order_paid", event_time=ctx.event_time,
                    order_id=order.order_id, phone=order.receiver_phone,
                )
        elif decision == Decision.REJECT:
            order.status = BusinessOrderStatus.PAYING
        result["businessDocument"] = {"type": "payment", "id": payment.payment_id}
        result["status"] = ActionStatus.SUCCESS
        result["applied"] = decision in (Decision.PASS, Decision.REJECT)
        result["detail"] = {
            "paymentStatus": payment.status,
            "orderStatus": str(order.status),
            "amount": float(payment.amount),
        }

    elif event_type == EventType.AFTER_SALE_APPLY:
        refund = RefundApplication(
            refund_id=payload["refund_id"],
            order_id=payload["order_id"],
            user_id=ctx.user_id,
            amount=Decimal(str(payload["refund_amount"]["value"])),
            currency=payload["refund_amount"]["currency"],
            reason_code=payload["reason_code"],
            status={
                Decision.PASS: RefundStatus.APPLIED,
                Decision.REVIEW: RefundStatus.UNDER_REVIEW,
                Decision.REJECT: RefundStatus.REJECTED,
            }.get(decision, RefundStatus.APPLIED),
            receiver_phone=ctx.phone,
            receiver_address=ctx.address,
            decision_id=decision_id,
            rejected_at=now if decision == Decision.REJECT else None,
            reject_reason=f"风控决策：{decision}" if decision == Decision.REJECT else None,
            event_time=ctx.event_time,
        )
        session.add(refund)
        result["businessDocument"] = {"type": "refund_application", "id": refund.refund_id}
        result["status"] = ActionStatus.SUCCESS
        result["applied"] = decision in (Decision.PASS, Decision.REVIEW, Decision.REJECT)
        result["detail"] = {
            "refundStatus": str(refund.status),
            "amount": float(refund.amount),
            "note": "退款申请已登记，资金动作需审核结论驱动" if decision != Decision.PASS else "已受理退款申请",
        }

    if decision in (Decision.CHALLENGE, Decision.REVIEW):
        result["status"] = ActionStatus.PENDING
        result["detail"]["note"] = (
            "业务动作已挂起，等待挑战验证" if decision == Decision.CHALLENGE else "业务动作已挂起，等待人工审核结论"
        )
    return result


# ------------------------------------------------------------------ 处置动作
async def _resolve_order(session: AsyncSession, order_id: str) -> Order:
    order = (await session.execute(select(Order).where(Order.order_id == order_id))).scalar_one_or_none()
    if order is None:
        raise NotFound(f"订单不存在: {order_id}")
    return order


async def execute_disposal(
    session: AsyncSession,
    *,
    action_type: str,
    case: Any,
    target_type: str | None,
    target_value: str | None,
    context: dict[str, Any],
    operator_name: str,
) -> dict[str, Any]:
    """执行单个处置动作，返回 {applied, status, detail, before, after}。"""
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    status = ActionStatus.SUCCESS
    applied = True

    if action_type == DisposalActionType.BLACKLIST_USER and target_value:
        before["listMembership"] = await _list_membership(session, "black", "user", target_value)
        await _upsert_list(session, "black", "user", target_value, f"案件 {case.case_no} 人工判定违规", operator_name)
        after["listMembership"] = "black"
        detail = {"entityType": "user", "entityValue": target_value, "listType": "black"}

    elif action_type == DisposalActionType.BLACKLIST_IP and target_value:
        await _upsert_list(session, "black", "ip", target_value, f"案件 {case.case_no} 人工判定违规", operator_name)
        detail = {"entityType": "ip", "entityValue": target_value, "listType": "black"}

    elif action_type == DisposalActionType.BLACKLIST_ADDRESS and target_value:
        await _upsert_list(session, "black", "address", target_value, f"案件 {case.case_no} 人工判定违规", operator_name)
        detail = {"entityType": "address", "entityValue": target_value, "listType": "black"}

    elif action_type == DisposalActionType.BLACKLIST_PHONE and target_value:
        await _upsert_list(session, "black", "phone", target_value, f"案件 {case.case_no} 人工判定违规", operator_name)
        detail = {"entityType": "phone", "entityValue": target_value, "listType": "black"}

    elif action_type == DisposalActionType.BAN_DEVICE and target_value:
        await _upsert_list(session, "black", "device", target_value, f"案件 {case.case_no} 封禁设备", operator_name)
        detail = {"entityType": "device", "entityValue": target_value, "listType": "black"}

    elif action_type == DisposalActionType.FREEZE_ACCOUNT:
        profile = (
            await session.execute(select(UserProfile).where(UserProfile.user_id == case.user_id))
        ).scalar_one_or_none()
        if profile is None:
            status, applied = ActionStatus.SKIPPED, False
            detail = {"reason": f"用户档案不存在: {case.user_id}"}
        else:
            before["accountStatus"] = profile.account_status
            profile.account_status = "frozen"
            after["accountStatus"] = "frozen"
            detail = {"userId": case.user_id}

    elif action_type == DisposalActionType.CANCEL_ORDER:
        order_id = context.get("order_id")
        if not order_id:
            status, applied = ActionStatus.SKIPPED, False
            detail = {"reason": "该案件未关联订单，取消订单动作不适用"}
        else:
            order = await _resolve_order(session, order_id)
            before["orderStatus"] = str(order.status)
            if order.status == BusinessOrderStatus.PAID:
                status, applied = ActionStatus.SKIPPED, False
                detail = {
                    "reason": "订单已完成支付，不能伪装成「取消未支付订单」；请走退款/撤销资金流程",
                    "orderStatus": str(order.status),
                }
            elif order.status in (BusinessOrderStatus.CANCELLED, BusinessOrderStatus.REJECTED):
                status, applied = ActionStatus.SUCCESS, False
                detail = {"reason": "订单已处于终态，本次为幂等空操作", "orderStatus": str(order.status)}
            else:
                order.status = BusinessOrderStatus.CANCELLED
                order.cancelled_at = utcnow()
                after["orderStatus"] = str(order.status)
                detail = {"orderId": order_id, "orderStatus": str(order.status)}

    elif action_type == DisposalActionType.REJECT_REFUND:
        refund_id = context.get("refund_id")
        if not refund_id:
            status, applied = ActionStatus.SKIPPED, False
            detail = {"reason": "该案件未关联退款申请，驳回退款动作不适用"}
        else:
            refund = (
                await session.execute(
                    select(RefundApplication).where(RefundApplication.refund_id == refund_id)
                )
            ).scalar_one_or_none()
            if refund is None:
                raise NotFound(f"退款申请不存在: {refund_id}")
            before["refundStatus"] = str(refund.status)
            if refund.status == RefundStatus.REFUNDED:
                status, applied = ActionStatus.SKIPPED, False
                detail = {"reason": "退款已实际完成，不能伪装成驳回；需走资金追回流程", "refundStatus": str(refund.status)}
            elif refund.status == RefundStatus.REJECTED:
                status, applied = ActionStatus.SUCCESS, False
                detail = {"reason": "退款申请已是驳回态，本次为幂等空操作", "refundStatus": str(refund.status)}
            else:
                refund.status = RefundStatus.REJECTED
                refund.rejected_at = utcnow()
                refund.reject_reason = context.get("reason") or f"案件 {case.case_no} 人工审核驳回"
                after["refundStatus"] = str(refund.status)
                detail = {"refundId": refund_id, "refundStatus": str(refund.status)}

    elif action_type == DisposalActionType.APPROVE_REFUND:
        refund_id = context.get("refund_id")
        if not refund_id:
            status, applied = ActionStatus.SKIPPED, False
            detail = {"reason": "该案件未关联退款申请，通过退款动作不适用"}
        else:
            refund = (
                await session.execute(
                    select(RefundApplication).where(RefundApplication.refund_id == refund_id)
                )
            ).scalar_one_or_none()
            if refund is None:
                raise NotFound(f"退款申请不存在: {refund_id}")
            before["refundStatus"] = str(refund.status)
            if refund.status in (RefundStatus.REFUNDED, RefundStatus.APPROVED):
                status, applied = ActionStatus.SUCCESS, False
                detail = {"reason": "退款已通过，本次为幂等空操作", "refundStatus": str(refund.status)}
            else:
                refund.status = RefundStatus.REFUNDED
                refund.refunded_at = utcnow()
                after["refundStatus"] = str(refund.status)
                detail = {"refundId": refund_id, "refundStatus": str(refund.status)}
                # 退款成功不对应五类风控事件，必须显式同步进滑动窗口
                from app.engine.features import get_feature_engine

                await get_feature_engine().record_business_transition(
                    kind="refund_settled", event_time=refund.refunded_at, refund_id=refund_id,
                    address=refund.receiver_address, phone=refund.receiver_phone,
                    amount=refund.amount,
                )

    elif action_type == DisposalActionType.REVOKE_COUPON:
        coupon_id = context.get("coupon_id")
        if not coupon_id:
            status, applied = ActionStatus.SKIPPED, False
            detail = {"reason": "该案件未关联优惠券，追回动作不适用"}
        else:
            grant = (
                await session.execute(select(CouponGrant).where(CouponGrant.coupon_id == coupon_id))
            ).scalar_one_or_none()
            if grant is None:
                raise NotFound(f"优惠券发放记录不存在: {coupon_id}")
            before["couponStatus"] = str(grant.status)
            if grant.status == CouponGrantStatus.GRANTED:
                grant.status = CouponGrantStatus.REVOKED
                grant.revoked_at = utcnow()
                after["couponStatus"] = str(grant.status)
                detail = {"couponId": coupon_id, "couponStatus": str(grant.status)}
            else:
                status, applied = ActionStatus.SUCCESS, False
                detail = {"reason": f"优惠券当前状态 {grant.status}，无需追回", "couponStatus": str(grant.status)}

    elif action_type in (DisposalActionType.PASS_ACTION, DisposalActionType.REJECT_ACTION):
        detail = await _apply_review_outcome(session, case, action_type, context)
        status = ActionStatus.SUCCESS if detail.get("applied", True) else ActionStatus.SKIPPED
        applied = bool(detail.get("applied", True))

    else:
        status, applied = ActionStatus.FAILED, False
        detail = {"reason": f"不支持的处置动作: {action_type}"}

    return {
        "applied": applied,
        "status": str(status),
        "detail": detail,
        "before": before,
        "after": after,
    }


async def _apply_review_outcome(
    session: AsyncSession, case: Any, action_type: str, context: dict[str, Any]
) -> dict[str, Any]:
    """人工结论对业务状态的恢复动作（Challenge 通过 / 误判放行 / 确认拦截）。"""
    event_type = case.event_type
    allow = action_type == DisposalActionType.PASS_ACTION
    now = utcnow()

    if event_type == EventType.LOGIN:
        row = (
            await session.execute(
                select(LoginAuthorization).where(LoginAuthorization.decision_id == case.decision_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return {"applied": False, "reason": "未找到对应登录授权记录"}
        row.status = LoginAuthStatus.AUTHORIZED if allow else LoginAuthStatus.DENIED
        row.authorized_at = now if allow else None
        return {"applied": True, "loginStatus": str(row.status), "authId": row.auth_id}

    if event_type == EventType.COUPON_RECEIVE:
        row = (
            await session.execute(select(CouponGrant).where(CouponGrant.decision_id == case.decision_id))
        ).scalar_one_or_none()
        if row is None:
            return {"applied": False, "reason": "未找到对应领券记录"}
        if allow and row.status == CouponGrantStatus.PENDING:
            row.status = CouponGrantStatus.GRANTED
            row.granted_at = now
            return {"applied": True, "couponStatus": str(row.status), "couponId": row.coupon_id}
        if not allow and row.status == CouponGrantStatus.PENDING:
            row.status = CouponGrantStatus.REJECTED
            return {"applied": True, "couponStatus": str(row.status), "couponId": row.coupon_id}
        return {"applied": False, "reason": f"优惠券已处于 {row.status}，无需变更"}

    if event_type == EventType.ORDER_CREATE:
        row = (
            await session.execute(select(Order).where(Order.decision_id == case.decision_id))
        ).scalar_one_or_none()
        if row is None:
            return {"applied": False, "reason": "未找到对应订单"}
        if allow and row.status == BusinessOrderStatus.REJECTED:
            row.status = BusinessOrderStatus.CREATED
            row.cancelled_at = None
            return {
                "applied": True,
                "orderStatus": str(row.status),
                "orderId": row.order_id,
                "note": "误判放行：订单已重新授权，业务方需重新发起后续动作",
            }
        if not allow and row.status == BusinessOrderStatus.CREATED:
            row.status = BusinessOrderStatus.CANCELLED
            row.cancelled_at = now
            return {"applied": True, "orderStatus": str(row.status), "orderId": row.order_id}
        return {"applied": False, "reason": f"订单已处于 {row.status}，无需变更"}

    if event_type == EventType.ORDER_PAY:
        row = (
            await session.execute(select(Payment).where(Payment.decision_id == case.decision_id))
        ).scalar_one_or_none()
        if row is None:
            return {"applied": False, "reason": "未找到对应支付记录"}
        if row.status == "paid":
            return {"applied": False, "reason": "支付已完成，不能自动撤销已发生的资金事实，请走退款流程"}
        row.status = "paid" if allow else "rejected"
        row.paid_at = now if allow else None
        if allow:
            order = (
                await session.execute(select(Order).where(Order.order_id == row.order_id))
            ).scalar_one_or_none()
            if order is not None:
                order.status = BusinessOrderStatus.PAID
                order.paid_at = now
        return {"applied": True, "paymentStatus": row.status, "paymentId": row.payment_id}

    if event_type == EventType.AFTER_SALE_APPLY:
        row = (
            await session.execute(
                select(RefundApplication).where(RefundApplication.decision_id == case.decision_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return {"applied": False, "reason": "未找到对应退款申请"}
        if row.status in (RefundStatus.REFUNDED, RefundStatus.REJECTED):
            return {"applied": False, "reason": f"退款申请已处于 {row.status}，无需变更"}
        if allow:
            row.status = RefundStatus.APPROVED
            return {"applied": True, "refundStatus": str(row.status), "refundId": row.refund_id,
                    "note": "已批准退款申请，资金动作由业务方后续完成"}
        row.status = RefundStatus.REJECTED
        row.rejected_at = now
        row.reject_reason = context.get("reason") or f"案件 {case.case_no} 人工审核驳回"
        return {"applied": True, "refundStatus": str(row.status), "refundId": row.refund_id}

    return {"applied": False, "reason": f"未知事件类型 {event_type}"}


async def _list_membership(session: AsyncSession, list_type: str, entity_type: str, value: str) -> str | None:
    row = (
        await session.execute(
            text(
                "SELECT list_type FROM risk_list_entries WHERE list_type=:lt AND entity_type=:et AND entity_value=:v"
            ),
            {"lt": list_type, "et": entity_type, "v": value},
        )
    ).first()
    return row[0] if row else None


async def _upsert_list(
    session: AsyncSession, list_type: str, entity_type: str, value: str, reason: str, operator: str
) -> None:
    stmt = pg_insert(RiskListEntry).values(
        list_type=list_type,
        entity_type=entity_type,
        entity_value=value,
        reason=reason,
        source="case_disposal",
        enabled=True,
        created_by=operator,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["list_type", "entity_type", "entity_value"],
        set_={"enabled": True, "reason": reason},
    )
    await session.execute(stmt)


async def business_state(session: AsyncSession, *, event_type: str, decision_id: str) -> dict[str, Any] | None:
    model = {
        EventType.LOGIN: (LoginAuthorization, LoginAuthorization.decision_id),
        EventType.COUPON_RECEIVE: (CouponGrant, CouponGrant.decision_id),
        EventType.ORDER_CREATE: (Order, Order.decision_id),
        EventType.ORDER_PAY: (Payment, Payment.decision_id),
        EventType.AFTER_SALE_APPLY: (RefundApplication, RefundApplication.decision_id),
    }.get(event_type)
    if model is None:
        return None
    entity, column = model
    row = (await session.execute(select(entity).where(column == decision_id))).scalar_one_or_none()
    if row is None:
        return None
    return _row_to_dict(row)


def _row_to_dict(row: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for col in row.__table__.columns:
        value = getattr(row, col.name)
        if isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, datetime):
            value = value.isoformat()
        out[col.name] = value
    return out
