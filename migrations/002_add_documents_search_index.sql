-- 仅对已确认的现有项目数据库手动执行，psql 以自动提交模式运行本文件。
-- 异常中断后先检查同名索引 indisvalid，避免 IF NOT EXISTS 掩盖无效索引。
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_documents_search_terms
    ON documents USING gin
    (to_tsvector('pg_catalog.simple'::regconfig, coalesce(metadata_info ->> 'search_terms', '')));
