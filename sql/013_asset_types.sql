CREATE TABLE IF NOT EXISTS rag.asset_types (
  code text PRIMARY KEY,
  label text NOT NULL CHECK (char_length(btrim(label)) BETWEEN 1 AND 100),
  parser_type text NOT NULL CHECK (parser_type IN ('document','incident','error_trace','source_code')),
  archived_at timestamptz
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_types_active_label
  ON rag.asset_types (lower(label)) WHERE archived_at IS NULL;

INSERT INTO rag.asset_types (code, label, parser_type) VALUES
  ('document', '일반 문서', 'document'),
  ('incident', '장애 사례', 'incident'),
  ('error_trace', '오류 로그', 'error_trace'),
  ('source_code', '소스 코드', 'source_code')
ON CONFLICT (code) DO NOTHING;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'rag.assets'::regclass AND conname = 'assets_asset_type_fkey'
  ) THEN
    ALTER TABLE rag.assets DROP CONSTRAINT IF EXISTS assets_asset_type_check;
    ALTER TABLE rag.assets ADD CONSTRAINT assets_asset_type_fkey
      FOREIGN KEY (asset_type) REFERENCES rag.asset_types(code);
  END IF;
END $$;
