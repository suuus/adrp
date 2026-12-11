# Reference architecture: one rule of law, from Microsoft 365 to GitHub Copilot

This is the reference architecture for running ISEE's Intent and Evidence
layers across an enterprise's Microsoft estate. Decisions are written once,
by the authorities that own them, in Microsoft 365. One service resolves
them. Every agent, from a person's Microsoft 365 Copilot to a developer's
GitHub Copilot CLI, gets the same answer to *may I?*, and the organisation can
show afterwards whether that answer was honoured.

Everything here is open source and runs from this repository. The details of
each piece are in [Federated Intent on Microsoft 365 and Foundry](PLATFORMS.md).

## The architecture

```mermaid
flowchart TB
    subgraph M365["Microsoft 365: where decisions live"]
        BOARD["Board library<br/>meta-spine registry"]
        SEC["Security library"]
        BIZ["Business library"]
    end
    subgraph TRUST["Trust"]
        ENTRA["Entra ID<br/>who ratified"]
        KV["Key Vault<br/>nothing changed"]
        PV["Purview<br/>record label, retention"]
    end
    subgraph AZURE["Azure: one resolution service"]
        SVC["adrp serve<br/>Container Apps: /mcp<br/>Foundry: /invocations"]
        LEDGER["Answers recorded<br/>Log Analytics, ledger, OpenTelemetry"]
    end
    subgraph SURFACES["Every agent asks: may I?"]
        M365C["Microsoft 365 Copilot<br/>ADRP Intent agent"]
        A365["Agent 365 Tooling Gateway<br/>Copilot Studio, VS Code, Claude Code"]
        FOUNDRY["Foundry agents<br/>and code, with the guard"]
        GHC["GitHub Copilot CLI<br/>ISEE suite, adrp mcp"]
    end
    subgraph EVIDENCE["Evidence: was it honoured?"]
        TARGET["Target audit logs<br/>Entra, Azure, Git"]
        AUDIT["Purview CopilotInteraction<br/>Defender ExecuteToolByGateway"]
        REC["adrp reconcile"]
    end

    BOARD & SEC & BIZ -- "adrp pull, every 60 s" --> SVC
    ENTRA & KV & PV -. "ratify, sign, label" .-> SEC
    SVC --> M365C
    SVC --> A365
    SVC --> FOUNDRY
    SEC -- "adrp pull into .github/decisions" --> GHC
    SVC --> LEDGER
    LEDGER --> REC
    TARGET --> REC
    AUDIT --> REC
```

| Layer | What it does | Built from |
| --- | --- | --- |
| Decisions | Each authority publishes ratified records in its own library. The board's meta-spine says who may decide what. | SharePoint or OneDrive, `adrp publish` |
| Trust | Proves who ratified, that nothing changed since, and keeps the record against edits and deletion. | Entra ID, Azure Key Vault, Microsoft Purview |
| Resolution | Pulls only from registered libraries, checks standing, and answers NEVER, ALWAYS ASK, PROCEED or UNRESOLVED. Read-only; fails closed. | `adrp serve` on Azure Container Apps and as a Foundry hosted agent |
| Surfaces | Puts the question in front of every agent, wherever people and code work. | Microsoft 365 Copilot, Agent 365 Tooling Gateway, Foundry, GitHub Copilot CLI |
| Evidence | Records every answer, enforces it in code where possible, and checks it against what actually changed. | Answer events, the guard, `adrp_report`, `adrp reconcile`, Purview and Defender |

## Pick your surface

| Surface | How it reaches ADRP | How the answer is enforced | Evidence |
| --- | --- | --- | --- |
| Microsoft 365 Copilot | The ADRP Intent declarative agent ([`deploy/m365-agent`](../deploy/m365-agent/README.md)) calls `/mcp` with an API key from the Teams Developer Portal vault. | The agent's instructions: lead with the outcome, never treat ALWAYS ASK or UNRESOLVED as permission. | `adrp_report` (self-reported), Purview `CopilotInteraction` |
| Copilot Studio | `ext_ADRP` from the Agent 365 registry, or `/mcp` directly. | Agent instructions and topic design. | Defender `ExecuteToolByGateway`, answer events |
| VS Code, Claude Code | Through the Agent 365 Tooling Gateway. | The client's tool approvals. | Defender `ExecuteToolByGateway`, answer events |
| Foundry agents and custom code | The invocations protocol or `/mcp`, wrapped in `adrp.guard.Guard`. | Code: NEVER blocks, ALWAYS ASK waits for approval, unreachable fails closed. | Guard events with the result of each action |
| Pipelines and scripts | `adrp guard … -- <command>`. | Exit codes 3, 4, 5 stop the pipeline. | Guard ledger |
| Policy engines (AuthZEN PEPs, Agent Control Specification hosts) | `POST /access/v1/evaluation(s)`, or ACS remote policies at `/v1/tenants/{tenant}/policies/{policy}` ([guide](POLICY_ENGINES.md)). | The engine: PROCEED allows; NEVER denies; ALWAYS ASK and UNRESOLVED are denies a human may lift. | Answer events; each verdict carries the answer digest |
| GitHub Copilot CLI | The ISEE suite resolves the same records pulled into `.github/decisions`; `adrp mcp` locally, or the remote `/mcp` or gateway URL. | ISEE preflight, gates and hooks: NEVER is blocked, ALWAYS ASK needs `isee approve`. | AERP Evidence bundles, answer events |

## Deploy it

1. **Decisions.** Register each authority's library in the meta-spine and
   publish ratified records there
   ([Pull from SharePoint](PLATFORMS.md#1-pull-from-sharepoint),
   [Ratify with Entra, Key Vault and Purview](PLATFORMS.md#4-ratify-with-entra-key-vault-and-purview)).
2. **The service, with one command.** Put the meta-spine in
   `deploy/azure/decisions`, then:

   ```bash
   cd deploy/azure
   azd env set ADRP_PULL_EVERY 60          # optional: read the registered libraries every minute
   azd up
   ```

   This provisions Log Analytics, a container registry, a managed identity,
   a Container Apps environment and the app, builds the image in Azure, checks
   that the service answers, and hands its MCP URL and key to the Microsoft
   365 Copilot agent. Pulling also needs the acceptance settings and, for
   records in another tenant, a Graph app; see
   [`deploy/azure`](../deploy/azure/README.md).
3. **Microsoft 365 Copilot.** `cd ../m365-agent && atk provision --env dev`, or
   set `ADRP_PROVISION_M365_AGENT=true` before `azd up` to do it in the same
   run.
4. **Foundry (optional).** `cd deploy/foundry && azd up` deploys the same image
   as a Foundry hosted agent for Entra-authenticated code callers.
5. **Agent 365 (optional).** Register the service as a bring-your-own MCP
   server so admins approve it once and Defender logs every call
   ([Agent 365 Tooling Gateway](PLATFORMS.md#agent-365-tooling-gateway)).
6. **GitHub Copilot.** Install the ISEE suite and initialise the repository:

   ```bash
   copilot plugin marketplace add suuus/isee-plugins
   copilot plugin install isee-suite@isee
   isee init
   adrp pull --source <registered library> --destination .github/decisions
   ```

   To ask the shared service instead of local records, add the remote server
   from [`deploy/mcp/copilot-mcp-config.json`](../deploy/mcp/copilot-mcp-config.json).
7. **Evidence.** Run `adrp reconcile` on a schedule against the audit log
   where governed actions land, for example Entra `directoryAudits`, and let
   it fail loudly ([Evidence](PLATFORMS.md#evidence-was-the-answer-honoured)).

## Design choices

- **One image, many doors.** The same container serves Foundry, Container
  Apps, Microsoft 365 Copilot, Copilot Studio and GitHub Copilot, so every
  surface gets the same answer from the same records.
- **The registry decides, not search.** Work IQ and the SharePoint MCP server
  find candidates; only a pull from a registered library, with standing,
  makes a record count.
- **Fail closed.** No record with standing means UNRESOLVED, never an implied
  yes. An unreachable service means the guard runs nothing.
- **Platform controls still apply.** Things that must never happen also
  belong in Conditional Access, Azure Policy or a deny hook. ADRP explains the
  rule; Evidence shows it held.
- **Rules for the engines you already run.** ADRP does not replace a policy
  engine. It gives AuthZEN decision points and Agent Control Specification
  hosts rules whose authority can be traced to who ratified them.
- **Read-only service, human-owned records.** `adrp serve` never writes
  decisions. People ratify; the service only answers.
