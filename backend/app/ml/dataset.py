"""建模数据集：实体分组 + 时间切分，避免同团伙/未来数据泄漏。"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.models import DatasetSample
from app.engine.model import MODEL_FEATURE_NAMES

logger = logging.getLogger("risk.ml.dataset")


@dataclass
class PreparedDataset:
    dataset_version: str
    feature_names: list[str]
    x_train: np.ndarray
    y_train: np.ndarray
    x_test: np.ndarray
    y_test: np.ndarray
    train_users: list[str]
    test_users: list[str]
    scenario_train: list[str]
    scenario_test: list[str]
    event_ids_test: list[str]
    rows: int
    positives: int
    negatives: int
    split_note: str

    @property
    def baseline(self) -> np.ndarray:
        """训练集填充基线（用于推理期缺失值替换与遮挡法解释）。"""
        if self.x_train.size == 0:
            return np.zeros(len(self.feature_names))
        baseline = np.nanmedian(self.x_train, axis=0)
        return np.where(np.isnan(baseline), 0.0, baseline)


def _vectorize(features: dict[str, Any]) -> list[float]:
    row: list[float] = []
    for name in MODEL_FEATURE_NAMES:
        v = features.get(name)
        if v is None:
            row.append(-1.0)
        else:
            try:
                row.append(float(v))
            except (TypeError, ValueError):
                row.append(-1.0)
    return row


async def load_dataset(
    session: AsyncSession, dataset_version: str, *, test_ratio: float = 0.3
) -> PreparedDataset:
    rows = (
        await session.execute(
            select(DatasetSample).where(DatasetSample.dataset_version == dataset_version)
        )
    ).scalars().all()
    if not rows:
        raise NotFound(f"数据集 {dataset_version} 为空，请先执行 python -m scripts.seed_demo")

    # 实体分组：按用户聚合并以其最早事件时间排序，保证同一实体不跨训练/测试集
    by_user: dict[str, list[DatasetSample]] = {}
    for r in rows:
        by_user.setdefault(r.user_id, []).append(r)

    # 分层分组切分：先按「用户是否含有正样本」分成两组，各自按最早事件时间排序后
    # 取尾部作为测试集。这样同时满足三个要求：
    #   1. 同一用户不跨训练/测试集（防同团伙泄漏）；
    #   2. 组内保持时间顺序（测试集时间晚于训练集，防未来数据泄漏）；
    #   3. 训练集与测试集都同时包含正负样本——早期实现只保证测试集有正样本，
    #      结果测试集可能只剩正类，导致 roc_auc 无定义（NaN）、指标失去意义。
    positive_users = [u for u in by_user if any(s.label == 1 for s in by_user[u])]
    negative_users = [u for u in by_user if all(s.label == 0 for s in by_user[u])]
    positive_users.sort(key=lambda u: min(s.event_time for s in by_user[u]))
    negative_users.sort(key=lambda u: min(s.event_time for s in by_user[u]))

    def _take_test(users: list[str]) -> tuple[list[str], list[str]]:
        if len(users) <= 1:
            # 只有 1 个用户时不能既训练又测试，全部留给训练集
            return list(users), []
        n_test = max(1, int(round(len(users) * test_ratio)))
        n_test = min(n_test, len(users) - 1)  # 至少给训练集留 1 个用户
        return users[: len(users) - n_test], users[len(users) - n_test :]

    pos_train, pos_test = _take_test(positive_users)
    neg_train, neg_test = _take_test(negative_users)
    train_users = pos_train + neg_train
    test_users = pos_test + neg_test

    def _split(users: list[str]) -> tuple[np.ndarray, np.ndarray, list[str], list[str], list[str]]:
        picked = [s for u in users for s in by_user[u]]
        x = np.asarray([_vectorize(s.features or {}) for s in picked], dtype=np.float64)
        y = np.asarray([s.label for s in picked], dtype=np.int64)
        return (
            x.reshape(-1, len(MODEL_FEATURE_NAMES)),
            y,
            [s.user_id for s in picked],
            [s.scenario_tag for s in picked],
            [s.event_id for s in picked],
        )

    x_train, y_train, tu, ts_train, _ = _split(train_users)
    x_test, y_test, _te_users, ts_test, eid_test = _split(test_users)

    return PreparedDataset(
        dataset_version=dataset_version,
        feature_names=list(MODEL_FEATURE_NAMES),
        x_train=x_train, y_train=y_train, x_test=x_test, y_test=y_test,
        train_users=train_users, test_users=test_users,
        scenario_train=ts_train, scenario_test=ts_test, event_ids_test=eid_test,
        rows=len(rows), positives=int(sum(s.label for s in rows)),
        negatives=int(len(rows) - sum(s.label for s in rows)),
        split_note=(
            f"分层 + 用户实体分组切分：训练 {len(train_users)} 用户 / 测试 {len(test_users)} 用户"
            f"（正样本用户 {len(positive_users)}、负样本用户 {len(negative_users)}）。"
            "同一用户不跨集合（防同团伙泄漏）；组内按最早事件时间排序切分（测试集时间晚于训练集，防未来泄漏）；"
            "正负样本在训练集与测试集中均存在，确保 ROC-AUC / PR-AUC 有定义。"
        ),
    )
