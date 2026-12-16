-- 대상별 감시 상태. wrangler d1 execute deepme-health-state --remote --file schema.sql 로 한 번 만든다.
CREATE TABLE IF NOT EXISTS state (
  url   TEXT PRIMARY KEY,
  down  INTEGER NOT NULL,
  fails INTEGER NOT NULL
);
