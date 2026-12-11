CREATE TABLE IF NOT EXISTS rag.version_comparisons (
  comparison_id uuid PRIMARY KEY,
  asset_id uuid NOT NULL REFERENCES rag.assets(asset_id) ON DELETE CASCADE,
  before_version_id uuid NOT NULL REFERENCES rag.asset_versions(version_id) ON DELETE CASCADE,
  after_version_id uuid NOT NULL REFERENCES rag.asset_versions(version_id) ON DELETE CASCADE,
  before_indexed_at timestamptz NOT NULL,
  after_indexed_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'completed', 'failed')),
  result jsonb,
  error text,
  UNIQUE (before_version_id, after_version_id, before_indexed_at, after_indexed_at)
);
CREATE INDEX IF NOT EXISTS idx_version_comparisons_queue
  ON rag.version_comparisons (created_at, comparison_id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS idx_symbols_version_comparison
  ON rag.code_symbols (version_id, symbol_type);
