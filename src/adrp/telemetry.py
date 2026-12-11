"""Guard and service telemetry: one event per check, action or report.

Events are plain JSON (`adrp-guard-event/v1`). They can go to a JSONL ledger, to stderr
as one line each (Container Apps and Foundry ship stderr to Log Analytics), and to any
OpenTelemetry collector as OTLP/HTTP JSON spans that follow the GenAI conventions
(`execute_tool`). Telemetry is best effort: a failing sink never changes an answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EVENT_SCHEMA = "adrp-guard-event/v1"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def digest(value: Any) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for part in raw.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            headers[key.strip()] = urllib.parse.unquote(value.strip())
    return headers


class Recorder:
    """Fan events out to the configured sinks. Thread-safe; never raises."""

    def __init__(
        self,
        *,
        ledger: str | Path | None = None,
        stderr: bool = False,
        otlp_endpoint: str | None = None,
        otlp_headers: dict[str, str] | None = None,
        service_name: str = "adrp",
    ) -> None:
        self.ledger = Path(ledger) if ledger else None
        self.stderr = stderr
        self.otlp_endpoint = otlp_endpoint.rstrip("/") if otlp_endpoint else None
        self.otlp_headers = otlp_headers or {}
        self.service_name = service_name
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, *, ledger: str | Path | None = None, stderr: bool | None = None, service_name: str = "adrp") -> "Recorder":
        endpoint = os.environ.get("ADRP_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        headers = parse_headers(os.environ.get("ADRP_OTLP_HEADERS") or os.environ.get("OTEL_EXPORTER_OTLP_HEADERS") or "")
        return cls(
            ledger=ledger or os.environ.get("ADRP_LEDGER") or None,
            stderr=(os.environ.get("ADRP_TELEMETRY_STDERR", "1") != "0") if stderr is None else stderr,
            otlp_endpoint=endpoint,
            otlp_headers=headers,
            service_name=os.environ.get("OTEL_SERVICE_NAME", service_name),
        )

    @property
    def active(self) -> bool:
        return bool(self.ledger or self.stderr or self.otlp_endpoint)

    def emit(self, event: dict[str, Any]) -> dict[str, Any]:
        event.setdefault("schema_version", EVENT_SCHEMA)
        event.setdefault("time", now_iso())
        event.setdefault("trace_id", new_trace_id())
        event.setdefault("span_id", new_span_id())
        line = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with self._lock:
            if self.ledger:
                try:
                    self.ledger.parent.mkdir(parents=True, exist_ok=True)
                    with self.ledger.open("a", encoding="utf-8") as handle:
                        handle.write(line + "\n")
                except OSError as exc:
                    sys.stderr.write(f"adrp telemetry: ledger write failed: {exc}\n")
            if self.stderr:
                sys.stderr.write(f"adrp event: {line}\n")
        if self.otlp_endpoint:
            threading.Thread(target=self._export, args=(event,), daemon=True).start()
        return event

    def _export(self, event: dict[str, Any]) -> None:
        try:
            body = json.dumps(otlp_payload([event], self.service_name)).encode("utf-8")
            request = urllib.request.Request(
                f"{self.otlp_endpoint}/v1/traces",
                data=body,
                method="POST",
                headers={"Content-Type": "application/json", **self.otlp_headers},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                response.read()
        except Exception as exc:  # best effort by design
            sys.stderr.write(f"adrp telemetry: OTLP export failed: {exc}\n")


def _attribute(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return {"key": key, "value": {"stringValue": str(value)}}


def _nanos(timestamp: str) -> int:
    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return int(moment.timestamp() * 1_000_000_000)


def span_attributes(event: dict[str, Any]) -> dict[str, Any]:
    """Map an event onto OpenTelemetry GenAI attributes plus `adrp.*`."""
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": event.get("tool") or "adrp_autonomy",
        "gen_ai.tool.type": "extension",
        "adrp.event": event.get("event"),
        "adrp.status": event.get("status"),
    }
    optional = {
        "gen_ai.tool.call.id": event.get("call_id"),
        "gen_ai.conversation.id": event.get("conversation_id"),
        "gen_ai.agent.id": event.get("agent"),
        "enduser.id": event.get("actor"),
        "adrp.answer_id": event.get("answer_id"),
        "adrp.outcome": event.get("outcome"),
        "adrp.scope": event.get("scope"),
        "adrp.action": event.get("action"),
        "adrp.target": event.get("target"),
        "adrp.decisions": event.get("decisions"),
        "adrp.records": event.get("records"),
        "adrp.result.sha256": event.get("result_sha256"),
        "adrp.approval": event.get("approval"),
        "adrp.self_reported": event.get("self_reported"),
        "adrp.error": event.get("error"),
    }
    attributes.update({key: value for key, value in optional.items() if value not in (None, [], {})})
    return attributes


def otlp_payload(events: list[dict[str, Any]], service_name: str) -> dict[str, Any]:
    spans = []
    for event in events:
        end = _nanos(event["time"])
        start = end - int(float(event.get("duration_ms") or 0) * 1_000_000)
        failed = event.get("status") in {"error", "failed"}
        span = {
            "traceId": event["trace_id"],
            "spanId": event["span_id"],
            "name": f"execute_tool {event.get('tool') or 'adrp_autonomy'}"
            if event.get("event") != "action"
            else f"execute_tool {event.get('action_tool') or event.get('action')}",
            "kind": 3 if event.get("event") == "check" else 1,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": [_attribute(key, value) for key, value in span_attributes(event).items()],
            "status": {"code": 2, "message": str(event.get("error") or event.get("status"))} if failed else {"code": 1},
        }
        if event.get("parent_span_id"):
            span["parentSpanId"] = event["parent_span_id"]
        spans.append(span)
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [_attribute("service.name", service_name)]},
                "scopeSpans": [{"scope": {"name": "adrp"}, "spans": spans}],
            }
        ]
    }


def read_ledger(path: str | Path) -> list[dict[str, Any]]:
    events = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        marker = line.find("adrp event: ")
        if marker >= 0:
            line = line[marker + len("adrp event: "):]
        elif not line.lstrip().startswith("{"):
            continue  # other log output
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: not JSON: {exc}") from exc
        if isinstance(value, dict) and value.get("schema_version") == EVENT_SCHEMA:
            events.append(value)
    return events
