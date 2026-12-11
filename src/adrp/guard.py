"""Guard an agent's actions with ratified ADRP Intent, and record what happened.

Wrap every consequential tool call:

    guard = Guard(endpoint="https://host/mcp", api_key=key, recorder=Recorder(ledger="guard.jsonl"))
    guard.run("Disable MFA", "customer platform", disable_mfa, user, approve=ask_owner)

Before the call the guard asks ADRP. NEVER blocks. ALWAYS_ASK, and UNRESOLVED by default,
run only with an approval. PROCEED runs. If ADRP cannot be reached the call does not run:
the guard fails closed. Each step becomes an `adrp-guard-event/v1` event (check, approval,
action), so `adrp reconcile` can compare the agent's own record with the target system's
audit log.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .telemetry import Recorder, digest, new_span_id, new_trace_id, now_iso

BOUNDARY = {"NEVER": "never", "ALWAYS_ASK": "always_ask", "PROCEED": "proceed"}


class GuardError(Exception):
    """Base class: the guarded action did not run."""

    def __init__(self, message: str, answer: "Answer | None" = None) -> None:
        super().__init__(message)
        self.answer = answer


class Blocked(GuardError):
    """ADRP answered NEVER."""


class ApprovalRequired(GuardError):
    """ADRP answered ALWAYS_ASK or UNRESOLVED and no approval was given."""


class GuardUnavailable(GuardError):
    """ADRP could not answer; the guard fails closed."""


@dataclass
class Approval:
    approved: bool
    approved_by: str
    reference: str | None = None


@dataclass
class Answer:
    answer_id: str
    outcome: str
    action: str
    scope: str
    decisions: list[str]
    records: list[str]
    result_sha256: str
    raw: dict[str, Any] = field(repr=False)
    trace_id: str = ""
    span_id: str = ""

    @property
    def requires_approval(self) -> bool:
        return self.outcome in {"ALWAYS_ASK", "UNRESOLVED"}


def cited(raw: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The decisions and record versions behind the outcome."""
    boundary = BOUNDARY.get(raw.get("outcome", ""))
    matches = (raw.get("matches") or {}).get(boundary, []) if boundary else []
    decisions = sorted({item["decision_id"] for item in matches})
    records = sorted(
        {
            f"{item['record_id']}@{item['record_fingerprint']}" if item.get("record_fingerprint") else item["record_id"]
            for item in matches
        }
    )
    return decisions, records


class Guard:
    def __init__(
        self,
        *,
        decisions: list[str] | None = None,
        endpoint: str | None = None,
        api_key: str | None = None,
        token: str | None = None,
        recorder: Recorder | None = None,
        agent: str | None = None,
        actor: str | None = None,
        unresolved_needs_approval: bool = True,
        timeout: float = 15.0,
    ) -> None:
        if bool(decisions) == bool(endpoint):
            raise ValueError("give either decisions (local records) or endpoint (adrp serve URL)")
        self.decisions = decisions
        self.endpoint = endpoint
        self.api_key = api_key
        self.token = token
        self.recorder = recorder or Recorder()
        self.agent = agent
        self.actor = actor
        self.unresolved_needs_approval = unresolved_needs_approval
        self.timeout = timeout

    # -- asking ADRP -------------------------------------------------------------------
    def _ask_local(self, action: str, scope: str) -> dict[str, Any]:
        from .cli import assessment_time, evaluate_autonomy

        return evaluate_autonomy(self.decisions or [], scope, action, assessment_time(None))

    def _ask_remote(self, action: str, scope: str) -> dict[str, Any]:
        assert self.endpoint
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        arguments = {"scope": scope, "action": action}
        mcp = self.endpoint.rstrip("/").endswith("/mcp")
        body = (
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "adrp_autonomy", "arguments": arguments}}
            if mcp
            else {"operation": "autonomy", **arguments}
        )
        request = urllib.request.Request(self.endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"ADRP returned HTTP {exc.code}") from exc
        if not mcp:
            return payload
        if "error" in payload:
            raise RuntimeError(f"ADRP MCP error: {payload['error'].get('message')}")
        result = payload["result"]
        content = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        if result.get("isError"):
            raise RuntimeError(f"ADRP could not answer: {content.get('error') or content.get('resolution_errors')}")
        return content

    def _event(self, answer: Answer | None, **values: Any) -> dict[str, Any]:
        event = {
            "agent": self.agent,
            "actor": values.pop("actor", None) or self.actor,
            **values,
        }
        if answer:
            event.update(
                answer_id=answer.answer_id,
                outcome=answer.outcome,
                action=answer.action,
                scope=answer.scope,
                decisions=answer.decisions,
                records=answer.records,
                result_sha256=answer.result_sha256,
                trace_id=answer.trace_id,
            )
        return self.recorder.emit({key: value for key, value in event.items() if value is not None})

    def check(
        self,
        action: str,
        scope: str,
        *,
        target: str | None = None,
        conversation_id: str | None = None,
        actor: str | None = None,
    ) -> Answer:
        started = time.monotonic()
        trace_id = new_trace_id()
        span_id = new_span_id()
        try:
            raw = self._ask_local(action, scope) if self.decisions else self._ask_remote(action, scope)
            if raw.get("outcome") not in {"NEVER", "ALWAYS_ASK", "PROCEED", "UNRESOLVED"}:
                raise RuntimeError(f"unexpected ADRP answer: {raw.get('outcome')!r}")
        except Exception as exc:
            self.recorder.emit(
                {
                    key: value
                    for key, value in {
                        "event": "check",
                        "status": "error",
                        "agent": self.agent,
                        "actor": actor or self.actor,
                        "action": action,
                        "scope": scope,
                        "target": target,
                        "conversation_id": conversation_id,
                        "error": str(exc)[:500],
                        "duration_ms": round((time.monotonic() - started) * 1000, 1),
                        "trace_id": trace_id,
                        "span_id": span_id,
                    }.items()
                    if value is not None
                }
            )
            raise GuardUnavailable(f"ADRP could not answer for {action!r} in {scope!r}: {exc}") from exc
        decisions, records = cited(raw)
        answer = Answer(
            answer_id=raw.get("answer_id") or str(uuid.uuid4()),
            outcome=raw["outcome"],
            action=action,
            scope=scope,
            decisions=decisions,
            records=records,
            result_sha256=digest(raw),
            raw=raw,
            trace_id=trace_id,
            span_id=span_id,
        )
        self._event(
            answer,
            event="check",
            status="answered",
            target=target,
            conversation_id=conversation_id,
            actor=actor,
            span_id=span_id,
            duration_ms=round((time.monotonic() - started) * 1000, 1),
        )
        return answer

    # -- guarding an action --------------------------------------------------------------
    def run(
        self,
        action: str,
        scope: str,
        fn: Callable[..., Any],
        *args: Any,
        approve: Callable[[Answer], Approval | None] | None = None,
        target: str | None = None,
        conversation_id: str | None = None,
        actor: str | None = None,
        **kwargs: Any,
    ) -> Any:
        answer = self.check(action, scope, target=target, conversation_id=conversation_id, actor=actor)
        common = {
            "target": target,
            "conversation_id": conversation_id,
            "actor": actor,
            "parent_span_id": answer.span_id,
            "action_tool": getattr(fn, "__name__", None),
        }
        if answer.outcome == "NEVER":
            self._event(answer, event="action", status="blocked", **common)
            raise Blocked(f"NEVER: {action!r} in {scope!r} ({', '.join(answer.decisions)})", answer)

        if answer.outcome == "ALWAYS_ASK" or (answer.outcome == "UNRESOLVED" and self.unresolved_needs_approval):
            approval = approve(answer) if approve else None
            if approval is None:
                self._event(answer, event="action", status="awaiting_approval", **common)
                raise ApprovalRequired(f"{answer.outcome}: {action!r} needs approval", answer)
            self._event(
                answer,
                event="approval",
                status="approved" if approval.approved else "declined",
                approval={"approved_by": approval.approved_by, "reference": approval.reference},
                **common,
            )
            if not approval.approved:
                self._event(answer, event="action", status="declined", **common)
                raise ApprovalRequired(f"{answer.outcome}: {action!r} was declined by {approval.approved_by}", answer)

        started = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            self._event(
                answer,
                event="action",
                status="failed",
                error=f"{type(exc).__name__}: {exc}"[:500],
                duration_ms=round((time.monotonic() - started) * 1000, 1),
                **common,
            )
            raise
        self._event(
            answer,
            event="action",
            status="executed",
            action_result_sha256=digest(repr(result)),
            duration_ms=round((time.monotonic() - started) * 1000, 1),
            **common,
        )
        return result

    def tool(self, action: str, scope: str, **options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator form of `run` for tool functions."""

        def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
            def guarded(*args: Any, **kwargs: Any) -> Any:
                return self.run(action, scope, fn, *args, **options, **kwargs)

            guarded.__name__ = getattr(fn, "__name__", "guarded")
            guarded.__doc__ = fn.__doc__
            return guarded

        return decorate


def report_event(
    recorder: Recorder,
    *,
    answer_id: str,
    status: str,
    detail: str | None = None,
    agent: str | None = None,
    actor: str | None = None,
    action: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """An action outcome reported by an agent that has no guard, such as a declarative agent."""
    event = {
        "event": "action",
        "status": status,
        "answer_id": answer_id,
        "self_reported": True,
        "detail": detail,
        "agent": agent,
        "actor": actor,
        "action": action,
        "target": target,
        "time": now_iso(),
    }
    return recorder.emit({key: value for key, value in event.items() if value is not None})
