"""Scripted stand-ins: the model says exactly what each test needs."""

from collections.abc import Sequence
from typing import Any

from opsagent.domain import Message, ModelTurn, ToolCall, ToolSpec, Usage
from opsagent.ports import LLMUnavailable

REPORT = """## Summary
auth-service RAM is climbing steadily.
## Evidence
RAM rose from 48% to 86% [service_health].
## Likely cause
A memory leak.
## Recommended actions
Restart auth-service.
## Confidence
High: steady climb with flat traffic."""


def call(name: str, **args: Any) -> ToolCall:
    return ToolCall(id=f"id-{name}", name=name, args=args)


class ScriptedLLM:
    """Plays back turns in order; records what it was given each time."""

    def __init__(self, turns: list[ModelTurn | LLMUnavailable]) -> None:
        self.turns = list(turns)
        self.seen: list[tuple[list[Message], list[str], bool]] = []
        self.only: list[list[str] | None] = []  # forced tool choice per turn

    async def next_turn(
        self,
        system: str,
        history: Sequence[Message],
        tools: Sequence[ToolSpec],
        allow_tools: bool,
        only: Sequence[str] | None = None,
    ) -> ModelTurn:
        self.seen.append((list(history), [t.name for t in tools], allow_tools))
        self.only.append(list(only) if only else None)
        turn = self.turns.pop(0)
        if isinstance(turn, LLMUnavailable):
            raise turn
        return turn


def turn(*calls: ToolCall, text: str = "") -> ModelTurn:
    return ModelTurn(text=text, calls=list(calls), usage=Usage(100, 20))


def no_action() -> ModelTurn:
    """The answer to the forced "record your recommendation" turn."""
    return turn(call("propose_action", action="no_action", service="order-api", reason="ok"))


class FakeToolBox:
    def __init__(self, extra: list[ToolSpec] | None = None, delay: float = 0.0) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.delay = delay
        self.tools = [
            ToolSpec("service_health", "health", {"type": "object"}, read_only=True),
            ToolSpec("scaling_events", "events", {"type": "object"}, read_only=True),
            *(extra or []),
        ]

    async def list_tools(self) -> list[ToolSpec]:
        return self.tools

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        import anyio

        self.calls.append((name, args))
        if self.delay:
            await anyio.sleep(self.delay)
        return True, '{"ram_percentage": {"last": 86.0}}' + " " * 10
