"""电商风控系统 —— 应用入口。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.responses import Response

from app.core.config import settings
from app.core.errors import RiskError
from app.core.logging import setup_logging
from app.core.metrics import dependency_up
from app.core.timeutil import utcnow

logger = logging.getLogger("risk.main")

DESCRIPTION = """
面向电商业务的实时风险控制系统。

- 覆盖羊毛党刷券、黄牛囤货、虚假交易刷单、恶意退款四类风险场景
- 五类事件接入：login / coupon_receive / order_create / order_pay / after_sale_apply
- 名单 → 实时特征 → 规则与模型双引擎 → 四类仲裁（Pass/Challenge/Review/Reject）
- 案件工作台、关联图谱、审计哈希链、仿真与回测
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    logger.info("启动 %s env=%s", settings.app_name, settings.app_env)
    workers: list = []
    try:
        from app.core.db import db_healthy
        from app.core.redis_client import redis_healthy

        dependency_up.labels(dependency="postgres").set(1 if await db_healthy() else 0)
        dependency_up.labels(dependency="redis").set(1 if await redis_healthy() else 0)
        if settings.graph_enabled:
            from app.core.neo4j_client import ensure_constraints, neo4j_healthy

            ok = await neo4j_healthy()
            dependency_up.labels(dependency="neo4j").set(1 if ok else 0)
            if ok:
                await ensure_constraints()
    except Exception:  # noqa: BLE001
        logger.exception("启动自检失败（服务继续启动，健康检查接口会如实反映）")

    if settings.kafka_enabled:
        try:
            from app.workers.consumer import start_workers

            workers = await start_workers()
            logger.info("已启动 %s 个后台 worker", len(workers))
        except Exception:  # noqa: BLE001
            logger.exception("后台 worker 启动失败，异步投递将由 Outbox 兜底重试")

    from app.engine.model import get_model_runtime

    rt = get_model_runtime()
    logger.info("模型运行时状态: %s", rt.health())

    yield

    for task in workers:
        task.cancel()
    from app.core.db import dispose_engine
    from app.core.neo4j_client import close_driver
    from app.core.redis_client import close_redis

    await close_redis()
    await close_driver()
    await dispose_engine()
    logger.info("已停止")


app = FastAPI(
    title=settings.app_name,
    description=DESCRIPTION,
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_trace_header(request: Request, call_next):
    from app.core.logging import set_trace_id
    import uuid

    tid = request.headers.get("x-trace-id") or f"tr_{uuid.uuid4().hex[:16]}"
    set_trace_id(tid)
    response = await call_next(request)
    response.headers["X-Trace-Id"] = tid
    return response


@app.exception_handler(RiskError)
async def risk_error_handler(request: Request, exc: RiskError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


@app.get("/healthz", tags=["运维"], summary="健康检查（含依赖状态）")
async def healthz() -> dict:
    from app.core.db import db_healthy
    from app.core.redis_client import redis_healthy

    checks: dict[str, str] = {}
    try:
        checks["postgres"] = "up" if await db_healthy() else "down"
    except Exception:  # noqa: BLE001
        checks["postgres"] = "down"
    try:
        checks["redis"] = "up" if await redis_healthy() else "down"
    except Exception:  # noqa: BLE001
        checks["redis"] = "down"
    if settings.graph_enabled:
        try:
            from app.core.neo4j_client import neo4j_healthy

            checks["neo4j"] = "up" if await neo4j_healthy() else "down"
        except Exception:  # noqa: BLE001
            checks["neo4j"] = "down"
    try:
        from app.workers.consumer import kafka_health

        checks["kafka"] = await kafka_health()
    except Exception:  # noqa: BLE001
        checks["kafka"] = "unknown"
    for name, status in checks.items():
        dependency_up.labels(dependency=name).set(1 if status == "up" else 0)

    from app.engine.model import get_model_runtime

    model = get_model_runtime().health()
    overall = "ok" if all(v == "up" for k, v in checks.items() if k != "kafka") else "degraded"
    return {
        "status": overall,
        "app": settings.app_name,
        "env": settings.app_env,
        "time": utcnow().isoformat(),
        "dependencies": checks,
        "model": model,
        "llm": {"configured": settings.llm_configured, "enabled": settings.llm_enabled,
                "model": settings.llm_model if settings.llm_configured else None},
    }


@app.get("/metrics", tags=["运维"], summary="Prometheus 指标")
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def _register_routers() -> None:
    from app.api import (
        routes_admin,
        routes_audit,
        routes_auth,
        routes_business,
        routes_cases,
        routes_challenge,
        routes_events,
        routes_graph,
        routes_lab,
        routes_lists,
        routes_metrics,
        routes_models,
        routes_strategy,
    )

    prefix = settings.api_prefix
    app.include_router(routes_auth.router, prefix=prefix)
    app.include_router(routes_events.router, prefix=prefix)
    app.include_router(routes_cases.router, prefix=prefix)
    app.include_router(routes_strategy.router, prefix=prefix)
    app.include_router(routes_lists.router, prefix=prefix)
    app.include_router(routes_challenge.router, prefix=prefix)
    app.include_router(routes_metrics.router, prefix=prefix)
    app.include_router(routes_graph.router, prefix=prefix)
    app.include_router(routes_lab.router, prefix=prefix)
    app.include_router(routes_models.router, prefix=prefix)
    app.include_router(routes_audit.router, prefix=prefix)
    app.include_router(routes_business.router, prefix=prefix)
    app.include_router(routes_admin.router, prefix=prefix)


_register_routers()
