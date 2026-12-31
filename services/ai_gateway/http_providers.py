"""OpenAI, Gemini, Perplexity, and Ollama, through their documented HTTP interfaces."""

from __future__ import annotations

import base64
import copy
import math
import re
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from services.ai_gateway.contracts import AIImage, AIProviderError, AIRequest, AISource, AITask, ModelSpec, RawReply

#: Rules that strict schemas do not accept. The gateway checks them itself after the answer arrives.
_UNSUPPORTED = frozenset(
    "title default minimum maximum exclusiveMinimum exclusiveMaximum multipleOf minLength maxLength pattern format "
    "minItems maxItems uniqueItems examples".split()
)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """A Pydantic model as the strict JSON Schema that structured output needs."""

    def clean(node: Any) -> Any:
        if isinstance(node, list):
            return [clean(v) for v in node]
        if not isinstance(node, dict):
            return node
        out = {
            key: ({name: clean(v) for name, v in value.items()} if key in ("properties", "$defs") else clean(value))
            for key, value in node.items()
            if key not in _UNSUPPORTED
        }
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out

    result: dict[str, Any] = clean(copy.deepcopy(model.model_json_schema()))
    return result


def _base64(image: AIImage) -> str:
    return base64.b64encode(image.data).decode("ascii")


class _HttpProvider:
    id = ""
    title = ""
    paid = True
    key_variable = ""

    def __init__(self, base_url: str, timeout: float, client: httpx.Client | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._owned = client is None
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=False)

    def close(self) -> None:
        if self._owned:
            self._client.close()

    def not_configured_reason(self) -> str:
        return f"Set {self.key_variable} to use {self.title}. Calls are billed to your account there."

    def _post(self, path: str, body: Mapping[str, Any], headers: Mapping[str, str]) -> dict[str, Any]:
        try:
            answer = self._client.post(f"{self._base}{path}", json=body, headers=dict(headers))
        except httpx.TimeoutException as exc:
            raise AIProviderError("timeout", f"{self.title} did not answer in time.") from exc
        except httpx.HTTPError as exc:
            raise AIProviderError("network", f"{self.title} could not be reached.") from exc
        status = answer.status_code
        if status in (401, 403):
            raise AIProviderError("auth", f"{self.title} refused the API key.")
        if status == 429:
            wait = answer.headers.get("retry-after", "")
            raise AIProviderError(
                "rate_limit", f"{self.title}'s rate limit was reached.",
                retry_after=float(wait) if wait.replace(".", "", 1).isdigit() else None,
            )  # fmt: skip
        if status != 200:
            # The body can repeat the question, so only the status is reported.
            raise AIProviderError("server" if status >= 500 else "bad_request", f"{self.title} answered {status}.")
        try:
            data = answer.json()
        except ValueError as exc:
            raise AIProviderError("invalid_answer", f"{self.title} sent an unreadable answer.") from exc
        if not isinstance(data, dict):
            raise AIProviderError("invalid_answer", f"{self.title} sent an unexpected answer.")
        return data


def _count(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and value > 0 else 0


class OpenAIProvider(_HttpProvider):
    """The Responses API: https://developers.openai.com/api/docs/guides/structured-outputs"""

    id = "openai"
    title = "OpenAI"
    key_variable = "APEX_OPENAI_API_KEY"

    def __init__(self, api_key: str | None, timeout: float, client: httpx.Client | None = None) -> None:
        super().__init__("https://api.openai.com/v1", timeout, client)
        self._key = api_key

    def configured(self) -> bool:
        return bool(self._key)

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        parts: list[dict[str, Any]] = [
            {"type": "input_image", "image_url": f"data:{i.media_type};base64,{_base64(i)}"} for i in request.images
        ]
        parts.append({"type": "input_text", "text": request.prompt})
        body: dict[str, Any] = {
            "model": model.id,
            "instructions": request.system,
            "input": [{"role": "user", "content": parts}],
            "max_output_tokens": request.max_output_tokens,
            "reasoning": {"effort": effort},
            # The answer is not kept on OpenAI's side for later calls.
            "store": False,
        }
        if request.schema is not None:
            schema = strict_schema(request.schema)
            body["text"] = {
                "format": {"type": "json_schema", "name": request.schema.__name__, "strict": True, "schema": schema}
            }
        data = self._post("/responses", body, {"Authorization": f"Bearer {self._key}"})
        usage = data.get("usage") or {}
        used_in, used_out = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
        cached = _count((usage.get("input_tokens_details") or {}).get("cached_tokens"))
        texts: list[str] = []
        for item in data.get("output") or []:
            for part in item.get("content") or [] if item.get("type") == "message" else []:
                if part.get("type") == "refusal":
                    raise AIProviderError(
                        "refused", "OpenAI's model declined to answer this.", input_tokens=used_in,
                        output_tokens=used_out,
                    )  # fmt: skip
                if part.get("type") == "output_text":
                    texts.append(str(part.get("text", "")))
        if data.get("status") != "completed" or not "".join(texts).strip():
            kind = "cut_off" if data.get("status") == "incomplete" else "invalid_answer"
            raise AIProviderError(
                kind, "OpenAI's answer is not complete.", input_tokens=used_in, output_tokens=used_out
            )
        return RawReply("".join(texts), str(data.get("model") or model.id), used_in, used_out, cached)


class GeminiProvider(_HttpProvider):
    """The Generate Content API: https://ai.google.dev/gemini-api/docs/generate-content/structured-output"""

    id = "gemini"
    title = "Google Gemini"
    key_variable = "APEX_GEMINI_API_KEY"

    def __init__(self, api_key: str | None, timeout: float, client: httpx.Client | None = None) -> None:
        super().__init__("https://generativelanguage.googleapis.com/v1beta", timeout, client)
        self._key = api_key

    def configured(self) -> bool:
        return bool(self._key)

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        parts: list[dict[str, Any]] = [
            {"inlineData": {"mimeType": i.media_type, "data": _base64(i)}} for i in request.images
        ]
        parts.append({"text": request.prompt})
        settings: dict[str, Any] = {"maxOutputTokens": request.max_output_tokens}
        if request.schema is not None:
            settings["responseMimeType"] = "application/json"
            settings["responseJsonSchema"] = strict_schema(request.schema)
        body = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": settings,
        }
        # The key goes in a header, because addresses end up in logs.
        data = self._post(f"/models/{model.id}:generateContent", body, {"x-goog-api-key": str(self._key)})
        usage = data.get("usageMetadata") or {}
        used_in = _count(usage.get("promptTokenCount"))
        # Thinking is billed as output.
        used_out = _count(usage.get("candidatesTokenCount")) + _count(usage.get("thoughtsTokenCount"))
        choices = data.get("candidates") or []
        reason = str(choices[0].get("finishReason", "")) if choices else "BLOCKED"
        text = "".join(
            str(p.get("text", "")) for p in (choices[0].get("content") or {}).get("parts") or [] if not p.get("thought")
        ) if choices else ""  # fmt: skip
        if reason != "STOP" or not text.strip():
            kind = {"MAX_TOKENS": "cut_off", "STOP": "invalid_answer"}.get(reason, "refused")
            raise AIProviderError(
                kind, f"Gemini gave no usable answer ({reason or 'no reason'}).", input_tokens=used_in,
                output_tokens=used_out,
            )  # fmt: skip
        return RawReply(
            text, str(data.get("modelVersion") or model.id), used_in, used_out,
            _count(usage.get("cachedContentTokenCount")),
        )  # fmt: skip


_INVISIBLE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]+")


def _words(value: Any, limit: int) -> str:
    """Somebody else's text as one plain line, without characters that hide or reorder it."""
    return " ".join(_INVISIBLE.sub(" ", str(value or "")).split())[:limit]


class PerplexityProvider(_HttpProvider):
    """The Agent API: https://docs.perplexity.ai/api-reference/agent-post

    It searches the web and answers from what it found. The pages come from the search result itself and never from the
    answer's text, because a model can write an address that does not exist.
    """

    id = "perplexity"
    title = "Perplexity"
    key_variable = "APEX_PERPLEXITY_API_KEY"

    def __init__(self, api_key: str | None, timeout: float, client: httpx.Client | None = None) -> None:
        super().__init__("https://api.perplexity.ai/v1", timeout, client)
        self._key = api_key

    def configured(self) -> bool:
        return bool(self._key)

    @staticmethod
    def _sources(output: list[Any]) -> tuple[AISource, ...]:
        found: dict[int, AISource] = {}
        for item in output:
            for row in (item.get("results") or []) if item.get("type") == "search_results" else []:
                address = str(row.get("url") or "")
                parts = urlsplit(address)
                number = row.get("id")
                if not isinstance(number, int) or parts.scheme not in ("http", "https") or not parts.hostname:
                    continue
                found.setdefault(
                    number,
                    AISource(
                        number, _words(row.get("title"), 200) or parts.hostname, address[:600],
                        _words(row.get("snippet"), 1_200), _words(row.get("date"), 40) or None,
                    ),
                )  # fmt: skip
        return tuple(found[n] for n in sorted(found))

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        body: dict[str, Any] = {
            "model": model.id,
            "instructions": request.system,
            "input": request.prompt,
            "max_output_tokens": request.max_output_tokens,
            # Hides the answer from later calls. Perplexity's own terms say what it still keeps.
            "store": False,
        }
        if request.task is AITask.RESEARCH:
            search: dict[str, Any] = {"type": "web_search", "max_results": 8}
            if request.recency:
                search["filters"] = {"search_recency_filter": request.recency}
            body["tools"] = [search]
            body["max_steps"] = 4
        if request.schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema.__name__, "schema": strict_schema(request.schema)},
            }
        data = self._post("/agent", body, {"Authorization": f"Bearer {self._key}"})
        usage = data.get("usage") or {}
        used_in, used_out = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
        cached = _count((usage.get("input_tokens_details") or {}).get("cache_read_input_tokens"))
        billed = (usage.get("cost") or {}).get("total_cost")
        output = [item for item in data.get("output") or [] if isinstance(item, dict)]
        text = "".join(
            str(part.get("text", ""))
            for item in output if item.get("type") == "message"
            for part in item.get("content") or [] if part.get("type") == "output_text"
        )  # fmt: skip
        if data.get("status") != "completed" or not text.strip():
            kind = "cut_off" if data.get("status") == "incomplete" else "invalid_answer"
            raise AIProviderError(
                kind, "Perplexity's answer is not complete.", input_tokens=used_in, output_tokens=used_out
            )
        return RawReply(
            text, str(data.get("model") or model.id), used_in, used_out, cached, self._sources(output),
            float(billed) if isinstance(billed, int | float) and math.isfinite(billed) and billed >= 0 else None,
        )  # fmt: skip


class OllamaProvider(_HttpProvider):
    """A model on your own computer: https://docs.ollama.com/api/chat"""

    id = "ollama"
    title = "Ollama (local models)"
    paid = False

    def __init__(self, base_url: str, timeout: float, *, enabled: bool, client: httpx.Client | None = None) -> None:
        super().__init__(base_url, timeout, client)
        self._enabled = enabled
        self._patience = timeout
        self._one_at_a_time = threading.Lock()  # Two answers at once need twice the memory, and both are slow.

    def configured(self) -> bool:
        return self._enabled

    def not_configured_reason(self) -> str:
        return "Install Ollama and set APEX_AI_PRIMARY_PROVIDER=ollama to use a model on this computer."

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        message: dict[str, Any] = {"role": "user", "content": request.prompt}
        if request.images:
            message["images"] = [_base64(i) for i in request.images]
        body: dict[str, Any] = {
            "model": model.id,
            "messages": [{"role": "system", "content": request.system}, message],
            "stream": False,
            # Ollama's own default window is short, and it drops the start of a longer question without saying so.
            "options": {"num_ctx": 16_384, "num_predict": min(request.max_output_tokens, 4_096), "temperature": 0},
        }
        if request.schema is not None:
            body["format"] = request.schema.model_json_schema()
        if not self._one_at_a_time.acquire(timeout=self._patience):
            raise AIProviderError("timeout", "The local model is still busy with another question.")
        try:
            data = self._post("/api/chat", body, {})
        finally:
            self._one_at_a_time.release()
        used_in, used_out = _count(data.get("prompt_eval_count")), _count(data.get("eval_count"))
        text = str((data.get("message") or {}).get("content", ""))
        if data.get("done_reason") == "length":
            raise AIProviderError("cut_off", "The local model's answer was cut off.")
        if not text.strip():
            raise AIProviderError("invalid_answer", "The local model sent no text.")
        return RawReply(text, model.id, used_in, used_out)
