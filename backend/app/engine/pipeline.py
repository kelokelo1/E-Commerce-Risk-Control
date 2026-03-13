"""风控决策流水线。

顺序：事件持久化 → 名单过滤 → 特征记录与快照 → 规则评分 → 模型推理 → 仲裁
      → 决策持久化 → 业务动作 → 挑战/建案 → Outbox

可靠性设计（PRD 4.1）：
- 决策返回成功前，事件、决策、证据、业务动作、outbox 已在同一事务内提交；
- 特征在 Redis 中先写后读（窗口语义 (t-W, t] 要求当前事件计入一次）；
  若数据库事务失败，调用 undo() 做定向补偿，保证缓存与持久化状态一致；
- Outbox 由后台消费者保证最终投递到 Kafka 与图谱，异步失败不会丢失已返回的决策。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import IdempotencyConflict, RiskError
from app.core.logging import get_trace_id
from app.core.metrics import decision_latency, decision_total, event_requests, rule_hits
from app.core.timeutil import to_utc, utcnow
from app.db.models import (
    EvidenceOutbox,
    IdempotencyRecord,
    RiskDecision,
    RiskEvent,
    StrategyVersion,
)
from app.domain.events import EventBase, business_document_id, event_entity_keys
from app.domain.enums import Decision
from app.engine.arbitration import arbitrate
from app.engine.features import EventContext, FeatureSnapshot, get_feature_engine
from app.engine.lists import match_lists
from app.engine.model import get_model_runtime
from app.engine.policy import merged_policy
from app.engine.rules import RuleHit, evaluate
from app.services import business as business_service
from app.services import cases as case_service
from app.services import challenge as challenge_service

logger = logging.getLogger("risk.pipeline")


def payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


@dataclass
class DecisionOutcome:
    decision_id: str
    event_id: str
    trace_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    idempotent_replay: bool = False


class DecisionPipeline:
    def __init__(self) -> None:
        self.features = get_feature_engine()
        self.model = get_model_runtime()

    # ------------------------------------------------------------------ 主流程
    async def decide(
        self,
        session: AsyncSession,
        *,
        event: EventBase,
        caller: str,
        idempotency_key: str | None,
        environment: str,
        persist: bool = True,
        isolated: bool = False,
    ) -> DecisionOutcome:
        started = time.perf_counter()
        # 本请求期间产生的验证码投递任务，在事务成功提交后再真正调度，
        # 避免「事务回滚了但邮件已经发出去」的不一致。
        _pending_deliveries: list[tuple[str, str, str]] = []
        trace_id = event.trace_id or get_trace_id() or f"tr_{event.event_id}"
        raw_payload = event.model_dump(mode="json", by_alias=False)
        p_hash = payload_hash(raw_payload)

        # ---------------- 幂等 ----------------
        idem_key = idempotency_key or event.event_id
        existing = (
            await session.execute(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.caller == caller,
                    IdempotencyRecord.idempotency_key == idem_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.payload_hash != p_hash:
                event_requests.labels(event_type=str(event.event_type), outcome="conflict").inc()
                raise IdempotencyConflict(
                    "相同幂等键提交了不同载荷的事件，拒绝处理",
                    detail={"idempotencyKey": idem_key, "existingDecisionId": existing.decision_id},
                )
            event_requests.labels(event_type=str(event.event_type), outcome="replayed").inc()
            return DecisionOutcome(
                decision_id=existing.decision_id or "",
                event_id=event.event_id,
                trace_id=trace_id,
                # 重放时显式标注，调用方可据此区分「本次新判定」与「复用首次结果」
                payload={**(existing.response or {}), "idempotentReplay": True},
                idempotent_replay=True,
            )

        ctx = self._build_context(event, environment, raw_payload)

        # ---------------- 名单快速过滤 ----------------
        entities = event_entity_keys(event)
        list_result = await match_lists(session, entities, at=ctx.event_time)

        # ---------------- 特征 ----------------
        written = await self.features.record(ctx) if persist and not isolated else 0
        try:
            ctx.precomputed["gray_list_hit_cnt"] = list_result.gray_hit_count
            ctx.precomputed["ip_risk_flag"] = self._ip_risk(list_result)
            snapshot = await self.features.compute(ctx, session)
        except Exception:
            if written:
                await self._safe_undo(ctx)
            raise

        # ---------------- 策略与规则 ----------------
        strategy = await self._active_strategy(session)
        policy = merged_policy(strategy.config if strategy else None)
        rule_set = self._rules_for(scenario=str(event.event_type), strategy=strategy)

        context_values = snapshot.values
        context_values["event_type"] = str(event.event_type)
        context_values["environment"] = environment
        context_values["protocol_version"] = event.protocol_version
        context_values["user_id"] = event.user_id
        context_values["quantity"] = int(raw_payload.get("quantity") or 0)

        hits: list[RuleHit] = []
        for rule in rule_set:
            try:
                matched = evaluate(rule["condition"], context_values)
            except Exception as exc:  # noqa: BLE001 - 单条规则异常不应中断整条流水线
                logger.error("规则 %s 求值异常: %s", rule.get("code"), exc)
                continue
            if not matched:
                continue
            actual: dict[str, Any] = {}
            from app.engine.rules import condition_fields

            for fid in condition_fields(rule["condition"]):
                actual[fid] = context_values.get(fid)
            hits.append(
                RuleHit(
                    rule_id=int(rule["id"]),
                    code=rule["code"],
                    name=rule["name"],
                    scenario=rule["scenario"],
                    score=int(rule["score"]),
                    severity=rule.get("severity", "medium"),
                    condition=rule["condition"],
                    condition_expr=rule.get("condition_expr") or "",
                    description=rule.get("description"),
                    actual_values=actual,
                    reason=f"{rule['name']} 命中",
                    version=int(rule.get("version", 1)),
                )
            )
            rule_hits.labels(rule_code=rule["code"], scenario=rule["scenario"]).inc()

        # ---------------- 模型 ----------------
        # sklearn 推理（含遮挡法解释）是纯 CPU 计算，必须放到线程池，
        # 否则会阻塞事件循环，把并发请求串行化。
        model_pred = await asyncio.to_thread(self.model.predict, context_values)

        # ---------------- 仲裁 ----------------
        arbitration = arbitrate(
            event_type=str(event.event_type),
            lists=list_result,
            rule_hits=hits,
            model=model_pred,
            policy=policy,
            challenge_round=0,
            challenge_available=True,
        )

        # ---------------- 持久化 ----------------
        decision_id = f"dec_{hashlib.sha256((caller + event.event_id).encode()).hexdigest()[:24]}"
        latency_ms = (time.perf_counter() - started) * 1000

        if not persist:
            return DecisionOutcome(
                decision_id=decision_id,
                event_id=event.event_id,
                trace_id=trace_id,
                payload=self._build_response(
                    event=event, ctx=ctx, snapshot=snapshot, list_result=list_result, hits=hits,
                    model_pred=model_pred, arbitration=arbitration, strategy=strategy,
                    decision_id=decision_id, trace_id=trace_id, environment=environment,
                    business_action={"applied": False, "action": "simulation",
                                     "status": "skipped", "detail": {"note": "仿真模式，不写入业务状态"}},
                    case_no=None, challenge=None, latency_ms=latency_ms,
                ),
            )

        risk_event = RiskEvent(
            event_id=event.event_id,
            caller=caller,
            event_type=str(event.event_type),
            user_id=event.user_id,
            business_action_id=event.business_action_id or business_document_id(event),
            event_time=ctx.event_time,
            received_at=utcnow(),
            device_id=event.device_id,
            ip=event.ip,
            trace_id=trace_id,
            environment=environment,
            protocol_version=event.protocol_version,
            payload=raw_payload,
            payload_hash=p_hash,
            is_replay=False,
            is_late=self._is_late(ctx.event_time, policy),
        )
        session.add(risk_event)

        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            if written:
                await self._safe_undo(ctx)
            dup = (
                await session.execute(
                    select(IdempotencyRecord).where(
                        IdempotencyRecord.caller == caller,
                        IdempotencyRecord.idempotency_key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if dup is not None and dup.payload_hash == p_hash:
                return DecisionOutcome(
                    decision_id=dup.decision_id or "", event_id=event.event_id,
                    trace_id=trace_id,
                    payload={**(dup.response or {}), "idempotentReplay": True},
                    idempotent_replay=True,
                )
            raise RiskError("事件已存在但未找到对应幂等记录，请检查事件编号唯一性") from exc

        # 业务动作
        business_action = await business_service.apply_decision(
            session, ctx, raw_payload, decision=str(arbitration.decision), decision_id=decision_id
        )

        # 挑战 / 建案
        challenge_payload: dict[str, Any] | None = None
        challenge_row = None
        challenge_delivery: dict[str, Any] = {}
        if arbitration.decision == Decision.CHALLENGE:
            try:
                challenge_row, email, otp = await challenge_service.create_challenge(
                    session, user_id=event.user_id, event_id=event.event_id,
                    decision_id=decision_id, business_action_id=risk_event.business_action_id,
                    policy=policy,
                )
                # 投递放到后台有界任务：邮件服务是外部依赖，不能拖慢决策同步响应。
                # 投递结果写入挑战记录（delivery_status），失败不会被伪装成成功。
                _pending_deliveries.append((challenge_row.challenge_id, email, otp))
                challenge_delivery = {
                    "status": "queued",
                    "note": "验证码正在后台投递，可通过挑战详情查询投递状态",
                }
            except Exception as exc:  # noqa: BLE001
                logger.exception("创建挑战失败")
                challenge_delivery = {"status": "failed", "error": str(exc)}
                challenge_payload = {"status": "failed", "error": str(exc)}

        decision_row = RiskDecision(
            decision_id=decision_id,
            event_id=event.event_id,
            event_type=str(event.event_type),
            user_id=event.user_id,
            business_action_id=risk_event.business_action_id,
            trace_id=trace_id,
            environment=environment,
            decision=str(arbitration.decision),
            risk_level=arbitration.risk_level,
            final_score=arbitration.final_score,
            rule_score=arbitration.rule_score,
            raw_rule_score=arbitration.raw_rule_score,
            model_score=arbitration.model_score,
            score_source=arbitration.score_source,
            gray_list_score=arbitration.gray_list_score,
            strategy_version_id=strategy.id if strategy else 0,
            strategy_version=strategy.version if strategy else 0,
            model_version_id=None,
            model_version=model_pred.version,
            feature_version=snapshot.version,
            list_evidence=list_result.to_dict()["hits"],
            rule_hits=[h.to_dict() for h in hits],
            model_evidence=model_pred.to_dict(),
            feature_snapshot=snapshot.to_dict(),
            reasons=arbitration.reasons,
            arbitration=arbitration.to_dict(),
            business_action=business_action,
            challenge_id=challenge_row.challenge_id if challenge_row else None,
            latency_ms=latency_ms,
            feature_latency_ms=snapshot.latency_ms,
            model_latency_ms=model_pred.duration_ms,
            decided_at=utcnow(),
        )
        session.add(decision_row)
        await session.flush()

        case_no = None
        if arbitration.decision in (Decision.REVIEW, Decision.REJECT):
            case = await case_service.create_case(
                session, decision=decision_row, scenario_tag=self._scenario_tag(hits, snapshot),
                tags=self._tags(hits),
            )
            case_no = case.case_no

        # Outbox：保证异步投递不丢
        session.add(
            EvidenceOutbox(
                topic="risk.decisions",
                message_key=decision_id,
                payload={
                    "decisionId": decision_id,
                    "eventId": event.event_id,
                    "userId": event.user_id,
                    "eventType": str(event.event_type),
                    "decision": str(arbitration.decision),
                    "riskLevel": arbitration.risk_level,
                    "finalScore": arbitration.final_score,
                    "environment": environment,
                    "entities": entities,
                    "decidedAt": utcnow().isoformat(),
                },
            )
        )

        if challenge_row is not None:
            challenge_payload = await challenge_service.to_public(session, challenge_row)
            challenge_payload["delivery"] = challenge_delivery

        response = self._build_response(
            event=event, ctx=ctx, snapshot=snapshot, list_result=list_result, hits=hits,
            model_pred=model_pred, arbitration=arbitration, strategy=strategy,
            decision_id=decision_id, trace_id=trace_id, environment=environment,
            business_action=business_action, case_no=case_no, challenge=challenge_payload,
            latency_ms=latency_ms,
        )
        session.add(
            IdempotencyRecord(
                caller=caller, idempotency_key=idem_key, payload_hash=p_hash,
                decision_id=decision_id, response=response,
            )
        )
        await session.flush()

        decision_total.labels(
            decision=str(arbitration.decision), risk_level=arbitration.risk_level,
            event_type=str(event.event_type),
        ).inc()
        decision_latency.observe((time.perf_counter() - started))
        event_requests.labels(event_type=str(event.event_type), outcome="accepted").inc()
        # 事务已在本请求内 flush 完成，此时调度验证码投递
        for cid, to_email, otp in _pending_deliveries:
            challenge_service.schedule_otp_delivery(
                challenge_id=cid, to_email=to_email, otp=otp, app_name="电商风控系统"
            )
        # 案件积压指标由后台 HousekeepingWorker 周期刷新，不放在决策热路径上
        return DecisionOutcome(
            decision_id=decision_id, event_id=event.event_id, trace_id=trace_id, payload=response
        )

    # ------------------------------------------------------------------ 辅助
    def _build_context(self, event: EventBase, environment: str, raw: dict[str, Any]) -> EventContext:
        from decimal import Decimal

        amount = None
        for key in ("amount", "refund_amount", "face_value"):
            if raw.get(key):
                amount = Decimal(str(raw[key]["value"]))
                break
        doc_ids = {
            k: str(raw[k]) for k in ("order_id", "coupon_id", "refund_id", "payment_id") if raw.get(k)
        }
        return EventContext(
            event_type=str(event.event_type),
            event_id=event.event_id,
            user_id=event.user_id,
            event_time=to_utc(event.event_time),
            device_id=event.device_id,
            ip=event.ip,
            phone=raw.get("receiver_phone"),
            address=raw.get("receiver_address"),
            amount=amount,
            device_env=raw.get("device_env") or {},
            doc_ids=doc_ids,
            environment=environment,
            login_failed=raw.get("login_result") == "fail",
        )

    @staticmethod
    def _ip_risk(list_result: Any) -> int:
        for hit in list_result.hits:
            if hit.entity_type == "ip" and hit.list_type in ("black", "gray"):
                return 1
        return 0

    @staticmethod
    def _is_late(event_time: datetime, policy: dict[str, Any]) -> bool:
        tol = int(policy.get("lateToleranceSeconds", 300))
        return (utcnow() - event_time).total_seconds() > tol

    @staticmethod
    def _scenario_tag(hits: list[RuleHit], snapshot: FeatureSnapshot) -> str | None:
        tags = {h.severity for h in hits}
        v = snapshot.values
        if v.get("device_coupon_user_cnt_1h", 0) >= 5 or v.get("ip_coupon_cnt_1h", 0) >= 8:
            return "coupon_farming"
        if v.get("address_user_cnt_30d", 0) >= 5 and v.get("device_order_cnt_1h", 0) >= 5:
            return "scalper_stockpiling"
        if v.get("address_user_cnt_30d", 0) >= 5 and (v.get("address_refund_cnt_30d", 0) or 0) >= 3:
            return "refund_fraud"
        if "critical" in tags:
            return "high_risk"
        return None

    @staticmethod
    def _tags(hits: list[RuleHit]) -> list[str]:
        return sorted({h.code for h in hits})[:12]

    async def _active_strategy(self, session: AsyncSession) -> StrategyVersion | None:
        return (
            await session.execute(
                select(StrategyVersion)
                .where(StrategyVersion.status == "published")
                .order_by(StrategyVersion.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    @staticmethod
    def _rules_for(scenario: str, strategy: StrategyVersion | None) -> list[dict[str, Any]]:
        if strategy is None:
            return []
        rules = strategy.rules_snapshot or []
        active = [r for r in rules if r.get("enabled") and not r.get("retired")]
        active = [r for r in active if r.get("scenario") in (scenario, "all")]
        active.sort(key=lambda r: (r.get("priority", 100), r.get("code", "")))
        return active

    async def _safe_undo(self, ctx: EventContext) -> None:
        try:
            await self.features.undo(ctx)
        except Exception:  # noqa: BLE001
            logger.exception("特征补偿失败，缓存可能与持久化状态不一致，建议执行窗口重建")

    def _build_response(
        self, *, event: EventBase, ctx: EventContext, snapshot: FeatureSnapshot, list_result: Any,
        hits: list[RuleHit], model_pred: Any, arbitration: Any, strategy: StrategyVersion | None,
        decision_id: str, trace_id: str, environment: str, business_action: dict[str, Any],
        case_no: str | None, challenge: dict[str, Any] | None, latency_ms: float,
    ) -> dict[str, Any]:
        return {
            "eventInfo": {
                "eventId": event.event_id,
                "eventType": str(event.event_type),
                "userId": event.user_id,
                "businessActionId": event.business_action_id,
                "eventTime": ctx.event_time.isoformat(),
                "receivedAt": utcnow().isoformat(),
                "traceId": trace_id,
                "environment": environment,
                "protocolVersion": event.protocol_version,
            },
            "decision": {
                "decisionId": decision_id,
                "decision": str(arbitration.decision),
                "riskLevel": arbitration.risk_level,
                "finalScore": round(arbitration.final_score, 2),
                "ruleScore": round(arbitration.rule_score, 2),
                "rawRuleScore": round(arbitration.raw_rule_score, 2),
                "grayListScore": round(arbitration.gray_list_score, 2),
                "modelScore": round(arbitration.model_score, 2) if arbitration.model_score is not None else None,
                "scoreSource": arbitration.score_source,
                "reasons": arbitration.reasons,
                "arbitration": arbitration.detail,
                "latencyMs": round(latency_ms, 3),
            },
            "listEvidence": list_result.to_dict(),
            "ruleHits": [h.to_dict() for h in hits],
            "modelEvidence": model_pred.to_dict(),
            "featureSnapshot": snapshot.to_dict(),
            "challenge": challenge,
            "caseId": case_no,
            "businessAction": business_action,
            "strategy": {
                "versionId": strategy.id if strategy else None,
                "version": strategy.version if strategy else None,
                "name": strategy.name if strategy else None,
            },
            "idempotentReplay": False,
        }
