"""Ratify the sample identity decision into <dir>: NEVER disable MFA, ALWAYS ASK
before a password reset, PROCEED to read sign-in logs, in scope 'customer platform'."""

import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
record = json.loads((Path(__file__).resolve().parents[2] / "docs/examples/ADR-SECURITY-GATE.v1.json").read_text())
record.update(decision_id="SEC-001", record_id=str(uuid.uuid4()), title="Identity changes by agents and automation")
record["decision_statement"] = "Automation may read sign-in logs, must ask before resetting passwords, and never disables MFA."
record["context"]["scope"] = ["customer platform"]
record["autonomy"] = {"never": ["Disable MFA"], "always_ask": ["Reset a user's password"], "proceed": ["Read sign-in logs"]}
with tempfile.TemporaryDirectory() as work:
    draft = Path(work) / "draft.json"
    draft.write_text(json.dumps(record))
    subprocess.run(["adrp", "ratify", "--target", str(draft), "--output", str(folder / "SEC-001.v1.json"),
                    "--confirmed-by", "sample approver", "--approval-meaning", "Sample only.",
                    "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract"], check=True)
print("ratified SEC-001")
