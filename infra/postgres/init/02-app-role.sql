-- 应用运行时角色。
-- 运行 DDL 的 owner（risk）与运行时角色（risk_app）分离，
-- 使「审计日志不可修改」由数据库权限保证，而不是靠应用自觉。
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'risk_app') THEN
    CREATE ROLE risk_app LOGIN PASSWORD 'risk_app_pass';
  END IF;
END
$$;

GRANT CONNECT ON DATABASE riskdb TO risk_app;
GRANT USAGE ON SCHEMA public TO risk_app;

-- 由 risk 创建的后续对象默认授权给 risk_app（audit_logs 会在建表后单独收紧）
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO risk_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO risk_app;
