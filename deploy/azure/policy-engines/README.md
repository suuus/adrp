# Policy engine maps

Put an Agent Control Specification tool map here, for example `acs.json`, and
point the service at it:

```bash
azd env set ADRP_ACS_POLICIES /policy-engines/acs.json
azd up
```

ACS hosts then download compiled policies from
`https://<service>/v1/tenants/{tenant_id}/policies/{policy_id}` with the API key
as a bearer token. The map format is in
[docs/POLICY_ENGINES.md](../../../docs/POLICY_ENGINES.md). AuthZEN is always on at `/access/v1/evaluation`. API gateways send the HTTP
method and route template instead of a governed action; give them a route map
such as `authzen-routes.json`:

```bash
azd env set ADRP_AUTHZEN_ROUTES /policy-engines/authzen-routes.json
```
