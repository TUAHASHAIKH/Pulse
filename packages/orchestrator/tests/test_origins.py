"""Only the dashboard may use the orchestrator from a browser."""

import pytest
from fastapi.testclient import TestClient

from app import main, settings_store, state_tracker
from app.ws.socket_server import sio

client = TestClient(main.app, base_url="http://127.0.0.1:8000")
EVIL = {"Origin": "https://evil.example"}


@pytest.fixture(autouse=True)
def settings_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_store, "_get_settings_path", lambda: tmp_path / "settings.json")
    return tmp_path / "settings.json"


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/api/settings", b'{"fix_delivery": "local"}'),  # without a content type, so the browser doesn't ask first
    ("POST", "/api/review/full", None),
    ("POST", "/api/fix/apply-all", b'{"review_id": "x", "dry_run": false}'),
    ("GET", "/api/settings", None),
    ("POST", "/webhook/github", b"{}"),
])
def test_another_website_is_refused(method, path, body, settings_file, monkeypatch):
    monkeypatch.setattr(state_tracker, "get_files_needing_scan", lambda *a, **k: pytest.fail("the audit started"))
    assert client.request(method, path, content=body, headers=EVIL).status_code == 403
    assert not settings_file.exists()


@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:4000", "http://127.0.0.1:8000"])
def test_the_dashboard_and_the_docs_page_work(origin):
    answer = client.get("/api/settings", headers={"Origin": origin})
    assert answer.status_code == 200
    if "8000" not in origin:
        assert answer.headers["access-control-allow-origin"] == origin
        assert origin in sio.eio.cors_allowed_origins


def test_the_command_line_and_webhooks_send_no_origin():
    assert client.post("/api/settings", json={"auto_repair": False}).json()["success"]
    assert client.get("/health", headers=EVIL).status_code == 200
    assert client.post("/webhook/github", content=b"{}").status_code in (401, 500)
