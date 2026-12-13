import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any

from test_cli import draft_record


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "adrp" / "cli.py"
AS_OF = "2026-10-02T12:00:00Z"
SCOPE = "customer platform"


def spine(mode: str = "exclusive", court: str | None = None) -> dict[str, Any]:
    return {
        "kind": "meta-spine",
        "altitude": "organisation",
        "authority_domain": "board",
        "topics": [],
        "derives_from": [],
        "registry": {
            "enumerated_topic_mode": mode,
            "court_domain": court,
            "authorities": [
                {
                    "domain": "board",
                    "altitude": "organisation",
                    "topics": [],
                    "sources": ["https://contoso.sharepoint.com/sites/board/"],
                },
                {
                    "domain": "security",
                    "altitude": "domain",
                    "topics": ["identity"],
                    "sources": ["https://contoso.sharepoint.com/sites/security/"],
                },
                {
                    "domain": "business",
                    "altitude": "domain",
                    "topics": ["pricing"],
                    "sources": ["https://contoso.sharepoint.com/sites/business/"],
                },
            ],
        },
    }


def statute(domain: str, topics: list[str], derives_from: list[str], altitude: str = "domain") -> dict[str, Any]:
    return {
        "kind": "statute",
        "altitude": altitude,
        "authority_domain": domain,
        "topics": topics,
        "derives_from": derives_from,
    }


class GovernanceTest(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def draft(
        self,
        decision_id: str,
        governance: dict[str, Any],
        *,
        proceed: list[str] | None = None,
        never: list[str] | None = None,
        effective_at: str | None = None,
    ) -> dict[str, Any]:
        record = draft_record()
        record["decision_id"] = decision_id
        record["record_id"] = str(uuid.uuid4())
        record["context"]["scope"] = [SCOPE]
        record["lifecycle"]["expires_at"] = "2027-10-01T00:00:00Z"
        record["lifecycle"]["effective_at"] = effective_at
        record["autonomy"] = {
            "proceed": proceed or [],
            "always_ask": [],
            "never": never or [],
        }
        record["governance"] = governance
        return record

    def ratify(self, root: Path, record: dict[str, Any], *, ratifier_domain: str = "audit") -> Path:
        draft = root / "decision-drafts" / f"{record['decision_id']}.json"
        output = root / "decisions" / f"{record['decision_id']}.v001.json"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text(json.dumps(record), encoding="utf-8")
        result = self.run_cli(
            "ratify", "--target", str(draft), "--output", str(output),
            "--confirmed-by", "independent reviewer",
            "--approval-meaning", "Approved for test scope.",
            "--context-fingerprint", "sha256:" + "a" * 64,
            "--confirm-execution-contract",
            "--ratifier-domain", ratifier_domain,
            "--timestamp", "2026-10-01T08:00:00Z",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return output

    def resolve(self, root: Path) -> dict[str, Any]:
        result = self.run_cli(
            "resolve", str(root / "decisions"), "--scope", SCOPE, "--as-of", AS_OF
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def autonomy(self, root: Path, action: str) -> dict[str, Any]:
        result = self.run_cli(
            "autonomy", str(root / "decisions"), "--scope", SCOPE,
            "--action", action, "--as-of", AS_OF,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def topic(self, payload: dict[str, Any], name: str) -> dict[str, Any]:
        return next(item for item in payload["governance"]["topics"] if item["topic"] == name)

    def excluded(self, payload: dict[str, Any]) -> dict[str, list[str]]:
        return {item["decision_id"]: item["reasons"] for item in payload["excluded"]}

    def constitution(self, root: Path, mode: str = "exclusive", court: str | None = None) -> None:
        self.ratify(root, self.draft("SPINE-001", spine(mode, court)))
        self.ratify(
            root,
            self.draft(
                "CONST-001",
                {
                    "kind": "constitution",
                    "altitude": "organisation",
                    "authority_domain": "board",
                    "topics": ["agent autonomy"],
                    "derives_from": ["SPINE-001"],
                },
            ),
        )

    def test_exclusive_mode_voids_trespass_and_untraceable_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
            self.ratify(root, self.draft("BIZ-001", statute("business", ["identity"], ["CONST-001"]), proceed=["Rotate keys"]))
            self.ratify(root, self.draft("BIZ-002", statute("business", ["pricing"], [])))
            self.ratify(root, self.draft("ROGUE-001", statute("marketing", ["pricing"], ["CONST-001"])))

            payload = self.resolve(root)
            active = {item["decision_id"] for item in payload["active"]}
            reasons = self.excluded(payload)
            self.assertEqual(active, {"SPINE-001", "CONST-001", "SEC-001"})
            self.assertIn("void: topic identity is enumerated to security", reasons["BIZ-001"])
            self.assertIn("untraceable: no derives_from chain to a higher authority", reasons["BIZ-002"])
            self.assertTrue(reasons["ROGUE-001"][0].startswith("no standing"))
            self.assertEqual(payload["governance"]["registry"], "SPINE-001")
            self.assertEqual(payload["governance"]["enumerated_topic_mode"], "exclusive")

    def test_floor_mode_keeps_only_tightening_and_escalates_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root, mode="floor")
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]), never=["Share secrets"]))
            self.ratify(
                root,
                self.draft("BIZ-001", statute("business", ["identity"], ["CONST-001"]), proceed=["Rotate keys"], never=["Disable MFA"]),
            )
            payload = self.resolve(root)
            business = next(item for item in payload["active"] if item["decision_id"] == "BIZ-001")
            self.assertEqual(business["autonomy"]["proceed"], [])
            self.assertEqual(business["voided_autonomy"]["proceed"], ["Rotate keys"])
            topic = self.topic(payload, "identity")
            self.assertEqual((topic["controlling"], topic["rule"]), ("SEC-001", "enumerated_supremacy"))
            self.assertEqual(self.autonomy(root, "Rotate keys")["outcome"], "UNRESOLVED")
            self.assertEqual(self.autonomy(root, "Disable MFA")["outcome"], "NEVER")

    def test_unresolved_conflict_turns_proceed_into_ask(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["data residency"], ["CONST-001"]), proceed=["Replicate to EU"]))
            self.ratify(root, self.draft("BIZ-001", statute("business", ["data residency"], ["CONST-001"])))
            payload = self.resolve(root)
            self.assertEqual(self.topic(payload, "data residency")["rule"], "unresolved")
            autonomy = self.autonomy(root, "Replicate to EU")
            self.assertEqual(autonomy["outcome"], "ALWAYS_ASK")
            self.assertEqual(autonomy["escalated_topics"], ["data residency"])

            self.ratify(
                root,
                self.draft(
                    "ORDER-001",
                    {
                        "kind": "ordering",
                        "altitude": "organisation",
                        "authority_domain": "board",
                        "topics": [],
                        "derives_from": ["CONST-001"],
                        "priority": {"topic": "data residency", "scope": [SCOPE], "order": ["security", "business"]},
                    },
                ),
            )
            topic = self.topic(self.resolve(root), "data residency")
            self.assertEqual((topic["controlling"], topic["rule"]), ("SEC-001", "ordering"))
            self.assertEqual(self.autonomy(root, "Replicate to EU")["outcome"], "PROCEED")

    def test_lex_specialis_and_lex_posterior(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["logging"], ["CONST-001"]), effective_at="2026-09-01T00:00:00Z"))
            self.ratify(root, self.draft("SEC-002", statute("security", ["logging"], ["SEC-001"], altitude="cell")))
            self.ratify(root, self.draft("SEC-003", statute("security", ["retention"], ["CONST-001"]), effective_at="2026-09-01T00:00:00Z"))
            self.ratify(root, self.draft("SEC-004", statute("security", ["retention"], ["CONST-001"]), effective_at="2026-09-15T00:00:00Z"))
            topics = {item["topic"]: item for item in self.resolve(root)["governance"]["topics"]}
            self.assertEqual((topics["logging"]["controlling"], topics["logging"]["rule"]), ("SEC-002", "lex_specialis"))
            self.assertEqual((topics["retention"]["controlling"], topics["retention"]["rule"]), ("SEC-004", "lex_posterior"))

    def test_silencing_and_precedent_suspend_records_and_their_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root, court="court")
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
            self.ratify(root, self.draft("SEC-002", statute("security", ["identity"], ["SEC-001"], altitude="cell")))
            self.ratify(root, self.draft("BIZ-001", statute("business", ["pricing"], ["CONST-001"])))
            self.ratify(
                root,
                self.draft(
                    "SIL-001",
                    {
                        "kind": "silencing",
                        "altitude": "domain",
                        "authority_domain": "security",
                        "topics": [],
                        "derives_from": ["CONST-001"],
                        "suspension": {"targets": ["SEC-001"], "scope": [SCOPE], "reason": "Incident response"},
                    },
                ),
            )
            reasons = self.excluded(self.resolve(root))
            self.assertTrue(reasons["SEC-001"][0].startswith("silenced by SIL-001 until 2027-10-01"))
            self.assertIn("untraceable: ancestor SEC-001 is not active", reasons["SEC-002"])

            self.ratify(
                root,
                self.draft(
                    "PREC-001",
                    {
                        "kind": "precedent",
                        "altitude": "organisation",
                        "authority_domain": "court",
                        "topics": [],
                        "derives_from": ["CONST-001"],
                        "ruling": {
                            "topic": "pricing",
                            "controlling": None,
                            "suspended": ["BIZ-001"],
                            "challenge_refs": ["aerp:challenge/0001"],
                        },
                    },
                ),
            )
            reasons = self.excluded(self.resolve(root))
            self.assertEqual(reasons["BIZ-001"], ["suspended by precedent PREC-001 on topic pricing"])

    def test_lower_altitude_cannot_silence_higher_law(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(
                root,
                self.draft(
                    "SIL-001",
                    {
                        "kind": "silencing",
                        "altitude": "domain",
                        "authority_domain": "security",
                        "topics": [],
                        "derives_from": ["CONST-001"],
                        "suspension": {"targets": ["CONST-001"], "scope": [SCOPE], "reason": "Overreach"},
                    },
                ),
            )
            payload = self.resolve(root)
            self.assertIn("CONST-001", {item["decision_id"] for item in payload["active"]})
            self.assertEqual(payload["warnings"][0]["type"], "silencing_without_authority")

    def test_ratification_enforces_separation_of_powers_and_sunset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]))
            draft = root / "draft.json"

            def attempt(confirmed_by: str, domain: str | None) -> subprocess.CompletedProcess[str]:
                draft.write_text(json.dumps(record), encoding="utf-8")
                args = [
                    "ratify", "--target", str(draft), "--output", str(root / f"{uuid.uuid4()}.json"),
                    "--confirmed-by", confirmed_by, "--approval-meaning", "Approved.",
                    "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract",
                ]
                return self.run_cli(*args, *(["--ratifier-domain", domain] if domain else []))

            self.assertIn("require --ratifier-domain", attempt("reviewer", None).stderr)
            self.assertIn("outside the proposing domain", attempt("reviewer", "Security").stderr)
            self.assertIn("self-ratification", attempt("security", "audit").stderr)
            record["lifecycle"]["expires_at"] = None
            self.assertIn("sunset by default", attempt("reviewer", "audit").stderr)
            record["lifecycle"]["expires_at"] = "2027-10-01T00:00:00Z"
            result = attempt("reviewer", "audit")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_import_standing_checks_registry_source_and_lineage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            ratified = self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))

            def import_from(source_uri: str, name: str) -> dict[str, Any]:
                result = self.run_cli(
                    "import", "--target", str(ratified),
                    "--snapshot", str(root / "imports" / f"{name}.json"),
                    "--metadata-output", str(root / "imports" / f"{name}.source.json"),
                    "--source-uri", source_uri, "--as-of", AS_OF,
                    "--confirm-scope", "--accept-authority",
                    "--acceptance-basis", "Registered security source.",
                    "--accepted-by", "platform owner",
                    "--registry", str(root / "decisions"),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            granted = import_from("https://contoso.sharepoint.com/sites/security/Decisions/SEC-001.json", "ok")
            self.assertEqual(granted["local_disposition"], "accepted")
            self.assertEqual(granted["standing"]["standing"], "granted")

            denied = import_from("https://contoso.sharepoint.com/sites/business/SEC-001.json", "bad")
            self.assertEqual(denied["local_disposition"], "needs_review")
            self.assertIn("not a registered source for security", denied["standing"]["reasons"][0])

            ratified = self.ratify(root, self.draft("BIZ-001", statute("business", ["identity"], ["CONST-001"])))
            trespass = import_from("https://contoso.sharepoint.com/sites/business/BIZ-001.json", "trespass")
            self.assertEqual(trespass["standing"]["reasons"], ["void: topic identity is enumerated to security"])

            orphan = self.draft("SEC-005", statute("security", ["secrets"], ["CONST-001"]))
            orphan["relationships"]["depends_on"] = ["SEC-404"]
            ratified = self.ratify(root, orphan)
            missing = import_from("https://contoso.sharepoint.com/sites/security/SEC-005.json", "orphan")
            self.assertEqual(missing["standing"]["standing"], "denied")
            self.assertEqual(missing["standing"]["reasons"], ["missing active dependency: SEC-404"])

    def silencer(self, decision_id: str, targets: list[str], *, domain: str = "board", altitude: str = "organisation", parent: str = "CONST-001") -> dict[str, Any]:
        return self.draft(
            decision_id,
            {
                "kind": "silencing",
                "altitude": altitude,
                "authority_domain": domain,
                "topics": [],
                "derives_from": [parent],
                "suspension": {"targets": targets, "scope": [SCOPE], "reason": "Review"},
            },
        )

    def test_circular_lineage_has_no_standing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["SEC-002"])))
            self.ratify(root, self.draft("SEC-002", statute("security", ["secrets"], ["SEC-001"])))
            reasons = self.excluded(self.resolve(root))
            self.assertEqual(reasons["SEC-001"], ["untraceable: lineage never reaches a root authority"])
            self.assertIn("SEC-002", reasons)

    def test_illegitimate_issuers_have_no_effect(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root, court="court")
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
            rogue = self.draft("SEC-009", statute("security", ["secrets"], []))
            rogue["relationships"]["invalidates"] = "SEC-001"
            self.ratify(root, rogue)
            self.ratify(root, self.draft("BIZ-001", statute("business", ["pricing"], ["CONST-001"])))
            self.ratify(root, self.draft("COURT-ROOT", statute("court", ["appeals"], ["CONST-001"], altitude="organisation")))
            self.ratify(
                root,
                self.draft(
                    "PREC-001",
                    {
                        "kind": "precedent", "altitude": "organisation", "authority_domain": "court",
                        "topics": [], "derives_from": ["COURT-ROOT"],
                        "ruling": {"topic": "pricing", "controlling": None, "suspended": ["BIZ-001"], "challenge_refs": ["aerp:1"]},
                    },
                ),
            )
            self.ratify(root, self.silencer("SIL-001", ["COURT-ROOT"]))
            self.ratify(root, self.silencer("SIL-002", ["SPINE-001"]))
            payload = self.resolve(root)
            active = {item["decision_id"] for item in payload["active"]}
            reasons = self.excluded(payload)
            self.assertIn("SEC-001", active)
            self.assertIn("BIZ-001", active)
            self.assertIn("SPINE-001", active)
            self.assertIn("untraceable: ancestor COURT-ROOT is not active", reasons["PREC-001"])
            self.assertEqual(payload["governance"]["registry"], "SPINE-001")
            self.assertIn(
                {"type": "silencing_without_authority", "decision_id": "SIL-002", "target": "SPINE-001"},
                payload["warnings"],
            )

    def test_edited_envelope_cannot_bypass_separation_of_powers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
            for change, message in [
                (lambda r: r["ratification"].pop("ratifier_domain"), "ratifier_domain"),
                (lambda r: r["ratification"].update(confirmed_by="Security"), "self-ratification"),
            ]:
                record = json.loads(output.read_text())
                change(record)
                edited = root / f"edited-{uuid.uuid4()}.json"
                edited.write_text(json.dumps(record), encoding="utf-8")
                result = self.run_cli("validate", "--target", str(edited), "--require-ratified")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_lex_posterior_compares_instants_and_escalation_respects_independent_permission(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["retention"], ["CONST-001"]), effective_at="2026-09-01T09:00:00Z"))
            self.ratify(root, self.draft("SEC-002", statute("security", ["retention"], ["CONST-001"]), effective_at="2026-09-01T10:00:00+02:00"))
            topic = self.topic(self.resolve(root), "retention")
            self.assertEqual((topic["controlling"], topic["rule"]), ("SEC-001", "lex_posterior"))

            self.ratify(root, self.draft("SEC-003", statute("security", ["residency"], ["CONST-001"]), proceed=["Replicate to EU"]))
            self.ratify(root, self.draft("BIZ-001", statute("business", ["residency"], ["CONST-001"])))
            self.assertEqual(self.autonomy(root, "Replicate to EU")["outcome"], "ALWAYS_ASK")
            self.ratify(root, self.draft("SEC-004", statute("security", ["replication"], ["CONST-001"]), proceed=["Replicate to EU"]))
            independent = self.autonomy(root, "Replicate to EU")
            self.assertEqual((independent["outcome"], independent["escalated_topics"]), ("PROCEED", []))

    def test_dependency_loss_reconciles_lineage_and_legacy_cannot_remove_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.constitution(root)
            self.ratify(root, self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
            dependent = self.draft("SEC-002", statute("security", ["secrets"], ["CONST-001"]))
            dependent["relationships"]["depends_on"] = ["SEC-001"]
            self.ratify(root, dependent)
            self.ratify(root, self.draft("SEC-003", statute("security", ["secrets"], ["SEC-002"], altitude="cell")))
            self.ratify(root, self.silencer("SIL-001", ["SEC-001"]))
            legacy = draft_record()
            legacy["decision_id"] = "ADR-LEGACY"
            legacy["context"]["scope"] = [SCOPE]
            legacy["relationships"]["invalidates"] = "SPINE-001"
            draft = root / "legacy.json"
            draft.write_text(json.dumps(legacy), encoding="utf-8")
            result = self.run_cli(
                "ratify", "--target", str(draft), "--output", str(root / "decisions" / "legacy.json"),
                "--confirmed-by", "Owner", "--approval-meaning", "Approved.",
                "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract",
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            payload = self.resolve(root)
            reasons = self.excluded(payload)
            self.assertEqual(reasons["SEC-002"], ["missing active dependency: SEC-001"])
            self.assertIn("untraceable: ancestor SEC-002 is not active", reasons["SEC-003"])
            self.assertNotIn("secrets", [item["topic"] for item in payload["governance"]["topics"]])
            self.assertEqual(payload["governance"]["registry"], "SPINE-001")
            self.assertIn(
                {"type": "relationship_without_authority", "decision_id": "ADR-LEGACY", "target": "SPINE-001"},
                payload["warnings"],
            )

    def test_legacy_records_resolve_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = draft_record()
            record["context"]["scope"] = [SCOPE]
            draft = root / "draft.json"
            draft.write_text(json.dumps(record), encoding="utf-8")
            output = root / "decisions" / "ADR-0001.json"
            result = self.run_cli(
                "ratify", "--target", str(draft), "--output", str(output),
                "--confirmed-by", "Security", "--approval-meaning", "Approved.",
                "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("ratifier_domain", json.loads(output.read_text())["ratification"])
            payload = self.resolve(root)
            self.assertEqual(payload["summary"]["active_records"], 1)
            self.assertNotIn("governance", payload["active"][0])
            self.assertEqual(payload["governance"], {"registry": None, "enumerated_topic_mode": None, "topics": []})


if __name__ == "__main__":
    unittest.main()
