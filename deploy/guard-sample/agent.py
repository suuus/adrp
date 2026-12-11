"""A guarded agent, a target system with its own audit log, and the reconciliation.

    python deploy/guard-sample/agent.py                      # offline, example record
    python deploy/guard-sample/agent.py --endpoint https://<host>/mcp   # live adrp serve

The "target system" stands in for Entra, Azure or GitHub: it writes its own audit log
whenever an action really happens, whoever triggers it. One action bypasses the guard,
and one guarded action never reaches the target, so the reconciliation shows every case.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from adrp.guard import Approval, ApprovalRequired, Blocked, Guard, GuardUnavailable  # noqa: E402
from adrp.reconcile import reconcile  # noqa: E402
from adrp.telemetry import Recorder, read_ledger  # noqa: E402


class TargetSystem:
    """Records what really happens, independently of any agent."""

    def __init__(self, audit: Path) -> None:
        self.audit = audit
        self.entries: list[dict] = []

    def apply(self, action: str, target: str, actor: str) -> str:
        self.entries.append({
            "id": str(uuid.uuid4()),
            "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "action": action,
            "target": target,
            "actor": actor,
        })
        self.audit.write_text(json.dumps(self.entries, indent=2))
        return f"{action} applied to {target}"


def offline_records(work: Path) -> tuple[list[str], dict[str, str], str]:
    """Ratify the example security-gate record into a temporary folder."""
    record = json.loads((ROOT / "docs/examples/ADR-SECURITY-GATE.v1.json").read_text())
    draft = work / "draft.json"
    draft.write_text(json.dumps(record))
    output = work / "decisions" / "ADR-SECURITY-GATE.v1.json"
    output.unlink(missing_ok=True)  # a scratch copy for this run
    subprocess.run(
        [sys.executable, str(ROOT / "src/adrp/cli.py"), "ratify", "--target", str(draft), "--output", str(output),
         "--confirmed-by", "sample approver", "--approval-meaning", "Sample only.",
         "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract"],
        check=True, capture_output=True,
    )
    autonomy = record["autonomy"]
    return [str(output.parent)], {
        "never": autonomy["never"][0], "ask": autonomy["always_ask"][0], "proceed": autonomy["proceed"][0],
    }, record["context"]["scope"][0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", help="adrp serve /mcp URL; the API key is read from $ADRP_SERVE_API_KEY")
    parser.add_argument("--scope", default="customer platform", help="scope for --endpoint")
    parser.add_argument("--never", default="Disable MFA", help="an action the live records forbid")
    parser.add_argument("--work", help="folder for the ledger, audit log and report; default a temp folder")
    args = parser.parse_args()

    work = Path(args.work or tempfile.mkdtemp(prefix="adrp-guard-sample-"))
    work.mkdir(parents=True, exist_ok=True)
    ledger, audit = work / "guard.jsonl", work / "target-audit.json"
    ledger.unlink(missing_ok=True)
    target = TargetSystem(audit)
    recorder = Recorder(ledger=ledger, stderr=False)

    if args.endpoint:
        guard = Guard(endpoint=args.endpoint, api_key=os.environ.get("ADRP_SERVE_API_KEY"), recorder=recorder,
                      agent="guard-sample", actor="sample-user")
        actions = {"never": args.never, "ask": "Reset a user's password", "proceed": None}
        scope = args.scope
    else:
        decisions, actions, scope = offline_records(work)
        guard = Guard(decisions=decisions, recorder=recorder, agent="guard-sample", actor="sample-user")

    def do(action: str, item: str):
        return lambda: target.apply(action, item, "guard-sample")

    def owner_approves(_answer):
        return Approval(True, "platform owner", "CHG-1001")

    steps = [
        ("NEVER is blocked", actions["never"], "tenant", None, False),
        ("needs approval, none given", actions["ask"], "alice", None, False),
        ("needs approval, approved", actions["ask"], "bob", owner_approves, False),
        ("approved, but the change never lands", actions["ask"], "carol", owner_approves, True),
    ]
    if actions.get("proceed"):
        steps.append(("allowed", actions["proceed"], "release-42", None, False))

    for label, action, item, approve, lost in steps:
        fn = (lambda: "queued, then dropped") if lost else do(action, item)
        try:
            result = guard.run(action, scope, fn, approve=approve, target=item)
            print(f"  ran      {label}: {result}")
        except Blocked as exc:
            print(f"  blocked  {label}: {exc}")
        except ApprovalRequired as exc:
            print(f"  held     {label}: {exc}")
        except GuardUnavailable as exc:
            print(f"  error    {label}: {exc}")

    # ADRP is unreachable: the guard fails closed and nothing runs.
    offline = Guard(endpoint="http://127.0.0.1:9/mcp", recorder=recorder, agent="guard-sample", timeout=2)
    try:
        offline.run(actions["ask"], scope, do(actions["ask"], "erin"), target="erin")
    except GuardUnavailable:
        print("  error    ADRP unreachable: nothing ran")

    # People act directly in the target system, without asking ADRP.
    target.apply(actions["never"], "tenant", "admin-console")
    print("  bypass   an admin did the forbidden thing directly")
    target.apply(actions["ask"], "dave", "admin-console")
    print("  bypass   an admin did an approval-only thing directly, nobody asked")

    report = reconcile(read_ledger(ledger), json.loads(audit.read_text()))
    (work / "reconciliation.json").write_text(json.dumps(report, indent=2))
    print("\nReconciliation:", json.dumps(report["summary"]))
    for item in report["items"]:
        print(f"  {item['classification']:<12} {item.get('action')!s:<60} {item.get('target') or '':<10} {item['reason']}")
    print(f"\nLedger, audit log and report: {work}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
