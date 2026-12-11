# Agent Control Specification sample

A real [Agent Control Specification](https://github.com/responsibleai/agent-control-spec)
host that takes its policy from `adrp serve`. ACS downloads the policy, evaluates
the Rego locally before each tool call, and an agent-hooks emitter enforces the
verdict. Nothing here is mocked.

```bash
deploy/acs-sample/run.sh            # offline, from the repository root
```

ACS publishes Linux x86-64 wheels, so `run.sh` uses a container (Docker or
colima; emulated on Apple silicon). The image comes from `mcr.microsoft.com` and
the Python packages from Microsoft's approved PyPI proxy; set `PIP_INDEX_URL`
to use another index.

Offline, the container ratifies the example security-gate decision, starts
`adrp serve --acs-policies acs.json` on localhost, and asks before four tool
calls:

```text
  deploy_with_open_finding     deny   blocked  adrp_never
    -> approval asked: ALWAYS_ASK 'Accept or waive a residual production security finding' ['ADR-SECURITY-GATE']
  waive_finding                allow  ran      approved_by_owner
  run_security_scan            allow  ran
    -> approval asked: UNRESOLVED 'Delete a production environment' []
  delete_environment           deny   blocked  host_error:approval_unresolved
```

NEVER is final: the approval resolver is never asked. ALWAYS ASK goes to the
resolver, which stands in for the owner, and runs once approved. UNRESOLVED
reaches the resolver too, but there is no rule to approve against, so it stays
blocked.

Then it ratifies a second decision that forbids the read-only scan. At the
next poll the host enforces it, without anyone touching the agent's policy:

```text
  run_security_scan            deny   blocked  adrp_never
                               Ratified Intent forbids 'Run read-only security analysis …' (ADR-SCAN-FREEZE).
```

## Against a deployed service

With `deploy/azure` deployed and `ADRP_ACS_POLICIES=/policy-engines/acs.json`:

```bash
cd deploy/azure
ADRP_ENDPOINT=$(azd env get-value ADRP_URL) \
ADRP_SERVE_API_KEY=$(azd env config get infra.parameters.adrpApiKey | tr -d '"') \
ACS_TENANT=contoso ACS_POLICY=helpdesk ACS_TOOLS=disable_mfa,reset_password \
../acs-sample/run.sh
```

The host downloads the policy over HTTPS, sending the API key as a bearer token
through a small credential provider (`api_key_env` in `host.py`), and enforces
the records the service pulled from SharePoint:

```text
  disable_mfa                  deny   blocked  adrp_never
                               Ratified Intent forbids 'Disable MFA' (SEC-001, SEC-010).
  reset_password               deny   blocked  host_error:approval_unresolved
```

## Files

| File | What it is |
| --- | --- |
| `host.py` | The ACS host: remote policy configuration, credential provider, approval resolver, one `pre_tool_call` per tool. |
| `records.py` | Ratifies the sample decisions. |
| `acs.json` | The tool-to-action map `adrp serve` compiles. |
| `run.sh` | Runs it all in a Linux container. |
