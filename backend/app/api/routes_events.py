"""事件网关：接收业务端风控请求，校验并分发到决策流水线。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Depends

from app.api.deps import BusinessCaller, CurrentUser, DbSession, require
from app.core.errors import ValidationFailure
from app.core.logging import get_trace_id
from app.core.security import Perm
from app.domain.events import SUPPORTED_EVENT_TYPES, parse_event
from app.engine.pipeline import DecisionPipeline
from app.services import business as business_service
from app.services import cases as case_service
from app.domain.enums import Decision, EventType

router = APIRouter(prefix="/events", tags=["事件网关"])
_pipeline = DecisionPipeline()


@router.post("/decision", summary="提交风控事件并同步获取决策结果")
async def submit_event(
    payload: dict[str, Any],
    db: DbSession,
    request: Request,
    caller: BusinessCaller,
    idempotency_key: Annotated[str | None, Header(alias="X-Idempotency-Key")] = None,
) -> dict:
    event = parse_event(payload)
    environment = request.headers.get("x-environment") or event.environment
    outcome = await _pipeline.decide(
        db, event=event, caller=caller, idempotency_key=idempotency_key, environment=environment
    )
    return outcome.payload


@router.post("/decision/internal", summary="由已登录用户提交事件（演示与仿真）")
async def submit_event_internal(
    payload: dict[str, Any],
    db: DbSession,
    request: Request,
    user: CurrentUser,
    idempotency_key: Annotated[str | None, Header(alias="X-Idempotency-Key")] = None,
) -> dict:
    event = parse_event(payload)
    environment = request.headers.get("x-environment") or event.environment
    outcome = await _pipeline.decide(
        db, event=event, caller=f"user:{user.username}", idempotency_key=idempotency_key,
        environment=environment,
    )
    return outcome.payload


@router.get("/types", summary="支持的事件类型与字段说明")
async def event_types() -> dict:
    return {
        "eventTypes": SUPPORTED_EVENT_TYPES,
        "commonFields": [
            {"name": "eventId", "required": True, "type": "string", "desc": "事件唯一编号，与调用方组成幂等键"},
            {"name": "eventType", "required": True, "type": "enum", "desc": f"{SUPPORTED_EVENT_TYPES} 之一"},
            {"name": "userId", "required": True, "type": "string"},
            {"name": "businessActionId", "required": False, "type": "string", "desc": "业务动作编号"},
            {"name": "eventTime", "required": True, "type": "string(ISO8601+时区)", "desc": "必须带时区"},
            {"name": "deviceId", "required": False, "type": "string"},
            {"name": "ip", "required": False, "type": "string", "desc": "合法 IPv4/IPv6"},
            {"name": "traceId", "required": False, "type": "string"},
            {"name": "environment", "required": False, "type": "string"},
            {"name": "protocolVersion", "required": False, "type": "string"},
            {"name": "deviceEnv", "required": False, "type": "object", "desc": "emulator/root/hook/vpn/os/model/appVersion"},
        ],
        "typeSpecificFields": {
            "login": ["loginResult(success|fail)", "authMethod", "failReason"],
            "coupon_receive": ["couponId", "templateCode", "channel", "faceValue{value,currency}"],
            "order_create": ["orderId", "sku", "quantity", "amount{value,currency}", "receiverPhone", "receiverAddress"],
            "order_pay": ["orderId", "paymentId", "amount{value,currency}", "channel"],
            "after_sale_apply": ["refundId", "orderId", "refundAmount{value,currency}", "reasonCode", "receiverPhone", "receiverAddress"],
        },
        "idempotency": "以 X-Idempotency-Key（缺省为 eventId）为幂等键；同键同载荷返回原结果，同键不同载荷返回 409。",
    }


@router.get("/{event_id}", summary="按事件编号查询决策与业务状态")
async def get_event(
    event_id: str, db: DbSession, _: Annotated[Any, Depends(require(Perm.CASE_READ))]
) -> dict:
    from sqlalchemy import text

    row = (
        await db.execute(
            text(
                "SELECT decision_id, event_type, decision, risk_level, final_score, case_id,"
                " challenge_id, decided_at, latency_ms FROM risk_decisions WHERE event_id = :eid"
            ),
            {"eid": event_id},
        )
    ).first()
    if row is None:
        raise ValidationFailure(f"未找到事件 {event_id} 的决策记录")
    business = await business_service.business_state(
        db, event_type=row[1], decision_id=row[0]
    )
    case_detail = None
    if row[5]:
        case_detail = {
            "caseNo": row[5],
            "status": (
                await db.execute(
                    text("SELECT status FROM risk_cases WHERE case_no = :c"), {"c": row[5]}
                )
            ).scalar_one_or_none(),
        }
    return {
        "eventId": event_id,
        "decisionId": row[0],
        "eventType": row[1],
        "decision": row[2],
        "riskLevel": row[3],
        "finalScore": float(row[4]),
        "case": case_detail,
        "challengeId": row[6],
        "decidedAt": row[7].isoformat(),
        "latencyMs": float(row[8]),
        "businessState": business,
    }
