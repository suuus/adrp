#!/bin/sh
# Run the ACS sample end to end in a Linux container. ACS publishes Linux x86-64
# wheels only, so on Apple silicon this runs under emulation.
#
#   deploy/acs-sample/run.sh                       # offline: adrp serve in the container
#   ADRP_ENDPOINT=https://<adrp host> ADRP_SERVE_API_KEY=<key> \
#     ACS_TENANT=contoso ACS_POLICY=helpdesk ACS_TOOLS=disable_mfa,reset_password \
#     deploy/acs-sample/run.sh                     # live: your deployed adrp serve
#
# Python packages come from $PIP_INDEX_URL; the default is Microsoft's approved
# PyPI proxy. The base image comes from mcr.microsoft.com.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
INDEX=${PIP_INDEX_URL:-https://packagefeedproxy.microsoft.io/pypi/simple}
exec docker run --rm --platform linux/amd64 -v "$ROOT:/adrp:ro" -e PIP_INDEX_URL="$INDEX" \
  -e ADRP_ENDPOINT="${ADRP_ENDPOINT:-}" -e ADRP_SERVE_API_KEY="${ADRP_SERVE_API_KEY:-}" \
  -e ACS_TENANT="${ACS_TENANT:-contoso}" -e ACS_POLICY="${ACS_POLICY:-release-bot}" -e ACS_TOOLS="${ACS_TOOLS:-}" \
  mcr.microsoft.com/azurelinux/base/python:3.12 sh -euc '
python3 -m venv /venv && . /venv/bin/activate
pip install -q --disable-pip-version-check /adrp "agent-control-spec==0.4.0b2" "agent-control-spec-remote-policy==0.4.0b2"
HOST=/adrp/deploy/acs-sample/host.py
if [ -n "$ADRP_ENDPOINT" ]; then
  exec python $HOST --endpoint "$ADRP_ENDPOINT" --tenant "$ACS_TENANT" --policy "$ACS_POLICY" --poll 300 --tools "$ACS_TOOLS"
fi
cd /tmp && cp /adrp/deploy/acs-sample/acs.json .
python /adrp/deploy/acs-sample/records.py initial decisions
adrp serve --decisions decisions --acs-policies acs.json --ledger answers.jsonl 2>serve.log &
until python -c "import urllib.request; urllib.request.urlopen(\"http://127.0.0.1:8088/liveness\")" 2>/dev/null; do sleep 0.5; done
python $HOST --endpoint http://127.0.0.1:8088 \
  --tools deploy_with_open_finding,waive_finding,run_security_scan,delete_environment \
  --then "python /adrp/deploy/acs-sample/records.py change decisions"
echo; echo "Policies served:"; grep -c "GET /v1/tenants" serve.log
'
