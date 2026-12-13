# Changelog

All notable changes to ADRP will be documented here.

## 0.4.9 - 2026-12-13

### Added

- `adrp new --revises PATH` drafts the next version of an existing decision:
  same `decision_id`, `record_version` one higher, `relationships.revises` set
  to the earlier `record_id`, and its `governance` block kept. A different
  `decision_id` is refused, because a new decision supersedes rather than
  revises.

### Fixed

- **Security:** `PROCEED` no longer matches an action that merely contains, or
  is contained in, a permitted statement. "Read a customer's sign-in history,
  then delete the customer account" was answered `PROCEED` from a `PROCEED`
  for "Read a customer's sign-in history", and so was the bare action "Read".
  `PROCEED` now needs the whole action (case, spacing and a final full stop
  ignored); anything else is `UNRESOLVED`. `NEVER` and `ALWAYS_ASK` still match
  cautiously by containment.

## 0.4.8 - 2026-12-13

- `adrp pull` reports a record that is already held locally, such as the
  committed meta-spine also published on the board site, as `unchanged`.
  It used to import a second copy, which broke `verify-set` and ISEE preflight.

## 0.4.7 - 2026-12-13

- `adrp pull` judges each new record together with the rest of the batch. A
  record whose ancestor arrives in the same pull no longer loses standing
  because of source order, and a dry run reports the same standing as the
  accepting pull.

## 0.4.6 - 2026-12-13

- `adrp ratify --help` explains that `--context-fingerprint` is the draft's
  fingerprint from `adrp fingerprint --target DRAFT`.

## 0.4.5 - 2026-12-13

### Added

- `adrp new`: scaffold a canonical `ape-decision-record/v1` draft from the
  facts supplied on the command line (decision id, statement, scope, owner,
  authority status, autonomy actions, proposed controls, source URI). Every
  other field is an honest unknown listed in `gaps`; no people, alternatives,
  rationale, or evidence are invented. `--control GATE:REQUIREMENT` proposes a
  blocking `mapped_controls` entry and `--no-additional-controls BASIS` records
  that disposition, so the draft can be ratified; otherwise the contract is
  `unresolved`. `--authority-status` lets a confirmed record resolve as active.
  Refuses to overwrite and prints the path and fingerprint.

### Changed

- `adrp-write` skill and drafting docs: scaffold with `adrp new`, then edit only
  evidenced fields; never read the installed package source to learn the format.
- Drafts now live in `.github/decision-drafts/<ID>.json` instead of
  `.github/decisions/drafts/`, outside the governed directory ISEE digests, so
  editing a draft no longer makes preflight stale or shares identity with its
  ratified copy. Docs, skills, agent, README, and test examples updated.

## 0.4.4 - 2026-12-11

### Added

- `deploy/acs-sample`: a real Agent Control Specification host that takes its
  policy from `adrp serve`, offline or against a deployed service, including an
  approval resolver for ALWAYS ASK and a decision change picked up on the next
  poll. Packages come from Microsoft's approved PyPI proxy by default.
- `deploy/azure`: `ADRP_ACS_POLICIES` and a `policy-engines` folder for the
  tool map.
- AuthZEN route maps (`serve --authzen-routes`, `ADRP_AUTHZEN_ROUTES`): API
  gateway enforcement points send the HTTP method and route; the map names the
  governed action each route performs.
- `deploy/authzen-sample`: Envoy with the OpenID AuthZEN working group's
  interop enforcement point, asking ADRP before every request, offline or
  against a deployed service (`ADRP_AUTHZEN_ROUTES` in `deploy/azure`).

## 0.4.3 - 2026-12-11

### Added

- OpenID AuthZEN 1.0 in `adrp serve`: `POST /access/v1/evaluation`,
  `POST /access/v1/evaluations` (all three evaluation semantics) and
  `GET /.well-known/authzen-configuration`. Only PROCEED is `true`; the
  context names the outcome, decisions, record versions, answer digest and
  whether a human approval could lift a denial. Answers are recorded with the
  subject as actor.
- Agent Control Specification: `adrp acs` and `adrp serve --acs-policies`
  compile ratified Intent for mapped agent tools into an ACS manifest and Rego
  bundle (NEVER denies, ALWAYS ASK and UNRESOLVED escalate, PROCEED allows),
  served under the ACS remote policy contract v1 with leases, strong ETags and
  window-stable revisions. Checked with the ACS engine and its remote-policy
  validator.
- `docs/POLICY_ENGINES.md`.

## 0.4.2 - 2026-12-11

### Added

- `deploy/azure`: one `azd up` deploys `adrp serve` to Azure Container Apps
  with a registry, user-assigned identity, Log Analytics and a generated API
  key, checks that it answers, and writes the MCP URL and key for the
  Microsoft 365 Copilot agent (optionally provisioning it).
- `docs/REFERENCE_ARCHITECTURE.md`: the reference architecture from Microsoft
  365 to GitHub Copilot, with a surface-by-surface table.
- `serve` reads its pull options from `ADRP_PULL_*` environment variables, for
  hosts such as Foundry that take no command-line arguments, and logs source
  errors from background pulls.
- Cross-tenant reading: with `ADRP_GRAPH_CLIENT_ID` and `ADRP_GRAPH_TENANT_ID`,
  ADRP gets an app token in the records tenant, proven by the managed
  identity's federated assertion or, where federation is impossible,
  `ADRP_GRAPH_CLIENT_SECRET`. Verified from a Foundry hosted agent pulling
  OneDrive records in another tenant.
- PLATFORMS: registering `adrp serve` with the Agent 365 Tooling Gateway as a
  bring-your-own MCP server, approving it (admin center or the Graph Package
  Management API), and auditing gateway calls in Defender.
- `deploy/m365-agent`: a declarative agent for Microsoft 365 Copilot whose
  action is the ADRP MCP server, authenticated with the server's API key.
  Verified in Microsoft 365 Copilot against the server on Azure Container Apps.
- `resolve` lists each excluded record's `title` and `scope`, so a caller
  that guessed the wrong scope can see which scopes exist.
- Evidence of what happened after an answer. Every `adrp_autonomy` answer has
  an `answer_id` and cites each record's fingerprint; `serve` and `mcp` record
  one `adrp-guard-event/v1` event per answer to stderr, a JSONL ledger
  (`--ledger`, `ADRP_LEDGER`) or OpenTelemetry (`execute_tool` spans over
  OTLP/HTTP JSON).
- `adrp.guard.Guard` and `adrp guard`: check before acting, block NEVER, run
  ALWAYS_ASK and UNRESOLVED only with an approval, fail closed when ADRP is
  unreachable, and record the check, approval and result.
- `adrp_report`: a declarative agent reports what happened after an answer,
  recorded as self-reported.
- `adrp reconcile`: compares guard events with the target system's audit log,
  including Entra `directoryAudits`, and classifies each answer and action as
  satisfied, ignored, omitted, broken or unconfirmed.
- `deploy/guard-sample`: a guarded agent and a target system with its own audit
  log, showing every classification offline or against a live server.

### Changed

- `deploy/foundry/azure.yaml` uses the current azd hosted-agent schema
  (azd 1.40, `azure.ai.agents` 1.3): flat service properties plus an
  `azure.ai.project` service. Deployed to Microsoft Foundry and invoked over
  Entra-authenticated HTTPS; `docs/PLATFORMS.md` has the steps and results.

## 0.4.1 - 2026-12-11

### Added

- `adrp pull` checks the Purview retention label on governed records from
  SharePoint. When the ratification policy sets `record_label`, a file without
  that label is rejected, so only records published through `adrp publish` (or
  labelled by a records manager) are imported.

### Changed

- The container image no longer runs `pip install`: it copies the
  standard-library package and runs `python -m adrp`, so it builds without
  network access. Verified with Docker: readiness, MCP and invocations.

### Fixed

- `adrp serve` closes the connection after an early 400, 401 or 404, so an
  unread request body is never parsed as the next request.
- `adrp publish` names the uploaded URL when applying the retention label fails.
- A `403` from SharePoint with an Azure CLI token explains that the CLI token
  has no Sites or Files scopes; `docs/PLATFORMS.md` now says how to get one.
  Found while testing against a real Microsoft 365 tenant.

## 0.4.0 - 2026-12-10

### Added

- `adrp pull`: import every registered source in the meta-spine (SharePoint
  and OneDrive through Microsoft Graph, or local and `file://` folders) with
  standing checks, unchanged/conflict detection, and `--dry-run`.
- `adrp discover`: classify Work IQ or Microsoft 365 SharePoint MCP search hits
  as unregistered, registered candidates, or already imported. Discovery never
  creates Intent.
- `adrp serve`: HTTP service for Microsoft Foundry hosted agents
  (`/readiness`, `/invocations`) and MCP (`/mcp`), with optional API key and
  background `--pull-every` refresh. `adrp mcp` serves the same read-only tools
  over stdio.
- Meta-spine `ratification_policy` (`identity: entra`, `signature: required`,
  pinned `signing_keys`, `record_label`) and per-authority `ratifier_group`.
  Governed records that fail the policy lose standing; a spine that fails its
  own policy is a resolution error.
- `adrp ratify --registry --verify-identity entra --sign-key <Key Vault key>`
  records `ratification.identity` and a detached RS256 JWS in `signature_ref`.
- `adrp keys export`, `adrp verify-signatures`, and `adrp publish` (upload to the
  authority's registered library and apply the Purview retention label).
- `Dockerfile`, `deploy/foundry/azure.yaml`, `deploy/mcp/copilot-mcp-config.json`,
  `docs/PLATFORMS.md`, and the `adrp-discover` skill.

### Changed

- Source matching follows path boundaries and compares decoded,
  case-normalised URLs (also for `adrp import --registry`).
- Immutable files are written to a temporary file and linked into place, and
  imports write the sidecar first, so concurrent readers never see partial or
  unaccompanied snapshots.
- Records with duplicate JSON keys are rejected.
- `adrp autonomy` returns `UNRESOLVED` (unless `NEVER` applies) when
  resolution has errors.

### Security

- A new meta-spine version must satisfy its predecessor's ratification policy,
  and pulls never accept a meta-spine.
- With `identity: entra`, the ratifier domain must be registered, and the
  policy must also require signatures.
- The service's `adrp_autonomy` tool ignores caller-chosen moments; MCP input
  is validated per message; `/readiness` reflects whether records are served.

### Compatibility

- Still dependency-free. Records and registries without a
  `ratification_policy` behave as in 0.3.0, except that duplicate JSON keys
  are now rejected and autonomy fails closed on resolution errors.

## 0.3.0 - 2026-12-10

### Added

- Federated Intent: optional `governance` block with kind, altitude, issuing
  authority, topics, and `derives_from` lineage.
- `meta-spine` registry records with enumerated topics, registered sources, an
  optional court domain, and an enterprise `enumerated_topic_mode`
  (`exclusive` or `floor`).
- Resolution applies standing and traceability, silencing, precedent, and
  enumerated supremacy, and reports per-topic control (precedent, ordering,
  enumerated supremacy, lex specialis, lex superior, lex posterior).
- `adrp autonomy` escalates `PROCEED` to `ALWAYS_ASK` on unresolved conflicts
  of laws and reports `escalated_topics`.
- `adrp import --registry` checks standing; sidecars record `standing`.
- `adrp ratify --ratifier-domain`; governed records require a cross-domain
  ratifier, forbid self-ratification, and must set `expires_at`.
- `docs/FEDERATION.md` and an example meta-spine registry.

### Compatibility

- Records without `governance` validate, fingerprint, and resolve unchanged.
  Resolution output gains a `governance` object; existing keys are unchanged.

## 0.2.0

- Add human-confirmed, fingerprinted execution contracts to ADRP Intent.
- Require a confirmed, resolved contract before ratification.
- Position ADRP as the durable Intent record layer of the ISEE Framework.
- Document the fingerprint-preserving handoff from ADRP Intent to AERP Evidence.
- Add an end-to-end ADRP and AERP setup guide.

## 0.1.0 - 2026-10-01

### Added

- Ape Decision Record Profile v1 and source-sidecar schema.
- Standard-library `adrp` CLI.
- Validation, canonical fingerprints, lifecycle assessment, immutable
  ratification, Markdown rendering, verbatim imports, and source refresh checks.
- Record inspection, set verification, scope resolution, autonomy evaluation,
  and relationship graphs.
- ADRP agent with write, read, import, quality, resolve, ratify, and drift
  skills.
- CAFE(S) source-intake, intent-fitness, record-fitness, and
  projection-fitness assessments with a deterministic validation contract.
- Human and agent documentation with a schema-valid worked example.
- Unit, integration, resolution, tamper, lifecycle, and packaging tests.
