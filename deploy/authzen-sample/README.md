# AuthZEN gateway sample

An API gateway that asks ADRP before every request, over
[OpenID AuthZEN 1.0](https://openid.net/specs/authorization-api-1_0.html). The
gateway is Envoy with the AuthZEN working group's own ext_authz enforcement
point, built from its interop repository
([`openid/authzen`](https://github.com/openid/authzen/tree/main/interop/authzen-api-gateways/envoy-gateway))
at a pinned commit. The only addition is `adrp_pdp.go`, which registers ADRP
as a decision point; the enforcement code is unchanged.

```bash
deploy/authzen-sample/run.sh            # offline, from the repository root
```

| Container | What it is |
| --- | --- |
| `gateway` | Envoy, with every request checked by `authorizer` first (`envoy.yaml`). |
| `authorizer` | The interop PEP. It matches the request to a route in `openapi.json`, takes the caller from the bearer token's `sub`, and asks the PDP with the HTTP method as the action and the route as the resource. |
| `api` | A stand-in identity admin API that keeps its own audit log of every change it applies. |
| `adrp` | `adrp serve` with one sample decision, SEC-001, and `routes.json`, which tells ADRP which governed action each route performs. Offline only. |

```text
Through the gateway, as helpdesk-bot:
  GET    /users/ana/sign-ins            200  {"done": "Read sign-in logs", "user": "ana"}
  POST   /users/ana/password-reset      401  unauthorized
  DELETE /users/ana/mfa                 401  unauthorized

What the API itself recorded (its own audit log):
AUDIT {"time": "…", "action": "Read sign-in logs", "target": "ana"}

What ADRP answered:
  PROCEED     Read sign-in logs          decisions=['SEC-001'] actor=identity:helpdesk-bot@contoso.example
  ALWAYS_ASK  Reset a user's password    decisions=['SEC-001'] actor=identity:helpdesk-bot@contoso.example
  NEVER       Disable MFA                decisions=['SEC-001'] actor=identity:helpdesk-bot@contoso.example
```

The denied requests never reach the API, so its audit log shows only the read.
A plain gateway has no approval step, so ALWAYS ASK is a deny there, like
NEVER; ADRP's answer says which it was, and that a human could lift it.

## Against a deployed service

With `deploy/azure` deployed and
`ADRP_AUTHZEN_ROUTES=/policy-engines/authzen-routes.json`:

```bash
cd deploy/azure
ADRP_ENDPOINT=$(azd env get-value ADRP_URL) \
ADRP_SERVE_API_KEY=$(azd env config get infra.parameters.adrpApiKey | tr -d '"') \
../authzen-sample/run.sh
```

The authorizer then calls the deployed service over HTTPS with the API key, and
the answers come from the records it pulled from SharePoint. They are in Log
Analytics as `adrp event:` lines with `"tool": "authzen"`.

Images come from `mcr.microsoft.com`; Go modules from the Go module proxy; the
offline `adrp` install uses `$PIP_INDEX_URL` (default: Microsoft's approved
PyPI proxy). Needs Docker or colima with Compose.
