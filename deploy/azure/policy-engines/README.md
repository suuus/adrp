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
[docs/POLICY_ENGINES.md](../../../docs/POLICY_ENGINES.md). AuthZEN needs no
map: `/access/v1/evaluation` is always on.
