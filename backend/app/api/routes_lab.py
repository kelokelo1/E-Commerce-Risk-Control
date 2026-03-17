"""仿真测试与策略回测接口。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, DbSession, require
from app.core.security import Perm
from app.db.models import AppUser
from app.services import simulation

router = APIRouter(prefix="/lab", tags=["仿真与回测"])


@router.post("/simulate", summary="单事件仿真（隔离命名空间，真实引擎）")
async def simulate(
    payload: dict[str, Any], db: DbSession, user: Annotated[AppUser, Depends(require(Perm.SIMULATE))]
) -> dict:
    event = payload.get("event") or payload
    return await simulation.simulate(
        db, payload=event, user=user, scenario_name=payload.get("scenarioName"),
        strategy_version=payload.get("strategyVersion"),
    )


@router.post("/backtest", summary="带标签样本回测（新旧策略对比）")
async def backtest(
    payload: dict[str, Any], db: DbSession, user: Annotated[AppUser, Depends(require(Perm.BACKTEST))]
) -> dict:
    return await simulation.run_backtest(
        db, dataset_version=payload.get("datasetVersion", simulation.__dict__.get("DEFAULT_DATASET", "ds-demo-v1")),
        user=user,
        baseline_strategy_version=payload.get("baselineStrategyVersion"),
        candidate_strategy_version=payload.get("candidateStrategyVersion"),
        feature_mode=payload.get("featureMode", "recomputed"),
        limit=int(payload.get("limit", 2000)),
    )


@router.get("/backtests", summary="回测历史")
async def backtests(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.BACKTEST))], limit: int = 20
) -> dict:
    from sqlalchemy import select

    from app.core.timeutil import iso
    from app.db.models import BacktestRun

    rows = (
        await db.execute(select(BacktestRun).order_by(BacktestRun.id.desc()).limit(min(limit, 100)))
    ).scalars().all()
    return {
        "items": [
            {
                "id": r.id, "runNo": r.run_no, "datasetVersion": r.dataset_version,
                "baselineStrategyVersion": r.baseline_strategy_version,
                "candidateStrategyVersion": r.candidate_strategy_version,
                "featureMode": r.feature_mode, "sampleCount": r.sample_count, "status": r.status,
                "createdBy": r.created_by, "createdAt": iso(r.created_at),
                "finishedAt": iso(r.finished_at), "report": r.report,
            }
            for r in rows
        ]
    }


@router.get("/simulations", summary="仿真运行历史")
async def simulations(
    db: DbSession, _: Annotated[AppUser, Depends(require(Perm.SIMULATE))], limit: int = 20
) -> dict:
    from sqlalchemy import select

    from app.core.timeutil import iso
    from app.db.models import SimulationRun

    rows = (
        await db.execute(select(SimulationRun).order_by(SimulationRun.id.desc()).limit(min(limit, 100)))
    ).scalars().all()
    return {
        "items": [
            {
                "id": r.id, "runNo": r.run_no, "eventType": r.event_type, "isolated": r.isolated,
                "scenarioName": r.scenario_name, "strategyVersion": r.strategy_version,
                "modelVersion": r.model_version, "createdBy": r.created_by, "createdAt": iso(r.created_at),
                "inputPayload": r.input_payload, "trace": r.trace,
            }
            for r in rows
        ]
    }


@router.get("/templates", summary="仿真用例模板（含四类风险场景正反样本）")
async def templates(_: Annotated[AppUser, Depends(require(Perm.SIMULATE))]) -> dict:
    from app.simulator.scenarios import SIMULATION_TEMPLATES

    return {"items": SIMULATION_TEMPLATES}
