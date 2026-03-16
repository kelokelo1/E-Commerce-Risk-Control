"""事件仿真与策略回测。

隔离口径（PRD FR-12）：
- 仿真使用**重新计算的特征**（SQL 路径，不读也不写在线 Redis 缓存），
  不写业务表、不建案、不发券、不改变名单与在线统计；
- 当前模拟事件不参与自身特征累计（因为它尚未成为已持久化的历史事件）；
- 仿真仍运行真实引擎（名单匹配 → 规则求值 → 模型推理 → 仲裁），不使用预设结果。
"""
from __future__ import annotations

import logging
import secrets
from decimal import Decimal
from typing import Any

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailure
from app.core.timeutil import iso, utcnow
from app.db.models import AppUser, BacktestRun, DatasetSample, Rule, SimulationRun, StrategyVersion
from app.domain.events import parse_event
from app.engine.arbitration import arbitrate
from app.engine.features import EventContext, get_feature_engine
from app.engine.lists import match_lists
from app.engine.model import MODEL_FEATURE_NAMES, get_model_runtime, vectorize
from app.engine.policy import merged_policy
from app.engine.rules import RuleHit, condition_fields, evaluate
from app.services import strategy as strategy_service

logger = logging.getLogger("risk.simulation")


def _ctx_from_payload(event: Any, environment: str) -> EventContext:
    raw = event.model_dump(mode="json", by_alias=False)
    amount = None
    if raw.get("amount"):
        amount = Decimal(str(raw["amount"]["value"]))
    elif raw.get("refund_amount"):
        amount = Decimal(str(raw["refund_amount"]["value"]))
    return EventContext(
        event_type=str(event.event_type), event_id=event.event_id, user_id=event.user_id,
        event_time=event.event_time, device_id=event.device_id, ip=event.ip,
        phone=raw.get("receiver_phone"), address=raw.get("receiver_address"), amount=amount,
        device_env=raw.get("device_env") or {},
        doc_ids={k: str(raw[k]) for k in ("order_id", "coupon_id", "refund_id", "payment_id") if raw.get(k)},
        environment=environment, login_failed=raw.get("login_result") == "fail",
    )


async def simulate(
    session: AsyncSession, *, payload: dict[str, Any], user: AppUser,
    scenario_name: str | None = None, strategy_version: int | None = None,
) -> dict[str, Any]:
    trace: dict[str, Any] = {"steps": []}

    def step(name: str, status: str, detail: Any) -> None:
        trace["steps"].append({"name": name, "status": status, "detail": detail})

    # Step 1：事件校验
    try:
        event = parse_event(payload)
        step("事件校验", "ok", {"eventType": str(event.event_type), "eventId": event.event_id})
    except Exception as exc:  # noqa: BLE001
        detail = getattr(exc, "detail", None) or str(exc)
        step("事件校验", "failed", detail)
        run = SimulationRun(
            run_no=f"SIM{utcnow():%Y%m%d%H%M%S}{secrets.token_hex(2).upper()}",
            event_type=str(payload.get("eventType") or "unknown"),
            input_payload=payload, scenario_name=scenario_name, isolated=True,
            trace=trace, created_by=user.display_name,
        )
        session.add(run)
        await session.flush()
        return {"runNo": run.run_no, "valid": False, "trace": trace}

    ctx = _ctx_from_payload(event, "simulation")

    # Step 2：名单匹配
    from app.domain.events import event_entity_keys

    entities = event_entity_keys(event)
    list_result = await match_lists(session, entities, at=ctx.event_time)
    step("名单匹配", "ok", {
        "blackHit": list_result.black_hit, "whiteHit": list_result.white_hit,
        "grayHit": list_result.gray_hit, "hits": [h.to_dict() for h in list_result.hits],
        "decidedAction": list_result.decided_action,
        "conflictResolution": list_result.conflict_resolution,
    })

    # Step 3：特征（重新计算，隔离）
    engine = get_feature_engine()
    ctx.precomputed["gray_list_hit_cnt"] = list_result.gray_hit_count
    ctx.precomputed["ip_risk_flag"] = 1 if any(
        h.entity_type == "ip" and h.list_type in ("black", "gray") for h in list_result.hits
    ) else 0
    snapshot = await engine.recompute(ctx)
    step("特征计算", "ok", {
        "mode": "recompute_isolated",
        "featureVersion": snapshot.version,
        "values": snapshot.values,
        "validity": snapshot.validity,
        "note": "使用 SQL 重算路径，不读写在线缓存；当前模拟事件不计入自身累计",
    })
    if list_result.black_hit or list_result.white_hit:
        step("特征计算", "partial", {"note": "名单直达场景下，规则与模型不参与最终判定，但特征仍已计算供参考"})

    # Step 4：规则链路
    if strategy_version:
        strategy = (
            await session.execute(select(StrategyVersion).where(StrategyVersion.version == strategy_version))
        ).scalar_one_or_none()
        if strategy is None:
            raise NotFound(f"策略版本不存在: {strategy_version}")
    else:
        strategy = await strategy_service.get_active(session)
    policy = merged_policy(strategy.config if strategy else None)

    values = dict(snapshot.values)
    values.update({
        "event_type": str(event.event_type), "environment": "simulation",
        "protocol_version": event.protocol_version, "user_id": event.user_id,
        "quantity": int(payload.get("quantity") or 0),
    })
    rules = (strategy.rules_snapshot if strategy else []) or []
    rules = [r for r in rules if r.get("enabled") and not r.get("retired")]
    rules = sorted(
        [r for r in rules if r.get("scenario") in (str(event.event_type), "all")],
        key=lambda r: (r.get("priority", 100), r.get("code", "")),
    )
    hits: list[RuleHit] = []
    chain: list[dict[str, Any]] = []
    for rule in rules:
        try:
            matched = evaluate(rule["condition"], values)
        except Exception as exc:  # noqa: BLE001
            chain.append({"code": rule.get("code"), "status": "error", "error": str(exc)})
            continue
        actual = {f: values.get(f) for f in condition_fields(rule["condition"])}
        chain.append({
            "code": rule["code"], "name": rule["name"], "score": rule["score"],
            "severity": rule.get("severity"), "matched": matched,
            "conditionExpr": rule.get("condition_expr"), "actualValues": actual,
        })
        if matched:
            hits.append(RuleHit(
                rule_id=int(rule["id"]), code=rule["code"], name=rule["name"],
                scenario=rule["scenario"], score=int(rule["score"]),
                severity=rule.get("severity", "medium"), condition=rule["condition"],
                condition_expr=rule.get("condition_expr") or "", description=rule.get("description"),
                actual_values=actual, reason=f"{rule['name']} 命中", version=int(rule.get("version", 1)),
            ))
    step("规则判定链路", "ok", {
        "strategyVersion": strategy.version if strategy else None,
        "evaluated": len(chain), "hitCount": len(hits), "chain": chain,
    })

    # Step 5：模型
    model_pred = get_model_runtime().predict(values)
    step("模型推理", model_pred.status, model_pred.to_dict())

    # Step 6：仲裁
    arbitration = arbitrate(
        event_type=str(event.event_type), lists=list_result, rule_hits=hits,
        model=model_pred, policy=policy, challenge_round=0, challenge_available=True,
    )
    step("决策仲裁", "ok", arbitration.to_dict())

    run = SimulationRun(
        run_no=f"SIM{utcnow():%Y%m%d%H%M%S}{secrets.token_hex(2).upper()}",
        event_type=str(event.event_type), input_payload=payload, scenario_name=scenario_name,
        isolated=True, trace=trace, strategy_version=strategy.version if strategy else None,
        model_version=model_pred.version, created_by=user.display_name,
    )
    session.add(run)
    await session.flush()

    return {
        "runNo": run.run_no,
        "valid": True,
        "isolated": True,
        "eventInfo": {
            "eventId": event.event_id, "eventType": str(event.event_type), "userId": event.user_id,
            "eventTime": event.event_time.isoformat(),
        },
        "decision": arbitration.to_dict(),
        "ruleHits": [h.to_dict() for h in hits],
        "modelEvidence": model_pred.to_dict(),
        "featureSnapshot": snapshot.to_dict(),
        "listEvidence": list_result.to_dict(),
        "strategy": {"version": strategy.version if strategy else None},
        "trace": trace,
        "notes": [
            "仿真运行在隔离命名空间：不写业务表、不建案、不发券、不影响在线统计与特征缓存。",
            "特征采用重新计算（SQL 路径），与在线 Redis 路径在一致性测试中必须给出相同结果。",
        ],
    }


# ------------------------------------------------------------------ 回测
def _metrics(y_true: list[int], y_pred: list[int]) -> dict[str, Any]:
    yt = np.asarray(y_true)
    yp = np.asarray(y_pred)
    tp = int(((yt == 1) & (yp == 1)).sum())
    fp = int(((yt == 0) & (yp == 1)).sum())
    fn = int(((yt == 1) & (yp == 0)).sum())
    tn = int(((yt == 0) & (yp == 0)).sum())
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "sampleCount": int(yt.size), "positives": int((yt == 1).sum()),
        "negatives": int((yt == 0).sum()),
        "confusionMatrix": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
    }


def _pr_auc(y_true: list[int], scores: list[float]) -> float | None:
    yt = np.asarray(y_true)
    if yt.sum() == 0 or yt.sum() == yt.size:
        return None
    from sklearn.metrics import average_precision_score

    return round(float(average_precision_score(yt, np.asarray(scores))), 4)


async def run_backtest(
    session: AsyncSession, *, dataset_version: str, user: AppUser,
    baseline_strategy_version: int | None = None, candidate_strategy_version: int | None = None,
    feature_mode: str = "recomputed", limit: int = 3000,
) -> dict[str, Any]:
    """带标签样本回测：对比新旧策略的动作分布、误报与漏报。"""
    if feature_mode not in ("recomputed", "snapshot"):
        raise ValidationFailure("featureMode 必须是 recomputed 或 snapshot")

    async def _load(version: int | None) -> tuple[dict[str, Any], list[dict[str, Any]], int | None]:
        if version is None:
            active = await strategy_service.get_active(session)
            if active is None:
                return merged_policy(None), [], None
            return merged_policy(active.config), active.rules_snapshot or [], active.version
        row = (
            await session.execute(select(StrategyVersion).where(StrategyVersion.version == version))
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"策略版本不存在: {version}")
        return merged_policy(row.config), row.rules_snapshot or [], row.version

    base_policy, base_rules, base_ver = await _load(baseline_strategy_version)
    cand_policy, cand_rules, cand_ver = await _load(candidate_strategy_version)

    samples = (
        await session.execute(
            select(DatasetSample).where(DatasetSample.dataset_version == dataset_version).limit(limit)
        )
    ).scalars().all()
    if not samples:
        raise NotFound(f"数据集 {dataset_version} 中没有样本，请先执行数据生成脚本")

    engine = get_feature_engine()
    model = get_model_runtime()

    records: list[dict[str, Any]] = []
    base_scores: list[float] = []
    cand_scores: list[float] = []
    y_true: list[int] = []
    base_actions: list[int] = []
    cand_actions: list[int] = []
    base_dist: dict[str, int] = {}
    cand_dist: dict[str, int] = {}
    changes = 0
    by_scenario: dict[str, dict[str, Any]] = {}

    for sample in samples:
        payload = sample.features.get("__event__") if isinstance(sample.features, dict) else None
        try:
            if feature_mode == "snapshot" and isinstance(sample.features, dict):
                values = {k: v for k, v in sample.features.items() if not k.startswith("__")}
                validity: dict[str, str] = {}
            else:
                if not payload:
                    continue
                event = parse_event(payload)
                ctx = _ctx_from_payload(event, "backtest")
                snap = await engine.recompute(ctx)
                values = dict(snap.values)
                values.update({
                    "event_type": str(event.event_type), "user_id": event.user_id,
                    "environment": "backtest", "quantity": int(payload.get("quantity") or 0),
                })
                validity = snap.validity
            model_pred = model.predict(values, explain=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("回测样本 %s 计算失败: %s", sample.sample_key, exc)
            continue

        list_stub = type("L", (), {
            "black_hit": False, "white_hit": False, "gray_hit": False,
            "gray_hit_count": int(values.get("gray_list_hit_cnt") or 0),
            "hits": [], "to_dict": lambda self: {"hits": []},
        })()

        def _apply(rules: list[dict[str, Any]], policy: dict[str, Any]) -> Any:
            hits = []
            for rule in rules:
                if not rule.get("enabled") or rule.get("retired"):
                    continue
                if rule.get("scenario") not in (sample.event_type, "all"):
                    continue
                try:
                    if evaluate(rule["condition"], values):
                        hits.append(RuleHit(
                            rule_id=int(rule["id"]), code=rule["code"], name=rule["name"],
                            scenario=rule["scenario"], score=int(rule["score"]),
                            severity=rule.get("severity", "medium"), condition=rule["condition"],
                            condition_expr=rule.get("condition_expr") or "", description=None,
                            actual_values={}, reason="", version=1,
                        ))
                except Exception:  # noqa: BLE001
                    continue
            return arbitrate(
                event_type=sample.event_type, lists=list_stub, rule_hits=hits,
                model=model_pred, policy=policy, challenge_round=0, challenge_available=True,
            )

        base = _apply(base_rules, base_policy)
        cand = _apply(cand_rules, cand_policy)

        y_true.append(int(sample.label))
        base_scores.append(base.final_score)
        cand_scores.append(cand.final_score)
        # 回测口径：把 Review/Challenge 也视为「需要处置」的正向判定，衡量拦截召回
        base_actions.append(1 if base.decision in ("Reject", "Review", "Challenge") else 0)
        cand_actions.append(1 if cand.decision in ("Reject", "Review", "Challenge") else 0)
        base_dist[base.decision] = base_dist.get(base.decision, 0) + 1
        cand_dist[cand.decision] = cand_dist.get(cand.decision, 0) + 1
        if base.decision != cand.decision:
            changes += 1

        bucket = by_scenario.setdefault(
            sample.scenario_tag,
            {"label": [], "base": [], "cand": [], "baseScore": [], "candScore": []},
        )
        bucket["label"].append(int(sample.label))
        bucket["base"].append(base_actions[-1])
        bucket["cand"].append(cand_actions[-1])
        bucket["baseScore"].append(base.final_score)
        bucket["candScore"].append(cand.final_score)

        records.append({
            "sampleKey": sample.sample_key, "eventId": sample.event_id, "label": int(sample.label),
            "scenarioTag": sample.scenario_tag,
            "baseline": {"decision": base.decision, "score": base.final_score},
            "candidate": {"decision": cand.decision, "score": cand.final_score},
            "changed": base.decision != cand.decision,
        })

    if not records:
        raise ValidationFailure("回测没有产生任何有效样本，请检查数据集与特征模式")

    report = {
        "baseline": {
            "strategyVersion": base_ver, **_metrics(y_true, base_actions),
            "prAuc": _pr_auc(y_true, base_scores), "actionDistribution": base_dist,
        },
        "candidate": {
            "strategyVersion": cand_ver, **_metrics(y_true, cand_actions),
            "prAuc": _pr_auc(y_true, cand_scores), "actionDistribution": cand_dist,
        },
        "delta": {
            "actionChanges": changes,
            "actionChangeRate": round(changes / len(records), 4),
            "precision": round(
                _metrics(y_true, cand_actions)["precision"] - _metrics(y_true, base_actions)["precision"], 4
            ),
            "recall": round(
                _metrics(y_true, cand_actions)["recall"] - _metrics(y_true, base_actions)["recall"], 4
            ),
        },
        "byScenario": {
            k: {"sampleCount": len(v["label"]), "positives": int(sum(v["label"])),
                "baseline": _metrics(v["label"], v["base"]), "candidate": _metrics(v["label"], v["cand"]),
                "baselinePrAuc": _pr_auc(v["label"], v["baseScore"]),
                "candidatePrAuc": _pr_auc(v["label"], v["candScore"])}
            for k, v in by_scenario.items()
        },
        "featureMode": feature_mode,
        "datasetVersion": dataset_version,
        "metricNote": (
            "回测中的「正向判定」包含 Reject/Review/Challenge，用于衡量风险召回；"
            "误报为 label=0 却被判为需要处置的样本。合成数据上的指标不代表生产效果。"
        ),
        "samples": records[:300],
    }

    run = BacktestRun(
        run_no=f"BT{utcnow():%Y%m%d%H%M%S}{secrets.token_hex(2).upper()}",
        dataset_version=dataset_version,
        baseline_strategy_version=base_ver, candidate_strategy_version=cand_ver,
        feature_mode=feature_mode, sample_count=len(records), status="finished",
        report=report, created_by=user.display_name, finished_at=utcnow(),
    )
    session.add(run)
    await session.flush()
    return {"runNo": run.run_no, "datasetVersion": dataset_version, "report": report}
