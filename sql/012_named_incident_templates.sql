ALTER TABLE rag.response_templates
  ADD COLUMN IF NOT EXISTS name varchar(100) NOT NULL DEFAULT '기본 장애 해결 가이드';
