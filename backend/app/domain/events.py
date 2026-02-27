"""五类风控事件的接入契约与严格校验。

校验失败必须返回可定位的字段级错误，禁止吞错后返回 Pass（PRD FR-01）。
金额使用 Decimal 精确表示并强制携带币种；时间必须带时区。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.errors import UnsupportedEventType, ValidationFailure
from app.core.timeutil import to_utc, utcnow
from app.domain.enums import EventType

CURRENCY_PATTERN = r"^[A-Z]{3}$"
# 允许的最大事件时间偏移：过旧事件按迟到处理，未来事件直接拒绝
MAX_FUTURE_SKEW = timedelta(minutes=5)
MAX_PAST_SKEW = timedelta(days=90)


class Money(BaseModel):
    """精确金额。value 以字符串或数字传入，统一量化为 2 位小数。"""

    model_config = ConfigDict(extra="forbid")

    value: Decimal
    currency: Annotated[str, Field(pattern=CURRENCY_PATTERN)]

    @field_validator("value", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        if isinstance(v, float):
            raise ValueError("金额禁止使用浮点数，请使用字符串或整数分表示")
        if isinstance(v, str):
            v = v.strip().replace(",", "")
        try:
            return Decimal(str(v))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"非法金额: {v!r}") from exc

    @field_validator("value")
    @classmethod
    def _check(cls, v: Decimal) -> Decimal:
        if v.is_nan() or v.is_infinite():
            raise ValueError("金额必须为有限数值")
        if v < 0:
            raise ValueError("金额不能为负数")
        if v > Decimal("99999999.99"):
            raise ValueError("金额超出可接受上限")
        return v.quantize(Decimal("0.01"))


class DeviceEnv(BaseModel):
    """设备环境指纹。用于环境异常特征计算。"""

    model_config = ConfigDict(extra="allow")

    emulator: bool = False
    root: bool = False
    hook: bool = False
    vpn: bool = False
    os: str | None = None
    model: str | None = None
    app_version: str | None = None


class EventBase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)

    event_id: str = Field(alias="eventId", min_length=6, max_length=64)
    event_type: EventType = Field(alias="eventType")
    user_id: str = Field(alias="userId", min_length=1, max_length=64)
    business_action_id: str | None = Field(default=None, alias="businessActionId", max_length=64)
    event_time: datetime = Field(alias="eventTime")
    device_id: str | None = Field(default=None, alias="deviceId", max_length=64)
    ip: str | None = Field(default=None, max_length=64)
    trace_id: str | None = Field(default=None, alias="traceId", max_length=64)
    environment: str = Field(default="prod-demo", max_length=32)
    protocol_version: str = Field(default="1.0", alias="protocolVersion", max_length=16)
    device_env: DeviceEnv = Field(default_factory=DeviceEnv, alias="deviceEnv")

    @field_validator("event_time")
    @classmethod
    def _check_time(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("eventTime 必须携带时区信息（例如 2026-09-28T10:00:00+08:00）")
        v = to_utc(v)
        now = utcnow()
        if v > now + MAX_FUTURE_SKEW:
            raise ValueError(f"eventTime 位于未来（超过 {MAX_FUTURE_SKEW} 容差），拒绝处理")
        if v < now - MAX_PAST_SKEW:
            raise ValueError(f"eventTime 过于陈旧（超过 {MAX_PAST_SKEW.days} 天），拒绝处理")
        return v

    @field_validator("ip")
    @classmethod
    def _check_ip(cls, v: str | None) -> str | None:
        if v is None:
            return None
        import ipaddress

        try:
            ipaddress.ip_address(v)
        except ValueError as exc:
            raise ValueError(f"非法 IP 地址: {v!r}") from exc
        return v


class LoginEvent(EventBase):
    event_type: Literal[EventType.LOGIN] = Field(alias="eventType")
    login_result: Literal["success", "fail"] = Field(default="success", alias="loginResult")
    auth_method: Literal["password", "sms", "wechat", "face"] = Field(
        default="password", alias="authMethod"
    )
    fail_reason: str | None = Field(default=None, alias="failReason", max_length=64)


class CouponReceiveEvent(EventBase):
    event_type: Literal[EventType.COUPON_RECEIVE] = Field(alias="eventType")
    coupon_id: str = Field(alias="couponId", min_length=4, max_length=64)
    template_code: str = Field(alias="templateCode", min_length=1, max_length=64)
    channel: str = Field(default="app", max_length=32)
    face_value: Money | None = Field(default=None, alias="faceValue")


class OrderCreateEvent(EventBase):
    event_type: Literal[EventType.ORDER_CREATE] = Field(alias="eventType")
    order_id: str = Field(alias="orderId", min_length=4, max_length=64)
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(default=1, ge=1, le=999)
    amount: Money
    receiver_phone: str | None = Field(default=None, alias="receiverPhone", max_length=32)
    receiver_address: str | None = Field(default=None, alias="receiverAddress", max_length=256)

    @field_validator("receiver_phone")
    @classmethod
    def _check_phone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) < 7 or len(digits) > 15:
            raise ValueError(f"非法收货手机号: {v!r}")
        return v


class OrderPayEvent(EventBase):
    event_type: Literal[EventType.ORDER_PAY] = Field(alias="eventType")
    order_id: str = Field(alias="orderId", min_length=4, max_length=64)
    payment_id: str = Field(alias="paymentId", min_length=4, max_length=64)
    amount: Money
    channel: Literal["wallet", "card", "cod", "third_party"] = "wallet"


class AfterSaleApplyEvent(EventBase):
    event_type: Literal[EventType.AFTER_SALE_APPLY] = Field(alias="eventType")
    refund_id: str = Field(alias="refundId", min_length=4, max_length=64)
    order_id: str = Field(alias="orderId", min_length=4, max_length=64)
    refund_amount: Money = Field(alias="refundAmount")
    reason_code: Literal[
        "not_received", "damaged", "wrong_item", "quality", "no_longer_needed", "other"
    ] = Field(alias="reasonCode")
    receiver_phone: str | None = Field(default=None, alias="receiverPhone", max_length=32)
    receiver_address: str | None = Field(default=None, alias="receiverAddress", max_length=256)


EVENT_MODEL_BY_TYPE: dict[str, type[EventBase]] = {
    EventType.LOGIN: LoginEvent,
    EventType.COUPON_RECEIVE: CouponReceiveEvent,
    EventType.ORDER_CREATE: OrderCreateEvent,
    EventType.ORDER_PAY: OrderPayEvent,
    EventType.AFTER_SALE_APPLY: AfterSaleApplyEvent,
}

SUPPORTED_EVENT_TYPES = list(EVENT_MODEL_BY_TYPE.keys())


def parse_event(raw: dict[str, Any]) -> EventBase:
    """按 eventType 分派到具体模型，聚合全部字段错误后一次性抛出。"""
    event_type = raw.get("eventType") or raw.get("event_type")
    if not event_type:
        raise ValidationFailure("缺少必填字段 eventType", detail=[{"field": "eventType", "msg": "required"}])
    if event_type not in EVENT_MODEL_BY_TYPE:
        raise UnsupportedEventType(
            f"不支持的事件类型 {event_type!r}，支持的类型：{SUPPORTED_EVENT_TYPES}",
            detail=[{"field": "eventType", "msg": "unsupported", "value": event_type}],
        )
    model = EVENT_MODEL_BY_TYPE[event_type]
    try:
        return model.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        errors = getattr(exc, "errors", None)
        if callable(errors):
            detail = [
                {
                    "field": ".".join(str(p) for p in e.get("loc", ())),
                    "msg": e.get("msg"),
                    "type": e.get("type"),
                }
                for e in errors()
            ]
            raise ValidationFailure(
                f"事件字段校验失败，共 {len(detail)} 处错误", detail=detail
            ) from exc
        raise


def event_entity_keys(ev: EventBase) -> dict[str, str | None]:
    """抽取用于特征计算与图谱的实体键。"""
    payload = ev.model_dump(by_alias=False)
    phone = payload.get("receiver_phone")
    address = payload.get("receiver_address")
    return {
        "user": ev.user_id,
        "device": ev.device_id,
        "ip": ev.ip,
        "phone": phone,
        "address": address,
    }


def business_document_id(ev: EventBase) -> str | None:
    """事件对应的业务单据号（用于窗口内去重）。"""
    p = ev.model_dump(by_alias=False)
    for key in ("coupon_id", "order_id", "payment_id", "refund_id"):
        if p.get(key):
            return str(p[key])
    return None
