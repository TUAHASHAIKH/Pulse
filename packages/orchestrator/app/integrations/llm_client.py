"""
Pulse Orchestrator — LLM Client

Provider-agnostic wrapper for LLM API calls.
Supports Anthropic (Claude), OpenAI (GPT) and Groq (OpenAI-compatible API).

Key design decisions:
  - Structured output from every call:
      * Anthropic → a forced tool call, so the reply arrives as a parsed object
        instead of free text that might contain prose or code fences
      * OpenAI / Groq → response_format={"type": "json_object"}
  - Truncated replies (hit max_tokens) are flagged on the response, so callers
    can report an error instead of silently treating it as "no findings"
  - Retries on transient errors (rate limits, timeouts) with exponential backoff
  - Logs token usage for cost tracking
  - Provider is chosen at config time; the model can be overridden per call,
    per project (LLM_MODEL / "llm_model" in .pulse/config.json) or falls back
    to DEFAULT_MODELS

Usage:
    from app.integrations.llm_client import llm_client
    result = await llm_client.call("You are a security expert...", "Review this diff...")
"""

import asyncio
import json
import re
import time
from typing import Any, Optional, cast

from app.config import settings
from app.integrations import llm_cache
from app.models.agent_models import TokenUsage
from app.settings_store import get_setting
from app.static_analysis.secrets_scanner import redact_secrets, restore_secrets
from app.utils.logger import setup_logger

logger = setup_logger("pulse.llm")

# Maximum retries on transient errors
MAX_RETRIES = 3

# Default output budget. 4096 was too small for diffs with many findings:
# the JSON got cut off mid-object, failed to parse, and the agent reported
# zero issues.
DEFAULT_MAX_TOKENS = 8192

# Keys a model sometimes wraps its whole answer in, e.g. Claude's tool call
# arriving as {"input": {"findings": [...]}} instead of {"findings": [...]}.
_WRAPPER_KEYS = (
    "input", "inputs", "parameters", "arguments", "result", "output", "response", "data", "json",
)
# Labels a model sometimes puts next to the wrapper ({"file": ..., "input": {...}});
# they carry no answer, so they are dropped when the rest is a single wrapper.
_LABEL_KEYS = ("file", "path", "name", "tool", "type")


def merge_tool_calls(calls: list) -> dict | list:
    """
    The model was asked to call submit_result once, but sometimes calls it once
    per file. Keeping only the last call lost every other file's findings, so
    findings lists are concatenated; for any other shape the first call wins.
    """
    if len(calls) == 1:
        return calls[0]
    if all(isinstance(c, dict) and isinstance(c.get("findings"), list) for c in calls):
        merged = dict(calls[0])
        merged.pop("file", None)
        merged["findings"] = [f for c in calls for f in c["findings"]]
        summaries = [c.get("summary") for c in calls if c.get("summary")]
        if summaries:
            merged["summary"] = " ".join(summaries)
        return merged
    if all(isinstance(c, list) for c in calls):
        return [f for c in calls for f in c]
    return calls[0]


def unwrap_reply(value):
    """
    Remove one or more wrapper layers around a structured reply. Only unwraps a
    dict whose sole key is a known wrapper (or whose only dict value holds the
    answer), so a real answer is never changed.
    """
    for _ in range(3):
        if not isinstance(value, dict):
            return value
        if len(value) > 1:
            rest = {k: v for k, v in value.items() if k not in _LABEL_KEYS}
            if len(rest) != 1 or next(iter(rest)) not in _WRAPPER_KEYS:
                return value
            value = rest
        if len(value) != 1:
            return value
        (key, inner), = value.items()
        if key in _WRAPPER_KEYS and isinstance(inner, (dict, list)):
            value = inner
        elif isinstance(inner, str) and key in _WRAPPER_KEYS:
            try:
                parsed = json.loads(inner)
            except ValueError:
                return value
            if not isinstance(parsed, (dict, list)):
                return value
            value = parsed
        else:
            return value
    return value

# Defaults per provider — override with LLM_MODEL or "llm_model" in config.
DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-4o",
    "groq": "openai/gpt-oss-120b",   # Groq retired its Llama 3.x chat models
}

# Floor for Anthropic calls: room for thinking plus the JSON answer. Kept at
# 16k so non-streaming requests stay well inside the SDK's HTTP timeout.
ANTHROPIC_MIN_MAX_TOKENS = 16000

# Smaller model to fall back to if the account cannot use the default one.
GROQ_FALLBACK_MODEL = "openai/gpt-oss-20b"

# Tool Claude calls to return structured output. It is offered with
# tool_choice "auto" plus an instruction to call it: newer models (Claude
# Sonnet 5.5, Opus 5.5, Fable 5.1/5.2) reject a forced tool_choice
# ("tool"/"any") with a 400.
_RESULT_TOOL_NAME = "submit_result"
_RESULT_TOOL = {
    "name": _RESULT_TOOL_NAME,
    "description": (
        "Submit your complete answer. The input must be a JSON object that "
        "follows exactly the response format described in the system prompt."
    ),
    "input_schema": {"type": "object", "additionalProperties": True},
}


def _rejects_sampling(model: str) -> bool:
    """True for Claude models (generation 5 and later) that 400 on temperature."""
    m = re.search(r"claude-(?:opus|sonnet|haiku|fable|mythos)-(\d+)", model.lower())
    return bool(m) and int(m.group(1)) >= 5


def _in_plain_words(error: Exception, provider: str, model: str) -> Optional[str]:
    """What the user can do about it, or None when the provider's own message is all there is."""
    status, text = getattr(error, "status_code", None), str(error).lower()
    if status == 401 or "invalid x-api-key" in text:
        return f"Your {provider} key was refused. Run `pulse init` and enter a working one."
    if "credit balance" in text:
        return f"Your {provider} account has no credit left. Add some, then try again."
    if status == 404:
        return f"{provider} does not offer the model '{model}' to your key. Set another \"llm_model\" in .pulse/config.json."
    if type(error).__name__ == "APIConnectionError":
        return f"{provider} can't be reached. Check your internet connection."
    return None


class LLMResponse:
    """Parsed response from an LLM call."""

    def __init__(
        self,
        content: str,
        parsed_json: Optional[dict | list],
        token_usage: TokenUsage,
        model: str,
        duration_seconds: float,
        truncated: bool = False,
        cached: bool = False,
    ):
        self.content = content
        self.parsed_json = parsed_json
        self.token_usage = token_usage
        self.model = model
        self.duration_seconds = duration_seconds
        # True when the model stopped because it hit max_tokens
        self.truncated = truncated
        # True when served from the on-disk cache (no API call made)
        self.cached = cached


class LLMClient:
    """
    Provider-agnostic LLM client.

    Reads LLM_PROVIDER, LLM_API_KEY and (optionally) LLM_MODEL from config.
    Supports 'anthropic', 'openai' and 'groq'.
    """

    def __init__(self):
        self._anthropic_client = None
        self._openai_client = None
        self._groq_client = None

    def _get_anthropic_client(self):
        """Lazy-init Anthropic client."""
        if self._anthropic_client is None:
            try:
                import anthropic
                self._anthropic_client = anthropic.AsyncAnthropic(
                    api_key=settings.llm_api_key
                )
            except ImportError:
                raise RuntimeError(
                    "Anthropic SDK not installed. Run: pip install anthropic"
                )
        return self._anthropic_client

    def _get_openai_client(self):
        """Lazy-init OpenAI client."""
        if self._openai_client is None:
            try:
                import openai
                self._openai_client = openai.AsyncOpenAI(
                    api_key=settings.llm_api_key
                )
            except ImportError:
                raise RuntimeError(
                    "OpenAI SDK not installed. Run: pip install openai"
                )
        return self._openai_client

    def _get_groq_client(self):
        """Lazy-init Groq client (uses OpenAI SDK under the hood)."""
        if self._groq_client is None:
            try:
                import openai
                self._groq_client = openai.AsyncOpenAI(
                    api_key=settings.llm_api_key,
                    base_url="https://api.groq.com/openai/v1"
                )
            except ImportError:
                raise RuntimeError(
                    "OpenAI SDK not installed. Run: pip install openai"
                )
        return self._groq_client

    def resolve_model(self, provider: str, model: Optional[str]) -> str:
        """Per-call override → configured LLM_MODEL → provider default."""
        return model or settings.llm_model or DEFAULT_MODELS.get(provider, "")

    async def call(
        self,
        system_prompt: str,
        user_message: str,
        model: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        result_schema: Optional[dict] = None,
    ) -> LLMResponse:
        """
        Send a prompt to the configured LLM and get a structured response.

        Args:
            system_prompt: The system/role prompt (e.g., "You are a security expert...")
            user_message: The user message (e.g., the diff to review)
            model: Override the configured model (optional)
            temperature: 0.0 for deterministic, higher for creative
            max_tokens: Maximum output tokens
            result_schema: JSON schema for the answer (Anthropic tool input);
                without it any JSON object is accepted

        Returns:
            LLMResponse with content, parsed JSON, token usage, timing and
            a `truncated` flag
        """
        if not settings.llm_api_key:
            raise RuntimeError(settings.config_problem or (
                "LLM_API_KEY is not configured. "
                "Run `pulse init` or set it in your .env file."
            ))

        provider = settings.llm_provider.lower()
        model = self.resolve_model(provider, model)

        # Never send the user's credentials to a third-party API. Secrets are
        # swapped for placeholders here and restored in the reply, so findings,
        # evidence and patches still contain the real text locally.
        mapping: dict[str, str] = {}
        if get_setting("redact_secrets", True):
            user_message, mapping = redact_secrets(user_message)
            if mapping:
                logger.info(f"Redacted {len(mapping)} secret(s) before sending to {provider}")

        use_cache = llm_cache.cache_enabled()
        key = llm_cache.make_key(
            provider=provider, model=model, temperature=temperature, max_tokens=max_tokens,
            system=system_prompt + (json.dumps(result_schema, sort_keys=True) if result_schema else ""),
            user=user_message,
        ) if use_cache else ""
        hit = llm_cache.get(key) if use_cache else None

        if hit is not None:
            logger.info(f"LLM cache hit ({provider}/{model}) — no API call")
            response = LLMResponse(
                content=hit.get("content", ""),
                parsed_json=hit.get("parsed_json"),
                token_usage=TokenUsage(model=model),  # nothing spent this time
                model=hit.get("model", model),
                duration_seconds=0.0,
                cached=True,
            )
        else:
            response = await self._call_with_retries(
                provider, system_prompt, user_message, model, temperature, max_tokens,
                result_schema=result_schema,
            )
            # Only cache usable replies; still redacted at this point, so no secrets on disk
            if use_cache and response.parsed_json is not None and not response.truncated:
                llm_cache.put(key, {
                    "content": response.content,
                    "parsed_json": response.parsed_json,
                    "model": response.model,
                    "created": time.time(),
                })
        if mapping:
            response.content = restore_secrets(response.content, mapping)
            response.parsed_json = restore_secrets(response.parsed_json, mapping)
        return response

    async def _call_with_retries(
        self,
        provider: str,
        system_prompt: str,
        user_message: str,
        model: str,
        temperature: float,
        max_tokens: int,
        result_schema: Optional[dict] = None,
    ) -> LLMResponse:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                if provider == "anthropic":
                    return await self._call_anthropic(
                        system_prompt, user_message, model, temperature, max_tokens,
                        result_schema=result_schema,
                    )
                elif provider == "openai":
                    return await self._call_openai(
                        system_prompt, user_message, model, temperature, max_tokens
                    )
                elif provider == "groq":
                    return await self._call_groq(
                        system_prompt, user_message, model, temperature, max_tokens
                    )
                else:
                    raise ValueError(
                        f"Unsupported LLM provider: '{provider}'. "
                        f"Use 'anthropic', 'openai', or 'groq'."
                    )
            except Exception as e:
                error_str = str(e).lower()
                # Daily / monthly quotas don't recover in seconds — retrying
                # only wastes time. Fail fast with a message the user can act on.
                quota_exhausted = any(
                    keyword in error_str
                    for keyword in ["per day", "tokens per day", "(tpd)", "(rpd)", "insufficient_quota", "quota exceeded"]
                )
                if quota_exhausted:
                    logger.error(f"LLM provider quota exhausted: {e}")
                    raise RuntimeError(
                        f"{provider} usage quota exhausted (daily/monthly limit). "
                        "Wait for it to reset or use a key with a higher limit. "
                        f"Provider said: {str(e)[:300]}"
                    ) from e

                is_transient = any(
                    keyword in error_str
                    for keyword in ["rate_limit", "rate limit", "timeout", "overloaded", "529", "503"]
                )

                if is_transient and attempt < MAX_RETRIES:
                    wait_time = 2 ** attempt  # exponential backoff: 2s, 4s
                    logger.warning(
                        f"LLM call failed (attempt {attempt}/{MAX_RETRIES}): {e}. "
                        f"Retrying in {wait_time}s..."
                    )
                    await asyncio.sleep(wait_time)
                else:
                    logger.error(f"LLM call failed after {attempt} attempt(s): {e}")
                    words = _in_plain_words(e, provider, model)
                    if words:
                        raise RuntimeError(words) from e
                    raise

        raise RuntimeError("LLM call failed to execute. Check MAX_RETRIES.")

    async def _call_anthropic(
        self,
        system_prompt: str,
        user_message: str,
        model: str,
        temperature: float,
        max_tokens: int,
        result_schema: Optional[dict] = None,
    ) -> LLMResponse:
        """Call Anthropic's Claude API; the answer comes back as a submit_result tool call."""
        client = self._get_anthropic_client()

        start = time.time()
        logger.info(f"Calling Anthropic ({model})...")

        kwargs: dict[str, Any] = {
            "model": model,
            # current Claude models think before answering, and thinking
            # shares this budget: too small and the answer gets cut off
            "max_tokens": max(max_tokens, ANTHROPIC_MIN_MAX_TOKENS),
            "system": (
                system_prompt + "\n\n"
                f"Always return your answer by calling the `{_RESULT_TOOL_NAME}` tool "
                "exactly once, with the JSON object described above as its input. "
                "Do not answer in plain text."
            ),
            "messages": [{"role": "user", "content": user_message}],
            "tools": [
                {**_RESULT_TOOL, "input_schema": result_schema} if result_schema else _RESULT_TOOL
            ],
            "tool_choice": {"type": "auto"},
        }
        # Claude 5-generation models reject sampling parameters; older ones accept them.
        if not _rejects_sampling(model):
            kwargs["temperature"] = temperature

        try:
            response = cast(Any, await client.messages.create(**kwargs))
        except Exception as e:
            msg = str(e).lower()
            if "temperature" in msg and "temperature" in kwargs:
                logger.warning(f"Model {model} rejected temperature, retrying without it...")
                kwargs.pop("temperature", None)
                response = cast(Any, await client.messages.create(**kwargs))
            else:
                raise

        duration = time.time() - start

        parsed: Optional[dict | list] = None
        text_parts: list[str] = []
        calls: list[dict | list] = []
        for block in response.content:
            block_type = getattr(block, "type", "")
            if block_type == "tool_use" and getattr(block, "name", "") == _RESULT_TOOL_NAME:
                block_input = getattr(block, "input", None)
                if isinstance(block_input, (dict, list)):
                    calls.append(unwrap_reply(block_input))
            elif block_type == "text":
                text_parts.append(getattr(block, "text", ""))

        if calls:
            parsed = merge_tool_calls(calls)
        content = json.dumps(parsed) if parsed is not None else "".join(text_parts)
        if parsed is None:
            # Model answered in text despite the forced tool — try to parse it.
            parsed = unwrap_reply(self._try_parse_json(content))

        truncated = getattr(response, "stop_reason", None) == "max_tokens"

        token_usage = TokenUsage(
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            model=model,
        )

        logger.info(
            f"Anthropic response: {token_usage.input_tokens} in / "
            f"{token_usage.output_tokens} out / {duration:.1f}s"
            + (" / TRUNCATED" if truncated else "")
        )

        return LLMResponse(
            content=content,
            parsed_json=parsed,
            token_usage=token_usage,
            model=model,
            duration_seconds=duration,
            truncated=truncated,
        )

    async def _openai_compatible_call(
        self,
        client: Any,
        provider_label: str,
        system_prompt: str,
        user_message: str,
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, float]:
        start = time.time()
        logger.info(f"Calling {provider_label} ({model})...")
        options: dict[str, Any] = {"temperature": temperature, "max_tokens": max_tokens}
        while True:
            try:
                response = await client.chat.completions.create(
                    model=model,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_message},
                    ],
                    **options,
                )
                return response, time.time() - start
            except Exception as e:  # newer OpenAI models refuse both options
                if "max_tokens" in options and "max_completion_tokens" in str(e):
                    options["max_completion_tokens"] = options.pop("max_tokens")
                elif "temperature" in options and "temperature" in str(e):
                    del options["temperature"]
                else:
                    raise

    def _build_openai_response(
        self, response: Any, provider_label: str, model: str, duration: float
    ) -> LLMResponse:
        choice = response.choices[0]
        content = choice.message.content or ""
        parsed = unwrap_reply(self._try_parse_json(content))
        truncated = getattr(choice, "finish_reason", None) == "length"

        token_usage = TokenUsage(
            input_tokens=response.usage.prompt_tokens if response.usage else 0,
            output_tokens=response.usage.completion_tokens if response.usage else 0,
            model=model,
        )

        logger.info(
            f"{provider_label} response: {token_usage.input_tokens} in / "
            f"{token_usage.output_tokens} out / {duration:.1f}s"
            + (" / TRUNCATED" if truncated else "")
        )

        return LLMResponse(
            content=content,
            parsed_json=parsed,
            token_usage=token_usage,
            model=model,
            duration_seconds=duration,
            truncated=truncated,
        )

    async def _call_openai(
        self,
        system_prompt: str,
        user_message: str,
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        """Call OpenAI's chat completions API in JSON mode."""
        client = self._get_openai_client()
        response, duration = await self._openai_compatible_call(
            client, "OpenAI", system_prompt, user_message, model, temperature, max_tokens
        )
        return self._build_openai_response(response, "OpenAI", model, duration)

    async def _call_groq(
        self,
        system_prompt: str,
        user_message: str,
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        """Call Groq's API (OpenAI-compatible) in JSON mode."""
        client = self._get_groq_client()
        try:
            response, duration = await self._openai_compatible_call(
                client, "Groq", system_prompt, user_message, model, temperature, max_tokens
            )
        except Exception as e:
            if ("model_not_found" in str(e) or "does not exist" in str(e) or "decommissioned" in str(e)) \
                    and model != GROQ_FALLBACK_MODEL:
                logger.warning(
                    f"Groq rejected model '{model}' ({e}). "
                    f"Falling back to '{GROQ_FALLBACK_MODEL}'..."
                )
                model = GROQ_FALLBACK_MODEL
                response, duration = await self._openai_compatible_call(
                    client, "Groq", system_prompt, user_message, model, temperature, max_tokens
                )
            else:
                raise
        return self._build_openai_response(response, "Groq", model, duration)

    def _try_parse_json(self, content: str) -> Optional[dict | list]:
        """
        Attempt to parse JSON from a text LLM response.

        Handles common issues:
          - Response wrapped in ```json ... ``` markdown blocks
          - Prose before/after the JSON object
        """
        text = content.strip()
        if not text:
            return None

        # Strip markdown code fences if present
        if text.startswith("```"):
            lines = [l for l in text.split("\n") if not l.strip().startswith("```")]
            text = "\n".join(lines).strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Fall back to the outermost {...} span (model added prose around it)
        first, last = text.find("{"), text.rfind("}")
        if 0 <= first < last:
            try:
                return json.loads(text[first:last + 1])
            except json.JSONDecodeError:
                pass

        logger.warning(f"Failed to parse LLM response as JSON. Raw: {text[:200]}...")
        return None


# ─── Singleton ───
llm_client = LLMClient()


async def ask_for_code(**question) -> LLMResponse:
    """
    llm_client.call for a fix or a test. Writing one takes longer than a review, so it
    gets three times agent_timeout_seconds. Without a limit, a stuck request held up
    the whole review for half an hour.
    """
    limit = 3 * float(get_setting("agent_timeout_seconds", 120))
    try:
        return await asyncio.wait_for(llm_client.call(**question), limit)
    except asyncio.TimeoutError:
        raise RuntimeError(f"The AI took longer than {limit:.0f} seconds (3 x the setting agent_timeout_seconds).") from None
