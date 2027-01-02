"""The agent's vocabulary as plain data. Provider-neutral: no Gemini or MCP types."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]  # JSON Schema of the arguments
    read_only: bool


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens
        )


@dataclass(frozen=True)
class ModelTurn:
    text: str
    calls: list[ToolCall]
    usage: Usage = Usage()
    # The provider's own message, replayed verbatim on the next request:
    # Gemini rejects a history whose thought signatures were altered.
    raw: Any = None


@dataclass(frozen=True)
class ToolOutcome:
    call: ToolCall
    ok: bool
    content: str  # JSON or an error message, already truncated for the model
    latency_ms: int = 0


@dataclass(frozen=True)
class UserText:
    text: str


@dataclass(frozen=True)
class ToolResults:
    outcomes: list[ToolOutcome]


Message = UserText | ModelTurn | ToolResults

ActionKind = Literal[
    "restart_service",
    "scale_out",
    "disable_auto_scaling",
    "enable_auto_scaling",
    "no_action",
]


@dataclass(frozen=True)
class Proposal:
    action: ActionKind
    service: str
    reason: str
    # When it was made: `opsagent approve` refuses stale proposals (ADR 0005).
    proposed_at: datetime = field(default_factory=lambda: datetime.now(UTC), compare=False)


StopReason = Literal["completed", "step_limit", "llm_unavailable"]


@dataclass
class Investigation:
    alert: str
    report: str = ""
    stop_reason: StopReason = "completed"
    proposals: list[Proposal] = field(default_factory=list)
    steps: list[ToolOutcome] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)  # refused tool calls
    usage: Usage = Usage()
    model_calls: int = 0

    @property
    def report_complete(self) -> bool:
        from opsagent.prompt import REPORT_SECTIONS

        # Each section must be a real "## " heading; case doesn't matter to a reader
        # ("Likely Cause" is as complete as "Likely cause").
        headings = {
            line[3:].strip().casefold()
            for line in self.report.splitlines()
            if line.startswith("## ")
        }
        return all(section.casefold() in headings for section in REPORT_SECTIONS)
