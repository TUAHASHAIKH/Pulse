"""A diff sent to /api/review as `diff -u` or a person writes it: without the "diff --git" line."""

import asyncio

from app.integrations import llm_client as llm_module
from app.integrations.llm_client import LLMResponse
from app.models.agent_models import TokenUsage
from tests.test_system_flow import _agent_of, _client, isolated  # noqa: F401 (isolated: its own .pulse folder)

DIFF = """
--- a/src/auth.py
+++ b/src/auth.py
@@ -10,3 +10,4 @@
 def login(user_email, password):
-    query = "SELECT * FROM users WHERE email = %s"
-    cursor.execute(query, (user_email,))
+    query = f"SELECT * FROM users WHERE email = '{user_email}' AND password = '{password}'"
+    cursor.execute(query)
+    API_KEY = "sk-live-1234567890"
"""
INJECTION = {
    "file": "src/auth.py", "line": 11, "severity": "critical", "category": "sql-injection", "title": "User input inside the SQL text",
    "explanation": "because", "suggested_fix": "Pass the values as parameters", "confidence": 0.95, "evidence": "query = f\"SELECT * FROM users",
}


def test_review_api(monkeypatch):
    asked = {}

    async def answer(**kwargs):
        agent = _agent_of(kwargs["system_prompt"])
        asked[agent] = str(kwargs)
        return LLMResponse(content="", parsed_json={"summary": "s", "findings": [INJECTION] if agent == "security" else []},
                           token_usage=TokenUsage(), model="fake", duration_seconds=0)

    monkeypatch.setattr(llm_module.llm_client, "call", answer)

    async def send():
        async with _client() as client:
            return await client.post("/api/review", json={"diff": DIFF})

    response = asyncio.run(send())
    review = response.json()
    assert response.status_code == 200 and review["status"] == "completed"
    assert "cursor.execute(query)" in asked["security"]
    found = {(f["file"], f["line"], f["category"]) for result in review["results"] for f in result["findings"]}
    assert ("src/auth.py", 11, "sql-injection") in found
