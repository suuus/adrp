#!/bin/sh
# Check the deployed service and hand its MCP URL and key to the
# Microsoft 365 Copilot agent project.
set -eu
url=$(azd env get-value ADRP_URL)
if ! key=$(azd env get-value ADRP_SERVE_API_KEY 2>/dev/null) || [ -z "$key" ]; then
  key=$(azd env config get infra.parameters.adrpApiKey | tr -d '"')
fi

i=0
until body=$(curl -sS -m 10 "$url/readiness" 2>/dev/null) && echo "$body" | grep -q '"status"'; do
  i=$((i + 1))
  if [ "$i" -ge 30 ]; then
    echo "adrp did not answer at $url/readiness" >&2
    exit 1
  fi
  sleep 5
done
if echo "$body" | grep -q '"not_ready"'; then
  echo "adrp is running but has no decisions yet: $body" >&2
  echo "Add the meta-spine to deploy/azure/decisions and run azd deploy." >&2
fi

tools=$(curl -fsS "$url/mcp" -H "x-api-key: $key" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | grep -o '"name": *"adrp_[a-z]*"' | wc -l | tr -d ' ')
echo "adrp is ready: $url/mcp ($tools tools)"

agent_dir="../m365-agent/env"
# The Agents Toolkit reads ordinary settings from .env.dev and only SECRET_*
# values from .env.dev.user.
tmp=$(mktemp)
grep -v '^ADRP_MCP_URL=' "$agent_dir/.env.dev" > "$tmp" || true
printf 'ADRP_MCP_URL=%s/mcp\n' "$url" >> "$tmp"
mv "$tmp" "$agent_dir/.env.dev"
umask 077
user_env="$agent_dir/.env.dev.user"
touch "$user_env"
tmp=$(mktemp)
grep -v '^SECRET_ADRP_MCP_API_KEY=' "$user_env" > "$tmp" || true
printf 'SECRET_ADRP_MCP_API_KEY=%s\n' "$key" >> "$tmp"
mv "$tmp" "$user_env"
echo "Set ADRP_MCP_URL in $agent_dir/.env.dev and the API key in $user_env."

if [ "$(azd env get-value ADRP_PROVISION_M365_AGENT 2>/dev/null || true)" = "true" ]; then
  if command -v atk >/dev/null 2>&1; then
    (cd ../m365-agent && atk provision --env dev --interactive false)
  else
    echo "ADRP_PROVISION_M365_AGENT=true but atk is not installed: npm install -g @microsoft/m365agentstoolkit-cli" >&2
    exit 1
  fi
else
  echo "Next: cd ../m365-agent && atk provision --env dev"
fi
