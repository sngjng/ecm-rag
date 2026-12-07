"""OpenWebUI/내부 서비스가 호출할 PostgreSQL hybrid search endpoint."""
from fastapi import APIRouter, Depends
from service.dependencies import authorize, authorize_document_management
from service.markdown_viewer import add_markdown_previews
from service.repositories import asset_types
from service.schemas import SearchRequest, UploadSearchRequest
from service.search import list_question_sources, search, search_by_uploader


router = APIRouter(prefix="/search", tags=["search"], dependencies=[Depends(authorize)])


@router.get("/question-sources")
def question_sources():
    return {"items": list_question_sources()}


@router.post("/uploads", dependencies=[Depends(authorize_document_management)])
def query_uploads(request: UploadSearchRequest):
    response = search_by_uploader(request)
    add_markdown_previews(response["results"])
    return response


@router.get("/uploads/asset-types", dependencies=[Depends(authorize_document_management)])
def list_document_filter_types():
    return {"items": [
        {"code": row["code"], "label": row["label"], "archived": row["archived_at"] is not None}
        for row in asset_types.list_types(include_archived=True)
    ]}


@router.post("")
def query(request: SearchRequest):
    """검증된 검색 DTO를 hybrid retrieval 서비스에 전달한다.

    HTTP 계층은 파라미터 검증과 응답 형태만 책임지고 검색 lane 결합, DB 조회,
    reranking은 ``service.search.search``에서 수행한다.
    """
    return {"results": search(
        request.query, asset_type=request.asset_type, system_name=request.system_name,
        vendor=request.vendor, product=request.product,
        include_obsolete=request.include_obsolete, limit=request.limit,
    )}
