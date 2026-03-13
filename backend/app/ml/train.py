"""风险评分模型训练、评估与注册。

真实训练真实评估：不使用固定随机分或手写伪预测（PRD FR-06）。
"""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime
from typing import Any

import joblib
import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.core.config import settings
from app.core.jsonutil import json_safe
from app.core.errors import ValidationFailure
from app.core.timeutil import utcnow
from app.db.models import AppUser, ModelVersion
from app.ml.dataset import load_dataset

logger = logging.getLogger("risk.ml.train")

ALGORITHMS = ("hist_gradient_boosting", "gradient_boosting", "logistic_regression", "random_forest")


def _build_estimator(algorithm: str, *, random_state: int) -> Any:
    from sklearn.ensemble import GradientBoostingClassifier, HistGradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    if algorithm == "hist_gradient_boosting":
        return HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.08, max_depth=5, min_samples_leaf=8,
            l2_regularization=0.5, random_state=random_state,
        )
    if algorithm == "gradient_boosting":
        return GradientBoostingClassifier(
            n_estimators=200, learning_rate=0.08, max_depth=4, min_samples_leaf=5,
            random_state=random_state,
        )
    if algorithm == "random_forest":
        return RandomForestClassifier(
            n_estimators=300, max_depth=10, min_samples_leaf=3, class_weight="balanced_subsample",
            random_state=random_state, n_jobs=-1,
        )
    if algorithm == "logistic_regression":
        return Pipeline([
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=2000, class_weight="balanced", C=0.5)),
        ])
    raise ValidationFailure(f"不支持的算法: {algorithm}，可选：{ALGORITHMS}")


def _evaluate(model: Any, x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    from sklearn.metrics import (
        average_precision_score,
        confusion_matrix,
        f1_score,
        precision_score,
        recall_score,
        roc_auc_score,
    )

    if x.size == 0:
        return {"sampleCount": 0, "note": "没有测试样本"}
    proba = model.predict_proba(x)[:, 1]
    pred = (proba >= 0.5).astype(int)
    cm = confusion_matrix(y, pred, labels=[0, 1]) if len(set(y.tolist())) > 0 else np.zeros((2, 2))
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))
    out = {
        "sampleCount": int(x.shape[0]),
        "positives": int((y == 1).sum()),
        "negatives": int((y == 0).sum()),
        "confusionMatrix": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "precision": round(float(precision_score(y, pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y, pred, zero_division=0)), 4),
        "f1": round(float(f1_score(y, pred, zero_division=0)), 4),
        "threshold": 0.5,
    }
    try:
        out["prAuc"] = round(float(average_precision_score(y, proba)), 4)
    except Exception:  # noqa: BLE001
        out["prAuc"] = None
    try:
        out["rocAuc"] = round(float(roc_auc_score(y, proba)), 4)
    except Exception:  # noqa: BLE001
        out["rocAuc"] = None
    return out


def _per_scenario(model: Any, x: np.ndarray, y: np.ndarray, scenarios: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    arr = np.asarray(scenarios)
    for tag in sorted(set(scenarios)):
        mask = arr == tag
        if mask.sum() == 0:
            continue
        sub_x, sub_y = x[mask], y[mask]
        metrics = _evaluate(model, sub_x, sub_y)
        metrics["labelDistribution"] = {
            "positive": int((sub_y == 1).sum()), "negative": int((sub_y == 0).sum())
        }
        out[tag] = metrics
    return out


async def train_model(
    session: AsyncSession,
    *,
    dataset_version: str,
    user: AppUser,
    algorithm: str = "hist_gradient_boosting",
    test_size: float = 0.3,
    random_state: int = 42,
) -> dict[str, Any]:
    if algorithm not in ALGORITHMS:
        raise ValidationFailure(f"不支持的算法: {algorithm}")
    if not (0.1 <= test_size <= 0.6):
        raise ValidationFailure("testSize 必须在 0.1-0.6 之间")

    started = time.perf_counter()
    ds = await load_dataset(session, dataset_version, test_ratio=test_size)
    if ds.x_train.shape[0] == 0:
        raise ValidationFailure("训练集为空，无法训练模型")
    if len(set(ds.y_train.tolist())) < 2:
        raise ValidationFailure(
            "训练集只包含单一类别，无法训练模型；请检查数据集标签分布"
        )

    logger.info("开始训练 dataset=%s rows=%s", dataset_version, ds.rows)
    model = _build_estimator(algorithm, random_state=random_state)
    model.fit(ds.x_train, ds.y_train)

    train_metrics = _evaluate(model, ds.x_train, ds.y_train)
    test_metrics = _evaluate(model, ds.x_test, ds.y_test)
    per_scenario = _per_scenario(model, ds.x_test, ds.y_test, ds.scenario_test)

    # 全局特征重要性（置换重要性，适用于任意模型类型）
    global_importance: dict[str, float] = {}
    try:
        from sklearn.inspection import permutation_importance

        if ds.x_test.shape[0] >= 10 and len(set(ds.y_test.tolist())) > 1:
            result = permutation_importance(
                model, ds.x_test, ds.y_test, n_repeats=5, random_state=random_state, n_jobs=-1
            )
            global_importance = {
                name: round(float(imp), 6)
                for name, imp in zip(ds.feature_names, result.importances_mean, strict=True)
            }
        elif hasattr(model, "feature_importances_"):
            global_importance = {
                name: round(float(imp), 6)
                for name, imp in zip(ds.feature_names, model.feature_importances_, strict=True)
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning("特征重要性计算失败: %s", exc)

    version = f"m{utcnow():%Y%m%d%H%M%S}"
    artifact_dir = settings.model_path / version
    artifact_dir.mkdir(parents=True, exist_ok=True)
    baseline = ds.baseline
    joblib.dump({"model": model, "baseline": baseline, "feature_names": ds.feature_names},
                artifact_dir / "model.joblib")

    def _jsonable(obj: Any) -> Any:
        """转成可安全写入 JSONB 的结构（NaN / Infinity → null，见 app.core.jsonutil）。"""
        return json_safe(obj)

    training_config = {
        "algorithm": algorithm,
        "testSize": test_size,
        "randomState": random_state,
        "split": ds.split_note,
        "featureVersion": __import__("app.engine.feature_spec", fromlist=["load_dictionary"]).load_dictionary().version,
    }
    metrics = {
        "datasetVersion": dataset_version,
        "train": train_metrics,
        "test": test_metrics,
        "byScenario": per_scenario,
        "globalImportance": dict(
            sorted(global_importance.items(), key=lambda kv: -kv[1])[:20]
        ),
        "dataProfile": {
            "rows": ds.rows, "positives": ds.positives, "negatives": ds.negatives,
            "trainUsers": len(ds.train_users), "testUsers": len(ds.test_users),
            "positiveRate": round(ds.positives / ds.rows, 4) if ds.rows else None,
        },
        "disclaimer": (
            "以上指标基于合成演示数据；合成数据上的表现不代表生产环境效果。"
            "阈值 0.5 下的精确率/召回率需结合真实误报成本再行校准。"
        ),
        "trainedAt": utcnow().isoformat(),
        "durationSeconds": round(time.perf_counter() - started, 3),
    }
    (artifact_dir / "metrics.json").write_text(json.dumps(_jsonable(metrics), ensure_ascii=False, indent=2), "utf-8")
    (artifact_dir / "metadata.json").write_text(
        json.dumps(
            _jsonable({
                "version": version, "algorithm": algorithm,
                "feature_version": training_config["featureVersion"],
                "dataset_version": dataset_version,
                "feature_names": ds.feature_names,
                "global_importance": global_importance,
                "metrics": metrics,
                "split_note": ds.split_note,
            }),
            ensure_ascii=False, indent=2,
        ),
        "utf-8",
    )

    row = ModelVersion(
        version=version, algorithm=algorithm, status="ready",
        feature_version=str(training_config["featureVersion"]), dataset_version=dataset_version,
        train_rows=int(ds.x_train.shape[0]), test_rows=int(ds.x_test.shape[0]),
        metrics=_jsonable(metrics), training_config=_jsonable(training_config),
        artifact_path=str(artifact_dir), trained_by=user.display_name, trained_at=utcnow(),
        notes=f"测试集样本 {test_metrics.get('sampleCount')}，F1={test_metrics.get('f1')}，PR-AUC={test_metrics.get('prAuc')}",
    )
    session.add(row)
    await session.flush()
    await write_audit(
        session, actor_id=user.id, actor_name=user.display_name, actor_role=user.role,
        action="model_train", object_type="model_version", object_id=version,
        after={"algorithm": algorithm, "datasetVersion": dataset_version,
               "testMetrics": test_metrics, "artifactPath": str(artifact_dir)},
        reason="训练风险评分模型",
    )
    return {
        "version": version,
        "algorithm": algorithm,
        "artifactPath": str(artifact_dir),
        "trainRows": int(ds.x_train.shape[0]),
        "testRows": int(ds.x_test.shape[0]),
        "metrics": _jsonable(metrics),
        "splitNote": ds.split_note,
    }
