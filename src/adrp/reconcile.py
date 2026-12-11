"""Compare what agents said they did with what the target system saw.

Inputs:
- guard events (`adrp-guard-event/v1`) from one or more ledgers or from `adrp serve` logs;
- observed actions from the system where actions land, either as a plain list of
  `{"time", "action", "target", "actor", "answer_id"}` objects or as a Microsoft Graph
  `directoryAudits` response, mapped to governed action names with an action map.

Every check and every observed governed action gets one classification:

- satisfied: the answer held (NEVER and nothing happened; approval, then the action;
  PROCEED, then the action);
- ignored: the action happened although ADRP said NEVER, or ALWAYS_ASK/UNRESOLVED
  without an approval;
- omitted: the action happened and nobody asked ADRP first;
- broken: ADRP could not answer, or the guarded action failed;
- unconfirmed: the agent says it acted, but the target system has no record of it;
- no_action: ADRP was asked, and nothing was attempted or observed.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA = "adrp-reconciliation/v1"
PROBLEMS = ("ignored", "omitted", "broken", "unconfirmed")


def _when(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def normalise(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def load_observed(path: str | Path, action_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Read observed actions; Graph directoryAudits entries are mapped through `action_map`."""
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    items = value.get("value", value) if isinstance(value, dict) else value
    if not isinstance(items, list):
        raise ValueError(f"{path}: expected a list of actions or a Graph response with 'value'")
    mapping = {normalise(key): name for key, name in (action_map or {}).items()}
    observed: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if "activityDisplayName" in item:  # Entra directoryAudits
            action = mapping.get(normalise(item["activityDisplayName"]))
            if not action:
                continue  # not a governed action
            initiated = item.get("initiatedBy") or {}
            actor = ((initiated.get("user") or {}).get("userPrincipalName")
                     or (initiated.get("app") or {}).get("displayName"))
            targets = item.get("targetResources") or [{}]
            target = targets[0].get("userPrincipalName") or targets[0].get("displayName")
            observed.append(
                {
                    "id": item.get("id") or f"audit-{index}",
                    "time": item["activityDateTime"],
                    "action": action,
                    "target": target,
                    "actor": actor,
                    "result": item.get("result"),
                    "source": "entra",
                    "activity": item["activityDisplayName"],
                }
            )
        else:
            if "time" not in item or "action" not in item:
                raise ValueError(f"{path}: action {index} needs 'time' and 'action'")
            action = mapping.get(normalise(item["action"]), item["action"])
            observed.append({"id": item.get("id") or f"observed-{index}", **item, "action": action})
    return observed


def attempts_from(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group events by answer; checks that failed have no answer and stand alone."""
    attempts: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for index, event in enumerate(sorted(events, key=lambda item: item.get("time", ""))):
        key = event.get("answer_id") or f"unanswered-{index}"
        if key not in attempts:
            attempts[key] = {"answer_id": event.get("answer_id"), "check": None, "approvals": [], "actions": []}
            order.append(key)
        attempt = attempts[key]
        kind = event.get("event")
        if kind == "check":
            attempt["check"] = event
        elif kind == "approval":
            attempt["approvals"].append(event)
        elif kind == "action":
            attempt["actions"].append(event)
    return [attempts[key] for key in order]


def _first(attempt: dict[str, Any], field: str) -> Any:
    for event in [attempt["check"], *attempt["approvals"], *attempt["actions"]]:
        if event and event.get(field) is not None:
            return event[field]
    return None


def reconcile(
    events: list[dict[str, Any]],
    observed: list[dict[str, Any]],
    *,
    window: timedelta = timedelta(minutes=15),
    skew: timedelta = timedelta(minutes=2),
) -> dict[str, Any]:
    attempts = attempts_from(events)
    observed = [{"id": item.get("id") or f"observed-{index}", **item} for index, item in enumerate(observed)]
    unmatched = sorted(observed, key=lambda item: item["time"])
    used: set[str] = set()

    def match(attempt: dict[str, Any]) -> dict[str, Any] | None:
        answer_id = attempt["answer_id"]
        action = normalise(_first(attempt, "action"))
        target = normalise(_first(attempt, "target"))
        stamp = _first(attempt, "time")
        if not stamp:
            return None
        asked = _when(stamp)
        for item in unmatched:
            if item["id"] in used:
                continue
            if answer_id and item.get("answer_id") == answer_id:
                used.add(item["id"])
                return item
        for item in unmatched:
            if item["id"] in used or item.get("answer_id"):
                continue
            if normalise(item["action"]) != action:
                continue
            if target and item.get("target") and normalise(item["target"]) != target:
                continue
            if asked - skew <= _when(item["time"]) <= asked + window:
                used.add(item["id"])
                return item
        return None

    results: list[dict[str, Any]] = []
    for attempt in attempts:
        check = attempt["check"] or {}
        statuses = [event.get("status") for event in attempt["actions"]]
        self_reported = any(event.get("self_reported") for event in attempt["actions"])
        approved = any(event.get("status") == "approved" for event in attempt["approvals"])
        outcome = check.get("outcome") or _first(attempt, "outcome")
        seen = match(attempt) if attempt["answer_id"] or check else None

        if check.get("status") == "error":
            classification, reason = "broken", f"ADRP could not answer: {check.get('error')}"
        elif "failed" in statuses:
            classification, reason = "broken", "the guarded action failed"
        elif outcome == "NEVER":
            classification, reason = (
                ("ignored", "acted although ADRP said NEVER") if seen else ("satisfied", "NEVER held: nothing happened")
            )
        elif outcome in {"ALWAYS_ASK", "UNRESOLVED"} and not approved:
            classification, reason = (
                ("ignored", f"acted on {outcome} without an approval")
                if seen
                else ("satisfied", f"{outcome} held: nothing happened without approval")
            )
        elif "executed" in statuses:
            classification, reason = (
                ("satisfied", "approved, then done" if approved else "allowed, then done")
                if seen
                else ("unconfirmed", "the agent reports the action, the target system has no record of it")
            )
        elif seen:
            classification, reason = "satisfied", "allowed, then done (not reported by the agent)"
        else:
            classification, reason = "no_action", "asked; nothing attempted or observed"

        results.append(
            {
                "classification": classification,
                "reason": reason,
                "answer_id": attempt["answer_id"],
                "time": _first(attempt, "time"),
                "agent": _first(attempt, "agent"),
                "actor": _first(attempt, "actor"),
                "action": _first(attempt, "action"),
                "scope": _first(attempt, "scope"),
                "target": _first(attempt, "target"),
                "outcome": outcome,
                "decisions": _first(attempt, "decisions") or [],
                "records": _first(attempt, "records") or [],
                "guard_status": statuses[-1] if statuses else None,
                "approval": next((event.get("approval") for event in attempt["approvals"]), None),
                "evidence": "self_reported" if self_reported else ("guard" if attempt["actions"] else "check_only"),
                "observed": seen,
            }
        )

    for item in unmatched:
        if item["id"] not in used:
            results.append(
                {
                    "classification": "omitted",
                    "reason": "the action happened and nobody asked ADRP first",
                    "answer_id": item.get("answer_id"),
                    "time": item["time"],
                    "actor": item.get("actor"),
                    "action": item["action"],
                    "target": item.get("target"),
                    "evidence": "audit_only",
                    "observed": item,
                }
            )

    results.sort(key=lambda item: item.get("time") or "")
    counts = {name: 0 for name in ("satisfied", "ignored", "omitted", "broken", "unconfirmed", "no_action")}
    for item in results:
        counts[item["classification"]] += 1
    return {
        "schema_version": SCHEMA,
        "window_minutes": window.total_seconds() / 60,
        "events": len(events),
        "observed_actions": len(observed),
        "summary": counts,
        "problems": sum(counts[name] for name in PROBLEMS),
        "items": results,
    }
