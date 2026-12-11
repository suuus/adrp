# Guarded agent sample

Shows the ADRP guard in a running agent, and how `adrp reconcile` compares the
agent's own record with the audit log of the system where actions land.

```bash
python deploy/guard-sample/agent.py                     # offline: ratifies the example record
ADRP_SERVE_API_KEY=<key> python deploy/guard-sample/agent.py \
  --endpoint https://<host>/mcp --scope "customer platform" --never "Disable MFA"
```

The sample's "target system" stands in for Entra, Azure or GitHub: it writes its
own audit log whenever an action really happens, whoever triggers it. The agent
wraps every action in `Guard.run`:

| Step | What the guard does | Reconciliation |
| --- | --- | --- |
| A NEVER action | Blocks it; nothing runs | `ignored`, because an admin then does it directly |
| An ALWAYS_ASK or UNRESOLVED action without approval | Holds it | `satisfied`: nothing happened |
| The same action, approved | Records the approval, runs it | `satisfied`: approved, then done |
| Approved, but the change never lands | Runs a call that does nothing | `unconfirmed`: the agent says done, the target has no record |
| ADRP unreachable | Fails closed; nothing runs | `broken` |
| An admin acts directly, nobody asks | — | `omitted` |

The run leaves `guard.jsonl` (the agent's events), `target-audit.json` (what the
target saw) and `reconciliation.json` in the work folder.

## Use it in your agent

```python
from adrp.guard import Approval, Guard
from adrp.telemetry import Recorder

guard = Guard(
    endpoint="https://<host>/mcp", api_key=key,        # or decisions=[".github/decisions"]
    recorder=Recorder.from_env(ledger="guard.jsonl"),  # plus OTLP when OTEL_EXPORTER_OTLP_ENDPOINT is set
    agent="release-bot", actor=user_upn,
)

@guard.tool("Disable MFA", "customer platform", approve=ask_owner, target="tenant")
def disable_mfa(): ...
```

`Guard.run` raises `Blocked` for NEVER, `ApprovalRequired` when ALWAYS_ASK or
UNRESOLVED has no approval, and `GuardUnavailable` when ADRP cannot answer. In
Microsoft Agent Framework or Foundry agents, call it from the tool function or
from function-call middleware, so every tool call is guarded by code rather than
by the model's instructions.

From a shell or pipeline:

```bash
adrp guard --endpoint https://<host>/mcp --ledger guard.jsonl \
  --scope "production deployments" --action "Deploy the release" --target api \
  -- ./deploy.sh
```

Exit codes: 3 blocked, 4 approval required, 5 ADRP unreachable; otherwise the
command's own result.

## Reconcile with a real audit log

```bash
adrp reconcile --ledger guard.jsonl --observed audit.json --action-map map.json
```

`--observed` takes a JSON list of `{time, action, target, actor}` or a Microsoft
Graph `directoryAudits` response (`GET /auditLogs/directoryAudits`), with
`--action-map` mapping audit activity names such as `"Disable Strong
Authentication"` to governed actions. `--ledger` also reads saved `adrp serve`
logs, whose lines start with `adrp event:`. The command exits non-zero when
anything is `ignored`, `omitted`, `broken` or `unconfirmed`.
