#!/bin/sh
# An API gateway asks ADRP before every request, over OpenID AuthZEN 1.0.
#
#   deploy/authzen-sample/run.sh                      # offline: adrp serve in a container
#   ADRP_ENDPOINT=https://<adrp host> ADRP_SERVE_API_KEY=<key> deploy/authzen-sample/run.sh
#
# Needs Docker (or colima). Images come from mcr.microsoft.com; adrp's install
# uses $PIP_INDEX_URL (default: Microsoft's approved PyPI proxy).
set -eu
cd "$(dirname "$0")"
export PIP_INDEX_URL=${PIP_INDEX_URL:-https://packagefeedproxy.microsoft.io/pypi/simple}
if [ -n "${ADRP_ENDPOINT:-}" ]; then
  export ADRP_PDP_URL=${ADRP_ENDPOINT%/} COMPOSE_PROFILES=
else
  export ADRP_SERVE_API_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
  export ADRP_PDP_URL=http://adrp:8088 COMPOSE_PROFILES=offline
fi
export AUTHZEN_PDP_AUTH_CONFIG=$(printf '{"ADRP":{"token":"Bearer %s"}}' "$ADRP_SERVE_API_KEY" | base64 | tr -d '\n')
trap 'docker compose down -t 1 >/dev/null 2>&1' EXIT
docker compose up -d --build --quiet-pull >/dev/null 2>&1 || docker compose up -d --build
# The gateway's PEP reads the caller from the bearer token's sub claim.
token=$(python3 -c "import base64,json; e=lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b'=').decode(); print(e({'alg':'HS256','typ':'JWT'})+'.'+e({'sub':'helpdesk-bot@contoso.example'})+'.sample')")
# Wait for ADRP and the gateway without making a governed call.
if [ -z "${ADRP_ENDPOINT:-}" ]; then
  until docker compose exec -T adrp python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8088/readiness')" 2>/dev/null; do sleep 1; done
fi
until code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:9000/health); [ "$code" != 000 ] && [ "$code" != 503 ]; do sleep 1; done
call() {
  code=$(curl -s -o /tmp/authzen-sample.out -w '%{http_code}' -X "$1" -H "Authorization: Bearer $token" -H 'x_authzen_gateway_pdp: ADRP' "http://127.0.0.1:9000$2")
  printf '  %-6s %-30s %s  %s\n' "$1" "$2" "$code" "$(cat /tmp/authzen-sample.out)"
}
echo "Through the gateway, as helpdesk-bot:"
call GET /users/ana/sign-ins
call POST /users/ana/password-reset
call DELETE /users/ana/mfa
echo
echo "What the API itself recorded (its own audit log):"
docker compose logs --no-log-prefix api | grep AUDIT || echo "  nothing"
if [ -z "${ADRP_ENDPOINT:-}" ]; then
  echo
  echo "What ADRP answered:"
  docker compose logs --no-log-prefix adrp | grep '^adrp event:' | sed 's/^adrp event: //' |
    python3 -c "import json,sys; [print('  {outcome:<11} {action:<26} decisions={decisions} actor={actor}'.format(**json.loads(l))) for l in sys.stdin]"
fi
