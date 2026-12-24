"""The endpoints behind the dashboard's Incidents page."""

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.sentinel.models import Action, Decision, Incident, Kind, LogError, Release


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_PROJECT_ROOT", str(tmp_path))
    return TestClient(app)


def save(folder, id, **changes):
    error = LogError(at=1, type="TypeError", message="x", file="/app/cart.js", line=2, stack="TypeError: x")
    incident = Incident(**{
        "id": id, "app": "shop", "kind": Kind.CRASH_LOOP, "title": "Keeps crashing", "started_at": 1, "detected_at": 5,
        "release": Release(image_id="i"), "error": error, "decision": Decision(action=Action.REPORT, reason="r", needs_code_fix=True), **changes,
    })
    path = folder / ".pulse" / "incidents" / f"{id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(incident.model_dump(mode="json")), encoding="utf-8")


def test_no_incidents(client):
    assert client.get("/api/incidents").json() == {"incidents": []}


def test_newest_first_with_the_fix(client, tmp_path):
    save(tmp_path, "inc-20270101-000001-aaaa")
    save(tmp_path, "inc-20270101-000002-bbbb", kind=Kind.MEMORY_LEAK, error=None)
    (tmp_path / ".pulse/incidents/inc-20270101-000003-cccc.json").write_text("{broken")
    repair = {"incident": "inc-20270101-000001-aaaa", "app": "shop", "commit": "abc", "file": "cart.js", "line": 2, "status": "succeeded", "crash_reproduced": True}
    (tmp_path / ".pulse/repairs").mkdir()
    (tmp_path / ".pulse/repairs/inc-20270101-000001-aaaa.json").write_text(json.dumps(repair))  # saved by an older version

    leak, crash = client.get("/api/incidents").json()["incidents"]
    assert leak["id"].endswith("bbbb") and leak["fix"] is None and not leak["needs_code_fix"]
    assert crash["fix"] == {"status": "succeeded", "proven": True} and "logs" not in crash
    assert client.get("/api/incidents?limit=1").json()["incidents"] == [leak]

    one = client.get(f"/api/incidents/{crash['id']}").json()
    assert one["error"]["line"] == 2 and one["repair"]["file"] == "cart.js" and one["no_fix_reason"] == ""
    assert "memory leak" in client.get(f"/api/incidents/{leak['id']}").json()["no_fix_reason"]


@pytest.mark.parametrize("id", ["nope", "..%2F..%2Fconfig", "inc-*"])
def test_unknown_incident(client, tmp_path, id):
    save(tmp_path, "inc-20270101-000001-aaaa")
    assert client.get(f"/api/incidents/{id}").status_code == 404
