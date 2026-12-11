# ADRP on Azure Container Apps, with one command

The reference deployment of `adrp serve` for the
[reference architecture](../../docs/REFERENCE_ARCHITECTURE.md). One `azd up`
provisions:

- Log Analytics, which receives the service's `adrp event:` answer records;
- a container registry, which builds the repository's `Dockerfile` in Azure;
- a user-assigned managed identity with `AcrPull`, also used for Microsoft
  Graph when records are pulled from SharePoint;
- a Container Apps environment and the `adrp` app, with one replica, external
  HTTPS ingress, `/mcp` and `/invocations` behind an API key.

```bash
cd deploy/azure
azd auth login
azd up
```

azd asks for an environment name, subscription and region, generates the API
key, deploys, waits until the service answers, and sets up the
[Microsoft 365 Copilot agent](../m365-agent/README.md): the MCP URL in
`../m365-agent/env/.env.dev` and the key in `../m365-agent/env/.env.dev.user`
(not committed; the Agents Toolkit reads only `SECRET_` values from it). Read the key with
`azd env config get infra.parameters.adrpApiKey`, or set your own first with
`azd env set ADRP_SERVE_API_KEY <key>`.

Verified on a fresh azd environment (azd 1.40): `azd up` provisioned and
deployed in about two minutes after the first Container Apps environment was
created. The service then pulled the security team's records from OneDrive in
another tenant and answered NEVER to "Disable MFA" with SEC-001 and SEC-010.

## Options

Set these with `azd env set` before `azd up` (or rerun `azd provision`):

| Variable | Effect |
| --- | --- |
| `ADRP_SERVE_API_KEY` | Use this key instead of a generated one. |
| `ADRP_PULL_EVERY` | Pull from the meta-spine's registered libraries every N seconds. |
| `ADRP_PULL_DESTINATION` | Folder for pulled records, for example `/decisions/imported`. |
| `ADRP_PULL_CONFIRM_SCOPE`, `ADRP_PULL_ACCEPT_AUTHORITY` | `1` lets the service accept records from registered authorities without a person per pull. |
| `ADRP_PULL_ACCEPTANCE_BASIS`, `ADRP_PULL_ACCEPTED_BY` | What the service records as the reason for, and the name behind, that acceptance. |
| `ADRP_GRAPH_CLIENT_ID`, `ADRP_GRAPH_TENANT_ID` | Read records in another tenant through a multi-tenant app, proven by the managed identity. |
| `ADRP_GRAPH_CLIENT_SECRET` | Client secret for that app, only where federation is impossible. Stored as a Container Apps secret. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Send `execute_tool` spans to an OpenTelemetry collector. |
| `ADRP_ACS_POLICIES` | Serve Agent Control Specification policies from a tool map in [`policy-engines`](policy-engines/README.md), for example `/policy-engines/acs.json`. |
| `ADRP_AUTHZEN_ROUTES` | Map API gateway routes to governed actions for AuthZEN gateway PEPs, for example `/policy-engines/authzen-routes.json`. |
| `ADRP_PROVISION_M365_AGENT` | `true` runs `atk provision` for the Microsoft 365 Copilot agent after deploy. |

The image holds no decisions, so a fresh deployment answers UNRESOLVED to
everything. Add reviewed snapshots, at least the meta-spine, with
`COPY decisions /decisions` in the `Dockerfile`. With `ADRP_PULL_EVERY` set,
the service then reads every library the meta-spine registers by itself; see
[Serve resolution to every agent](../../docs/PLATFORMS.md#3-serve-resolution-to-every-agent).

## Check it

```bash
url=$(azd env get-value ADRP_URL)
key=$(azd env config get infra.parameters.adrpApiKey | tr -d '"')
curl -s "$url/mcp" -H "x-api-key: $key" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"adrp_autonomy","arguments":{"scope":"customer platform","action":"Disable MFA"}}}'
```

Policy engines use the same URL and key: AuthZEN at `$url/access/v1/evaluation`
and, with `ADRP_ACS_POLICIES` set, ACS policies at
`$url/v1/tenants/<tenant>/policies/<policy>`. `deploy/acs-sample` runs a real ACS
agent host against it.

Answers are in Log Analytics:

```kusto
ContainerAppConsoleLogs_CL
| where Log_s startswith "adrp event:"
```

## Remove it

```bash
azd down --purge
```
