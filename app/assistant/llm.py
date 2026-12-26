"""O único componente que fala com o provider. Cada chamada vira um span com as GenAI semantic conventions."""

import json
from urllib.parse import urlparse

import httpx
from opentelemetry.trace import SpanKind

from . import config, telemetry
from .telemetry import tracer

_client = httpx.Client(
    base_url=config.PROVIDER_BASE_URL,
    headers={"Authorization": f"Bearer {config.PROVIDER_API_KEY}"},
    timeout=20.0,
)
_SERVER = urlparse(config.PROVIDER_BASE_URL)


def _common(span, operation: str, model: str) -> None:
    span.set_attribute("gen_ai.operation.name", operation)
    span.set_attribute("gen_ai.provider.name", "openai")
    span.set_attribute("gen_ai.request.model", model)
    span.set_attribute("server.address", _SERVER.hostname or "")
    if _SERVER.port:
        span.set_attribute("server.port", _SERVER.port)


def _messages_attribute(messages: list[dict]) -> str:
    return json.dumps([{"role": m["role"], "parts": [{"type": "text", "content": m["content"]}]} for m in messages],
                      ensure_ascii=False)


def chat(messages: list[dict]) -> tuple[str, dict]:
    """Devolve o texto gerado e o objeto usage do provider."""
    with tracer.start_as_current_span(f"chat {config.CHAT_MODEL}", kind=SpanKind.CLIENT) as span:
        _common(span, "chat", config.CHAT_MODEL)
        telemetry.capture(span, "gen_ai.input.messages", _messages_attribute(messages))
        response = _client.post("/chat/completions", json={"model": config.CHAT_MODEL, "messages": messages})
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage", {})
        choice = body["choices"][0]
        text = choice["message"]["content"]
        span.set_attribute("gen_ai.response.model", body.get("model", ""))
        span.set_attribute("gen_ai.response.id", body.get("id", ""))
        span.set_attribute("gen_ai.response.finish_reasons", [choice.get("finish_reason") or ""])
        span.set_attribute("gen_ai.usage.input_tokens", usage.get("prompt_tokens", 0))
        span.set_attribute("gen_ai.usage.output_tokens", usage.get("completion_tokens", 0))
        span.set_attribute("gen_ai.usage.cache_read.input_tokens",
                           (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        telemetry.capture(span, "gen_ai.output.messages",
                          _messages_attribute([{"role": "assistant", "content": text}]))
    return text, usage


def embed(texts: list[str]) -> list[list[float]]:
    with tracer.start_as_current_span(f"embeddings {config.EMBEDDING_MODEL}", kind=SpanKind.CLIENT) as span:
        _common(span, "embeddings", config.EMBEDDING_MODEL)
        response = _client.post("/embeddings", json={"model": config.EMBEDDING_MODEL, "input": texts})
        response.raise_for_status()
        body = response.json()
        span.set_attribute("gen_ai.usage.input_tokens", (body.get("usage") or {}).get("prompt_tokens", 0))
    data = sorted(body["data"], key=lambda item: item["index"])
    return [item["embedding"] for item in data]
