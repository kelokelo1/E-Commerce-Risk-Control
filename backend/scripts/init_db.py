"""数据库初始化：建表、授权、审计表权限收紧与防篡改触发器。

用法：
    python -m scripts.init_db          # 建表 + 授权（幂等）
    python -m scripts.init_db --drop   # 先删表再重建（危险，仅演示环境）
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.db.base import Base
from app.db import models  # noqa: F401 - 触发模型注册

INCREMENTAL_MIGRATIONS = (
    "ALTER TABLE challenges ADD COLUMN IF NOT EXISTS delivery_status VARCHAR(16) NOT NULL DEFAULT 'queued'",
    "ALTER TABLE challenges ADD COLUMN IF NOT EXISTS delivery_error TEXT",
    "ALTER TABLE challenges ADD COLUMN IF NOT EXISTS delivery_attempts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE challenges ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_challenges_delivery_status ON challenges (delivery_status)",
)

AUDIT_GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION risk_audit_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '审计日志为追加写，禁止 % 操作（表 audit_logs）', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""

AUDIT_GUARD_TRIGGER_STATEMENTS = (
    "DROP TRIGGER IF EXISTS trg_audit_immutable ON audit_logs",
    "CREATE TRIGGER trg_audit_immutable BEFORE UPDATE OR DELETE ON audit_logs "
    "FOR EACH ROW EXECUTE FUNCTION risk_audit_immutable()",
)


async def main(drop: bool) -> None:
    engine = create_async_engine(settings.owner_database_url, echo=False)
    async with engine.begin() as conn:
        if drop:
            print(">>> 删除既有表结构")
            await conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gin"))
            await conn.execute(text("GRANT USAGE ON SCHEMA public TO risk_app"))
        print(">>> 建表")
        await conn.run_sync(Base.metadata.create_all)
        # 轻量增量迁移：create_all 不会为已存在的表补列，这里显式补齐（幂等）
        for stmt in INCREMENTAL_MIGRATIONS:
            await conn.execute(text(stmt))
        print(">>> 授权 risk_app")
        await conn.execute(
            text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO risk_app")
        )
        await conn.execute(
            text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO risk_app")
        )
        print(">>> 收紧 audit_logs 权限（运行时角色仅可追加与查询）")
        await conn.execute(text("REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM risk_app"))
        await conn.execute(text("GRANT SELECT, INSERT ON audit_logs TO risk_app"))
        await conn.execute(text(AUDIT_GUARD_FUNCTION))
        for stmt in AUDIT_GUARD_TRIGGER_STATEMENTS:
            await conn.execute(text(stmt))
    await engine.dispose()
    print(">>> 完成")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--drop", action="store_true", help="先清空 schema 再重建")
    args = parser.parse_args()
    asyncio.run(main(args.drop))
