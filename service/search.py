"""PostgreSQL exact + FTS + pgvector 검색을 통합하는 hybrid retrieval 서비스.

동일한 질의를 식별자, 전문검색, 의미검색 lane에 각각 보내고 RRF(Reciprocal Rank
Fusion)로 순위를 결합한다. 선택적으로 로컬 또는 HTTP reranker를 마지막 단계에 적용한다.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any
from uuid import UUID

import numpy as np

from retrieval.rrf import reciprocal_rank_fusion
from service.class_methods import requested_method
from service.config import get_settings
from service.db import connect
from service.embedding import embed
from service.reranking import rerank_remote
from service.schemas import DocumentLookupRequest, UploadSearchRequest

TOKEN = re.compile(r"[\w.$/-]{3,}", re.UNICODE)
STACK_FRAME = re.compile(
    r"^\s*(?:at\s+)?([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\.([\w$<>]+)\s*\(",
    re.MULTILINE,
)


def _stack_lookup_key(qualified_class: str, method: str) -> tuple[str, list[str], list[str]]:
    package, _, class_part = qualified_class.rpartition(".")
    # 디컴파일 소스의 내부 클래스는 Outer 또는 Inner로 저장될 수 있다.
    class_names = list(dict.fromkeys((class_part, class_part.split("$")[0], class_part.split("$")[-1])))
    method_names = [method]
    if method in {"<init>", "<clinit>"}:
        method_names.extend(class_names)
    return package, class_names, list(dict.fromkeys(method_names))


def _stack_frame_keys(query: str) -> list[tuple[str, list[str], list[str]]]:
    """질문에 붙여 넣은 Java stack frame을 package/class/method 검색 키로 바꾼다."""
    keys: list[tuple[str, list[str], list[str]]] = []
    seen: set[tuple[str, str]] = set()
    for match in STACK_FRAME.finditer(query):
        qualified_class, method = match.groups()
        if (qualified_class, method) in seen:
            continue
        seen.add((qualified_class, method))
        keys.append(_stack_lookup_key(qualified_class, method))
        if len(keys) >= 8:
            break
    return keys


def _qualified_vector_ranking(
    rows: list[dict], max_distance: float
) -> tuple[list[str], dict[str, float]]:
    """관련성 기준을 통과한 vector 후보와 진단용 거리를 반환한다.

    최근접 검색은 어떤 질문에도 반드시 결과를 돌려준다. 따라서 거리 제한이 없으면
    날씨·인사 같은 일반대화에도 무관한 사내 문서를 근거로 선택하게 된다.
    """
    distances = {
        row["chunk_id"]: float(row["vector_distance"])
        for row in rows
        if row.get("vector_distance") is not None
    }
    ranking = [
        row["chunk_id"]
        for row in rows
        if row.get("vector_distance") is not None
        and float(row["vector_distance"]) <= max_distance
    ]
    return ranking, distances


@lru_cache(maxsize=2)
def get_reranker(path: str, use_fp16: bool):
    """무거운 reranker 모델을 프로세스당 한 번만 로드한다."""
    from retrieval.reranker import BgeReranker
    return BgeReranker(path, use_fp16=use_fp16)


def _filters(
    asset_type: str | None,
    system_name: str | None,
    vendor: str | None,
    product: str | None,
    include_obsolete: bool,
    document_version_id: UUID | None = None,
    exclude_asset_id: UUID | None = None,
    scoped_version_ids: list[UUID] | None = None,
) -> tuple[str, tuple]:
    """모든 검색 lane에 동일하게 적용할 ECM 메타데이터/수명주기 필터를 만든다.

    ``::text`` cast는 선택 필터 값이 None일 때 PostgreSQL의 indeterminate datatype
    오류를 방지한다. include_obsolete=true이면 현재·승인 버전 기본 제한도 해제한다.
    """
    retrieval = get_settings().retrieval
    require_current = (
        retrieval.current_versions_only and not include_obsolete
        and document_version_id is None and scoped_version_ids is None
    )
    require_approved = retrieval.approved_versions_only and not include_obsolete
    statement = """
      AND a.deleted_at IS NULL
      AND NOT (v.metadata @> '{"asset_reclassification_pending": true}'::jsonb)
      AND (%s::text IS NULL OR a.asset_type=%s)
      AND (%s::text IS NULL OR a.system_name=%s)
      AND (%s::text IS NULL OR a.vendor=%s)
      AND (%s::text IS NULL OR a.product=%s)
      AND (%s OR v.is_current)
      AND (%s OR v.lifecycle_status='approved')
    """
    values = (
        asset_type, asset_type, system_name, system_name, vendor, vendor, product, product,
        not require_current, not require_approved,
    )
    if document_version_id is not None:
        statement += " AND v.version_id=%s"
        values = (*values, document_version_id)
    if scoped_version_ids is not None:
        statement += " AND v.version_id=ANY(%s::uuid[])"
        values = (*values, scoped_version_ids)
    if exclude_asset_id is not None:
        statement += " AND a.asset_id<>%s"
        values = (*values, exclude_asset_id)
    return statement, values


def document_lookup_filters(request: DocumentLookupRequest) -> tuple[str, tuple]:
    """문서 목록과 본문 검색에 같은 구조화 조건을 적용한다."""
    sql, values = _filters(request.asset_type, None, None, None, False)
    sql += " AND v.is_current AND v.indexed_at IS NOT NULL"
    if request.registered_from:
        sql += " AND v.created_at >= (%s::date::timestamp AT TIME ZONE 'Asia/Seoul')"
        values = (*values, request.registered_from)
    if request.registered_to:
        sql += " AND v.created_at < ((%s::date + 1)::timestamp AT TIME ZONE 'Asia/Seoul')"
        values = (*values, request.registered_to)
    return sql, values


def _stack_symbol_lanes(
    conn: Any,
    keys: list[tuple[str, list[str], list[str]]],
    filter_sql: str,
    filter_values: tuple,
    exact_top_k: int,
) -> list[list[str]]:
    """stack frame의 package/class/method로 소스 심볼 후보를 만든다."""
    lanes: list[list[str]] = []
    for package, class_names, method_names in keys:
        rows = conn.execute(
            """SELECT c.chunk_id
               FROM code_symbols s JOIN chunks c USING(chunk_id)
               JOIN assets a ON a.asset_id=c.asset_id
               JOIN asset_versions v ON v.version_id=c.version_id
               WHERE s.package_name=%s
                 AND s.class_name=ANY(%s)
                 AND s.symbol_name=ANY(%s)"""
            + filter_sql
            + " ORDER BY c.created_at DESC, s.start_line, c.chunk_id LIMIT %s",
            (package, class_names, method_names, *filter_values, exact_top_k),
        ).fetchall()
        lanes.append([row["chunk_id"] for row in rows])
    return lanes


def _identifier_lanes(
    conn: Any,
    query: str,
    filter_sql: str,
    filter_values: tuple,
    exact_top_k: int,
) -> list[list[str]]:
    """에러코드·예외명·파일명과 연결된 청크 및 소스 심볼 후보를 만든다."""
    lanes: list[list[str]] = []
    identifiers = [
        token for token in TOKEN.findall(query)
        if any(char.isdigit() for char in token) or "." in token or token[0].isupper()
    ]
    for token in identifiers[:8]:
        escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = conn.execute(
            """SELECT c.chunk_id
               FROM chunks c JOIN assets a USING(asset_id)
               JOIN asset_versions v USING(version_id)
               WHERE (c.identifier = %s OR c.display_content ILIKE %s ESCAPE '\\')"""
            + filter_sql + " ORDER BY c.created_at DESC LIMIT %s",
            (token, f"%{escaped}%", *filter_values, exact_top_k),
        ).fetchall()
        lanes.append([row["chunk_id"] for row in rows])

        # application stack frame만 거쳐 동일 심볼의 소스 청크를 별도 lane으로 올린다.
        # psycopg client-side placeholder 규칙 때문에 SQL 리터럴의 %는 %%로 쓴다.
        rows = conn.execute(
            """SELECT DISTINCT c.chunk_id, c.created_at
               FROM error_events e
               JOIN stack_frames f ON f.error_event_id=e.error_event_id
               JOIN code_symbols s
                 ON s.symbol_name=f.method_name
                AND (concat_ws('.', s.package_name, s.class_name)=f.class_name
                     OR f.class_name LIKE concat_ws('.', s.package_name, s.class_name) || '$%%')
               JOIN chunks c ON c.chunk_id=s.chunk_id
               JOIN assets a ON a.asset_id=c.asset_id
               JOIN asset_versions v ON v.version_id=c.version_id
               WHERE f.is_application_code
                 AND (e.error_code=%s OR e.exception_class=%s)"""
            + filter_sql
            + " ORDER BY c.created_at DESC LIMIT %s",
            (token, token, *filter_values, exact_top_k),
        ).fetchall()
        lanes.append([row["chunk_id"] for row in rows])
    return lanes


def _graph_entity_lane(
    conn: Any,
    query: str,
    filter_sql: str,
    filter_values: tuple,
    top_k: int,
) -> list[str]:
    """질문에 명시된 엔터티 이름과 연결된 원문 청크를 그래프 검색 lane으로 만든다."""
    normalized_query = re.sub(r"\s+", "", query).casefold()
    rows = conn.execute(
        """SELECT c.chunk_id, max(similarity(e.canonical_name, %s)) AS graph_score
             FROM knowledge_entities e
             JOIN chunk_entities ce USING(entity_id)
             JOIN chunks c USING(chunk_id)
             JOIN assets a USING(asset_id)
             JOIN asset_versions v USING(version_id)
            WHERE (
              position(e.normalized_name in %s) > 0
              OR similarity(e.canonical_name, %s) >= 0.35
            )"""
        + filter_sql
        + " GROUP BY c.chunk_id ORDER BY graph_score DESC LIMIT %s",
        (query, normalized_query, query, *filter_values, top_k),
    ).fetchall()
    return [row["chunk_id"] for row in rows]


def _lexical_lane(
    conn: Any,
    query: str,
    filter_sql: str,
    filter_values: tuple,
    top_k: int,
) -> list[str]:
    rows = conn.execute(
        """SELECT c.chunk_id
           FROM chunks c JOIN assets a USING(asset_id)
           JOIN asset_versions v USING(version_id)
           WHERE c.search_vector @@ plainto_tsquery('simple', %s)"""
        + filter_sql
        + """ ORDER BY ts_rank_cd(c.search_vector, plainto_tsquery('simple', %s)) DESC
               LIMIT %s""",
        (query, *filter_values, query, top_k),
    ).fetchall()
    return [row["chunk_id"] for row in rows]


def _vector_lane(
    conn: Any,
    query_vector: np.ndarray,
    filter_sql: str,
    filter_values: tuple,
    top_k: int,
    max_distance: float,
    *,
    exact: bool = False,
) -> tuple[list[str], dict[str, float]]:
    # 특정 버전 내부에서는 전체 HNSW 후보에서 필터링하지 않고 정확히 비교한다.
    candidate_sql = (
        """SELECT c.chunk_id, c.embedding <=> %s AS vector_distance
           FROM chunks c JOIN assets a USING(asset_id)
           JOIN asset_versions v USING(version_id)
           WHERE c.embedding IS NOT NULL"""
        + filter_sql
    )
    if exact:
        candidate_sql = f"WITH scoped AS MATERIALIZED ({candidate_sql}) SELECT * FROM scoped"
    rows = conn.execute(
        candidate_sql + " ORDER BY vector_distance LIMIT %s",
        (query_vector, *filter_values, top_k),
    ).fetchall()
    return _qualified_vector_ranking(rows, max_distance)


def _preferred_filters(
    filter_sql: str,
    filter_values: tuple,
    preferred_asset_ids: list[UUID],
) -> tuple[str, tuple]:
    """기본 보안·수명주기 조건에 직전 답변 문서 범위를 추가한다."""
    return (
        filter_sql + " AND a.asset_id=ANY(%s)",
        (*filter_values, preferred_asset_ids),
    )


def _retrieve_lanes(
    conn: Any,
    query: str,
    query_vector: np.ndarray,
    filter_sql: str,
    filter_values: tuple,
    settings: Any,
    *,
    exact_vector: bool = False,
) -> tuple[list[list[str]], dict[str, float]]:
    """한 검색 범위에서 exact·graph·FTS·vector lane을 생성한다."""
    retrieval = settings.retrieval
    lanes = _stack_symbol_lanes(
        conn, _stack_frame_keys(query), filter_sql, filter_values, retrieval.exact_top_k
    )
    lanes.extend(_identifier_lanes(
        conn, query, filter_sql, filter_values, retrieval.exact_top_k
    ))
    if settings.graph_rag.enabled:
        lanes.append(_graph_entity_lane(
            conn, query, filter_sql, filter_values, retrieval.exact_top_k
        ))
    lanes.append(_lexical_lane(
        conn, query, filter_sql, filter_values, retrieval.lexical_top_k
    ))
    vector_ranking, vector_distances = _vector_lane(
        conn,
        query_vector,
        filter_sql,
        filter_values,
        retrieval.vector_top_k,
        retrieval.max_vector_distance,
        exact=exact_vector,
    )
    lanes.append(vector_ranking)
    return lanes, vector_distances


def _fetch_candidates(conn: Any, ranked: list[str]) -> dict[str, dict]:
    rows = conn.execute(
        """SELECT c.chunk_id, c.display_content AS content, c.kind, c.identifier,
                  c.page_start, c.page_end,
                  c.line_start, c.line_end, c.heading_path, c.parent_id,
                  c.previous_chunk_id, c.next_chunk_id, c.metadata,
                  a.asset_id, a.asset_type, t.parser_type, a.title, a.vendor, a.product, a.system_name,
                  v.version_id, v.version_label, v.source_filename, v.lifecycle_status
           FROM chunks c JOIN assets a USING(asset_id)
           JOIN asset_versions v USING(version_id)
           JOIN asset_types t ON t.code=a.asset_type
           WHERE c.chunk_id = ANY(%s) AND a.deleted_at IS NULL
             AND NOT (v.metadata @> '{"asset_reclassification_pending": true}'::jsonb)""",
        (ranked,),
    ).fetchall()
    return {row["chunk_id"]: row for row in rows}


def search_stack_sources(frames: list[dict], *, limit: int) -> list[dict]:
    """이미 구조화된 애플리케이션 호출에서 프레임당 소스 청크 한 건을 조회한다."""
    references = dict.fromkeys((frame["class_name"], frame["method_name"]) for frame in frames[:8])
    if not references or limit < 1:
        return []
    keys = [_stack_lookup_key(qualified_class, method) for qualified_class, method in references]
    filter_sql, filter_values = _filters(None, None, None, None, False)
    with connect() as conn:
        lanes = _stack_symbol_lanes(conn, keys, filter_sql, filter_values, 1)
        ranked = list(dict.fromkeys(chunk_id for lane in lanes for chunk_id in lane))[:limit]
        if not ranked:
            return []
        candidates = _fetch_candidates(conn, ranked)
    return [candidates[chunk_id] for chunk_id in ranked if chunk_id in candidates]


def _exact_method_results(
    target: tuple[str, str, str],
    filter_sql: str,
    filter_values: tuple,
    preferred_asset_ids: list[UUID],
    limit: int,
) -> list[dict]:
    package, class_name, name = target
    with connect() as conn:
        rows = conn.execute(
            """SELECT c.chunk_id
               FROM code_symbols s JOIN chunks c USING(chunk_id)
               JOIN assets a ON a.asset_id=c.asset_id
               JOIN asset_versions v ON v.version_id=c.version_id
               WHERE s.symbol_name=%s AND s.symbol_type IN ('method', 'function')
                 AND (%s::text IS NULL OR s.class_name=%s)
                 AND (%s::text IS NULL OR s.package_name=%s)"""
            + filter_sql
            + """ GROUP BY c.chunk_id, a.asset_id, v.version_id, v.is_current
                  ORDER BY (a.asset_id=ANY(%s::uuid[])) DESC, v.is_current DESC,
                           min(s.file_path), min(s.start_line), c.chunk_id
                  LIMIT %s""",
            (name, class_name or None, class_name, package or None, package,
             *filter_values, preferred_asset_ids, limit),
        ).fetchall()
        ranked = [row["chunk_id"] for row in rows]
        if not ranked:
            return []
        by_id = _fetch_candidates(conn, ranked)
    preferred_ids = {str(asset_id) for asset_id in preferred_asset_ids}
    return [
        dict(
            by_id[chunk_id], rrf_score=None, rerank_score=None, vector_distance=None,
            preferred_document=str(by_id[chunk_id]["asset_id"]) in preferred_ids,
            neighbor_context=[],
        )
        for chunk_id in ranked if chunk_id in by_id
    ]


def _rerank_candidates(
    query: str,
    ranked: list[str],
    by_id: dict[str, dict],
    limit: int,
    settings: Any,
) -> tuple[list[str], dict[str, float]]:
    """DB 연결을 보유하지 않은 상태에서 선택적 reranker를 실행한다."""
    reranker = settings.models.reranker
    if not reranker.enabled or not ranked:
        return ranked, {}
    documents = [by_id[chunk_id]["content"] for chunk_id in ranked]
    top_k = min(limit, reranker.top_k)
    if reranker.base_url:
        reranked = rerank_remote(reranker, query, documents, top_k)
    else:
        reranked = get_reranker(reranker.model_path, reranker.use_fp16).rerank(
            query, documents, top_k=top_k,
        )
    return (
        [ranked[index] for index, _ in reranked],
        {ranked[index]: score for index, score in reranked},
    )


def _fetch_neighbor_content(
    conn: Any, by_id: dict[str, dict], selected: list[str], document_version_id: UUID | None = None,
    scoped_version_ids: list[UUID] | None = None,
) -> dict[str, str]:
    neighbor_ids: set[str] = set()
    for chunk_id in selected:
        row = by_id[chunk_id]
        if row["previous_chunk_id"]:
            neighbor_ids.add(row["previous_chunk_id"])
        if row["next_chunk_id"]:
            neighbor_ids.add(row["next_chunk_id"])
    if not neighbor_ids:
        return {}
    rows = conn.execute(
        """SELECT c.chunk_id, c.display_content FROM chunks c JOIN assets a USING(asset_id)
           JOIN asset_versions v USING(version_id)
           WHERE c.chunk_id=ANY(%s) AND a.deleted_at IS NULL
             AND NOT (v.metadata @> '{"asset_reclassification_pending": true}'::jsonb)
             AND (%s::uuid IS NULL OR c.version_id=%s)
             AND (%s::uuid[] IS NULL OR c.version_id=ANY(%s::uuid[]))""",
        (list(neighbor_ids), document_version_id, document_version_id, scoped_version_ids, scoped_version_ids),
    ).fetchall()
    return {row["chunk_id"]: row["display_content"] for row in rows}


def list_class_method_symbols(
    class_reference: str, *, asset_type: str | None, system_name: str | None,
    vendor: str | None, product: str | None, include_obsolete: bool,
    document_version_id: UUID | None, scoped_version_ids: list[UUID] | None,
) -> list[dict]:
    """코드 심볼의 청크 분할을 합치고 선언된 메서드 전체를 읽는다."""
    package, _, class_name = class_reference.rpartition(".")
    filter_sql, filter_values = _filters(
        asset_type, system_name, vendor, product, include_obsolete,
        document_version_id, scoped_version_ids=scoped_version_ids,
    )
    with connect() as conn:
        return conn.execute(
            r"""SELECT a.asset_id, a.asset_type, a.title, t.parser_type,
                       v.version_id, v.version_label, v.source_filename,
                       s.package_name, s.language, s.file_path, s.symbol_type, s.symbol_name,
                       COALESCE(NULLIF(min(s.signature), ''),
                           (array_agg(split_part(c.display_content, E'\n', 1)
                                      ORDER BY s.start_line, s.symbol_id))[1]) AS signature,
                       min(s.start_line) AS start_line, max(s.end_line) AS end_line, min(c.kind) AS kind
                FROM code_symbols s
                JOIN chunks c ON c.chunk_id=s.chunk_id
                JOIN assets a ON a.asset_id=s.asset_id
                JOIN asset_types t ON t.code=a.asset_type
                JOIN asset_versions v ON v.version_id=s.version_id
                WHERE t.parser_type='source_code'
                  AND ((s.symbol_type='method' AND s.class_name=%s)
                       OR (s.symbol_type IN ('class', 'interface', 'enum', 'exception_class') AND s.symbol_name=%s))
                  AND (%s::text IS NULL OR s.package_name=%s)"""
            + filter_sql
            + """ GROUP BY a.asset_id, t.parser_type, v.version_id,
                           s.package_name, s.language, s.file_path, s.symbol_type, s.symbol_name,
                           COALESCE(c.parent_id, c.chunk_id)
                  ORDER BY s.package_name, s.file_path, v.version_id, min(s.start_line), s.symbol_name""",
            (class_name, class_name, package or None, package or None, *filter_values),
        ).fetchall()


def list_question_sources() -> list[dict]:
    """첫 화면의 추천 질문에 사용할 검색 가능한 문서만 조회한다."""
    retrieval = get_settings().retrieval
    with connect() as conn:
        return conn.execute(
            """SELECT a.title, a.system_name, t.parser_type, v.version_id, v.source_filename
               FROM assets a
               JOIN asset_types t ON t.code=a.asset_type
               JOIN LATERAL (
                   SELECT v.version_id, v.source_filename
                   FROM asset_versions v
                   WHERE v.asset_id=a.asset_id
                     AND NOT (v.metadata @> '{"asset_reclassification_pending": true}'::jsonb)
                     AND (%s OR v.is_current)
                     AND (%s OR v.lifecycle_status='approved')
                     AND EXISTS (
                         SELECT 1 FROM chunks c WHERE c.asset_id=a.asset_id AND c.version_id=v.version_id
                     )
                   ORDER BY v.is_current DESC, v.created_at DESC, v.version_id DESC
                   LIMIT 1
               ) v ON true
               WHERE a.deleted_at IS NULL
               ORDER BY a.created_at DESC, a.asset_id
               LIMIT 3""",
            (not retrieval.current_versions_only, not retrieval.approved_versions_only),
        ).fetchall()


def search_by_uploader(
    request: UploadSearchRequest, *, content_version_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    """업로드 이력과 실제 버전을 연결하고 자산당 최신 일치 결과 한 건을 조회한다."""
    retrieval = get_settings().retrieval
    page_size = min(request.limit, retrieval.max_limit)
    title_expression = "COALESCE(NULLIF(title, ''), source_filename)"
    sort_expression = {"title": f"lower({title_expression})", "asset_type": "lower(asset_type_label)"}.get(
        request.sort_by,
    )
    direction, comparison = ("ASC", ">") if request.sort_direction == "asc" else ("DESC", "<")
    order_by = f"uploaded_at {direction}, asset_id {direction}"
    if sort_expression:
        order_by = f"{sort_expression} {direction}, {order_by}"

    cursor_filter = ""
    cursor_params: tuple = ()
    if cursor := request.cursor:
        cursor_params = (cursor.uploaded_at, cursor.asset_id)
        if sort_expression:
            cursor_filter = f"WHERE ({sort_expression}, uploaded_at, asset_id) {comparison} (lower(%s::text), %s, %s)"
            cursor_params = (cursor.sort_value, *cursor_params)
        else:
            cursor_filter = f"WHERE (uploaded_at, asset_id) {comparison} (%s, %s)"
    # LIKE 메타문자는 부서명이나 파일명에 포함된 리터럴로 검색한다.
    matches = []
    match_params = []
    search_terms = request.search_terms
    literal_content = request.include_content and request.literal_alternatives
    employee_match = "u.employee_id ILIKE %s" if request.literal_alternatives else "lower(u.employee_id)=lower(%s)"
    for term in search_terms:
        escaped_term = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped_term}%"
        term_filter = f"""{employee_match} OR u.employee_name ILIKE %s
                          OR u.department ILIKE %s OR u.upper_department ILIKE %s
                          OR v.source_filename ILIKE %s"""
        match_params.extend((pattern if request.literal_alternatives else term, pattern, pattern, pattern, pattern))
        if literal_content:
            term_filter += """ OR EXISTS (
                SELECT 1 FROM chunks c
                WHERE c.asset_id=a.asset_id AND c.version_id=v.version_id
                  AND strpos(lower(c.display_content), lower(%s)) > 0
            )"""
            match_params.append(term)
        matches.append(f"({term_filter})")
    # 파이프로 이어진 각 검색어의 결과 집합을 교차한다.
    match_filter = " AND ".join(matches)
    if content_version_ids:
        match_filter = f"({match_filter}) OR v.version_id=ANY(%s::uuid[])"
        match_params.append(content_version_ids)
    excerpt_column = ""
    excerpt_join = ""
    excerpt_params: tuple = ()
    if literal_content:
        excerpt_column = ", matched_body.matched_excerpt"
        excerpt_join = """LEFT JOIN LATERAL (
                   SELECT jsonb_build_object(
                       'excerpt', substring(c.display_content FROM greatest(hit.start_at - 80, 1) FOR 400),
                       'page_start', c.page_start, 'page_end', c.page_end,
                       'line_start', c.line_start, 'line_end', c.line_end, 'heading_path', c.heading_path
                   ) AS matched_excerpt
                   FROM chunks c
                   CROSS JOIN LATERAL (
                       SELECT min(nullif(strpos(lower(c.display_content), lower(clue.value)), 0)) AS start_at
                       FROM unnest(%s::text[]) AS clue(value)
                   ) hit
                   WHERE c.asset_id=result_page.asset_id AND c.version_id=result_page.version_id
                     AND hit.start_at IS NOT NULL
                   ORDER BY c.chunk_seq LIMIT 1
               ) matched_body ON true"""
        excerpt_params = (search_terms,)
    with connect() as conn:
        rows = conn.execute(
            f"""WITH matches AS (
                   SELECT DISTINCT ON (a.asset_id)
                       a.asset_id, a.asset_type, t.label AS asset_type_label, t.parser_type,
                       a.title, a.vendor, a.product, a.system_name,
                       v.version_id, v.version_label, v.source_filename, v.lifecycle_status,
                       u.created_at AS uploaded_at, u.employee_name AS uploader_name,
                       u.department AS uploader_department, u.upper_department AS uploader_upper_department,
                       (u.created_at AT TIME ZONE 'Asia/Seoul')::date AS registered_date
                   FROM upload_audit u
                   JOIN asset_versions v ON v.version_id=u.version_id AND v.asset_id=u.asset_id
                   JOIN assets a ON a.asset_id=v.asset_id
                   JOIN asset_types t ON t.code=a.asset_type
                   WHERE a.deleted_at IS NULL
                     AND (%s::text IS NULL OR a.asset_type=%s)
                     AND (%s OR v.is_current)
                     AND (%s OR v.lifecycle_status='approved')
                     AND ({match_filter})
                     AND (%s::date IS NULL OR
                          u.created_at >= (%s::date::timestamp AT TIME ZONE 'Asia/Seoul'))
                     AND (%s::date IS NULL OR
                          u.created_at < ((%s::date + 1)::timestamp AT TIME ZONE 'Asia/Seoul'))
                     AND EXISTS (SELECT 1 FROM chunks c WHERE c.version_id=v.version_id)
                   ORDER BY a.asset_id, u.created_at DESC, u.audit_id DESC
               ), result_page AS (
                   SELECT * FROM matches
                   {cursor_filter}
                   ORDER BY {order_by}
                   LIMIT %s
               )
               SELECT result_page.*, preview.content{excerpt_column}
               FROM result_page
               LEFT JOIN LATERAL (
                   SELECT left(c.display_content, 600) AS content FROM chunks c
                   WHERE c.version_id=result_page.version_id ORDER BY c.chunk_seq LIMIT 1
               ) preview ON true
               {excerpt_join}
               ORDER BY {order_by}""",
            (
                request.asset_type, request.asset_type,
                not retrieval.current_versions_only, not retrieval.approved_versions_only,
                *match_params,
                request.registered_from, request.registered_from,
                request.registered_to, request.registered_to,
                *cursor_params, page_size + 1,
                *excerpt_params,
            ),
        ).fetchall()
    results = rows[:page_size]
    next_cursor = None
    if len(rows) > page_size:
        last = results[-1]
        next_cursor = {"uploaded_at": last["uploaded_at"], "asset_id": last["asset_id"]}
        if request.sort_by == "title":
            next_cursor["sort_value"] = last["title"] or last["source_filename"]
        elif request.sort_by == "asset_type":
            next_cursor["sort_value"] = last["asset_type_label"]
    return {"results": results, "next_cursor": next_cursor}


def search(
    query: str,
    *,
    asset_type: str | None = None,
    system_name: str | None = None,
    vendor: str | None = None,
    product: str | None = None,
    include_obsolete: bool = False,
    limit: int | None = None,
    preferred_asset_ids: list[UUID] | None = None,
    document_version_id: UUID | None = None,
    exclude_asset_id: UUID | None = None,
    scoped_version_ids: list[UUID] | None = None,
    document_lookup: DocumentLookupRequest | None = None,
    compare_documents: bool = False,
) -> list[dict]:
    """검색 후보를 생성·융합하고 화면/LLM이 사용할 근거 메타데이터를 반환한다."""
    if scoped_version_ids == []:
        return []
    settings = get_settings()
    retrieval = settings.retrieval
    limit = limit or retrieval.default_limit
    limit = min(limit, retrieval.max_limit)
    if document_lookup is not None:
        filter_sql, filter_values = document_lookup_filters(document_lookup)
    else:
        filter_sql, filter_values = _filters(
            asset_type, system_name, vendor, product, include_obsolete,
            document_version_id, exclude_asset_id, scoped_version_ids,
        )
    preferred_asset_ids = (
        list(dict.fromkeys(preferred_asset_ids or []))[:5]
        if document_version_id is None and scoped_version_ids is None else []
    )
    if target := requested_method(query):
        exact_results = _exact_method_results(
            target, filter_sql, filter_values, preferred_asset_ids, limit,
        )
        if exact_results:
            return exact_results

    # 원격 embedding은 DB 연결을 대여하기 전에 끝낸다. 모델 서버 지연이 PostgreSQL
    # connection 점유 시간으로 이어지지 않는다.
    query_vector = np.asarray(embed([query])[0], dtype=np.float32)
    with connect() as conn:
        conn.execute(
            "SELECT set_config('hnsw.ef_search', %s, true)",
            (str(settings.database.vector.hnsw_ef_search),),
        )
        global_lanes, vector_distances = _retrieve_lanes(
            conn, query, query_vector, filter_sql, filter_values, settings,
            exact_vector=document_version_id is not None or scoped_version_ids is not None,
        )
        lanes = list(global_lanes)

        # 직전 답변 문서를 별도 검색 범위로 한 번 더 실행해 RRF에 soft boost를 준다.
        # 전체 lane도 항상 남기므로 새로운 시스템명·문서명이 명확한 질문은 전역 결과가
        # 우선할 수 있고, "그 문서의 재기동 방법" 같은 후속 질문은 이전 문서가 앞선다.
        if preferred_asset_ids:
            preferred_sql, preferred_values = _preferred_filters(
                filter_sql, filter_values, preferred_asset_ids
            )
            preferred_lanes, preferred_distances = _retrieve_lanes(
                conn,
                query,
                query_vector,
                preferred_sql,
                preferred_values,
                settings,
            )
            lanes = preferred_lanes + lanes
            vector_distances.update(preferred_distances)

    # 서로 다른 점수 단위를 순위 기반 RRF로 결합한다.
    fused = reciprocal_rank_fusion(lanes, k=retrieval.rrf_k)
    rrf_scores = dict(fused)
    ranked = [chunk_id for chunk_id, _ in fused[:retrieval.fusion_top_k]]
    if not ranked:
        return []

    with connect() as conn:
        by_id = _fetch_candidates(conn, ranked)
    ranked = [chunk_id for chunk_id in ranked if chunk_id in by_id]

    if document_lookup is not None:
        # 청크가 많은 문서 한 건이 결과를 채우지 않도록 자산별 대표 근거를 사용한다.
        by_asset: dict[Any, str] = {}
        for chunk_id in ranked:
            by_asset.setdefault(by_id[chunk_id]["asset_id"], chunk_id)
        ranked = list(by_asset.values())

    # 로컬 reranker도 DB connection을 반환한 후 실행한다.
    ranked, rerank_scores = _rerank_candidates(
        query, ranked, by_id, limit, settings
    )
    selected = ranked[:limit]
    if compare_documents and document_version_id is None and len(selected) >= 2:
        # 가까운 후보에서 두 번째 문서의 근거를 한 자리 확보한다.
        first_asset = by_id[selected[0]]["asset_id"]
        if all(by_id[key]["asset_id"] == first_asset for key in selected):
            alternative = next((key for key in ranked[limit:2 * limit]
                                if by_id[key]["asset_id"] != first_asset), None)
            if alternative is not None:
                selected[-1] = alternative

    neighbors: dict[str, str] = {}
    if retrieval.expand_neighbors and selected and document_lookup is None:
        with connect() as conn:
            neighbors = _fetch_neighbor_content(conn, by_id, selected, document_version_id, scoped_version_ids)

    results = []
    preferred_asset_id_values = {
        str(asset_id) for asset_id in (preferred_asset_ids or [])
    }
    for chunk_id in selected:
        row = dict(by_id[chunk_id])
        row["rrf_score"] = rrf_scores[chunk_id]
        row["rerank_score"] = rerank_scores.get(chunk_id)
        row["vector_distance"] = vector_distances.get(chunk_id)
        row["preferred_document"] = bool(
            preferred_asset_id_values
            and str(row["asset_id"]) in preferred_asset_id_values
        )
        row["neighbor_context"] = [
            neighbors[neighbor_id]
            for neighbor_id in (row["previous_chunk_id"], row["next_chunk_id"])
            if neighbor_id in neighbors
        ]
        results.append(row)
    return results
