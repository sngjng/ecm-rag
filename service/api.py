"""FastAPI 애플리케이션 조립 지점.

이 모듈은 비즈니스 로직을 직접 구현하지 않는다. 설정을 한 번 읽어 애플리케이션을
생성하고, 업무 영역별 router를 공통 API prefix 아래에 연결한다. 이 구조 덕분에 API
프로세스는 HTTP 접수에 집중하고 무거운 문서 처리는 ``service.worker``가 담당한다.
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from service.config import get_settings
from service.dependencies import authorize, authorize_admin, authorize_document_management, authorize_uploader
from service.routes import (
    admin,
    assets,
    auth,
    chat,
    external,
    incident_guide,
    ingestion,
    search,
    system,
)

# get_settings()는 프로세스 안에서 캐시된다. 운영 중 profile이 임의로 바뀌지 않게 하고,
# 테스트에서 환경 변수를 바꿀 때만 reload_settings()를 사용한다.
settings = get_settings()
app = FastAPI(
    # Swagger/OpenAPI 화면에도 프로젝트의 업무 목적을 그대로 표시한다.
    title="ECM Document Assetization Service",
    docs_url="/docs" if settings.server.docs_enabled else None,
    redoc_url=None,
)
app.include_router(system.router)
app.include_router(auth.router, prefix=settings.server.api_prefix)
app.include_router(assets.router, prefix=settings.server.api_prefix)
app.include_router(ingestion.router, prefix=settings.server.api_prefix)
app.include_router(search.router, prefix=settings.server.api_prefix)
app.include_router(chat.router, prefix=settings.server.api_prefix)
app.include_router(incident_guide.router, prefix=settings.server.api_prefix)
app.include_router(admin.router, prefix=settings.server.api_prefix)
# external router만 의도적으로 로그인 dependency가 없다. 내부망 전용이라는 배포 전제를
# 바꾸는 경우 이 줄을 그대로 공개하지 말고 인증 gateway/API key 계층을 먼저 추가한다.
app.include_router(external.router, prefix=settings.server.api_prefix)
app.mount("/assets", StaticFiles(directory=settings.paths.web_root / "assets"), name="web-assets")


def _guarded_page(request: Request, filename: str, guard) -> FileResponse | RedirectResponse:
    """HTML 직접 주소 접근에도 API와 동일한 역할 검사를 적용한다."""
    try:
        guard(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return RedirectResponse(url="/login", status_code=303)
        # 권한이 부족한 인증 사용자는 본인이 사용할 수 있는 조회 화면으로 보낸다.
        return RedirectResponse(url="/search.html", status_code=303)
    return FileResponse(settings.paths.web_root / filename, media_type="text/html")


@app.get("/", include_in_schema=False)
def index(request: Request):
    """인증 비활성 기간의 기본 화면인 간편 업로드 화면을 반환한다.

    web_root는 설정 로더가 프로젝트 루트 기준 절대 경로로 정규화하므로 실행 디렉터리에
    영향을 받지 않는다.
    """
    try:
        authorize_uploader(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return RedirectResponse(url="/login", status_code=303)
        return RedirectResponse(url="/search.html", status_code=303)
    return FileResponse(settings.paths.web_root / "spl_upload.html", media_type="text/html")


@app.get("/upload.html", include_in_schema=False)
def detailed_upload_page(request: Request):
    """업무분류와 버전 정보를 포함하는 상세 업로드 화면을 반환한다."""
    return _guarded_page(request, "upload.html", authorize_uploader)


@app.get("/login", include_in_schema=False)
def login_page():
    """사내 인증 모듈과 연결되는 로그인 화면을 반환한다."""
    if not settings.security.authentication.enabled:
        return RedirectResponse(url="/", status_code=307)
    return FileResponse(settings.paths.web_root / "login.html", media_type="text/html")


@app.get("/spl_upload.html", include_in_schema=False)
def simplified_upload_page(request: Request):
    """기본정보와 원본파일만 받는 간편 업로드 화면을 반환한다."""
    return _guarded_page(request, "spl_upload.html", authorize_uploader)


@app.get("/search.html", include_in_schema=False)
def search_page(request: Request):
    """인증 사용자가 문서자산을 자연어로 조회하는 화면을 반환한다."""
    return _guarded_page(request, "search.html", authorize)


@app.get("/document_management.html", include_in_schema=False)
def document_management_page(request: Request):
    return _guarded_page(request, "document_management.html", authorize_document_management)


@app.get("/incident_guide.html", include_in_schema=False)
def incident_guide_page(request: Request):
    """인증 사용자가 장애 로그 해결 가이드를 생성하는 화면을 반환한다."""
    return _guarded_page(request, "incident_guide.html", authorize)


@app.get("/md_view.html", include_in_schema=False)
def markdown_view_page(request: Request):
    """검색 결과의 문서 Markdown을 읽기 전용으로 표시하는 화면을 반환한다."""
    return _guarded_page(request, "md_view.html", authorize)


@app.get("/admin.html", include_in_schema=False)
def admin_page(request: Request):
    """PostgreSQL 자산과 pgvector 청크를 관리하는 내부 운영 화면을 반환한다."""
    return _guarded_page(request, "admin.html", authorize_admin)
