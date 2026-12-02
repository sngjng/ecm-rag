import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import answering, document_summary, llm as llm_module, search as retrieval
from service.config import LlmSettings
from service.llm import LlmContextSizeError, _build_messages
from service.routes import chat
from service.schemas import ChatRequest


def test_summary_reads_all_chunks_in_order_even_when_model_rejects_large_input(monkeypatch):
    llm = LlmSettings(context_window_tokens=2800, max_tokens=800, prompt_safety_tokens=500)
    monkeypatch.setattr(document_summary, "get_settings", lambda: SimpleNamespace(
        models=SimpleNamespace(llm=llm),
    ))
    accepted = []
    rejected = []

    def generate(task, results, history, **options):
        assert options["require_full_context"] and not history
        content = results[0]["content"]
        if task == document_summary.PART_SUMMARY:
            if len(content) > 600:
                rejected.append(content)
                raise LlmContextSizeError("context exceeded")
            accepted.append(content)
            return "요점"
        return "완성된 요약"

    monkeypatch.setattr(document_summary, "generate_answer", generate)
    chunks = [
        {"chunk_seq": index, "display_content": str(index) * 750,
         "page_start": index + 1, "heading_path": f"운영 절차 {index + 1}"}
        for index in range(6)
    ]
    result = list(document_summary.summarize_document(chunks))
    assert rejected
    assert "[청크 1 · 1쪽]\n절: 운영 절차 1" in accepted[0]
    assert "".join(accepted) == "\n\n".join(document_summary._chunk_text(row) for row in chunks)
    assert result[0]["done"] == 0
    assert result[-1] == {"type": "summary", "answer": "완성된 요약"}


@pytest.mark.parametrize("retry_completes", [True, False])
def test_summary_recovers_when_merge_exhausts_output_tokens(monkeypatch, retry_completes):
    settings = SimpleNamespace(models=SimpleNamespace(llm=LlmSettings(
        base_url="http://llm.local/v1", context_window_tokens=2800, max_tokens=800,
        prompt_safety_tokens=500,
    )))
    monkeypatch.setattr(document_summary, "get_settings", lambda: settings)
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)
    merges = []
    part_count = 0

    def respond(request):
        nonlocal part_count
        prompt = json.loads(request.content)["messages"][-1]["content"]
        if document_summary.MERGE_SUMMARIES in prompt:
            assert "절 1 요점" in prompt and "절 2 요점" in prompt
            merges.append(prompt)
            if len(merges) == 1 or not retry_completes:
                return httpx.Response(200, json={"choices": [{
                    "message": {"content": "중단된 답변" if len(merges) == 1 else None},
                    "finish_reason": "length" if len(merges) == 1 else "max_tokens",
                }]})
            answer = "## 한눈에 보기\n- 완성된 요약"
        else:
            assert document_summary.PART_SUMMARY in prompt
            part_count += 1
            answer = f"- 절 {part_count} 요점"
        return httpx.Response(200, json={"choices": [{
            "message": {"content": answer}, "finish_reason": "stop",
        }]})

    chunks = [{"chunk_seq": 0, "display_content": "본문" * 600}]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(llm_module, "get_http_client", lambda *args: client)
        answer = list(document_summary.summarize_document(chunks))[-1]["answer"]
    assert len(merges) == 2 and part_count >= 2
    assert merges[1] == merges[0] + document_summary.SHORT_OUTPUT
    assert "중단된 답변" not in answer
    if retry_completes:
        assert answer == "## 한눈에 보기\n- 완성된 요약"
    else:
        assert "구간별 요약" in answer
        assert answer.count("요점") == part_count
        assert answer.index("절 1 요점") < answer.index("절 2 요점")


def test_full_context_option_rejects_truncation_and_mixed_context_keeps_both_sources():
    settings = LlmSettings(max_context_characters=1000)
    results = [
        {"content": "A" * 1800, "source_role": "primary"},
        {"content": "B" * 1800, "source_role": "related"},
    ]
    with pytest.raises(LlmContextSizeError):
        _build_messages("요약", results, [], settings, require_full_context=True)
    messages, _ = _build_messages("요약", results, [], settings)
    content = messages[-1]["content"]
    assert "선택 문서" in content and "참고 문서" in content
    assert content.count("A") > content.count("B") > 0


@pytest.mark.parametrize("include_related", [False, True])
def test_document_qa_prioritizes_selected_version(monkeypatch, include_related):
    asset_id, version_id = uuid4(), uuid4()
    primary = {"asset_id": asset_id, "version_id": version_id, "content": "본문"}
    reference = {"asset_id": uuid4(), "version_id": uuid4(), "content": "보충"}
    calls = []
    monkeypatch.setattr(answering, "get_settings", lambda: SimpleNamespace(
        models=SimpleNamespace(llm=SimpleNamespace(context_top_k=3)),
        graph_rag=SimpleNamespace(enabled=True),
    ))

    def search(query, **kwargs):
        calls.append(kwargs)
        return [primary] if kwargs.get("document_version_id") else [reference]

    monkeypatch.setattr(answering, "search", search)
    monkeypatch.setattr(answering, "generate_answer", lambda *args, **kwargs: "선택 문서 답변")
    reply = answering.answer_documents(ChatRequest(
        query="주요 조건은?", document_version_id=version_id,
        include_related_documents=include_related,
    ))
    assert calls[0]["document_version_id"] == version_id
    assert reply["results"][0]["version_id"] == version_id
    if include_related:
        assert calls[1]["exclude_asset_id"] == asset_id
        assert [item["source_role"] for item in reply["results"]] == ["primary", "related"]
    else:
        assert len(calls) == len(reply["results"]) == 1


def test_version_filter_preserves_approval_and_pins_the_selected_version(monkeypatch):
    monkeypatch.setattr(retrieval, "get_settings", lambda: SimpleNamespace(
        retrieval=SimpleNamespace(current_versions_only=True, approved_versions_only=True),
    ))
    version_id = uuid4()
    statement, values = retrieval._filters(None, None, None, None, False, version_id)
    assert "a.deleted_at IS NULL" in statement and "v.version_id=%s" in statement
    assert values[-3:] == (True, False, version_id)


@pytest.mark.parametrize("graph_available", [True, False])
def test_summary_route_streams_selected_document_and_rejects_missing_version(monkeypatch, graph_available):
    asset_id, version_id = uuid4(), uuid4()
    version = dict(asset_id=asset_id, version_id=version_id, title="운영 가이드",
                   source_filename="guide.pdf", version_label="2", asset_type="document")
    chunks = [{"chunk_seq": 0, "chunk_id": "first", "display_content": "본문"}]
    monkeypatch.setattr(chat, "get_settings", lambda: SimpleNamespace(
        retrieval=SimpleNamespace(approved_versions_only=False),
        graph_rag=SimpleNamespace(enabled=True, query_max_entities=10, query_max_relations=10),
    ))
    monkeypatch.setattr(chat, "get_version", lambda a, v: version if (a, v) == (asset_id, version_id) else None)
    monkeypatch.setattr(chat, "get_version_registrations", lambda ids: {})
    monkeypatch.setattr(chat, "list_version_markdown_chunks", lambda a, v: chunks)
    monkeypatch.setattr(chat, "summarize_document", lambda rows: iter([{"type": "summary", "answer": "요약"}]))

    def fetch_graph(chunk_ids, **limits):
        if not graph_available:
            raise RuntimeError("graph unavailable")
        assert chunk_ids == ["first"]
        assert limits == {"max_entities": 10, "max_relations": 10}
        return {
            "entities": [dict(entity_id=key, canonical_name=key) for key in ("a", "b", "c", "other")],
            "relations": [
                dict(source_entity_id=source, target_entity_id=target, relation_type=kind,
                     evidence_chunk_ids=[evidence], description="외부 설명")
                for source, target, kind, evidence in (
                    ("a", "b", "precedes", "first"), ("b", "c", "precedes", "first"),
                    ("a", "c", "related_to", "first"), ("b", "other", "calls", "another-version"),
                )
            ],
        }

    monkeypatch.setattr(chat, "fetch_subgraph", fetch_graph)
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[chat.authorize] = lambda: {"employee_id": "tester"}
    with TestClient(app) as client:
        response = client.post(f"/chat/documents/{asset_id}/{version_id}/summary")
        assert response.headers["x-accel-buffering"] == "no"
        events = [json.loads(line) for line in response.text.splitlines()]
        assert events[-1]["results"][0]["version_id"] == str(version_id)
        assert events[-1]["results"][0]["summary_chunk_count"] == 1
        if graph_available:
            assert events[-1]["diagram"]["type"] == "flow"
            assert {item["id"] for item in events[-1]["diagram"]["nodes"]} == {"a", "b", "c"}
            assert [edge["label"] for edge in events[-1]["diagram"]["edges"]] == ["선행", "선행"]
        else:
            assert events[-1]["answer"] == "요약"
            assert "diagram" not in events[-1]
        assert client.post(f"/chat/documents/{asset_id}/{uuid4()}/summary").status_code == 404


def test_summary_route_limits_concurrent_generation_and_releases_slot(monkeypatch):
    asset_id, version_id = uuid4(), uuid4()
    version = dict(asset_id=asset_id, version_id=version_id, title="문서",
                   source_filename="guide.pdf", version_label="1", asset_type="document")
    monkeypatch.setattr(chat, "get_settings", lambda: SimpleNamespace(
        retrieval=SimpleNamespace(approved_versions_only=False), graph_rag=SimpleNamespace(enabled=False),
    ))
    monkeypatch.setattr(chat, "get_version", lambda a, v: version)
    monkeypatch.setattr(chat, "get_version_registrations", lambda ids: {})
    monkeypatch.setattr(chat, "list_version_markdown_chunks", lambda a, v: [{"display_content": "본문"}])
    started, release = Event(), Event()

    def summarize(chunks):
        started.set()
        assert release.wait(timeout=5)
        yield {"type": "summary", "answer": "요약"}

    monkeypatch.setattr(chat, "summarize_document", summarize)
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[chat.authorize] = lambda: {"employee_id": "tester"}
    url = f"/chat/documents/{asset_id}/{version_id}/summary"
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(client.post, url)
        try:
            assert started.wait(timeout=5)
            blocked = [json.loads(line) for line in client.post(url).text.splitlines()]
            assert len(blocked) == 1 and blocked[0]["type"] == "error"
            assert "잠시 후 다시" in blocked[0]["detail"]
        finally:
            release.set()
        assert json.loads(running.result(timeout=5).text.splitlines()[-1])["type"] == "summary"
        assert json.loads(client.post(url).text.splitlines()[-1])["type"] == "summary"
