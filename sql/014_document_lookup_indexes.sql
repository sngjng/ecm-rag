-- 문서 찾기의 등록일 커서 및 자산 메타데이터 부분 일치 검색.
CREATE INDEX IF NOT EXISTS idx_versions_lookup_registered
  ON rag.asset_versions (created_at DESC, version_id DESC) WHERE is_current AND indexed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_assets_lookup_title_trgm
  ON rag.assets USING gin (title gin_trgm_ops) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_assets_lookup_system_trgm
  ON rag.assets USING gin (system_name gin_trgm_ops) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_versions_lookup_filename_trgm
  ON rag.asset_versions USING gin (source_filename gin_trgm_ops) WHERE is_current AND indexed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_versions_lookup_repository_trgm
  ON rag.asset_versions USING gin (repository gin_trgm_ops) WHERE is_current AND indexed_at IS NOT NULL;
