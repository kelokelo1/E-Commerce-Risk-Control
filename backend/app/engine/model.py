"""风险评分模型运行时：真实训练产物加载、推理与可核查解释。

未发布模型时状态为 not_published，modelScore 返回 null——不伪造分数、
不用规则结果冒充模型输出（PRD FR-06）。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import joblib
import numpy as np

from app.core.config import settings
from app.core.metrics import model_latency
from app.engine.feature_spec import load_dictionary

logger = logging.getLogger("risk.model")

MODEL_FEATURE_NAMES: tuple[str, ...] = (
    "user_coupon_cnt_1h",
    "user_coupon_cnt_24h",
    "user_order_cnt_1h",
    "user_order_cnt_24h",
    "user_pay_cnt_1h",
    "user_order_amount_24h",
    "user_refund_apply_cnt_24h",
    "user_refund_apply_cnt_30d",
    "user_refund_amount_30d",
    "user_fail_login_cnt_1h",
    "device_user_cnt_24h",
    "device_user_cnt_7d",
    "device_event_cnt_10m",
    "device_order_cnt_1h",
    "device_coupon_cnt_1h",
    "device_coupon_user_cnt_1h",
    "device_env_risk_score",
    "device_new_flag",
    "ip_user_cnt_24h",
    "ip_event_cnt_10m",
    "ip_coupon_cnt_1h",
    "ip_order_cnt_1h",
    "ip_register_user_cnt_30d",
    "ip_risk_flag",
    "phone_refund_apply_cnt_24h",
    "phone_order_cnt_24h",
    "phone_refund_apply_rate_24h",
    "phone_refund_success_rate_30d",
    "address_user_cnt_30d",
    "address_order_cnt_30d",
    "address_refund_cnt_30d",
    "address_high_value_refund_cnt_30d",
    "account_age_days",
    "user_case_history_cnt",
    "user_refund_apply_rate_30d",
    "gray_list_hit_cnt",
    "event_amount",
    "event_hour_of_day",
)

# 允许在流水线中实时取到的字段（比率型或资料型可能为 null）
NULLABLE_DEFAULT = -1.0


@dataclass
class ModelPrediction:
    status: str                       # ok | not_published | error | disabled
    score: float | None
    version: str | None
    feature_version: str
    explanation: list[dict[str, Any]] = field(default_factory=list)
    duration_ms: float = 0.0
    error: str | None = None
    imputed_features: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "score": round(self.score, 2) if self.score is not None else None,
            "version": self.version,
            "featureVersion": self.feature_version,
            "explanation": self.explanation,
            "durationMs": round(self.duration_ms, 3),
            "error": self.error,
            "imputedFeatures": self.imputed_features,
            "imputationNote": (
                "以下特征在本次推理中缺失，已用训练集基线（中位数）填充："
                + "、".join(self.imputed_features)
            ) if self.imputed_features else None,
        }


def vectorize(values: dict[str, Any], baseline: np.ndarray | None = None) -> tuple[np.ndarray, list[str]]:
    """把特征字典转成模型输入向量。

    缺失特征用**训练集基线（中位数）**填充，而不是常量 -1。
    原因：训练数据里的特征都是完整的，模型从未见过 -1；把缺失值编码成 -1 相当于
    让模型对分布外的输入做外推，实测会给"没有档案的新账号"输出 99.9 这种极端分数。
    用训练基线填充后，缺失信息对模型是"中性"的，最终分数由可解释的规则决定。
    返回 (向量, 被填充的特征名列表)，被填充的字段会在决策证据中如实标注。
    """
    row: list[float] = []
    imputed: list[str] = []
    for idx, name in enumerate(MODEL_FEATURE_NAMES):
        v = values.get(name)
        num: float | None
        if v is None:
            num = None
        else:
            try:
                num = float(v)
            except (TypeError, ValueError):
                num = None
        if num is None or not np.isfinite(num):
            num = float(baseline[idx]) if baseline is not None and idx < len(baseline) else NULLABLE_DEFAULT
            imputed.append(name)
        row.append(num)
    return np.asarray([row], dtype=np.float64), imputed


class ModelRuntime:
    """进程内模型缓存。加载失败必须显式暴露，不静默降级。"""

    def __init__(self) -> None:
        self._model: Any = None
        self._meta: dict[str, Any] = {}
        self._loaded_version: str | None = None
        self._baseline: np.ndarray | None = None
        self._load_error: str | None = None

    @property
    def loaded_version(self) -> str | None:
        return self._loaded_version

    @property
    def load_error(self) -> str | None:
        return self._load_error

    def load(self, version: str) -> bool:
        path = settings.model_path / version / "model.joblib"
        meta_path = settings.model_path / version / "metadata.json"
        if not path.exists():
            self._load_error = f"模型产物不存在: {path}"
            logger.error(self._load_error)
            return False
        try:
            payload = joblib.load(path)
            self._model = payload["model"] if isinstance(payload, dict) else payload
            self._baseline = (
                np.asarray(payload["baseline"], dtype=np.float64)
                if isinstance(payload, dict) and payload.get("baseline") is not None
                else None
            )
            self._meta = json.loads(meta_path.read_text("utf-8")) if meta_path.exists() else {}
            self._loaded_version = version
            self._load_error = None
            logger.info("模型已加载: %s (%s)", version, self._meta.get("algorithm"))
            return True
        except Exception as exc:  # noqa: BLE001
            self._load_error = f"模型加载失败: {exc}"
            self._model = None
            self._loaded_version = None
            logger.exception("模型加载失败 %s", version)
            return False

    def unload(self) -> None:
        self._model = None
        self._loaded_version = None
        self._meta = {}

    def predict(self, values: dict[str, Any], *, explain: bool = True, top_k: int = 6) -> ModelPrediction:
        feature_version = load_dictionary().version
        if self._model is None:
            return ModelPrediction(
                status="not_published",
                score=None,
                version=None,
                feature_version=feature_version,
                error=self._load_error or "尚未发布风险评分模型",
            )
        started = time.perf_counter()
        try:
            x, imputed = vectorize(values, self._baseline)
            proba = float(self._model.predict_proba(x)[0][1])
            score = max(0.0, min(100.0, proba * 100.0))
            explanation: list[dict[str, Any]] = []
            if explain:
                explanation = self._explain(x, score, top_k=top_k)
            duration = (time.perf_counter() - started) * 1000
            model_latency.observe(duration / 1000)
            return ModelPrediction(
                status="ok",
                score=score,
                version=self._loaded_version,
                feature_version=feature_version,
                explanation=explanation,
                duration_ms=duration,
                imputed_features=imputed,
            )
        except Exception as exc:  # noqa: BLE001
            duration = (time.perf_counter() - started) * 1000
            logger.exception("模型推理失败")
            return ModelPrediction(
                status="error",
                score=None,
                version=self._loaded_version,
                feature_version=feature_version,
                duration_ms=duration,
                error=str(exc),
            )

    def _explain(self, x: np.ndarray, base_score: float, *, top_k: int) -> list[dict[str, Any]]:
        """遮挡法局部解释：把单个特征替换为训练集基线值，观察预测概率变化。

        不依赖具体模型类型，贡献方向与幅度均可由原始特征值复核。
        """
        importance = self._meta.get("global_importance") or {}
        ranked = sorted(
            range(len(MODEL_FEATURE_NAMES)),
            key=lambda i: -float(importance.get(MODEL_FEATURE_NAMES[i], 0.0)),
        )[:top_k]
        baseline = self._baseline
        if baseline is None:
            baseline = np.zeros_like(x[0])
        out: list[dict[str, Any]] = []
        for i in ranked:
            perturbed = x.copy()
            perturbed[0, i] = baseline[i]
            try:
                p = float(self._model.predict_proba(perturbed)[0][1]) * 100.0
            except Exception:  # noqa: BLE001
                continue
            out.append(
                {
                    "feature": MODEL_FEATURE_NAMES[i],
                    "value": float(x[0, i]),
                    "baseline": float(baseline[i]),
                    "contribution": round(base_score - p, 4),
                    "globalImportance": round(float(importance.get(MODEL_FEATURE_NAMES[i], 0.0)), 6),
                }
            )
        out.sort(key=lambda d: -abs(d["contribution"]))
        return out

    def health(self) -> dict[str, Any]:
        return {
            "loaded": self._model is not None,
            "version": self._loaded_version,
            "algorithm": self._meta.get("algorithm"),
            "featureVersion": self._meta.get("feature_version"),
            "metricsAvailable": bool(self._meta.get("metrics")),
            "loadError": self._load_error,
        }

    def artifact_dir(self, version: str) -> Path:
        return settings.model_path / version


_runtime: ModelRuntime | None = None


def get_model_runtime() -> ModelRuntime:
    global _runtime
    if _runtime is None:
        _runtime = ModelRuntime()
        if settings.active_model_version:
            _runtime.load(settings.active_model_version)
    return _runtime
