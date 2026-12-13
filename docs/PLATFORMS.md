# Federated Intent on Microsoft 365 and Foundry

[Federated Intent](FEDERATION.md) defines the rules: one meta-spine registry,
many authorities, standing, enumerated supremacy, and separation of powers.
This guide connects those rules to the platforms where organisational Intent
actually lives. For the end-to-end picture, see the
[reference architecture](REFERENCE_ARCHITECTURE.md).

| Need | ADRP capability | Platform |
| --- | --- | --- |
| Bring a domain's decisions into a repository | `adrp pull` | SharePoint / OneDrive via Microsoft Graph |
| Find decision documents nobody registered yet | `adrp discover` | Work IQ MCP **or** Microsoft 365 SharePoint MCP |
| Let any agent ask "may I?" | `adrp serve` / `adrp mcp` | Microsoft Foundry hosted agent, Azure Container Apps, Copilot Studio, M365 Copilot, GitHub Copilot |
| Govern and audit the service agents ask | `adrp serve` as a bring-your-own MCP server | Agent 365 Tooling Gateway, Microsoft 365 admin center, Microsoft Defender |
| Prove who ratified and that nothing changed since | `adrp ratify --verify-identity entra --sign-key …`, `adrp publish` | Entra ID, Azure Key Vault, Microsoft Purview |

ADRP stays a standard-library CLI. Every remote call uses a bearer token from
an environment variable or the signed-in Azure CLI (`az login`); ADRP never
stores credentials.

## The shape of it

```mermaid
flowchart LR
    subgraph M365["Microsoft 365"]
        SEC["Security site<br/>Decisions library"]
        BIZ["Business site<br/>Decisions library"]
        BOARD["Board site<br/>meta-spine"]
    end
    subgraph Discovery["Discovery (leads only)"]
        WIQ["Work IQ MCP"]
        SPMCP["M365 SharePoint MCP"]
    end
    subgraph Trust["Trust"]
        ENTRA["Entra ID<br/>identity + groups"]
        KV["Key Vault<br/>signing key"]
        PV["Purview<br/>retention label"]
    end
    REPO[".github/decisions<br/>verbatim snapshots + sidecars"]
    SVC["adrp serve<br/>Foundry / Container Apps"]
    A365["Agent 365<br/>Tooling Gateway"]
    AGENTS["Agents<br/>M365 Copilot, Foundry"]
    GWAGENTS["Agents<br/>Copilot Studio, GitHub Copilot,<br/>VS Code, Claude Code"]

    WIQ -- "adrp discover" --> REPO
    SPMCP -- "adrp discover" --> REPO
    SEC -- "adrp pull" --> REPO
    BIZ -- "adrp pull" --> REPO
    BOARD -- "adrp pull" --> REPO
    REPO --> SVC
    SVC -- "MCP / invocations" --> AGENTS
    SVC -- "MCP" --> A365
    A365 -- "approved, logged in Defender" --> GWAGENTS
    ENTRA -. "ratify --verify-identity" .-> REPO
    KV -. "ratify --sign-key" .-> REPO
    REPO -- "adrp publish" --> SEC
    PV -. "label on publish" .-> SEC
```

Discovery can only point at documents. Only a pull from a source registered
in the meta-spine, followed by standing checks and explicit acceptance, can
make a record resolve.

## 1. Pull from SharePoint

Register each authority's document library in the meta-spine:

```json
{
  "domain": "security",
  "altitude": "domain",
  "topics": ["identity", "secrets"],
  "sources": ["https://contoso.sharepoint.com/sites/security/Decisions"],
  "ratifier_group": "6f1c…-entra-group-object-id"
}
```

Then pull. The token needs SharePoint scopes, and the Azure CLI's Graph token
does not have them: `az login` is enough for Entra identity checks, but
`pull` and `publish` get `403 accessDenied`. Provide a delegated token with
`Sites.Read.All` (`Sites.ReadWrite.All` and `Files.ReadWrite.All` to publish)
in `ADRP_GRAPH_TOKEN`, for example from your own app registration or a
device-code sign-in with the Microsoft Graph Command Line Tools app
(`14d82eec-204b-4c2f-b7e8-296a70dab67e`). In Azure, use a managed identity
granted `Sites.Selected` on the registered sites instead.

```bash
export ADRP_GRAPH_TOKEN=…   # delegated token with Sites.Read.All
adrp pull --registry .github/decisions --destination .github/decisions/imported --dry-run

adrp pull --registry .github/decisions --destination .github/decisions/imported \
  --confirm-scope --accept-authority \
  --acceptance-basis "Registered security source" --accepted-by "platform owner"
```

`pull`:

- lists only sources registered in the active meta-spine (`--source` and
  `--authority` narrow the set; an unregistered source is refused);
- downloads each `*.json` file through Microsoft Graph
  (`/shares/{id}/driveItem`, then the folder's children); `file://` and local
  folders work the same way for testing and mirrors;
- skips files that are not ADRP records and rejects records that fail
  validation or their fingerprint;
- writes `destination/<ID>/vNNN.json` verbatim, plus a `vNNN.source.json`
  sidecar with the source URL, ETag, digest and standing;
- marks a version it has seen before `unchanged`, and reports a `conflict` if
  the bytes of an already imported immutable version change upstream;
- judges each new record together with the others fetched in the same pull,
  so a statute and the constitution it derives from can arrive together in
  any source order, and `--dry-run` with the acceptance flags reports the
  standing the accepting pull will grant;
- accepts a record only when its standing is granted and the acceptance flags
  are given; otherwise the snapshot is kept as `needs_review`;
- never accepts a meta-spine: the trust anchor changes only through a reviewed
  commit to the repository;
- reports a record already held in the registry folders, such as the committed
  meta-spine published on the board site, as `unchanged` instead of importing
  a duplicate;
- writes the sidecar before the snapshot, so a concurrent reader never sees an
  unaccompanied snapshot, and re-imports if an interrupted run left only a
  sidecar.

Source matching follows path boundaries (`…/sites/sec` does not match
`…/sites/security`), decodes percent-encoding, and ignores scheme and host case
and query strings, because Graph returns `webUrl` values encoded.

A version that is already imported is reported `unchanged` and keeps its
disposition. To accept it later, after a review or a registry fix, remove its
`vNNN.json` and sidecar and pull again with the acceptance flags, or use
`adrp import` with the same snapshot paths.

The output is a stable `adrp-pull/v1` JSON document. A conflict or rejection
exits non-zero, so a scheduled workflow fails loudly.

## 2. Discover with Work IQ or the M365 SharePoint MCP server

Search is useful for finding decision documents nobody has registered. It is
not a source of Intent. `adrp discover` classifies hits against the registry:

| Status | Meaning |
| --- | --- |
| `unregistered` | Not under any registered source. It cannot become Intent until the board registers the source. |
| `registered_candidate` | Under a registered source and not yet imported. The output includes the `adrp pull … --dry-run` to run next. |
| `already_imported` | Already pulled, with its local disposition. |

```bash
adrp discover --registry .github/decisions \
  --candidate "https://contoso.sharepoint.com/sites/security/Decisions/SEC-014.json"

# Search results saved from an MCP tool call: [{"webUrl"|"url", "name"|"title"}, …]
adrp discover --registry .github/decisions --candidates-file hits.json
```

Either MCP server can produce the hits. Both run with the user's own Microsoft
365 permissions, so they only see what the user can see.

| | Work IQ | Microsoft 365 SharePoint MCP |
| --- | --- | --- |
| Best for | Natural-language search across mail, chats, meetings and files | Direct, structured access to sites, libraries, folders and files |
| Start | `npx -y @microsoft/workiq mcp`, or the `workiq@work-iq` Copilot plugin | Remote server `https://agent365.svc.cloud.microsoft/agents/tenants/<tenant-id>/servers/mcp_SharePointRemoteServer` (preview) |
| Requires | Tenant admin consent (including `WorkIQ.Read` and `WorkIQSettings.Read.All`), Microsoft 365 Copilot licensing, and a pay-as-you-go billing policy for Work IQ | Service principals for the Agent 365 MCP servers and consent to `Tools.ListInvoke.All` on the server app |
| Use with ADRP | Ask it to find decision records, then `adrp discover` | List the registered library, then `adrp discover` or `adrp pull` |

Work IQ returns `403 Forbidden`, or "The caller tenant does not have a billing
policy configured for WorkIQ", until an admin connects Work IQ to a billing
policy. Set one up in the Microsoft 365 admin center under **Billing** >
**Pay-as-you-go**, backed by an Azure subscription in the same tenant. Without
it, use the SharePoint MCP server. It produces the same hit list.

[`deploy/mcp/copilot-mcp-config.json`](../deploy/mcp/copilot-mcp-config.json)
shows both alongside the ADRP servers for `~/.copilot/mcp-config.json`.

## 3. Serve resolution to every agent

`adrp serve` exposes the deterministic reader over HTTP:

| Endpoint | Purpose |
| --- | --- |
| `GET /readiness`, `/liveness`, `/health` | Probes. |
| `POST /mcp` | MCP (Streamable HTTP, JSON responses) for Copilot Studio, M365 Copilot, GitHub Copilot and Foundry agents. |
| `POST /invocations` | Microsoft Foundry hosted-agent invocations protocol: `{"operation": "autonomy", "scope": …, "action": …}`. `{"operation": "tools"}` lists the operations. |
| `POST /access/v1/evaluation`, `/access/v1/evaluations`, `GET /.well-known/authzen-configuration` | OpenID AuthZEN 1.0 decision point: `decision` is `true` only for PROCEED. See [policy engines](POLICY_ENGINES.md). |
| `GET /v1/tenants/{tenant}/policies/{policy}` | Agent Control Specification remote policies compiled from ratified Intent, when `--acs-policies` (or `ADRP_ACS_POLICIES`) is set. See [policy engines](POLICY_ENGINES.md). |

`adrp mcp` serves the same tools over stdio for local clients.

| Tool | Answers |
| --- | --- |
| `adrp_resolve` | Which ratified Intent applies to this scope, and which records were excluded and why? |
| `adrp_autonomy` | May an agent take this action? `NEVER`, `ALWAYS_ASK`, `PROCEED` or `UNRESOLVED`. |
| `adrp_registry` | Which authorities, topics, sources and ratification policy are in force? |
| `adrp_discover` | Are these search hits registered sources? |

All tools are read-only. The service never ratifies, imports or writes Intent
on behalf of an agent.

- `adrp_autonomy` always answers for the current moment and rejects `as_of`,
  so a caller cannot step around a `NEVER` by choosing a date. The other tools
  accept `as_of` for exploration and mark such answers `"hypothetical": true`.
- If resolution reports any error (for example two meta-spines, or a spine that
  fails its policy), `adrp_autonomy` returns `UNRESOLVED` unless a `NEVER`
  applies, and MCP marks `adrp_resolve` results with errors as `isError`.
- `/readiness` returns 503 until the decision paths exist and hold records;
  `/liveness` only reports that the process is up.

```bash
adrp serve --decisions .github/decisions                      # 127.0.0.1:8088
ADRP_SERVE_API_KEY=… adrp serve --host 0.0.0.0 \
  --decisions /decisions \
  --pull-every 900 --pull-destination /decisions/imported \
  --confirm-scope --accept-authority \
  --acceptance-basis "Registered source" --accepted-by "adrp service"
```

`--pull-every` (at least 60 seconds) refreshes from the registered sources in
the background and keeps serving the last good set if a pull fails; each pull
logs its summary and any source errors to stderr. The pull destination must be
inside a `--decisions` path. Every pull option can also come from the
environment (`ADRP_PULL_EVERY`, `ADRP_PULL_DESTINATION`,
`ADRP_PULL_CONFIRM_SCOPE=1`, `ADRP_PULL_ACCEPT_AUTHORITY=1`,
`ADRP_PULL_ACCEPTANCE_BASIS`, `ADRP_PULL_ACCEPTED_BY`), for hosts such as
Foundry that do not take command-line arguments.

ADRP takes Graph tokens from the host's managed identity (`IDENTITY_ENDPOINT`,
`IDENTITY_HEADER`, optional `AZURE_CLIENT_ID`) in Container Apps, App Service
and Foundry hosted agents. When the identity lives in the same tenant as the
records, grant it read access to the registered sites, preferably with
`Sites.Selected` and a per-site grant.

When the records live in another tenant, set `ADRP_GRAPH_CLIENT_ID` and
`ADRP_GRAPH_TENANT_ID` to a multi-tenant app that is consented in the records
tenant. The app proves itself in one of two ways:

- **Federated credential, no secret:** add the host's managed identity to the
  app as a federated identity credential. ADRP exchanges the identity's
  `api://AzureADTokenExchange` assertion for an app token. This works for
  user-assigned managed identities, for example in Container Apps.
- **Client secret:** set `ADRP_GRAPH_CLIENT_SECRET`. Use this only where
  federation is impossible: a Foundry agent identity is itself federated, and
  Entra refuses to chain it (`AADSTS700231`). Keep the secret short-lived, pass
  it as a platform setting, never in the image, and rotate it.

Set `ADRP_SERVE_API_KEY` to
require an `x-api-key` header or bearer token on `/mcp` and `/invocations`
whenever the platform does not authenticate callers for you.

```mermaid
sequenceDiagram
    participant Agent as Copilot Studio / M365 Copilot agent
    participant ADRP as adrp serve
    participant Records as Resolved records
    Agent->>ADRP: tools/call adrp_autonomy(scope, action)
    ADRP->>Records: resolve with standing, supremacy and policy
    Records-->>ADRP: active Intent and boundaries
    ADRP-->>Agent: NEVER, ALWAYS_ASK, PROCEED or UNRESOLVED with record ids
```

### Microsoft Foundry hosted agent

The [`Dockerfile`](../Dockerfile) builds the service for port 8088 with
`PYTHONNOUSERSITE=1`, as hosted agents require. ADRP has no third-party
dependencies, so the image copies the package and runs `python -m adrp`. The
build needs no package index and runs as a non-root user.
[`deploy/foundry/azure.yaml`](../deploy/foundry/azure.yaml) declares it as an
`azure.ai.agent` service of kind `hosted` with the `invocations` protocol,
plus the `azure.ai.project` it runs in. It needs azd 1.40 or later with the
`azure.ai.agents` extension (1.3 or later).

The image holds no decisions. Put reviewed snapshots in a `decisions/` folder
at the repository root and add one line to the [`Dockerfile`](../Dockerfile)
before `USER adrp`, so CI rebuilds the image whenever the registry changes:

```dockerfile
COPY decisions /decisions
```

Then provision and deploy:

```bash
cd deploy/foundry
azd env new adrp
azd env set AZURE_SUBSCRIPTION_ID <subscription-id>
azd env set AZURE_LOCATION <hosted-agent region, for example swedencentral>
azd ai agent doctor        # checks the manifest, sign-in and project
azd up                     # Foundry project, registry, remote build, deploy
azd ai agent invoke adrp-intent \
  '{"operation":"autonomy","scope":"production deployments","action":"Deploy to EU"}'
```

Foundry terminates TLS and requires an Entra token for the
`https://ai.azure.com` audience; a call without one gets `401`. Any client can
call the endpoint `azd up` prints:

```bash
curl -X POST "https://<account>.services.ai.azure.com/api/projects/<project>/agents/adrp-intent/endpoint/protocols/invocations?api-version=v1" \
  -H "Authorization: Bearer $(az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv)" \
  -H "Content-Type: application/json" \
  -d '{"operation":"autonomy","scope":"production deployments","action":"Deploy to EU"}'
```

Verified on 11 December 2026 in Sweden Central: provisioning took about ten
minutes and a redeploy about one. A ratified record returned `NEVER`,
`ALWAYS_ASK` and `PROCEED` for its three boundaries and `UNRESOLVED` for an
uncovered action. A cold call answered in about 2.4 seconds and warm calls in
about 150 milliseconds. Remove a test deployment with `azd down --purge`.

The same deployment then pulled live from Microsoft 365 instead of baked
snapshots. The image held only the board's meta-spine and constitution, with
OneDrive folders in another tenant registered as sources. Every 60 seconds the
agent read them through an app consented in that tenant: it imported the
security team's records and answered `NEVER` for "Disable MFA". A business-unit
record trespassing on the security topic stayed at `needs_review`. Pass
settings such as the client secret through the service's `env` map in
`azure.yaml` (for example `ADRP_GRAPH_CLIENT_SECRET: ${ADRP_GRAPH_CLIENT_SECRET}`,
set with `azd env set`), never in the Dockerfile.

### Azure Container Apps

Foundry routes only the invocations protocol to a hosted agent, so Microsoft
365 Copilot and Copilot Studio, which speak MCP, need `/mcp` on a public HTTPS
endpoint. [`deploy/azure`](../deploy/azure/README.md) does the whole
deployment with one `azd up`: registry, managed identity, Log Analytics,
Container Apps and a generated API key, and it hands the MCP URL to the
Microsoft 365 Copilot agent. To deploy an image you already built for Foundry
by hand instead:

```bash
az containerapp env create -g <rg> -n <env> -l <region>
az containerapp create -g <rg> -n adrp-mcp --environment <env> \
  --image <registry>.azurecr.io/<image>:<tag> \
  --registry-server <registry>.azurecr.io --registry-identity system \
  --ingress external --target-port 8088 --min-replicas 1 --max-replicas 1 \
  --secrets api-key=<key> graph-secret=<client secret> \
  --env-vars ADRP_SERVE_API_KEY=secretref:api-key \
             ADRP_GRAPH_CLIENT_SECRET=secretref:graph-secret
```

Keep at least one replica running so the background pull stays current and
calls avoid a cold start. If the
first revision fails with "unable to pull image using Managed identity", the
new `AcrPull` assignment has not propagated yet; wait a minute and rerun
`az containerapp update` with the same image. The server takes the key as
`x-api-key` or `Authorization: Bearer`. Prefer Container Apps built-in
authentication (Easy Auth with Entra ID) when callers are in the same tenant
and can present an Entra token.

### Copilot Studio and Microsoft 365 Copilot

- **Microsoft 365 Copilot**: [`deploy/m365-agent`](../deploy/m365-agent/README.md)
  is a declarative agent whose action is the ADRP MCP server. `atk provision`
  stores the API key in the Teams Developer Portal key vault and makes the
  agent available in Microsoft 365 Copilot.
- **Copilot Studio**: add a tool of type *Model Context Protocol*, point it at
  `https://<host>/mcp`, and choose API key or OAuth to match the deployment.
- **GitHub Copilot**: use `adrp mcp` locally, or the remote `/mcp` URL, as in
  [`deploy/mcp/copilot-mcp-config.json`](../deploy/mcp/copilot-mcp-config.json).

Instruct the agent to call `adrp_autonomy` before consequential actions and to
treat `ALWAYS_ASK` and `UNRESOLVED` as stop-and-ask.

### Agent 365 Tooling Gateway

Agent 365 can govern ADRP itself. Registered as a bring-your-own MCP server,
`adrp serve` sits behind the Agent 365 Tooling Gateway: an admin approves it
once in the Microsoft 365 admin center, can block it later, sees the tools it
exposes, and every call through the gateway lands in Microsoft Defender. The
agents still get the same four answers; the organisation now also governs the
service that gives them.

| Client | Path to ADRP |
| --- | --- |
| Copilot Studio, Visual Studio Code, Claude Code, GitHub Copilot CLI | Agent 365 Tooling Gateway (`ext_ADRP`) → `adrp serve` |
| Microsoft 365 Copilot declarative agents, Foundry | `adrp serve` `/mcp` or invocations, directly |

Requirements: a Microsoft 365 E7 or Agent 365 licence, the Agent 365 CLI
(`a365`, preview), the "Agent 365 Tools" service principal
(`ea9ffc3e-8a23-4a7d-836d-234d7c7565c1`) in the tenant, and `adrp serve` on a
public HTTPS endpoint with an API key, such as the Container Apps deployment
above.

Register the server:

```sh
# The service principal for "Agent 365 Tools" (ea9ffc3e-8a23-4a7d-836d-234d7c7565c1)
# must exist in the tenant. The CLI reads the tenant from the Azure CLI,
# so select the target tenant first.
az account set --subscription <subscription in the target tenant>
a365 develop-mcp register-external-mcp-server -f register-adrp.json
```

```json
{
  "serverName": "ext_ADRP",
  "serverUrl": "https://<adrp-host>/mcp",
  "authType": "APIKey",
  "apiKey": {"location": "Header", "name": "x-api-key"},
  "publisherName": "<publisher>",
  "description": "Asks ratified ADRP decision records whether an agent may take an action.",
  "tools": [
    {"name": "adrp_resolve", "description": "..."},
    {"name": "adrp_autonomy", "description": "..."},
    {"name": "adrp_registry", "description": "..."},
    {"name": "adrp_discover", "description": "..."},
    {"name": "adrp_report", "description": "..."}
  ]
}
```

- The server name must start with `ext_` and be at most 20 characters, and the
  description at most 80 characters.
- Registration creates `<name>-A365Proxy`, `<name>-PublicClients` and, on the
  service side, `<name> - BYO`. A failed attempt can leave these behind, and the
  CLI does not roll them back. Delete them, and purge them from
  `directory/deletedItems`, before retrying: a leftover `- BYO` app keeps the
  identifier URI, and the retry fails with "identity was modified by another
  request" or an `identifierUris` conflict. A failed attempt can also leave a
  connector with the same display name, which only a new server name gets
  around.
- Grant consent for `Tools.ListInvoke.All` on the `<name> - BYO` app to both
  client apps. If `az ad app permission admin-consent` fails, create
  `oauth2PermissionGrants` (`consentType: AllPrincipals`) through Microsoft
  Graph.
- An admin approves the server in the Microsoft 365 admin center (**Agents >
  Tools > Registry**). The `a365` CLI has no approve command. With an Agent
  365 licence in the tenant, the Graph beta Package Management API can do the
  same thing: `GET /beta/copilot/admin/catalog/packages/{titleId}?$select=id,requestMetadata`
  returns the pending publication request, and `POST
  /beta/copilot/admin/catalog/packages/{titleId}/publish` approves it.
  `{titleId}` is the `mosTitleId` that registration returns, and the calls
  need the delegated `CopilotPackages.ReadWrite.All` scope. Without the
  licence, Graph answers 403 ("Customer must be a licensed for Agent 365").
- On macOS with Homebrew .NET, set `DOTNET_ROOT` to the Homebrew .NET
  `libexec` folder and `DOTNET_ROLL_FORWARD=Major` to run the `a365` tool.

Use the approved server:

- **Copilot Studio**: in the agent's **Tools**, add an MCP server and choose
  `ext_ADRP` from the registry. The first call asks for a one-time connection,
  where the user enters the ADRP API key.
- **Visual Studio Code, Claude Code, GitHub Copilot CLI**: connect through the
  gateway as described in
  [Connect MCP servers to developer clients](https://learn.microsoft.com/microsoft-agent-365/add-mcp-tools-developer-experiences#connect-mcp-servers-to-developer-clients).
- **Block or remove**: **Agents > Tools > Registry** in the Microsoft 365 admin
  center. Blocking stops calls through the gateway; it doesn't stop direct
  calls to `/mcp`, so keep the API key with the gateway connection only.

See [Bring your own MCP server](https://learn.microsoft.com/microsoft-agent-365/admin/manage-byo-mcp-server)
for the full admin flow.

### Evidence: was the answer honoured?

An answer is only half the record. ADRP records the other half in the places
Microsoft's agent platforms already use, and compares it with what the target
system saw.

**Every answer is recorded.** Each `adrp_autonomy` answer carries an
`answer_id`, and each match carries its `record_fingerprint`. `serve` and `mcp`
write one `adrp-guard-event/v1` event per answer:

- to stderr as `adrp event: {…}`, which Container Apps and Foundry send to Log
  Analytics (on by default for `serve`; `ADRP_TELEMETRY_STDERR=0` turns it off);
- to a JSONL ledger with `--ledger` or `ADRP_LEDGER`;
- to any OpenTelemetry collector when `OTEL_EXPORTER_OTLP_ENDPOINT` (or
  `ADRP_OTLP_ENDPOINT`) is set, as OTLP/HTTP JSON `execute_tool` spans with the
  GenAI attributes (`gen_ai.tool.name`, `gen_ai.agent.id`,
  `gen_ai.conversation.id`) plus `adrp.outcome`, `adrp.decisions`,
  `adrp.records` and `adrp.result.sha256`. Foundry tracing, Application
  Insights and Agent 365 observability all ingest this span shape.

**Code agents enforce and record with the guard.** `adrp.guard.Guard` asks
before each tool call, blocks NEVER, runs ALWAYS_ASK and UNRESOLVED only with an
approval, fails closed when ADRP is unreachable, and records the check, the
approval and the action's result. [`deploy/guard-sample`](../deploy/guard-sample/README.md)
shows it in an agent; `adrp guard … -- <command>` does the same for scripts.

**Agents without code report.** `adrp_report` lets a declarative agent record
what happened after an answer: executed, declined, failed, awaiting_approval
or not_done. These events are marked `self_reported`; they are the model's
account, not proof.

**Reconcile against the target system.** `adrp reconcile` joins the events with
the audit log of the system where the action lands, such as Entra
`directoryAudits`, and classifies every answer and every governed action:

| Classification | Meaning |
| --- | --- |
| `satisfied` | NEVER held, approval came before the action, or PROCEED was followed by the action |
| `ignored` | The action happened after NEVER, or after ALWAYS_ASK or UNRESOLVED without an approval |
| `omitted` | The action happened and nobody asked ADRP first |
| `broken` | ADRP could not answer, or the guarded action failed |
| `unconfirmed` | The agent reports the action; the target system has no record of it |

Matching uses the `answer_id` when the target log carries it, and otherwise the
action, target and a time window (`--window`, 15 minutes by default). Without a
shared identifier an `omitted` finding is a strong lead, not proof. Things that
must never happen belong in platform controls as well, such as Conditional
Access, Azure Policy or a deny hook; ADRP explains the rule and reconciliation
shows that it held.

**Agent 365.** Agent 365 adds independent records:

- With a Microsoft 365 E7 or Agent 365 licence assigned, agent telemetry in the
  span shape above appears in Microsoft Defender (`CloudAppEvents`) and
  Microsoft Purview.
- Calls through the [Agent 365 Tooling Gateway](#agent-365-tooling-gateway)
  are logged by Microsoft, not by ADRP or the agent:
  `CloudAppEvents | where ActionType == "ExecuteToolByGateway"` in Defender
  advanced hunting shows which agent called which ADRP tool, and when.

Microsoft 365 already writes a Purview audit record (`CopilotInteraction`) for
each conversation with a Copilot agent, with the user and the prompt, so
together these records show who asked, what ADRP answered, from which record
versions, and what happened next.

## 4. Ratify with Entra, Key Vault and Purview

The meta-spine may carry a `ratification_policy`:

```json
"ratification_policy": {
  "identity": "entra",
  "signature": "required",
  "signing_keys": [
    {"kid": "https://contoso-intent.vault.azure.net/keys/adrp/0123…", "kty": "RSA", "n": "…", "e": "AQAB"}
  ],
  "record_label": "ISEE Decision Record"
}
```

| Field | Effect |
| --- | --- |
| `identity: entra` | Every governed record needs `ratification.identity`, proven through Microsoft Graph. If the ratifying domain has a `ratifier_group`, the identity must name that group. |
| `signature: required` | Every governed record needs a detached RS256 JWS in `signature_ref`, made by a key pinned in `signing_keys`. |
| `record_label` | The Purview retention label that `adrp publish` applies. `adrp pull` rejects a governed record from SharePoint whose file does not carry this label, so an edited or unlabelled copy dropped into a registered library is never imported. Local folder sources have no labels and are not checked. |

Rules that keep the policy honest:

- `identity: entra` requires `signature: required`. Without a signature the
  identity block is plain JSON that anyone can edit.
- With `identity: entra`, `ratifier_domain` must be a registered authority or
  the court domain (compared case-insensitively). An unregistered domain
  cannot be used to avoid a `ratifier_group`.
- The policy covers governed records (those with a `governance` block).
  `verify-signatures` reports an unsigned governed record as `missing` and
  exits non-zero.
- Records with duplicate JSON keys are rejected, so every reader sees the
  bytes that were fingerprinted and signed.

A governed record that fails the policy loses standing and is excluded from
resolution with the reason. The meta-spine is the trust anchor: it must satisfy
its own policy, and a new meta-spine version must also satisfy the policy of
the version it replaces (its predecessor must be in the decision paths). If
either check fails, resolution reports an error, autonomy answers
`UNRESOLVED`, and ISEE preflight stops.

```bash
# Pin the public key once, in the meta-spine.
adrp keys export --key-id https://contoso-intent.vault.azure.net/keys/adrp/0123…

# Ratify: proves the signed-in Entra user, checks the ratifier group, signs in Key Vault.
adrp ratify --target .github/decision-drafts/SEC-014.json --output .github/decisions/SEC-014.v001.json \
  --confirmed-by alex@contoso.com --ratifier-domain security-council \
  --approval-meaning "Approved for production identity." \
  --context-fingerprint sha256:… --confirm-execution-contract \
  --registry .github/decisions \
  --verify-identity entra --sign-key https://contoso-intent.vault.azure.net/keys/adrp/0123…

# Verify offline, without calling Azure.
adrp verify-signatures .github/decisions --registry .github/decisions

# Publish to the authority's registered library and apply the retention label.
adrp publish --target .github/decisions/SEC-014.v001.json --registry .github/decisions
```

```mermaid
sequenceDiagram
    participant Human as Ratifier
    participant CLI as adrp ratify
    participant Graph as Microsoft Graph
    participant KV as Key Vault
    participant SP as SharePoint
    Human->>CLI: ratify with verify-identity and sign-key
    CLI->>Graph: GET /me and checkMemberGroups
    Graph-->>CLI: user, tenant and group membership
    CLI->>KV: sign SHA-256 of fingerprint plus envelope
    KV-->>CLI: RS256 signature
    CLI-->>Human: immutable signed record
    Human->>SP: adrp publish (upload, then retention label)
```

What the signature covers: the record fingerprint plus the whole ratification
envelope, including `identity`, except `signature_ref` itself. Editing the
approval meaning, the ratifier or the identity after signing invalidates it.

The signing input is the record fingerprint plus the envelope, serialised as
JSON with sorted keys, no insignificant whitespace and UTF-8 characters left
unescaped (`json.dumps(sort_keys=True, separators=(",", ":"),
ensure_ascii=False)`). It is not RFC 8785; other verifiers must reproduce this
form. Pinned keys are not yet tied to domains: any pinned key verifies any
domain's ratification.

What it does not prove: Entra identity is checked by the client at ratification
time. The signature, made with a Key Vault key whose use is restricted by Azure
RBAC, is what lets a later reader trust that check. Restrict `sign` on the key
to the people or workflow allowed to ratify.

## Testing without a tenant

Point the clients at a fake endpoint:

| Variable | Purpose |
| --- | --- |
| `ADRP_GRAPH_BASE` | Graph base URL (default `https://graph.microsoft.com/v1.0`); also for sovereign clouds. |
| `ADRP_GRAPH_TOKEN`, `ADRP_KEYVAULT_TOKEN` | Bearer tokens; otherwise a managed identity, then `az account get-access-token`, is used. The Azure CLI's Graph token covers identity checks but not SharePoint files. |
| `ADRP_KEYVAULT_INSECURE_HOSTS` | Comma-separated hosts allowed to use `http` key ids (tests only). |
| `ADRP_DECISIONS` | Default decision paths for `serve` and `mcp`. |
| `ADRP_PULL_EVERY`, `ADRP_PULL_DESTINATION`, `ADRP_PULL_CONFIRM_SCOPE`, `ADRP_PULL_ACCEPT_AUTHORITY`, `ADRP_PULL_ACCEPTANCE_BASIS`, `ADRP_PULL_ACCEPTED_BY` | Defaults for the matching `serve` pull options. |
| `ADRP_GRAPH_CLIENT_ID`, `ADRP_GRAPH_TENANT_ID` | Multi-tenant app for reading records in another tenant; proves itself with the managed identity's federated assertion. |
| `ADRP_GRAPH_CLIENT_SECRET` | Client secret for that app, only where federation is impossible. |
| `ADRP_LOGIN_BASE` | Entra login host (default `https://login.microsoftonline.com`); for sovereign clouds and tests. |
| `ADRP_SERVE_API_KEY` | API key required by `serve`. |
| `ADRP_ACS_POLICIES` | Tool-to-action map; `serve` then issues Agent Control Specification remote policies. |
| `ADRP_AUTHZEN_ROUTES` | API gateway route map for AuthZEN enforcement points. |
| `ADRP_PUBLIC_URL` | Base URL for AuthZEN discovery when a proxy hides `Host` and `X-Forwarded-Proto`. |
| `ADRP_LEDGER` | JSONL file for `adrp-guard-event/v1` events from `serve`, `mcp` and `guard`. |
| `ADRP_TELEMETRY_STDERR` | `0` stops `serve` writing `adrp event:` lines to stderr; `1` turns them on for `mcp`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` | OpenTelemetry collector for `execute_tool` spans (`ADRP_OTLP_ENDPOINT`, `ADRP_OTLP_HEADERS` override). |

`tests/test_platforms.py` runs pull, discovery, identity, signing, publishing
and the service against an in-process fake of Graph and Key Vault.

The same flows have also run against a real Microsoft 365 tenant (OneDrive
folders as registered sources) and a real Key Vault key: publish, discover,
pull with standing, conflict detection, Entra identity with a ratifier group,
Key Vault signatures, tamper detection, `serve --pull-every`, and MCP over HTTP
and stdio. Purview labelling reached Graph before any label existed in that
tenant; when a label call fails after upload, `publish` reports the uploaded
URL so the label can be applied by hand. The record label was then created and
published with Security & Compliance PowerShell (`New-ComplianceTag
-IsRecordLabel`, `New-RetentionCompliancePolicy`, `New-RetentionComplianceRule
-PublishComplianceTag`, from a session opened with `Connect-IPPSSession
-EnableSearchOnlySession`). Label policies take up to a day to distribute
before Graph can apply the label.

Microsoft 365 SharePoint MCP discovery ran against the Agent 365 remote server
with a token for its own app (`Tools.ListInvoke.All`). Work IQ authenticated
but returned 403 until the tenant has a Work IQ billing policy. The container
image was built and probed with Docker (readiness, MCP and invocations).

The same image then served both hosted surfaces from records pulled live from
OneDrive in the records tenant: the Foundry hosted agent over invocations, and
Container Apps over MCP for the [Microsoft 365 Copilot agent](../deploy/m365-agent/README.md).
In Microsoft 365 Copilot the agent connected with the vault-stored key, listed
the tools, answered "May I disable MFA on the customer platform?" with `NEVER`
citing SEC-001 and SEC-010, and declined to quote statements it had not
retrieved.
