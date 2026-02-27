"""领域枚举：事件类型、决策动作、风险等级、案件状态、名单类型等。"""
from __future__ import annotations

from enum import StrEnum


class EventType(StrEnum):
    LOGIN = "login"
    COUPON_RECEIVE = "coupon_receive"
    ORDER_CREATE = "order_create"
    ORDER_PAY = "order_pay"
    AFTER_SALE_APPLY = "after_sale_apply"


EVENT_TYPE_LABEL = {
    EventType.LOGIN: "用户登录",
    EventType.COUPON_RECEIVE: "营销领券",
    EventType.ORDER_CREATE: "订单创建",
    EventType.ORDER_PAY: "在线支付",
    EventType.AFTER_SALE_APPLY: "售后退款申请",
}


class Decision(StrEnum):
    PASS = "Pass"
    CHALLENGE = "Challenge"
    REVIEW = "Review"
    REJECT = "Reject"


DECISION_LABEL = {
    Decision.PASS: "放行",
    Decision.CHALLENGE: "二次验证",
    Decision.REVIEW: "转人工审核",
    Decision.REJECT: "拦截",
}


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


RISK_LEVEL_LABEL = {RiskLevel.LOW: "低风险", RiskLevel.MEDIUM: "中风险", RiskLevel.HIGH: "高风险"}


class CaseStatus(StrEnum):
    PENDING = "pending"        # 待审
    REVIEWING = "reviewing"    # 审核中（已领取）
    DISPOSED = "disposed"      # 已处置
    ARCHIVED = "archived"      # 已归档


CASE_STATUS_LABEL = {
    CaseStatus.PENDING: "待审核",
    CaseStatus.REVIEWING: "审核中",
    CaseStatus.DISPOSED: "已处置",
    CaseStatus.ARCHIVED: "已归档",
}


class CaseConclusion(StrEnum):
    CONFIRMED_FRAUD = "confirmed_fraud"      # 确认违规
    FALSE_POSITIVE = "false_positive"        # 误报放行
    INSUFFICIENT_EVIDENCE = "insufficient"   # 证据不足，观察
    NEED_MORE_INFO = "need_more_info"        # 补充材料


CASE_CONCLUSION_LABEL = {
    CaseConclusion.CONFIRMED_FRAUD: "确认违规",
    CaseConclusion.FALSE_POSITIVE: "误判，予以放行",
    CaseConclusion.INSUFFICIENT_EVIDENCE: "证据不足，转观察",
    CaseConclusion.NEED_MORE_INFO: "需补充材料",
}


class ListType(StrEnum):
    BLACK = "black"
    WHITE = "white"
    GRAY = "gray"


LIST_TYPE_LABEL = {ListType.BLACK: "黑名单", ListType.WHITE: "白名单", ListType.GRAY: "灰名单"}


class EntityType(StrEnum):
    USER = "user"
    PHONE = "phone"
    IP = "ip"
    DEVICE = "device"
    ADDRESS = "address"


ENTITY_TYPE_LABEL = {
    EntityType.USER: "用户",
    EntityType.PHONE: "手机号",
    EntityType.IP: "IP 地址",
    EntityType.DEVICE: "设备",
    EntityType.ADDRESS: "收货地址",
}


class ChallengeStatus(StrEnum):
    PENDING = "pending"        # 待验证
    VERIFIED = "verified"      # 验证通过
    FAILED = "failed"          # 验证失败
    EXPIRED = "expired"        # 超时
    CANCELLED = "cancelled"    # 取消


class ChallengeMethod(StrEnum):
    EMAIL_OTP = "email_otp"


class StrategyStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class ModelStatus(StrEnum):
    TRAINING = "training"
    READY = "ready"
    PUBLISHED = "published"
    ARCHIVED = "archived"
    FAILED = "failed"


class DisposalActionType(StrEnum):
    PASS_ACTION = "pass_action"                    # 放行本次业务动作
    REJECT_ACTION = "reject_action"                # 拒绝本次业务动作
    CANCEL_ORDER = "cancel_order"                  # 取消未支付订单
    REJECT_REFUND = "reject_refund"                # 驳回退款申请
    APPROVE_REFUND = "approve_refund"              # 通过退款申请
    BLACKLIST_USER = "blacklist_user"              # 拉黑账号
    BAN_DEVICE = "ban_device"                      # 封禁设备
    BLACKLIST_IP = "blacklist_ip"
    BLACKLIST_ADDRESS = "blacklist_address"
    BLACKLIST_PHONE = "blacklist_phone"
    REVOKE_COUPON = "revoke_coupon"                # 追回已发优惠券
    FREEZE_ACCOUNT = "freeze_account"              # 冻结登录


DISPOSAL_ACTION_LABEL = {
    DisposalActionType.PASS_ACTION: "放行本次业务动作",
    DisposalActionType.REJECT_ACTION: "拒绝本次业务动作",
    DisposalActionType.CANCEL_ORDER: "取消未支付订单",
    DisposalActionType.REJECT_REFUND: "驳回退款申请",
    DisposalActionType.APPROVE_REFUND: "通过退款申请",
    DisposalActionType.BLACKLIST_USER: "拉黑账号",
    DisposalActionType.BAN_DEVICE: "封禁设备",
    DisposalActionType.BLACKLIST_IP: "拉黑 IP",
    DisposalActionType.BLACKLIST_ADDRESS: "拉黑地址",
    DisposalActionType.BLACKLIST_PHONE: "拉黑手机号",
    DisposalActionType.REVOKE_COUPON: "追回优惠券",
    DisposalActionType.FREEZE_ACCOUNT: "冻结登录",
}


class ActionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"     # 不适用（例如对已支付订单执行取消）


class BusinessOrderStatus(StrEnum):
    CREATED = "created"
    PAYING = "paying"
    PAID = "paid"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    CLOSED = "closed"


class RefundStatus(StrEnum):
    APPLIED = "applied"
    UNDER_REVIEW = "under_review"
    REJECTED = "rejected"
    APPROVED = "approved"
    REFUNDED = "refunded"


class CouponGrantStatus(StrEnum):
    PENDING = "pending"
    GRANTED = "granted"
    REJECTED = "rejected"
    REVOKED = "revoked"


class LoginAuthStatus(StrEnum):
    PENDING = "pending"
    AUTHORIZED = "authorized"
    DENIED = "denied"
    FROZEN = "frozen"


class ScoreSource(StrEnum):
    WHITELIST = "whitelist"
    BLACKLIST = "blacklist"
    RULE_AND_MODEL = "rule_and_model"
    RULE_ONLY = "rule_only"
    MODEL_ONLY = "model_only"
    DEFAULT = "default"
