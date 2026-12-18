"""ReportSink on OpsCMS: the report becomes an incident_report submitted for review.

The agent logs in as an *author*, so OpsCMS's own workflow is a guardrail: it
can draft and submit, but only a human editor can publish. Once published,
DocuMind indexes it, and the next investigation can find it as a past incident.
"""

import json
from datetime import UTC, datetime

import httpx

from opsagent.domain import Investigation


def render(investigation: Investigation) -> str:
    lines = [
        investigation.report,
        "",
        "---",
        "",
        "## Proposed actions (awaiting human approval)",
        "",
    ]
    lines += [
        f"- **{p.action}** on `{p.service}`: {p.reason}" for p in investigation.proposals
    ] or ["- none"]
    lines += [
        "",
        "## Investigation trace",
        "",
        f"Stopped: {investigation.stop_reason} · model calls: {investigation.model_calls} · "
        f"tokens in/out: {investigation.usage.input_tokens}/{investigation.usage.output_tokens}",
        "",
        "| # | Tool | Arguments | OK | ms |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {i} | {s.call.name} | `{json.dumps(s.call.args)}` | {'yes' if s.ok else 'no'} | {s.latency_ms} |"
        for i, s in enumerate(investigation.steps, start=1)
    ]
    if investigation.violations:
        lines += ["", f"Refused tool calls: {', '.join(investigation.violations)}"]
    return "\n".join(lines)


class OpsCmsSink:
    def __init__(
        self,
        base_url: str,
        email: str,
        password: str,
        space: str = "opsagent",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=10.0)
        self._base, self._email, self._password, self._space = (
            base_url.rstrip("/"),
            email,
            password,
            space,
        )

    async def file(self, investigation: Investigation, service: str | None) -> str:
        token = await self._client.post(
            "/api/v1/auth/token", data={"username": self._email, "password": self._password}
        )
        token.raise_for_status()
        headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
        slug = f"incident-{datetime.now(UTC):%Y%m%d-%H%M%S}-{service or 'system'}"
        title = f"Incident: {investigation.alert[:120]}"
        base = f"/api/v1/spaces/{self._space}/content"
        created = await self._client.post(
            base,
            headers=headers,
            json={
                "slug": slug,
                "title": title,
                "body": render(investigation),
                "type": "incident_report",
                "tags": ["opsagent", *([service] if service else [])],
            },
        )
        if created.status_code == 404:
            raise RuntimeError(
                f"OpsCMS space '{self._space}' doesn't exist: an admin must create it"
            )
        created.raise_for_status()
        submitted = await self._client.post(
            f"{base}/{slug}/transitions", headers=headers, json={"to": "in_review"}
        )
        submitted.raise_for_status()
        return f"{self._base}{base}/{slug}"

    async def aclose(self) -> None:
        await self._client.aclose()
