"""문서조회 화면의 파일 탐색. LLM 답변을 생성하지 않는다."""
from __future__ import annotations

import logging
from itertools import zip_longest
from uuid import UUID

from httpx import HTTPError

from service.db import connect
from service.schemas import DocumentLookupRequest
from service.search import document_lookup_filters, search

logger = logging.getLogger(__name__)
PAGE_SIZE = 20
CANDIDATE_LIMIT = 30


def _catalog(
    request: DocumentLookupRequest, *, limit: int, clue: str = "", version_ids: list[UUID] | None = None,
) -> list[dict]:
    filters, values = document_lookup_filters(request)
    matching_versions = ""
    matching_values: tuple = ()
    if version_ids is not None:
        filters += " AND v.version_id=ANY(%s::uuid[])"
        values = (*values, version_ids)
    elif clue:
        term = clue.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{term}%"
        matching_versions = """JOIN (
            SELECT mv.version_id FROM assets ma JOIN asset_versions mv USING(asset_id)
            WHERE ma.deleted_at IS NULL AND mv.is_current AND mv.indexed_at IS NOT NULL AND ma.title ILIKE %s
            UNION
            SELECT version_id FROM asset_versions
            WHERE is_current AND indexed_at IS NOT NULL AND source_filename ILIKE %s
            UNION
            SELECT version_id FROM asset_versions
            WHERE is_current AND indexed_at IS NOT NULL AND repository ILIKE %s
        ) matched USING(version_id)"""
        matching_values = (pattern, pattern, pattern)
    elif request.cursor:
        filters += " AND (v.created_at, v.version_id) < (%s, %s)"
        values = (*values, request.cursor.registered_at, request.cursor.version_id)

    with connect() as conn:
        return conn.execute(
            f"""SELECT a.asset_id, a.asset_type, t.parser_type, t.label AS asset_type_label,
                       a.title, v.version_id, v.version_label, v.source_filename, v.repository,
                       v.created_at AS registered_at,
                       (v.created_at AT TIME ZONE 'Asia/Seoul')::date AS registered_date
                FROM asset_versions v
                {matching_versions}
                JOIN assets a USING(asset_id)
                JOIN asset_types t ON t.code=a.asset_type
                WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.asset_id=a.asset_id AND c.version_id=v.version_id)
                {filters}
                ORDER BY v.created_at DESC, v.version_id DESC
                LIMIT %s""",
            (*matching_values, *values, limit),
        ).fetchall()


def lookup_documents(request: DocumentLookupRequest, *, include_catalog_matches: bool = True) -> dict:
    """조건 목록은 커서로, 내용 단서가 있으면 문서별 근거 후보를 반환한다."""
    if not request.query:
        rows = _catalog(request, limit=PAGE_SIZE + 1)
        visible = rows[:PAGE_SIZE]
        cursor = None
        if len(rows) > PAGE_SIZE:
            last = visible[-1]
            cursor = {"registered_at": last["registered_at"], "version_id": last["version_id"]}
        return {"results": visible, "next_cursor": cursor}

    catalogs = {}
    evidence = {}
    rankings = []
    content_search_unavailable = False
    for clue in request.clues:
        direct = _catalog(request, clue=clue, limit=CANDIDATE_LIMIT) if include_catalog_matches else []
        catalogs.update((row["version_id"], row) for row in direct)
        matches = []
        if len(direct) < CANDIDATE_LIMIT:
            try:
                matches = search(clue, limit=CANDIDATE_LIMIT, document_lookup=request)
            except HTTPError:
                logger.warning("Document lookup content search unavailable", exc_info=True)
                content_search_unavailable = True
        for row in matches:
            evidence.setdefault(row["version_id"], row)
        rankings.append(list(dict.fromkeys(row["version_id"] for row in [*direct, *matches])))

    # 각 단서의 상위 후보를 번갈아 가져와 첫 단서만으로 목록이 채워지지 않도록 한다.
    ranked = dict.fromkeys(
        version_id for rank in zip_longest(*rankings) for version_id in rank if version_id is not None
    )
    missing = [version_id for version_id in ranked if version_id not in catalogs]
    if missing:
        details = _catalog(request, limit=len(missing), version_ids=missing)
        catalogs.update((row["version_id"], row) for row in details)

    results = [catalogs[version_id] for version_id in ranked if version_id in catalogs][:CANDIDATE_LIMIT]
    for row in results:
        if match := evidence.get(row["version_id"]):
            excerpt = str(match.get("content") or "")
            row.update({key: match.get(key) for key in ("page_start", "page_end", "line_start", "line_end", "heading_path")})
            row["excerpt"] = excerpt[:440] + ("…" if len(excerpt) > 440 else "")
    return {
        "results": results, "next_cursor": None,
        "content_search_unavailable": content_search_unavailable,
    }
