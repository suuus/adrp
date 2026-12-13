#!/usr/bin/env python3
"""Read, write, validate, resolve, and explain Ape Decision Record Profile records."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adrp import graph, server, signing, telemetry  # noqa: E402


SCHEMA_VERSION = "ape-decision-record/v1"
SOURCE_SCHEMA_VERSION = "ape-decision-source/v1"
QUALITY_SCHEMA_VERSION = "adrp-quality-assessment/v1"
VERSION = "0.4.9"
FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")
DECISION_ID = re.compile(r"^[A-Z][A-Z0-9-]{2,63}$")
STATUSES = {
    "discovered",
    "draft",
    "under-review",
    "ratified",
    "effective",
    "rejected",
    "deprecated",
    "superseded",
    "expired",
    "revoked",
}
EXECUTION_CONTRACT_DISPOSITIONS = {
    "unresolved",
    "no_additional_controls",
    "mapped_controls",
}
EXECUTION_RESULTS = {
    "observed",
    "passed",
    "failed",
    "warning",
    "inconclusive",
    "error",
    "succeeded",
    "not-applicable",
}
AUTHORITY_STATUSES = {
    "authoritative",
    "advisory",
    "conflicting",
    "unknown",
    "user-confirmed",
}
TOP_LEVEL_KEYS = {
    "schema_version",
    "decision_id",
    "record_id",
    "record_version",
    "status",
    "title",
    "decision_statement",
    "context",
    "drivers",
    "alternatives",
    "selected_alternative",
    "rationale",
    "tradeoffs",
    "authority",
    "provenance",
    "lifecycle",
    "consequences",
    "implementation",
    "execution_contract",
    "relationships",
    "autonomy",
    "gaps",
    "ratification",
}
SOURCE_KEYS = {
    "schema_version",
    "decision_id",
    "record_id",
    "record_version",
    "source_uri",
    "snapshot_path",
    "retrieved_at",
    "last_checked_at",
    "record_fingerprint",
    "source_digest",
    "source_etag",
    "assessment",
    "local_disposition",
    "acceptance_basis",
    "accepted_by",
    "scope_confirmed",
    "authority_accepted",
}
# Federated Intent: lower rank means higher law.
ALTITUDES = {"external": 0, "organisation": 1, "domain": 2, "cell": 3, "agent": 4}
GOVERNANCE_KINDS = {
    "constitution",
    "statute",
    "imported-statute",
    "precedent",
    "silencing",
    "ordering",
    "meta-spine",
}
PROCEDURAL_KINDS = {"meta-spine", "precedent", "silencing", "ordering"}
GOVERNANCE_BASE_KEYS = {"kind", "altitude", "authority_domain", "topics", "derives_from"}
GOVERNANCE_KIND_KEYS = {
    "meta-spine": "registry",
    "silencing": "suspension",
    "ordering": "priority",
    "precedent": "ruling",
    "imported-statute": "force",
}
ENUMERATED_TOPIC_MODES = {"exclusive", "floor"}
RATIFICATION_KEYS = {
    "status",
    "timestamp",
    "confirmed_by",
    "authority_role",
    "approval_meaning",
    "record_fingerprint",
    "context_fingerprint",
    "accepted_warnings",
    "signature_ref",
}
QUALITY_DIMENSIONS = {
    "clarity",
    "actionability",
    "fidelity",
    "efficiency",
    "security",
}


class DecisionRecordError(RuntimeError):
    """Raised when a decision record violates the profile."""


def fail(condition: bool, message: str) -> None:
    if not condition:
        raise DecisionRecordError(message)


def read_record(path: Path) -> dict[str, Any]:
    value, _ = read_record_bytes(path)
    return value


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise json.JSONDecodeError(f"duplicate key {key!r}", "", 0)
        value[key] = item
    return value


def load_json_bytes(raw: bytes) -> Any:
    """Parse JSON, refusing duplicate keys so every reader sees the bytes that were fingerprinted and signed."""
    return json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)


def read_record_bytes(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
        value = load_json_bytes(raw)
    except FileNotFoundError as exc:
        raise DecisionRecordError(f"file not found: {path}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DecisionRecordError(f"invalid UTF-8 JSON in {path}: {exc}") from exc
    fail(isinstance(value, dict), "record must be a JSON object")
    return value, raw


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.chmod(temp_path, stat.S_IMODE(path.stat().st_mode))
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def atomic_create(path: Path, content: str) -> None:
    atomic_create_bytes(path, content.encode("utf-8"))


def atomic_create_bytes(path: Path, content: bytes) -> None:
    """Create an immutable file all at once: readers never see it half written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise DecisionRecordError(f"refusing to overwrite immutable artifact: {path}")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        try:
            os.link(temp_path, path)
        except FileExistsError as exc:
            raise DecisionRecordError(f"refusing to overwrite immutable artifact: {path}") from exc
    finally:
        temp_path.unlink(missing_ok=True)


def exact_keys(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    fail(isinstance(value, dict), f"{label} must be an object")
    fail(set(value) == keys, f"{label} keys must be {sorted(keys)}")
    return value


def text(value: Any, label: str, *, nullable: bool = False) -> None:
    if nullable and value is None:
        return
    fail(isinstance(value, str) and bool(value.strip()), f"{label} must be non-empty text")


def text_list(value: Any, label: str, *, unique: bool = False) -> None:
    fail(isinstance(value, list), f"{label} must be an array")
    fail(all(isinstance(item, str) and item.strip() for item in value), f"{label} must contain text")
    if unique:
        fail(len(value) == len(set(value)), f"{label} must not contain duplicates")


def timestamp(value: Any, label: str, *, nullable: bool = False) -> None:
    if nullable and value is None:
        return
    text(value, label)
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DecisionRecordError(f"{label} must be an ISO-8601 timestamp") from exc


def parse_moment(value: str, label: str) -> datetime:
    timestamp(value, label)
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    fail(moment.tzinfo is not None, f"{label} must include a timezone")
    return moment.astimezone(timezone.utc)


def validate_tradeoff(value: Any, label: str) -> None:
    item = exact_keys(value, {"impact", "summary", "evidence_refs", "accepted_risks"}, label)
    fail(item["impact"] in {"positive", "negative", "mixed", "neutral", "unknown"}, f"{label}.impact is invalid")
    fail(isinstance(item["summary"], str), f"{label}.summary must be text")
    text_list(item["evidence_refs"], f"{label}.evidence_refs", unique=True)
    text_list(item["accepted_risks"], f"{label}.accepted_risks")


def decision_payload(record: dict[str, Any]) -> dict[str, Any]:
    payload = copy.deepcopy(record)
    payload.pop("ratification", None)
    return payload


def canonical_bytes(record: dict[str, Any]) -> bytes:
    return json.dumps(
        decision_payload(record),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def fingerprint(record: dict[str, Any]) -> str:
    return f"sha256:{hashlib.sha256(canonical_bytes(record)).hexdigest()}"


def validate_execution_contract(value: Any) -> None:
    contract = exact_keys(
        value,
        {"disposition", "controls", "basis"},
        "execution_contract",
    )
    text(contract["disposition"], "execution_contract.disposition")
    fail(
        contract["disposition"] in EXECUTION_CONTRACT_DISPOSITIONS,
        "execution_contract.disposition is invalid",
    )
    text(contract["basis"], "execution_contract.basis")
    fail(isinstance(contract["controls"], list), "execution_contract.controls must be an array")
    identities = []
    for index, value in enumerate(contract["controls"]):
        control = exact_keys(
            value,
            {"gate_id", "evidence_requirement_id", "required_result", "blocking"},
            f"execution_contract.controls[{index}]",
        )
        text(control["gate_id"], f"execution_contract.controls[{index}].gate_id")
        text(
            control["evidence_requirement_id"],
            f"execution_contract.controls[{index}].evidence_requirement_id",
        )
        text(control["required_result"], f"execution_contract.controls[{index}].required_result")
        fail(
            control["required_result"] in EXECUTION_RESULTS,
            f"execution_contract.controls[{index}].required_result is invalid",
        )
        fail(isinstance(control["blocking"], bool), f"execution_contract.controls[{index}].blocking must be boolean")
        identities.append((control["gate_id"], control["evidence_requirement_id"]))
    fail(len(identities) == len(set(identities)), "execution_contract.controls must not contain duplicates")
    if contract["disposition"] in {"unresolved", "no_additional_controls"}:
        fail(not contract["controls"], f"{contract['disposition']} execution_contract must have no controls")
    else:
        fail(contract["controls"], "mapped_controls execution_contract must declare at least one control")


def validate_ratification_policy(value: Any) -> None:
    label = "governance.registry.ratification_policy"
    policy = exact_keys(value, {"identity", "signature", "signing_keys", "record_label"}, label)
    fail(policy["identity"] in {"asserted", "entra"}, f"{label}.identity must be asserted or entra")
    fail(policy["signature"] in {"none", "required"}, f"{label}.signature must be none or required")
    text(policy["record_label"], f"{label}.record_label", nullable=True)
    fail(isinstance(policy["signing_keys"], list), f"{label}.signing_keys must be an array")
    kids: list[str] = []
    for index, key in enumerate(policy["signing_keys"]):
        item = exact_keys(key, {"kid", "kty", "n", "e"}, f"{label}.signing_keys[{index}]")
        fail(item["kty"] == "RSA", f"{label}.signing_keys[{index}].kty must be RSA")
        for member in ("kid", "n", "e"):
            text(item[member], f"{label}.signing_keys[{index}].{member}")
        kids.append(item["kid"])
    fail(len(kids) == len(set(kids)), f"{label}.signing_keys kids must be unique")
    fail(
        policy["signature"] == "none" or bool(kids),
        f"{label}.signing_keys must pin at least one key when signatures are required",
    )
    fail(
        policy["identity"] != "entra" or policy["signature"] == "required",
        f"{label}: identity entra requires signature required; an unsigned identity block is only asserted",
    )


def validate_identity(value: Any) -> None:
    item = exact_keys(
        value,
        {"provider", "tenant_id", "object_id", "user_principal_name", "group_id", "verified_at"},
        "ratification.identity",
    )
    fail(item["provider"] == "entra", "ratification.identity.provider must be entra")
    for key in ("tenant_id", "object_id", "user_principal_name"):
        text(item[key], f"ratification.identity.{key}")
    text(item["group_id"], "ratification.identity.group_id", nullable=True)
    timestamp(item["verified_at"], "ratification.identity.verified_at")


def validate_governance(value: Any, record: dict[str, Any]) -> None:
    fail(isinstance(value, dict) and "kind" in value, "governance must be an object with a kind")
    kind = value["kind"]
    fail(kind in GOVERNANCE_KINDS, "governance.kind is invalid")
    extra = GOVERNANCE_KIND_KEYS.get(kind)
    exact_keys(value, GOVERNANCE_BASE_KEYS | ({extra} if extra else set()), "governance")
    fail(value["altitude"] in ALTITUDES, "governance.altitude is invalid")
    text(value["authority_domain"], "governance.authority_domain")
    text_list(value["topics"], "governance.topics", unique=True)
    text_list(value["derives_from"], "governance.derives_from", unique=True)
    fail(record["decision_id"] not in value["derives_from"], "governance.derives_from must not reference itself")
    if kind not in PROCEDURAL_KINDS:
        fail(value["topics"], f"{kind} records must declare governance.topics")
    if kind == "imported-statute":
        fail(value["force"] in {"de_jure", "de_facto"}, "governance.force must be de_jure or de_facto")
        fail(value["altitude"] == "external", "imported-statute records must sit at external altitude")
    elif kind == "meta-spine":
        registry_keys = {"enumerated_topic_mode", "authorities", "court_domain"}
        fail(isinstance(value["registry"], dict), "governance.registry must be an object")
        registry = exact_keys(
            value["registry"],
            registry_keys | ({"ratification_policy"} & set(value["registry"])),
            "governance.registry",
        )
        if "ratification_policy" in registry:
            validate_ratification_policy(registry["ratification_policy"])
        fail(
            registry["enumerated_topic_mode"] in ENUMERATED_TOPIC_MODES,
            "governance.registry.enumerated_topic_mode must be exclusive or floor",
        )
        text(registry["court_domain"], "governance.registry.court_domain", nullable=True)
        fail(isinstance(registry["authorities"], list), "governance.registry.authorities must be an array")
        owners: dict[str, str] = {}
        domains: list[str] = []
        for index, item in enumerate(registry["authorities"]):
            label = f"governance.registry.authorities[{index}]"
            fail(isinstance(item, dict), f"{label} must be an object")
            entry = exact_keys(
                item, {"domain", "altitude", "topics", "sources"} | ({"ratifier_group"} & set(item)), label
            )
            if "ratifier_group" in entry:
                text(entry["ratifier_group"], f"{label}.ratifier_group", nullable=True)
            text(entry["domain"], f"{label}.domain")
            fail(entry["altitude"] in ALTITUDES, f"{label}.altitude is invalid")
            text_list(entry["topics"], f"{label}.topics", unique=True)
            text_list(entry["sources"], f"{label}.sources", unique=True)
            domains.append(entry["domain"])
            for topic in entry["topics"]:
                key = normalize_text(topic)
                fail(key not in owners, f"topic {topic} is enumerated to more than one authority")
                owners[key] = entry["domain"]
        fail(len(domains) == len(set(domains)), "governance.registry.authorities domains must be unique")
    elif kind == "silencing":
        suspension = exact_keys(value["suspension"], {"targets", "scope", "reason"}, "governance.suspension")
        text_list(suspension["targets"], "governance.suspension.targets", unique=True)
        fail(suspension["targets"], "governance.suspension.targets must not be empty")
        fail(record["decision_id"] not in suspension["targets"], "a silencing record must not silence itself")
        text_list(suspension["scope"], "governance.suspension.scope", unique=True)
        text(suspension["reason"], "governance.suspension.reason")
        fail(record["lifecycle"]["expires_at"] is not None, "silencing records must set lifecycle.expires_at")
    elif kind == "ordering":
        priority = exact_keys(value["priority"], {"topic", "scope", "order"}, "governance.priority")
        text(priority["topic"], "governance.priority.topic")
        text_list(priority["scope"], "governance.priority.scope", unique=True)
        text_list(priority["order"], "governance.priority.order", unique=True)
        fail(len(priority["order"]) >= 2, "governance.priority.order must rank at least two domains")
    elif kind == "precedent":
        ruling = exact_keys(
            value["ruling"],
            {"topic", "controlling", "suspended", "challenge_refs"},
            "governance.ruling",
        )
        text(ruling["topic"], "governance.ruling.topic")
        text(ruling["controlling"], "governance.ruling.controlling", nullable=True)
        text_list(ruling["suspended"], "governance.ruling.suspended", unique=True)
        text_list(ruling["challenge_refs"], "governance.ruling.challenge_refs", unique=True)
        fail(ruling["challenge_refs"], "precedent records must cite at least one challenge")
        fail(
            ruling["controlling"] not in ruling["suspended"],
            "governance.ruling.controlling must not also be suspended",
        )


def validate_governed_ratification(record: dict[str, Any], ratification: dict[str, Any]) -> None:
    # Separation of powers is part of validity, so editing the envelope cannot bypass it.
    domain = ratification.get("ratifier_domain")
    fail(
        isinstance(domain, str) and bool(domain.strip()),
        "governed records require ratification.ratifier_domain (--ratifier-domain)",
    )
    fail(
        normalize_text(domain) != normalize_text(record["governance"]["authority_domain"]),
        "governed records must be ratified by an authority outside the proposing domain",
    )
    proposers = {
        normalize_text(value)
        for value in [*record["authority"]["deciders"], record["authority"]["decision_owner"] or ""]
        if value
    }
    fail(
        normalize_text(ratification["confirmed_by"]) not in proposers,
        "self-ratification is not allowed; the ratifier must not be a decider or the decision owner",
    )
    fail(
        record["lifecycle"]["expires_at"] is not None,
        "governed records require lifecycle.expires_at (sunset by default)",
    )


def validate_record(record: dict[str, Any], *, require_ratified: bool = False) -> None:
    fail(isinstance(record, dict), "record must be an object")
    allowed = set(TOP_LEVEL_KEYS)
    if "execution_contract" not in record:
        allowed.discard("execution_contract")
    if "governance" in record:
        allowed.add("governance")
    exact_keys(record, allowed, "record")
    if "execution_contract" in record:
        validate_execution_contract(record["execution_contract"])
    fail(record["schema_version"] == SCHEMA_VERSION, f"schema_version must be {SCHEMA_VERSION}")
    fail(isinstance(record["decision_id"], str) and DECISION_ID.fullmatch(record["decision_id"]) is not None, "decision_id is invalid")
    try:
        uuid.UUID(record["record_id"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise DecisionRecordError("record_id must be a UUID") from exc
    fail(isinstance(record["record_version"], int) and record["record_version"] >= 1, "record_version must be a positive integer")
    fail(record["status"] in STATUSES, "status is invalid")
    text(record["title"], "title")
    text(record["decision_statement"], "decision_statement")
    text(record["rationale"], "rationale")
    text_list(record["gaps"], "gaps")

    context = exact_keys(record["context"], {"problem", "scope", "stakeholders", "concerns"}, "context")
    text(context["problem"], "context.problem")
    for key in ("scope", "stakeholders", "concerns"):
        text_list(context[key], f"context.{key}", unique=True)

    fail(isinstance(record["drivers"], list), "drivers must be an array")
    for index, value in enumerate(record["drivers"]):
        item = exact_keys(value, {"name", "category", "criterion", "source_refs"}, f"drivers[{index}]")
        text(item["name"], f"drivers[{index}].name")
        fail(item["category"] in {"security", "cost", "compliance", "operations", "architecture", "product", "other"}, f"drivers[{index}].category is invalid")
        text(item["criterion"], f"drivers[{index}].criterion")
        text_list(item["source_refs"], f"drivers[{index}].source_refs", unique=True)

    fail(isinstance(record["alternatives"], list) and record["alternatives"], "alternatives must contain at least one option")
    alternative_ids: list[str] = []
    for index, value in enumerate(record["alternatives"]):
        item = exact_keys(value, {"id", "title", "description", "benefits", "drawbacks", "rejection_reason"}, f"alternatives[{index}]")
        text(item["id"], f"alternatives[{index}].id")
        text(item["title"], f"alternatives[{index}].title")
        fail(isinstance(item["description"], str), f"alternatives[{index}].description must be text")
        text_list(item["benefits"], f"alternatives[{index}].benefits")
        text_list(item["drawbacks"], f"alternatives[{index}].drawbacks")
        text(item["rejection_reason"], f"alternatives[{index}].rejection_reason", nullable=True)
        alternative_ids.append(item["id"])
    fail(len(alternative_ids) == len(set(alternative_ids)), "alternative ids must be unique")
    fail(record["selected_alternative"] in alternative_ids, "selected_alternative must reference an alternative id")

    tradeoffs = exact_keys(record["tradeoffs"], {"security", "cost", "compliance", "operations"}, "tradeoffs")
    for key in tradeoffs:
        validate_tradeoff(tradeoffs[key], f"tradeoffs.{key}")

    authority = exact_keys(record["authority"], {"authority_status", "decision_owner", "deciders", "approvers", "delegation_ref"}, "authority")
    fail(authority["authority_status"] in AUTHORITY_STATUSES, "authority_status is invalid")
    text(authority["decision_owner"], "authority.decision_owner", nullable=True)
    text_list(authority["deciders"], "authority.deciders", unique=True)
    text_list(authority["approvers"], "authority.approvers", unique=True)
    text(authority["delegation_ref"], "authority.delegation_ref", nullable=True)

    provenance = exact_keys(record["provenance"], {"sources", "activities", "agents"}, "provenance")
    fail(isinstance(provenance["sources"], list) and provenance["sources"], "provenance.sources must not be empty")
    source_ids: list[str] = []
    for index, value in enumerate(provenance["sources"]):
        item = exact_keys(value, {"id", "uri", "title", "authority_status", "digest"}, f"provenance.sources[{index}]")
        text(item["id"], f"provenance.sources[{index}].id")
        text(item["uri"], f"provenance.sources[{index}].uri")
        text(item["title"], f"provenance.sources[{index}].title", nullable=True)
        fail(item["authority_status"] in AUTHORITY_STATUSES, f"provenance.sources[{index}].authority_status is invalid")
        text(item["digest"], f"provenance.sources[{index}].digest", nullable=True)
        source_ids.append(item["id"])
    fail(len(source_ids) == len(set(source_ids)), "source ids must be unique")

    fail(isinstance(provenance["agents"], list), "provenance.agents must be an array")
    agent_ids: list[str] = []
    for index, value in enumerate(provenance["agents"]):
        item = exact_keys(value, {"id", "type", "name", "role", "acted_on_behalf_of"}, f"provenance.agents[{index}]")
        text(item["id"], f"provenance.agents[{index}].id")
        fail(item["type"] in {"person", "organisation", "software-agent", "model"}, f"provenance.agents[{index}].type is invalid")
        text(item["name"], f"provenance.agents[{index}].name")
        text(item["role"], f"provenance.agents[{index}].role")
        text(item["acted_on_behalf_of"], f"provenance.agents[{index}].acted_on_behalf_of", nullable=True)
        agent_ids.append(item["id"])
    fail(len(agent_ids) == len(set(agent_ids)), "agent ids must be unique")

    fail(isinstance(provenance["activities"], list), "provenance.activities must be an array")
    for index, value in enumerate(provenance["activities"]):
        item = exact_keys(value, {"id", "type", "timestamp", "used", "associated_agents"}, f"provenance.activities[{index}]")
        text(item["id"], f"provenance.activities[{index}].id")
        fail(item["type"] in {"discovery", "extraction", "generation", "review", "approval", "invalidation"}, f"provenance.activities[{index}].type is invalid")
        timestamp(item["timestamp"], f"provenance.activities[{index}].timestamp")
        text_list(item["used"], f"provenance.activities[{index}].used", unique=True)
        text_list(item["associated_agents"], f"provenance.activities[{index}].associated_agents", unique=True)
        fail(set(item["used"]).issubset(source_ids), f"provenance.activities[{index}].used references unknown sources")
        fail(set(item["associated_agents"]).issubset(agent_ids), f"provenance.activities[{index}].associated_agents references unknown agents")

    lifecycle = exact_keys(record["lifecycle"], {"created_at", "effective_at", "review_by", "expires_at", "review_triggers"}, "lifecycle")
    timestamp(lifecycle["created_at"], "lifecycle.created_at")
    for key in ("effective_at", "review_by", "expires_at"):
        timestamp(lifecycle[key], f"lifecycle.{key}", nullable=True)
    text_list(lifecycle["review_triggers"], "lifecycle.review_triggers", unique=True)

    consequences = exact_keys(record["consequences"], {"positive", "negative", "risks", "actions"}, "consequences")
    for key in consequences:
        text_list(consequences[key], f"consequences.{key}")

    implementation = exact_keys(record["implementation"], {"policy_refs", "artifact_refs", "evidence_refs"}, "implementation")
    for key in implementation:
        text_list(implementation[key], f"implementation.{key}", unique=True)

    relationships = exact_keys(record["relationships"], {"revises", "supersedes", "invalidates", "implements", "depends_on"}, "relationships")
    for key in ("revises", "supersedes", "invalidates"):
        text(relationships[key], f"relationships.{key}", nullable=True)
    for key in ("implements", "depends_on"):
        text_list(relationships[key], f"relationships.{key}", unique=True)

    autonomy = exact_keys(record["autonomy"], {"proceed", "always_ask", "never"}, "autonomy")
    for key in autonomy:
        text_list(autonomy[key], f"autonomy.{key}")

    if "governance" in record:
        validate_governance(record["governance"], record)

    ratification = record["ratification"]
    if record["status"] in {"ratified", "effective"} or require_ratified:
        fail(isinstance(ratification, dict), "ratification must be an object")
        envelope = RATIFICATION_KEYS | ({"ratifier_domain", "identity"} & set(ratification))
        item = exact_keys(ratification, envelope, "ratification")
        if "identity" in item:
            validate_identity(item["identity"])
            fail(
                normalize_text(item["identity"]["user_principal_name"]) == normalize_text(item["confirmed_by"]),
                "ratification.identity.user_principal_name must match confirmed_by",
            )
        if "ratifier_domain" in item:
            text(item["ratifier_domain"], "ratification.ratifier_domain")
        fail(item["status"] == "ratified", "ratification.status must be ratified")
        timestamp(item["timestamp"], "ratification.timestamp")
        text(item["confirmed_by"], "ratification.confirmed_by")
        if "governance" in record:
            validate_governed_ratification(record, item)
        text(item["authority_role"], "ratification.authority_role", nullable=True)
        text(item["approval_meaning"], "ratification.approval_meaning")
        fail(isinstance(item["record_fingerprint"], str) and FINGERPRINT.fullmatch(item["record_fingerprint"]) is not None, "ratification.record_fingerprint is invalid")
        fail(isinstance(item["context_fingerprint"], str) and FINGERPRINT.fullmatch(item["context_fingerprint"]) is not None, "ratification.context_fingerprint is invalid")
        text_list(item["accepted_warnings"], "ratification.accepted_warnings")
        text(item["signature_ref"], "ratification.signature_ref", nullable=True)
        fail(item["record_fingerprint"] == fingerprint(record), "ratification fingerprint does not match record")
    else:
        fail(ratification is None, "unratified records must have ratification=null")


def assess_record(record: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    validate_record(record)
    reasons: list[str] = []
    status = record["status"]
    lifecycle = record["lifecycle"]

    if status not in {"ratified", "effective"}:
        reasons.append(f"status {status} is not eligible for active context")
        eligibility = "inactive"
    elif lifecycle["effective_at"] and parse_moment(
        lifecycle["effective_at"], "lifecycle.effective_at"
    ) > as_of:
        reasons.append("effective_at is in the future")
        eligibility = "not_yet_effective"
    elif lifecycle["expires_at"] and parse_moment(
        lifecycle["expires_at"], "lifecycle.expires_at"
    ) <= as_of:
        reasons.append("expires_at has passed")
        eligibility = "expired"
    elif lifecycle["review_by"] and parse_moment(
        lifecycle["review_by"], "lifecycle.review_by"
    ) <= as_of:
        reasons.append("review_by has passed")
        eligibility = "review_required"
    elif record["authority"]["authority_status"] not in {
        "authoritative",
        "user-confirmed",
    }:
        reasons.append("record authority requires local review")
        eligibility = "authority_review_required"
    else:
        eligibility = "eligible"

    return {
        "as_of": as_of.isoformat().replace("+00:00", "Z"),
        "eligibility": eligibility,
        "reasons": reasons,
    }


def validate_source_metadata(metadata: dict[str, Any]) -> None:
    fail(isinstance(metadata, dict), "source metadata must be an object")
    exact_keys(metadata, SOURCE_KEYS | ({"standing"} & set(metadata)), "source metadata")
    if "standing" in metadata:
        standing = exact_keys(metadata["standing"], {"registry", "standing", "reasons"}, "standing")
        text(standing["registry"], "standing.registry")
        fail(standing["standing"] in {"granted", "denied"}, "standing.standing must be granted or denied")
        text_list(standing["reasons"], "standing.reasons")
        fail(
            standing["standing"] == "granted" or metadata["local_disposition"] != "accepted",
            "imports without standing cannot be accepted",
        )
    fail(
        metadata["schema_version"] == SOURCE_SCHEMA_VERSION,
        f"schema_version must be {SOURCE_SCHEMA_VERSION}",
    )
    fail(
        isinstance(metadata["decision_id"], str)
        and DECISION_ID.fullmatch(metadata["decision_id"]) is not None,
        "decision_id is invalid",
    )
    try:
        uuid.UUID(metadata["record_id"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise DecisionRecordError("record_id must be a UUID") from exc
    fail(
        isinstance(metadata["record_version"], int)
        and metadata["record_version"] >= 1,
        "record_version must be a positive integer",
    )
    text(metadata["source_uri"], "source_uri")
    text(metadata["snapshot_path"], "snapshot_path")
    timestamp(metadata["retrieved_at"], "retrieved_at")
    timestamp(metadata["last_checked_at"], "last_checked_at")
    for key in ("record_fingerprint", "source_digest"):
        fail(
            isinstance(metadata[key], str)
            and FINGERPRINT.fullmatch(metadata[key]) is not None,
            f"{key} is invalid",
        )
    text(metadata["source_etag"], "source_etag", nullable=True)
    assessment = exact_keys(
        metadata["assessment"], {"as_of", "eligibility", "reasons"}, "assessment"
    )
    timestamp(assessment["as_of"], "assessment.as_of")
    fail(
        assessment["eligibility"]
        in {
            "eligible",
            "inactive",
            "not_yet_effective",
            "expired",
            "review_required",
            "authority_review_required",
        },
        "assessment.eligibility is invalid",
    )
    text_list(assessment["reasons"], "assessment.reasons")
    fail(
        metadata["local_disposition"] in {"accepted", "needs_review", "inactive"},
        "local_disposition is invalid",
    )
    text(metadata["acceptance_basis"], "acceptance_basis", nullable=True)
    text(metadata["accepted_by"], "accepted_by", nullable=True)
    fail(isinstance(metadata["scope_confirmed"], bool), "scope_confirmed must be boolean")
    fail(
        isinstance(metadata["authority_accepted"], bool),
        "authority_accepted must be boolean",
    )
    if metadata["local_disposition"] == "accepted":
        fail(assessment["eligibility"] == "eligible", "only eligible records may be accepted")
        fail(metadata["scope_confirmed"], "accepted records require confirmed scope")
        fail(metadata["authority_accepted"], "accepted records require accepted authority")
        text(metadata["acceptance_basis"], "acceptance_basis")
        text(metadata["accepted_by"], "accepted_by")
    else:
        fail(
            metadata["acceptance_basis"] is None and metadata["accepted_by"] is None,
            "unaccepted records must not claim acceptance",
        )


def validate_quality_assessment(assessment: dict[str, Any]) -> None:
    exact_keys(
        assessment,
        {
            "schema_version",
            "assessment_id",
            "target",
            "stage",
            "assessed_at",
            "assessor",
            "dimensions",
            "overall",
            "standing_effect",
            "notes",
        },
        "quality assessment",
    )
    fail(
        assessment["schema_version"] == QUALITY_SCHEMA_VERSION,
        f"schema_version must be {QUALITY_SCHEMA_VERSION}",
    )
    try:
        uuid.UUID(assessment["assessment_id"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise DecisionRecordError("assessment_id must be a UUID") from exc
    fail(
        assessment["stage"]
        in {
            "source-intake",
            "intent-fitness",
            "record-fitness",
            "projection-fitness",
        },
        "quality assessment stage is invalid",
    )
    timestamp(assessment["assessed_at"], "assessed_at")

    target = exact_keys(
        assessment["target"],
        {"type", "uri", "record_id", "fingerprint"},
        "quality assessment target",
    )
    fail(
        target["type"] in {"source", "intent", "record", "projection"},
        "quality assessment target.type is invalid",
    )
    text(target["uri"], "quality assessment target.uri")
    if target["record_id"] is not None:
        try:
            uuid.UUID(target["record_id"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise DecisionRecordError(
                "quality assessment target.record_id must be a UUID or null"
            ) from exc
    if target["fingerprint"] is not None:
        fail(
            isinstance(target["fingerprint"], str)
            and FINGERPRINT.fullmatch(target["fingerprint"]) is not None,
            "quality assessment target.fingerprint is invalid",
        )
    if target["type"] in {"record", "projection"}:
        fail(
            target["fingerprint"] is not None,
            "record and projection quality assessments require a fingerprint",
        )

    assessor = exact_keys(
        assessment["assessor"],
        {"id", "type", "name"},
        "quality assessment assessor",
    )
    text(assessor["id"], "quality assessment assessor.id")
    fail(
        assessor["type"] in {"person", "organisation", "software-agent", "model"},
        "quality assessment assessor.type is invalid",
    )
    text(assessor["name"], "quality assessment assessor.name")

    dimensions = exact_keys(
        assessment["dimensions"],
        QUALITY_DIMENSIONS,
        "quality assessment dimensions",
    )
    statuses: list[str] = []
    for dimension_name in sorted(QUALITY_DIMENSIONS):
        dimension = exact_keys(
            dimensions[dimension_name],
            {"status", "summary", "evidence_refs", "findings"},
            f"quality assessment dimensions.{dimension_name}",
        )
        fail(
            dimension["status"] in {"pass", "warn", "block", "not_assessed"},
            f"quality assessment dimensions.{dimension_name}.status is invalid",
        )
        statuses.append(dimension["status"])
        text(
            dimension["summary"],
            f"quality assessment dimensions.{dimension_name}.summary",
        )
        text_list(
            dimension["evidence_refs"],
            f"quality assessment dimensions.{dimension_name}.evidence_refs",
            unique=True,
        )
        fail(
            isinstance(dimension["findings"], list),
            f"quality assessment dimensions.{dimension_name}.findings must be an array",
        )
        for index, finding_value in enumerate(dimension["findings"]):
            finding = exact_keys(
                finding_value,
                {"severity", "statement", "remediation"},
                f"quality assessment dimensions.{dimension_name}.findings[{index}]",
            )
            fail(
                finding["severity"] in {"info", "warning", "blocker"},
                f"quality assessment dimensions.{dimension_name}.findings[{index}].severity is invalid",
            )
            text(
                finding["statement"],
                f"quality assessment dimensions.{dimension_name}.findings[{index}].statement",
            )
            text(
                finding["remediation"],
                f"quality assessment dimensions.{dimension_name}.findings[{index}].remediation",
                nullable=True,
            )

    expected_overall = (
        "block"
        if "block" in statuses
        else "incomplete"
        if "not_assessed" in statuses
        else "pass_with_warnings"
        if "warn" in statuses
        else "pass"
    )
    fail(
        assessment["overall"] == expected_overall,
        f"quality assessment overall must be {expected_overall}",
    )
    fail(
        assessment["standing_effect"] == "none",
        "quality assessment standing_effect must be none",
    )
    text_list(assessment["notes"], "quality assessment notes")


def normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())


def action_matches(action: str, boundary: str, *, exact: bool = False) -> bool:
    """Whether an action falls under a recorded boundary.

    NEVER and ALWAYS ASK match cautiously: either text containing the other is enough. PROCEED
    grants autonomy, so it needs the whole action, ignoring case, spacing and a final full stop;
    otherwise "<permitted action>, then <anything>" would be permitted too.
    """
    normalized_action = normalize_text(action).rstrip(".")
    normalized_boundary = normalize_text(boundary).rstrip(".")
    if exact:
        return normalized_action == normalized_boundary
    return (
        normalized_action == normalized_boundary
        or normalized_action in normalized_boundary
        or normalized_boundary in normalized_action
    )


def discover_json_files(targets: list[str]) -> list[Path]:
    files: set[Path] = set()
    for target_value in targets:
        target = Path(target_value)
        fail(target.exists(), f"target does not exist: {target}")
        if target.is_file():
            files.add(target.resolve())
            continue
        for path in target.rglob("*.json"):
            if path.is_file():
                files.add(path.resolve())
    return sorted(files)


def canonical_location(location: str) -> str:
    """Compare locations the way SharePoint does: decoded path, case-insensitive scheme and host, no query."""
    parsed = urllib.parse.urlsplit(location)
    if not parsed.scheme or not parsed.netloc:
        return urllib.parse.unquote(location).rstrip("/")
    path = urllib.parse.unquote(parsed.path).rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def under_source(location: str, prefix: str) -> bool:
    """True when location is the registered source or inside it, on a path boundary."""
    root = canonical_location(prefix)
    value = canonical_location(location)
    return value == root or value.startswith(root + "/")


def adjacent_source_path(record_path: Path) -> Path:
    return record_path.with_name(f"{record_path.stem}.source.json")


def inspect_record(
    path: Path,
    *,
    as_of: datetime,
    include_content: bool = False,
) -> dict[str, Any]:
    record, raw = read_record_bytes(path)
    validate_record(record)
    assessment = assess_record(record, as_of)
    source_path = adjacent_source_path(path)
    source_metadata: dict[str, Any] | None = None
    local_disposition = "local"
    local_active = assessment["eligibility"] == "eligible"

    if source_path.exists():
        source_metadata = read_record(source_path)
        validate_source_metadata(source_metadata)
        fail(
            source_metadata["record_id"] == record["record_id"],
            f"source sidecar record_id does not match {path}",
        )
        fail(
            source_metadata["record_fingerprint"] == fingerprint(record),
            f"source sidecar fingerprint does not match {path}",
        )
        fail(
            source_metadata["source_digest"]
            == f"sha256:{hashlib.sha256(raw).hexdigest()}",
            f"source sidecar byte digest does not match {path}",
        )
        local_disposition = source_metadata["local_disposition"]
        local_active = (
            local_active
            and source_metadata["assessment"]["eligibility"] == "eligible"
            and source_metadata["local_disposition"] == "accepted"
            and source_metadata["scope_confirmed"]
            and source_metadata["authority_accepted"]
        )

    result: dict[str, Any] = {
        "path": str(path),
        "decision_id": record["decision_id"],
        "record_id": record["record_id"],
        "record_version": record["record_version"],
        "title": record["title"],
        "status": record["status"],
        "record_fingerprint": fingerprint(record),
        "authority_status": record["authority"]["authority_status"],
        "scope": record["context"]["scope"],
        "assessment": assessment,
        "local_disposition": local_disposition,
        "active": local_active,
        "review_by": record["lifecycle"]["review_by"],
        "expires_at": record["lifecycle"]["expires_at"],
        "relationships": record["relationships"],
        "autonomy": record["autonomy"],
        "gaps": record["gaps"],
        "source_metadata_path": str(source_path) if source_metadata else None,
    }
    if "governance" in record:
        result["governance"] = record["governance"]
        result["ratification"] = record["ratification"]
        result["effective_at"] = record["lifecycle"]["effective_at"] or (
            record["ratification"] or {}
        ).get("timestamp")
    if source_metadata:
        result["source_uri"] = source_metadata["source_uri"]
        result["source_assessment"] = source_metadata["assessment"]
        result["acceptance_basis"] = source_metadata["acceptance_basis"]
    if include_content:
        result["record"] = record
        result["source_metadata"] = source_metadata
    return result


def scope_matches(record_scope: list[str], requested_scopes: list[str]) -> bool:
    if not requested_scopes:
        return True
    normalized_record_scope = {normalize_text(value) for value in record_scope}
    normalized_requested = {normalize_text(value) for value in requested_scopes}
    return bool(normalized_record_scope & normalized_requested) or "*" in normalized_record_scope


def altitude_rank(entry: dict[str, Any]) -> int:
    governance = entry.get("governance")
    return ALTITUDES[governance["altitude"]] if governance else ALTITUDES["domain"]


def is_root(governance: dict[str, Any]) -> bool:
    return governance["kind"] in {"meta-spine", "constitution", "imported-statute"} or governance["altitude"] == "external"


def moment_of(entry: dict[str, Any]) -> datetime | None:
    value = entry.get("effective_at")
    return parse_moment(value, "effective_at") if value else None


def exclude(
    selected: dict[str, dict[str, Any]],
    excluded: list[dict[str, Any]],
    decision_id: str,
    reasons: list[str],
) -> None:
    entry = selected.pop(decision_id)
    excluded.append(
        {
            "decision_id": decision_id,
            "record_id": entry["record_id"],
            "path": entry["path"],
            "reasons": reasons,
        }
    )


def ancestors(decision_id: str, selected: dict[str, dict[str, Any]]) -> set[str]:
    seen: set[str] = set()
    pending = list(selected[decision_id].get("governance", {}).get("derives_from", []))
    while pending:
        current = pending.pop()
        if current in seen or current not in selected:
            continue
        seen.add(current)
        pending.extend(selected[current].get("governance", {}).get("derives_from", []))
    return seen


def has_authority_over(issuer: dict[str, Any], target: dict[str, Any]) -> bool:
    """A suspending or superseding issuer needs the target's domain or an equal or higher altitude."""
    governance = issuer["governance"]
    target_governance = target.get("governance")
    if target_governance and target_governance["kind"] == "meta-spine":
        return False
    if target_governance and target_governance.get("force") == "de_jure" and governance["altitude"] != "external":
        return False
    same_domain = bool(target_governance) and target_governance["authority_domain"] == governance["authority_domain"]
    return same_domain or ALTITUDES[governance["altitude"]] <= altitude_rank(target)


def apply_governance(
    selected: dict[str, dict[str, Any]],
    excluded: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    errors: list[dict[str, str]],
    scopes: list[str],
) -> dict[str, Any]:
    """Apply federated law until no effect rests on an issuer that lost standing."""
    banned: dict[str, dict[str, Any]] = {}
    while True:
        trial = {key: dict(entry) for key, entry in selected.items() if key not in banned}
        trial_excluded: list[dict[str, Any]] = []
        trial_warnings: list[dict[str, Any]] = []
        trial_errors: list[dict[str, str]] = []
        issuers: set[str] = set()
        summary = governance_pass(trial, trial_excluded, trial_warnings, trial_errors, scopes, issuers)
        fallen = {
            item["decision_id"]: item
            for item in trial_excluded
            if item["decision_id"] in issuers
        }
        if not fallen:
            break
        banned.update(fallen)
    selected.clear()
    selected.update(trial)
    excluded.extend(banned.values())
    excluded.extend(trial_excluded)
    warnings.extend(trial_warnings)
    errors.extend(trial_errors)
    return summary


def spine_succession_problems(versions: list[dict[str, Any]]) -> str | None:
    """A new meta-spine version must satisfy the ratification policy of the version it replaces."""
    current = versions[0]
    if len(versions) < 2 or (current.get("governance") or {}).get("kind") != "meta-spine":
        return None
    previous = versions[1]
    registry = (previous.get("governance") or {}).get("registry") or {}
    if not registry.get("ratification_policy"):
        return None
    problems = policy_problems(current, registry)
    if not problems:
        return None
    return (
        f"registry {current['decision_id']} v{current['record_version']} is not ratified under the policy of "
        f"v{previous['record_version']}: " + "; ".join(problems)
    )


def ratifier_groups(registry: dict[str, Any]) -> dict[str, str | None]:
    """Registered ratifying domains (authorities and the court), normalised, with their Entra group."""
    groups = {normalize_text(item["domain"]): item.get("ratifier_group") for item in registry["authorities"]}
    if registry.get("court_domain"):
        groups.setdefault(normalize_text(registry["court_domain"]), None)
    return groups


def policy_problems(entry: dict[str, Any], registry: dict[str, Any]) -> list[str]:
    """Reasons a governed record fails the registry's ratification policy."""
    policy = registry.get("ratification_policy")
    ratification = entry.get("ratification")
    if not policy or not ratification:
        return []
    problems: list[str] = []
    if policy["identity"] == "entra":
        identity = ratification.get("identity")
        groups = ratifier_groups(registry)
        domain = normalize_text(ratification.get("ratifier_domain") or "")
        required_group = groups.get(domain)
        if domain not in groups:
            problems.append(
                f"ratifier domain {ratification.get('ratifier_domain')} is not a registered authority or court"
            )
        if not identity:
            problems.append("identity not verified: the ratifier has no Entra identity")
        elif required_group and identity["group_id"] != required_group:
            problems.append(
                f"identity not verified: the ratifier is not in the {ratification.get('ratifier_domain')} ratifier group"
            )
    if policy["signature"] == "required":
        if not ratification.get("signature_ref"):
            problems.append("unsigned: the ratification policy requires a Key Vault signature")
        else:
            try:
                signing.verify(
                    ratification["signature_ref"],
                    signing.signing_input(entry["record_fingerprint"], ratification),
                    policy["signing_keys"],
                )
            except signing.SignatureError as exc:
                problems.append(f"invalid signature: {exc}")
    return problems


def governance_pass(
    selected: dict[str, dict[str, Any]],
    excluded: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    errors: list[dict[str, str]],
    scopes: list[str],
    issuers: set[str],
) -> dict[str, Any]:
    def governed(kind: str | None = None) -> list[str]:
        return sorted(
            key
            for key, entry in selected.items()
            if entry.get("governance")
            and (kind is None or entry["governance"]["kind"] == kind)
        )

    spines = governed("meta-spine")
    if len(spines) > 1:
        errors.append(
            {
                "path": ", ".join(selected[key]["path"] for key in spines),
                "error": "more than one active meta-spine registry: " + ", ".join(spines),
            }
        )
    spine_id = spines[0] if len(spines) == 1 else None
    registry = selected[spine_id]["governance"]["registry"] if spine_id else None
    owners: dict[str, str] = {}
    registered: set[str] = set()
    if registry:
        for authority in registry["authorities"]:
            registered.add(authority["domain"])
            for topic in authority["topics"]:
                owners[normalize_text(topic)] = authority["domain"]
        if registry["court_domain"]:
            registered.add(registry["court_domain"])
    mode = registry["enumerated_topic_mode"] if registry else None
    if registry and spine_id:
        spine_problems = policy_problems(selected[spine_id], registry)
        if spine_problems:
            errors.append(
                {
                    "path": selected[spine_id]["path"],
                    "error": f"registry {spine_id} fails its own ratification policy: " + "; ".join(spine_problems),
                }
            )

    def enforce_standing() -> None:
        # Legitimacy is reachability from a root through active, equal-or-higher ancestors.
        keys = governed()
        legitimate = {key for key in keys if is_root(selected[key]["governance"])}
        reasons: dict[str, list[str]] = {}
        for key in keys:
            governance = selected[key]["governance"]
            problems: list[str] = []
            if (
                registry
                and governance["kind"] != "meta-spine"
                and governance["altitude"] != "external"
                and governance["authority_domain"] not in registered
            ):
                problems.append(
                    f"no standing: authority domain {governance['authority_domain']} is not registered in {spine_id}"
                )
            if not is_root(governance) and not governance["derives_from"]:
                problems.append("untraceable: no derives_from chain to a higher authority")
            if registry and key != spine_id:
                problems.extend(policy_problems(selected[key], registry))
            for parent in governance["derives_from"]:
                if parent not in selected:
                    problems.append(f"untraceable: ancestor {parent} is not active")
                elif not selected[parent].get("governance"):
                    problems.append(f"untraceable: ancestor {parent} has no governance lineage")
                elif altitude_rank(selected[parent]) > ALTITUDES[governance["altitude"]]:
                    problems.append(f"untraceable: ancestor {parent} sits at a lower altitude")
            if problems:
                reasons[key] = problems
                legitimate.discard(key)
        changed = True
        while changed:
            changed = False
            for key in keys:
                if key in legitimate or key in reasons:
                    continue
                if all(parent in legitimate for parent in selected[key]["governance"]["derives_from"]):
                    legitimate.add(key)
                    changed = True
        for key in keys:
            if key not in legitimate:
                exclude(
                    selected,
                    excluded,
                    key,
                    reasons.get(key) or ["untraceable: lineage never reaches a root authority"],
                )

    enforce_standing()

    def suspend(issuer: str, target: str, reason: str, warning: str) -> None:
        if target not in selected:
            return
        if not has_authority_over(selected[issuer], selected[target]):
            warnings.append({"type": warning, "decision_id": issuer, "target": target})
            return
        issuers.add(issuer)
        exclude(selected, excluded, target, [reason])

    # Silencing: time-bounded, scoped suspension.
    for key in governed("silencing"):
        if key not in selected:
            continue
        suspension = selected[key]["governance"]["suspension"]
        if not scope_matches(suspension["scope"], scopes):
            continue
        for target in suspension["targets"]:
            suspend(
                key,
                target,
                f"silenced by {key} until {selected[key]['expires_at']}: {suspension['reason']}",
                "silencing_without_authority",
            )

    # Precedent: rulings on challenges suspend or confirm Intent for a topic.
    court = registry["court_domain"] if registry else None
    courts: list[str] = []
    for key in governed("precedent"):
        if key not in selected:
            continue
        governance = selected[key]["governance"]
        if (court and governance["authority_domain"] != court) or (
            not court and ALTITUDES[governance["altitude"]] > ALTITUDES["organisation"]
        ):
            warnings.append({"type": "precedent_without_jurisdiction", "decision_id": key})
            continue
        courts.append(key)
        ruling = governance["ruling"]
        for target in ruling["suspended"]:
            if target in selected and selected[target].get("governance", {}).get("kind") == "meta-spine":
                warnings.append({"type": "precedent_without_jurisdiction", "decision_id": key, "target": target})
                continue
            if target in selected:
                issuers.add(key)
                exclude(
                    selected,
                    excluded,
                    target,
                    [f"suspended by precedent {key} on topic {ruling['topic']}"],
                )

    # Supersession and invalidation by governed issuers need authority over the target.
    for key in governed():
        if key not in selected:
            continue
        relationships = selected[key]["relationships"]
        for relation, label in (("supersedes", "superseded by"), ("invalidates", "invalidated by")):
            target = relationships[relation]
            if target and target != key:
                suspend(key, target, f"{label} {key}", "relationship_without_authority")

    # Enumerated supremacy: exclusive voids trespass; floor keeps only tightening statements.
    for key in governed():
        entry = selected.get(key)
        if not entry:
            continue
        governance = entry["governance"]
        if governance["kind"] in PROCEDURAL_KINDS | {"constitution"} or governance["altitude"] == "external":
            continue
        trespass = sorted(
            topic
            for topic in governance["topics"]
            if owners.get(normalize_text(topic)) not in {None, governance["authority_domain"]}
        )
        if not trespass:
            continue
        if mode == "exclusive":
            exclude(
                selected,
                excluded,
                key,
                [
                    f"void: topic {topic} is enumerated to {owners[normalize_text(topic)]}"
                    for topic in trespass
                ],
            )
        elif entry["autonomy"]["proceed"]:
            entry["voided_autonomy"] = {"proceed": entry["autonomy"]["proceed"]}
            entry["autonomy"] = {**entry["autonomy"], "proceed": []}
            warnings.append(
                {"type": "floor_applied", "decision_id": key, "topics": trespass}
            )

    enforce_standing()
    if governed():
        while True:
            present = set(selected)
            for key in sorted(present):
                missing = [
                    dependency
                    for dependency in selected[key]["relationships"]["depends_on"]
                    if dependency not in present
                ]
                if missing:
                    exclude(
                        selected,
                        excluded,
                        key,
                        [f"missing active dependency: {value}" for value in missing],
                    )
            enforce_standing()
            if set(selected) == present:
                break

    # Topic control: precedent, ordering, enumerated owner, lex specialis, lex superior, lex posterior.
    rulings: dict[str, str] = {}
    for key in courts:
        if key in selected:
            ruling = selected[key]["governance"]["ruling"]
            if ruling["controlling"]:
                issuers.add(key)
                rulings[normalize_text(ruling["topic"])] = ruling["controlling"]
    orderings = [
        selected[key]["governance"]["priority"]
        for key in governed("ordering")
        if scope_matches(selected[key]["governance"]["priority"]["scope"], scopes)
    ]
    by_topic: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for key in governed():
        governance = selected[key]["governance"]
        if governance["kind"] in PROCEDURAL_KINDS:
            continue
        for topic in governance["topics"]:
            normalized = normalize_text(topic)
            labels.setdefault(normalized, topic)
            by_topic.setdefault(normalized, []).append(key)

    topics: list[dict[str, Any]] = []
    for normalized, members in sorted(by_topic.items()):
        candidates = sorted(members)
        rule = "sole_authority"
        if len(candidates) > 1:
            rule = "unresolved"
            domain_of = {key: selected[key]["governance"]["authority_domain"] for key in candidates}
            if rulings.get(normalized) in candidates:
                candidates, rule = [rulings[normalized]], "precedent"
            for priority in orderings:
                if rule != "unresolved" or normalize_text(priority["topic"]) != normalized:
                    continue
                for domain in priority["order"]:
                    narrowed = [key for key in candidates if domain_of[key] == domain]
                    if narrowed:
                        candidates = narrowed
                        rule = "ordering" if len(narrowed) == 1 else rule
                        break
            owner = owners.get(normalized)
            if rule == "unresolved" and owner:
                narrowed = [key for key in candidates if domain_of[key] == owner]
                if narrowed:
                    candidates = narrowed
                    rule = "enumerated_supremacy" if len(narrowed) == 1 else rule
            if rule == "unresolved":
                specialised = [
                    key for key in candidates
                    if set(candidates) - {key} <= ancestors(key, selected)
                ]
                if len(specialised) == 1:
                    candidates, rule = specialised, "lex_specialis"
            if rule == "unresolved":
                top = min(altitude_rank(selected[key]) for key in candidates)
                highest = [key for key in candidates if altitude_rank(selected[key]) == top]
                if len(highest) == 1:
                    candidates, rule = highest, "lex_superior"
            if rule == "unresolved" and len({domain_of[key] for key in candidates}) == 1:
                dated = [(moment_of(selected[key]), key) for key in candidates]
                if all(moment is not None for moment, _ in dated):
                    latest = max(moment for moment, _ in dated)
                    newest = [key for moment, key in dated if moment == latest]
                    if len(newest) == 1:
                        candidates, rule = newest, "lex_posterior"
        controlling = candidates[0] if rule != "unresolved" else None
        if rule == "unresolved":
            warnings.append(
                {
                    "type": "topic_conflict_unresolved",
                    "topic": labels[normalized],
                    "decision_ids": sorted(members),
                }
            )
        topics.append(
            {
                "topic": labels[normalized],
                "records": sorted(members),
                "controlling": controlling,
                "rule": rule,
            }
        )

    return {
        "registry": spine_id if spine_id in selected else None,
        "enumerated_topic_mode": mode if spine_id in selected else None,
        "topics": topics,
    }


def resolve_records(
    targets: list[str],
    *,
    as_of: datetime,
    scopes: list[str],
) -> dict[str, Any]:
    files = discover_json_files(targets)
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for path in files:
        try:
            candidate = read_record(path)
        except DecisionRecordError as exc:
            errors.append({"path": str(path), "error": str(exc)})
            continue
        schema_version = candidate.get("schema_version")
        if schema_version == SOURCE_SCHEMA_VERSION:
            continue
        if schema_version != SCHEMA_VERSION:
            continue
        try:
            entries.append(inspect_record(path, as_of=as_of))
        except DecisionRecordError as exc:
            errors.append({"path": str(path), "error": str(exc)})

    excluded: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for entry in entries:
        reasons: list[str] = []
        if not entry["active"]:
            reasons.append(
                f"not active: {entry['assessment']['eligibility']}"
                if entry["local_disposition"] == "local"
                else f"not locally active: {entry['local_disposition']}"
            )
        if not scope_matches(entry["scope"], scopes):
            reasons.append("scope does not match")
        if reasons:
            excluded.append(
                {
                    "decision_id": entry["decision_id"],
                    "record_id": entry["record_id"],
                    "title": entry["title"],
                    "scope": entry["scope"],
                    "path": entry["path"],
                    "reasons": reasons,
                }
            )
        else:
            candidates.append(entry)

    by_decision: dict[str, list[dict[str, Any]]] = {}
    for entry in candidates:
        by_decision.setdefault(entry["decision_id"], []).append(entry)

    selected: dict[str, dict[str, Any]] = {}
    warnings: list[dict[str, Any]] = []
    for decision_id, versions in sorted(by_decision.items()):
        ordered = sorted(
            versions,
            key=lambda item: (item["record_version"], item["record_id"]),
            reverse=True,
        )
        selected[decision_id] = ordered[0]
        succession = spine_succession_problems(ordered)
        if succession:
            errors.append({"path": ordered[0]["path"], "error": succession})
        if len(ordered) > 1:
            warnings.append(
                {
                    "type": "multiple_active_versions",
                    "decision_id": decision_id,
                    "selected_record_id": ordered[0]["record_id"],
                    "other_record_ids": [item["record_id"] for item in ordered[1:]],
                }
            )

    removed: dict[str, list[str]] = {}
    for entry in list(selected.values()):
        if "governance" in entry:
            continue  # governed issuers act only after their standing is established
        supersedes = entry["relationships"]["supersedes"]
        invalidates = entry["relationships"]["invalidates"]
        for target in (supersedes, invalidates):
            if target and target in selected and "governance" in selected[target]:
                warnings.append(
                    {
                        "type": "relationship_without_authority",
                        "decision_id": entry["decision_id"],
                        "target": target,
                    }
                )
        if supersedes and "governance" in selected.get(supersedes, {}):
            supersedes = None
        if invalidates and "governance" in selected.get(invalidates, {}):
            invalidates = None
        if supersedes and supersedes in selected and supersedes != entry["decision_id"]:
            removed.setdefault(supersedes, []).append(
                f"superseded by {entry['decision_id']}"
            )
        if invalidates and invalidates in selected and invalidates != entry["decision_id"]:
            removed.setdefault(invalidates, []).append(
                f"invalidated by {entry['decision_id']}"
            )

    for decision_id, reasons in removed.items():
        removed_entry = selected.pop(decision_id)
        excluded.append(
            {
                "decision_id": decision_id,
                "record_id": removed_entry["record_id"],
                "path": removed_entry["path"],
                "reasons": reasons,
            }
        )

    active_ids = set(selected)
    dependency_failures: dict[str, list[str]] = {}
    for decision_id, entry in selected.items():
        missing = [
            dependency
            for dependency in entry["relationships"]["depends_on"]
            if dependency not in active_ids
        ]
        if missing:
            dependency_failures[decision_id] = missing

    for decision_id, missing in dependency_failures.items():
        entry = selected.pop(decision_id)
        excluded.append(
            {
                "decision_id": decision_id,
                "record_id": entry["record_id"],
                "path": entry["path"],
                "reasons": [f"missing active dependency: {value}" for value in missing],
            }
        )

    governance = apply_governance(selected, excluded, warnings, errors, scopes)

    authority_conflicts = [
        entry["decision_id"]
        for entry in selected.values()
        if entry["authority_status"] == "conflicting"
    ]
    if authority_conflicts:
        warnings.append(
            {
                "type": "authority_conflict",
                "decision_ids": sorted(authority_conflicts),
            }
        )

    active = [selected[key] for key in sorted(selected)]
    return {
        "schema_version": "adrp-resolution/v1",
        "as_of": as_of.isoformat().replace("+00:00", "Z"),
        "requested_scopes": scopes,
        "active": active,
        "excluded": sorted(
            excluded,
            key=lambda item: (item["decision_id"], item["record_id"]),
        ),
        "warnings": warnings,
        "errors": errors,
        "governance": governance,
        "summary": {
            "files_scanned": len(files),
            "records_found": len(entries),
            "active_records": len(active),
            "excluded_records": len(excluded),
            "errors": len(errors),
        },
    }


def render_list(values: list[str]) -> str:
    return "\n".join(f"- {value}" for value in values) if values else "- None recorded"


def render_markdown(record: dict[str, Any]) -> str:
    validate_record(record)
    lines = [
        f"# {record['decision_id']}: {record['title']}",
        "",
        f"- **Status:** `{record['status']}`",
        f"- **Record version:** `{record['record_version']}`",
        f"- **Record ID:** `{record['record_id']}`",
        f"- **Authority:** `{record['authority']['authority_status']}`",
        "",
        "## Decision",
        "",
        record["decision_statement"],
        "",
        "## Context",
        "",
        record["context"]["problem"],
        "",
        "### Scope",
        render_list(record["context"]["scope"]),
        "",
        "### Drivers",
    ]
    for driver in record["drivers"]:
        lines.append(f"- **{driver['name']}** ({driver['category']}): {driver['criterion']}")
    lines.extend(["", "## Alternatives"])
    for alternative in record["alternatives"]:
        marker = " — **selected**" if alternative["id"] == record["selected_alternative"] else ""
        lines.extend(
            [
                "",
                f"### {alternative['id']}: {alternative['title']}{marker}",
                "",
                alternative["description"] or "No description recorded.",
                "",
                "**Benefits**",
                render_list(alternative["benefits"]),
                "",
                "**Drawbacks**",
                render_list(alternative["drawbacks"]),
            ]
        )
        if alternative["rejection_reason"]:
            lines.extend(["", f"**Rejection reason:** {alternative['rejection_reason']}"])
    lines.extend(["", "## Rationale", "", record["rationale"], "", "## Trade-offs"])
    for category in ("security", "cost", "compliance", "operations"):
        item = record["tradeoffs"][category]
        lines.extend(
            [
                "",
                f"### {category.title()} — `{item['impact']}`",
                "",
                item["summary"] or "No material impact recorded.",
                "",
                "**Accepted risks**",
                render_list(item["accepted_risks"]),
            ]
        )
    lines.extend(
        [
            "",
            "## Consequences",
            "",
            "### Positive",
            render_list(record["consequences"]["positive"]),
            "",
            "### Negative",
            render_list(record["consequences"]["negative"]),
            "",
            "### Risks",
            render_list(record["consequences"]["risks"]),
            "",
            "## Autonomy",
            "",
            "### PROCEED",
            render_list(record["autonomy"]["proceed"]),
            "",
            "### ALWAYS ASK",
            render_list(record["autonomy"]["always_ask"]),
            "",
            "### NEVER",
            render_list(record["autonomy"]["never"]),
            "",
            "## Execution Contract",
        ]
    )
    if "execution_contract" in record:
        contract = record["execution_contract"]
        lines.extend(
            [
                "",
                f"- **Disposition:** `{contract['disposition']}`",
                f"- **Basis:** {contract['basis']}",
                "",
                "### Mapped Controls",
            ]
        )
        lines.extend(
            [
                f"- `{item['gate_id']}` / `{item['evidence_requirement_id']}`: "
                f"requires `{item['required_result']}`; blocking=`{str(item['blocking']).lower()}`"
                for item in contract["controls"]
            ] or ["- None"]
        )
    else:
        lines.extend(["", "Legacy record: no execution contract recorded."])
    lines.extend(["", "## Provenance"])
    for source in record["provenance"]["sources"]:
        lines.append(f"- `{source['id']}` — {source['uri']} ({source['authority_status']})")
    lines.extend(["", "## Gaps", render_list(record["gaps"])])
    if record["ratification"]:
        ratification = record["ratification"]
        lines.extend(
            [
                "",
                "## Ratification",
                "",
                f"- **Confirmed by:** {ratification['confirmed_by']}",
                f"- **Authority role:** {ratification['authority_role'] or 'Not supplied'}",
                f"- **Timestamp:** {ratification['timestamp']}",
                f"- **Meaning:** {ratification['approval_meaning']}",
                f"- **Decision fingerprint:** `{ratification['record_fingerprint']}`",
                f"- **Context fingerprint:** `{ratification['context_fingerprint']}`",
                "",
                "### Accepted warnings",
                render_list(ratification["accepted_warnings"]),
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def validate_command(args: argparse.Namespace) -> int:
    record = read_record(Path(args.target))
    validate_record(record, require_ratified=args.require_ratified)
    print(json.dumps({"target": args.target, "status": record["status"], "valid": True}))
    return 0


def validate_source_command(args: argparse.Namespace) -> int:
    metadata = read_record(Path(args.target))
    validate_source_metadata(metadata)
    print(
        json.dumps(
            {
                "target": args.target,
                "local_disposition": metadata["local_disposition"],
                "valid": True,
            }
        )
    )
    return 0


def validate_quality_command(args: argparse.Namespace) -> int:
    assessment = read_record(Path(args.target))
    validate_quality_assessment(assessment)
    print(
        json.dumps(
            {
                "target": args.target,
                "stage": assessment["stage"],
                "overall": assessment["overall"],
                "standing_effect": assessment["standing_effect"],
                "valid": True,
            }
        )
    )
    return 0


def assessment_time(value: str | None) -> datetime:
    if value:
        return parse_moment(value, "as_of")
    return datetime.now(timezone.utc)


def assess_command(args: argparse.Namespace) -> int:
    record = read_record(Path(args.target))
    assessment = assess_record(record, assessment_time(args.as_of))
    print(
        json.dumps(
            {
                "decision_id": record["decision_id"],
                "record_id": record["record_id"],
                "record_version": record["record_version"],
                "status": record["status"],
                "record_fingerprint": fingerprint(record),
                "assessment": assessment,
            }
        )
    )
    return 0


def active_registry(targets: list[str], as_of: datetime) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    resolution = resolve_records(targets, as_of=as_of, scopes=[])
    fail(not resolution["errors"], "registry resolution contains errors: " + "; ".join(e["error"] for e in resolution["errors"]))
    spine_id = resolution["governance"]["registry"]
    fail(spine_id is not None, "no active meta-spine registry found in --registry targets")
    spine = next(item for item in resolution["active"] if item["decision_id"] == spine_id)
    return spine, spine["governance"]["registry"], resolution


def import_standing(
    record: dict[str, Any],
    target: Path,
    source_uri: str,
    registry_targets: list[str],
    as_of: datetime,
    companions: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve the candidate together with the registry set so import and resolution agree."""
    spine, registry, _ = active_registry(registry_targets, as_of)
    spine_id = spine["decision_id"]
    reasons: list[str] = []
    governance = record.get("governance")
    if not governance:
        reasons.append("record has no governance block; authority and topics cannot be checked")
    else:
        authorities = {item["domain"]: item for item in registry["authorities"]}
        authority = authorities.get(governance["authority_domain"])
        if authority is None and governance["authority_domain"] == registry["court_domain"]:
            reasons.append(
                f"court domain {governance['authority_domain']} has no registered sources; list it in registry.authorities"
            )
        elif authority is not None and not any(
            under_source(source_uri, prefix) for prefix in authority["sources"]
        ):
            reasons.append(
                f"source {source_uri} is not a registered source for {governance['authority_domain']}"
            )
        # Companions are records fetched in the same pull, so an ancestor arriving alongside counts.
        combined = resolve_records([*registry_targets, *(companions or []), str(target)], as_of=as_of, scopes=[])
        if combined["governance"]["registry"] != spine_id:
            reasons.append("importing this record would change or remove the active registry")
        if not any(item["record_id"] == record["record_id"] for item in combined["active"]):
            outcome = next(
                (item for item in combined["excluded"] if item["record_id"] == record["record_id"]),
                None,
            )
            if outcome is None:
                reasons.append(f"another version of {record['decision_id']} is active in the registry set")
            else:
                reasons.extend(outcome["reasons"])
    return {
        "registry": spine_id,
        "standing": "denied" if reasons else "granted",
        "reasons": reasons,
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def perform_import(
    *,
    raw: bytes,
    candidate: Path,
    snapshot: Path,
    metadata_path: Path,
    source_uri: str,
    source_etag: str | None,
    retrieved_at: str,
    as_of: datetime,
    registry: list[str],
    confirm_scope: bool,
    accept_authority: bool,
    acceptance_basis: str | None,
    accepted_by: str | None,
    dry_run: bool = False,
    companions: list[str] | None = None,
) -> dict[str, Any]:
    """Validate, check standing, and write a verbatim snapshot plus its sidecar."""
    record = json.loads(raw.decode("utf-8"))
    fail(isinstance(record, dict), "record must be a JSON object")
    assessment = assess_record(record, as_of)
    timestamp(retrieved_at, "retrieved_at")
    standing = import_standing(record, candidate, source_uri, registry, as_of, companions) if registry else None
    is_spine = (record.get("governance") or {}).get("kind") == "meta-spine"
    accepted = (
        assessment["eligibility"] == "eligible"
        and not is_spine  # the trust anchor changes only through a reviewed local commit
        and confirm_scope
        and accept_authority
        and (standing is None or standing["standing"] == "granted")
    )
    if accepted:
        fail(bool(acceptance_basis), "accepted imports require --acceptance-basis")
        fail(bool(accepted_by), "accepted imports require --accepted-by")
        disposition = "accepted"
    elif assessment["eligibility"] == "eligible":
        disposition = "needs_review"
    else:
        disposition = "inactive"

    metadata = {
        "schema_version": SOURCE_SCHEMA_VERSION,
        "decision_id": record["decision_id"],
        "record_id": record["record_id"],
        "record_version": record["record_version"],
        "source_uri": source_uri,
        "snapshot_path": str(snapshot),
        "retrieved_at": retrieved_at,
        "last_checked_at": retrieved_at,
        "record_fingerprint": fingerprint(record),
        "source_digest": f"sha256:{hashlib.sha256(raw).hexdigest()}",
        "source_etag": source_etag,
        "assessment": assessment,
        "local_disposition": disposition,
        "acceptance_basis": acceptance_basis if accepted else None,
        "accepted_by": accepted_by if accepted else None,
        "scope_confirmed": bool(confirm_scope),
        "authority_accepted": bool(accept_authority),
    }
    if standing is not None:
        metadata["standing"] = standing
    validate_source_metadata(metadata)

    if not dry_run:
        # Sidecar first: a snapshot without its sidecar would resolve as local Intent,
        # which a concurrent reader (adrp serve --pull-every) must never observe.
        atomic_create(metadata_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
        try:
            atomic_create_bytes(snapshot, raw)
        except Exception:
            metadata_path.unlink(missing_ok=True)
            raise
    return {
        "snapshot": str(snapshot),
        "metadata": str(metadata_path),
        "record_fingerprint": metadata["record_fingerprint"],
        "source_digest": metadata["source_digest"],
        "local_disposition": disposition,
        "assessment": assessment,
        "standing": standing,
    }


def import_command(args: argparse.Namespace) -> int:
    source = Path(args.target)
    _, raw = read_record_bytes(source)
    result = perform_import(
        raw=raw,
        candidate=source,
        snapshot=Path(args.snapshot),
        metadata_path=Path(args.metadata_output),
        source_uri=args.source_uri,
        source_etag=args.source_etag,
        retrieved_at=args.retrieved_at or utc_now(),
        as_of=assessment_time(args.as_of),
        registry=args.registry,
        confirm_scope=args.confirm_scope,
        accept_authority=args.accept_authority,
        acceptance_basis=args.acceptance_basis,
        accepted_by=args.accepted_by,
    )
    print(json.dumps(result))
    return 0


def check_source_command(args: argparse.Namespace) -> int:
    metadata_path = Path(args.metadata)
    metadata = read_record(metadata_path)
    validate_source_metadata(metadata)
    record, raw = read_record_bytes(Path(args.target))
    validate_record(record)
    current_fingerprint = fingerprint(record)
    current_digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"

    if (
        record["decision_id"] != metadata["decision_id"]
        or record["record_id"] != metadata["record_id"]
        or record["record_version"] != metadata["record_version"]
    ):
        comparison = "identity_changed"
    elif current_fingerprint != metadata["record_fingerprint"]:
        comparison = "record_changed"
    elif current_digest != metadata["source_digest"]:
        comparison = "source_bytes_changed"
    else:
        comparison = "unchanged"

    checked_at = args.checked_at or datetime.now(timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )
    timestamp(checked_at, "checked_at")
    if args.update_metadata:
        fail(
            comparison == "unchanged",
            "changed sources require a new immutable import; metadata was not updated",
        )
        metadata["last_checked_at"] = checked_at
        if args.source_etag is not None:
            metadata["source_etag"] = args.source_etag
        validate_source_metadata(metadata)
        atomic_write(
            metadata_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"
        )

    print(
        json.dumps(
            {
                "comparison": comparison,
                "checked_at": checked_at,
                "source_uri": metadata["source_uri"],
                "expected_record_fingerprint": metadata["record_fingerprint"],
                "current_record_fingerprint": current_fingerprint,
                "expected_source_digest": metadata["source_digest"],
                "current_source_digest": current_digest,
                "metadata_updated": bool(args.update_metadata),
            }
        )
    )
    return 0


def parse_control(value: str) -> tuple[str, str]:
    gate_id, separator, requirement_id = value.partition(":")
    fail(
        bool(separator) and bool(gate_id.strip()) and bool(requirement_id.strip()),
        f"--control must be GATE_ID:EVIDENCE_REQUIREMENT_ID, got {value!r}",
    )
    return gate_id.strip(), requirement_id.strip()


def scaffold_record(args: argparse.Namespace) -> dict[str, Any]:
    """Build a draft that states only what was supplied; everything else is an honest unknown."""
    fail(
        isinstance(args.decision_id, str) and DECISION_ID.fullmatch(args.decision_id) is not None,
        f"--decision-id must match {DECISION_ID.pattern}",
    )
    text(args.statement, "--statement")
    fail(args.title is None or bool(args.title.strip()), "--title must be non-empty text")
    scopes = [value.strip() for value in args.scope]
    fail(all(scopes), "--scope must be non-empty text")
    fail(len(scopes) == len({normalize_text(value) for value in scopes}), "--scope must not repeat")
    fail(args.owner is None or bool(args.owner.strip()), "--owner must be non-empty text")
    for flag, values in (("--proceed", args.proceed), ("--always-ask", args.always_ask), ("--never", args.never)):
        fail(all(value.strip() for value in values), f"{flag} must be non-empty text")
    controls = [parse_control(value) for value in args.control]
    fail(len(controls) == len(set(controls)), "--control must not repeat")
    fail(
        not (controls and args.no_additional_controls is not None),
        "use either --control or --no-additional-controls, not both",
    )
    if args.no_additional_controls is not None:
        text(args.no_additional_controls, "--no-additional-controls")

    now = utc_now()
    gaps: list[str] = []
    if args.title is None:
        gaps.append("Title defaults to the decision statement; supply a short title")
    gaps.append("Problem context has not been recorded")
    gaps.append("Stakeholders and concerns have not been recorded")
    gaps.append("Decision drivers have not been recorded")
    gaps.append("Alternatives considered have not been recorded; only the stated decision is listed")
    gaps.append("Rationale has not been recorded")
    gaps.append("Security, cost, compliance, and operations trade-offs have not been assessed")
    if args.owner is None:
        gaps.append("Decision owner has not been identified")
    gaps.append("Deciders and approvers have not been identified")
    if args.authority_status not in {"authoritative", "user-confirmed"}:
        gaps.append(
            f"Authority status is {args.authority_status}; resolve treats the record as active only when it is "
            "authoritative or user-confirmed"
        )
    if args.source_uri is None:
        gaps.append("Source of the decision has not been recorded")
    gaps.append("Review date, expiry, and review triggers have not been set")
    gaps.append("Consequences and follow-up actions have not been recorded")
    gaps.append("Implementation policy, artifact, and evidence references have not been recorded")
    if not (args.proceed or args.always_ask or args.never):
        gaps.append("Autonomy boundaries have not been stated")
    if controls:
        gaps.append("Proposed control mapping must be confirmed by a human at ratification")
        contract = {
            "disposition": "mapped_controls",
            "controls": [
                {
                    "gate_id": gate_id,
                    "evidence_requirement_id": requirement_id,
                    "required_result": "passed",
                    "blocking": True,
                }
                for gate_id, requirement_id in controls
            ],
            "basis": "Proposed at drafting; a human must confirm this mapping at ratification "
            "with --confirm-execution-contract.",
        }
    elif args.no_additional_controls is not None:
        contract = {"disposition": "no_additional_controls", "controls": [], "basis": args.no_additional_controls}
    else:
        gaps.append(
            "Execution contract is unresolved; map controls or confirm no additional controls before ratification"
        )
        contract = {
            "disposition": "unresolved",
            "controls": [],
            "basis": "Control coverage has not been classified.",
        }

    unknown_tradeoff = {"impact": "unknown", "summary": "unknown", "evidence_refs": [], "accepted_risks": []}
    source_id = "src-decision"
    return {
        "schema_version": SCHEMA_VERSION,
        "decision_id": args.decision_id,
        "record_id": str(uuid.uuid4()),
        "record_version": 1,
        "status": "draft",
        "title": args.title.strip() if args.title else args.statement.strip(),
        "decision_statement": args.statement.strip(),
        "context": {"problem": "unknown", "scope": scopes, "stakeholders": [], "concerns": []},
        "drivers": [],
        "alternatives": [
            {
                "id": "stated-decision",
                "title": args.title.strip() if args.title else args.statement.strip(),
                "description": args.statement.strip(),
                "benefits": [],
                "drawbacks": [],
                "rejection_reason": None,
            }
        ],
        "selected_alternative": "stated-decision",
        "rationale": "unknown",
        "tradeoffs": {key: copy.deepcopy(unknown_tradeoff) for key in ("security", "cost", "compliance", "operations")},
        "authority": {
            "authority_status": args.authority_status,
            "decision_owner": args.owner.strip() if args.owner else None,
            "deciders": [],
            "approvers": [],
            "delegation_ref": None,
        },
        "provenance": {
            "sources": [
                {
                    "id": source_id,
                    "uri": args.source_uri or "unknown",
                    "title": None,
                    "authority_status": args.authority_status if args.source_uri else "unknown",
                    "digest": None,
                }
            ],
            "activities": [
                {
                    "id": "activity-scaffold",
                    "type": "generation",
                    "timestamp": now,
                    "used": [source_id],
                    "associated_agents": ["agent-adrp-new"],
                }
            ],
            "agents": [
                {
                    "id": "agent-adrp-new",
                    "type": "software-agent",
                    "name": f"adrp {VERSION} new",
                    "role": "draft scaffold generator",
                    "acted_on_behalf_of": None,
                }
            ],
        },
        "lifecycle": {
            "created_at": now,
            "effective_at": None,
            "review_by": None,
            "expires_at": None,
            "review_triggers": [],
        },
        "consequences": {"positive": [], "negative": [], "risks": [], "actions": []},
        "implementation": {"policy_refs": [], "artifact_refs": [], "evidence_refs": []},
        "execution_contract": contract,
        "relationships": {
            "revises": None,
            "supersedes": None,
            "invalidates": None,
            "implements": [],
            "depends_on": [],
        },
        "autonomy": {
            "proceed": [value.strip() for value in args.proceed],
            "always_ask": [value.strip() for value in args.always_ask],
            "never": [value.strip() for value in args.never],
        },
        "gaps": gaps,
        "ratification": None,
    }


def new_command(args: argparse.Namespace) -> int:
    record = scaffold_record(args)
    if args.revises:
        earlier = read_record(Path(args.revises))
        validate_record(earlier)
        fail(
            earlier["decision_id"] == record["decision_id"],
            f"--revises names {earlier['decision_id']}, not {record['decision_id']}; a new decision supersedes instead",
        )
        record["record_version"] = earlier["record_version"] + 1
        record["relationships"]["revises"] = earlier["record_id"]
        if "governance" in earlier:
            record["governance"] = earlier["governance"]
    validate_record(record)
    output = Path(args.output)
    atomic_create(output, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({
        "path": str(output),
        "decision_id": record["decision_id"],
        "record_id": record["record_id"],
        "record_version": record["record_version"],
        "status": record["status"],
        "fingerprint": fingerprint(record),
        "execution_contract": record["execution_contract"]["disposition"],
        "gaps": record["gaps"],
    }, ensure_ascii=False))
    return 0


def fingerprint_command(args: argparse.Namespace) -> int:
    record = read_record(Path(args.target))
    validate_record(record)
    print(fingerprint(record))
    return 0


def render_command(args: argparse.Namespace) -> int:
    record = read_record(Path(args.target))
    rendered = render_markdown(record)
    if args.dry_run:
        sys.stdout.write(rendered)
    else:
        fail(bool(args.output), "--output is required unless --dry-run is used")
        output = Path(args.output)
        if args.allow_overwrite:
            atomic_write(output, rendered)
        else:
            atomic_create(output, rendered)
        print(json.dumps({"output": str(output)}))
    return 0


def ratify_command(args: argparse.Namespace) -> int:
    source = Path(args.target)
    output = Path(args.output)
    record = read_record(source)
    validate_record(record)
    fail(record["status"] in {"draft", "under-review"}, "only draft or under-review records may be ratified")
    fail(record["ratification"] is None, "record is already ratified")
    fail("execution_contract" in record, "ratification requires an execution_contract; classify control coverage first")
    fail(
        record["execution_contract"]["disposition"] != "unresolved",
        "cannot ratify an unresolved execution_contract; map controls or confirm no additional controls",
    )
    fail(
        args.confirm_execution_contract,
        "pass --confirm-execution-contract after reviewing the execution contract",
    )
    if "governance" in record:
        fail(bool(args.ratifier_domain), "governed records require --ratifier-domain")
    fail(not (args.sign_key and args.signature_ref), "use either --sign-key or --signature-ref, not both")
    registry = active_registry(args.registry, assessment_time(None))[1] if args.registry else None
    policy = (registry or {}).get("ratification_policy")
    if policy:
        fail(
            policy["identity"] != "entra" or args.verify_identity == "entra",
            "the registry's ratification policy requires --verify-identity entra",
        )
        fail(
            policy["signature"] != "required" or bool(args.sign_key),
            "the registry's ratification policy requires --sign-key <Key Vault key id>",
        )
        fail(
            not args.sign_key or args.sign_key in {key["kid"] for key in policy["signing_keys"]},
            "--sign-key is not pinned in the registry's signing_keys",
        )
    record["status"] = "ratified"
    record["ratification"] = None
    digest = fingerprint(record)
    record["ratification"] = {
        "status": "ratified",
        "timestamp": args.timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "confirmed_by": args.confirmed_by,
        "authority_role": args.authority_role,
        "approval_meaning": args.approval_meaning,
        "record_fingerprint": digest,
        "context_fingerprint": args.context_fingerprint,
        "accepted_warnings": args.accepted_warning,
        "signature_ref": args.signature_ref,
    }
    if args.ratifier_domain:
        record["ratification"]["ratifier_domain"] = args.ratifier_domain
    if args.verify_identity == "entra":
        record["ratification"]["identity"] = entra_identity(
            args.confirmed_by, args.ratifier_domain, registry
        )
    validate_record(record, require_ratified=True)
    if args.sign_key:
        record["ratification"]["signature_ref"] = signing.sign(
            signing.signing_input(digest, record["ratification"]),
            args.sign_key,
            lambda kid, value: graph.keyvault_sign(kid, value),
        )
        validate_record(record, require_ratified=True)
    if registry:
        entry = {"record_fingerprint": digest, "ratification": record["ratification"]}
        problems = policy_problems(entry, registry)
        fail(not problems, "ratification would not satisfy the registry policy: " + "; ".join(problems))
    atomic_create(output, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({
        "output": str(output),
        "fingerprint": digest,
        "execution_contract": record["execution_contract"],
        "identity": record["ratification"].get("identity"),
        "signed": bool(args.sign_key),
    }))
    return 0


def entra_identity(confirmed_by: str, ratifier_domain: str | None, registry: dict[str, Any] | None) -> dict[str, Any]:
    """Prove the ratifier is the signed-in Entra user and, if required, in the domain's ratifier group."""
    client = graph.SharePointClient()
    me = client.me()
    fail(
        normalize_text(me.get("userPrincipalName", "")) == normalize_text(confirmed_by),
        f"--confirmed-by must be the signed-in Entra user ({me.get('userPrincipalName')})",
    )
    group = None
    if registry:
        groups = ratifier_groups(registry)
        domain = normalize_text(ratifier_domain or "")
        fail(domain in groups, f"--ratifier-domain {ratifier_domain} is not a registered authority or court")
        group = groups[domain]
        if group:
            fail(group in client.member_of([group]), f"the ratifier is not in the {ratifier_domain} ratifier group")
    return {
        "provider": "entra",
        "tenant_id": client.organization_id() or "unknown",
        "object_id": me["id"],
        "user_principal_name": me["userPrincipalName"],
        "group_id": group,
        "verified_at": utc_now(),
    }


# --- Federated sources: pull, discover, publish -------------------------------------------


def is_local_source(source: str) -> bool:
    return source.startswith("file://") or not re.match(r"^[a-z][a-z0-9+.-]*://", source)


def local_path(source: str) -> Path:
    if source.startswith("file://"):
        return Path(urllib.parse.unquote(urllib.parse.urlparse(source).path))
    return Path(source)


def list_source(source: str, client_factory) -> list[dict[str, Any]]:
    """Return {name, uri, etag, fetch} for each JSON file in a registered source folder."""
    if is_local_source(source):
        folder = local_path(source)
        fail(folder.is_dir(), f"source folder not found: {source}")
        return [
            {"name": path.name, "uri": f"{source.rstrip('/')}/{path.name}", "etag": None, "fetch": path.read_bytes, "label": None}
            for path in sorted(folder.glob("*.json"))
            if not path.name.endswith(".source.json")
        ]
    client = client_factory()
    return [
        {
            "name": item.name,
            "uri": item.web_url,
            "etag": item.etag,
            "fetch": (lambda item=item: client.download(item)),
            "label": (lambda item=item: client.retention_label(item.drive_id, item.item_id)),
        }
        for item in client.list_json(source)
    ]


def record_label_problem(record: dict[str, Any], registry: dict[str, Any], label_reader) -> str | None:
    """A governed record from SharePoint must carry the registry's Purview record label."""
    required = (registry.get("ratification_policy") or {}).get("record_label")
    if not required or not record.get("governance") or label_reader is None:
        return None
    label = label_reader()
    if not label:
        return f"source carries no Purview retention label; the ratification policy requires {required!r}"
    if label["name"] != required:
        return f"source is labelled {label['name']!r}; the ratification policy requires {required!r}"
    return None


def imported_sidecars(root: Path) -> dict[tuple[str, str], tuple[Path, dict[str, Any]]]:
    found: dict[tuple[str, str], tuple[Path, dict[str, Any]]] = {}
    if root.is_dir():
        for path in root.rglob("*.source.json"):
            try:
                metadata = read_record(path)
            except DecisionRecordError:
                continue
            if metadata.get("schema_version") == SOURCE_SCHEMA_VERSION:
                found[(metadata["record_id"], str(metadata["record_version"]))] = (path, metadata)
    return found


def pull_sources(
    *,
    registry_targets: list[str],
    destination: Path,
    sources: list[str],
    authorities: list[str],
    as_of: datetime,
    confirm_scope: bool,
    accept_authority: bool,
    acceptance_basis: str | None,
    accepted_by: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    _, registry, _ = active_registry(registry_targets, as_of)
    registered = [
        (authority["domain"], prefix)
        for authority in registry["authorities"]
        if not authorities or authority["domain"] in authorities
        for prefix in authority["sources"]
    ]
    selected = sources or [prefix for _, prefix in registered]
    for source in selected:
        fail(
            any(under_source(source, prefix) for _, prefix in registered),
            f"{source} is not a registered source in the meta-spine",
        )
    clients: dict[str, graph.SharePointClient] = {}

    def client() -> graph.SharePointClient:
        clients.setdefault("graph", graph.SharePointClient())
        return clients["graph"]

    existing = imported_sidecars(destination)
    imported_root = destination.resolve()
    local: dict[str, Path] = {}
    for path in discover_json_files(registry_targets):
        if imported_root in path.parents:
            continue
        try:
            found = read_record(path)
        except DecisionRecordError:
            continue
        if isinstance(found, dict) and isinstance(found.get("record_id"), str):
            local[found["record_id"]] = path
    pending: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    retrieved_at = utc_now()
    for source in selected:
        try:
            files = list_source(source, client)
        except (graph.RemoteError, DecisionRecordError) as exc:
            errors.append({"source": source, "error": str(exc)})
            continue
        for item in files:
            outcome: dict[str, Any] = {"source_uri": item["uri"]}
            try:
                raw = item["fetch"]()
                record = load_json_bytes(raw)
                if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
                    results.append({**outcome, "status": "skipped", "reason": "not an ADRP decision record"})
                    continue
                validate_record(record)
                outcome.update(decision_id=record["decision_id"], record_version=record["record_version"])
                label_problem = record_label_problem(record, registry, item["label"])
                if label_problem:
                    results.append({**outcome, "status": "rejected", "reason": label_problem})
                    continue
                if record["record_id"] in local:
                    # Already held locally, such as the committed meta-spine; a second copy would duplicate it.
                    results.append({**outcome, "status": "unchanged", "reason": f"already present at {local[record['record_id']]}"})
                    continue
                digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
                known = existing.get((record["record_id"], str(record["record_version"])))
                if known and not known[0].with_name(known[0].name.replace(".source.json", ".json")).exists():
                    # A sidecar left behind by an interrupted import: discard it and import again.
                    if not dry_run:
                        known[0].unlink(missing_ok=True)
                    known = None
                if known:
                    sidecar_path, metadata = known
                    if metadata["source_digest"] != digest:
                        results.append({**outcome, "status": "conflict", "reason": "source bytes changed for an immutable version; publish a new record_version"})
                        continue
                    if not dry_run:
                        metadata["last_checked_at"] = retrieved_at
                        metadata["source_etag"] = item["etag"] or metadata["source_etag"]
                        validate_source_metadata(metadata)
                        atomic_write(sidecar_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
                    results.append({**outcome, "status": "unchanged", "local_disposition": metadata["local_disposition"]})
                    continue
                version = f"v{record['record_version']:03d}"
                snapshot = destination / record["decision_id"] / f"{version}.json"
                if snapshot.exists():
                    results.append({**outcome, "status": "conflict", "reason": f"{snapshot} already holds another record"})
                    continue
                results.append(outcome)
                pending.append({"outcome": outcome, "item": item, "raw": raw, "record": record, "snapshot": snapshot})
            except (graph.RemoteError, DecisionRecordError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                results.append({**outcome, "status": "rejected", "reason": str(exc)})
    # New records are judged together with the rest of this batch, so a record whose
    # ancestor arrives in the same pull has the same standing whatever the source order.
    with tempfile.TemporaryDirectory(prefix=".adrp-pull-") as temporary:
        staged: dict[int, Path] = {}
        for index, entry in enumerate(pending):
            if (entry["record"].get("governance") or {}).get("kind") != "meta-spine":
                staged[index] = Path(temporary) / "batch" / f"{index}.json"
                staged[index].parent.mkdir(exist_ok=True)
                staged[index].write_bytes(entry["raw"])
        for index, entry in enumerate(pending):
            outcome, item = entry["outcome"], entry["item"]
            snapshot = entry["snapshot"]
            version = snapshot.stem
            companions = [str(path) for other, path in staged.items() if other != index]
            candidate = Path(temporary) / "candidate" / (Path(item["name"]).name or "record.json")
            candidate.parent.mkdir(exist_ok=True)
            candidate.write_bytes(entry["raw"])
            try:
                imported = perform_import(
                    raw=entry["raw"],
                    candidate=candidate,
                    snapshot=snapshot,
                    metadata_path=snapshot.with_name(f"{version}.source.json"),
                    source_uri=item["uri"],
                    source_etag=item["etag"],
                    retrieved_at=retrieved_at,
                    as_of=as_of,
                    registry=registry_targets,
                    confirm_scope=confirm_scope,
                    accept_authority=accept_authority,
                    acceptance_basis=acceptance_basis,
                    accepted_by=accepted_by,
                    dry_run=dry_run,
                    companions=companions,
                )
                outcome.update(status="would_import" if dry_run else "imported", **imported)
            except (DecisionRecordError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                outcome.update(status="rejected", reason=str(exc))
            finally:
                candidate.unlink(missing_ok=True)
                # Once written, the record is part of the registry set; don't count it twice.
                # A rejected record must not lend standing to the rest of the batch.
                if (not dry_run or outcome["status"] == "rejected") and index in staged:
                    staged.pop(index).unlink(missing_ok=True)
    summary: dict[str, int] = {}
    for item in results:
        summary[item["status"]] = summary.get(item["status"], 0) + 1
    return {
        "schema_version": "adrp-pull/v1",
        "retrieved_at": retrieved_at,
        "dry_run": dry_run,
        "sources": selected,
        "results": results,
        "errors": errors,
        "summary": summary,
    }


def pull_command(args: argparse.Namespace) -> int:
    result = pull_sources(
        registry_targets=args.registry,
        destination=Path(args.destination),
        sources=args.source,
        authorities=args.authority,
        as_of=assessment_time(args.as_of),
        confirm_scope=args.confirm_scope,
        accept_authority=args.accept_authority,
        acceptance_basis=args.acceptance_basis,
        accepted_by=args.accepted_by,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    failed = result["errors"] or any(item["status"] in {"conflict", "rejected"} for item in result["results"])
    return 1 if failed else 0


def candidate_urls(values: list[Any]) -> list[dict[str, Any]]:
    """Accept plain URLs or search hits from Work IQ / M365 MCP ({url|webUrl, title|name})."""
    candidates: list[dict[str, Any]] = []
    for value in values:
        if isinstance(value, str):
            candidates.append({"url": value, "title": None})
        elif isinstance(value, dict):
            url = value.get("url") or value.get("webUrl") or value.get("web_url") or value.get("link")
            if isinstance(url, str):
                candidates.append({"url": url, "title": value.get("title") or value.get("name")})
    return candidates


def discover(registry_targets: list[str], values: list[Any], as_of: datetime) -> dict[str, Any]:
    """Classify discovery hits against the registry. Discovery never creates Intent."""
    _, registry, resolution = active_registry(registry_targets, as_of)
    imported = {
        canonical_location(metadata["source_uri"]): metadata["local_disposition"]
        for target in registry_targets
        for _, metadata in imported_sidecars(Path(target)).values()
    }
    results = []
    for candidate in candidate_urls(values):
        url = candidate["url"]
        matches = [
            (len(prefix), authority["domain"], prefix)
            for authority in registry["authorities"]
            for prefix in authority["sources"]
            if under_source(url, prefix)
        ]
        if not matches:
            results.append({**candidate, "status": "unregistered", "reason": "not under a registered source; it cannot become Intent"})
            continue
        _, domain, prefix = max(matches)
        if canonical_location(url) in imported:
            results.append({**candidate, "status": "already_imported", "authority": domain, "local_disposition": imported[canonical_location(url)]})
            continue
        path = urllib.parse.urlsplit(url).path or url
        folder = url.rsplit("/", 1)[0] if path.lower().endswith(".json") else url
        results.append(
            {
                **candidate,
                "status": "registered_candidate",
                "authority": domain,
                "registered_source": prefix,
                "next": f'adrp pull --registry {" --registry ".join(registry_targets)} --source "{folder}" --dry-run',
            }
        )
    return {
        "schema_version": "adrp-discovery/v1",
        "registry": resolution["governance"]["registry"],
        "candidates": results,
        "note": "Discovery results are leads, not Intent. Only pulled, standing-checked, accepted snapshots resolve.",
    }


def discover_command(args: argparse.Namespace) -> int:
    values: list[Any] = list(args.candidate)
    if args.candidates_file:
        loaded = read_json_value(Path(args.candidates_file))
        values.extend(loaded if isinstance(loaded, list) else loaded.get("results") or loaded.get("value") or [])
    fail(values, "pass --candidate URLs or --candidates-file")
    print(json.dumps(discover(args.registry, values, assessment_time(args.as_of)), ensure_ascii=False, indent=2))
    return 0


def read_json_value(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DecisionRecordError(f"cannot read JSON from {path}: {exc}") from exc


def publish_command(args: argparse.Namespace) -> int:
    target = Path(args.target)
    record, raw = read_record_bytes(target)
    validate_record(record, require_ratified=True)
    spine, registry, _ = active_registry(args.registry, assessment_time(None))
    governance = record.get("governance")
    fail(governance is not None, "only governed records can be published to a registered source")
    authority = next((item for item in registry["authorities"] if item["domain"] == governance["authority_domain"]), None)
    fail(authority is not None, f"{governance['authority_domain']} is not registered in {spine['decision_id']}")
    folder = args.to or next((prefix for prefix in authority["sources"] if not is_local_source(prefix)), None)
    fail(bool(folder), "no SharePoint source registered for this authority; pass --to")
    fail(any(under_source(folder, prefix) for prefix in authority["sources"]), f"{folder} is not a registered source for {authority['domain']}")
    problems = policy_problems({"record_fingerprint": fingerprint(record), "ratification": record["ratification"]}, registry)
    fail(not problems, "record does not satisfy the registry ratification policy: " + "; ".join(problems))
    label = args.label or (registry.get("ratification_policy") or {}).get("record_label")
    name = f"{record['decision_id']}.v{record['record_version']:03d}.json"
    result: dict[str, Any] = {"folder": folder, "name": name, "record_label": label, "dry_run": args.dry_run}
    if not args.dry_run:
        client = graph.SharePointClient()
        item = client.upload(folder, name, raw)
        result.update(web_url=item.get("webUrl"), etag=item.get("eTag"))
        if label:
            try:
                client.apply_retention_label(item["parentReference"]["driveId"], item["id"], label)
            except graph.RemoteError as exc:
                raise DecisionRecordError(
                    f"uploaded {item.get('webUrl')} but could not apply retention label {label!r}: {exc}. "
                    "Apply the label in SharePoint or fix the label name; the upload is immutable and was not removed."
                ) from exc
            result["label_applied"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


# --- Signatures ---------------------------------------------------------------------------


def keys_export_command(args: argparse.Namespace) -> int:
    print(json.dumps(signing.public_jwk(graph.keyvault_key(args.key_id)), indent=2))
    return 0


def verify_signatures_command(args: argparse.Namespace) -> int:
    _, registry, _ = active_registry(args.registry, assessment_time(args.as_of))
    policy = registry.get("ratification_policy") or {}
    keys = policy.get("signing_keys", [])
    required_signature = policy.get("signature") == "required"
    results = []
    for path in discover_json_files(args.target):
        try:
            record = read_record(path)
        except DecisionRecordError:
            continue
        if record.get("schema_version") != SCHEMA_VERSION or not record.get("ratification"):
            continue
        reference = record["ratification"].get("signature_ref")
        if not reference:
            required = required_signature and "governance" in record
            results.append({"path": str(path), "decision_id": record["decision_id"], "status": "missing" if required else "unsigned"})
            continue
        try:
            kid = signing.verify(reference, signing.signing_input(fingerprint(record), record["ratification"]), keys)
            results.append({"path": str(path), "decision_id": record["decision_id"], "status": "valid", "kid": kid})
        except signing.SignatureError as exc:
            results.append({"path": str(path), "decision_id": record["decision_id"], "status": "invalid", "reason": str(exc)})
    print(json.dumps({"schema_version": "adrp-signatures/v1", "results": results}, ensure_ascii=False, indent=2))
    return 1 if any(item["status"] in {"invalid", "missing"} for item in results) else 0


# --- Resolution service -------------------------------------------------------------------


def autonomy_checker(decisions: list[str], recorder: "telemetry.Recorder | None" = None):
    """Answer one autonomy question now and record it; shared by MCP, Invocations and AuthZEN."""

    def check(action: str, scope: str, *, via: str = "adrp_autonomy", actor: str | None = None) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        try:
            result = evaluate_autonomy(decisions, scope, action, assessment_time(None))
        except Exception as exc:
            if recorder:
                recorder.emit({"event": "check", "status": "error", "tool": via, "action": action,
                               "scope": scope, "error": str(exc)[:500], "agent": "adrp serve",
                               **({"actor": actor} if actor else {})})
            raise
        result["answer_id"] = str(uuid.uuid4())
        if recorder:
            from adrp.guard import cited

            decisions_cited, records = cited(result)
            recorder.emit({
                "event": "check",
                "status": "error" if result["resolution_errors"] else "answered",
                "tool": via,
                "agent": "adrp serve",
                **({"actor": actor} if actor else {}),
                "answer_id": result["answer_id"],
                "action": action,
                "scope": scope,
                "outcome": result["outcome"],
                "decisions": decisions_cited,
                "records": records,
                "result_sha256": telemetry.digest(result),
                "duration_ms": round((datetime.now(timezone.utc) - started).total_seconds() * 1000, 1),
            })
        return result

    return check


def service_tools(decisions: list[str], recorder: "telemetry.Recorder | None" = None) -> dict[str, server.Tool]:
    def moment(arguments: dict[str, Any]) -> datetime:
        try:
            return assessment_time(arguments.get("as_of"))
        except DecisionRecordError as exc:
            raise server.ToolError(str(exc)) from exc

    def scope_of(arguments: dict[str, Any]) -> str:
        scope = arguments.get("scope")
        if not isinstance(scope, str) or not scope.strip():
            raise server.ToolError("scope must be non-empty text")
        return scope

    def labelled(result: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        if arguments.get("as_of") is not None:
            result["hypothetical"] = True  # not what applies now
        return result

    def resolve_tool(arguments: dict[str, Any]) -> Any:
        return labelled(resolve_records(decisions, as_of=moment(arguments), scopes=[scope_of(arguments)]), arguments)

    def autonomy_tool(arguments: dict[str, Any]) -> Any:
        # Permission is always answered for now; a chosen moment could step around a NEVER.
        if "as_of" in arguments:
            raise server.ToolError("adrp_autonomy answers for the current moment only; use adrp_resolve with as_of to explore")
        action = arguments.get("action")
        if not isinstance(action, str) or not action.strip():
            raise server.ToolError("action must be non-empty text")
        return check(action, scope_of(arguments))

    check = autonomy_checker(decisions, recorder)

    def report_tool(arguments: dict[str, Any]) -> Any:
        answer_id = arguments.get("answer_id")
        status = arguments.get("status")
        if not isinstance(answer_id, str) or not answer_id.strip():
            raise server.ToolError("answer_id must be the answer_id returned by adrp_autonomy")
        if status not in REPORT_STATUSES:
            raise server.ToolError(f"status must be one of {', '.join(REPORT_STATUSES)}")
        if recorder is None or not recorder.active:
            raise server.ToolError("this server records no telemetry; the report was not kept")
        from adrp.guard import report_event

        event = report_event(
            recorder,
            answer_id=answer_id,
            status=status,
            detail=str(arguments.get("detail") or "")[:1000] or None,
            agent=str(arguments.get("agent") or "") or None,
            action=str(arguments.get("action") or "") or None,
            target=str(arguments.get("target") or "") or None,
        )
        return {"recorded": True, "self_reported": True, "time": event["time"]}

    def registry_tool(arguments: dict[str, Any]) -> Any:
        spine, registry, _ = active_registry(decisions, moment(arguments))
        policy = registry.get("ratification_policy")
        return labelled({
            "registry": spine["decision_id"],
            "record_fingerprint": spine["record_fingerprint"],
            "enumerated_topic_mode": registry["enumerated_topic_mode"],
            "court_domain": registry["court_domain"],
            "authorities": [
                {key: item[key] for key in ("domain", "altitude", "topics", "sources")}
                for item in registry["authorities"]
            ],
            "ratification_policy": (
                {"identity": policy["identity"], "signature": policy["signature"], "record_label": policy["record_label"],
                 "signing_kids": [key["kid"] for key in policy["signing_keys"]]}
                if policy else None
            ),
        }, arguments)

    def discover_tool(arguments: dict[str, Any]) -> Any:
        candidates = arguments.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise server.ToolError("candidates must be a non-empty array of URLs or search hits")
        return discover(decisions, candidates, moment(arguments))

    as_of = {"type": "string", "description": "Optional ISO 8601 moment; defaults to now."}
    scope = {"type": "string", "description": "Exact scope, for example 'production deployments'."}
    return {
        tool.name: tool
        for tool in [
            server.Tool(
                "adrp_resolve",
                "Resolve the ratified ADRP Intent that applies to a scope, with exclusions, warnings and per-topic control.",
                {"type": "object", "properties": {"scope": scope, "as_of": as_of}, "required": ["scope"], "additionalProperties": False},
                resolve_tool,
            ),
            server.Tool(
                "adrp_autonomy",
                "Decide whether an agent may take an action: NEVER, ALWAYS_ASK, PROCEED or UNRESOLVED.",
                {
                    "type": "object",
                    "properties": {"scope": scope, "action": {"type": "string", "description": "The proposed action, in plain words."}},
                    "required": ["scope", "action"],
                    "additionalProperties": False,
                },
                autonomy_tool,
            ),
            server.Tool(
                "adrp_registry",
                "Describe the active meta-spine: authorities, enumerated topics, registered sources and ratification policy.",
                {"type": "object", "properties": {"as_of": as_of}, "additionalProperties": False},
                registry_tool,
            ),
            server.Tool(
                "adrp_discover",
                "Classify candidate document URLs (for example Work IQ or M365 MCP search hits) against the registry. Never creates Intent.",
                {
                    "type": "object",
                    "properties": {
                        "candidates": {"type": "array", "items": {"type": ["string", "object"]}, "minItems": 1},
                        "as_of": as_of,
                    },
                    "required": ["candidates"],
                    "additionalProperties": False,
                },
                discover_tool,
            ),
            server.Tool(
                "adrp_report",
                "After acting on an adrp_autonomy answer, report what happened: executed, declined, failed, "
                "awaiting_approval or not_done. Recorded as self-reported evidence.",
                {
                    "type": "object",
                    "properties": {
                        "answer_id": {"type": "string", "description": "The answer_id from adrp_autonomy."},
                        "status": {"type": "string", "enum": list(REPORT_STATUSES)},
                        "detail": {"type": "string", "description": "What was done or why not, in one sentence."},
                        "action": {"type": "string"},
                        "target": {"type": "string", "description": "What the action was applied to, if anything."},
                        "agent": {"type": "string", "description": "The reporting agent's name."},
                    },
                    "required": ["answer_id", "status"],
                    "additionalProperties": False,
                },
                report_tool,
                read_only=False,
            ),
        ]
    }


REPORT_STATUSES = ("executed", "declined", "failed", "awaiting_approval", "not_done")


def decision_targets(args: argparse.Namespace) -> list[str]:
    targets = args.decisions or [value for value in os.environ.get("ADRP_DECISIONS", "").split(os.pathsep) if value]
    return targets or [".github/decisions"]


def serve_command(args: argparse.Namespace) -> int:
    decisions = decision_targets(args)
    if args.pull_every is not None:
        fail(args.pull_every >= 60, "--pull-every must be at least 60 seconds")
        fail(bool(args.registry_destination), "--pull-every requires --pull-destination")
        destination = Path(args.registry_destination).resolve()
        fail(
            any(destination.is_relative_to(Path(target).resolve()) for target in decisions),
            "--pull-destination must be inside one of the --decisions paths, or pulled records are never served",
        )

        def refresh() -> None:
            while True:
                try:
                    result = pull_sources(
                        registry_targets=decisions,
                        destination=Path(args.registry_destination),
                        sources=[],
                        authorities=[],
                        as_of=assessment_time(None),
                        confirm_scope=args.confirm_scope,
                        accept_authority=args.accept_authority,
                        acceptance_basis=args.acceptance_basis,
                        accepted_by=args.accepted_by,
                        dry_run=False,
                    )
                    sys.stderr.write(f"adrp pull: {json.dumps(result['summary'])}\n")
                    for error in result["errors"]:
                        sys.stderr.write(f"adrp pull error: {error['source']}: {error['error'][:500]}\n")
                except Exception as exc:  # keep serving the last good snapshot set
                    sys.stderr.write(f"adrp pull failed: {exc}\n")
                threading.Event().wait(args.pull_every)

        threading.Thread(target=refresh, daemon=True).start()
    def ready() -> tuple[bool, str]:
        missing = [target for target in decisions if not Path(target).exists()]
        if missing:
            return False, "decision paths not found: " + ", ".join(missing)
        if not discover_json_files(decisions):
            return False, "no decision records to serve"
        return True, f"{len(decisions)} decision path(s)"

    recorder = telemetry.Recorder.from_env(ledger=args.ledger)
    from adrp import engines

    acs = routes = None
    try:
        if args.acs_policies:
            policies = engines.load_acs_policies(args.acs_policies)
            acs = engines.AcsService(policies, lambda action, scope: evaluate_autonomy(decisions, scope, action, assessment_time(None)))
        if args.authzen_routes:
            routes = engines.load_authzen_routes(args.authzen_routes)
    except engines.EngineError as exc:
        raise DecisionRecordError(str(exc)) from exc
    server.serve_http(
        service_tools(decisions, recorder), host=args.host, port=args.port, server_name="adrp", version=VERSION, ready=ready,
        check=autonomy_checker(decisions, recorder), acs=acs, routes=routes,
    )
    return 0


def acs_command(args: argparse.Namespace) -> int:
    from adrp import engines

    decisions = decision_targets(args)
    try:
        service = engines.AcsService(
            engines.load_acs_policies(args.policies),
            lambda action, scope: evaluate_autonomy(decisions, scope, action, assessment_time(None)),
        )
    except engines.EngineError as exc:
        raise DecisionRecordError(str(exc)) from exc
    body = service.envelope(args.tenant, args.policy)
    fail(body is not None, f"no policy {args.tenant}/{args.policy} in {args.policies}")
    print(json.dumps(json.loads(body), ensure_ascii=False, indent=2))
    return 0


def mcp_command(args: argparse.Namespace) -> int:
    recorder = telemetry.Recorder.from_env(ledger=args.ledger, stderr=os.environ.get("ADRP_TELEMETRY_STDERR") == "1")
    server.serve_stdio(service_tools(decision_targets(args), recorder), server_name="adrp", version=VERSION)
    return 0


def guard_command(args: argparse.Namespace) -> int:
    from adrp.guard import Approval, ApprovalRequired, Blocked, Guard, GuardUnavailable
    import subprocess

    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    fail(args.check_only or bool(command), "give a command after --, or use --check-only")
    fail(not (args.endpoint and args.decisions), "use either --decisions or --endpoint, not both")
    recorder = telemetry.Recorder.from_env(ledger=args.ledger, stderr=False)
    fail(bool(recorder.ledger or recorder.otlp_endpoint), "give --ledger (or set $ADRP_LEDGER or an OTLP endpoint) so the result is kept")
    guard = Guard(
        decisions=None if args.endpoint else decision_targets(args),
        endpoint=args.endpoint,
        api_key=os.environ.get(args.api_key_env) if args.endpoint else None,
        recorder=recorder,
        agent=args.agent,
        actor=args.actor,
    )
    context = {"target": args.target, "conversation_id": args.conversation_id}

    def report(answer: Any, status: str, code: int) -> int:
        summary = {"status": status}
        if answer is not None:
            summary.update(answer_id=answer.answer_id, outcome=answer.outcome, decisions=answer.decisions)
        print(f"adrp guard: {json.dumps(summary)}", file=sys.stderr)
        return code

    try:
        if args.check_only:
            answer = guard.check(args.action, args.scope, **context)
            print(json.dumps({**answer.raw, "answer_id": answer.answer_id}, ensure_ascii=False, indent=2))
            return {"PROCEED": 0, "NEVER": 3}.get(answer.outcome, 4)

        def execute() -> int:
            completed = subprocess.run(command)
            if completed.returncode != 0:
                raise RuntimeError(f"command exited with {completed.returncode}")
            return 0

        approve = (lambda _answer: Approval(True, args.approved_by, args.approval_ref)) if args.approved_by else None
        guard.run(args.action, args.scope, execute, approve=approve, **context)
        return 0
    except Blocked as exc:
        return report(exc.answer, "blocked", 3)
    except ApprovalRequired as exc:
        return report(exc.answer, "approval_required", 4)
    except GuardUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return report(None, "unavailable", 5)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def reconcile_command(args: argparse.Namespace) -> int:
    from datetime import timedelta

    from adrp.reconcile import load_observed, reconcile

    events = [event for path in args.ledger for event in telemetry.read_ledger(path)]
    action_map = json.loads(Path(args.action_map).read_text(encoding="utf-8")) if args.action_map else None
    fail(action_map is None or isinstance(action_map, dict), "--action-map must be a JSON object")
    try:
        observed = load_observed(args.observed, action_map)
    except (ValueError, KeyError) as exc:
        raise DecisionRecordError(str(exc)) from exc
    result = reconcile(events, observed, window=timedelta(minutes=args.window))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["problems"] else 0


def inspect_command(args: argparse.Namespace) -> int:
    result = inspect_record(
        Path(args.target),
        as_of=assessment_time(args.as_of),
        include_content=args.include_content,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def resolve_command(args: argparse.Namespace) -> int:
    result = resolve_records(
        args.target,
        as_of=assessment_time(args.as_of),
        scopes=args.scope,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["errors"] else 0


def evaluate_autonomy(targets: list[str], scope: str | list[str], action: str, as_of: datetime) -> dict[str, Any]:
    resolution = resolve_records(
        targets,
        as_of=as_of,
        scopes=[scope] if isinstance(scope, str) else scope,
    )
    matches: dict[str, list[dict[str, str]]] = {
        "never": [],
        "always_ask": [],
        "proceed": [],
    }
    for entry in resolution["active"]:
        for boundary in matches:
            for statement in entry["autonomy"][boundary]:
                if action_matches(action, statement, exact=boundary == "proceed"):
                    matches[boundary].append(
                        {
                            "decision_id": entry["decision_id"],
                            "record_id": entry["record_id"],
                            "record_fingerprint": entry["record_fingerprint"],
                            "statement": statement,
                        }
                    )

    if matches["never"]:
        outcome = "NEVER"
    elif matches["always_ask"]:
        outcome = "ALWAYS_ASK"
    elif matches["proceed"]:
        outcome = "PROCEED"
    else:
        outcome = "UNRESOLVED"

    # An unresolved conflict of laws cannot authorise autonomous action.
    contested = {
        topic["topic"]: set(topic["records"])
        for topic in resolution["governance"]["topics"]
        if topic["rule"] == "unresolved"
    }
    contested_ids = set().union(*contested.values()) if contested else set()
    escalations: list[str] = []
    if outcome == "PROCEED" and all(
        match["decision_id"] in contested_ids for match in matches["proceed"]
    ):
        escalations = sorted(
            topic
            for topic, members in contested.items()
            if any(match["decision_id"] in members for match in matches["proceed"])
        )
        outcome = "ALWAYS_ASK"

    if resolution["errors"] and outcome != "NEVER":
        outcome = "UNRESOLVED"
    result = {
        "schema_version": "adrp-autonomy/v1",
        "action": action,
        "outcome": outcome,
        "matches": matches,
        "escalated_topics": escalations,
        "resolution_summary": resolution["summary"],
        "resolution_warnings": resolution["warnings"],
        "resolution_errors": resolution["errors"],
    }
    return result


def autonomy_command(args: argparse.Namespace) -> int:
    result = evaluate_autonomy(args.target, args.scope, args.action, assessment_time(args.as_of))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["resolution_errors"] else 0


def graph_command(args: argparse.Namespace) -> int:
    files = discover_json_files(args.target)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    as_of = assessment_time(args.as_of)

    for path in files:
        try:
            value = read_record(path)
            if value.get("schema_version") != SCHEMA_VERSION:
                continue
            entry = inspect_record(path, as_of=as_of)
        except DecisionRecordError as exc:
            errors.append({"path": str(path), "error": str(exc)})
            continue
        nodes.append(
            {
                "decision_id": entry["decision_id"],
                "record_id": entry["record_id"],
                "record_version": entry["record_version"],
                "title": entry["title"],
                "status": entry["status"],
                "active": entry["active"],
                "path": entry["path"],
            }
        )
        relationships = entry["relationships"]
        for relationship in ("revises", "supersedes", "invalidates"):
            target = relationships[relationship]
            if target:
                edges.append(
                    {
                        "from": entry["decision_id"],
                        "to": target,
                        "type": relationship,
                    }
                )
        for relationship in ("implements", "depends_on"):
            for target in relationships[relationship]:
                edges.append(
                    {
                        "from": entry["decision_id"],
                        "to": target,
                        "type": relationship,
                    }
                )

    result = {
        "schema_version": "adrp-graph/v1",
        "nodes": sorted(
            nodes,
            key=lambda item: (
                item["decision_id"],
                item["record_version"],
                item["record_id"],
            ),
        ),
        "edges": sorted(
            edges,
            key=lambda item: (item["from"], item["type"], item["to"]),
        ),
        "errors": errors,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def verify_set_command(args: argparse.Namespace) -> int:
    files = discover_json_files(args.target)
    records: list[dict[str, Any]] = []
    sidecars: list[dict[str, Any]] = []
    skipped: list[str] = []
    errors: list[dict[str, str]] = []
    records_by_id: dict[str, list[dict[str, Any]]] = {}

    for path in files:
        try:
            value, raw = read_record_bytes(path)
            schema_version = value.get("schema_version")
            if schema_version == SCHEMA_VERSION:
                validate_record(
                    value,
                    require_ratified=args.require_ratified,
                )
                item = {
                    "path": str(path),
                    "decision_id": value["decision_id"],
                    "record_id": value["record_id"],
                    "record_version": value["record_version"],
                    "status": value["status"],
                    "record_fingerprint": fingerprint(value),
                    "source_digest": f"sha256:{hashlib.sha256(raw).hexdigest()}",
                }
                records.append(item)
                records_by_id.setdefault(value["record_id"], []).append(item)
            elif schema_version == SOURCE_SCHEMA_VERSION:
                validate_source_metadata(value)
                sidecars.append(
                    {
                        "path": str(path),
                        "decision_id": value["decision_id"],
                        "record_id": value["record_id"],
                        "local_disposition": value["local_disposition"],
                    }
                )
            else:
                skipped.append(str(path))
        except DecisionRecordError as exc:
            errors.append({"path": str(path), "error": str(exc)})

    for record_id, matching_records in records_by_id.items():
        immutable_records = [
            item
            for item in matching_records
            if item["status"] in {"ratified", "effective"}
        ]
        if len(immutable_records) > 1:
            errors.append(
                {
                    "path": ", ".join(item["path"] for item in immutable_records),
                    "error": f"duplicate immutable record_id in verified set: {record_id}",
                }
            )

    for sidecar in sidecars:
        matching_records = records_by_id.get(sidecar["record_id"], [])
        if not matching_records:
            errors.append(
                {
                    "path": sidecar["path"],
                    "error": "source sidecar has no matching record in the verified set",
                }
            )
            continue
        metadata = read_record(Path(sidecar["path"]))
        fingerprint_matches = [
            item
            for item in matching_records
            if item["record_fingerprint"] == metadata["record_fingerprint"]
        ]
        if not fingerprint_matches:
            errors.append(
                {
                    "path": sidecar["path"],
                    "error": "source sidecar fingerprint does not match its record",
                }
            )
            continue
        if not any(
            item["source_digest"] == metadata["source_digest"]
            for item in fingerprint_matches
        ):
            errors.append(
                {
                    "path": sidecar["path"],
                    "error": "source sidecar byte digest does not match its record",
                }
            )

    result = {
        "schema_version": "adrp-verification/v1",
        "valid": not errors,
        "records": records,
        "sidecars": sidecars,
        "skipped": skipped,
        "errors": errors,
        "summary": {
            "files_scanned": len(files),
            "records": len(records),
            "sidecars": len(sidecars),
            "skipped": len(skipped),
            "errors": len(errors),
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--version", action="version", version=f"adrp {VERSION}")
    commands = root.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="validate a canonical decision record")
    validate.add_argument("--target", required=True)
    validate.add_argument("--require-ratified", action="store_true")
    validate.set_defaults(handler=validate_command)

    validate_source = commands.add_parser(
        "validate-source", help="validate imported decision source metadata"
    )
    validate_source.add_argument("--target", required=True)
    validate_source.set_defaults(handler=validate_source_command)

    validate_quality = commands.add_parser(
        "validate-quality",
        help="validate a CAFE(S) source or intent quality assessment",
    )
    validate_quality.add_argument("--target", required=True)
    validate_quality.set_defaults(handler=validate_quality_command)

    assess = commands.add_parser(
        "assess", help="assess lifecycle and authority eligibility"
    )
    assess.add_argument("--target", required=True)
    assess.add_argument("--as-of")
    assess.set_defaults(handler=assess_command)

    import_record = commands.add_parser(
        "import", help="create a verbatim immutable snapshot and source sidecar"
    )
    import_record.add_argument("--target", required=True)
    import_record.add_argument("--snapshot", required=True)
    import_record.add_argument("--metadata-output", required=True)
    import_record.add_argument("--source-uri", required=True)
    import_record.add_argument("--source-etag")
    import_record.add_argument("--retrieved-at")
    import_record.add_argument("--as-of")
    import_record.add_argument("--confirm-scope", action="store_true")
    import_record.add_argument("--accept-authority", action="store_true")
    import_record.add_argument("--acceptance-basis")
    import_record.add_argument("--accepted-by")
    import_record.add_argument(
        "--registry",
        action="append",
        default=[],
        help="decision files or directories holding the active meta-spine and lineage; checks standing",
    )
    import_record.set_defaults(handler=import_command)

    check_source = commands.add_parser(
        "check-source", help="compare a refreshed source with an imported snapshot"
    )
    check_source.add_argument("--target", required=True)
    check_source.add_argument("--metadata", required=True)
    check_source.add_argument("--checked-at")
    check_source.add_argument("--source-etag")
    check_source.add_argument("--update-metadata", action="store_true")
    check_source.set_defaults(handler=check_source_command)

    new = commands.add_parser(
        "new",
        help="scaffold a valid, ratifiable draft record from the facts you have",
        description=(
            "Write a canonical ape-decision-record/v1 draft. Fields you do not supply are honest unknowns "
            "listed in gaps. Pass --control or --no-additional-controls to make the draft ratifiable, and "
            "--authority-status user-confirmed or authoritative so resolve treats the ratified record as active."
        ),
    )
    new.add_argument("--decision-id", required=True, help=f"stable identifier matching {DECISION_ID.pattern}")
    new.add_argument("--title", help="short title; defaults to the decision statement")
    new.add_argument("--statement", required=True, help="the decision as stated by its authority")
    new.add_argument("--scope", action="append", required=True, help="applicable scope (repeatable)")
    new.add_argument("--owner", help="decision owner or authority team")
    new.add_argument(
        "--authority-status",
        choices=sorted(AUTHORITY_STATUSES),
        default="unknown",
        help="standing of the decision; resolve needs authoritative or user-confirmed (default: unknown)",
    )
    new.add_argument("--proceed", action="append", default=[], help="action agents may take (repeatable)")
    new.add_argument("--always-ask", action="append", default=[], help="action needing a human (repeatable)")
    new.add_argument("--never", action="append", default=[], help="forbidden action (repeatable)")
    new.add_argument(
        "--control",
        action="append",
        default=[],
        metavar="GATE_ID:EVIDENCE_REQUIREMENT_ID",
        help="proposed blocking control requiring a passed result (repeatable)",
    )
    new.add_argument(
        "--no-additional-controls",
        metavar="BASIS",
        help="classify the contract as needing no additional controls, with this basis",
    )
    new.add_argument("--source-uri", help="literal location of the source of the decision")
    new.add_argument(
        "--revises",
        metavar="PATH",
        help="earlier version of the same decision: the draft becomes its next record_version, links to it "
        "through relationships.revises and keeps its governance block",
    )
    new.add_argument("--output", required=True, help="new file path; never overwritten")
    new.set_defaults(handler=new_command)

    digest = commands.add_parser("fingerprint", help="fingerprint the canonical decision payload")
    digest.add_argument("--target", required=True)
    digest.set_defaults(handler=fingerprint_command)

    render = commands.add_parser("render", help="render canonical JSON as Markdown")
    render.add_argument("--target", required=True)
    render.add_argument("--output")
    render.add_argument("--dry-run", action="store_true")
    render.add_argument("--allow-overwrite", action="store_true")
    render.set_defaults(handler=render_command)

    ratify = commands.add_parser("ratify", help="create an immutable ratified record version")
    ratify.add_argument("--target", required=True)
    ratify.add_argument("--output", required=True)
    ratify.add_argument("--confirmed-by", required=True)
    ratify.add_argument("--authority-role")
    ratify.add_argument("--approval-meaning", required=True)
    ratify.add_argument(
        "--context-fingerprint",
        required=True,
        help="the draft's fingerprint from `adrp fingerprint --target DRAFT`; proves you reviewed this exact draft",
    )
    ratify.add_argument(
        "--confirm-execution-contract",
        action="store_true",
        help="confirm the displayed, fingerprinted Intent-to-control mapping",
    )
    ratify.add_argument("--accepted-warning", action="append", default=[])
    ratify.add_argument("--signature-ref")
    ratify.add_argument(
        "--registry",
        action="append",
        default=[],
        help="decision paths holding the meta-spine; enforces its ratification policy and ratifier groups",
    )
    ratify.add_argument(
        "--verify-identity",
        choices=["entra"],
        help="prove --confirmed-by is the signed-in Entra user (Microsoft Graph) and in the domain's ratifier group",
    )
    ratify.add_argument("--sign-key", help="Azure Key Vault key id (kid) that signs the ratification")
    ratify.add_argument(
        "--ratifier-domain",
        help="authority domain of the ratifier; required for governance records and must differ from the proposing domain",
    )
    ratify.add_argument("--timestamp")
    ratify.set_defaults(handler=ratify_command)

    inspect = commands.add_parser(
        "inspect",
        help="validate and explain one record, including local import standing",
    )
    inspect.add_argument("target")
    inspect.add_argument("--as-of")
    inspect.add_argument("--include-content", action="store_true")
    inspect.set_defaults(handler=inspect_command)

    resolve = commands.add_parser(
        "resolve",
        help="resolve the active applicable record set from files or directories",
    )
    resolve.add_argument("target", nargs="+")
    resolve.add_argument("--scope", action="append", default=[])
    resolve.add_argument("--as-of")
    resolve.set_defaults(handler=resolve_command)

    autonomy = commands.add_parser(
        "autonomy",
        help="evaluate a proposed action against resolved autonomy boundaries",
    )
    autonomy.add_argument("target", nargs="+")
    autonomy.add_argument("--action", required=True)
    autonomy.add_argument("--scope", action="append", default=[])
    autonomy.add_argument("--as-of")
    autonomy.set_defaults(handler=autonomy_command)

    graph = commands.add_parser(
        "graph",
        help="emit decision relationship nodes and edges",
    )
    graph.add_argument("target", nargs="+")
    graph.add_argument("--as-of")
    graph.set_defaults(handler=graph_command)

    verify_set = commands.add_parser(
        "verify-set",
        help="validate every ADRP record and source sidecar in a set",
    )
    verify_set.add_argument("target", nargs="+")
    verify_set.add_argument("--require-ratified", action="store_true")
    verify_set.set_defaults(handler=verify_set_command)

    pull = commands.add_parser(
        "pull", help="fetch exact records from registered sources (SharePoint via Microsoft Graph, or file://) and import them"
    )
    pull.add_argument("--registry", action="append", required=True, help="decision paths holding the active meta-spine")
    pull.add_argument("--destination", default=".github/decisions/imported", help="folder for verbatim snapshots and sidecars")
    pull.add_argument("--source", action="append", default=[], help="a registered source folder; defaults to all")
    pull.add_argument("--authority", action="append", default=[], help="limit to registered authority domains")
    pull.add_argument("--as-of")
    pull.add_argument("--dry-run", action="store_true")
    pull.add_argument("--confirm-scope", action="store_true")
    pull.add_argument("--accept-authority", action="store_true")
    pull.add_argument("--acceptance-basis")
    pull.add_argument("--accepted-by")
    pull.set_defaults(handler=pull_command)

    discover_parser = commands.add_parser(
        "discover", help="classify Work IQ or M365 MCP search hits against the registry; never creates Intent"
    )
    discover_parser.add_argument("--registry", action="append", required=True)
    discover_parser.add_argument("--candidate", action="append", default=[])
    discover_parser.add_argument("--candidates-file", help="JSON list of URLs or search hits")
    discover_parser.add_argument("--as-of")
    discover_parser.set_defaults(handler=discover_command)

    publish = commands.add_parser(
        "publish", help="upload a ratified governed record to its authority's SharePoint source and apply the record label"
    )
    publish.add_argument("--target", required=True)
    publish.add_argument("--registry", action="append", required=True)
    publish.add_argument("--to", help="registered SharePoint folder URL; defaults to the authority's first")
    publish.add_argument("--label", help="Purview retention label; defaults to the registry's record_label")
    publish.add_argument("--dry-run", action="store_true")
    publish.set_defaults(handler=publish_command)

    keys = commands.add_parser("keys", help="manage signing keys")
    key_commands = keys.add_subparsers(dest="keys_command", required=True)
    export = key_commands.add_parser("export", help="print the public JWK of an Azure Key Vault key for the registry")
    export.add_argument("--key-id", required=True)
    export.set_defaults(handler=keys_export_command)

    verify_signatures = commands.add_parser(
        "verify-signatures", help="verify ratification signatures offline against the registry's pinned keys"
    )
    verify_signatures.add_argument("target", nargs="+")
    verify_signatures.add_argument("--registry", action="append", required=True)
    verify_signatures.add_argument("--as-of")
    verify_signatures.set_defaults(handler=verify_signatures_command)

    serve = commands.add_parser(
        "serve", help="serve resolution over HTTP: Foundry hosted-agent contract (/invocations) and MCP (/mcp)"
    )
    serve.add_argument("--decisions", action="append", default=[], help="decision paths; default $ADRP_DECISIONS or .github/decisions")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8088)
    env = os.environ.get
    serve.add_argument("--pull-every", type=int, default=env("ADRP_PULL_EVERY"),
                       help="seconds between pulls from registered sources (at least 60); default $ADRP_PULL_EVERY")
    serve.add_argument("--pull-destination", dest="registry_destination", default=env("ADRP_PULL_DESTINATION"))
    serve.add_argument("--confirm-scope", action="store_true", default=env("ADRP_PULL_CONFIRM_SCOPE") == "1")
    serve.add_argument("--accept-authority", action="store_true", default=env("ADRP_PULL_ACCEPT_AUTHORITY") == "1")
    serve.add_argument("--acceptance-basis", default=env("ADRP_PULL_ACCEPTANCE_BASIS"))
    serve.add_argument("--accepted-by", default=env("ADRP_PULL_ACCEPTED_BY"))
    serve.add_argument("--ledger", help="also append guard events to this JSONL file; default $ADRP_LEDGER")
    serve.add_argument("--acs-policies", default=env("ADRP_ACS_POLICIES"),
                       help="tool-to-action map; serves ACS remote policies at /v1/tenants/{tenant}/policies/{policy}")
    serve.add_argument("--authzen-routes", default=env("ADRP_AUTHZEN_ROUTES"),
                       help="API gateway route map: 'METHOD /route' to governed action, for AuthZEN gateway PEPs")
    serve.set_defaults(handler=serve_command)

    acs_parser = commands.add_parser(
        "acs", help="compile ratified Intent for an agent's tools into an Agent Control Specification remote policy"
    )
    acs_parser.add_argument("--decisions", action="append", default=[], help="decision paths; default $ADRP_DECISIONS or .github/decisions")
    acs_parser.add_argument("--policies", required=True, help="tool-to-action map (see docs/POLICY_ENGINES.md)")
    acs_parser.add_argument("--tenant", required=True)
    acs_parser.add_argument("--policy", required=True)
    acs_parser.set_defaults(handler=acs_command)

    mcp = commands.add_parser("mcp", help="serve the read-only resolution tools as a stdio MCP server")
    mcp.add_argument("--decisions", action="append", default=[])
    mcp.add_argument("--ledger", help="append guard events to this JSONL file; default $ADRP_LEDGER")
    mcp.set_defaults(handler=mcp_command)

    guard_parser = commands.add_parser(
        "guard", help="run a command only if ratified Intent allows the action, and record what happened"
    )
    guard_parser.add_argument("--action", required=True, help="the governed action, in plain words")
    guard_parser.add_argument("--scope", required=True)
    guard_parser.add_argument("--decisions", action="append", default=[], help="local decision paths")
    guard_parser.add_argument("--endpoint", help="adrp serve URL ending in /mcp or /invocations, instead of local records")
    guard_parser.add_argument("--api-key-env", default="ADRP_SERVE_API_KEY", help="environment variable holding the API key")
    guard_parser.add_argument("--ledger", help="JSONL file for guard events; default $ADRP_LEDGER")
    guard_parser.add_argument("--target", help="what the action applies to, as the target system names it")
    guard_parser.add_argument("--agent", default=os.environ.get("ADRP_AGENT"))
    guard_parser.add_argument("--actor", default=os.environ.get("ADRP_ACTOR"))
    guard_parser.add_argument("--conversation-id")
    guard_parser.add_argument("--approved-by", help="who approved an ALWAYS_ASK or UNRESOLVED action")
    guard_parser.add_argument("--approval-ref", help="ticket, message or evidence reference for the approval")
    guard_parser.add_argument("--check-only", action="store_true", help="ask and record; run nothing")
    guard_parser.add_argument("command", nargs=argparse.REMAINDER, help="-- command to run when allowed")
    guard_parser.set_defaults(handler=guard_command)

    reconcile_parser = commands.add_parser(
        "reconcile", help="compare guard events with the target system's audit log: satisfied, ignored, omitted, broken"
    )
    reconcile_parser.add_argument("--ledger", action="append", required=True,
                                  help="guard events: JSONL ledgers, or saved adrp serve logs")
    reconcile_parser.add_argument("--observed", required=True,
                                  help="observed actions: a JSON list, or a Graph directoryAudits response")
    reconcile_parser.add_argument("--action-map", help="JSON object mapping audit activity names to governed actions")
    reconcile_parser.add_argument("--window", type=float, default=15.0, help="minutes after a check to look for the action")
    reconcile_parser.set_defaults(handler=reconcile_command)

    return root


def main() -> int:
    args = parser().parse_args()
    try:
        return args.handler(args)
    except (DecisionRecordError, graph.RemoteError, signing.SignatureError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
