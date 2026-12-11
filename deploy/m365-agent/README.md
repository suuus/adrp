# ADRP Intent agent for Microsoft 365 Copilot

A declarative agent for Microsoft 365 Copilot whose only action is the ADRP MCP
server (`adrp serve` → `/mcp`). Ask "May I disable MFA on the customer
platform?" and it calls `adrp_autonomy`, answers `NEVER`, `ALWAYS_ASK`,
`PROCEED` or `UNRESOLVED`, and cites the ratified records behind the answer.

The agent discovers the server's tools at runtime, so new ADRP tools appear
without a new package. It authenticates with the server's API key
(`ADRP_SERVE_API_KEY`), which provisioning stores in the Teams Developer Portal
key vault; the app package holds only the registration ID.

## Prerequisites

- An `adrp serve` endpoint reachable over HTTPS with an API key, for example
  from `cd ../azure && azd up` ([`deploy/azure`](../azure/README.md)), which
  also sets this agent's URL and key.
- A Microsoft 365 tenant with Microsoft 365 Copilot and custom app upload
  allowed.
- The Microsoft 365 Agents Toolkit CLI: `npm install -g @microsoft/m365agentstoolkit-cli`.

## Provision

```bash
cd deploy/m365-agent
# Skip both if deploy/azure set them: the URL in env/.env.dev, the key in env/.env.dev.user.
# env/.env.dev: ADRP_MCP_URL=https://<host>/mcp
umask 077; echo "SECRET_ADRP_MCP_API_KEY=<api key>" > env/.env.dev.user
atk auth login m365 --tenant <tenant id>
atk provision --env dev -i false
```

Provisioning registers the API key, validates the package, and makes the agent
available to you (`AGENT_SCOPE=shared`). The `SHARE_LINK` written to
`env/.env.dev` opens it in Microsoft 365 Copilot. To change the agent later,
raise `version` in `appPackage/manifest.json` and provision again; Microsoft 365
rejects a republish with the same version. Run `atk publish --env dev`
to submit it to the organisation's catalogue for admin approval.

The agent runs wherever Microsoft 365 Copilot runs declarative agents; it was
verified in Microsoft 365 Copilot chat. Copilot Studio can use the same endpoint directly
as a Model Context Protocol tool.
