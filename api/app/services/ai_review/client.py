"""OpenAI-compatible chat-completions client returning a validated verdict."""
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.services.ai_review.prompt import SYSTEM_PROMPT, render

logger = logging.getLogger(__name__)


class AIReviewUnavailable(Exception):
    """The review could not be obtained now; the caller may retry later."""


class AIProviderDown(AIReviewUnavailable):
    """The provider refuses every call right now (auth, consent, rate limit):
    stop the batch instead of spending the attempt of every queued order."""


class AIVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    score: int = Field(ge=0, le=100)
    decision: Literal["allow", "review", "reject"]
    action: Literal["accept", "confirm_by_call", "stop_desk_only", "hold", "reject"]
    reasons: list[str] = Field(min_length=1, max_length=3)
    confidence: float = Field(ge=0, le=1)


@dataclass
class AIReviewResult:
    verdict: AIVerdict
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _json_objects(text: str):
    """Every balanced top-level {...} in ``text``, in order."""
    start = text.find("{")
    while start >= 0:
        try:
            end = _object_end(text, start)
        except ValueError:
            return
        yield text[start:end + 1]
        start = text.find("{", end + 1)


def _object_end(text: str, start: int) -> int:
    """Index of the brace closing the object at ``start``, ignoring braces inside strings."""
    depth, in_string, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unbalanced JSON object in the answer")


def parse_verdict(text: str) -> AIVerdict:
    """The last valid verdict object in ``text``. Accepts prose, ``` fences and
    a <think> block (reasoning models may draft JSON there first).
    Raises ValueError when there is none."""
    text = _THINK.sub(" ", text)
    error: Exception = ValueError("no JSON object in the answer")
    for candidate in reversed(list(_json_objects(text))):
        try:
            return AIVerdict.model_validate(json.loads(candidate))
        except ValueError as exc:  # json and pydantic errors are ValueErrors
            error = exc
    raise ValueError(str(error)[:120])


class AIReviewClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout_seconds: float,
                 max_output_tokens: int, transport: httpx.BaseTransport | None = None) -> None:
        self.model = model
        self.max_output_tokens = max_output_tokens
        self._use_response_format = True
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
        )

    def review(self, context: dict) -> AIReviewResult:
        started = time.perf_counter()
        response = self._post(render(context))
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AIReviewUnavailable(f"invalid answer ({type(exc).__name__})") from exc
        content = message.get("content") or ""
        if not content.strip():
            # Reasoning models sometimes leave the answer in the reasoning text.
            content = message.get("reasoning_content") or message.get("reasoning") or ""
        if not isinstance(content, str) or not content.strip():
            if choice.get("finish_reason") == "length":
                raise AIReviewUnavailable("truncated (max tokens reached)")
            raise AIReviewUnavailable("empty answer")
        try:
            verdict = parse_verdict(content)
        except (ValueError, TypeError) as exc:
            raise AIReviewUnavailable(f"invalid answer ({type(exc).__name__})") from exc
        usage = body.get("usage") or {}
        return AIReviewResult(
            verdict=verdict,
            model=str(body.get("model") or self.model),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            latency_ms=latency_ms,
        )

    def _post(self, user_message: str) -> httpx.Response:
        response = self._send(user_message)
        if response.status_code == 400 and self._use_response_format and "response_format" in response.text:
            logger.info("AI review provider rejected response_format; retrying without it")
            self._use_response_format = False
            response = self._send(user_message)
        if response.status_code in (401, 403):
            raise AIProviderDown("consent required" if "consent" in response.text else "auth")
        if response.status_code in (402, 429, 503):  # 503: "all providers busy" on shared free tiers
            raise AIProviderDown(f"http {response.status_code}")
        if response.status_code >= 400:
            raise AIReviewUnavailable(f"http {response.status_code}")
        return response

    def _send(self, user_message: str) -> httpx.Response:
        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0,
            "max_tokens": self.max_output_tokens,
        }
        if self._use_response_format:
            payload["response_format"] = {"type": "json_object"}
        try:
            return self._http.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise AIReviewUnavailable("timeout") from exc
        except httpx.HTTPError as exc:
            raise AIReviewUnavailable(f"network ({type(exc).__name__})") from exc


def build_client() -> AIReviewClient | None:
    api_key = getattr(settings, "ai_review_api_key", "")
    if not getattr(settings, "ai_review_enabled", False) or not api_key:
        return None
    return AIReviewClient(
        base_url=getattr(settings, "ai_review_base_url", "https://api.unorouter.com/v1"),
        api_key=api_key,
        model=getattr(settings, "ai_review_model", "qwen3.7-flash:free"),
        timeout_seconds=getattr(settings, "ai_review_timeout_seconds", 45),
        max_output_tokens=getattr(settings, "ai_review_max_output_tokens", 600),
    )
