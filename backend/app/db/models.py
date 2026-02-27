"""全部持久化模型定义。

设计要点：
- 业务状态与风控状态分表存放，处置成功与否可以独立核对（PRD FR-10）。
- 决策证据（特征快照/规则命中/模型输出/名单证据）以 JSONB 冻结，历史决策不因规则编辑而改变（FR-05）。
- 审计表追加写并维护哈希链（FR-14）。
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


# ===================================================================== 身份与权限
class AppUser(Base, TimestampMixin):
    """系统账号：风控审核员 / 策略师 / 管理员。"""

    __tablename__ = "app_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(128))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ===================================================================== 模拟电商业务
class UserProfile(Base, TimestampMixin):
    """模拟电商用户档案。注册 IP / 注册时间用于「同 IP 注册账号数」等特征。"""

    __tablename__ = "user_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    nickname: Mapped[str] = mapped_column(String(64), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32), index=True)
    email: Mapped[str | None] = mapped_column(String(128))
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    register_ip: Mapped[str | None] = mapped_column(String(64), index=True)
    register_device_id: Mapped[str | None] = mapped_column(String(64), index=True)
    register_source: Mapped[str] = mapped_column(String(32), default="organic", nullable=False)
    account_status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    risk_tags: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Product(Base, TimestampMixin):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="CNY", nullable=False)
    high_value: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    stock: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    per_user_limit: Mapped[int] = mapped_column(Integer, default=5, nullable=False)


class CouponTemplate(Base, TimestampMixin):
    __tablename__ = "coupon_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    face_value: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="CNY", nullable=False)
    threshold: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    high_value: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    total_quota: Mapped[int] = mapped_column(Integer, default=100000, nullable=False)
    issued_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class CouponGrant(Base, TimestampMixin):
    """领券业务单据。Challenge/Review 时不得提前发放。"""

    __tablename__ = "coupon_grants"
    __table_args__ = (UniqueConstraint("coupon_id", name="uq_coupon_grants_coupon_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    coupon_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    template_code: Mapped[str] = mapped_column(String(64), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(64), index=True)
    ip: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), index=True)
    granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)


class Order(Base, TimestampMixin):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="CNY", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="created", nullable=False, index=True)
    receiver_phone: Mapped[str | None] = mapped_column(String(32), index=True)
    receiver_address: Mapped[str | None] = mapped_column(String(256), index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), index=True)
    ip: Mapped[str | None] = mapped_column(String(64), index=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), index=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class Payment(Base, TimestampMixin):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payment_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="CNY", nullable=False)
    channel: Mapped[str] = mapped_column(String(16), default="wallet", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), index=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class RefundApplication(Base, TimestampMixin):
    """售后退款申请。申请与「退款成功」分开记录（FR-02）。"""

    __tablename__ = "refund_applications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    refund_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="CNY", nullable=False)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="applied", nullable=False, index=True)
    # 申请阶段（applied/rejected/approved）与资金阶段（refunded）分开
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reject_reason: Mapped[str | None] = mapped_column(Text)
    receiver_phone: Mapped[str | None] = mapped_column(String(32), index=True)
    receiver_address: Mapped[str | None] = mapped_column(String(256), index=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), index=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class LoginAuthorization(Base, TimestampMixin):
    __tablename__ = "login_authorizations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    auth_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), index=True)
    ip: Mapped[str | None] = mapped_column(String(64), index=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), index=True)
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


# ===================================================================== 风控事件与决策
class RiskEvent(Base, TimestampMixin):
    __tablename__ = "risk_events"
    __table_args__ = (
        UniqueConstraint("caller", "event_id", name="uq_risk_events_caller_event"),
        Index("ix_risk_events_type_time", "event_type", "event_time"),
        Index("ix_risk_events_user_time", "user_id", "event_time"),
        Index("ix_risk_events_device_time", "device_id", "event_time"),
        Index("ix_risk_events_ip_time", "ip", "event_time"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    caller: Mapped[str] = mapped_column(String(64), nullable=False, default="business-service")
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    business_action_id: Mapped[str | None] = mapped_column(String(64), index=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    device_id: Mapped[str | None] = mapped_column(String(64))
    ip: Mapped[str | None] = mapped_column(String(64))
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(32), default="prod-demo", nullable=False, index=True)
    protocol_version: Mapped[str] = mapped_column(String(16), default="1.0", nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_replay: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_late: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class RiskDecision(Base):
    """风控决策主记录。所有证据冻结在本行 JSONB 中，历史不可被规则编辑改写。"""

    __tablename__ = "risk_decisions"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_risk_decisions_event_id"),
        Index("ix_risk_decisions_time", "decided_at"),
        Index("ix_risk_decisions_action", "decision"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    decision_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    business_action_id: Mapped[str | None] = mapped_column(String(64))
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(32), default="prod-demo", nullable=False, index=True)

    decision: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    final_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    rule_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, default=0)
    raw_rule_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, default=0)
    model_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    score_source: Mapped[str] = mapped_column(String(32), nullable=False)
    gray_list_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, default=0)

    strategy_version_id: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    model_version_id: Mapped[int | None] = mapped_column(Integer)
    model_version: Mapped[str | None] = mapped_column(String(32))
    feature_version: Mapped[str] = mapped_column(String(32), nullable=False)

    list_evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    rule_hits: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    model_evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    feature_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    arbitration: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    business_action: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    case_id: Mapped[str | None] = mapped_column(String(64), index=True)
    challenge_id: Mapped[str | None] = mapped_column(String(64), index=True)

    latency_ms: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=0)
    feature_latency_ms: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=0)
    model_latency_ms: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=0)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvidenceOutbox(Base):
    """可靠异步落库（Transactional Outbox）。

    决策在同步返回前必须已写入 outbox，后台消费者保证最终投递到 Kafka / 图谱，
    避免「已返回结果但异步写失败导致证据永久丢失」（PRD 4.1）。
    """

    __tablename__ = "evidence_outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    topic: Mapped[str] = mapped_column(String(64), nullable=False)
    message_key: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdempotencyRecord(Base):
    """幂等键记录：同键同载荷返回原结果，同键不同载荷报冲突。"""

    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("caller", "idempotency_key", name="uq_idem_caller_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    caller: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    decision_id: Mapped[str | None] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ===================================================================== 策略与规则
class StrategyVersion(Base):
    """策略版本。规则一旦被历史决策引用即不可物理删除。"""

    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("version", name="uq_strategy_versions_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False, index=True)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    rules_snapshot: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    published_by: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rollback_of: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Rule(Base, TimestampMixin):
    """规则（草稿态）。发布时把启用规则快照进 StrategyVersion。"""

    __tablename__ = "rules"
    __table_args__ = (
        UniqueConstraint("code", name="uq_rules_code"),
        CheckConstraint("score >= 0 AND score <= 100", name="score_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    scenario: Mapped[str] = mapped_column(String(32), default="all", nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    condition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    condition_expr: Mapped[str] = mapped_column(Text, nullable=False, default="")
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    severity: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    # 该规则命中的风险是否可由一次成功的二次验证解除（身份不确定类风险）。
    # 显式配置，避免仲裁阶段出现隐形的「挑战抵消」魔法。
    challenge_resolvable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    retired: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_by: Mapped[str | None] = mapped_column(String(64))


class RuleRevision(Base):
    """规则变更历史，支持回滚与审计追溯。"""

    __tablename__ = "rule_revisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    rule_id: Mapped[int] = mapped_column(Integer, ForeignKey("rules.id"), nullable=False, index=True)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    change_type: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RiskListEntry(Base, TimestampMixin):
    """多维名单库：用户/手机号/IP/设备/地址 × 黑/白/灰。"""

    __tablename__ = "risk_list_entries"
    __table_args__ = (
        UniqueConstraint("list_type", "entity_type", "entity_value", name="uq_list_entry"),
        Index("ix_list_lookup", "entity_type", "entity_value", "list_type"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    list_type: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_value: Mapped[str] = mapped_column(String(256), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    hit_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    import_batch_id: Mapped[int | None] = mapped_column(BigInteger)


class ListImportBatch(Base):
    __tablename__ = "list_import_batches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    list_type: Mapped[str] = mapped_column(String(8), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ===================================================================== 案件与处置
class RiskCase(Base, TimestampMixin):
    __tablename__ = "risk_cases"
    __table_args__ = (
        UniqueConstraint("case_no", name="uq_risk_cases_case_no"),
        UniqueConstraint("decision_id", name="uq_risk_cases_decision_id"),
        Index("ix_cases_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    case_no: Mapped[str] = mapped_column(String(48), nullable=False)
    decision_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scenario_tag: Mapped[str | None] = mapped_column(String(40), index=True)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    assignee_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("app_users.id"), index=True)
    assignee_name: Mapped[str | None] = mapped_column(String(64))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    conclusion: Mapped[str | None] = mapped_column(String(32))
    conclusion_note: Mapped[str | None] = mapped_column(Text)
    disposed_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("app_users.id"))
    disposed_by_name: Mapped[str | None] = mapped_column(String(64))
    disposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    evidence_frozen: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    tags: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    actions: Mapped[list["CaseAction"]] = relationship(
        back_populates="case", lazy="selectin", order_by="CaseAction.id"
    )


class CaseAction(Base, TimestampMixin):
    """处置动作执行记录：每个动作独立记录执行结果、幂等标识与重试轨迹。"""

    __tablename__ = "case_actions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_case_actions_idem"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("risk_cases.id"), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(16))
    target_value: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    history: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    operator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("app_users.id"))
    operator_name: Mapped[str | None] = mapped_column(String(64))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    case: Mapped[RiskCase] = relationship(back_populates="actions")


class CaseEvent(Base):
    """案件操作链（领取/释放/转派/处置/归档/复核），只追加。"""

    __tablename__ = "case_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("risk_cases.id"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    operator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("app_users.id"))
    operator_name: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Challenge(Base):
    """Challenge 验证闭环：绑定用户 + 事件 + 业务动作 + 一次性凭据。"""

    __tablename__ = "challenges"
    __table_args__ = (UniqueConstraint("challenge_id", name="uq_challenges_challenge_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    challenge_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    decision_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    business_action_id: Mapped[str | None] = mapped_column(String(64))
    method: Mapped[str] = mapped_column(String(24), default="email_otp", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    secret_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    masked_target: Mapped[str] = mapped_column(String(128), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(String(24))
    final_decision_id: Mapped[str | None] = mapped_column(String(64))
    recheck_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    challenge_round: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # 验证码投递状态：投递是外部依赖，不能与决策延迟耦合，但失败必须可查、不伪装成功
    delivery_status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False, index=True)
    delivery_error: Mapped[str | None] = mapped_column(Text)
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ===================================================================== 模型与实验
class ModelVersion(Base):
    __tablename__ = "model_versions"
    __table_args__ = (UniqueConstraint("version", name="uq_model_versions_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    algorithm: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ready", nullable=False, index=True)
    feature_version: Mapped[str] = mapped_column(String(32), nullable=False)
    dataset_version: Mapped[str] = mapped_column(String(64), nullable=False)
    train_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    test_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    training_config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    artifact_path: Mapped[str | None] = mapped_column(String(256))
    trained_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    trained_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(64))
    notes: Mapped[str | None] = mapped_column(Text)


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_no: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    dataset_version: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_strategy_version: Mapped[int | None] = mapped_column(Integer)
    candidate_strategy_version: Mapped[int | None] = mapped_column(Integer)
    baseline_model_version: Mapped[str | None] = mapped_column(String(32))
    candidate_model_version: Mapped[str | None] = mapped_column(String(32))
    feature_mode: Mapped[str] = mapped_column(String(24), default="recompute", nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)
    report: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimulationRun(Base):
    __tablename__ = "simulation_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_no: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    input_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    scenario_name: Mapped[str | None] = mapped_column(String(64))
    isolated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    trace: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    strategy_version: Mapped[int | None] = mapped_column(Integer)
    model_version: Mapped[str | None] = mapped_column(String(32))
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DatasetSample(Base):
    """带标签的建模 / 回测样本。"""

    __tablename__ = "dataset_samples"
    __table_args__ = (
        UniqueConstraint("dataset_version", "sample_key", name="uq_dataset_sample"),
        Index("ix_dataset_version_label", "dataset_version", "label"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dataset_version: Mapped[str] = mapped_column(String(64), nullable=False)
    sample_key: Mapped[str] = mapped_column(String(96), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scenario_tag: Mapped[str] = mapped_column(String(40), nullable=False)
    label: Mapped[int] = mapped_column(Integer, nullable=False)
    label_source: Mapped[str] = mapped_column(String(32), nullable=False)
    split: Mapped[str] = mapped_column(String(8), nullable=False, default="train")
    features: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ===================================================================== 审计与配置
class AuditLog(Base):
    """追加写审计日志，prev_hash/hash 构成哈希链；应用账号无 UPDATE/DELETE 权限。"""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor_name: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    object_type: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[str | None] = mapped_column(String(96), index=True)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(16), default="success", nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class SystemConfig(Base, TimestampMixin):
    __tablename__ = "system_configs"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(64))


class LlmReview(Base):
    """LLM 辅助研判记录。不参与放行/拒绝，不自动处置。"""

    __tablename__ = "llm_reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("risk_cases.id"), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(48), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    request_meta: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    response: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    usage: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
