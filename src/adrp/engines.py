"""ADRP as the rule source for existing policy engines.

Two standard faces over the same autonomy answer:

- OpenID AuthZEN 1.0 Authorization API: ADRP is a Policy Decision Point. A Policy
  Enforcement Point asks `POST /access/v1/evaluation(s)` and gets `decision: true`
  only for PROCEED. NEVER, ALWAYS_ASK and UNRESOLVED are `false`; the context says
  which, and whether a human approval could lift it.
- Agent Control Specification (ACS) remote policy contract v1: ADRP compiles
  ratified Intent for a set of agent tools into an ACS manifest and Rego bundle that
  an ACS host downloads and evaluates locally before every tool call. NEVER becomes
  `deny`, ALWAYS_ASK and UNRESOLVED become `escalate` (a deny a human may lift), and
  PROCEED becomes `allow`. Each verdict carries the answer digest as evidence.

ADRP keeps the rules legitimate (who ratified them, under which standing); the
engine keeps enforcement fast and local.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from adrp import telemetry

Check = Callable[..., dict[str, Any]]

AUTHZEN_EVALUATION = "/access/v1/evaluation"
AUTHZEN_EVALUATIONS = "/access/v1/evaluations"
AUTHZEN_DISCOVERY = "/.well-known/authzen-configuration"
SEMANTICS = ("execute_all", "deny_on_first_deny", "permit_on_first_permit")

ACS_VERSION = "0.4.0-alpha.1"
ACS_LEASE = timedelta(minutes=15)
# Contract: reissue at most lease - 2*poll - timeout apart (290 s for 900/300/10).
ACS_REISSUE_SECONDS = 240
ACS_POLICY_PATH = re.compile(r"^/v1/tenants/([A-Za-z0-9._-]{1,128})/policies/([A-Za-z0-9._-]{1,128})$")
TOOL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
REGO = """package adrp.acs

default verdict := {"decision": "deny", "reason": "adrp_unmapped", "message": "ADRP has no answer for this tool."}

verdict := data.adrp_answers.tools[input.tool.id] if {
\tinput.intervention_point == "pre_tool_call"
}
"""


class EngineError(ValueError):
    """A malformed policy-engine request; reported as 400, never as a crash."""


def _outcome_context(answer: dict[str, Any]) -> dict[str, Any]:
    from adrp.guard import cited

    decisions, records = cited(answer)
    return {
        "outcome": answer["outcome"],
        "answer_id": answer.get("answer_id"),
        "decisions": decisions,
        "records": records,
        "approval_required": answer["outcome"] in {"ALWAYS_ASK", "UNRESOLVED"},
        "answer_sha256": telemetry.digest({key: value for key, value in answer.items() if key != "answer_id"}),
    }


def _reason(outcome: str, action: str, decisions: list[str]) -> str:
    cited = f" ({', '.join(decisions)})" if decisions else ""
    return {
        "PROCEED": f"Ratified Intent permits '{action}'{cited}.",
        "NEVER": f"Ratified Intent forbids '{action}'{cited}.",
        "ALWAYS_ASK": f"'{action}' needs a human approval first{cited}.",
        "UNRESOLVED": f"No ratified Intent covers '{action}'; a human must decide.",
    }[outcome]


# --- AuthZEN 1.0 -----------------------------------------------------------------

def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EngineError(f"{label} must be non-empty text")
    return value


def _merge(defaults: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key, defaults.get(key)) for key in ("subject", "action", "resource", "context")}


def load_authzen_routes(path: str | Path) -> dict[str, tuple[str, str]]:
    """Read the gateway route map: {"scope": ..., "routes": {"DELETE /users/{userId}/mfa": "Disable MFA"}}.

    API gateways send the HTTP method as `action.name` and the route template as
    `resource.id`. The map names the governed action each route performs, as text
    or as {"action": ..., "scope": ...}.
    """
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EngineError(f"cannot read AuthZEN route map {path}: {exc}") from exc
    routes = value.get("routes") if isinstance(value, dict) else None
    if not isinstance(routes, dict) or not routes:
        raise EngineError("AuthZEN route map needs a non-empty 'routes' object")
    result: dict[str, tuple[str, str]] = {}
    for key, target in routes.items():
        method, _, route = key.partition(" ")
        if not method.isalpha() or not route.startswith("/"):
            raise EngineError(f"route {key!r} must look like 'METHOD /path/{{param}}'")
        if isinstance(target, str):
            target = {"action": target}
        if not isinstance(target, dict):
            raise EngineError(f"route {key} must map to an action or {{action, scope}}")
        result[f"{method.upper()} {route}"] = (
            _text(target.get("action"), f"route {key} action"),
            _text(target.get("scope", value.get("scope")), f"route {key} scope (or the map's scope)"),
        )
    return result


def authzen_one(check: Check, request: dict[str, Any], routes: dict[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    """Map one AuthZEN request to an ADRP autonomy answer.

    `action.name` is the action in plain words. The scope is
    `resource.properties.scope`, else `resource.id`. With a route map, a request
    whose `action.name` and `resource.id` form a mapped "METHOD /route" asks
    about the governed action that route performs instead.
    """
    subject, action, resource = request.get("subject"), request.get("action"), request.get("resource")
    for label, value in (("subject", subject), ("action", action), ("resource", resource)):
        if not isinstance(value, dict):
            raise EngineError(f"{label} must be an object")
    name = _text(action.get("name"), "action.name")
    properties = resource.get("properties") if isinstance(resource.get("properties"), dict) else {}
    route = f"{name.upper()} {resource.get('id')}"
    if routes and route in routes:
        name, scope = routes[route]
    else:
        route = None
        scope = _text(properties.get("scope", resource.get("id")), "resource.properties.scope or resource.id")
    actor = f"{subject.get('type', 'subject')}:{subject.get('id', '')}"
    answer = check(name, scope, via="authzen", actor=actor[:200])
    context = _outcome_context(answer)
    if route:
        context.update(route=route, action=name, scope=scope)
    reason = _reason(answer["outcome"], name, context["decisions"])
    context["reason_user"] = {"en": reason}
    return {"decision": answer["outcome"] == "PROCEED", "context": {"adrp": context}}


def authzen(check: Check, path: str, body: Any, routes: dict[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise EngineError("request body must be a JSON object")
    if path == AUTHZEN_EVALUATION:
        return authzen_one(check, body, routes)
    items = body.get("evaluations")
    if items is None:
        return authzen_one(check, body, routes)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise EngineError("evaluations must be an array of objects")
    options = body.get("options") if isinstance(body.get("options"), dict) else {}
    semantic = options.get("evaluations_semantic", "execute_all")
    if semantic not in SEMANTICS:
        raise EngineError(f"options.evaluations_semantic must be one of {', '.join(SEMANTICS)}")
    results: list[dict[str, Any]] = []
    for item in items:
        result = authzen_one(check, _merge(body, item), routes)
        results.append(result)
        if (semantic == "deny_on_first_deny" and not result["decision"]) or (
            semantic == "permit_on_first_permit" and result["decision"]
        ):
            break
    return {"evaluations": results}


def authzen_configuration(base: str) -> dict[str, Any]:
    base = base.rstrip("/")
    return {
        "policy_decision_point": base,
        "access_evaluation_endpoint": base + AUTHZEN_EVALUATION,
        "access_evaluations_endpoint": base + AUTHZEN_EVALUATIONS,
    }


# --- Agent Control Specification -------------------------------------------------

def load_acs_policies(path: str | Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Read the tool-to-action map: {"policies": [{tenant_id, policy_id, scope, tools}]}.

    `tools` maps each agent tool name to the action it performs, either as text or as
    {"action": ..., "scope": ...} when one tool acts in another scope.
    """
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EngineError(f"cannot read ACS policy map {path}: {exc}") from exc
    policies = value.get("policies") if isinstance(value, dict) else None
    if not isinstance(policies, list) or not policies:
        raise EngineError("ACS policy map needs a non-empty 'policies' array")
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for item in policies:
        if not isinstance(item, dict):
            raise EngineError("each ACS policy must be an object")
        key = (_text(item.get("tenant_id"), "tenant_id"), _text(item.get("policy_id"), "policy_id"))
        if not all(re.fullmatch(r"[A-Za-z0-9._-]{1,128}", part) for part in key):
            raise EngineError("tenant_id and policy_id may use letters, digits, '.', '_' and '-' only")
        if key in result:
            raise EngineError(f"duplicate ACS policy {key[0]}/{key[1]}")
        scope = item.get("scope")
        tools = item.get("tools")
        if not isinstance(tools, dict) or not tools:
            raise EngineError(f"ACS policy {key[0]}/{key[1]} needs a non-empty 'tools' map")
        mapped: dict[str, tuple[str, str]] = {}
        for name, target in tools.items():
            if not TOOL_NAME.fullmatch(name):
                raise EngineError(f"tool name {name!r} must match {TOOL_NAME.pattern}")
            if isinstance(target, str):
                target = {"action": target}
            if not isinstance(target, dict):
                raise EngineError(f"tool {name} must map to an action or {{action, scope}}")
            mapped[name] = (
                _text(target.get("action"), f"tool {name} action"),
                _text(target.get("scope", scope), f"tool {name} scope (or the policy scope)"),
            )
        result[key] = {"tools": mapped}
    return result


def _verdict(answer: dict[str, Any], action: str, scope: str) -> dict[str, Any]:
    context = _outcome_context(answer)
    outcome = answer["outcome"]
    verdict: dict[str, Any] = {
        "decision": {"PROCEED": "allow", "NEVER": "deny"}.get(outcome, "escalate"),
        "reason": f"adrp_{outcome.lower()}",
        "message": _reason(outcome, action, context["decisions"]),
        "evidence": {"artefact": context["answer_sha256"]},
    }
    if verdict["decision"] == "escalate":
        verdict["approval"] = {
            "source": "adrp",
            "outcome": outcome,
            "action": action,
            "scope": scope,
            "decisions": context["decisions"],
            "records": context["records"],
        }
    return verdict


def acs_manifest(tool_names: list[str]) -> str:
    lines = [
        f'agent_control_specification_version: "{ACS_VERSION}"',
        "metadata:",
        "  name: adrp_ratified_intent",
        "policies:",
        "  adrp:",
        "    type: rego",
        "    query: data.adrp.acs.verdict",
        "intervention_points:",
        "  pre_tool_call:",
        "    policy_target: $.tool_call.args",
        "    policy_target_kind: tool_args",
        "    tool_name_from: $.tool_call.name",
        "    policy:",
        "      id: adrp",
        "tools:",
    ]
    for name in sorted(tool_names):
        lines += [f"  {json.dumps(name)}:", "    type: Tool", f"    id: {json.dumps(name)}"]
    return "\n".join(lines) + "\n"


def acs_artifacts(evaluate: Callable[[str, str], dict[str, Any]], policy: dict[str, Any]) -> dict[str, Any]:
    """The manifest and bundle for one policy, from answers at this moment."""
    verdicts = {name: _verdict(evaluate(action, scope), action, scope) for name, (action, scope) in policy["tools"].items()}
    return {
        "manifest": acs_manifest(list(verdicts)),
        "bundles": {
            "adrp": {
                "modules": {"adrp.rego": REGO},
                "data": [{"mount": ["adrp_answers"], "document": {"tools": verdicts}}],
            }
        },
    }


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AcsService:
    """Serve compiled policies under the ACS remote policy contract v1.

    Revisions follow fixed 240-second windows, so every replica issues the same bytes
    in a window and `304 Not Modified` works. When the answers change inside a window,
    the replica that sees it issues a revision numbered by the current second, which is
    still below the next window's revision.
    """

    def __init__(self, policies: dict[tuple[str, str], dict[str, Any]], evaluate: Callable[[str, str], dict[str, Any]]):
        self.policies = policies
        self.evaluate = evaluate
        self.issued: dict[tuple[str, str], tuple[int, int, str, bytes]] = {}

    def envelope(self, tenant_id: str, policy_id: str, now: datetime | None = None) -> bytes | None:
        policy = self.policies.get((tenant_id, policy_id))
        if policy is None:
            return None
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
        seconds = int(now.timestamp())
        window = seconds - seconds % ACS_REISSUE_SECONDS
        artifacts = acs_artifacts(self.evaluate, policy)
        content = telemetry.digest(artifacts)
        previous = self.issued.get((tenant_id, policy_id))
        if previous and previous[0] == window and previous[2] == content:
            return previous[3]
        revision = window if not previous or previous[0] != window else max(seconds, previous[1] + 1)
        issued_at = datetime.fromtimestamp(revision, timezone.utc)
        body = json.dumps(
            {
                "schema_version": 1,
                "tenant_id": tenant_id,
                "policy_id": policy_id,
                "revision": revision,
                "issued_at": _stamp(issued_at),
                "expires_at": _stamp(issued_at + ACS_LEASE),
                **artifacts,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.issued[(tenant_id, policy_id)] = (window, revision, content, body)
        return body

    def get(self, path: str, if_none_match: str | None) -> tuple[int, bytes | None, dict[str, str]]:
        match = ACS_POLICY_PATH.fullmatch(path)
        if not match:
            return 404, None, {}
        body = self.envelope(*match.groups())
        if body is None:
            return 404, None, {}
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        if if_none_match and if_none_match.strip() == etag:
            return 304, None, {"ETag": etag}
        return 200, body, {"ETag": etag, "Cache-Control": "no-store"}
