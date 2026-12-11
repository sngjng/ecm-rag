# ECM 문서 자산화 화면·API 업무 프로세스

## 1. 문서 목적

이 문서는 로그인·업로드·검색 화면을 기준으로 사용자의 업무 동작이 어떤 API, Python 함수,
PostgreSQL 테이블과 worker 처리로 연결되는지 설명합니다. 화면 변경 및 코드 리뷰 시
다음 파일을 함께 비교하기 위한 기준 문서입니다.

- 화면: `web/login.html`, `web/spl_upload.html`, `web/upload.html`, `web/search.html`,
  `web/document_management.html`, `web/md_view.html`, `web/incident_guide.html`, `web/admin.html`
- API 조립: `service/api.py`
- 업로드/상태 API: `service/routes/ingestion.py`
- 자산 API: `service/routes/assets.py`
- 검색 API: `service/routes/search.py`
- 채팅/외부 API: `service/routes/chat.py`, `service/routes/external.py`
- 장애 해결 API: `service/routes/incident_guide.py`, `service/incident_guidance.py`,
  `service/log_guidance.py`
- 관리자 API: `service/routes/admin.py`, `service/repositories/admin.py`
- DB repository: `service/repositories/assets.py`, `service/repositories/jobs.py`
- 비동기 처리: `service/worker.py`
- 검색 처리: `service/search.py`
- 검색 단서와 추천 검증: `service/search_intent.py`, `service/routes/chat.py`
- 버전 비교: `service/document_comparison.py`, `sql/015_version_comparisons.sql`, `web/assets/version-comparison.js`
- 공통 답변/후속 검색 범위/스택트레이스 분석: `service/answering.py`,
  `service/followup_scope.py`, `service/stacktrace.py`
- DB 스키마: `sql/001_pgvector.sql`
- 장애 해결 템플릿 migration: `sql/007_incident_guide_template.sql`,
  `sql/008_incident_timestamp_template.sql`, `sql/012_named_incident_templates.sql`

RAG는 ECM 자산의 원본, 버전, 메타데이터와 처리 이력을 등록하고 검색·재사용하기 위한 계층입니다.

현재는 `RAG_AUTH_ENABLED=false`인 임시 모드가 기본이며 첫 화면 `/`이
`spl_upload.html`을 반환합니다. 공통 `authorize()`는 세션 대신 임시 사용자 정보를
반환합니다. 아래 로그인 단계는 향후 `RAG_AUTH_ENABLED=true`로 전환했을 때 적용됩니다.

## 2. 화면에서 보이는 전체 업무 흐름

```mermaid
sequenceDiagram
    autonumber
    actor User as 업무 사용자
    participant UI as 로그인 / 업로드 HTML
    participant API as FastAPI
    participant DB as PostgreSQL + pgvector
    participant Worker as Python Worker
    participant DRM as Java DRM Adapter
    participant Parser as 유형별 Parser
    participant Embed as BGE-M3 / Test Stub

    User->>UI: 사번·비밀번호 로그인
    UI->>API: POST /api/v1/auth/login
    API->>API: login_adapter를 통해 사내 login_call 호출
    API->>DB: 사원정보 snapshot과 서버 세션 저장
    API-->>UI: HttpOnly 세션 쿠키
    UI->>UI: spl_upload.html로 이동
    User->>UI: 파일·메타데이터 입력 후 처리 시작
    UI->>API: POST /api/v1/ingestion/uploads
    API->>API: 로그인 세션, 확장자, 크기, 경로 검증
    API->>API: 업로드 디렉터리에 원본 저장·SHA-256 계산
    API->>DB: 해시·파일명·제목으로 기존 Asset 후보 조회
    alt 기존 문서 후보 있음
        DB-->>API: 후보 Asset 목록
        API-->>UI: 409 confirmation_required
        UI-->>User: 기존 문서 후보와 판별 근거 표시
        User->>UI: 새 버전 또는 별도 신규 문서 선택
        UI->>API: 선택 결과와 파일 재전송
    else 후보 없음
        DB-->>API: 후보 없음
    end
    API->>DB: 확정된 Asset/Version/Job 트랜잭션 등록
    DB-->>API: queued job_id 반환
    API-->>UI: 202 Accepted

    loop 3초 간격 상태 조회
        UI->>API: GET /api/v1/ingestion/jobs/{job_id}
        API->>DB: 작업 상태 조회
        DB-->>UI: queued/processing/completed/failed
    end

    Worker->>DB: FOR UPDATE SKIP LOCKED로 Job claim
    Worker->>DB: processing, worker_id, heartbeat 기록
    opt DRM 활성화
        Worker->>DRM: input_path, output_path 전달
        DRM-->>Worker: 복호화 평문 파일
    end
    Worker->>Parser: Asset 유형·확장자별 파싱
    Parser-->>Worker: Item 목록과 처리 report
    Worker->>Worker: Asset 메타데이터를 embedding 문장에 결합
    Worker->>Embed: 청크 batch embedding 요청
    Embed-->>Worker: 1024차원 벡터
    Worker->>DB: 청크·벡터·오류·심볼·완료 상태 원자적 저장
    Worker->>Worker: DRM 평문 임시파일 삭제
```

Mermaid 원문은 Markdown 안에서 직접 수정할 수 있습니다.

## 3. 화면 영역별 코드와 API

### 3.1 사내 로그인과 세션

인증 활성화 후 로그인 화면은 사번과 비밀번호를 `POST /api/v1/auth/login`에 전달합니다.
endpoint는 `service/login_adapter.py`를 통해 배포 환경의 `login.py`에 있는 `login_call()`을 호출합니다. 인증 성공 시
`emp_no`, `user_id`, 성명, 부서, 상위부서와 역할을 PostgreSQL 세션에 snapshot으로
저장하고 브라우저에는 무작위 HttpOnly 쿠키만 발급합니다. 비밀번호와 원문 세션 토큰은
DB에 저장하지 않습니다.

실제 인증 사용자는 업로드·검색 화면 우측 상단에
`성명 (사번) / 부서 / 상위부서 / 권한 아이콘` 형식으로 표시합니다. 뷰어는 팝콘,
업로더는 개미, 관리자는 건틀릿 아이콘으로 구분하며 tooltip과 접근성 레이블에는 실제
권한명을 제공합니다. 비어 있는 조직 항목은 생략하며, 임시 인증 비활성 모드에서는
사용자 영역을 계속 숨깁니다.

모든 보호 API는 `service.dependencies.authorize()`에서 세션 만료·폐기 여부를 확인합니다.
업로드 완료 시 `upload_audit`에 사원정보, 신규/버전등록 구분, 접속 IP와 User-Agent를
Version/Job과 같은 트랜잭션으로 기록합니다.

### 3.2 자산 식별·분류 영역

| 화면 필드 | API 필드 | 저장 위치 | 의미 |
|---|---|---|---|
| 자산 유형 | `asset_type` | `rag.assets.asset_type` | document, incident, error_trace, source_code |
| 세부 유형 | `subtype` | `rag.assets.subtype` | 업무별 자유 분류 코드 |
| 제목 | `title` | `rag.assets.title` | 비우면 업로드 파일명 사용 |
| 보안등급 | `security_level` | `rag.assets.security_level` | 접근통제 연계를 위한 분류 |

Asset ID는 화면 입력 항목이 아닙니다. 서버가 동일 파일 SHA-256, 저장소 경로, 파일명 또는
제목이 정확히 일치할 때 기존 문서 후보를 반환합니다. 일반 후보가 없으면 비슷한 원본 파일명을
**유사 문서 확인** 목록으로 반환합니다. 같은 자산유형의 후보 한 건을 선택하면 해당 자산에 Version을 추가합니다.
별도 신규 문서를 선택하거나 후보가 없으면 `assets.create_asset()`이 새 UUID를 생성합니다.

### 3.3 업무 메타데이터 영역

| 화면 필드 | API 필드 | DB 컬럼 | 검색 활용 |
|---|---|---|---|
| 제조사 | `vendor` | `assets.vendor` | 검색 filter 및 embedding context |
| 제품 | `product` | `assets.product` | 검색 filter 및 embedding context |
| 시스템명 | `system_name` | `assets.system_name` | 검색 filter 및 embedding context |
| 서비스명 | `service_name` | `assets.service_name` | embedding context |
| 컴포넌트 | `component` | `assets.component` | embedding context |
| 소유 부서 | `owner_org` | `assets.owner_org` | 운영·접근정책 메타데이터 |

화면 표시 원문과 embedding 입력은 분리됩니다. `worker._add_asset_context()`는 위
메타데이터를 embedding 문장에 추가하지만 사용자에게 보여줄 원문은 변경하지 않습니다.

### 3.4 버전·수명주기 영역

| 화면 필드 | API 필드 | DB 컬럼 | 규칙 |
|---|---|---|---|
| 버전 | `version_label` | `asset_versions.version_label` | 업무 버전 문자열 |
| 상태 | `lifecycle_status` | `asset_versions.lifecycle_status` | draft, approved, obsolete |
| 현재 버전 | `is_current` | `asset_versions.is_current` | Asset당 true는 하나만 허용 |

`is_current=true`인 새 버전을 만들면 기존 현재 버전을 false로 바꿉니다. PostgreSQL의
partial unique index가 동시 요청에서도 현재 버전 하나만 허용합니다. 기본 검색은 현재
승인 버전만 대상으로 합니다.

### 3.5 소스코드 전용 영역

| 화면 필드 | API 필드 | 용도 |
|---|---|---|
| 저장소 | `repository` | 소스코드 Asset 필수값 |
| 브랜치 | `branch` | 심볼 출처 추적 |
| 상대 경로 | `logical_path` | 검색 결과 파일 경로 및 심볼 위치 |

`logical_path`는 절대경로, `..`, 역슬래시를 허용하지 않습니다. 실제 서버 파일 경로와
사용자에게 표시할 저장소 논리 경로를 분리하기 위한 필드입니다.

### 3.6 파일 영역과 처리 시작 버튼

버튼을 누르면 화면 JavaScript가 다음 API를 호출합니다.

```http
POST /api/v1/ingestion/uploads
Cookie: ecm_rag_session={HttpOnly session}
Content-Type: multipart/form-data
```

기존 문서 후보가 발견되면 아직 Asset/Version/Job을 만들지 않고 다음 응답을 반환합니다.

```json
{
  "status": "confirmation_required",
  "code": "duplicate_confirmation_required",
  "message": "기존 문서 후보가 발견되었습니다. 등록 방식을 확인해 주세요.",
  "candidates": [
    {
      "asset_id": "UUID",
      "title": "전자결재 운영지침",
      "current_version_label": "1.0",
      "source_filename": "approval-guide.pdf",
      "exact_content": false,
      "match_reasons": ["동일한 제목", "동일한 파일명"]
    }
  ]
}
```

사용자가 결정하면 동일 파일을 `duplicate_action=new_version`과 내부
`confirmed_asset_id` 또는 `duplicate_action=new_asset`으로 다시 전송합니다. 동일한
파일 내용이 이미 등록된 후보에는 중복 Version을 만들 수 없습니다.

유사 파일명만 감지하면 `409`와 `similar_filename_confirmation_required`가 반환됩니다.
**선택 문서의 새 버전으로 등록**은 `duplicate_action=new_similar_version`, `confirmed_asset_id`,
`confirmed_similar_version_id`를 보냅니다. 서버는 자산유형과 대상 버전을 재검증합니다. 유지하거나 삭제한 뒤
별도로 등록하는 경우에는 `confirm_similar`를 사용하고, 삭제할 버전만 `replace_version_ids`로 보냅니다.

정상 응답은 처리 완료가 아니라 접수 완료입니다.

```json
{
  "asset_id": "UUID",
  "version_id": "UUID",
  "job_id": "UUID",
  "status": "queued",
  "size": 12345
}
```

화면은 받은 `job_id`로 3초마다 다음 API를 호출합니다.

```http
GET /api/v1/ingestion/jobs/{job_id}
Cookie: ecm_rag_session={HttpOnly session}
```

3초 간격으로 최대 60분간 조회하며 `completed` 또는 `failed`이면 polling을 종료합니다.
자동 확인 시간이 끝나더라도 서버 작업은 중단되지 않으므로 작업 API 또는 worker 로그로
계속 확인할 수 있습니다.

## 4. 작업 상태 전이

```mermaid
stateDiagram-v2
    [*] --> queued: 업로드 접수
    queued --> processing: worker claim / attempts + 1
    processing --> completed: 청크·벡터 저장 성공
    processing --> queued: 처리 실패 / 재시도 여유 있음
    processing --> processing: heartbeat / lease 연장
    processing --> failed: lease 만료 + 재시도 소진
    queued --> cancelled: Asset soft delete
    processing --> cancelled: Asset soft delete
    failed --> queued: 운영자 retry
    cancelled --> queued: 운영자 retry
    completed --> [*]
    failed --> [*]
```

| 상태 | 화면 의미 | DB 처리 |
|---|---|---|
| queued | 처리 대기 | worker가 claim 가능한 상태 |
| processing | 파싱·임베딩·적재 중 | worker_id, heartbeat_at 기록 |
| completed | 검색 가능한 상태 | chunk_count, report, completed_at 기록 |
| failed | 자동 재시도 소진 | error_detail 확인 후 운영자 재시도 |
| cancelled | 자산 삭제 등으로 취소 | 명시적 retry 전에는 처리하지 않음 |

재시도 API:

```http
POST /api/v1/ingestion/jobs/{job_id}/retry
Cookie: ecm_rag_session={HttpOnly session}
```

## 5. Asset 관리 API

업로드 화면은 주로 등록과 상태 조회를 사용하지만, 관리 화면이나 OpenWebUI 연계에서는
다음 API로 ECM 자산을 관리할 수 있습니다.

| Method | Endpoint | 업무 기능 | 주요 결과 |
|---|---|---|---|
| POST | `/api/v1/assets` | 파일 없이 Asset 메타데이터 생성 | `201` |
| GET | `/api/v1/assets` | 활성 Asset 목록/필터 조회 | `200` |
| GET | `/api/v1/assets/{asset_id}` | Asset 단건 조회 | `200`, 미존재 `404` |
| PATCH | `/api/v1/assets/{asset_id}` | 전달한 필드만 수정 | `200` |
| DELETE | `/api/v1/assets/{asset_id}` | soft delete 및 진행 작업 취소 | `204` |
| GET | `/api/v1/assets/{asset_id}/versions` | 버전 이력 조회 | 내부 `source_path` 제외 |
| POST | `/api/v1/assets/{asset_id}/version-comparisons` | 두 버전 비교 | 로그인한 업로더·관리자, 즉시 완료 `200` 또는 대형 JAR 대기 `202` |
| GET | `/api/v1/assets/{asset_id}/version-comparisons/{comparison_id}` | 비교 상태·결과 조회 | 로그인한 업로더·관리자 |
| GET | `/api/v1/assets/{asset_id}/versions/{version_id}/download` | 등록 원본 다운로드 | 업로드 루트 경로 검증 |
| GET | `/api/v1/assets/{asset_id}/versions/{version_id}/download/markdown` | 문서 자산의 변환 Markdown 다운로드 | 문서 외 유형 `400`; 보존 MD 우선, 없으면 저장 청크로 생성 |
| GET | `/api/v1/assets/{asset_id}/versions/{version_id}/markdown` | 문서 Markdown 웹 뷰어 데이터 | 안전한 HTML과 제목·파일·버전 metadata; 문서 외 유형 `400` |
| GET | `/api/v1/assets/{asset_id}/upload-history` | 사원별 문서 접수 감사 이력 | 사번·성명·부서·등록 구분 |
| POST | `/api/v1/assets/{asset_id}/relations` | Asset 관계 생성 | `201`, 충돌 `409` |
| GET | `/api/v1/assets/{asset_id}/relations` | 연관 자산 조회 | `200` |
| DELETE | `/api/v1/assets/{asset_id}/relations/{target_id}/{type}` | 관계 삭제 | `204` |

삭제는 물리 삭제가 아닙니다. `assets.deleted_at`을 기록해 일반 조회와 검색에서 제외하고
대기·처리 중 작업을 cancelled로 바꿉니다. 버전과 기존 처리 결과는 감사 및 계보를 위해
보존합니다.

### 5.1 관리자 화면의 RDB·pgvector 관리

`/admin.html`의 **관리자 페이지**는 좌측 **데이터 관리** 메뉴에서 열며 일반 자산 API와 별도의 `/api/v1/admin`
router를 사용합니다. 세션의 `roles`에 `admin`이 있어야 하며, 임시 인증 모드의
공통 사용자는 `uploader`이므로 관리자 화면과 API에 접근할 수 없습니다.

| Method | Endpoint | 기능 | 삭제/갱신 규칙 |
|---|---|---|---|
| GET | `/api/v1/admin/stats` | 활성·삭제 자산, 버전, 청크, 작업 집계 | 읽기 전용 |
| GET/POST | `/api/v1/admin/assets` | 삭제 포함 자산 조회/생성 | 생성은 RDB metadata만 등록 |
| PATCH/DELETE | `/api/v1/admin/assets/{id}` | 자산 수정/논리 삭제 | Version과 청크는 보존 |
| POST | `/api/v1/admin/assets/{id}/restore` | 논리 삭제 자산 복구 | 취소 작업은 자동 재시도하지 않음 |
| GET | `/api/v1/admin/versions` | 청크 대상 Version 조회 | 원본 서버 경로는 노출하지 않음 |
| GET/POST | `/api/v1/admin/chunks` | 청크 조회/생성 | 본문으로 vector 자동 생성 |
| PATCH/DELETE | `/api/v1/admin/chunks/{id}` | 청크 수정/물리 삭제 | 본문 수정 시 vector 재생성, 삭제 시 오류·심볼 cascade |
| GET | `/api/v1/admin/jobs` | 처리 작업·오류 조회 | 읽기 전용 |
| GET | `/api/v1/admin/access-roles` | 명시적으로 등록된 사원 권한 조회 | 미등록 사원은 업로더 권한 |
| PUT/DELETE | `/api/v1/admin/access-roles/{employee_id}` | 권한 등록·변경·삭제 | 대상 사원의 기존 세션 폐기 |
| POST | `/api/v1/admin/jobs/{id}/retry` | 실패/취소 작업 재시도 | attempts를 초기화하고 queued 전환 |

raw vector 배열은 크고 사람이 안전하게 수정하기 어렵기 때문에 화면과 응답에서 제외합니다.
대신 `embedding_model`과 `embedding_dimensions`를 표시하고, 청크 저장 시 현재 profile의
임베딩 adapter를 호출해 설정 차원을 검증한 후 본문과 vector를 같은 트랜잭션에 저장합니다.
자산 DELETE는 `deleted_at`만 갱신하므로 `chunks.embedding`을 물리 삭제하지 않습니다.
검색 SQL의 `assets.deleted_at IS NULL` 조건이 해당 자산을 검색 결과에서 제외합니다. 청크
DELETE는 embedding이 포함된 `chunks` 행을 삭제하며 외래키 cascade가 연결 오류 이벤트,
스택 프레임 및 코드 심볼을 함께 제거합니다.

## 6. 검색·답변 화면과 외부 연계 흐름

임시 모드의 첫 화면과 인증 활성화 후 로그인 성공 기본 화면은 모두
`/spl_upload.html`입니다. 간편 화면은 자산유형·제목·원본파일만
입력하고 제목은 선택한 파일명을 기본값으로 사용합니다. 상세 입력 화면은 직접 주소
`/upload.html`에서 열 수 있습니다. 화면 이동에는 공통 좌측 메뉴를 사용합니다.

검색 결과 카드에는 **원문 다운로드**와 **MD 뷰어**만 표시됩니다. MD 뷰어는
`document` 자산에서만 활성화되며 소스코드·로그·장애자료에서는 비활성화됩니다.
`MD 뷰어`는 새 `md_view.html`을 열어 H1~H3 제목으로 만든 좌측 목차와 우측 본문을
표시합니다. MD 파일 다운로드가 필요하면 뷰어 내부의 **MD 다운로드**를 사용합니다.
서버는 운영 목록의 Python Markdown으로 변환한 뒤 허용된
태그·속성·URL만 반환하므로 업로드 문서의 HTML·script는 실행되지 않습니다. PDF는
Docling이 보존한 `document.md`를 사용하고, 별도 MD artifact가 없는 기존 DOCX·TXT 문서는
PostgreSQL 청크를 문서 순서로 결합하므로 재업로드가 필요하지 않습니다.

검색 요청:

```http
POST /api/v1/search
Cookie: ecm_rag_session={HttpOnly session}
Content-Type: application/json

{
  "query": "전자결재 연계 운영지침",
  "asset_type": "document",
  "system_name": "전자결재",
  "include_obsolete": false,
  "limit": 10
}
```

```mermaid
flowchart LR
    Query[사용자 질의] --> Exact[식별자 exact/substring]
    Query --> FTS[PostgreSQL FTS]
    Query --> Vector[pgvector cosine]
    Exact --> RRF[RRF 순위 결합]
    FTS --> RRF
    Vector --> RRF
    RRF --> Rerank{reranker 활성화?}
    Rerank -- 예 --> Model[로컬 reranker]
    Rerank -- 아니오 --> Result[근거 청크·메타데이터]
    Model --> Result
    Result --> Consumer[화면 / OpenWebUI / 사내 LLM]
```

`/api/v1/search`는 답변을 생성하지 않고 Asset/Version/파일명/페이지·라인/근거 청크와
검색 점수를 반환합니다. `search.html`은 같은 검색기를 사용하는 `/api/v1/chat`을 호출해
근거 기반 LLM 답변과 검색 결과를 함께 유지합니다. 우측 패널은 `asset_id`별로 카드를
묶고 추가 근거의 인용 번호·위치를 펼쳐 보여줍니다. **원문 다운로드** 버튼은 해당 버전의
다운로드 endpoint를 호출하며 인증 활성화 후에는 세션도 검증합니다. 관련 근거가 없으면
`generation_status=out_of_scope`로
문서 관련 질문만 지원한다는 안내를 반환하고 답변 생성 단계는 건너뜁니다.

브라우저는 대화형 요청에 `conversational_search=true`와 직전 응답의
`previous_results`를 전달합니다. 배열의 각 항목은 `citation_index`에서 옮긴
`number`와 `version_id`로 구성됩니다. 날짜·최신·인용 번호를 지정한 후속 질문은
`service/followup_scope.py`가 해석합니다. 서버는 PostgreSQL의 한국 시간 기준
등록일과 등록일시를 확인하고, 해당 문서 버전 ID만 모든 RAG 검색 경로에 전달합니다.
`search_scope`는 적용 조건과 대상 문서를 반환합니다. 연도가 빠지거나 번호가 직전 결과에
없으면 `generation_status=clarification_required`를 반환하며 기존 결과 목록을 유지합니다.
연도 확인 응답의 `pending_scope_query`는 다음 요청에 포함해 연도만 답해도 이어갈 수 있게 합니다.

일반 후속 질문도 직전 결과의 버전 안에서 검색합니다. 전체 문서 재검색 요청은 직전 질문을 복원하고 이전 버전 제한과 우선순위를 해제하며, 응답의 `search_scope.mode`는 `global_retry`입니다.

질문의 대상이 모호할 때는 `clarification_required` 응답의 `clarification`에 원래 질문과 선택지가 담깁니다. 화면은 사용자가 선택하거나 입력한 내용을 `query`로, 원래 질문을 `clarification_original`로 보내며 기존 문서 범위를 전달합니다. 답변의 `clarification_reason`과 API 로그에서 확인 질문이 표시되거나 생략된 이유를 확인할 수 있습니다.

**문서 관리**의 `POST /api/v1/search/uploads`는 로그인한 업로더와 관리자만 호출할 수 있습니다.
`search_term`은 팀명·상위부서명·사번·이름·원본 파일명을 통합 검색하고,
`asset_type`, `registered_from`, `registered_to`는 선택 조건입니다.
`sort_by`는 `title`, `asset_type`, `registered_date`를 지원하고 `sort_direction`은
`asc` 또는 `desc`입니다. 기본값은 `registered_date`와 `desc`입니다.
정렬을 바꾸면 첫 페이지부터 조회하고 이후 페이지에는 같은 정렬과 `next_cursor`를 사용합니다.
그리드 삭제는 `DELETE /api/v1/assets/{asset_id}`로 자산을 논리 삭제합니다.

내부 시스템은 세션/API 키 없이 다음 endpoint를 호출할 수 있습니다.

```http
POST /api/v1/external/answer
Content-Type: application/json 또는 text/plain
```

JSON 객체·JSON 문자열·일반 문자열을 지원하며 요청 본문은 16KiB 이하입니다. JSON의
`stack_trace` 필드를 사용하면 예외 유형, root cause, 오류 코드, Java frame,
애플리케이션 frame과 fingerprint를 구조화하고 package/class/method 검색어를 추가합니다.
응답은 공통 `answer`, `generation_status`, `notices`, `results`와 함께
`request_type`, 필요 시 `stack_trace_analysis`를 포함합니다. 무인증 endpoint이므로
운영 배포에서는 방화벽/reverse proxy로 사내 허용 대역만 접근시켜야 합니다.

JSON 요청의 `include_chunks`는 응답에 검색 근거를 포함할지 결정합니다. 생략하거나
`true`이면 `results`와 `chunks_included=true`를 반환합니다. `false`이면 검색 결과를
내부 LLM 문맥으로는 동일하게 사용하지만 응답의 `results`를 제거하고
`chunks_included=false`를 반환합니다. `generation_status`, `notices`, 스택트레이스 분석은
두 방식 모두 유지됩니다.

### 6.1 문서관리 통합검색과 버전 비교

`POST /api/v1/search/uploads`의 `search_term`은 팀명·상위부서명·등록자 사번과 이름·원본 파일명을 조회합니다.
`|`로 구분한 최대 4개 단서를 같은 문서에 모두 적용합니다. `include_content=true`이면 다중 단서는 저장 본문도
문자열로 비교하고, 단일 단서는 기존 의미 검색 후보를 결합할 수 있습니다. `asset_type`, 등록일 범위, 열 정렬 및
커서 페이지 이동을 지원합니다. **질문하기**로 선택한 버전은 문서조회 API의 `document_version_id`로 전달됩니다.

**버전 비교** 요청에는 `before_version_id`와 `after_version_id`를 지정합니다. 일반 문서의 문단·조항이나
저장된 JAR 심볼을 비교해 추가·삭제·수정 건수와 전후 발췌를 반환합니다. 대형 JAR는 `comparison_id`로 상태를
조회합니다. 창을 닫아도 서버 작업은 계속되며, 같은 버전 쌍으로 다시 요청하면 저장된 결과를 확인할 수 있습니다.

### 6.2 추천 질문과 검색 해석

첫 화면 추천은 `GET /api/v1/search/question-sources`로 후보 자료를 얻고 `POST /api/v1/chat/verify-questions`로
검증합니다. 답변 뒤 추천은 `POST /api/v1/chat/followup-questions`에서 생성·검증합니다. 화면에 표시한 추천을
그대로 보내면 검색에 사용한 단서를 `suggested_search_query`로 전송합니다. `search_intent`는 최종 검색 질문과
표시용 단서를 담고, `search_scope`는 실제 적용한 범위와 대상 문서를 담습니다.

### 6.3 장애 로그 해결 가이드

`incident_guide.html`은 `POST /api/v1/incident-guide/analyze`에 최대 1,000,000자의
`log_text`, 선택 질문, 최근 대화와 검색 제한을 보냅니다. `service/log_guidance.py`가 오류
의심 행 주변, 오류 코드, 예외, 최하위 원인과 애플리케이션 프레임을 추출하고
`service/search.py`가 관련 문서·로그·Java 심볼을 검색합니다. 입력 로그의 핵심 구간과
검색 결과는 `service/incident_guidance.py`에서 관리자 템플릿과 함께 LLM 문맥으로
조립됩니다.

응답은 `answer`, `generation_status`, 입력 로그의 구조화 `analysis`, 디컴파일 안내
`notices`와 화면 도식용 `diagram`을 포함합니다. 실제 로그와 일치한 소스코드 발췌와 주석은 `source_evidence`로
반환되어 화면의 기본 접힘 영역에 표시됩니다. Word에는 가이드 본문이 포함됩니다.
`GET /api/v1/incident-guide/template`은 인증 사용자가 읽을 수 있고,
`PUT`은 `authorize_admin`을 통과한 관리자만 사용할 수 있습니다.

## 7. 유형별 worker 처리

| Asset 유형/확장자 | 파서 | 주요 산출물 |
|---|---|---|
| document `.pdf` | Docling + 표 정규화 | docling.json, canonical.json, markdown, chunks |
| document·incident `.docx` | python-docx | 문단·표 행 청크 |
| document·incident `.doc/.xls/.ppt` | LibreOffice 변환 후 Office 파서 | 문단·표·슬라이드 청크 |
| document·incident `.xlsx/.pptx` | openpyxl·python-pptx | 시트·슬라이드 청크 |
| document `.txt/.md` | 텍스트 파서 | 문단 기반 청크 |
| incident `.txt/.md` | 장애 필드 파서 | 증상·원인·조치·결과 구조화 |
| error_trace `.log/.txt` | 로그/스택 파서 | 오류 이벤트, 코드, stack frame |
| source_code `.py` | Python AST | 클래스·함수 심볼과 라인 |
| source_code `.java` | 순수 Python Java 안전 분석기 | 패키지·클래스·메서드·예외·오류코드 |
| source_code `.jar` | CFR + Java 안전 분석기 | 디컴파일 소스, JAR index, 심볼·예외·오류코드 |
| 기타 코드 | 파일 청크 | 저장소·브랜치·논리 경로 |

모든 파서는 공통 `Item` 목록과 report를 반환합니다. worker는 Item 수와 embedding 벡터
수가 같은지 확인한 뒤 `jobs.complete_job()`의 단일 트랜잭션으로 저장합니다.

## 8. 오류 응답과 화면 확인 기준

| 상황 | HTTP/상태 | 화면/운영자 조치 |
|---|---|---|
| 인증 활성화 후 세션 누락·만료 | `401` | 로그인 화면으로 이동해 재인증 |
| `login.py` 로드 실패 | `503` | 설정된 모듈 경로와 `login_call()` 구현 확인 |
| 허용하지 않은 유형·확장자 | `422` | Asset 유형과 파일 확장자 확인 |
| 빈 파일 | `422` | 원본 파일 확인 |
| 용량 초과 | `413` | nginx HTML 응답은 `client_max_body_size`, 앱 JSON 응답은 `max_upload_mb` 확인 |
| 기존 문서 후보 발견 | `409` + `duplicate_confirmation_required` | 새 버전 또는 별도 신규 문서 선택 |
| 유사 파일명 감지 | `409` + `similar_filename_confirmation_required` | 같은 유형 한 건을 새 버전으로 연결하거나 별도 등록 선택 |
| 확인 대상 Asset 불일치 | `409` | 후보를 다시 조회한 뒤 선택 |
| 동일 원본 SHA-256 중복 | `409` | 기존 버전 확인 |
| DB 준비 안 됨 | `/health/ready` `503` | PostgreSQL/DSN/스키마 확인 |
| worker 처리 오류 | job `queued` 또는 `failed` | `error_detail`, attempts 확인 |
| 관련 문서 없음 | `200`, `generation_status=out_of_scope` | 지원 범위 안내, LLM 미호출 |
| LLM 장애 | `200`, `generation_status=unavailable` | 검색 결과·원문 확인, 모델 서버 점검 |
| 디컴파일 근거 포함 | `200`, `notices` 포함 | line보다 package/class/method 우선 확인 |
| 관리자 권한 없음 | `403` | `user_access_roles` 또는 부트스트랩 관리자 사번 확인 |
| 관리자 청크 임베딩 실패 | `502` | 임베딩 URL·모델·응답 차원 확인, 기존 청크는 유지 |

## 9. 코드 리뷰 체크리스트

### 화면 변경

- HTML `name`과 `ingestion.upload()` Form 파라미터가 동일한가?
- 로그인 비밀번호와 원문 세션 토큰이 DB·로그·응답에 남지 않는가?
- 임시 모드에서는 공통 임시 사용자를, 인증 모드에서는 HttpOnly 세션을 검증하는가?
- Asset ID를 사용자에게 직접 입력시키지 않고 후보 선택값으로만 전송하는가?
- 기존 문서 후보가 자동 병합되지 않고 사용자 확인 단계를 거치는가?
- 새 terminal 상태가 추가되면 polling 종료 조건도 변경했는가?
- 브라우저 검증만 믿지 않고 서버 검증도 존재하는가?
- 관리자 화면이 raw vector를 직접 입력·노출하지 않는가?
- 관리자 청크 삭제 전에 영구 삭제와 연결 데이터 cascade를 명확히 안내하는가?

### API 변경

- route는 HTTP 책임만 갖고 SQL을 repository에 위임하는가?
- 내부 `source_path`, `worker_id`, lease 정보가 응답에 노출되지 않는가?
- 오류가 401/404/409/422/503 등 의미 있는 상태 코드로 변환되는가?

### DB·queue 변경

- Version과 Job 생성이 한 트랜잭션인가?
- 다중 worker claim에 `FOR UPDATE SKIP LOCKED`가 유지되는가?
- lease를 잃은 worker가 결과를 덮어쓰지 못하는가?
- 재처리 시 이전 부분 청크가 남지 않는가?

### 보안·DRM 변경

- 업로드 경로가 설정된 upload_root 내부인지 확인하는가?
- subprocess를 shell 문자열로 실행하지 않는가?
- 복호화 평문 임시파일이 성공·실패 모두에서 삭제되는가?
- 비밀값이 YAML, 로그, API 응답에 포함되지 않는가?

### 검색 변경

- exact/FTS/vector 모든 lane에 같은 보안·수명주기 필터가 적용되는가?
- embedding 차원과 PostgreSQL `vector(N)`이 일치하는가?
- 사용자 표시 원문과 embedding용 문장을 혼동하지 않는가?
- 검색 결과에 Asset/Version/파일/페이지 또는 라인 근거가 포함되는가?
- 브라우저 채팅과 외부 API가 `answer_documents()`의 같은 검색·답변 정책을 사용하는가?
- JAR 근거가 포함되면 디컴파일 라인 차이 안내가 답변과 `notices`에 표시되는가?
- 무관한 질문은 LLM을 호출하지 않고 `out_of_scope`로 구분되는가?

## 10. 관련 검증

자동 통합 테스트는 `tests/integration/test_postgres_service.py`에 있습니다. PostgreSQL
테스트 DSN을 설정하면 상태 확인, 인증, Asset CRUD, 업로드, worker, pgvector 적재와
검색 round-trip을 검증합니다. 실행 방법은 `tests/integration/README.md`를 참고합니다.
