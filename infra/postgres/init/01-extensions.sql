-- 扩展：模糊检索（名单批量导入查重提示）与通用 GIN 索引
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS btree_gin;
