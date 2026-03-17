"""训练并发布风险评分模型（一条命令完成，供快速开始流程使用）。

用法：
    python -m scripts.train_and_publish
    python -m scripts.train_and_publish --algorithm gradient_boosting --dataset ds-demo-v1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text

from app.core.db import session_scope
from app.core.timeutil import utcnow
from app.db.models import AppUser, ModelVersion
from app.engine.model import get_model_runtime
from app.ml.train import train_model


async def main(dataset: str, algorithm: str, test_size: float, random_state: int) -> None:
    async with session_scope() as session:
        admin = (
            await session.execute(select(AppUser).where(AppUser.username == "admin"))
        ).scalar_one_or_none()
        if admin is None:
            print("!! 未找到 admin 账号，请先执行 python -m scripts.seed_demo", file=sys.stderr)
            raise SystemExit(1)

        result = await train_model(
            session, dataset_version=dataset, user=admin, algorithm=algorithm,
            test_size=test_size, random_state=random_state,
        )
        version = result["version"]
        metrics = result["metrics"]
        print(f">>> 训练完成 {version}（{algorithm}）")
        print(f"    训练样本 {result['trainRows']} / 测试样本 {result['testRows']}")
        print(f"    测试集 precision={metrics['test'].get('precision')} recall={metrics['test'].get('recall')} "
              f"f1={metrics['test'].get('f1')} PR-AUC={metrics['test'].get('prAuc')}")

        # 发布：把该版本置为 published，其余降级为 ready
        await session.execute(text("UPDATE model_versions SET status='ready' WHERE status='published'"))
        row = (
            await session.execute(select(ModelVersion).where(ModelVersion.version == version))
        ).scalar_one()
        row.status = "published"
        row.published_at = utcnow()
        row.published_by = admin.display_name

    runtime = get_model_runtime()
    if not runtime.load(version):
        print(f"!! 模型加载失败：{runtime.load_error}", file=sys.stderr)
        raise SystemExit(1)
    print(f">>> 已发布并加载：{version}")
    print(">>> 记得把 ACTIVE_MODEL_VERSION 写入 .env，服务重启后会自动加载该版本")
    print(json.dumps(runtime.health(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="ds-demo-v1")
    ap.add_argument("--algorithm", default="hist_gradient_boosting")
    ap.add_argument("--test-size", type=float, default=0.3)
    ap.add_argument("--random-state", type=int, default=42)
    args = ap.parse_args()
    asyncio.run(main(args.dataset, args.algorithm, args.test_size, args.random_state))
