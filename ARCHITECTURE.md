# 아키텍처

2026-12-11 기준

## 경계

서비스는 API, 처리 Worker, PostgreSQL, `login.py` 인증·Java DRM 및 외부 모델 adapter
경계로 나뉩니다. 기존 Java 인증 wrapper는 선택 provider로만 유지합니다.
API는 대용량 파싱을 수행하지 않고 파일 저장과 DB 작업 등록까지만 담당합니다. Worker는
독립 프로세스로 `ingestion_jobs`를 확보해 파싱부터 적재까지 수행합니다.

기본값은 실제 사내망 검증 전의 임시 운영 모드로, 공통 `authorize` 의존성이 세션 대신
설정된 임시 사용자 정보를 반환합니다. 따라서 문서 접수 시에도 임시 사번·성명·부서
snapshot을 Version/Job과 원자적으로 감사 이력에 저장합니다. `service/login_adapter.py`는
별도 배치하는 사내 `login.py`의 인증 함수를 호출합니다. `RAG_AUTH_ENABLED=true`로
전환하면 PostgreSQL 서버 세션과 HttpOnly 쿠키 검증을 같은 route에 적용합니다.

임시 모드에서는 브라우저 API도 세션 없이 사용할 수 있습니다. 인증 활성화 후에는
브라우저의 `/api/v1/chat` 등 일반 API가 세션 인증을 사용하고, 사내 다른 시스템용
`/api/v1/external/answer`만 계속 세션/API 키 없이 열립니다. 두 모드 모두 인터넷 공개를
전제로 하지 않으며 방화벽 또는 reverse proxy의 사내 CIDR ACL이 필요합니다.

## 화면과 API 경계

```text
/                       기본 간편 업로드(spl_upload.html)
/login                  임시 모드: / 이동 / 인증 모드: login.py 연동 화면
/spl_upload.html        간편 단건 업로드(자산유형·제목·원본파일)
/upload.html            상세 업로드(upload.html)
/search.html            검색 근거 기반 대화·원문 다운로드
/document_management.html  로그인한 업로더·관리자의 통합검색·문서별 질문·버전 비교·편집
/md_view.html           원문에서 변환한 Markdown 미리보기
/incident_guide.html    대량 장애 로그 분석·템플릿 기반 해결 가이드
/admin.html             RDB 자산·pgvector 청크·처리 작업 관리

/api/v1/assets          Asset CRUD·통계·버전·원문·관계
/api/v1/ingestion       업로드 접수·작업 상태·재시도
/api/v1/search          조건부 인증 검색 결과 API
/api/v1/search/uploads  업로드 이력 기반 통합검색·기간 필터·정렬 API
/api/v1/chat            조건부 인증 검색+LLM 답변 API
/api/v1/chat/verify-questions, /api/v1/chat/followup-questions  추천 검증
/api/v1/assets/{asset_id}/version-comparisons                 버전 비교 접수·결과 조회
/api/v1/incident-guide  인증 로그 분석·관리자 템플릿 관리 API
/api/v1/admin/*         관리자 역할 기반 자산·청크 CRUD·작업 재시도·사용자 권한 관리
/api/v1/external/answer 무인증 내부망 검색+LLM/스택트레이스 분석 API
```

업로드·검색 화면에서 관리자 화면으로 이동할 수 있습니다. 관리자 API는 원시 vector를
클라이언트에 노출하지 않으며 본문 변경 시 임베딩 adapter를 통해 vector를 다시 생성합니다.
자산 삭제는 soft delete, 청크 삭제는 관련 오류 이벤트·코드 심볼까지 cascade되는 물리
삭제입니다. `user_access_roles`의 뷰어·업로더·관리자 역할을 화면과 API 양쪽에서 강제하며
임시 인증 모드는 업로더로 동작해 관리자 기능을 사용할 수 없습니다.

## 데이터 모델

```text
Asset
 ├─ Asset Version
 │   ├─ Ingestion Job
 │   ├─ Chunk ─ Embedding
 │   │   ├─ Chunk Entity ─ Knowledge Entity
 │   │   └─ Relation Evidence ─ Knowledge Relation
 │   ├─ Error Event ─ Stack Frame
 │   └─ Code Symbol
 └─ Asset Relation ─ Asset
Auth Session ─ Employee snapshot
Upload Audit ─ Asset Version + Employee snapshot
Version Comparison ─ Before Asset Version + After Asset Version
Response Template ─ Incident resolution guide + Updater
```

- Asset: 문서·장애·로그·코드의 논리적 정체성과 ECM metadata
- Asset Version: 원본 파일, checksum, lifecycle, 현재 버전, parser lineage
- Chunk: `display_content`와 metadata를 포함한 `embedding_content`를 분리
- Knowledge Entity/Relation: 원문 청크 근거를 가진 시스템·서버·API·DB 등의 엔터티와
  방향 관계. 별도 그래프 DB 없이 PostgreSQL 테이블과 FK로 관리
- Relation: 문서·장애·코드 사이의 references/resolved_by/applies_to 관계
- Auth Session: 해시된 세션 토큰, 사원정보 snapshot, 만료·폐기 상태
- Upload Audit: 문서 접수자와 신규/버전등록 구분을 보존하는 감사 이력
- Response Template: 장애 해결 가이드의 공용 출력 구조와 최종 수정 사번·시각

원본 파일은 DB가 아니라 profile별 `paths.upload_root`에 저장하며 PostgreSQL에는 경로와
checksum을 기록합니다. 파서 산출물과 JAR 디컴파일 결과는 `paths.artifact_root/{version_id}`
아래에 저장합니다. local과 test의 기본 경로는 `artifacts/{uploads,processed}`이며,
Rocky Linux 9의 기본값은 `/srv/ecm-rag/{uploads,processed}`입니다. 운영 원본 이전은
활성 프로필의 경로와 `asset_versions.source_path`를 함께 갱신합니다.

## Worker 복구

작업 확보는 `FOR UPDATE SKIP LOCKED`로 이루어집니다. 처리 중 worker는 heartbeat를
갱신하며, lease가 만료된 작업은 다른 worker가 재획득합니다. YAML의 `max_attempts`를
소진하면 작업은 `failed`로 종료되고 API를 통해 명시적으로 재시도할 수 있습니다.

대형 JAR 비교는 `version_comparisons`에 기록합니다. DB advisory lock으로 전체 워커 중 한 건만
실행하며, 완료 결과는 두 버전과 각 색인 완료 시각을 기준으로 재사용합니다. 일반 문서는 변환 Markdown
또는 저장 청크를 비교하고, JAR는 기존 코드 심볼과 청크 본문 해시를 대조합니다.

## 검색

1. 질문 또는 스택트레이스에서 에러코드·예외·package·class·method를 추출
2. 오류 frame → `code_symbols`와 식별자 exact/substring 후보 검색
3. 질문에 명시된 지식 그래프 엔터티 이름으로 연결 원문 후보 검색
4. PostgreSQL `simple` FTS로 lexical 후보 검색
5. 같은 embedding 모델로 질문을 벡터화해 cosine 후보 검색
6. 후보를 RRF로 결합하고 `max_vector_distance`로 무관한 일반대화 차단
7. 선택적으로 BGE reranker 적용
8. 선택 청크의 1-hop 엔터티 관계와 앞뒤 문맥을 LLM 근거에 추가

신규 문서는 worker가 전체 청크 중 고르게 표본을 선택해 엔터티·관계를 JSON으로 추출합니다.
엔터티 mention과 관계는 반드시 해당 원문 `chunk_id`를 근거로 저장하며, 추출 실패는 원문
색인을 실패시키지 않고 작업 report에 `graph_status=unavailable`로 기록합니다. 조회 화면의
구성도는 저장된 관계 중 답변에서 방향과 관계 표현을 확인할 수 있는 것만 표시합니다.

장애 해결 화면은 입력 로그의 오류 의심 구간을 최대 16,000자의 LLM 근거로 축약하고,
구조화한 오류 코드·예외·애플리케이션 프레임을 검색 질의에 추가합니다. 검색 청크는 최종
가이드 생성의 교차 검증 근거로 사용합니다. 스택과 일치한 코드 발췌와 주석은 응답의 `source_evidence`에 담습니다.
로그의 타임스탬프를 오류 발생 행과 연결합니다. 브라우저 도식은 stack frame의 기록
순서를 뒤집어 호출자→중간 메서드→오류 발생 메서드→예외 전파 흐름을 표시하고,
RAG에서 일치한 Java/JAR 심볼 여부를 표시합니다.

기본 검색은 선택한 profile의 현재·승인 버전 정책을 따릅니다. 날짜·최신·인용 번호를
지정한 대화형 후속 질문은 직전 결과의 버전만 검색합니다. PostgreSQL 등록 정보로 날짜를
판별하고 승인 및 삭제 상태를 확인합니다.
추천 질문은 표시 전에 실제 검색으로 검증합니다. 핵심 단서를 사용하면 검색에는 검증된 단서를,
답변 생성에는 사용자에게 표시한 질문을 전달합니다.

문서 관리는 업로드 감사 이력과 문서 버전을 결합합니다. 팀명·상위부서명·등록자 사번과 이름·원본 파일명에
최대 4개의 `|` 검색어를 AND 조건으로 적용합니다. 문서내용 포함검색의 다중 단서는 본문 문자열에서도 비교하며,
단일 단서에서는 본문 하이브리드 검색 후보를 통합합니다. 결과는 선택한 열로 정렬하고 커서로 페이지를 이동합니다.

JAR는 CFR subprocess로 소스 형태를 복원하지만 대상 바이트코드를 실행하지 않습니다.
복원된 `.java`와 직접 업로드한 `.java`는 같은 순수 Python 분석기를 사용해 심볼,
`throws`/`throw new`/`catch`, Exception/Error/Throwable 유형과 업무 오류코드를 metadata와
embedding 문맥에 저장합니다. 답변 근거가 디컴파일 코드이면 원본 스택트레이스 line과
복원 소스 line 범위가 다를 수 있다는 안내를 `notices`와 답변 본문에 추가합니다.

## 중복과 작업 복구

- 후보 조건: 동일 SHA-256, 동일 repository+logical_path, 동일 파일명, 또는 대소문자·공백을
  정규화한 정확한 제목 일치
- 제목 유사도만으로는 후보를 만들지 않으며 후보가 있어도 자동 병합하지 않음
- 일반 후보가 없으면 유사 파일명 목록을 표시합니다. 같은 유형 한 건을 선택해 새 버전을 연결할 수 있으며,
  서버는 접수 트랜잭션에서 선택한 기존 버전이 그대로인지 확인합니다.
- 성공한 동일 SHA-256 Version은 거부하고, 이전 처리 실패 건은 기존 작업을 재접수
- JAR 장기 작업은 검사·디컴파일·Java 분석·임베딩·저장 단계와 처리 건수를 heartbeat에 기록

## 설정

코드는 환경별 경로·포트·모델명을 두지 않습니다. `.env`의 `RAG_PROFILE`이
`config/profiles/{RAG_PROFILE}.yaml` 하나를 직접 선택하고 환경 변수 표현식을 치환합니다.
DSN, 외부 모델 API 키, 선택적인 Java 인증 wrapper 경로처럼 민감하거나 서버별인 값은
`.env`에서만 주입합니다.

대표 환경 변수는 `RAG_DB_DSN`, `RAG_LLM_*`, `RAG_EMBED_*`, `RAG_AUTH_JVM_PATH`,
`RAG_AUTH_JAVA_DIR`, 선택 wrapper용 `RAG_AUTH_COMMAND`,
`RAG_DRM_COMMAND`, `RAG_JAVA_COMMAND`, `RAG_CFR_JAR_PATH`입니다. 설정 적용 순서는
`.env` 로드 → 단일 profile YAML 선택 → `${ENV:-default}` 치환입니다.
