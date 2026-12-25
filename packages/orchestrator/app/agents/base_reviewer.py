"""
Shared reviewer agent logic for security, performance, and code quality agents.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from app.integrations.llm_client import llm_client, unwrap_reply

# Shape of every reviewer's answer. Given to the model as the tool's input
# schema, so the reply always has a top-level "findings" list (without it the
# model sometimes wrapped the answer as {"file": ..., "input": {...}}).
FINDINGS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": ["critical", "warning", "info"]},
                    "category": {"type": "string"},
                    "title": {"type": "string"},
                    "explanation": {"type": "string"},
                    "suggested_fix": {"type": "string"},
                    "confidence": {"type": "number"},
                    "evidence": {"type": "string"},
                },
                "required": ["file", "line", "severity", "category", "title"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["findings"],
}
from app.models.agent_models import AgentResult, Finding, Severity, TokenUsage
from app.settings_store import get_setting
from app.utils.answers import as_confidence, as_line, as_text
from app.utils.logger import setup_logger
from app.utils.prompts import get_prompt_path
from app.validation.finding_filters import apply_post_parse_filters
from app.ws.socket_server import emit_event

logger = setup_logger("pulse.agent.base")


class BaseReviewer:
    def __init__(self, agent_name: str, prompt_key: str):
        self.agent_name = agent_name
        self.prompt_key = prompt_key

    def _load_system_prompt(self) -> str:
        prompt_path = get_prompt_path(self.prompt_key)
        if not prompt_path.exists():
            raise FileNotFoundError(
                f"{self.agent_name} agent prompt not found at {prompt_path}"
            )
        return prompt_path.read_text(encoding="utf-8")

    def _build_user_message(
        self,
        diff: str,
        changed_files: list[str],
        file_context: str = "",
    ) -> str:
        is_full_file = diff.lstrip().startswith("## File:")
        parts: list[str] = []

        if file_context:
            parts.append(file_context)
            parts.append("")

        if changed_files:
            header = "## Files Under Review" if is_full_file else "## Changed Files"
            parts.append(header)
            for f in changed_files:
                parts.append(f"- {f}")
            parts.append("")

        if is_full_file:
            parts.append("## Source Files")
            parts.append(diff)
        else:
            parts.append("## Diff")
            parts.append("```diff")
            parts.append(diff)
            parts.append("```")

        return "\n".join(parts)

    def _parse_findings(
        self, parsed_json: Optional[dict | list], filtered: Optional[dict[str, int]] = None
    ) -> tuple[list[Finding], str]:
        if parsed_json is None:
            return [], "Failed to parse LLM response as JSON"

        # older cached replies may still carry a wrapper ({"input": {...}})
        parsed_json = unwrap_reply(parsed_json)
        if isinstance(parsed_json, list):
            raw_findings = parsed_json
            summary = ""
        elif isinstance(parsed_json, dict):
            if "findings" not in parsed_json:
                # Not the expected shape: say so instead of reporting "clean"
                raise ValueError(
                    "reply has no 'findings' list (keys: "
                    + ", ".join(sorted(map(str, parsed_json))[:6]) + ")"
                )
            raw_findings = parsed_json.get("findings") or []
            summary = as_text(parsed_json.get("summary"))
        else:
            return [], "Unexpected LLM response format"

        findings: list[Finding] = []
        for raw in raw_findings:
            try:
                try:
                    severity = Severity(as_text(raw.get("severity"), "warning").strip().lower())
                except ValueError:
                    severity = Severity.WARNING

                findings.append(
                    Finding(
                        file=as_text(raw.get("file"), "unknown"),
                        line=as_line(raw.get("line")),
                        severity=severity,
                        category=as_text(raw.get("category"), "unknown"),
                        title=as_text(raw.get("title"), "Untitled finding"),
                        explanation=as_text(raw.get("explanation")),
                        suggested_fix=as_text(raw.get("suggested_fix")),
                        confidence=as_confidence(raw.get("confidence"), 0.8),
                        evidence=as_text(raw.get("evidence")),
                    )
                )
            except Exception as e:
                logger.warning(f"Skipping malformed finding: {e}")
                if filtered is not None:
                    filtered["unreadable"] = filtered.get("unreadable", 0) + 1

        return findings, summary

    def _build_summary(self, findings: list[Finding], summary: str) -> str:
        if summary:
            return summary
        counts = {"critical": 0, "warning": 0, "info": 0}
        for f in findings:
            counts[f.severity.value] = counts.get(f.severity.value, 0) + 1
        parts = []
        if counts["critical"]:
            parts.append(f"{counts['critical']} critical")
        if counts["warning"]:
            parts.append(f"{counts['warning']} warning")
        if counts["info"]:
            parts.append(f"{counts['info']} info")
        if parts:
            return f"Found {', '.join(parts)} issue(s)."
        return f"No {self.agent_name} issues found."

    async def run(
        self,
        diff: str,
        changed_files: Optional[list[str]] = None,
        file_context: str = "",
        model: Optional[str] = None,
    ) -> AgentResult:
        changed_files = changed_files or []
        start_time = time.time()
        spent = TokenUsage()  # by every call, also one whose answer could not be used

        await emit_event("agent_started", {
            "agent": self.agent_name,
            "status": "scanning",
            "message": f"{self.agent_name.title()} Agent scanning {len(changed_files)} file(s)...",
        })

        logger.info(
            f"{self.agent_name.title()} Agent starting — "
            f"{len(changed_files)} files, {len(diff)} chars of diff"
        )

        try:
            system_prompt = self._load_system_prompt()
            user_message = self._build_user_message(diff, changed_files, file_context)

            timeout = float(get_setting("agent_timeout_seconds", 120))
            deadline = time.monotonic() + timeout

            async def call_llm(message: str):
                nonlocal spent
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError()
                response = await asyncio.wait_for(
                    llm_client.call(
                        system_prompt=system_prompt, user_message=message, model=model,
                        result_schema=FINDINGS_SCHEMA,
                    ),
                    timeout=remaining,
                )
                spent += response.token_usage
                return response

            try:
                response = await call_llm(user_message)
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"timed out after {timeout:.0f}s (setting: agent_timeout_seconds)"
                ) from None

            # An unusable reply used to become "no findings" — a silent false
            # negative. Retry once, then report it as an agent error.
            if response.parsed_json is None or response.truncated:
                reason = (
                    "reply was cut off at the output token limit"
                    if response.truncated else "reply was not valid JSON"
                )
                logger.warning(f"{self.agent_name}: {reason} — retrying once")
                retry_note = (
                    "\n\nNOTE: Your previous answer was unusable ("
                    + reason
                    + "). Respond with valid JSON only. If there are many issues, "
                    "report only the most severe ones and keep explanations short."
                )
                try:
                    response = await call_llm(user_message + retry_note)
                except asyncio.TimeoutError:
                    raise RuntimeError(
                        f"timed out after {timeout:.0f}s while retrying an unusable reply"
                    ) from None
                if response.parsed_json is None:
                    raise RuntimeError(
                        f"LLM {reason} twice — no findings could be read "
                        "(this is not the same as a clean result)"
                    )
                if response.truncated:
                    logger.warning(
                        f"{self.agent_name}: reply still truncated but parseable — using it"
                    )

            filtered: dict[str, int] = {}
            findings, summary = self._parse_findings(response.parsed_json, filtered)
            findings = apply_post_parse_filters(findings, self.agent_name, filtered)
            summary = self._build_summary(findings, summary)
            duration = time.time() - start_time

            result = AgentResult(
                agent_name=self.agent_name,
                findings=findings,
                summary=summary,
                token_usage=spent,
                duration_seconds=round(duration, 2),
                filtered=filtered,
            )

            await emit_event("agent_completed", {
                "agent": self.agent_name,
                "status": "completed",
                "findings_count": len(findings),
                "summary": summary,
                "duration": round(duration, 2),
            })

            logger.info(
                f"{self.agent_name.title()} Agent finished — {len(findings)} findings, "
                f"{duration:.1f}s, {spent.total_tokens} tokens"
            )
            return result

        except Exception as e:
            duration = time.time() - start_time
            error_msg = f"{self.agent_name.title()} Agent failed: {str(e)}"
            logger.error(error_msg)

            await emit_event("agent_completed", {
                "agent": self.agent_name,
                "status": "error",
                "error": str(e),
                "duration": round(duration, 2),
            })

            return AgentResult(
                agent_name=self.agent_name,
                findings=[],
                summary="",
                token_usage=spent,
                error=error_msg,
                duration_seconds=round(duration, 2),
            )
