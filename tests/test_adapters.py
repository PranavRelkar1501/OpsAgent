"""Gemini and OpsCMS adapters against mocked HTTP: the exact requests we send."""

import json
from typing import Any

import httpx
import pytest

from opsagent.adapters.cms_sink import OpsCmsSink, render
from opsagent.adapters.gemini_tools import GeminiToolLLM, to_gemini_schema
from opsagent.domain import (
    Investigation,
    ModelTurn,
    Proposal,
    ToolCall,
    ToolOutcome,
    ToolResults,
    ToolSpec,
    UserText,
)
from opsagent.ports import LLMUnavailable


def test_schema_conversion_handles_optionals_and_drops_unsupported_keys() -> None:
    schema = {
        "type": "object",
        "title": "args",
        "additionalProperties": False,
        "properties": {
            "service": {
                "anyOf": [{"enum": ["a", "b"], "type": "string"}, {"type": "null"}],
                "default": None,
            },
            "window": {
                "type": "integer",
                "minimum": 1,
                "maximum": 60,
                "title": "Window",
                "default": 15,
            },
        },
        "required": [],
    }
    assert to_gemini_schema(schema) == {
        "type": "object",
        "properties": {
            "service": {"enum": ["a", "b"], "type": "string", "nullable": True},
            "window": {"type": "integer", "minimum": 1, "maximum": 60},
        },
        "required": [],
    }


GEMINI_REPLY: dict[str, Any] = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {
                        "functionCall": {
                            "id": "fc1",
                            "name": "service_health",
                            "args": {"service": "order-api"},
                        },
                        "thoughtSignature": "SIG-A",
                    }
                ],
            }
        }
    ],
    "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 12},
}


async def test_gemini_round_trip_keeps_thought_signatures_and_ids() -> None:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        assert request.headers["x-goog-api-key"] == "k"
        assert "k" not in request.url.params.values()
        return httpx.Response(200, json=GEMINI_REPLY)

    llm = GeminiToolLLM("k", "m", httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    spec = ToolSpec("service_health", "d", {"type": "object", "properties": {}}, True)
    first = await llm.next_turn("sys", [UserText("alert")], [spec], allow_tools=True)

    assert first.calls == [ToolCall("fc1", "service_health", {"service": "order-api"})]
    assert (first.usage.input_tokens, first.usage.output_tokens) == (500, 12)
    assert sent[0]["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"
    assert sent[0]["tools"][0]["functionDeclarations"][0]["name"] == "service_health"

    result = ToolResults([ToolOutcome(first.calls[0], True, '{"cpu": 91}')])
    await llm.next_turn("sys", [UserText("alert"), first, result], [spec], allow_tools=False)
    model_turn, response_turn = sent[1]["contents"][1], sent[1]["contents"][2]
    assert model_turn["parts"][0]["thoughtSignature"] == "SIG-A"  # replayed verbatim
    assert response_turn == {
        "role": "user",
        "parts": [
            {
                "functionResponse": {
                    "name": "service_health",
                    "response": {"result": '{"cpu": 91}'},
                    "id": "fc1",
                }
            }
        ],
    }
    assert sent[1]["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429, headers={"retry-after": "7"}), LLMUnavailable),
        (httpx.Response(503), LLMUnavailable),
        (httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}), LLMUnavailable),
        (httpx.Response(400, text="bad schema"), ValueError),
    ],
)
async def test_gemini_failures(response: httpx.Response, error: type[Exception]) -> None:
    llm = GeminiToolLLM(
        "k",
        "m",
        httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)),
        sleep=_no_sleep,
    )
    with pytest.raises(error):
        await llm.next_turn("s", [UserText("x")], [], allow_tools=True)


async def _no_sleep(_: float) -> None:
    return None


_OK = {"candidates": [{"content": {"role": "model", "parts": [{"text": "done"}]}}]}


def _flaky(*failures: httpx.Response | Exception) -> tuple[GeminiToolLLM, list[float]]:
    """A Gemini that fails with ``failures`` in order, then answers."""
    queue = list(failures)
    waits: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if queue:
            failure = queue.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        return httpx.Response(200, json=_OK)

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return GeminiToolLLM("k", "m", client, sleep=sleep), waits


async def test_transient_failures_are_retried() -> None:
    # The live eval's first false-alarm run died on one 60 s read timeout.
    llm, waits = _flaky(httpx.ReadTimeout("slow"), httpx.Response(503))
    result = await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert result.text == "done"
    assert len(waits) == 2
    assert waits[0] < waits[1]  # backoff


async def test_retries_are_bounded() -> None:
    llm, waits = _flaky(*[httpx.Response(503)] * 5)
    with pytest.raises(LLMUnavailable):
        await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert len(waits) == 2  # three attempts in all


async def test_rate_limit_honours_retry_after_but_not_a_long_one() -> None:
    llm, waits = _flaky(httpx.Response(429, headers={"retry-after": "7"}))
    await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert waits == [7.0]

    # An hour's wait means the daily quota is gone: fail now, don't hang.
    llm, waits = _flaky(httpx.Response(429, headers={"retry-after": "3600"}))
    with pytest.raises(LLMUnavailable, match="quota"):
        await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert waits == []


async def test_daily_quota_in_the_body_fails_fast() -> None:
    # What Google really sends for the free tier's daily limit: no header,
    # the delay in the body. Retrying it only burns time.
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "68896s"}
            ],
        }
    }
    llm, waits = _flaky(httpx.Response(429, json=body))
    with pytest.raises(LLMUnavailable) as err:
        await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert err.value.retry_after == 68896
    assert waits == []

    llm, waits = _flaky(
        httpx.Response(
            429, json={**body, "error": {**body["error"], "details": [{"retryDelay": "12s"}]}}
        )
    )
    await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert waits == [12.0]  # a short one is honoured


async def test_our_own_mistakes_are_not_retried() -> None:
    llm, waits = _flaky(httpx.Response(400, text="bad schema"))
    with pytest.raises(ValueError, match="bad schema"):
        await llm.next_turn("s", [UserText("x")], [], allow_tools=True)
    assert waits == []


async def test_only_forces_a_call_to_the_named_tool() -> None:
    sent: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=_OK)

    llm = GeminiToolLLM("k", "m", httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    await llm.next_turn("s", [UserText("x")], [], allow_tools=True, only=["propose_action"])
    assert sent[0]["toolConfig"] == {
        "functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["propose_action"]}
    }


def _investigation() -> Investigation:
    run = Investigation(alert="auth-service memory alert", report="## Summary\nLeak.")
    run.proposals.append(Proposal("restart_service", "auth-service", "RAM climbing"))
    run.steps.append(
        ToolOutcome(ToolCall("1", "service_health", {"service": "auth-service"}), True, "{}", 12)
    )
    run.violations.append("delete_service")
    return run


def test_report_rendering_includes_proposals_and_trace() -> None:
    text = render(_investigation())
    assert "**restart_service** on `auth-service`" in text
    assert '| 1 | service_health | `{"service": "auth-service"}` | yes | 12 |' in text
    assert "Refused tool calls: delete_service" in text


async def test_cms_sink_submits_for_review_as_author() -> None:
    requests: list[tuple[str, str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = (
            json.loads(request.content)
            if request.headers.get("content-type") == "application/json"
            else None
        )
        requests.append((request.method, request.url.path, body))
        if request.url.path == "/api/v1/auth/token":
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(201 if request.url.path.endswith("/content") else 200, json={})

    client = httpx.AsyncClient(base_url="http://cms", transport=httpx.MockTransport(handle))
    url = await OpsCmsSink("http://cms", "agent@x.io", "pw", client=client).file(
        _investigation(), "auth-service"
    )

    _, create_path, created = requests[1]
    assert create_path == "/api/v1/spaces/opsagent/content"
    assert created["type"] == "incident_report"
    assert created["tags"] == ["opsagent", "auth-service"]
    assert created["slug"].startswith("incident-")
    assert created["slug"].endswith("-auth-service")
    assert requests[2][2] == {"to": "in_review"}  # submitted, never published
    assert url.startswith("http://cms/api/v1/spaces/opsagent/content/incident-")


def test_model_turn_without_raw_is_rebuilt() -> None:
    from opsagent.adapters.gemini_tools import _content

    rebuilt = _content(ModelTurn("thinking", [ToolCall("", "forecast", {"service": "order-api"})]))
    assert rebuilt["role"] == "model"
    assert rebuilt["parts"][1] == {
        "functionCall": {"name": "forecast", "args": {"service": "order-api"}}
    }
