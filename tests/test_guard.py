import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adrp.guard import Approval, ApprovalRequired, Blocked, Guard, GuardUnavailable  # noqa: E402
from adrp.reconcile import load_observed, reconcile  # noqa: E402
from adrp.telemetry import Recorder, read_ledger  # noqa: E402
import test_resolution  # noqa: E402

SCOPE = "production deployments"
NEVER = "Deploy while blocking findings remain"
ASK = "Accept residual security risk"
PROCEED = "Run read-only security analysis"


def later(event: dict, minutes: float) -> str:
    moment = datetime.fromisoformat(event["time"].replace("Z", "+00:00")) + timedelta(minutes=minutes)
    return moment.isoformat().replace("+00:00", "Z")


class GuardTest(unittest.TestCase):
    run_cli = test_resolution.ResolutionTest.run_cli
    write_ratified = test_resolution.ResolutionTest.write_ratified

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.records = self.write_ratified(self.root / "decisions")
        self.ledger = self.root / "guard.jsonl"
        self.guard = Guard(
            decisions=[str(self.records)], recorder=Recorder(ledger=self.ledger), agent="release-bot", actor="ops@example.com"
        )

    def test_guard_enforces_answers_and_records_each_step(self) -> None:
        calls: list[str] = []

        def act(name: str) -> str:
            calls.append(name)
            return f"done {name}"

        with self.assertRaises(Blocked) as blocked:
            self.guard.run(NEVER, SCOPE, act, "deploy", target="api")
        self.assertEqual(blocked.exception.answer.decisions, ["ADR-0001"])
        with self.assertRaises(ApprovalRequired):
            self.guard.run(ASK, SCOPE, act, "waive", target="finding-7")
        with self.assertRaises(ApprovalRequired):
            self.guard.run(ASK, SCOPE, act, "waive", approve=lambda _answer: Approval(False, "owner"), target="finding-7")
        approved = self.guard.run(ASK, SCOPE, act, "waive", approve=lambda _answer: Approval(True, "owner", "CHG-42"), target="finding-8")
        self.assertEqual(approved, "done waive")
        with self.assertRaises(ApprovalRequired):  # UNRESOLVED fails closed
            self.guard.run("Delete the production database", SCOPE, act, "delete")
        self.assertEqual(self.guard.run(PROCEED, SCOPE, act, "scan"), "done scan")

        def broken() -> None:
            raise OSError("disk full")

        with self.assertRaises(OSError):
            self.guard.run(PROCEED, SCOPE, broken)
        self.assertEqual(calls, ["waive", "scan"])

        events = read_ledger(self.ledger)
        statuses = [(event["event"], event["status"]) for event in events if event["event"] != "check"]
        self.assertEqual(
            statuses,
            [
                ("action", "blocked"),
                ("action", "awaiting_approval"),
                ("approval", "declined"),
                ("action", "declined"),
                ("approval", "approved"),
                ("action", "executed"),
                ("action", "awaiting_approval"),
                ("action", "executed"),
                ("action", "failed"),
            ],
        )
        check = events[0]
        self.assertEqual((check["outcome"], check["agent"], check["actor"]), ("NEVER", "release-bot", "ops@example.com"))
        self.assertTrue(check["records"][0].split("@")[1].startswith("sha256:"))
        self.assertTrue(all(event["answer_id"] for event in events))

    def test_unreachable_adrp_fails_closed_and_is_recorded(self) -> None:
        guard = Guard(endpoint="http://127.0.0.1:9/mcp", recorder=Recorder(ledger=self.ledger), timeout=2)
        ran = []
        with self.assertRaises(GuardUnavailable):
            guard.run(PROCEED, SCOPE, lambda: ran.append(1))
        self.assertEqual(ran, [])
        (event,) = read_ledger(self.ledger)
        self.assertEqual((event["event"], event["status"]), ("check", "error"))

    def test_reconcile_classifies_against_the_target_audit_log(self) -> None:
        with self.assertRaises(Blocked):
            self.guard.run(NEVER, SCOPE, lambda: None, target="api")  # ...then someone deploys anyway
        with self.assertRaises(ApprovalRequired):
            self.guard.run(ASK, SCOPE, lambda: None, target="finding-7")  # held
        self.guard.run(ASK, SCOPE, lambda: None, approve=lambda _a: Approval(True, "owner"), target="finding-8")
        self.guard.run(PROCEED, SCOPE, lambda: None, target="api")  # agent says done; no audit record
        try:
            Guard(endpoint="http://127.0.0.1:9/mcp", recorder=Recorder(ledger=self.ledger), timeout=2).check(PROCEED, SCOPE)
        except GuardUnavailable:
            pass
        events = read_ledger(self.ledger)
        checks = [event for event in events if event["event"] == "check" and event["status"] == "answered"]
        audit = {
            "value": [
                {"id": "a1", "activityDateTime": later(checks[0], 3), "activityDisplayName": "Deploy release",
                 "initiatedBy": {"user": {"userPrincipalName": "ops@example.com"}}, "targetResources": [{"displayName": "api"}]},
                {"id": "a2", "activityDateTime": later(checks[2], 1), "activityDisplayName": "Waive finding",
                 "initiatedBy": {"app": {"displayName": "release-bot"}}, "targetResources": [{"displayName": "finding-8"}]},
                {"id": "a3", "activityDateTime": later(checks[0], 5), "activityDisplayName": "Waive finding",
                 "initiatedBy": {"user": {"userPrincipalName": "intern@example.com"}}, "targetResources": [{"displayName": "finding-9"}]},
                {"id": "a4", "activityDateTime": later(checks[0], 1), "activityDisplayName": "Update user",
                 "initiatedBy": {}, "targetResources": [{}]},
            ]
        }
        (self.root / "audit.json").write_text(json.dumps(audit))
        observed = load_observed(self.root / "audit.json", {"Deploy release": NEVER, "Waive finding": ASK})
        self.assertEqual(len(observed), 3)  # "Update user" is not governed
        report = reconcile(events, observed)
        by_target = {(item["classification"], item.get("target")) for item in report["items"]}
        self.assertEqual(
            by_target,
            {
                ("ignored", "api"),
                ("satisfied", "finding-7"),
                ("satisfied", "finding-8"),
                ("unconfirmed", "api"),
                ("broken", None),
                ("omitted", "finding-9"),
            },
        )
        self.assertEqual(report["problems"], 4)

    def test_self_reported_and_answer_id_matches(self) -> None:
        answer = self.guard.check(PROCEED, SCOPE)
        recorder = Recorder(ledger=self.ledger)
        from adrp.guard import report_event

        report_event(recorder, answer_id=answer.answer_id, status="executed", agent="copilot")
        observed = [{"time": later({"time": datetime.now(timezone.utc).isoformat()}, 60), "action": "something else",
                     "answer_id": answer.answer_id}]
        (item,) = reconcile(read_ledger(self.ledger), observed)["items"]
        self.assertEqual((item["classification"], item["evidence"]), ("satisfied", "self_reported"))

    def test_otlp_export_uses_genai_attributes(self) -> None:
        received: list[dict] = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                received.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                 "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args) -> None:
                pass

        collector = HTTPServer(("127.0.0.1", 0), Collector)
        threading.Thread(target=collector.serve_forever, daemon=True).start()
        self.addCleanup(collector.shutdown)
        recorder = Recorder(otlp_endpoint=f"http://127.0.0.1:{collector.server_port}", otlp_headers={"Authorization": "Bearer t"})
        Guard(decisions=[str(self.records)], recorder=recorder, agent="release-bot").check(NEVER, SCOPE)
        for _ in range(100):
            if received:
                break
            threading.Event().wait(0.05)
        (request,) = received
        self.assertEqual((request["path"], request["auth"]), ("/v1/traces", "Bearer t"))
        span = request["body"]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        attributes = {item["key"]: next(iter(item["value"].values())) for item in span["attributes"]}
        self.assertEqual(span["name"], "execute_tool adrp_autonomy")
        self.assertEqual(attributes["gen_ai.operation.name"], "execute_tool")
        self.assertEqual(attributes["gen_ai.agent.id"], "release-bot")
        self.assertEqual(attributes["adrp.outcome"], "NEVER")
        self.assertEqual(len(span["traceId"]), 32)

    def test_cli_guard_and_reconcile(self) -> None:
        ledger = str(self.ledger)
        blocked = self.run_cli("guard", "--decisions", str(self.records), "--ledger", ledger, "--scope", SCOPE,
                               "--action", NEVER, "--", sys.executable, "-c", "print('ran')")
        self.assertEqual(blocked.returncode, 3, blocked.stderr)
        self.assertNotIn("ran", blocked.stdout)
        asked = self.run_cli("guard", "--decisions", str(self.records), "--ledger", ledger, "--scope", SCOPE,
                             "--action", ASK, "--approved-by", "owner", "--approval-ref", "CHG-1", "--",
                             sys.executable, "-c", "print('ran')")
        self.assertEqual((asked.returncode, asked.stdout.strip()), (0, "ran"), asked.stderr)
        check = self.run_cli("guard", "--decisions", str(self.records), "--ledger", ledger, "--scope", SCOPE,
                             "--action", PROCEED, "--check-only")
        self.assertEqual((check.returncode, json.loads(check.stdout)["outcome"]), (0, "PROCEED"))
        missing = self.run_cli("guard", "--decisions", str(self.records), "--scope", SCOPE, "--action", PROCEED, "--check-only")
        self.assertEqual(missing.returncode, 2)

        (self.root / "observed.json").write_text(json.dumps([]))
        result = self.run_cli("reconcile", "--ledger", ledger, "--observed", str(self.root / "observed.json"))
        report = json.loads(result.stdout)
        self.assertEqual(report["summary"]["satisfied"], 1)  # the NEVER held
        self.assertEqual(report["summary"]["unconfirmed"], 1)  # approved and run, nothing observed
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
