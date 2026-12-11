# ADRP behind existing policy engines

Policy engines are good at enforcement: fast, local, fail closed, before every
tool call. What they do not answer is where their rules come from, or who had
the right to set them. ADRP does: every rule is a ratified decision record from
the authority that owns the topic, under a meta-spine the board ratified.

`adrp serve` exposes that rule of law through two open standards, so an engine
you already run enforces it:

| Standard | ADRP's role | Route |
| --- | --- | --- |
| [OpenID AuthZEN 1.0](https://openid.net/specs/authorization-api-1_0.html) | Policy Decision Point: answers each access question live. | `POST /access/v1/evaluation`, `POST /access/v1/evaluations`, `GET /.well-known/authzen-configuration` |
| [Agent Control Specification](https://github.com/responsibleai/agent-control-spec) (ACS, Microsoft Agent Governance Toolkit) | Remote policy service: compiles ratified Intent into an ACS manifest and Rego bundle that the agent host evaluates locally. | `GET /v1/tenants/{tenant}/policies/{policy}`, or `adrp acs` offline |

Both use the same answer as every other surface, record it the same way, and
use the same API key (`ADRP_SERVE_API_KEY`, sent as `x-api-key` or
`Authorization: Bearer`).

## Outcome mapping

| ADRP outcome | AuthZEN `decision` | ACS verdict |
| --- | --- | --- |
| PROCEED | `true` | `allow` |
| NEVER | `false` | `deny` |
| ALWAYS ASK | `false`, `approval_required: true` | `escalate`: a deny a human may lift through the host's approval seam |
| UNRESOLVED | `false`, `approval_required: true` | `escalate` |

No outcome other than PROCEED lets an action through without a human. Each
answer carries the decisions and record versions behind it and a digest of the
full answer, so an auditor can trace an engine's verdict back to who ratified
the rule.

## AuthZEN

Send the action, in plain words, as `action.name` and the scope as
`resource.properties.scope` or `resource.id`. The subject is recorded as the
actor in the answer event.

```http
POST /access/v1/evaluation
Authorization: Bearer <key>
X-Request-ID: 7f3c…

{
  "subject": {"type": "agent", "id": "helpdesk-bot"},
  "action": {"name": "Disable MFA"},
  "resource": {"type": "scope", "id": "customer platform"}
}
```

```json
{
  "decision": false,
  "context": {
    "adrp": {
      "outcome": "NEVER",
      "answer_id": "…",
      "decisions": ["SEC-001"],
      "records": ["<record-id>@sha256:…"],
      "approval_required": false,
      "answer_sha256": "sha256:…",
      "reason_user": {"en": "Ratified Intent forbids 'Disable MFA' (SEC-001)."}
    }
  }
}
```

`/access/v1/evaluations` takes an `evaluations` array whose items inherit the
top-level `subject`, `action`, `resource` and `context`, and honours
`options.evaluations_semantic`: `execute_all` (default), `deny_on_first_deny`
or `permit_on_first_permit`. `X-Request-ID` is echoed. A deny is `200` with
`decision: false`; a malformed request is `400`.

### API gateways

Gateway enforcement points, such as those in the AuthZEN API gateway interop,
send the HTTP method as `action.name` and the route template as `resource.id`.
Tell ADRP which governed action each route performs:

```json
{
  "scope": "customer platform",
  "routes": {
    "DELETE /users/{userId}/mfa": "Disable MFA",
    "POST /users/{userId}/password-reset": "Reset a user's password",
    "GET /users/{userId}/sign-ins": {"action": "Read sign-in logs", "scope": "identity"}
  }
}
```

```bash
adrp serve --decisions .github/decisions --authzen-routes routes.json   # or ADRP_AUTHZEN_ROUTES
```

A mapped request is answered for its governed action, and the context adds the
`route`, `action` and `scope` used. Other requests are answered as sent.
[`deploy/authzen-sample`](../deploy/authzen-sample/README.md) runs Envoy with the
AuthZEN working group's interop enforcement point against ADRP, offline or
against a deployed service.

Discovery at `/.well-known/authzen-configuration` is unauthenticated. Set
`ADRP_PUBLIC_URL` when the service sits behind a proxy that does not forward
`Host` and `X-Forwarded-Proto`.

## Agent Control Specification

An ACS host evaluates a manifest and Rego locally before every tool call. ADRP
writes both from ratified Intent, for the tools you map to governed actions:

```json
{
  "policies": [
    {
      "tenant_id": "contoso",
      "policy_id": "helpdesk",
      "scope": "customer platform",
      "tools": {
        "disable_mfa": "Disable MFA",
        "read_logs": "Read sign-in logs",
        "reset_password": {"action": "Reset a user's password", "scope": "identity"}
      }
    }
  ]
}
```

Serve it under the [ACS remote policy contract v1](https://github.com/responsibleai/agent-control-spec/blob/main/docs/remote-policy-contract.md):

```bash
adrp serve --decisions .github/decisions --acs-policies acs.json   # or ADRP_ACS_POLICIES
```

and point the host at it:

```yaml
remote_policy:
  endpoint: https://adrp.example.net
  credential_ref: adrp-key        # a bearer credential holding ADRP_SERVE_API_KEY
  poll_interval_seconds: 300
  request_timeout_seconds: 10
  agents:
    - agent_id: helpdesk-bot
      tenant_id: contoso
      policy_id: helpdesk
```

Or compile once, for hosts that load policy from elsewhere:

```bash
adrp acs --decisions .github/decisions --policies acs.json --tenant contoso --policy helpdesk
```

What ADRP issues:

- A manifest in the contract's restricted profile, with a `pre_tool_call`
  point bound to one Rego policy and a catalogue of the mapped tools. A tool
  outside the map is unknown to ACS and fails closed.
- A fixed Rego module that reads each tool's verdict from an inline data
  document. Each verdict carries the ADRP reason, a message naming the
  decisions, the answer digest as `evidence.artefact` and, for an `escalate`,
  an `approval` block with the action, scope, decisions and record versions.
- A 15-minute lease, a strong `ETag` over the exact bytes, and `304 Not
  Modified` for an unchanged `If-None-Match`.
- Revisions in fixed 240-second windows, inside the contract's 290-second
  reissue limit for a 300-second poll. Every replica issues the same bytes in a
  window. When Intent changes mid-window, the replica that sees it issues a
  newer revision at once; a replica still holding the older answer catches up
  at the next window.

Answers are taken when the policy is issued, so a newly ratified NEVER reaches
the agent at its next poll, within one poll interval. For a decision that must
take effect on the very next call, put that call behind AuthZEN or the guard.

## Try it

[`deploy/acs-sample`](../deploy/acs-sample/README.md) runs ACS's own Python agent
host (`agent-control-spec` and `agent-control-spec-remote-policy` 0.4.0b2) in a
Linux container. Offline, it serves sample decisions, enforces them before each
tool call, sends ALWAYS ASK and UNRESOLVED to an approval resolver, ratifies a
new decision, and shows the next poll enforcing it. Pointed at a deployed
service (`deploy/azure` with `ADRP_ACS_POLICIES` set), it downloads the policy
over HTTPS with the API key and enforces records pulled from SharePoint.

ACS sends a credential only over HTTPS; plain HTTP is accepted for loopback
addresses only, and then without a key.
