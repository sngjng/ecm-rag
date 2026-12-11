# ECM 문서 자산화 플랫폼

Python 3.11 기반의 폐쇄망 ECM(Enterprise Content Management) 문서 자산화
플랫폼입니다. 조직에서 생성·수집되는 비정형 문서를 표준화된 자산으로 등록하고,
원본과 변환 산출물, 메타데이터, 처리 이력 및 검색 인덱스를 일관되게 관리하는 것이
이 프로젝트의 목적입니다.

RAG는 보험약관 질의응답 같은 특정 업무를 위한 최종 목적이 아니라, 자산화된 ECM
문서를 정확하게 탐색하고 향후 사내 LLM·OpenWebUI 등에서 재사용할 수 있도록 하는
검색 기술 계층입니다. PostgreSQL 17의 관계형 데이터, Full Text Search, `pg_trgm`,
`pgvector`를 하나의 문서 자산 원장으로 사용합니다.

## 프로젝트 목표

- 사내 문서와 기술 자료를 단일 업로드 경로로 접수하고 자산 식별자를 부여
- 원본 문서, DRM 처리 결과, canonical artifact와 검색 청크의 계보(lineage) 보존
- 문서 유형별 파싱·정규화·청킹을 통한 재사용 가능한 표준 데이터 생성
- 문서 메타데이터, 버전, 처리 상태, 오류 및 재처리 이력을 PostgreSQL에서 관리
- 일반 문서의 PDF·PPTX·XLSX·DOCX·TXT·Markdown 업로드 및 검색 청크 변환
- PPTX 포함 이미지의 EasyOCR 텍스트 추출과 Profile별 CPU·GPU·자동 장치 선택
- 키워드·식별자·벡터 기반 통합 검색으로 ECM 문서의 발견성과 활용성 향상
- 대량 장애 로그에서 오류 코드·예외·호출 프레임을 추출하고 내부 지식 검색과 관리자
  템플릿을 결합한 해결 가이드 생성
- API와 worker를 분리하여 접수 서비스와 대용량 문서 처리 프로세스를 독립 운영
- 환경별 차이를 YAML profile로 분리하여 폐쇄망 운영환경의 변경 비용 최소화

## 프로젝트 범위

이 프로젝트는 특정 보험상품이나 보험약관을 대상으로 답변을 생성하는 서비스가
아닙니다. ECM 문서의 수집, 변환, 구조화, 보존, 추적, 검색 및 외부 서비스 연계를 위한
공통 기반을 구축합니다. 현재 구현에는 검색 근거 기반 LLM 답변 화면과 내부 시스템용
질의응답 API까지 포함되며, 업무별 프롬프트나 별도 UI는 동일 검색 API 위에 확장할 수
있습니다.

## 처리 대상

- 사내 규정·지침·보고서·계약서·업무 문서: 원본과 Docling JSON을 자산으로 보존
- 운영 매뉴얼·제조사 가이드·기술 문서: 문서 구조와 표·문단 정보를 정규화
- Office 원본: DOCX·XLSX·PPTX를 처리하며, DOC·XLS·PPT는 Worker에서 LibreOffice로 변환한 뒤 처리
- 장애 이력: 증상·원인·조치·결과를 구조화하고 의미 검색용 문장을 별도 생성
- 에러 로그·스택 트레이스: 에러코드 exact 검색과 frame 위치 검색
- Python/Java/SQL/JavaScript/Shell/YAML: AST 또는 파일 단위 코드 검색
- Java JAR: CFR 디컴파일 후 package/class/method 심볼과 벡터 검색

## 실행 구조

```text
로그인 / 업로드 / 검색 / 장애 해결 / 관리자 HTML / OpenWebUI / 내부 시스템
        │
        ▼
FastAPI
  ├─ /api/v1/assets       Asset CRUD
  ├─ /api/v1/ingestion    파일/작업 접수
  ├─ /api/v1/search       ECM 자산 통합 검색
  ├─ /api/v1/chat         검색 근거 기반 LLM 질의응답
  ├─ /api/v1/incident-guide  장애 로그 분석·해결 가이드·템플릿 관리
  ├─ /api/v1/admin        RDB 자산·pgvector 청크·처리 작업 관리
  ├─ /api/v1/external/answer  내부망 무인증 질의·스택트레이스 분석
  └─ /api/v1/assets/.../download  원본 다운로드(인증 활성화 시 세션 검증)
        │
        ▼
PostgreSQL queue ◀──── 별도 Python worker
                         │
                         ├─ Java DRM adapter
                         ├─ 유형별 parser/chunker
                         ├─ BGE-M3 embedding API
                         └─ PostgreSQL + pgvector 적재
```

편집 가능한 전체 구성도는 [ARCHITECTURE_EDITABLE.mmd](ARCHITECTURE_EDITABLE.mmd),
설계 설명은 [ARCHITECTURE.md](ARCHITECTURE.md), 변경 작업 기록은
[WORKLOG_PGVECTOR.md](WORKLOG_PGVECTOR.md)를 참고하세요. 업로드 화면의 입력 필드부터
호출 API, DB queue, worker와 검색까지 이어지는 코드 리뷰용 업무 흐름은
[SCREEN_API_WORKFLOW.md](SCREEN_API_WORKFLOW.md)에 정리되어 있습니다.

회사망 PC 최초 설치, 연동 설정, 기동·점검·백업·장애 대응 및 소스 디버깅 절차는
[운영자 매뉴얼](OPERATIONS_MANUAL.md)을 기준 문서로 사용하세요.
시스템 구성도와 기술 목록, 화면별 사용법은 [사용 가이드](USER_GUIDE.md)에서 확인할 수 있습니다.

## 설치

Rocky Linux 9의 Python 3.11 가상환경에서 대상 서버의 CPU/CUDA에 맞는 PyTorch wheel을
먼저 준비한 뒤 의존성을 수작업으로 설치합니다.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

PostgreSQL 17에서 DBA 권한으로 다음 스키마를 적용합니다. `vector(1024)`는 기본
BGE-M3 차원과 일치합니다. 다른 차원의 embedding 모델을 사용할 때는 스키마의
`vector(N)`도 일치해야 합니다. YAML profile에서 차원을 변경한 뒤 설치 SQL을 렌더링할
수 있습니다.

Rocky Linux 9 폐쇄망 테스트 서버에서 PostgreSQL 17·pgvector를 rootless Podman으로
신규 구축할 때는 이미지/RPM 반입, bind mount, SELinux, 빈 DB 초기화와 자동기동 절차를 포함한
[`PODMAN_POSTGRESQL_PGVECTOR_SETUP.md`](PODMAN_POSTGRESQL_PGVECTOR_SETUP.md)를 따릅니다.

```bash
python scripts/render_pgvector_sql.py --output artifacts/sql/001_pgvector.rendered.sql
psql -d ragdb -f artifacts/sql/001_pgvector.rendered.sql
```

## 환경 설정

일반 설정은 YAML에서, DB 비밀번호와 외부 모델 주소 등 서버별 값은 환경 변수에서 관리합니다.

사내 EAI 구현 `login.py`는 추후 프로젝트에 별도로 배치합니다. 애플리케이션은
`service/login_adapter.py`를 통해 인증이 활성화된 경우에만 `login_call()`을 지연
호출합니다. 기본값은 계속 `RAG_AUTH_ENABLED=false`이며, 이 경우
첫 화면 `/`에서 `spl_upload.html`을 바로 표시하고 세션 없이 업로드·검색을 사용할 수
있습니다. 업로드 감사 이력에는 `temporary / 임시 사용자 / IDC본부`가 기록됩니다.
사내 테스트 환경에서 Java 경로를 설정하고 `.env`의 `RAG_AUTH_ENABLED=true`로 변경하면
로그인·HttpOnly 세션 검증이 적용됩니다. 임시 모드에서는 8300 포트를 승인된 사내 대역에만
노출해야 합니다.

```bash
export RAG_PROFILE=rockylinux9
export RAG_DB_DSN='postgresql://raguser:비밀번호@127.0.0.1:5432/ragdb'
export RAG_AUTH_ENABLED=false
export RAG_AUTH_PYTHON_MODULE='login'
export RAG_AUTH_JVM_PATH='/Product/jdk/open/jdk-21.0.11+10/lib/server/libjvm.so'
export RAG_AUTH_JAVA_DIR='/Appl/chatllm/java'
export RAG_AUTH_COMMAND='/srv/ecm-rag/bin/company-auth-wrapper'
export RAG_RERANK_MODEL_PATH='/srv/models/bge-reranker-v2-m3'
export RAG_DOCLING_ARTIFACTS='/srv/models/docling'
export RAG_DRM_COMMAND='/srv/drm/bin/decrypt-wrapper'
export RAG_JAVA_COMMAND='java'
export RAG_CFR_JAR_PATH='/srv/ecm-rag/tools/cfr-0.152.jar'
```

JAR 업로드는 Python 패키지를 추가로 설치하지 않습니다. JDK의 `java` 실행 파일과
별도로 반입한 CFR JAR가 필요합니다. 업로드 화면에서 자산유형을 `소스 코드`로 선택하면
`.jar`를 접수할 수 있으며, worker가 클래스를 실행하지 않고 디컴파일한 Java 소스를
클래스·메서드 단위로 임베딩합니다. 질문에 Java stack trace를 붙여 넣으면 검색기가
`package + class + method`를 `rag.code_symbols`와 먼저 정확 매칭한 뒤 FTS·pgvector
결과와 결합합니다. JAR 디컴파일 소스와 단일 `.java` 파일은 동일한 공통 분석기를
사용하여 `throws`, `throw new`, `catch`, Exception/Error/Throwable 유형과 업무 오류
코드를 청크 metadata 및 embedding 문맥에 함께 저장합니다.

기존 문서 후보는 동일 SHA-256, 동일 `repository + logical_path`, 동일 파일명 또는
대소문자·공백을 정규화한 정확한 제목 일치로 제시합니다. 이 후보가 없으면 파일명이 비슷한 자산을
**유사 문서 확인** 목록에 표시합니다. 같은 자산유형의 문서 한 건을 선택해 **선택 문서의 새 버전으로 등록**하면
수정본을 기존 이력에 연결합니다. 기존 문서를 유지하거나 선택한 문서를 삭제한 뒤 별도로 등록할 수도 있습니다.

- 로컬 개발: `config/profiles/local.yaml`
- 폐쇄망 통합 테스트: `config/profiles/test.yaml`
- 외부 서비스 없는 자동 테스트: `config/profiles/unit-test.yaml`
- Rocky Linux 9 운영: `config/profiles/rockylinux9.yaml`

`RAG_PROFILE`이 위 YAML 중 하나를 직접 선택하며 다른 YAML과 병합하지 않습니다. DB DSN,
모델 주소·이름, 비밀값과 서버별 경로는 프로젝트 루트 `.env`에 두고 선택된 YAML의
`${ENV_NAME}` 표현식으로 주입합니다.

## 프로세스별 실행

### sngjng 계정 일괄 실행

API와 Worker는 sudo 없이 전용 스크립트로 함께 시작·종료할 수 있습니다. 스크립트는
자신의 위치를 기준으로 프로젝트 루트를 계산하므로 실행 디렉터리와 무관합니다.

```bash
cd /mnt/c/Users/HDS/Documents/ChatGPT/ecm-rag
chmod 750 bin/start.sh bin/stop.sh

bin/start.sh
bin/stop.sh
```

- 기본 실행 계정: `sngjng`
- PID: `artifacts/run/`
- 로그: `artifacts/logs/api.log`, `artifacts/logs/worker.log`
- 선택 환경변수: `ECM_RAG_HOST`, `ECM_RAG_PORT`, `ECM_RAG_PYTHON`, `ECM_RAG_STOP_TIMEOUT`
- 동시성 환경변수: `ECM_RAG_API_WORKERS`, `ECM_RAG_API_LIMIT_CONCURRENCY`,
  `ECM_RAG_API_BACKLOG`, `ECM_RAG_WORKER_PROCESSES`, `ECM_RAG_DB_POOL_MAX_SIZE`
- `.env`가 있으면 시작 시 자동으로 읽습니다.
- 시작 전에 `sql/002_session_auth_audit.sql`부터
  `015_version_comparisons.sql`까지 반복 적용할 수 있는 증분 SQL을 자동 적용합니다.
- 원본 파일은 `server.max_upload_mb` 설정에 따라 현재 1건당 최대 10MiB까지 허용합니다.

### 다중 사용자 부하 보호

기본값은 API worker 2개, 문서 처리 worker 2개입니다. API 프로세스마다 동시 요청을
100건으로 제한하고 대기 socket backlog는 256으로 제한합니다. PostgreSQL의
`queued + processing` 작업이 100건에 도달하면 신규 업로드를 HTTP 429와
`Retry-After` 헤더로 거부하여 파일 저장소와 처리 서버를 보호합니다.

문서 처리 worker는 작업을 한 건씩 가져가며 PostgreSQL `FOR UPDATE SKIP LOCKED`로
서로 다른 작업을 안전하게 나눠 처리합니다. 동일 SHA-256 원본이 동시에 접수되면
PostgreSQL advisory lock으로 한 요청만 등록 단계에 진입시키고 나머지는 재시도 가능한
HTTP 409로 응답합니다. 서버 사양에 따라 YAML 기본값 또는 위 환경변수를 조정합니다.

API와 문서 worker의 각 OS 프로세스는 동기 PostgreSQL connection pool을 하나씩
보유합니다. 기본 프로세스별 상한은 10이며 전체 예상 상한은
`(API worker 수 + 문서 worker 수) × ECM_RAG_DB_POOL_MAX_SIZE`입니다. PostgreSQL의
`max_connections`에서 운영·관리 연결 여유를 제외한 범위로 설정해야 합니다. 검색 시
embedding과 reranker는 DB 연결 밖에서 실행되어 느린 모델 호출이 연결을 점유하지 않습니다.

### 개별 실행

```bash
# API: 파일 저장과 PostgreSQL 작업 등록까지만 수행
python -m uvicorn service.api:app --host 0.0.0.0 --port 8300

# Worker: DRM, 파싱, 청킹, 임베딩, 적재를 독립 수행
python -m service.worker
```

상태 확인:

```bash
curl http://127.0.0.1:8300/health/live
curl http://127.0.0.1:8300/health/ready
```

현재 임시 모드의 첫 화면 `/`은 간편 업로드이며 `/login`도 `/`로 이동합니다. 간편
업로드는 `/spl_upload.html`, 상세 업로드는 직접 주소 `/upload.html`, 문서 질의응답은
`/search.html`, 문서 관리는 `/document_management.html`, 로그분석은
`/incident_guide.html`, 검색 문서의 Markdown 열람은 `/md_view.html`,
관리자 페이지는 `/admin.html`에서 사용합니다. 업무 메뉴는 공통 좌측 메뉴에 표시됩니다.
데이터 관리 메뉴는 `/api/v1/auth/me` 응답에서 관리자 권한이 확인된 사용자에게 표시됩니다.
인증을 활성화하면
`/login`에서 로그인 후 간편 업로드로 이동합니다. 기존
DB에는 `sql/002_session_auth_audit.sql`부터
`sql/015_version_comparisons.sql`까지 추가 적용해야 합니다.

인증을 활성화한 local/test/unit-test profile의 화면 확인 계정은 `test / test`입니다.
운영 `rockylinux9` profile은 `python_module` provider가 프로젝트 루트 `login.py`의
`login_call()`을 호출합니다.

`admin.html`의 화면 제목은 **관리자 페이지**이며, 좌측 메뉴에서는 **데이터 관리**로 접근합니다.
`assets` 메타데이터 조회·수정·논리 삭제·복구, 버전 조회, 자산유형과 답변 템플릿 관리,
`chunks`의 생성·조회·수정·물리 삭제, 실패 작업 재시도를 지원합니다. 청크 본문을 등록하거나
수정하면 임베딩 서버를 호출해 pgvector를 자동 생성하므로 사용자가 raw vector를 직접
입력하지 않습니다. 자산 삭제는 `deleted_at`만 기록하므로 Version과 청크의 embedding은
DB에 보존되고 일반 검색에서만 제외됩니다. 청크 물리 삭제는 해당 행의 embedding과 연결된
오류 이벤트·스택 프레임·코드 심볼도 함께 삭제합니다.
권한은 PostgreSQL의 `user_access_roles`에서 관리합니다. 뷰어는 조회 화면, 업로더는
관리자 화면을 제외한 기능, 관리자는 모든 화면과 권한 관리를 사용할 수 있습니다.
미등록 사원은 업로더 권한이 적용되며 권한 변경 시 기존 세션은 즉시 폐기됩니다. 최초
관리자는 `.env`의 `RAG_AUTH_ADMIN_EMPLOYEE_IDS`에 사번을 쉼표로 구분해 지정합니다.
인증 비활성 임시 사용자는 업로더 권한으로 동작하며 관리자 화면/API에는 접근할 수 없습니다.

원본과 변환 산출물은 PostgreSQL 데이터 디렉터리와 별도로 저장됩니다.

| profile | 원본 | 변환·디컴파일 산출물 |
|---|---|---|
| local/default | `artifacts/uploads` | `artifacts/processed` |
| test | `artifacts/uploads` | `artifacts/processed` |
| unit-test | `artifacts/unit-test/uploads` | `artifacts/unit-test/processed` |
| rockylinux9 | `.env`의 `RAG_UPLOAD_ROOT` | `.env`의 `RAG_ARTIFACT_ROOT` |

PostgreSQL의 실제 데이터 디렉터리는 DB 설치 방식이 관리하며 `SHOW data_directory;`로
확인합니다. DB 백업과 위 파일 경로 백업은 같은 시점의 세트로 보관해야 합니다.
운영 원본을 다른 경로로 이전할 때는 `rag.asset_versions.source_path`도 갱신합니다. `prod` 전용 수동 절차는 [운영 매뉴얼](OPERATIONS_MANUAL.md#124-운영-업로드-원본-경로-이전)을 참고하세요.

## 검색

```bash
curl -b session.cookie \
  -H 'Content-Type: application/json' \
  -d '{"query":"전자결재 연계 운영지침과 관련 장애 이력","limit":5}' \
  http://127.0.0.1:8300/api/v1/search
```

검색은 식별자 exact/substring, PostgreSQL FTS, pgvector cosine 후보를 RRF로 합친 뒤
`retrieval.max_vector_distance` 관련성 기준을 적용합니다. 기준을 통과한 문서가 없으면
일반대화로 판단해 LLM을 호출하지 않고 문서 관련 질문만 지원한다는 안내를 반환합니다.
YAML에서 활성화한 경우 원격 또는 로컬 reranker를 적용합니다. 최신·승인 버전 우선 정책도
YAML로 조정할 수 있습니다. `/api/v1/chat`은 이 검색 결과를 로컬 OpenAI 호환 LLM에
전달해 출처 번호가 포함된 답변과 근거 검색 결과를 함께 반환합니다. LLM 장애 시에도
검색 결과는 유지되며 `generation_status=unavailable`로 상태를 구분합니다.

LLM 연결 정보와 생성 제한은 코드가 아닌 선택된 `config/profiles/*.yaml` 및 `.env`로 관리합니다.
`context_window_tokens`는 실제 모델 context와 동일하게 설정해야 하며, 서비스는
`max_tokens`, `prompt_safety_tokens`, 최근 대화 이력을 제외한 남은 예산만 검색 근거에
사용합니다. 그래도 모델이 context 초과를 반환하면 이력을 제거하고 근거를 절반으로
줄여 재시도합니다. timeout·연결 오류와 HTTP 408/429/5xx도 YAML의 `max_attempts`,
`retry_backoff_seconds`, `retry_max_backoff_seconds` 범위에서 지수 backoff로 재시도합니다.
LLM과 embedding 호출은 프로세스별 HTTP keep-alive client를 재사용합니다.

```bash
export RAG_LLM_URL='http://LLM서버:포트/v1'
export RAG_LLM_MODEL='운영-모델명'
export RAG_LLM_API_KEY='필요한 경우에만 설정'
```

검색 결과는 같은 자산을 카드 한 건으로 묶습니다. 카드에서 추가 근거를 펼치면 기존 인용 번호와
페이지·라인을 확인할 수 있고, **원문 다운로드**를 누르면 해당 버전의 원본이 내려받아집니다.
인증 활성화 후에는 세션 쿠키도 확인합니다.
서버는 DB 경로를 그대로 신뢰하지 않고 `paths.upload_root` 내부 파일인지 재검증합니다.

### 문서조회 후속 질문

답변의 인용 번호를 누르면 해당 원문 발췌를 확인할 수 있습니다. 운영 환경에서 검색 품질을 반복 점검하려면 [문서조회 품질 평가 가이드](evaluation/DOCUMENT_QA.md)의 20문항 평가를 사용하세요. 보고서에는 정답 문서 순위, 모델 입력에 정답 문장이 포함됐는지, 답변 문장별 인용 원문이 함께 기록됩니다.

첫 화면에서는 등록 자료의 제목과 유형을, 답변 뒤에는 직전 질문·답변·출처를 바탕으로 추천을 만듭니다.
서버가 질문 문장이나 핵심 단서로 검색해 근거를 찾은 질문만 최대 3개 표시합니다. 추천을 그대로 보내면
검증된 검색어로 근거를 조회하고, 화면에 표시된 질문을 기준으로 답변합니다.

문서조회에서 이어지는 질문은 직전 결과의 문서 버전으로 범위를 제한합니다. 질문을
**전체 문서에서**로 시작하거나 **새 대화**를 열면 전체 등록 문서를 검색합니다.

| 질문 예시 | 적용 범위 |
|---|---|
| 2025년 이후 등록된 최신 문서만 | 직전 결과 중 2025년 1월 1일부터 등록된 문서의 최신 1건 |
| 3월 15일 이후 등록된 문서만 | 해당 날짜부터 등록된 직전 결과. 대화에서 연도를 알 수 없으면 연도 확인 |
| 가장 최신 문서만 | 직전 결과 중 등록일시가 가장 최근인 1건 |
| [3]번 문서만 | 직전 결과의 인용 번호 [3]이 가리키는 문서 버전 |

날짜는 한국 시간 기준입니다. **이렇게 이해했어요**는 같은 이름의 단서를 한 태그에 묶고 최종 검색 질문을
표시합니다. 버전·등록일·인용 번호 등 실제 적용한 범위와 선택한 문서도 별도로 표시합니다.
좌측 대화 이력은 브라우저에 저장되며 마지막 대화 저장 시점부터 7일간 보관됩니다.

### 문서 관리

로그인한 업로더와 관리자는 **통합검색**에 팀명, 상위부서명, 등록자 사번·이름 또는 원본 파일명을 입력해
등록 문서를 조회할 수 있습니다. `운영팀 | 배포계획 | 김민수`처럼 `|`로 구분해 최대 4개까지 입력하면
같은 문서의 검색 항목에 모든 단서가 포함된 결과만 표시합니다. **문서내용 포함검색**을 켜면 본문도
확인합니다. 자산유형과 등록 기간은 선택 조건입니다. 문서명·자산유형·등록일자
열 제목을 누르면 전체 조회 결과를 오름차순 또는 내림차순으로 정렬합니다. 기본은 등록일자 최신순입니다.

그리드의 **편집**에서 문서명과 자산유형을 변경하거나 자산을 논리 삭제할 수 있습니다.
삭제하면 모든 버전이 문서 목록과 이후 RAG 검색에서 제외됩니다.
관리자는 **데이터 관리 → 문서자산 RDB → 삭제 포함**에서 해당 자산을 복구할 수 있습니다.

행의 **질문하기**는 선택한 버전을 대상으로 문서조회 탭을 엽니다. **버전 비교**는 일반 문서의
문단·조항 또는 JAR의 클래스·메서드 변경을 보여줍니다. 대형 JAR는 백그라운드에서 비교하며 결과는
같은 버전 쌍으로 다시 열 수 있습니다.

### 장애 로그 해결 가이드

`/incident_guide.html`의 **로그분석**은 인증 사용자가 최대 1,000,000자의 운영 로그와 자연어 질문을
입력하는 전용 화면입니다. 서버는 오류 의심 구간, 오류 코드, 예외 클래스, 최하위 원인과
애플리케이션 호출 프레임을 선별하고 PostgreSQL FTS·pgvector·코드 심볼 검색 결과를
LLM 문맥에 결합합니다. 일치한 소스코드 근거는 분석 결과에서 기본으로 접혀 있으며, 펼치면 코드 발췌와
분석 주석을 확인할 수 있습니다.

답변의 `## 2. 주요 오류 코드 및 예외`에는 로그에서 확인된 오류 발생 타임스탬프 또는
시간 범위를 함께 표시합니다. 입력 로그와 내부 RAG 조회 문서·장애 사례·소스 코드를
교차 검증하며, 답변 아래에는 `발생 시각 → 오류·예외 → 근본 원인 → RAG 지식 비교 →
호출 위치 → 대응` 같은 일반 단계가 아니라 스택트레이스의 애플리케이션 프레임을
`호출자 메서드 → 중간 메서드 → 오류 발생 메서드 → 예외 전파` 순서로 재구성합니다.
업로드된 Java/JAR 소스 심볼과 일치한 메서드는 도식에 `RAG 소스 확인`으로 표시합니다.

답변 형식은 `rag.response_templates`의 `incident_resolution_guide` 템플릿으로 관리합니다.
인증 사용자는 현재 템플릿을 읽을 수 있지만 수정 버튼과
`PUT /api/v1/incident-guide/template`은 관리자 역할에만 허용됩니다. 로그 없이 자연어
질문만 전송해도 동일한 내부 검색과 템플릿 형식으로 답변합니다. LLM이 Markdown 제목이나
순서를 누락하면 한 번 재생성하고, 계속 어기면 서버가 템플릿 구조를 보정합니다.
대량 로그에서 실제 LLM 문맥으로 선별할 핵심 구간은 `.env`의
`RAG_INCIDENT_LOG_CONTEXT_CHARACTERS`로 조정하며 기본값은 16,000자입니다. 최종 전달량은
선택 profile의 `models.llm.max_context_characters`와 모델 context window를 넘지 않습니다.
LLM이 `finish_reason=length`를 반환하면 `RAG_LLM_MAX_CONTINUATIONS` 횟수만큼 중단 지점부터
답변을 이어 작성하며 기본값은 2회입니다.

```bash
curl -b session.cookie \
  -H 'Content-Type: application/json' \
  -d '{
    "log_text":"ERROR ORA-00942\\njava.sql.SQLSyntaxErrorException: ORA-00942",
    "question":"가장 가능성이 높은 원인과 안전한 확인 절차를 알려줘",
    "limit":8
  }' \
  http://127.0.0.1:8300/api/v1/incident-guide/analyze
```

기본 템플릿과 저장 템플릿 목록은 `007_incident_guide_template.sql`,
`008_incident_timestamp_template.sql`, `012_named_incident_templates.sql`이 구성합니다.
`bin/start.sh`가 이를 적용합니다. 사용자는 **템플릿** 팝업에서 선택하고 관리자는
**데이터 관리 → 템플릿 관리**에서 등록·수정합니다.

로그분석이 정상적으로 가이드를 생성하면 해당 답변 카드 우측 하단의 `Word 다운로드`
버튼으로 가이드 본문을 `.docx`로 내려받을 수 있습니다. 제목·목록·코드블록 등 답변 형식은 유지되며
별도 **소스코드 근거** 영역은 Word에 포함되지 않습니다. 운영 requirements의 `python-docx`를 사용합니다.

### 내부망 외부 시스템 질의응답 API

`POST /api/v1/external/answer`는 세션 쿠키나 API 키 없이 내부 시스템에서 호출하는
연동 endpoint입니다. Rocky Linux profile은 `0.0.0.0`으로 수신하며 실제 접근 범위는
내부망 방화벽과 reverse proxy에서 제한합니다. JSON 객체, JSON 문자열, 일반 문자열을
모두 받을 수 있고 PostgreSQL/pgvector 검색 결과를 근거로 LLM 답변을 반환합니다.
복사해서 실행할 수 있는 정상·스택트레이스·입력 오류별 curl 명령은
[외부 API curl 테스트 문서](EXTERNAL_ANSWER_CURL_TEST.md)를 참고하세요.

```bash
# JSON 객체: 검색 필터와 결과 제한도 함께 전달 가능
curl -X POST http://서버주소:8300/api/v1/external/answer \
  -H 'Content-Type: application/json' \
  -d '{"query":"장애 대응 절차를 알려줘","limit":5}'

# 일반 문자열
curl -X POST http://서버주소:8300/api/v1/external/answer \
  -H 'Content-Type: text/plain; charset=utf-8' \
  --data-binary '장애 대응 절차를 알려줘'

# 스택트레이스 분석: query에는 담당자가 원하는 분석 방향을 선택적으로 지정
curl -X POST http://서버주소:8300/api/v1/external/answer \
  -H 'Content-Type: application/json' \
  -d '{
    "query":"원인과 관련 소스, 조치 방법을 알려줘",
    "stack_trace":"java.lang.NullPointerException: value\\n at com.company.OrderService.load(OrderService.java:42)",
    "limit":5
  }'
```

JSON 요청에서 `include_chunks=true`(기본값)를 사용하면 응답에 `answer`,
`generation_status`, `results`가 포함됩니다. `false`이면 동일하게 검색 청크로 LLM 답변을
생성하되 HTTP 응답에서 `results`만 제외합니다. 응답의 `chunks_included`로 실제 반환 여부를
확인할 수 있습니다. `results`는 답변에 사용한 문서 청크와 자산·버전·페이지 등의 출처
정보입니다. 후속 질문은 첫 응답의 `results[].asset_id`를 `preferred_asset_ids` 배열로
전달하면 해당 문서를 우선 검색하면서 전체 문서 검색도 병행합니다. 스택트레이스로 판별되면 추가로
`request_type=stack_trace`와 `stack_trace_analysis`가 반환됩니다. 분석 결과에는 fingerprint,
주 예외, 최하위 원인, 오류 코드, 전체 호출 프레임 및 애플리케이션 호출 프레임이 포함됩니다.
원문을 `query` 또는 `text/plain`으로 직접 보내도 자동 판별되지만, 외부 시스템 연동에서는
질문과 원문을 구분할 수 있는 `stack_trace` 필드 사용을 권장합니다.

답변 근거에 JAR 디컴파일 소스가 포함되면 `notices`와 `answer` 본문에 원본 소스 라인
번호와 디컴파일 결과의 라인 범위가 다를 수 있다는 안내가 함께 반환됩니다. 이 경우
라인 번호보다 패키지·클래스·메서드를 우선 기준으로 확인합니다.

실행 중인 외부 endpoint의 지원 입력·오류 응답을 한 번에 확인하려면 표준 라이브러리 기반
테스트 스크립트를 사용합니다. 기본 실행은 12개 케이스를 검사하며, 등록 문서가 반드시
검색되어야 하는 인수시험에서는 실제 문서의 고유 문구를 `--query`에 지정하고
`--expect-results`를 추가합니다.

```bash
cd /mnt/appl/ecm-rag
set -a
source .env
set +a

# 케이스 목록만 확인
"$ECM_RAG_PYTHON" scripts/test_external_answer.py --list

# 전체 계약 시험
"$ECM_RAG_PYTHON" scripts/test_external_answer.py \
  --base-url http://127.0.0.1:8300

# 등록 자료 검색까지 필수 확인
"$ECM_RAG_PYTHON" scripts/test_external_answer.py \
  --base-url http://127.0.0.1:8300 \
  --query "실제로 등록한 문서의 고유 문구" \
  --expect-results
```

로그인부터 검색까지 한 번에 확인하려면 API 호출 예제를 실행합니다. 비밀번호는 명령행
인자 대신 환경변수 또는 보안 입력으로 전달합니다.

```bash
ECM_RAG_PASSWORD=test .venv/bin/python scripts/query_uploaded_documents.py \
  "의료비 선택적복리후생" --asset-type document --limit 3
```

## PostgreSQL 경량 GraphRAG

별도 Graph DB나 Microsoft GraphRAG 패키지를 추가하지 않고 기존 PostgreSQL에 문서의
시스템·서버·애플리케이션·API·DB 엔터티와 방향 관계를 저장합니다. 각 엔터티와 관계는
원문 청크 FK 근거를 가지며, pgvector/FTS 검색 결과에서 1-hop 관계만 확장해 답변 근거와
조회 화면 구성도에 사용합니다. 조회 화면은 폐쇄망 로컬 자원인 Mermaid 11.17.2로
아키텍처 관계를 좌→우, 처리 흐름을 위→아래 순서도로 표시하며 Mermaid 렌더링 실패 시
기존 카드형 구성도로 자동 전환합니다.

`bin/start.sh`가 `009_lightweight_graphrag.sql`을 자동 적용합니다. 신규 업로드는 별도
작업 없이 자동 추출하며, 기존 문서는 다음 명령으로 한 번 재구축합니다.

```bash
set -a; source .env; set +a
"$ECM_RAG_PYTHON" -m scripts.backfill_graphrag --limit 3
"$ECM_RAG_PYTHON" -m scripts.backfill_graphrag
```

환경별 활성화 값은 `.env`의 `RAG_GRAPH_RAG_ENABLED=true`입니다. 테스트 Ollama는
`RAG_GRAPH_RAG_PROVIDER=ollama_generate`, 운영 OpenAI 호환 LLM은
`RAG_GRAPH_RAG_PROVIDER=openai_compatible`을 사용합니다. 그래프 추출 LLM 장애가 발생해도
기존 문서 파싱·임베딩 적재는 완료되며 작업 report에 실패 유형을 남깁니다.

## `login.py` 사내 EAI 로그인

FastAPI의 `POST /api/v1/auth/login`은 인증 활성 상태에서 외부 `login.py`의
`login_call(사번, 비밀번호, 클라이언트 IP)`을 호출합니다. 정상 응답의 `user_id`,
`user_name`, `dept_name`, `up_dept_name`을 PostgreSQL 세션에 snapshot으로 저장하고
업로드 감사 이력에는 사번·성명·부서를 사용합니다.
설정·migration·활성화 절차는
[`LOGIN_INTEGRATION.md`](LOGIN_INTEGRATION.md)를 참고하세요. 기존 Java wrapper가 필요한
환경은 선택적으로 [`JAVA_AUTH_INTEGRATION.md`](JAVA_AUTH_INTEGRATION.md)를 사용할 수 있습니다.

## DRM 계약

`solutions.drm.enabled=true`이면 선택한 provider로 파일을 처리합니다.

- `command`는 실행 파일에 `<input_path> <output_path>`를 전달합니다. 성공 기준은 종료 코드 0과 비어 있지 않은 출력 파일입니다. `timeout_seconds`는 이 방식에 적용됩니다.
- `fasoo_jpype`는 기존 Fasoo SDK JAR과 라이선스를 사용합니다. `fasoo_classpath`, `fasoo_fsdinit_dir`, `fasoo_fsn_code`를 설정하고 필요하면 JVM과 네이티브 라이브러리 경로도 설정합니다. 일반 파일은 그대로 파싱하고 Fasoo FSN 파일은 복호화한 뒤 파싱합니다. `service.drm.encrypt()`는 별도 호출로 FSN 파일을 생성합니다.

복호화 임시 파일은 worker가 삭제하지만,
canonical artifact와 DB 청크에는 평문이 남으므로 별도 접근·보존 정책이 필요합니다.
