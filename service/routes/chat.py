"""검색 근거와 로컬 LLM을 결합하는 문서 질의응답 endpoint."""
from __future__ import annotations

import asyncio
import json
import logging
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from service.answering import answer_documents
from service.config import get_settings
from service.dependencies import authorize
from service.document_diagram import build_summary_diagram
from service.document_summary import summarize_document
from service.llm import LlmGenerationError
from service.markdown_viewer import add_markdown_previews, render_markdown
from service.repositories.assets import get_version, get_version_registrations, list_version_markdown_chunks
from service.repositories.knowledge_graph import fetch_subgraph
from service.schemas import ChatRequest


router = APIRouter(prefix="/chat", tags=["chat"], dependencies=[Depends(authorize)])
logger = logging.getLogger(__name__)
# Uvicorn 워커마다 한 건만 진행해 요약이 일반 질문의 LLM 용량을 잠식하는 것을 줄인다.
_summary_slot = BoundedSemaphore(1)


@router.post("")
def chat(request: ChatRequest):
    """질문에 대한 근거를 검색한 뒤 LLM 답변과 검색 결과를 함께 반환한다.

    LLM이 일시적으로 사용할 수 없어도 검색 결과는 잃지 않고 반환한다. 화면은
    ``generation_status``를 이용해 답변 장애와 검색 성공을 구분할 수 있다.
    """
    response = answer_documents(request)
    results = response["results"]
    _add_registrations(results)
    add_markdown_previews(results)
    if answer := response.get("answer"):
        response["answer_html"] = render_markdown(answer)
    return response


def _add_registrations(results: list[dict]) -> None:
    version_ids = list(dict.fromkeys(result["version_id"] for result in results))
    registrations = get_version_registrations(version_ids)
    for result in results:
        registration = registrations.get(result["version_id"], {})
        result["registered_date"] = registration.get("registered_date")
        result["uploader_name"] = registration.get("uploader_name")


@router.post("/documents/{asset_id}/{version_id}/summary")
def document_summary(asset_id: UUID, version_id: UUID):
    version = get_version(asset_id, version_id)
    settings = get_settings()
    if not version or (
        settings.retrieval.approved_versions_only and version["lifecycle_status"] != "approved"
    ):
        raise HTTPException(404, "요약할 수 있는 문서 버전을 찾지 못했습니다.")
    chunks = list_version_markdown_chunks(asset_id, version_id)
    if not chunks:
        raise HTTPException(409, "요약할 수 있는 저장 본문이 없습니다.")
    result = {key: version[key] for key in (
        "asset_id", "version_id", "title", "source_filename", "version_label", "asset_type",
    )}
    result["parser_type"] = version.get("parser_type", version["asset_type"])
    result.update(content=chunks[0]["display_content"][:600], summary_chunk_count=len(chunks))
    _add_registrations([result])
    add_markdown_previews([result])

    def events():
        try:
            yield json.dumps({"type": "progress", "stage": "starting"}) + "\n"
            for event in summarize_document(chunks):
                if event["type"] == "summary":
                    event.update(
                        results=[result], generation_status="completed",
                        answer_html=render_markdown(event["answer"]),
                    )
                    if settings.graph_rag.enabled:
                        try:
                            graph = fetch_subgraph(
                                [chunks[0]["chunk_id"]],
                                max_entities=settings.graph_rag.query_max_entities,
                                max_relations=settings.graph_rag.query_max_relations,
                            )
                            event["diagram"] = build_summary_diagram(
                                graph, {chunk["chunk_id"] for chunk in chunks},
                            )
                        except Exception:
                            logger.exception("Document summary diagram unavailable version=%s", version_id)
                yield json.dumps(event, ensure_ascii=False, default=str) + "\n"
        except LlmGenerationError:
            logger.exception("Document summary failed version=%s", version_id)
            yield json.dumps({
                "type": "error", "detail": "문서 전체 요약을 완료하지 못했습니다. 다시 시도해 주세요.",
            }, ensure_ascii=False) + "\n"

    async def stream():
        if not _summary_slot.acquire(blocking=False):
            yield json.dumps({
                "type": "error", "detail": "현재 다른 문서를 요약 중입니다. 잠시 후 다시 시도해 주세요.",
            }, ensure_ascii=False) + "\n"
            return

        iterator = events()
        pending = None
        try:
            while True:
                pending = asyncio.create_task(run_in_threadpool(next, iterator, None))
                while not (await asyncio.wait({pending}, timeout=10))[0]:
                    yield '{"type":"heartbeat"}\n'
                event = pending.result()
                if event is None:
                    return
                yield event
        finally:
            # 연결이 끊겨도 이미 시작한 동기 LLM 호출이 끝날 때 슬롯을 반환한다.
            if pending is not None and not pending.done():
                pending.add_done_callback(_release_summary_slot)
            else:
                _summary_slot.release()

    return StreamingResponse(
        stream(), media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


def _release_summary_slot(pending: asyncio.Task) -> None:
    try:
        if not pending.cancelled():
            pending.result()
    except Exception:
        logger.exception("Disconnected document summary failed")
    finally:
        _summary_slot.release()
