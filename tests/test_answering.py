"""검색 근거 유형에 따른 답변 안내 문구 테스트."""
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from service.answering import DECOMPILED_LINE_NOTICE, answer_documents
from service.llm import LlmGenerationError
from service.routes.chat import chat
from service.schemas import ChatRequest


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
    assert response["metrics"]["prompt_tokens"] is None
    assert response["metrics"]["estimated_cost_krw"] is None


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
