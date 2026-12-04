"""로컬 개발용 로그인 계정과 운영 profile 분리를 검증한다."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from service import auth as auth_service
from service.auth import authenticate
from service.config import get_settings, reload_settings
from service.schemas import EmployeeIdentity


@pytest.fixture(autouse=True)
def local_auth_profile(monkeypatch):
    monkeypatch.setenv("RAG_PROFILE", "local")
    reload_settings()
    yield
    get_settings.cache_clear()


def test_local_test_account_authenticates():
    identity = authenticate("test", "test")
    assert identity.employee_id == "test"
    assert identity.user_id == "test"
    assert identity.employee_name == "테스트 사용자"
    assert identity.department == "IDC본부"


def test_local_test_account_rejects_wrong_password():
    with pytest.raises(HTTPException) as error:
        authenticate("test", "wrong")
    assert error.value.status_code == 401


def test_python_module_provider_dispatches_to_login_module(monkeypatch):
    """FastAPI 인증 gateway가 login.py의 login_call을 호출하는지 확인한다."""
    authentication = SimpleNamespace(provider="python_module")
    settings = SimpleNamespace(
        security=SimpleNamespace(authentication=authentication)
    )
    monkeypatch.setattr(auth_service, "get_settings", lambda: settings)

    expected = EmployeeIdentity(
        employee_id="E10001",
        employee_name="테스트 사원",
        department="IDC본부",
        roles=["uploader"],
    )

    def fake_module_authenticate(
        employee_id: str, password: str, client_ip: str | None
    ) -> EmployeeIdentity:
        assert employee_id == "E10001"
        assert password == "secret"
        assert client_ip == "192.168.1.50"
        return expected

    monkeypatch.setattr(
        "service.login_adapter.authenticate_with_login_module",
        fake_module_authenticate,
    )
    assert auth_service.authenticate("E10001", "secret", "192.168.1.50") == expected


@pytest.mark.parametrize(("role", "temporary", "expected"), [
    ("viewer", False, 403), ("uploader", True, 403), ("uploader", False, 200), ("admin", False, 200),
])
def test_document_management_requires_a_signed_in_uploader(monkeypatch, role, temporary, expected):
    from service import dependencies
    from service.api import app
    from service.routes import search

    user = {"roles": [role], "temporary_access": temporary}
    monkeypatch.setattr(dependencies, "authorize", lambda request: user)
    monkeypatch.setitem(app.dependency_overrides, search.authorize, lambda: user)
    def lookup(request):
        assert request.asset_type == "document"
        return {"results": [], "next_cursor": None}

    monkeypatch.setattr(search, "search_by_uploader", lookup)
    monkeypatch.setattr(search.asset_types, "list_types", lambda **kwargs: [
        {"code": "document", "label": "일반 문서", "archived_at": None},
    ])

    with TestClient(app) as client:
        page = client.get("/document_management.html", follow_redirects=False)
        response = client.post("/api/v1/search/uploads", json={"search_term": "운영팀", "asset_type": "document"})
        types = client.get("/api/v1/search/uploads/asset-types")
    assert response.status_code == expected
    assert types.status_code == expected
    if expected == 200:
        assert page.status_code == 200 and "문서 관리" in page.text
        assert types.json()["items"] == [{"code": "document", "label": "일반 문서", "archived": False}]
    else:
        assert page.status_code == 303 and page.headers["location"] == "/search.html"


def test_admin_dependency_requires_admin_role(monkeypatch):
    """인증 활성 상태의 일반 업로더는 관리자 API를 사용할 수 없다."""
    from service import dependencies

    monkeypatch.setattr(
        dependencies,
        "authorize",
        lambda request: {"employee_id": "E10001", "roles": ["uploader"]},
    )
    with pytest.raises(HTTPException) as error:
        dependencies.authorize_admin(object())
    assert error.value.status_code == 403


def test_admin_dependency_accepts_only_admin(monkeypatch):
    """관리자 역할만 관리자 API를 사용할 수 있고 임시 업로더도 예외가 아니다."""
    from service import dependencies

    admin = {"employee_id": "E00001", "roles": ["admin"]}
    monkeypatch.setattr(dependencies, "authorize", lambda request: admin)
    assert dependencies.authorize_admin(object()) == admin

    temporary = {"employee_id": "temporary", "roles": ["uploader"], "temporary_access": True}
    monkeypatch.setattr(dependencies, "authorize", lambda request: temporary)
    with pytest.raises(HTTPException) as error:
        dependencies.authorize_admin(object())
    assert error.value.status_code == 403


def test_asset_type_catalog_changes_require_the_admin_role(monkeypatch):
    from service import dependencies
    from service.routes import admin, ingestion

    calls = []
    role = "admin"
    monkeypatch.setattr(dependencies, "authorize", lambda request: {"roles": [role]})

    def create(label, parser_type):
        calls.append((label, parser_type))
        return {"code": "runbook", "label": label, "parser_type": parser_type}

    monkeypatch.setattr(admin.asset_types, "create_type", create)
    monkeypatch.setattr(admin.asset_types, "rename_type", lambda code, label: {"code": code, "label": label})
    monkeypatch.setattr(admin.asset_types, "archive_type", lambda code: code == "runbook")
    monkeypatch.setattr(admin.asset_types, "list_types", lambda **kwargs: [
        {"code": "runbook", "label": "운영 가이드", "parser_type": "document"},
    ])
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(ingestion.router)
    with TestClient(app) as client:
        url = "/admin/asset-types"
        result = client.post(url, json={"label": " 운영 가이드 ", "parser_type": "document"})
        assert result.status_code == 201 and result.json()["label"] == "운영 가이드"
        assert client.post(url, json={"label": " ", "parser_type": "document"}).status_code == 422
        assert client.patch(url + "/runbook", json={"label": "운영 절차"}).json()["label"] == "운영 절차"
        assert client.delete(url + "/runbook").status_code == 204
        role = "uploader"
        assert client.patch(url + "/runbook", json={"label": "업로더 수정"}).status_code == 403
        assert client.delete(url + "/runbook").status_code == 403
        public = client.get("/ingestion/asset-types").json()["items"][0]
        assert public["code"] == "runbook" and ".txt" in public["extensions"]

    assert calls == [("운영 가이드", "document")]


def test_uploader_dependency_allows_uploader_and_admin(monkeypatch):
    """업로더 기능은 업로더와 관리자에게만 허용한다."""
    from service import dependencies

    for role in ("uploader", "admin"):
        user = {"employee_id": "E10001", "roles": [role]}
        monkeypatch.setattr(dependencies, "authorize", lambda request, value=user: value)
        assert dependencies.authorize_uploader(object()) == user

    monkeypatch.setattr(
        dependencies,
        "authorize",
        lambda request: {"employee_id": "E10002", "roles": ["viewer"]},
    )
    with pytest.raises(HTTPException) as error:
        dependencies.authorize_uploader(object())
    assert error.value.status_code == 403
