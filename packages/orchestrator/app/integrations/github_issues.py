"""
GitHub issues as the mailbox between Guard, beside the live app, and Pulse.

An issue carries the incident twice: as text for people and as data for
`pulse heal`. Crash logs are private, so nothing is posted to a public repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Optional

import httpx

from app.sentinel.models import Incident
from app.validation.secret_scrub import scrub_log

INCIDENT_LABEL = "pulse-incident"
FIX_LABEL = "pulse-fix"          # there is code to repair: starts the workflow
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
INCIDENT_ID = re.compile(r"inc-\d{8}-\d{6}-[0-9a-f]{4}")
_DATA = re.compile(r"<!-- pulse-data -->\s*```json\n(.*?)\n```", re.S)
LOG_LIMIT = 6000


class GitHubError(Exception):
    """In words for the owner. `temporary`: worth trying again."""

    def __init__(self, message: str, temporary: bool = False) -> None:
        super().__init__(message)
        self.temporary = temporary


def own_token() -> str:
    """Only a token the owner set for this project, never one from a .env file."""
    from app.config import settings  # also copies .pulse/config.json into the environment
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise GitHubError(settings.config_problem or (
            "No GitHub token is set. Put your own in the GITHUB_TOKEN environment variable, or run `pulse init`."
        ))
    return token


class GitHub:
    def __init__(self, repo: str, token: str, transport: Optional[httpx.BaseTransport] = None) -> None:
        if not REPOSITORY.fullmatch(repo):
            raise GitHubError(f"'{repo}' is not a repository name. Use owner/name.")
        self.repo = repo
        self._http = httpx.Client(
            base_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com",
            headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "pulse"},
            timeout=20, transport=transport,
        )

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, f"/repos/{self.repo}{path}", **kwargs)
        except httpx.HTTPError as e:
            raise GitHubError(f"GitHub can't be reached ({type(e).__name__})", temporary=True) from None
        code = response.status_code
        if code < 300:
            return response.json() if response.content else None
        limited = code == 429 or (code == 403 and ("retry-after" in response.headers or response.headers.get("x-ratelimit-remaining") == "0"))
        try:
            said = str(response.json().get("message", ""))[:200]
        except ValueError:
            said = ""
        why = {
            401: "GitHub refused the token. It may be wrong or expired.",
            404: f"{self.repo} was not found, or the token has no access to it.",
        }.get(code, f"GitHub answered {code}: {said}")
        raise GitHubError(why, temporary=limited or code >= 500)

    def require_private(self) -> dict:
        about = self.call("GET", "")
        if about.get("private") is not True:
            raise GitHubError(f"{self.repo} is public, so everyone could read your app's crash logs. Use a private repository.")
        return about

    def open_issue(self, title: str, body: str, labels: list[str]) -> dict:
        return self.call("POST", "/issues", json={"title": title, "body": body, "labels": labels})

    def comment(self, number: int, body: str) -> None:
        self.call("POST", f"/issues/{number}/comments", json={"body": body})

    def issue(self, number: int) -> dict:
        return self.call("GET", f"/issues/{number}")

    def same_problem(self, incident: Incident) -> Optional[dict]:
        """An open issue for this very problem."""
        issues = self.call("GET", "/issues", params={"labels": INCIDENT_LABEL, "state": "open", "per_page": 100})
        return next((i for i in issues if _signature(incident) in (i.get("body") or "")), None)

    def open_pull_request(self, title: str, body: str, branch: str, base: str) -> dict:
        return self.call("POST", "/pulls", json={"title": title, "body": body, "head": branch, "base": base, "draft": True})


# ─── The issue's text ───


def plain(text: str) -> str:
    """Text from a log or an AI: no secrets, and it can't notify people or close the block that it is in."""
    return scrub_log(text).replace("```", "'''").replace("@", "@\u200b").replace("<!--", "<! --")


def _signature(incident: Incident) -> str:
    what = incident.error.signature if incident.error else incident.kind.value
    return f"<!-- pulse-signature {hashlib.sha256(f'{incident.app}|{what}'.encode()).hexdigest()[:20]} -->"


def labels(incident: Incident) -> list[str]:
    return [INCIDENT_LABEL, FIX_LABEL] if incident.fixable else [INCIDENT_LABEL]


def title(incident: Incident) -> str:
    return plain(f"{incident.app}: {incident.title}").splitlines()[0][:200]


def body(incident: Incident) -> str:
    error, release = incident.error, incident.release
    rows = [("App", incident.app), ("Release", (release.commit or "")[:12] or release.image or release.image_id[:19])]
    if error and error.file:
        rows.append(("Crash in", f"{error.file}:{error.line}"))
    rows.append(("Noticed after", f"{max(0, incident.detected_at - incident.started_at):.0f} s"))
    table = "\n".join(f"| {name} | `{plain(value).replace('|', '/').replace('`', '')}` |" for name, value in rows)
    done = "\n".join(f"- {plain(t.text)}" for t in incident.timeline)
    next_step = (
        "If the Pulse workflow is set up in this repository, it now writes a fix, tests it and answers here."
        if incident.fixable else "There is no line of code to repair, so this one needs you."
    )
    data = incident.model_dump(mode="json", exclude={"logs", "timeline", "actions"})
    if data["error"]:
        data["error"] = {k: scrub_log(v) if isinstance(v, str) else v for k, v in data["error"].items()}
    data["title"] = scrub_log(data["title"])
    return f"""\
Pulse Guard found a problem in a live app.

| | |
|---|---|
{table}

**What Guard did**
{done}

{next_step}

<details><summary>App log</summary>

```text
{plain(incident.logs)[-LOG_LIMIT:]}
```
</details>

<details><summary>Data for Pulse (do not edit)</summary>

<!-- pulse-data -->
```json
{json.dumps(data, ensure_ascii=True)}
```
</details>
{_signature(incident)}
"""


def read_incident(issue: dict) -> Incident:
    """The incident in an issue, if someone with access to the repository opened it."""
    if issue.get("pull_request") or FIX_LABEL not in {label.get("name") for label in issue.get("labels", [])}:
        raise GitHubError(f"This is not an issue with the label {FIX_LABEL}.")
    if issue.get("author_association") not in TRUSTED:
        raise GitHubError("This issue was opened by someone without access to the repository, so Pulse ignores it.")
    found = _DATA.search((issue.get("body") or "").replace("\r\n", "\n"))
    try:
        incident = Incident(**json.loads(found[1]))
    except (TypeError, ValueError):
        raise GitHubError("The issue has no readable incident from Pulse Guard.") from None
    if not INCIDENT_ID.fullmatch(incident.id):  # it becomes a file and a branch name
        raise GitHubError("The incident in this issue has an invalid id.")
    return incident
