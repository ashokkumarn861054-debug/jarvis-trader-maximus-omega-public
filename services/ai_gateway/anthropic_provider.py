"""Claude, through Anthropic's own SDK."""

from __future__ import annotations

import base64
from typing import Any

from core.lazy import load
from services.ai_gateway.contracts import AIProviderError, AIRequest, ModelSpec, RawReply

#: When a safety check declines a request, Anthropic can answer with another of its models in the same call.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_WITHOUT_FALLBACK = ("claude-haiku",)


class AnthropicProvider:
    id = "anthropic"
    title = "Anthropic (Claude)"
    paid = True

    def __init__(self, api_key: str | None, timeout: float, *, http_client: Any = None) -> None:
        self._client: Any = None
        if api_key:  # Without a key, the SDK is never loaded.
            self._client = load("anthropic").Anthropic(
                api_key=api_key, timeout=timeout, max_retries=1, http_client=http_client
            )

    def configured(self) -> bool:
        return self._client is not None

    def not_configured_reason(self) -> str:
        return "Set APEX_ANTHROPIC_API_KEY to use Claude. Calls are billed to your Anthropic account."

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        if self._client is None:
            raise AIProviderError("auth", self.not_configured_reason())
        anthropic = load("anthropic")
        content: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.standard_b64encode(image.data).decode("ascii"),
                },
            }
            for image in request.images
        ]
        content.append({"type": "text", "text": request.prompt})
        output: dict[str, Any] = {"effort": effort}
        if request.schema is not None:
            output["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(request.schema)}
        parameters: dict[str, Any] = {
            "model": model.id,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": content}],
            "output_config": output,
        }
        try:
            if model.id.startswith(_WITHOUT_FALLBACK):
                answer: Any = self._client.messages.create(**parameters)
            else:
                answer = self._client.beta.messages.create(**parameters, betas=[_FALLBACK_BETA], fallbacks="default")
        except anthropic.AuthenticationError as exc:
            raise AIProviderError("auth", "Anthropic refused the API key.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise AIProviderError("auth", "The Anthropic key may not use this model.") from exc
        except anthropic.NotFoundError as exc:
            raise AIProviderError("bad_request", f"Anthropic does not offer the model '{model.id}'.") from exc
        except anthropic.RateLimitError as exc:
            raise AIProviderError("rate_limit", "Anthropic's rate limit was reached.") from exc
        except anthropic.APITimeoutError as exc:
            raise AIProviderError("timeout", "Anthropic did not answer in time.") from exc
        except anthropic.APIConnectionError as exc:
            raise AIProviderError("network", "Anthropic could not be reached.") from exc
        except anthropic.APIStatusError as exc:
            kind = "server" if exc.status_code >= 500 else "bad_request"
            raise AIProviderError(kind, f"Anthropic answered with status {exc.status_code}.") from exc
        usage = answer.usage
        cached = int(usage.cache_read_input_tokens or 0)
        used_in = int(usage.input_tokens or 0) + cached + int(usage.cache_creation_input_tokens or 0)
        used_out = int(usage.output_tokens or 0)
        problems = {
            "refusal": ("refused", "Claude declined to answer this."),
            "max_tokens": ("cut_off", "Claude's answer was cut off at the length limit."),
            "model_context_window_exceeded": ("cut_off", "The question is too long for this model."),
            "schema_enforcement_failed": ("invalid_answer", "Claude's answer did not have the required form."),
        }
        if answer.stop_reason in problems:
            kind, message = problems[answer.stop_reason]
            raise AIProviderError(kind, message, input_tokens=used_in, output_tokens=used_out)
        texts = [block.text for block in answer.content if block.type == "text"]
        if not texts:
            raise AIProviderError(
                "invalid_answer", "Claude sent no text.", input_tokens=used_in, output_tokens=used_out
            )
        # With a schema, the last text block holds the JSON.
        text = texts[-1] if request.schema is not None else "\n".join(texts)
        return RawReply(text, str(answer.model), used_in, used_out, cached)
