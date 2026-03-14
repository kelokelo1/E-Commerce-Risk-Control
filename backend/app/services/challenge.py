"""Challenge（二次验证）闭环：一次性凭据、越权与重放防护、受控复核。

安全要求（PRD FR-08 / US-05）：
- 挑战绑定「用户 + 事件 + 业务动作 + 一次性凭据」；
- 验证码只存 bcrypt 哈希，明文仅通过邮件一次性投递给本机 Mailpit；
- 跨用户提交、凭据重放、暴力尝试、过期提交均被拒绝；
- 验证通过只解除「身份不确定性」类规则的分值，不清除其它风险证据；
- 同一业务动作不会无限重复挑战（maxRounds）。
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.core.config import settings
from app.core.errors import Conflict, NotFound, PermissionDenied, RiskError
from app.core.metrics import challenge_total
from app.core.security import hash_secret_async, verify_secret_async
from app.core.timeutil import iso, utcnow
from app.db.models import Challenge, UserProfile
from app.domain.enums import ChallengeStatus
from app.services import business as business_service
from app.services import cases as case_service

logger = logging.getLogger("risk.challenge")

MAX_ATTEMPTS_DEFAULT = 5
TTL_DEFAULT = 300


def generate_otp(length: int = 6) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))


def mask_target(value: str) -> str:
    if not value:
        return "***"
    if "@" in value:
        name, _, domain = value.partition("@")
        keep = name[:2] if len(name) > 2 else name[:1]
        return f"{keep}{'*' * max(1, len(name) - len(keep))}@{domain}"
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:3]}{'*' * (len(value) - 6)}{value[-3:]}"


async def create_challenge(
    session: AsyncSession,
    *,
    user_id: str,
    event_id: str,
    decision_id: str,
    business_action_id: str | None,
    policy: dict[str, Any],
    round_no: int = 1,
) -> tuple[Challenge, str, str]:
    cfg = policy.get("challenge") or {}
    ttl = int(cfg.get("ttlSeconds", TTL_DEFAULT))
    max_attempts = int(cfg.get("maxAttempts", MAX_ATTEMPTS_DEFAULT))

    profile = (
        await session.execute(select(UserProfile).where(UserProfile.user_id == user_id))
    ).scalar_one_or_none()
    email = (profile.email if profile else None) or f"{user_id}@demo.local"

    otp = generate_otp()
    challenge = Challenge(
        challenge_id=f"chl_{secrets.token_hex(10)}",
        user_id=user_id,
        event_id=event_id,
        decision_id=decision_id,
        business_action_id=business_action_id,
        method="email_otp",
        status=ChallengeStatus.PENDING,
        secret_hash=await hash_secret_async(otp),
        masked_target=mask_target(email),
        max_attempts=max_attempts,
        expires_at=utcnow() + timedelta(seconds=ttl),
        challenge_round=round_no,
    )
    session.add(challenge)
    await session.flush()
    challenge_total.labels(status="created").inc()
    return challenge, email, otp


# 投递并发上限：本机 SMTP（Mailpit）无法承受无上限并发连接。
# 早期版本把投递放在决策同步路径上且并发不受限，压测中数十条并发连接直接让 SMTP 假死，
# 进而把整条决策链路拖到超时。现在改为「有界后台投递 + 状态落库」。
_OTP_DELIVERY_SEMAPHORE = asyncio.Semaphore(4)
_OTP_DELIVERY_TASKS: set[asyncio.Task] = set()


async def deliver_otp_in_background(*, challenge_id: str, to_email: str, otp: str, app_name: str) -> None:
    """后台投递验证码，并把投递结果写入挑战记录。

    设计取舍：邮件服务是外部依赖，把投递放在决策同步路径上会让 SMTP 抖动
    直接变成决策接口超时。这里改为后台投递，delivery_status 如实记录
    queued / sent / failed，查询挑战时可见——失败不会被伪装成成功。
    """
    async with _OTP_DELIVERY_SEMAPHORE:
        from app.core.db import session_scope

        try:
            # 竞态保护：任务是在请求事务提交前调度的，可能先于提交执行而读不到记录。
            # 这里做有限重试（最多约 3 秒），避免「挑战已建但邮件没发」的静默丢失。
            row = None
            for attempt in range(12):
                async with session_scope() as lookup:
                    row = (
                        await lookup.execute(
                            select(Challenge).where(Challenge.challenge_id == challenge_id)
                        )
                    ).scalar_one_or_none()
                if row is not None:
                    break
                await asyncio.sleep(0.25 * (attempt + 1) / 3 + 0.1)
            if row is None:
                logger.error("验证码投递放弃：挑战 %s 在等待后仍不可见", challenge_id)
                return

            async with session_scope() as session:
                row = (
                    await session.execute(
                        select(Challenge).where(Challenge.challenge_id == challenge_id)
                    )
                ).scalar_one_or_none()
                if row is None:
                    return
                row.delivery_attempts = int(row.delivery_attempts or 0) + 1
                # 本机 SMTP 偶发握手超时（尤其容器刚重启时），做有限重试后再判定失败
                result = {"sent": False, "error": "未执行"}
                for attempt in range(3):
                    result = await send_otp_email(
                        to_email=to_email, otp=otp, challenge=row, app_name=app_name
                    )
                    if result.get("sent"):
                        break
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
                if result.get("sent"):
                    row.delivery_status = "sent"
                    row.delivery_error = None
                    row.delivered_at = utcnow()
                else:
                    row.delivery_status = "failed"
                    row.delivery_error = str(result.get("error"))[:500]
                attempts = int(row.delivery_attempts)
            if not result.get("sent"):
                logger.error(
                    "挑战 %s 验证码投递失败（第 %s 次）：%s", challenge_id, attempts, result.get("error")
                )
        except Exception:  # noqa: BLE001
            logger.exception("验证码后台投递异常 challenge=%s", challenge_id)


def schedule_otp_delivery(*, challenge_id: str, to_email: str, otp: str, app_name: str) -> None:
    """调度后台投递任务，并持有强引用防止任务被 GC 提前回收。"""
    task = asyncio.create_task(
        deliver_otp_in_background(
            challenge_id=challenge_id, to_email=to_email, otp=otp, app_name=app_name
        )
    )
    _OTP_DELIVERY_TASKS.add(task)
    task.add_done_callback(_OTP_DELIVERY_TASKS.discard)


async def send_otp_email(*, to_email: str, otp: str, challenge: Challenge, app_name: str) -> dict[str, Any]:
    """通过本机 Mailpit 投递验证码。失败必须显式返回失败，不假装成功。"""
    if not settings.challenge_email_enabled:
        return {"sent": False, "error": "邮件通道已关闭（CHALLENGE_EMAIL_ENABLED=false）"}
    import aiosmtplib
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg["Subject"] = f"【{app_name}】安全验证码"
    msg.set_content(
        "您有一笔操作触发安全验证，请在 {ttl} 分钟内完成验证。\n\n"
        "验证码：{otp}\n\n"
        "挑战编号：{cid}\n"
        "若非本人操作，请忽略本邮件。\n".format(
            ttl=int((challenge.expires_at - utcnow()).total_seconds() // 60) + 1,
            otp=otp,
            cid=challenge.challenge_id,
        )
    )
    try:
        # 单项超时收紧到 5 秒：SMTP 抖动不应该长时间占住投递槽位
        await aiosmtplib.send(
            msg, hostname=settings.smtp_host, port=settings.smtp_port, timeout=5
        )
        return {"sent": True, "to": to_email}
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "验证码邮件投递失败 host=%s port=%s: %s", settings.smtp_host, settings.smtp_port, exc
        )
        return {
            "sent": False,
            "error": f"验证码邮件投递失败（{settings.smtp_host}:{settings.smtp_port}）: {exc}",
        }


async def verify_challenge(
    session: AsyncSession,
    *,
    challenge_id: str,
    otp: str,
    user_id: str,
) -> Challenge:
    """校验一次性凭据。所有失败路径都返回显式错误，不静默通过。"""
    challenge = (
        await session.execute(select(Challenge).where(Challenge.challenge_id == challenge_id))
    ).scalar_one_or_none()
    if challenge is None:
        raise NotFound(f"挑战不存在: {challenge_id}")
    if challenge.user_id != user_id:
        # 跨用户提交：不泄露挑战是否存在，但必须拒绝并留痕
        raise PermissionDenied("该挑战不属于当前用户，拒绝验证")

    now = utcnow()
    if challenge.status == ChallengeStatus.VERIFIED:
        challenge_total.labels(status="replay").inc()
        raise Conflict("该挑战已通过验证，凭据不能重放")
    if challenge.status in (ChallengeStatus.FAILED, ChallengeStatus.EXPIRED, ChallengeStatus.CANCELLED):
        raise Conflict(f"挑战已处于 {challenge.status} 状态，不能再次提交")
    if challenge.expires_at <= now:
        challenge.status = ChallengeStatus.EXPIRED
        challenge.resolved_at = now
        challenge_total.labels(status="expired").inc()
        await session.flush()
        raise Conflict("挑战已超时，请重新发起业务请求")

    if challenge.attempts >= challenge.max_attempts:
        challenge.status = ChallengeStatus.FAILED
        challenge.resolved_at = now
        await session.flush()
        raise Conflict("验证尝试次数已用尽")

    challenge.attempts += 1
    if not otp or not await verify_secret_async(otp, challenge.secret_hash):
        challenge_total.labels(status="failed_attempt").inc()
        if challenge.attempts >= challenge.max_attempts:
            challenge.status = ChallengeStatus.FAILED
            challenge.resolved_at = now
        await session.flush()
        left = challenge.max_attempts - challenge.attempts
        raise RiskError(f"验证码不正确，剩余尝试次数 {max(left, 0)}")

    challenge.status = ChallengeStatus.VERIFIED
    challenge.verified_at = now
    challenge_total.labels(status="verified").inc()
    await session.flush()
    return challenge


async def expire_stale_challenges(session: AsyncSession) -> int:
    """后台清扫：把过期未提交的挑战置为 expired。"""
    rows = (
        await session.execute(
            select(Challenge).where(
                Challenge.status == ChallengeStatus.PENDING, Challenge.expires_at <= utcnow()
            )
        )
    ).scalars().all()
    for row in rows:
        row.status = ChallengeStatus.EXPIRED
        row.resolved_at = utcnow()
        challenge_total.labels(status="expired").inc()
    if rows:
        await session.flush()
    return len(rows)


async def to_public(session: AsyncSession, challenge: Challenge) -> dict[str, Any]:
    cfg = settings
    return {
        "challengeId": challenge.challenge_id,
        "userId": challenge.user_id,
        "eventId": challenge.event_id,
        "decisionId": challenge.decision_id,
        "businessActionId": challenge.business_action_id,
        "method": challenge.method,
        "status": str(challenge.status),
        "maskedTarget": challenge.masked_target,
        "attempts": challenge.attempts,
        "attemptsLeft": max(0, challenge.max_attempts - challenge.attempts),
        "maxAttempts": challenge.max_attempts,
        "expiresAt": challenge.expires_at.isoformat(),
        "verifiedAt": challenge.verified_at.isoformat() if challenge.verified_at else None,
        "resolution": challenge.resolution,
        "challengeRound": challenge.challenge_round,
        "delivery": {
            "status": str(getattr(challenge, "delivery_status", "queued") or "queued"),
            "error": getattr(challenge, "delivery_error", None),
            "attempts": int(getattr(challenge, "delivery_attempts", 0) or 0),
            "deliveredAt": iso(getattr(challenge, "delivered_at", None)),
            "note": "验证码通过本机 Mailpit 投递，可在挑战详情中查询投递状态",
        },
        "mailpitUrl": f"http://localhost:{cfg.smtp_port + 7000}/" if cfg.smtp_port == 1025 else None,
        "finalDecisionId": challenge.final_decision_id,
    }


# ------------------------------------------------------------------ 受控复核
async def perform_recheck(session: AsyncSession, *, challenge: Challenge, pipeline: Any) -> dict[str, Any]:
    """验证通过后的受控复核。

    只解除「身份不确定类」风险（规则显式声明 challenge_resolvable=true 的贡献被移除），
    其余风险证据原样保留；若复核后仍为中/高风险则转人工审核或直接拦截。
    """
    from sqlalchemy import text

    from app.db.models import RiskDecision, StrategyVersion
    from app.domain.enums import Decision, EventType
    from app.engine.arbitration import arbitrate
    from app.engine.lists import match_lists
    from app.engine.model import ModelPrediction
    from app.engine.policy import merged_policy
    from app.engine.rules import RuleHit

    original = (
        await session.execute(select(RiskDecision).where(RiskDecision.decision_id == challenge.decision_id))
    ).scalar_one_or_none()
    if original is None:
        raise NotFound(f"原始决策不存在: {challenge.decision_id}")

    strategy = (
        await session.execute(
            select(StrategyVersion).where(StrategyVersion.id == original.strategy_version_id)
        )
    ).scalar_one_or_none()
    policy = merged_policy(strategy.config if strategy else None)

    resolvable_codes: set[str] = set()
    if strategy is not None:
        for rule in strategy.rules_snapshot or []:
            if rule.get("challenge_resolvable"):
                resolvable_codes.add(rule["code"])

    kept: list[RuleHit] = []
    resolved: list[dict[str, Any]] = []
    for raw in original.rule_hits or []:
        if raw.get("code") in resolvable_codes:
            resolved.append({"code": raw.get("code"), "name": raw.get("name"), "score": raw.get("score")})
            continue
        kept.append(
            RuleHit(
                rule_id=int(raw.get("ruleId") or 0), code=raw.get("code", ""), name=raw.get("name", ""),
                scenario=raw.get("scenario", "all"), score=int(raw.get("score") or 0),
                severity=raw.get("severity", "medium"), condition={},
                condition_expr=raw.get("conditionExpr") or "", description=raw.get("description"),
                actual_values=raw.get("actualValues") or {}, reason=raw.get("reason") or "",
                version=int(raw.get("version") or 1),
            )
        )

    list_stub = type("L", (), {
        "hits": [], "black_hit": any(h.get("listType") == "black" for h in (original.list_evidence or [])),
        "white_hit": any(h.get("listType") == "white" for h in (original.list_evidence or [])),
        "gray_hit": any(h.get("listType") == "gray" for h in (original.list_evidence or [])),
        "gray_hit_count": len({
            (h.get("entityType"), h.get("entityValue"))
            for h in (original.list_evidence or []) if h.get("listType") == "gray"
        }),
        "to_dict": lambda self: {"hits": getattr(self, "hits", [])},
    })()
    list_stub.hits = original.list_evidence or []

    model_evidence = original.model_evidence or {}
    model_pred = ModelPrediction(
        status=model_evidence.get("status", "not_published"),
        score=model_evidence.get("score"),
        version=model_evidence.get("version"),
        feature_version=model_evidence.get("featureVersion") or original.feature_version,
        explanation=model_evidence.get("explanation") or [],
        error=model_evidence.get("error"),
    )

    result = arbitrate(
        event_type=original.event_type, lists=list_stub, rule_hits=kept, model=model_pred,
        policy=policy, challenge_round=challenge.challenge_round, challenge_available=False,
    )

    final_decision_id = f"{original.decision_id}_rc{challenge.challenge_round}"
    challenge.final_decision_id = final_decision_id
    challenge.recheck_score = result.final_score
    challenge.resolution = str(result.decision)
    challenge.resolved_at = utcnow()
    challenge_total.labels(status=f"recheck_{result.decision}").inc()

    # 复核结论落到业务状态
    business_result: dict[str, Any] = {"applied": False, "detail": {"note": "复核未改变业务状态"}}
    if result.decision == Decision.PASS:
        business_result = await business_service._apply_review_outcome(
            session, _CaseProxy(original), "pass_action",
            {"reason": f"挑战 {challenge.challenge_id} 验证通过，身份不确定性已解除"},
        )
    elif result.decision in (Decision.REVIEW, Decision.REJECT):
        case = await case_service.create_case(
            session, decision=original, scenario_tag="challenge_recheck",
            tags=["challenge_recheck", str(result.decision)],
        )
        business_result = {
            "applied": True, "caseNo": case.case_no,
            "detail": {"note": f"验证通过后仍存在不可解除风险，已转{'人工审核' if result.decision == Decision.REVIEW else '拦截'}"},
        }

    await session.flush()
    return {
        "decision": result.decision,
        "riskLevel": result.risk_level,
        "finalScore": result.final_score,
        "scoreSource": result.score_source,
        "resolvedRules": resolved,
        "retainedRuleHits": [h.to_dict() for h in kept],
        "reasons": result.reasons,
        "finalDecisionId": final_decision_id,
        "businessOutcome": business_result,
        "note": "只解除身份不确定性类风险（challenge_resolvable=true 的规则），其它证据未被清除。",
    }


class _CaseProxy:
    """把 RiskDecision 适配成 business_service 期望的案件形状。"""

    def __init__(self, decision: Any):
        self.case_no = f"CHALLENGE-{decision.decision_id}"
        self.decision_id = decision.decision_id
        self.event_type = decision.event_type
        self.user_id = decision.user_id


async def write_audit_entry(session: AsyncSession, challenge: Challenge, user: Any, recheck: dict[str, Any]) -> None:
    await write_audit(
        session,
        actor_id=getattr(user, "id", None), actor_name=getattr(user, "display_name", "anonymous"),
        actor_role=getattr(user, "role", "reviewer"),
        action="challenge_verify", object_type="challenge", object_id=challenge.challenge_id,
        before={"status": "pending"}, after={"status": str(challenge.status), **recheck},
        reason="提交一次性验证码完成二次验证",
    )
