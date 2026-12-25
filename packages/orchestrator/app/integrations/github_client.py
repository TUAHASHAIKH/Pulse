"""
Pulse Orchestrator — GitHub Client

Wraps GitHub API calls via httpx. Three responsibilities:
  1. Fetch the diff of a pull request
  2. Fetch the list of changed files with their patches
  3. Post a comment on a pull request with agent findings

Uses direct API calls (not MCP) because:
  - We know exactly which 3 endpoints we need
  - httpx is faster and simpler than running an MCP subprocess
  - MCP is better suited for agents that need to discover/browse repos dynamically

All requests use the GITHUB_TOKEN from config for authentication.
"""

import httpx
from pathlib import Path
from typing import Optional

from app.config import settings
from app.utils.logger import setup_logger

logger = setup_logger("pulse.github")

# GitHub API base URL
GITHUB_API = "https://api.github.com"


def in_plain_words(error: Exception, what: str) -> str:
    """Why GitHub refused, and what to do. The error itself only names a web address and a manual."""
    if isinstance(error, httpx.HTTPStatusError):
        code, headers = error.response.status_code, error.response.headers
        try:
            said = f": {error.response.json()['message']}"
        except (ValueError, KeyError, TypeError, httpx.StreamError):
            said = ""
        if code == 401:
            return "GitHub refused the token. It may be wrong or expired: run `pulse init` to set another one."
        if code == 429 or (code == 403 and ("retry-after" in headers or headers.get("x-ratelimit-remaining") == "0")):
            more = "Try again later." if settings.github_token else "With a GitHub token it is much higher: run `pulse init`."
            return f"GitHub's limit of requests per hour is reached. {more}"
        if code in (403, 404) and not settings.github_token:
            return f"{what} was not found, or it needs a GitHub token (every private repository does): run `pulse init`."
        if code == 404:
            return f"{what} was not found, or the GitHub token has no access to it."
        return f"GitHub answered {code}{said}"
    if isinstance(error, httpx.HTTPError):
        return f"GitHub can't be reached ({type(error).__name__})"
    return str(error)


class GitHubClient:
    """
    Async GitHub API client.

    Uses httpx for HTTP requests with proper headers and error handling.
    """

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        """Lazy-init the httpx client with proper headers."""
        if self._client is None:
            if not settings.github_token:
                logger.warning(
                    "GITHUB_TOKEN is not configured. "
                    "GitHub API calls will be unauthenticated (rate-limited)."
                )

            headers = {
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "Pulse-DevOps-Agent/0.1.0",
            }
            if settings.github_token:
                headers["Authorization"] = f"Bearer {settings.github_token}"

            self._client = httpx.AsyncClient(
                base_url=GITHUB_API,
                headers=headers,
                timeout=30.0,
            )
        return self._client

    async def fetch_pr_diff(self, repo: str, pr_number: int) -> str:
        """
        Fetch the full unified diff of a pull request.

        Args:
            repo: Repository full name, e.g. "tuaha/acme-shop"
            pr_number: Pull request number

        Returns:
            The diff as a string in unified diff format.

        Example:
            diff = await github_client.fetch_pr_diff("tuaha/acme-shop", 42)
        """
        client = self._get_client()
        url = f"/repos/{repo}/pulls/{pr_number}"

        logger.info(f"Fetching diff for {repo}#{pr_number}...")

        response = await client.get(
            url,
            headers={"Accept": "application/vnd.github.v3.diff"},
        )

        response.raise_for_status()

        diff_text = response.text
        logger.info(
            f"Fetched diff for {repo}#{pr_number}: "
            f"{len(diff_text)} chars, "
            f"{diff_text.count(chr(10))} lines"
        )
        return diff_text

    async def fetch_pr_files(self, repo: str, pr_number: int) -> list[dict]:
        """
        Fetch the list of files changed in a pull request.

        Returns a list of dicts, each with:
          - filename: "src/auth/login.py"
          - status: "modified" | "added" | "removed"
          - patch: the unified diff for this file (if available)

        This gives per-file granularity, useful for telling the agent
        which files changed.
        """
        client = self._get_client()
        url = f"/repos/{repo}/pulls/{pr_number}/files"

        logger.info(f"Fetching changed files for {repo}#{pr_number}...")

        # GitHub sends one page at a time (30 files by default, 3000 at most).
        # Findings in files missing from this list are dropped, so read them all.
        per_page = 100
        files: list[dict] = []
        for page in range(1, 31):
            response = await client.get(url, params={"per_page": per_page, "page": page})
            response.raise_for_status()
            batch = response.json()
            files.extend(batch)
            if len(batch) < per_page:
                break

        file_list = [
            {
                "filename": f.get("filename", ""),
                "status": f.get("status", ""),
                "additions": f.get("additions", 0),
                "deletions": f.get("deletions", 0),
                "patch": f.get("patch", ""),
            }
            for f in files
        ]

        logger.info(
            f"Found {len(file_list)} changed files in {repo}#{pr_number}"
        )
        return file_list

    async def fetch_pr_head_sha(self, repo: str, pr_number: int) -> str:
        """The newest commit of a pull request."""
        response = await self._get_client().get(f"/repos/{repo}/pulls/{pr_number}")
        response.raise_for_status()
        return response.json()["head"]["sha"]

    async def download_archive(self, repo: str, sha: str, dest: Path, max_bytes: int) -> None:
        """Save the repository at `sha` as a tar.gz. Raises if it is over `max_bytes`."""
        async with self._get_client().stream(
            "GET", f"/repos/{repo}/tarball/{sha}", follow_redirects=True
        ) as response:
            response.raise_for_status()
            size = 0
            with open(dest, "wb") as out:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise RuntimeError(f"{repo} is over {max_bytes // (1024 * 1024)} MB")
                    out.write(chunk)

    async def post_pr_comment(
        self, repo: str, pr_number: int, body: str
    ) -> dict:
        """
        Post a comment on a pull request.

        Used to deliver agent findings directly on the PR.
        The body should be formatted Markdown.

        Args:
            repo: Repository full name
            pr_number: Pull request number
            body: Markdown-formatted comment body

        Returns:
            The created comment as a dict (from GitHub API response)
        """
        client = self._get_client()
        url = f"/repos/{repo}/issues/{pr_number}/comments"

        logger.info(f"Posting comment on {repo}#{pr_number}...")

        response = await client.post(url, json={"body": body})

        if response.status_code == 403:
            logger.error(
                "GitHub API returned 403 — check that your GITHUB_TOKEN "
                "has 'repo' scope for private repos or 'public_repo' for public."
            )
        response.raise_for_status()

        comment = response.json()
        logger.info(
            f"Posted comment on {repo}#{pr_number}: {comment.get('html_url', '')}"
        )
        return comment

    async def close(self):
        """Close the HTTP client (for clean shutdown)."""
        if self._client:
            await self._client.aclose()
            self._client = None


# ─── Singleton ───
github_client = GitHubClient()
