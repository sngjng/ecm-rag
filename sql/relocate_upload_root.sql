-- psql로 운영 DB에 연결해 원본 경로를 /Logs/ecm-rag/uploads로 이전한다.
-- 실행 환경의 RAG_PROFILE=prod 및 사전에 확인한 운영 DB 이름·주소·포트가 필요하다.
-- psql -v old_upload_root=... -v prod_database=... -v prod_address=... -v prod_port=... -f sql/relocate_upload_root.sql
-- 로컬 Unix 소켓으로 접속한 경우 prod_address=local을 지정한다.
-- 기본은 미리보기다. 기존 파일을 복사하고 API·워커를 중지한 뒤 -v apply=true를 추가한다.
\set ON_ERROR_STOP on
\set relocation_profile ''
\getenv relocation_profile RAG_PROFILE
\if :{?apply}
\else
  \set apply false
\endif
\if :{?old_upload_root}
\else
  \set old_upload_root ''
\endif
\if :{?prod_database}
\else
  \set prod_database ''
\endif
\if :{?prod_address}
\else
  \set prod_address ''
\endif
\if :{?prod_port}
\else
  \set prod_port ''
\endif

BEGIN;

CREATE TEMP TABLE upload_root_relocation (
  old_root text NOT NULL,
  new_root text NOT NULL,
  profile text NOT NULL,
  matches_production_db boolean NOT NULL,
  CONSTRAINT rag_profile_must_be_prod CHECK (profile = 'prod'),
  CONSTRAINT connected_db_must_match_production CHECK (matches_production_db),
  CONSTRAINT old_upload_root_must_be_an_absolute_directory
    CHECK (starts_with(old_root, '/') AND old_root <> '/'),
  CONSTRAINT upload_roots_must_be_different CHECK (old_root <> new_root)
) ON COMMIT DROP;

INSERT INTO upload_root_relocation (old_root, new_root, profile, matches_production_db)
VALUES (
  rtrim(:'old_upload_root', '/'),
  '/Logs/ecm-rag/uploads',
  :'relocation_profile',
  current_database() = :'prod_database'
    AND coalesce(host(inet_server_addr()), 'local') = :'prod_address'
    AND current_setting('port') = :'prod_port'
);

-- 끝에 슬래시를 붙여 비슷한 이름의 다른 디렉터리는 제외한다.
SELECT count(*) AS paths_to_update
FROM rag.asset_versions v CROSS JOIN upload_root_relocation r
WHERE starts_with(v.source_path, r.old_root || '/')
  AND NOT starts_with(v.source_path, r.new_root || '/');

SELECT v.source_path AS previous_path,
       r.new_root || substr(v.source_path, length(r.old_root) + 1) AS relocated_path
FROM rag.asset_versions v CROSS JOIN upload_root_relocation r
WHERE starts_with(v.source_path, r.old_root || '/')
  AND NOT starts_with(v.source_path, r.new_root || '/')
ORDER BY v.source_path
LIMIT 10;

\if :apply
  WITH updated AS (
    UPDATE rag.asset_versions v
    SET source_path = r.new_root || substr(v.source_path, length(r.old_root) + 1)
    FROM upload_root_relocation r
    WHERE starts_with(v.source_path, r.old_root || '/')
      AND NOT starts_with(v.source_path, r.new_root || '/')
    RETURNING v.version_id
  )
  SELECT count(*) AS updated_paths FROM updated;
  COMMIT;
\else
  ROLLBACK;
\endif
