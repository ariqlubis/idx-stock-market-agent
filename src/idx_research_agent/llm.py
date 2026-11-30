from typing import Any

import httpx

from idx_research_agent.config import Settings

# The reply was cut off ("error" is OpenRouter's value for a provider that failed midway).
INCOMPLETE = ("length", "content_filter", "error")


class LLMError(Exception):
    """The language model could not be called or did not finish."""


def chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    settings: Settings,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Send one chat-completions request and return the assistant message: complete, and with
    either well-formed tool calls or text."""
    if settings.llm_api_key is None:
        raise LLMError("No LLM API key. Set IDX_AGENT_LLM_API_KEY in your environment or .env.")
    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.llm_api_key.get_secret_value()}"}
    body = {
        "model": settings.llm_model,
        "messages": messages,
        "tools": tools,
        "temperature": 0,  # research answers should be repeatable, not creative
    }
    if client is None:
        response = httpx.post(url, json=body, headers=headers, timeout=120)
    else:
        response = client.post(url, json=body, headers=headers)
    response.raise_for_status()
    try:
        choice = response.json()["choices"][0]
        finish_reason = choice.get("finish_reason")
        message: dict[str, Any] = choice["message"]
        text = (message.get("content") or "").strip()
        tool_calls = [
            (call["id"], call["function"]["name"], call["function"]["arguments"])
            for call in message.get("tool_calls") or []
        ]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise LLMError("The LLM API returned an unexpected response.") from error
    if finish_reason in INCOMPLETE:
        raise LLMError(f"The model's answer is incomplete (finish_reason: {finish_reason}).")
    if not text and not tool_calls:
        raise LLMError("The model returned an empty answer.")
    return message
