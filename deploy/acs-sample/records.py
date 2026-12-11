"""Ratify the sample decisions: `records.py initial <dir>` or `records.py change <dir>`.

initial: the example security-gate decision (one NEVER, one ALWAYS ASK, one PROCEED).
change:  a second decision from the same authority that forbids the read-only scan,
         so the most restrictive answer for that tool becomes NEVER.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/examples/ADR-SECURITY-GATE.v1.json"


def ratify(record: dict, output: Path) -> None:
    with tempfile.TemporaryDirectory() as work:
        draft = Path(work) / "draft.json"
        draft.write_text(json.dumps(record))
        subprocess.run(
            ["adrp", "ratify", "--target", str(draft), "--output", str(output),
             "--confirmed-by", "sample approver", "--approval-meaning", "Sample only.",
             "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract"],
            check=True, capture_output=True,
        )
    print(f"ratified {record['decision_id']} -> {output}")


def main() -> int:
    mode, folder = sys.argv[1], Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    record = json.loads(EXAMPLE.read_text())
    if mode == "initial":
        ratify(record, folder / "ADR-SECURITY-GATE.v1.json")
    elif mode == "change":
        scan = record["autonomy"]["proceed"][0]
        record.update(decision_id="ADR-SCAN-FREEZE", record_id=str(uuid.uuid4()),
                      title="Freeze security analysis of production deployments")
        record["decision_statement"] = "Pause automated security analysis of production deployments until further notice."
        record["autonomy"] = {"never": [scan], "always_ask": [], "proceed": []}
        ratify(record, folder / "ADR-SCAN-FREEZE.v1.json")
    else:
        raise SystemExit("mode must be initial or change")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
