"""
Which web pages may talk to the orchestrator: only the dashboard.

There is no login, so any page open in the same browser could otherwise send
requests to 127.0.0.1: change settings, apply fixes, or spend the owner's key.
A browser always names the page in the Origin header. The command line and
GitHub's webhooks send none.
"""

from __future__ import annotations

from app.config import settings


def _dashboard_origins() -> list[str]:
    found = {settings.dashboard_origin.rstrip("/")}
    for port in (settings.dashboard_port, 3000, 4000):
        found |= {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
    return sorted(found)


ALLOWED_ORIGINS = _dashboard_origins()


class OnlyFromTheDashboard:
    """Refuses requests that another web page sends. CORS alone only hides the answer from it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["path"].startswith(("/api/", "/webhook/")):
            headers = dict(scope["headers"])
            origin = headers.get(b"origin", b"").decode("latin-1")
            own = f"://{headers.get(b'host', b'').decode('latin-1')}"  # the server's own page, /docs
            if origin and origin not in ALLOWED_ORIGINS and not origin.endswith(own):
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"detail": "Only the Pulse dashboard may use this address."}'})
                return
        await self.app(scope, receive, send)
