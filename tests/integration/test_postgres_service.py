"""PostgreSQL을 사용하는 API/worker/search 통합 테스트.

로컬 단위 테스트에서는 DB를 요구하지 않도록 ``RAG_DB_DSN``이 설정된 경우에만
실행한다. 테스트 DB의 ``rag`` 스키마에는 ``sql/001_pgvector.sql``이 먼저 적용되어
있어야 한다.
"""
from __future__ import annotations

import os
import shutil

import pytest


pytestmark = pytest.mark.skipif(
    not os.getenv("RAG_DB_DSN"),
    reason="PostgreSQL 통합 테스트는 RAG_DB_DSN이 필요합니다",
)


@pytest.fixture(autouse=True)
def clean_test_state():
    """각 테스트가 독립적으로 실행되도록 DB와 테스트 산출물을 초기화한다."""
    from service.config import get_settings
    from service.db import connect

    settings = get_settings()
    with connect() as connection:
        connection.execute("TRUNCATE TABLE auth_sessions, assets CASCADE")

    for directory in (settings.paths.upload_root, settings.paths.artifact_root):
        shutil.rmtree(directory, ignore_errors=True)

    yield

    with connect() as connection:
        connection.execute("TRUNCATE TABLE auth_sessions, assets CASCADE")

    for directory in (settings.paths.upload_root, settings.paths.artifact_root):
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from service.api import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth_headers(client) -> dict[str, str]:
    """로그인 미구현 임시 모드는 세션 쿠키 없이 같은 endpoint를 사용한다."""
    return {}


def test_health_auth_and_asset_crud(client, auth_headers):
    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.json() == {"status": "ok", "profile": "unit-test"}

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "postgresql"}

    assert client.get("/api/v1/assets").status_code == 200

    me = client.get("/api/v1/auth/me", headers=auth_headers)
    assert me.status_code == 200
    assert me.json()["employee_id"] == "temporary"
    assert me.json()["temporary_access"] is True
    assert me.json()["authentication_enabled"] is False

    created = client.post(
        "/api/v1/assets",
        headers=auth_headers,
        json={
            "asset_type": "document",
            "subtype": "operation_guide",
            "title": "ECM 통합 테스트 문서",
            "owner_org": "테스트부서",
            "metadata": {"source": "pytest"},
        },
    )
    assert created.status_code == 201
    asset_id = created.json()["asset_id"]

    listed = client.get("/api/v1/assets", headers=auth_headers)
    assert listed.status_code == 200
    assert [item["asset_id"] for item in listed.json()["items"]] == [asset_id]

    updated = client.patch(
        f"/api/v1/assets/{asset_id}",
        headers=auth_headers,
        json={"title": "수정된 ECM 통합 테스트 문서"},
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "수정된 ECM 통합 테스트 문서"

    deleted = client.delete(f"/api/v1/assets/{asset_id}", headers=auth_headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/assets/{asset_id}", headers=auth_headers).status_code == 404


def test_upload_worker_pgvector_search_roundtrip(client, auth_headers):
    from service.repositories import jobs
    from service.schemas import UploadSearchRequest
    from service.search import search_by_uploader
    from service.worker import process

    content = (
        "전자결재 연계 운영지침\n\n"
        "ECM 문서 자산은 원본, 메타데이터, 처리 이력과 검색 청크를 함께 보존한다."
    )
    uploaded = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={
            "asset_type": "document",
            "subtype": "operation_guide",
            "title": "전자결재 연계 운영지침",
            "lifecycle_status": "approved",
            "version_label": "1.0",
        },
        files={"file": ("ecm-guide.txt", content.encode("utf-8"), "text/plain")},
    )
    assert uploaded.status_code == 202, uploaded.text
    job_id = uploaded.json()["job_id"]

    claimed = jobs.claim_jobs("pytest-worker", limit=1, lease_seconds=30)
    assert [str(job["job_id"]) for job in claimed] == [job_id]
    process(job_id, "pytest-worker")

    completed = client.get(f"/api/v1/ingestion/jobs/{job_id}", headers=auth_headers)
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    assert completed.json()["chunk_count"] >= 1

    searched = client.post(
        "/api/v1/search",
        headers=auth_headers,
        json={"query": "전자결재 ECM 문서 자산", "limit": 5},
    )
    assert searched.status_code == 200, searched.text
    results = searched.json()["results"]
    assert results
    assert results[0]["title"] == "전자결재 연계 운영지침"
    assert "문서 자산" in results[0]["content"]

    matched = search_by_uploader(UploadSearchRequest(search_term="GUIDE.TXT"))["results"]
    assert [result["source_filename"] for result in matched] == ["ecm-guide.txt"]
    assert search_by_uploader(UploadSearchRequest(search_term="ecm_guide"))["results"] == []

    # 실제 pgvector 컬럼에 설정 차원과 동일한 벡터가 저장됐는지 확인한다.
    from service.config import get_settings
    from service.db import connect

    with connect() as connection:
        row = connection.execute(
            "SELECT vector_dims(embedding) AS dimensions FROM chunks LIMIT 1"
        ).fetchone()
    assert row["dimensions"] == get_settings().models.embedding.dimension


def test_upload_requires_confirmation_before_adding_existing_asset_version(client, auth_headers):
    """같은 제목/파일명 후보는 자동 병합하지 않고 사용자 확인 후 버전으로 연결한다."""
    common_data = {
        "asset_type": "document",
        "subtype": "operation_guide",
        "title": "전자결재 운영지침",
        "system_name": "전자결재",
        "version_label": "1.0",
    }
    first = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data=common_data,
        files={"file": ("approval-guide.txt", b"first version", "text/plain")},
    )
    assert first.status_code == 202, first.text
    asset_id = first.json()["asset_id"]

    candidate_response = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={**common_data, "version_label": "2.0"},
        files={"file": ("approval-guide.txt", b"updated second version", "text/plain")},
    )
    assert candidate_response.status_code == 409, candidate_response.text
    body = candidate_response.json()
    assert body["code"] == "duplicate_confirmation_required"
    assert body["candidates"][0]["asset_id"] == asset_id
    assert "동일한 제목" in body["candidates"][0]["match_reasons"]

    # 확인 응답 전에는 새 Version이 만들어지지 않는다.
    versions_before = client.get(
        f"/api/v1/assets/{asset_id}/versions", headers=auth_headers
    )
    assert len(versions_before.json()["items"]) == 1

    confirmed = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={
            **common_data,
            "version_label": "2.0",
            "duplicate_action": "new_version",
            "confirmed_asset_id": asset_id,
        },
        files={"file": ("approval-guide.txt", b"updated second version", "text/plain")},
    )
    assert confirmed.status_code == 202, confirmed.text
    assert confirmed.json()["asset_id"] == asset_id

    versions_after = client.get(
        f"/api/v1/assets/{asset_id}/versions", headers=auth_headers
    )
    assert len(versions_after.json()["items"]) == 2

    from service.db import connect
    with connect() as connection:
        audit = connection.execute(
            """SELECT action, employee_id, employee_name, department
                 FROM upload_audit WHERE asset_id=%s ORDER BY created_at""",
            (asset_id,),
        ).fetchall()
    assert [row["action"] for row in audit] == ["new_asset", "new_version"]
    assert {row["employee_id"] for row in audit} == {"temporary"}
    assert {row["department"] for row in audit} == {"IDC본부"}

    history = client.get(
        f"/api/v1/assets/{asset_id}/upload-history", headers=auth_headers
    )
    assert history.status_code == 200
    assert len(history.json()["items"]) == 2
    assert history.json()["items"][0]["employee_name"] == "임시 사용자"


@pytest.mark.parametrize(
    ("asset_type", "original_name", "new_name", "replace_existing"),
    [
        ("document", "회의록.txt", "회의록_1207.txt", True),
        ("document", "회의록.txt", "new회의록.txt", False),
        ("document", "회의록.txt", "회의록_v2.txt", True),
        ("document", "회의록.txt", "주간회의.txt", False),
        ("document", "ReleaseNotes.txt", "new_release-notes.txt", True),
        ("source_code", "builder.jar", "builder-api.jar", True),
        ("source_code", "OrderService.java", "OrderServiceV2.java", False),
    ],
)
def test_similar_filename_upload_requires_explicit_choice(
    client, auth_headers, asset_type, original_name, new_name, replace_existing,
):
    endpoint = "/api/v1/ingestion/uploads"
    data = {"asset_type": asset_type, "repository": "test-project"}
    original = client.post(
        endpoint, headers=auth_headers, data=data,
        files={"file": (original_name, b"original", "application/octet-stream")},
    )
    assert original.status_code == 202, original.text
    old = original.json()
    original_url = f"/api/v1/assets/{old['asset_id']}"
    updated = {"file": (new_name, b"updated", "application/octet-stream")}

    confirmation = client.post(endpoint, headers=auth_headers, data=data, files=updated)
    assert confirmation.status_code == 409, confirmation.text
    assert confirmation.json()["code"] == "similar_filename_confirmation_required"
    assert [candidate["current_version_id"] for candidate in confirmation.json()["candidates"]] == [old["version_id"]]
    assert client.get(original_url, headers=auth_headers).status_code == 200

    choice = {**data, "duplicate_action": "confirm_similar"}
    if replace_existing:
        choice["replace_version_ids"] = old["version_id"]
    accepted = client.post(endpoint, headers=auth_headers, data=choice, files=updated)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["asset_id"] != old["asset_id"]
    assert client.get(original_url, headers=auth_headers).status_code == (404 if replace_existing else 200)


def test_similar_filename_can_add_version_without_renaming(client, auth_headers):
    endpoint = "/api/v1/ingestion/uploads"
    original = client.post(
        endpoint, headers=auth_headers, data={"asset_type": "document"},
        files={"file": ("계획서.txt", b"original plan", "text/plain")},
    )
    assert original.status_code == 202, original.text
    original = original.json()
    files = {"file": ("계획서_v2.txt", b"updated plan", "text/plain")}
    check = client.post(endpoint, headers=auth_headers, data={"asset_type": "document"}, files=files)
    assert check.status_code == 409, check.text
    assert check.json()["code"] == "similar_filename_confirmation_required"
    choice = {
        "duplicate_action": "new_similar_version", "asset_type": "document",
        "confirmed_asset_id": original["asset_id"], "confirmed_similar_version_id": original["version_id"],
    }
    wrong_type = client.post(endpoint, headers=auth_headers, data={**choice, "asset_type": "incident"}, files=files)
    assert wrong_type.status_code == 409, wrong_type.text
    accepted = client.post(endpoint, headers=auth_headers, data=choice, files=files)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["asset_id"] == original["asset_id"]
    versions = client.get(f"/api/v1/assets/{original['asset_id']}/versions", headers=auth_headers).json()["items"]
    assert [(item["source_filename"], item["version_label"], item["is_current"]) for item in versions] == [
        ("계획서_v2.txt", "2", True), ("계획서.txt", "1", False),
    ]
    stale = client.post(
        endpoint, headers=auth_headers, data=choice,
        files={"file": ("계획서_v3.txt", b"third plan", "text/plain")},
    )
    assert stale.status_code == 409, stale.text


def test_upload_compares_across_asset_types_and_edit_requeues_original(client, auth_headers):
    from service.db import connect

    endpoint = "/api/v1/ingestion/uploads"
    first = client.post(
        endpoint, headers=auth_headers, data={"asset_type": "document"},
        files={"file": ("meeting.txt", b"original", "text/plain")},
    )
    assert first.status_code == 202, first.text
    original = first.json()
    asset_url = f"/api/v1/assets/{original['asset_id']}"
    exact = client.post(
        endpoint, headers=auth_headers, data={"asset_type": "incident"},
        files={"file": ("meeting.txt", b"original", "text/plain")},
    )
    assert exact.status_code == 409
    candidate = exact.json()["candidates"][0]
    assert candidate["asset_id"] == original["asset_id"]
    assert candidate["same_asset_type"] is False
    assert candidate["exact_content"] is True

    similar = client.post(
        endpoint, headers=auth_headers, data={"asset_type": "incident"},
        files={"file": ("new_meeting.txt", b"updated", "text/plain")},
    )
    assert similar.status_code == 409
    assert similar.json()["code"] == "similar_filename_confirmation_required"
    assert similar.json()["candidates"][0]["asset_type"] == "document"

    change = {"asset_type": "incident", "title": "회의록 정리"}
    assert client.patch(asset_url, headers=auth_headers, json=change).status_code == 409
    with connect() as connection:
        connection.execute("UPDATE ingestion_jobs SET status='completed' WHERE job_id=%s", (original["job_id"],))
    revised = client.patch(asset_url, headers=auth_headers, json=change)
    assert revised.status_code == 200, revised.text
    assert revised.json()["title"] == change["title"]
    assert revised.json()["asset_type"] == change["asset_type"]
    with connect() as connection:
        work = connection.execute(
            """SELECT j.status, v.metadata FROM ingestion_jobs j JOIN asset_versions v USING(version_id)
               WHERE j.job_id=%s""",
            (original["job_id"],),
        ).fetchone()
    assert work["status"] == "queued"
    assert work["metadata"]["asset_reclassification_pending"] is True


def test_admin_assets_hide_failed_uploads_and_keep_their_jobs():
    from uuid import uuid4

    from service.db import connect
    from service.repositories import admin, assets
    from service.schemas import AssetCreate

    pending = assets.create_asset(AssetCreate(asset_type="document", title="Pending"))
    failed = assets.create_asset(AssetCreate(asset_type="document", title="Failed"))
    existing = assets.create_asset(AssetCreate(asset_type="document", title="Existing"))
    manual = assets.create_asset(AssetCreate(asset_type="document", title="Manual"))

    with connect() as connection:
        for asset, status, indexed, current in (
            (pending, "queued", False, True),
            (failed, "failed", False, True),
            (existing, "completed", True, False),
            (existing, "failed", False, True),
        ):
            version_id = uuid4()
            connection.execute(
                """INSERT INTO asset_versions (
                       version_id, asset_id, version_label, source_filename, source_path,
                       sha256, is_current, indexed_at
                   ) VALUES (%s, %s, '1', 'test.txt', 'test.txt', %s, %s,
                             CASE WHEN %s THEN now() END)""",
                (version_id, asset["asset_id"], version_id.hex * 2, current, indexed),
            )
            job_id = uuid4()
            connection.execute(
                "INSERT INTO ingestion_jobs (job_id, version_id, status) VALUES (%s, %s, %s)",
                (job_id, version_id, status),
            )
            connection.execute(
                """INSERT INTO upload_audit (
                       audit_id, asset_id, version_id, job_id, action, employee_id, employee_name
                   ) VALUES (%s, %s, %s, %s, 'new_version', %s, %s)""",
                (uuid4(), asset["asset_id"], version_id, job_id, status, status),
            )

    options = {"query": None, "asset_type": "document", "include_deleted": True}
    visible_assets = admin.list_assets(**options, limit=10, offset=0)
    counts = {item["asset_id"]: item["version_count"] for item in visible_assets["items"]}
    assert counts == {pending["asset_id"]: 1, existing["asset_id"]: 1, manual["asset_id"]: 0}
    uploaders = {item["asset_id"]: item["uploader_name"] for item in visible_assets["items"]}
    assert uploaders == {
        pending["asset_id"]: "queued", existing["asset_id"]: "completed", manual["asset_id"]: None,
    }
    assert admin.list_assets(**options, limit=1, offset=2)["total"] == 3
    assert len(admin.list_versions(existing["asset_id"])) == 1
    assert admin.list_versions(failed["asset_id"]) == []
    assert admin.get_stats()["assets"] == 3
    assert admin.get_stats()["versions"] == 2
    assert {job["asset_id"] for job in admin.list_jobs("failed", 10, 0)["items"]} == {
        failed["asset_id"],
        existing["asset_id"],
    }


def test_similar_title_alone_does_not_require_duplicate_confirmation(client, auth_headers):
    """builder.jar와 builder-api.jar는 이름이 비슷해도 별도 Asset으로 등록한다."""
    first = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={"asset_type": "source_code", "title": "builder.jar"},
        files={"file": ("builder.jar", b"first jar bytes", "application/java-archive")},
    )
    assert first.status_code == 202, first.text

    second = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={"asset_type": "source_code", "title": "builder-api.jar"},
        files={"file": ("builder-api.jar", b"second jar bytes", "application/java-archive")},
    )
    assert second.status_code == 202, second.text
    assert second.json()["asset_id"] != first.json()["asset_id"]


def test_exact_failed_upload_reuses_and_requeues_existing_job(client, auth_headers):
    """파싱 실패한 동일 원본 재업로드는 중복 Asset 대신 기존 job을 재접수한다."""
    payload = {
        "asset_type": "source_code",
        "title": "재처리 대상 JAR",
        "repository": "builder.jar",
    }
    first = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data=payload,
        files={"file": ("builder.jar", b"same-test-jar-content", "application/java-archive")},
    )
    assert first.status_code == 202, first.text
    original = first.json()

    from service.db import connect
    with connect() as connection:
        connection.execute(
            """UPDATE ingestion_jobs
                  SET status='failed', attempts=max_attempts, error_detail='CFR 설정 오류',
                      completed_at=now(), updated_at=now()
                WHERE job_id=%s""",
            (original["job_id"],),
        )

    retried = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data=payload,
        files={"file": ("builder.jar", b"same-test-jar-content", "application/java-archive")},
    )
    assert retried.status_code == 202, retried.text
    body = retried.json()
    assert body["reused_existing_upload"] is True
    assert body["asset_id"] == original["asset_id"]
    assert body["version_id"] == original["version_id"]
    assert body["job_id"] == original["job_id"]
    assert body["status"] == "queued"

    with connect() as connection:
        counts = connection.execute(
            """SELECT
                 (SELECT count(*) FROM assets WHERE title='재처리 대상 JAR') AS assets,
                 (SELECT count(*) FROM asset_versions WHERE asset_id=%s) AS versions""",
            (original["asset_id"],),
        ).fetchone()
    assert counts == {"assets": 1, "versions": 1}


def test_custom_asset_type_is_used_for_upload_and_archives_without_removing_assets(client, monkeypatch):
    from uuid import uuid4

    from service import dependencies
    from service.repositories import jobs

    user = {"employee_id": "test", "employee_name": "테스트 관리자", "roles": ["admin"]}
    monkeypatch.setattr(dependencies, "authorize", lambda request: user)
    path = "/api/v1/admin/asset-types"
    created = client.post(path, json={"label": f"운영 로그 {uuid4()}", "parser_type": "error_trace"})
    assert created.status_code == 201, created.text
    code = created.json()["code"]
    registered = client.post(
        "/api/v1/ingestion/uploads", data={"asset_type": code},
        files={"file": ("ops.log", b"ERROR restart failed", "text/plain")},
    )
    assert registered.status_code == 202, registered.text
    asset_id, job_id = (registered.json()[key] for key in ("asset_id", "job_id"))
    assert jobs.get_job(job_id)["parser_type"] == "error_trace"
    assert client.delete(f"{path}/{code}").status_code == 204
    menu = client.get("/api/v1/ingestion/asset-types").json()["items"]
    assert code not in {row["code"] for row in menu}
    rejected = client.post(
        "/api/v1/ingestion/uploads", data={"asset_type": code},
        files={"file": ("new.log", b"ERROR new operation", "text/plain")},
    )
    assert rejected.status_code == 422
    assert client.get(f"/api/v1/assets/{asset_id}").json()["asset_type"] == code
    assert jobs.get_job(job_id)["parser_type"] == "error_trace"


def test_admin_asset_and_pgvector_chunk_crud(client, auth_headers):
    """관리 화면 API가 자산 soft delete와 검색 청크 CRUD를 일관되게 수행한다."""
    from service.repositories import jobs
    from service.worker import process

    uploaded = client.post(
        "/api/v1/ingestion/uploads",
        headers=auth_headers,
        data={"asset_type": "document", "title": "관리자 CRUD 시험 문서"},
        files={"file": ("admin-test.txt", "초기 검색 본문".encode(), "text/plain")},
    )
    assert uploaded.status_code == 202, uploaded.text
    upload_body = uploaded.json()
    claimed = jobs.claim_jobs("admin-test-worker", limit=1, lease_seconds=30)
    assert [str(row["job_id"]) for row in claimed] == [upload_body["job_id"]]
    process(upload_body["job_id"], "admin-test-worker")

    stats = client.get("/api/v1/admin/stats", headers=auth_headers)
    assert stats.status_code == 200
    assert stats.json()["assets"] == 1
    assert stats.json()["chunks"] >= 1

    created = client.post(
        "/api/v1/admin/chunks",
        headers=auth_headers,
        json={
            "version_id": upload_body["version_id"],
            "kind": "admin_note",
            "display_content": "관리자가 추가한 검색 지식",
            "identifier": "ADMIN-NOTE-1",
            "metadata": {"source": "admin-test"},
        },
    )
    assert created.status_code == 201, created.text
    chunk_id = created.json()["chunk_id"]
    assert created.json()["embedding_dimensions"] == 1024

    updated = client.patch(
        f"/api/v1/admin/chunks/{chunk_id}",
        headers=auth_headers,
        json={"display_content": "수정된 관리자 검색 지식"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["embedding_content"] == "수정된 관리자 검색 지식"

    listed = client.get(
        "/api/v1/admin/chunks",
        headers=auth_headers,
        params={"q": "수정된 관리자", "version_id": upload_body["version_id"]},
    )
    assert listed.status_code == 200
    assert [row["chunk_id"] for row in listed.json()["items"]] == [chunk_id]

    deleted_chunk = client.delete(
        f"/api/v1/admin/chunks/{chunk_id}", headers=auth_headers
    )
    assert deleted_chunk.status_code == 204

    deleted_asset = client.delete(
        f"/api/v1/admin/assets/{upload_body['asset_id']}", headers=auth_headers
    )
    assert deleted_asset.status_code == 204
    deleted_list = client.get(
        "/api/v1/admin/assets",
        headers=auth_headers,
        params={"include_deleted": True},
    ).json()["items"]
    assert deleted_list[0]["deleted_at"] is not None

    restored = client.post(
        f"/api/v1/admin/assets/{upload_body['asset_id']}/restore", headers=auth_headers
    )
    assert restored.status_code == 200
    assert restored.json()["deleted_at"] is None
