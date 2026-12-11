"""프로젝트 루트에서 python -m evaluation.document_qa 로 실행한다."""
import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

DEFAULT_CASES = Path(__file__).with_name("document_qa_cases.json")


def load_cases(path):
    cases = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("평가 파일에는 질문 목록이 필요합니다.")
    ids = set()
    for case in cases:
        for key in ("id", "question", "document", "sentence"):
            if not isinstance(case.get(key), str) or not case[key].strip():
                raise ValueError(f"필수 문자열 누락: {key}")
        if case["id"] in ids:
            raise ValueError(f"중복 ID: {case['id']}")
        ids.add(case["id"])
    return cases


def normalized(text):
    return " ".join(text.split())


CITATION = re.compile(r"\[(\d+)(?:,\s*(?:p\.?\s*)?\d+(?:\s*[-–]\s*\d+)?\s*쪽?)?\]", re.I)


def citation_review(answer, sources, passages):
    review = []
    fenced = False
    for line in answer.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        for sentence in re.split(r"(?<=[.!?。])\s+(?!\[\d)", line.strip()):
            numbers = dict.fromkeys(int(n) for n in CITATION.findall(re.sub(r"`[^`]*`", "", sentence)))
            if numbers:
                review.append({"sentence": sentence, "evidence": [
                    {"number": n, "source": sources.get(n), "excerpt": passages.get(n)}
                    for n in numbers
                ]})
    return review


def evaluate(case, limit):
    from service import llm
    from service.answering import answer_documents
    from service.schemas import ChatRequest

    contexts = []
    original_factory = llm.get_http_client

    class RecordingClient:
        def __init__(self, client):
            self.client = client

        def post(self, url, *, json):
            response = self.client.post(url, json=json)
            if response.is_success:
                for message in json["messages"]:
                    prefix = "다음 검색 근거를 바탕으로 질문에 답하세요.\n\n"
                    suffix = "\n\n질문: " + case["question"]
                    content = message["content"]
                    if message["role"] == "user" and content.startswith(prefix) and content.endswith(suffix):
                        contexts.append(content[len(prefix):-len(suffix)])
                        break
            return response

    def recording_factory(*args, **kwargs):
        return RecordingClient(original_factory(*args, **kwargs))

    with patch.object(llm, "get_http_client", recording_factory):
        response = answer_documents(ChatRequest(query=case["question"], limit=limit, conversational_search=True))
    ranks = {}
    sources = {}
    passages = {}
    correct_ranks = []
    for index, row in enumerate(response["results"], 1):
        filename = row.get("source_filename")
        key = str(row.get("asset_id") or row.get("version_id") or filename)
        rank = ranks.setdefault(key, len(ranks) + 1)
        source = {k: row.get(k) for k in ("title", "source_filename", "version_id", "page_start", "page_end",
                                           "line_start", "line_end", "heading_path", "chunk_id")}
        source["document_rank"] = rank
        sources[row.get("citation_index", index)] = source
        passages[row.get("citation_index", index)] = row.get("content", "")
        if case["document"] in (filename, row.get("title")) and (
            not case.get("version_id") or str(row.get("version_id")) == case["version_id"]
        ):
            correct_ranks.append(rank)
    answer = response["answer"] or ""
    review = citation_review(answer, sources, passages)
    numbers = dict.fromkeys(item["number"] for row in review for item in row["evidence"])
    return {
        **case, "document_rank": min(correct_ranks, default=None),
        "sentence_in_model_input": any(normalized(case["sentence"]) in normalized(c) for c in contexts) if contexts else None,
        "accepted_evidence_prompts": len(contexts), "generation_status": response["generation_status"],
        "answer": answer, "citations": [{"number": n, "source": sources.get(n)} for n in numbers],
        "citation_review": review,
        "clarification_reason": response.get("clarification_reason"),
        "retrieved_sources": sources,
    }


def main():
    parser = argparse.ArgumentParser(description="문서조회와 동일한 검색·답변 로직으로 독립 질문을 순차 평가합니다.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--check", action="store_true", help="질문 파일만 검증")
    args = parser.parse_args()
    cases = load_cases(args.cases)
    if args.check:
        print(f"{len(cases)}개 평가 질문 확인")
        return
    if not 1 <= args.limit <= 100:
        parser.error("--limit은 1~100이어야 합니다.")
    start = datetime.now(timezone.utc)
    path = args.output or Path("artifacts/evaluation") / f"document-qa-{start:%Y%m%dT%H%M%S%fZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    from service.config import get_settings
    settings = get_settings()
    rows = []
    def private_file(name, flags):
        return os.open(name, flags, 0o600)

    log_path = path.with_suffix(".jsonl")
    if log_path == path:
        parser.error("--output에는 요약 보고서용 .json 파일명을 지정하세요.")
    print(f"질문별 실시간 로그: {log_path}", flush=True)
    with open(path, "x", encoding="utf-8", opener=private_file) as output, open(
        log_path, "x", encoding="utf-8", opener=private_file
    ) as log:
        for case in cases:
            try:
                row = evaluate(case, args.limit)
            except Exception as error:
                row = {**case, "generation_status": "error", "error_type": type(error).__name__, "error": str(error)}
            rows.append(row)
            log.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            log.flush()
            print(case["id"], row["generation_status"], "문서 순위", row.get("document_rank"),
                  "입력 포함", row.get("sentence_in_model_input"), flush=True)
        report = {
            "started_at": start.isoformat(), "profile": settings.runtime.environment,
            "model": settings.models.llm.model, "embedding_model": settings.models.embedding.model,
            "reranker_enabled": settings.models.reranker.enabled, "requested_limit": args.limit,
            "context_top_k": settings.models.llm.context_top_k,
            "summary": {"questions": len(rows), "document_hits": sum(bool(r.get("document_rank")) for r in rows),
                        "sentence_hits": sum(r.get("sentence_in_model_input") is True for r in rows),
                        "with_model_input": sum(bool(r.get("accepted_evidence_prompts")) for r in rows),
                        "errors": sum(r["generation_status"] in ("error", "unavailable") for r in rows)},
            "results": rows,
        }
        json.dump(report, output, ensure_ascii=False, indent=2, default=str)
    print(path)
    if report["summary"]["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
