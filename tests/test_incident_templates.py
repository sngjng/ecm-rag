from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import dependencies
from service.routes import incident_guide


def _client(monkeypatch, role):
    user = {"employee_id": "tester", "roles": [role]}
    app = FastAPI()
    app.include_router(incident_guide.router)
    app.dependency_overrides[incident_guide.authorize] = lambda: user
    monkeypatch.setattr(dependencies, "authorize", lambda request: user)
    return TestClient(app)


def test_templates_can_be_read_by_viewers_but_written_only_by_admins(monkeypatch):
    saved = {
        "template_key": "network",
        "name": "네트워크",
        "content": "# 연결 장애",
        "updated_by": "tester",
    }
    repository = incident_guide.incident_repository
    monkeypatch.setattr(repository, "list_templates", lambda: [saved])
    monkeypatch.setattr(repository, "create_named_template", lambda *args: saved)
    monkeypatch.setattr(repository, "update_named_template", lambda *args: saved)
    payload = {"name": saved["name"], "content": saved["content"]}
    with _client(monkeypatch, "viewer") as client:
        assert client.get("/incident-guide/templates").json() == [
            {**payload, "template_key": "network"},
        ]
        assert client.post("/incident-guide/templates", json=payload).status_code == 403
        assert client.put("/incident-guide/templates/network", json=payload).status_code == 403

    with _client(monkeypatch, "admin") as client:
        assert client.post("/incident-guide/templates", json=payload).status_code == 201
        assert client.put("/incident-guide/templates/network", json=payload).json() == saved
        assert client.post(
            "/incident-guide/templates", json={**payload, "name": " "},
        ).status_code == 422


def test_analysis_uses_selected_template_and_returns_question(monkeypatch):
    repository = incident_guide.incident_repository
    templates = {repository.TEMPLATE_KEY: "# 기본 양식", "network": "# 연결 장애"}

    def get_template(key=repository.TEMPLATE_KEY):
        return {"content": templates[key]} if key in templates else None

    monkeypatch.setattr(repository, "get_template", get_template)
    monkeypatch.setattr(
        incident_guide, "generate_incident_guide", lambda request, text: {"answer": text},
    )
    payload = {"log_text": "ERROR connection refused", "question": "어디를 확인해?"}
    with _client(monkeypatch, "viewer") as client:
        selected = client.post("/incident-guide/analyze", json={**payload, "template_key": "network"})
        assert selected.json() == {"answer": "# 연결 장애", "question": payload["question"]}
        assert client.post("/incident-guide/analyze", json=payload).json()["answer"] == "# 기본 양식"
        assert client.post(
            "/incident-guide/analyze", json={**payload, "template_key": "missing"},
        ).status_code == 404
