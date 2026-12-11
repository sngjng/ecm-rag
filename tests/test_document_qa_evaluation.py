from types import SimpleNamespace

import httpx

from evaluation.document_qa import DEFAULT_CASES, citation_review, evaluate, load_cases
from service import answering, llm
from service.config import LlmSettings


def test_twenty_cases_are_grounded_in_repository_docs():
    cases = load_cases(DEFAULT_CASES)
    assert len(cases) == 20
    for case in cases:
        source = DEFAULT_CASES.parent.parent / case["document"]
        assert case["sentence"] in source.read_text(encoding="utf-8")


def test_evaluation_measures_accepted_context_and_document_rank(monkeypatch):
    model = LlmSettings(provider="openai_compatible", base_url="http://test/v1", model="test")
    settings = SimpleNamespace(models=SimpleNamespace(llm=model), graph_rag=SimpleNamespace(enabled=False))
    monkeypatch.setattr(answering, "get_settings", lambda: settings)
    monkeypatch.setattr(llm, "get_settings", lambda: settings)
    rows = [{"asset_id": asset, "source_filename": asset, "content": text} for asset, text in
            [("a.md", "첫 근거"), ("a.md", "다음 근거"), ("b.md", "작업 전 백업")]]
    monkeypatch.setattr(answering, "search", lambda *args, **kwargs: rows)
    def respond(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "백업한다 [3]."}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(llm, "get_http_client", lambda *args: client)
        case = dict(id="q", document="b.md", question="다른 질문", sentence="작업 전 백업")
        row = evaluate(case, 8)
        assert row["document_rank"] == 2 and row["sentence_in_model_input"] is True
        assert row["citations"][0]["source"]["source_filename"] == "b.md"
        assert row["answer"] == "백업한다 [3]."
        assert row["citation_review"][0]["evidence"][0]["excerpt"] == "작업 전 백업"
        assert evaluate(dict(case, sentence="다른 질문"), 8)["sentence_in_model_input"] is False


def test_citation_review_keeps_claims_separate_and_flags_unknown_numbers():
    rows = citation_review("백업한다 [1]. 재개한다 [1], [9].\n```\nitems[2]\n```", {1: {"title": "매뉴얼"}}, {1: "백업 후 재개"})
    assert [row["sentence"] for row in rows] == ["백업한다 [1].", "재개한다 [1], [9]."]
    assert rows[1]["evidence"][1] == {"number": 9, "source": None, "excerpt": None}
