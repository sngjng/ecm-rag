"""검색 근거 유형에 따른 답변 안내 문구 테스트."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from service.answering import DECOMPILED_LINE_NOTICE, answer_documents
from service.llm import LlmGenerationError
from service.routes.chat import chat, verify_questions
from service.schemas import ChatRequest, QuestionVerificationRequest


def test_chat_results_include_registration_for_the_matched_version():
    registered_version = uuid4()
    unknown_version = uuid4()
    registered_date = date(2026, 11, 30)
    results = [
        {"version_id": registered_version, "content": "## 등록 문서\n\n본문"},
        {"version_id": registered_version},
        {"version_id": unknown_version},
    ]
    registrations = {
        registered_version: {"uploader_name": "테스트 사용자", "registered_date": registered_date},
    }
    with (
        patch("service.routes.chat.answer_documents", return_value={"results": results, "answer": "**답변**"}),
        patch("service.routes.chat.get_version_registrations", return_value=registrations) as lookup,
    ):
        response = chat(ChatRequest(query="운영 가이드"))

    lookup.assert_called_once_with([registered_version, unknown_version])
    assert [row["uploader_name"] for row in response["results"]] == ["테스트 사용자"] * 2 + [None]
    assert [row["registered_date"] for row in response["results"]] == [registered_date] * 2 + [None]
    assert "<h2>등록 문서</h2>" in response["results"][0]["content_html"]
    assert "<strong>답변</strong>" in response["answer_html"]


def test_chat_reports_selected_document_title_in_scope_without_matching_chunks():
    version_id = uuid4()
    registered_date = date(2026, 11, 30)
    registration = {
        "title": "서버 운영 매뉴얼", "source_filename": "manual.pdf",
        "lifecycle_status": "approved", "registered_date": registered_date,
    }
    with (
        patch("service.routes.chat.answer_documents", return_value={
            "results": [], "search_scope": {"criteria": ["선택한 문서 버전"]},
        }),
        patch("service.routes.chat.get_version_registrations", return_value={version_id: registration}) as lookup,
    ):
        response = chat(ChatRequest(query="재기동 전에 뭘 확인해야 해?", document_version_id=version_id))
    lookup.assert_called_once_with([version_id])
    assert response["search_scope"]["documents"] == [{"title": "서버 운영 매뉴얼", "registered_date": registered_date}]


def test_followup_rewrites_before_search_and_reports_usage():
    asset_id = uuid4()
    settings = SimpleNamespace(
        models=SimpleNamespace(llm=SimpleNamespace(
            context_top_k=8, model="local", input_cost_per_million_krw=1_000,
            output_cost_per_million_krw=2_000,
        )),
        graph_rag=SimpleNamespace(enabled=False),
    )
    rows = [{"asset_id": asset_id, "page_start": 12}, {"asset_id": asset_id, "page_start": 14}]

    def generate(query, results, history, *, usage, **options):
        assert history[0].content == "서버를 어떻게 재기동하나요?"
        assert history[1].content == "운영 매뉴얼의 정상 종료 절차를 확인하세요."
        if not results:
            assert options["max_output_tokens"] == 160
            usage.add({"usage": {"prompt_tokens": 120, "completion_tokens": 15}})
            return "운영 매뉴얼에서 서버 재기동 전 확인 사항은 무엇인가요?"
        assert query == "운영 매뉴얼에서 서버 재기동 전 확인 사항은 무엇인가요?"
        usage.add({"usage": {"prompt_tokens": 1_000, "completion_tokens": 200}})
        return "실행 중인 작업을 확인하세요 [1]. 헬스 체크를 점검하세요 [2]."

    request = ChatRequest(
        query="그 전에 확인할 것은?", conversational_search=True, preferred_asset_ids=[asset_id],
        history=[
            {"role": "user", "content": "서버를 어떻게 재기동하나요?"},
            {"role": "assistant", "content": "운영 매뉴얼의 정상 종료 절차를 확인하세요."},
        ],
    )
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.search", return_value=rows) as retrieve,
        patch("service.answering.generate_answer", side_effect=generate),
    ):
        response = answer_documents(request)

    assert retrieve.call_args.args == (response["interpreted_query"],)
    assert response["search_intent"]["query"] == retrieve.call_args.args[0]
    assert {"label": "문서 단서", "value": "운영 매뉴얼"} in response["search_intent"]["hints"]
    assert retrieve.call_args.kwargs["preferred_asset_ids"] == [asset_id]
    assert [(row["citation_index"], row["page_start"]) for row in response["results"]] == [(1, 12), (2, 14)]
    assert response["metrics"]["prompt_tokens"] == 1120
    assert response["metrics"]["completion_tokens"] == 215
    assert response["metrics"]["estimated_cost_krw"] == 1.55


def test_followup_falls_back_to_original_query_when_rewrite_fails():
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)))
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.generate_answer", side_effect=LlmGenerationError("offline")),
        patch("service.answering.search", return_value=[]) as retrieve,
    ):
        response = answer_documents(ChatRequest(
            query="추가 조건은?", conversational_search=True,
            history=[{"role": "user", "content": "처리 방식을 알려줘"}],
        ))
    assert retrieve.call_args.args == ("추가 조건은?",)
    assert response["interpreted_query"] is None
    assert response["search_intent"]["query"] == "추가 조건은?"
    assert response["metrics"]["prompt_tokens"] is None
    assert response["metrics"]["estimated_cost_krw"] is None


def test_question_verification_keeps_wording_when_only_the_search_hint_finds_evidence():
    version = uuid4()
    title = "세션 복구를 진행하기 전에 확인할 내용을 알려줘"
    request = QuestionVerificationRequest(candidates=[
        {"text": title, "search_hint": "세션 복구", "document_version_id": version},
        {"text": "접근 로그 보관 절차를 알려줘", "search_hint": "로그 보관"},
    ])
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)))
    with (
        patch("service.routes.chat.get_settings", return_value=settings),
        patch("service.routes.chat.search", side_effect=lambda query, **_: ([{"asset_id": version}] if query == "세션 복구" else [])) as retrieve,
    ):
        response = verify_questions(request)
    assert response["questions"] == [{"text": title, "search_query": "세션 복구", "document_version_id": version}]
    assert retrieve.call_args_list[1].kwargs["document_version_id"] == version


def test_recommended_question_uses_verified_search_but_answers_original_wording():
    question = "세션 복구 전에 확인할 조건과 예외를 알려줘"
    request = ChatRequest(query=question, suggested_search_query="세션 복구", conversational_search=True,
                          history=[{"role": "user", "content": "이전 질문"}])
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
                               graph_rag=SimpleNamespace(enabled=False))
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.search", return_value=[{"asset_id": uuid4()}]) as retrieve,
        patch("service.answering.generate_answer", return_value="세션 상태를 확인하세요 [1].") as generate,
    ):
        response = answer_documents(request)
    assert response["search_intent"]["query"] == "세션 복구"
    retrieve.assert_called_once()
    assert retrieve.call_args.args == ("세션 복구",)
    generate.assert_called_once()
    assert generate.call_args.args[0] == question


def test_followup_limits_search_to_requested_previous_versions():
    version_ids = [uuid4() for _ in range(4)]
    registration_times = [(2024, 12, 31, 23), (2025, 3, 15, 10), (2025, 3, 15, 12), (2025, 4, 1, 10)]
    registrations = {
        version_id: {
            "version_id": version_id, "title": f"문서 {index + 1}", "source_filename": "guide.txt",
            "registered_date": date(*registered[:3]),
            "registered_at": datetime(*registered, tzinfo=timezone.utc),
            "lifecycle_status": "draft" if index == 3 else "approved",
        }
        for index, (version_id, registered) in enumerate(zip(version_ids, registration_times))
    }
    settings = SimpleNamespace(
        models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
        retrieval=SimpleNamespace(approved_versions_only=True),
        graph_rag=SimpleNamespace(enabled=False),
    )
    for query, pending_query, expected in [
        ("그 전에 확인할 항목은?", None, version_ids[:3]),
        ("2025년 이후 등록된 최신문서만 검색해줘", None, [version_ids[2]]),
        ("2025년 3월 15일 이후 등록된 문서만", None, version_ids[1:3]),
        ("가장 최신 문서만", None, [version_ids[2]]),
        ("검색된 결과 중 [1]번 문서 내용으로만 검색해줘", None, [version_ids[0]]),
        ("2025년", "3월 15일 이후 등록된 문서만", version_ids[1:3]),
    ]:
        request = ChatRequest(
            query=query, conversational_search=True, pending_scope_query=pending_query,
            previous_results=[{"number": index, "version_id": version_id} for index, version_id in enumerate(version_ids, 1)],
            history=[{"role": "user", "content": "장비의 재기동 절차를 알려줘"}],
        )
        with (
            patch("service.answering.get_settings", return_value=settings),
            patch("service.answering.get_version_registrations", side_effect=lambda ids: {
                version_id: registrations[version_id] for version_id in ids
            }),
            patch("service.answering.search", return_value=[{"version_id": expected[0]}]) as retrieve,
            patch("service.answering.generate_answer", side_effect=["장비의 재기동 절차", "절차를 확인하세요 [1]."]),
        ):
            response = answer_documents(request)
        assert retrieve.call_args.kwargs["scoped_version_ids"] == expected
        assert response["search_scope"]["documents"][0]["title"] == registrations[expected[0]]["title"]


def test_verified_followup_keeps_previous_versions_until_global_search_is_requested():
    version_id = uuid4()
    settings = SimpleNamespace(
        models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
        retrieval=SimpleNamespace(approved_versions_only=True),
    )
    registration = {
        "version_id": version_id, "title": "운영 매뉴얼", "source_filename": "guide.txt",
        "registered_date": date(2026, 11, 30), "lifecycle_status": "approved",
    }
    for query, expected in [
        ("그 전에 확인할 항목은?", [version_id]),
        ("전체 등록 문서에서 재기동 절차를 비교해줘", None),
    ]:
        with (
            patch("service.answering.get_settings", return_value=settings),
            patch("service.answering.get_version_registrations", return_value={version_id: registration}) as lookup,
            patch("service.answering.search", return_value=[]) as retrieve,
        ):
            response = answer_documents(ChatRequest(
                query=query, conversational_search=True, suggested_search_query="재기동 절차",
                previous_results=[{"number": 1, "version_id": version_id}],
                preferred_asset_ids=[uuid4()],
            ))
        retrieve.assert_called_once()
        assert retrieve.call_args.kwargs.get("scoped_version_ids") == expected
        assert response["generation_status"] == "out_of_scope"
        if expected:
            lookup.assert_called_once_with(expected)
            assert response["search_scope"]["documents"][0]["version_id"] == version_id
            assert response["results"] == []
        else:
            lookup.assert_not_called()
            assert retrieve.call_args.kwargs["preferred_asset_ids"] == []
            assert response["search_scope"]["criteria"] == ["전체 등록 문서"]


def test_followup_asks_for_year_or_valid_citation_without_searching():
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)))
    for query in ("3월 15일 이후 등록된 문서만", "검색 결과 중 9번 문서만"):
        with (
            patch("service.answering.get_settings", return_value=settings),
            patch("service.answering.search") as retrieve,
            patch("service.answering.generate_answer") as generate,
        ):
            response = answer_documents(ChatRequest(
                query=query, conversational_search=True,
                previous_results=[{"number": 1, "version_id": uuid4()}],
                history=[{"role": "user", "content": "재기동 절차를 알려줘"}],
            ))
        assert response["generation_status"] == "clarification_required"
        assert response.get("pending_scope_query") == (query if query.startswith("3월") else None)
        retrieve.assert_not_called()
        generate.assert_not_called()


def test_global_retry_reuses_last_resolved_question_and_drops_document_filter():
    original = "DB 서버 재기동 전에 확인할 항목은?"
    settings = SimpleNamespace(
        models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
        graph_rag=SimpleNamespace(enabled=False),
    )
    request = ChatRequest(
        query="전체문서에서 다시 검색해줘", conversational_search=True,
        document_version_id=uuid4(), preferred_asset_ids=[uuid4()],
        previous_results=[{"number": 1, "version_id": uuid4()}],
        history=[
            {"role": "user", "content": "DB 서버 운영 매뉴얼을 찾아줘"},
            {"role": "user", "content": "그 전에 확인할 항목은?", "interpreted_query": original},
            {"role": "assistant", "content": "스케줄러 오류 조치 순서를 확인하세요."},
            {"role": "user", "content": "전체 문서에서 다시 검색해줘", "interpreted_query": "스케줄러 오류"},
        ],
    )
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.search", return_value=[{"version_id": uuid4()}]) as retrieve,
        patch("service.answering.generate_answer", return_value="실행 중인 배치를 확인하세요 [1].") as generate,
    ):
        response = answer_documents(request)
    retrieve.assert_called_once()
    assert retrieve.call_args.args == (original,)
    assert retrieve.call_args.kwargs["document_version_id"] is None
    assert retrieve.call_args.kwargs["preferred_asset_ids"] == []
    assert retrieve.call_args.kwargs.get("scoped_version_ids") is None
    generate.assert_called_once()
    assert generate.call_args.args[0] == original
    assert generate.call_args.args[2] == []
    assert response["search_intent"]["query"] == original
    assert response["search_scope"] == {"criteria": ["전체 등록 문서"], "mode": "global_retry"}


def test_explicit_global_retry_bypasses_selected_version_and_previous_results():
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)))
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.search", return_value=[]) as retrieve,
        patch("service.answering.get_version_registrations") as registration_lookup,
    ):
        response = answer_documents(ChatRequest(
            query="이 질문 다시 검색", conversational_search=True, retry_all_documents=True,
            document_version_id=uuid4(), previous_results=[{"number": 1, "version_id": uuid4()}],
            preferred_asset_ids=[uuid4()],
            history=[{"role": "user", "content": "재기동 전 확인 항목은?"}],
        ))
    retrieve.assert_called_once()
    assert retrieve.call_args.args == ("재기동 전 확인 항목은?",)
    assert retrieve.call_args.kwargs["document_version_id"] is None
    assert retrieve.call_args.kwargs.get("scoped_version_ids") is None
    assert retrieve.call_args.kwargs["preferred_asset_ids"] == []
    registration_lookup.assert_not_called()
    assert response["search_scope"]["mode"] == "global_retry"


def test_global_retry_without_previous_question_asks_what_to_search():
    with (
        patch("service.answering.get_settings", return_value=SimpleNamespace(models=SimpleNamespace(llm=object()))),
        patch("service.answering.search") as retrieve,
        patch("service.answering.generate_answer") as generate,
    ):
        response = answer_documents(ChatRequest(query="전체 문서에서 다시 검색해줘", conversational_search=True))
    assert response["generation_status"] == "clarification_required"
    retrieve.assert_not_called()
    generate.assert_not_called()


class AnswerNoticeTests(unittest.TestCase):
    def _settings(self):
        return SimpleNamespace(
            models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
            graph_rag=SimpleNamespace(
                enabled=False,
                query_max_entities=30,
                query_max_relations=50,
            ),
        )

    def test_decompiled_jar_result_adds_line_number_notice(self):
        result = {
            "kind": "decompiled_code_symbol",
            "metadata": {"decompiled": True},
            "content": "public void load() {}",
        }
        with (
            patch("service.answering.get_settings", return_value=self._settings()),
            patch("service.answering.search", return_value=[result]),
            patch("service.answering.generate_answer", return_value="분석 결과입니다."),
        ):
            response = answer_documents(ChatRequest(query="오류 원인을 알려줘"))

        self.assertIn(DECOMPILED_LINE_NOTICE, response["answer"])
        self.assertEqual(response["notices"], [DECOMPILED_LINE_NOTICE])

    def test_direct_java_result_does_not_add_decompile_notice(self):
        result = {
            "kind": "code_symbol",
            "metadata": {"language": "java"},
            "content": "public void load() {}",
        }
        with (
            patch("service.answering.get_settings", return_value=self._settings()),
            patch("service.answering.search", return_value=[result]),
            patch("service.answering.generate_answer", return_value="분석 결과입니다."),
        ):
            response = answer_documents(ChatRequest(query="오류 원인을 알려줘"))

        self.assertNotIn(DECOMPILED_LINE_NOTICE, response["answer"])
        self.assertEqual(response["notices"], [])

    def test_diagram_is_generated_only_when_requested(self):
        result = {
            "chunk_id": "version:000000",
            "kind": "text",
            "metadata": {},
            "content": "내부망 API 연계 구성",
        }
        expected = {"type": "architecture", "nodes": [], "edges": []}
        settings = self._settings()
        settings.graph_rag.enabled = True
        graph = {"entities": [{"entity_id": "one"}], "relations": []}
        with (
            patch("service.answering.get_settings", return_value=settings),
            patch("service.answering.search", return_value=[result]),
            patch("service.answering.fetch_subgraph", return_value=graph) as fetch,
            patch("service.answering.generate_answer", return_value="구성 답변"),
            patch("service.answering.build_answer_diagram", return_value=expected) as build,
        ):
            response = answer_documents(
                ChatRequest(query="구성도를 알려줘", include_diagram=True)
            )

        self.assertEqual(response["diagram"], expected)
        fetch.assert_called_once_with(
            ["version:000000"], max_entities=30, max_relations=50
        )
        build.assert_called_once_with(graph, "구성 답변")

    def test_diagram_is_hidden_when_answer_reports_insufficient_evidence(self):
        result = {
            "chunk_id": "version:000000",
            "kind": "text",
            "metadata": {},
            "content": "하이메시징 시스템 성능시험",
        }
        settings = self._settings()
        settings.graph_rag.enabled = True
        graph = {
            "entities": [{"entity_id": "one"}, {"entity_id": "two"}],
            "relations": [{"relation_id": "relation"}],
        }
        answer = (
            '제공된 문서에서 "여신 롤 배치 이관" 관련 내용은 '
            "확인할 수 없습니다."
        )
        with (
            patch("service.answering.get_settings", return_value=settings),
            patch("service.answering.search", return_value=[result]),
            patch("service.answering.fetch_subgraph", return_value=graph),
            patch("service.answering.generate_answer", return_value=answer),
            patch("service.answering.build_answer_diagram") as build,
        ):
            response = answer_documents(
                ChatRequest(query="여신 롤 배치 이관 가이드", include_diagram=True)
            )

        self.assertIsNone(response["diagram"])
        build.assert_not_called()

    def test_preferred_documents_are_forwarded_to_hybrid_search(self):
        preferred_asset_id = uuid4()
        result = {
            "asset_id": preferred_asset_id,
            "kind": "text",
            "metadata": {},
            "content": "A서버 재기동 절차",
        }
        with (
            patch("service.answering.get_settings", return_value=self._settings()),
            patch("service.answering.search", return_value=[result]) as search,
            patch("service.answering.generate_answer", return_value="재기동 절차입니다."),
        ):
            response = answer_documents(ChatRequest(
                query="그 문서의 재기동 방법은?",
                preferred_asset_ids=[preferred_asset_id],
            ))

        self.assertEqual(
            search.call_args.kwargs["preferred_asset_ids"],
            [preferred_asset_id],
        )
        self.assertEqual(
            response["preferred_asset_ids_applied"],
            [str(preferred_asset_id)],
        )


if __name__ == "__main__":
    unittest.main()

def test_ambiguous_procedure_then_free_text_keeps_document_version():
    version = uuid4()
    settings = SimpleNamespace(models=SimpleNamespace(llm=SimpleNamespace(context_top_k=8)),
                               graph_rag=SimpleNamespace(enabled=False))
    original = "재설치 시 유의사항은?"
    source = {"version_id": version, "content": "API 서버는 배포 설정 확인. 워커는 실행 작업 확인."}
    with (
        patch("service.answering.get_settings", return_value=settings),
        patch("service.answering.search", return_value=[source]) as retrieve,
        patch("service.answering.generate_answer", side_effect=[
            '{"clarify":"어느 구성요소를 재설치하시나요?","choices":["API 서버","워커"]}',
            "워커는 실행 작업을 확인하세요 [1].",
        ]) as generate,
    ):
        first = answer_documents(ChatRequest(query=original, document_version_id=version, conversational_search=True))
        assert first["generation_status"] == "clarification_required"
        assert first["clarification_reason"] == "model_clarification_shown"
        assert first["clarification"]["choices"] == ["API 서버", "워커"]
        final = answer_documents(ChatRequest(query="야간 워커", document_version_id=first["clarification"]["version_id"],
                                             clarification_original=first["clarification"]["original"], conversational_search=True))
        combined = final["interpreted_query"]
        assert original in combined and "야간 워커" in combined
        assert final["search_intent"]["query"] == combined == retrieve.call_args.args[0]
        assert retrieve.call_args.kwargs["document_version_id"] == version
        assert generate.call_args.args[0] == combined
        assert final["generation_status"] == "completed"
        assert "재설치·재기동·재처리" in generate.call_args.kwargs["system_prompt"]
