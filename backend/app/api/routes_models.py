"""风险评分模型：训练、评估、注册、发布、回滚、健康检查。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends

from app.api.deps import CurrentUser, DbSession, require
from app.core.audit import write_audit
from app.core.config import settings
from app.core.errors import Conflict, NotFound
from app.core.security import Perm
from app.db.models import AppUser, ModelVersion
from app.engine.model import get_model_runtime

router = APIRouter(prefix="/models", tags=["风险模型"])


@router.get("", summary="模型版本列表")
async def list_models(db: DbSession, _: Annotated[AppUser, Depends(require(Perm.MODEL_READ))]) -> dict:
    from sqlalchemy import select

    from app.core.timeutil import iso

    rows = (await db.execute(select(ModelVersion).order_by(ModelVersion.id.desc()))).scalars().all()
    return {
        "items": [
            {
                "id": m.id, "version": m.version, "algorithm": m.algorithm, "status": m.status,
                "featureVersion": m.feature_version, "datasetVersion": m.dataset_version,
                "trainRows": m.train_rows, "testRows": m.test_rows, "metrics": m.metrics,
                "artifactPath": m.artifact_path, "trainedBy": m.trained_by,
                "trainedAt": iso(m.trained_at), "publishedAt": iso(m.published_at),
                "publishedBy": m.published_by, "notes": m.notes,
                "trainingConfig": m.training_config,
            }
            for m in rows
        ],
        "runtime": get_model_runtime().health(),
        "activeVersion": settings.active_model_version or None,
    }


@router.post("/train", summary="训练风险评分模型（真实训练 + 评估报告）")
async def train(
    payload: dict[str, Any], db: DbSession, user: Annotated[AppUser, Depends(require(Perm.MODEL_WRITE))]
) -> dict:
    from app.ml.train import train_model

    return await train_model(
        db, dataset_version=payload.get("datasetVersion", "ds-demo-v1"),
        user=user, algorithm=payload.get("algorithm", "hist_gradient_boosting"),
        test_size=float(payload.get("testSize", 0.3)), random_state=int(payload.get("randomState", 42)),
    )


@router.post("/{version}/publish", summary="发布模型版本（生效并留痕）")
async def publish(
    version: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.MODEL_PUBLISH))]
) -> dict:
    from sqlalchemy import select

    from app.core.timeutil import utcnow

    row = (await db.execute(select(ModelVersion).where(ModelVersion.version == version))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"模型版本不存在: {version}")
    previous = (
        await db.execute(select(ModelVersion).where(ModelVersion.status == "published"))
    ).scalars().all()
    for old in previous:
        old.status = "ready"
    row.status = "published"
    row.published_at = utcnow()
    row.published_by = user.display_name
    runtime = get_model_runtime()
    if not runtime.load(version):
        raise Conflict(f"模型产物加载失败，拒绝发布：{runtime.load_error}")
    await write_audit(
        db, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="model_publish", object_type="model_version", object_id=version,
        before={"published": [p.version for p in previous]}, after={"published": version},
        reason="发布风险评分模型版本",
    )
    return {"version": version, "status": "published", "runtime": runtime.health()}


@router.post("/{version}/rollback", summary="回滚模型版本")
async def rollback_model(
    version: str, db: DbSession, user: Annotated[AppUser, Depends(require(Perm.MODEL_PUBLISH))]
) -> dict:
    return await publish(version, db, user)


@router.get("/health", summary="模型运行时健康检查")
async def health(_: Annotated[AppUser, Depends(require(Perm.MODEL_READ))]) -> dict:
    return get_model_runtime().health()


@router.get("/{version}", summary="模型版本详情")
async def detail(
    version: str, db: DbSession, _: Annotated[AppUser, Depends(require(Perm.MODEL_READ))]
) -> dict:
    from sqlalchemy import select

    from app.core.timeutil import iso

    row = (await db.execute(select(ModelVersion).where(ModelVersion.version == version))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"模型版本不存在: {version}")
    artifact = settings.model_path / version
    files = sorted(p.name for p in artifact.glob("*")) if artifact.exists() else []
    return {
        "version": row.version, "algorithm": row.algorithm, "status": row.status,
        "featureVersion": row.feature_version, "datasetVersion": row.dataset_version,
        "trainRows": row.train_rows, "testRows": row.test_rows, "metrics": row.metrics,
        "trainingConfig": row.training_config, "artifactPath": row.artifact_path,
        "artifactFiles": files, "trainedBy": row.trained_by, "trainedAt": iso(row.trained_at),
        "publishedAt": iso(row.published_at), "notes": row.notes,
    }


@router.get("/{version}/report", summary="模型评估报告")
async def report(
    version: str, _: Annotated[AppUser, Depends(require(Perm.MODEL_READ))]
) -> dict:
    import json

    path = settings.model_path / version / "metrics.json"
    if not path.exists():
        raise NotFound(f"模型 {version} 没有评估报告文件")
    return json.loads(path.read_text("utf-8"))
