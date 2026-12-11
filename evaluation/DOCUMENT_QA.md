# 문서조회 품질 평가

ECM-RAG 서버에서 서비스 계정으로 실행합니다. 실행 프로세스가 현재 프로필의 DB와 모델에 접속해 문서조회 답변 함수를 호출합니다. API 서버나 워커 재시작은 필요하지 않습니다. 질문은 새 대화 기준으로 한 건씩 실행합니다.

기본 질문 20개는 USER_GUIDE.md, SCREEN_API_WORKFLOW.md, OPERATIONS_MANUAL.md에서 원문 근거를 확인해 작성했습니다. 운영 질문 로그에서 가져온 데이터는 아닙니다. 이 파일들이 색인되어 있는지, 등록된 버전에 동일한 문장이 있는지 먼저 확인하세요. 운영 문서명이나 실제 사용자 질문에 맞춰 JSON을 복사한 뒤 --cases 경로로 지정할 수 있습니다. document는 등록 제목 또는 원본 파일명과 정확히 일치해야 합니다. 같은 이름의 문서를 구분하려면 해당 항목에 version_id를 추가하세요.

```bash
cd /Appl/ecm-rag
set -a
source .env
set +a
export RAG_PROFILE=prod
run_dir="/Logs/ecm-rag/evaluation/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$run_dir"
"${ECM_RAG_PYTHON:-/Appl/ecm-rag/venv_ecmrag/bin/python}" -m evaluation.document_qa --output "$run_dir/report.json"
```

다른 터미널에서 위 명령이 출력한 실시간 로그 경로를 사용합니다.

```bash
tail -f /Logs/ecm-rag/evaluation/<실행시각>/report.jsonl
```

질문별 JSONL은 완료 순으로 즉시 기록되며 실행 중단 시에도 이미 완료한 질문을 확인할 수 있습니다. report.json에는 종료 시 전체 결과와 요약이 기록됩니다. 경로가 이미 존재하면 덮어쓰지 않습니다. 보고서에는 답변과 사내 문서명이 들어가므로 서비스 계정의 읽기·쓰기 권한으로 생성합니다.

- document_rank는 반환된 근거에서 같은 자산을 묶은 뒤 계산한 정답 문서의 순위입니다. null은 반환 범위 밖이거나 해당 질문이 실패했음을 의미합니다.
- sentence_in_model_input은 성공 HTTP 응답을 받은 답변 생성 요청의 근거 부분에서 정답 문장을 찾았는지 표시합니다. 공백과 줄바꿈은 정규화하고 질문이나 이전 출력은 제외합니다. 이어쓰기까지 포함해 하나라도 일치하면 true, 호출된 근거 입력이 없으면 null입니다. 뜻이 같은 다른 표현은 직접 검토하세요.
- citations에는 실제 답변에 등장한 인용 번호와 대응 문서·페이지·행이 들어갑니다. source가 null이면 반환 근거에 없는 번호입니다. retrieved_sources에는 인용되지 않은 후보도 포함합니다.
- citation_review에서 인용이 붙은 답변 문장과 그 번호에 해당하는 검색 청크 본문(excerpt)을 함께 볼 수 있습니다. 예를 들어 재설치 주의사항의 출처가 재처리 지침인지 대조할 수 있습니다. 정답 문장의 모델 입력 포함 여부는 sentence_in_model_input으로 따로 확인합니다.
- 문서조회 API 로그에서 `chat clarification reason=`을 검색하면 확인 질문 표시(model_clarification_shown), 모델의 직접 답변(model_answered), 선택지 검증 실패(clarification_validation_failed), 검색 근거 없음(no_search_evidence)을 구분할 수 있습니다. 평가 프로세스에서는 같은 값을 clarification_reason으로 기록합니다.
- generation_status가 error 또는 unavailable인 질문은 오류로 집계되며 프로세스 종료코드는 1입니다. out_of_scope는 검색 결과가 없는 정상 응답일 수 있습니다.
- 같은 질문 파일로 변경 전후에 실행하고 id로 결과를 대응시키세요. 문서 순위·입력 포함 여부는 자동 측정값이며 답변의 정확성은 answer와 citations를 함께 읽고 판단합니다.
