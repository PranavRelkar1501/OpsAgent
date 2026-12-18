"""ToolLLM for the Gemini API (generateContent with function calling), over HTTPS.

Format, from Google's function-calling and thought-signature docs:
- tools go in `tools: [{functionDeclarations: [...]}]`, with `parameters` in a
  subset of OpenAPI schema, so MCP's JSON Schemas are converted (to_gemini_schema);
- the model's turns are replayed exactly as received: Gemini 3+ rejects a
  function-call history whose `thoughtSignature` fields were dropped;
- results go back as `functionResponse` parts in a `user` turn, matched by id.
"""

from collections.abc import Sequence
from typing import Any

import httpx

from opsagent.domain import Message, ModelTurn, ToolCall, ToolResults, ToolSpec, Usage, UserText
from opsagent.ports import LLMUnavailable

_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
_KEEP = {
    "type",
    "description",
    "properties",
    "required",
    "enum",
    "items",
    "minimum",
    "maximum",
    "nullable",
}


def to_gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema (as pydantic/MCP write it) -> Gemini's OpenAPI subset.
    `anyOf: [X, null]` (an Optional) becomes X with nullable; titles, defaults
    and additionalProperties are dropped."""
    variants = schema.get("anyOf")
    if variants:
        non_null = [v for v in variants if v.get("type") != "null"]
        merged = {**{k: v for k, v in schema.items() if k != "anyOf"}, **non_null[0]}
        if len(non_null) < len(variants):
            merged["nullable"] = True
        return to_gemini_schema(merged)
    out: dict[str, Any] = {k: v for k, v in schema.items() if k in _KEEP}
    if "properties" in out:
        out["properties"] = {k: to_gemini_schema(v) for k, v in out["properties"].items()}
    if "items" in out:
        out["items"] = to_gemini_schema(out["items"])
    return out


def _content(message: Message) -> dict[str, Any]:
    if isinstance(message, UserText):
        return {"role": "user", "parts": [{"text": message.text}]}
    if isinstance(message, ToolResults):
        parts: list[dict[str, Any]] = []
        for outcome in message.outcomes:
            response = {"result": outcome.content} if outcome.ok else {"error": outcome.content}
            part: dict[str, Any] = {"name": outcome.call.name, "response": response}
            if outcome.call.id:
                part["id"] = outcome.call.id
            parts.append({"functionResponse": part})
        return {"role": "user", "parts": parts}
    if message.raw is not None:
        raw: dict[str, Any] = message.raw
        return raw  # verbatim: keeps thought signatures intact
    model_parts: list[dict[str, Any]] = [{"text": message.text}] if message.text else []
    model_parts += [{"functionCall": {"name": c.name, "args": c.args}} for c in message.calls]
    return {"role": "model", "parts": model_parts}


class GeminiToolLLM:
    def __init__(self, api_key: str, model: str, client: httpx.AsyncClient | None = None) -> None:
        self._model = model
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0))
        self._headers = {"x-goog-api-key": api_key}  # a header, never the URL

    async def next_turn(
        self, system: str, history: Sequence[Message], tools: Sequence[ToolSpec], allow_tools: bool
    ) -> ModelTurn:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [_content(m) for m in history],
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parameters": to_gemini_schema(t.schema),
                        }
                        for t in tools
                    ]
                }
            ],
            # NONE keeps the declarations (the history refers to them) but forbids new calls.
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO" if allow_tools else "NONE"}},
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
        }
        try:
            response = await self._client.post(
                f"{_BASE}/{self._model}:generateContent", json=body, headers=self._headers
            )
        except httpx.HTTPError as err:
            raise LLMUnavailable(f"Gemini unreachable: {type(err).__name__}") from err
        if response.status_code == 429:
            retry = response.headers.get("retry-after")
            raise LLMUnavailable(
                "Gemini quota reached", int(retry) if retry and retry.isdigit() else 60
            )
        if response.status_code >= 500:
            raise LLMUnavailable(f"Gemini error {response.status_code}")
        if response.status_code >= 400:
            # Our request was wrong (schema, history): surface Google's message.
            raise ValueError(
                f"Gemini rejected the request ({response.status_code}): {response.text[:500]}"
            )
        return self._parse(response.json())

    @staticmethod
    def _parse(data: dict[str, Any]) -> ModelTurn:
        candidates = data.get("candidates") or []
        if not candidates or "content" not in candidates[0]:
            reason = candidates[0].get("finishReason") if candidates else "no candidates"
            raise LLMUnavailable(f"Gemini returned no content ({reason})")
        content: dict[str, Any] = candidates[0]["content"]
        parts = content.get("parts", [])
        text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
        calls = [
            ToolCall(
                id=p["functionCall"].get("id", ""),
                name=p["functionCall"]["name"],
                args=p["functionCall"].get("args") or {},
            )
            for p in parts
            if "functionCall" in p
        ]
        meta = data.get("usageMetadata", {})
        usage = Usage(meta.get("promptTokenCount", 0), meta.get("candidatesTokenCount", 0))
        return ModelTurn(text=text, calls=calls, usage=usage, raw=content)

    async def aclose(self) -> None:
        await self._client.aclose()
