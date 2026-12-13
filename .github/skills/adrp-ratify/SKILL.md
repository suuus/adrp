---
name: adrp-ratify
description: >-
  Human approval gate for ADRP drafts. USE FOR: creating a new immutable
  ratified version after complete review. DO NOT USE FOR: automated approval,
  specialist certification, overwrite, commits, or pushes.
license: MIT
metadata:
  version: 0.2.0
  user-invocable: true
---

## Gate

Resolve the CLI and validate the draft. Present:

- exact decision statement and scope;
- alternatives, selected option, and rationale;
- authority and provenance;
- security, cost, compliance, and operational trade-offs;
- consequences, risks, implementation, and evidence;
- the exact execution contract: disposition, basis, and any mapped gate IDs,
  Evidence requirement IDs, required results, and blocking flags;
- relationships and dependencies;
- autonomy boundaries;
- lifecycle, gaps, and warnings;
- exact context fingerprint and approval meaning.

If the contract is missing or unresolved, return it for revision. Otherwise
ask `Approve`, `Revise`, or `Stop` for the displayed draft and contract.

For a record with a `governance` block, also show kind, altitude, authority
domain, topics, and `derives_from`, and confirm that the ratifier sits outside the
proposing domain, is not a decider or the owner, and that `expires_at` is set.

- **Approve:** run `adrp ratify --confirm-execution-contract` (plus
  `--ratifier-domain <domain>` for governed records) from the draft in
  `.github/decision-drafts/<ID>.json` to a new
  `.github/decisions/<ID>/vNNN.json`, run
  `adrp validate --require-ratified`, then `adrp render` to a new Markdown view.
  When the meta-spine has a `ratification_policy`, also pass
  `--registry <decision paths>`, and `--verify-identity entra` and/or
  `--sign-key <pinned Key Vault key id>` as the policy requires;
  `--confirmed-by` must be the signed-in Entra user. Offer
  `adrp publish --target <vNNN.json> --registry <paths>` afterwards to upload
  the record to the authority's registered library with its retention label.
  When the policy sets `record_label`, `adrp pull` rejects governed records
  from SharePoint that lack that label, so publish rather than upload by hand.
- **Revise:** change only the mutable draft, then repeat validation and review.
- **Stop:** write no ratified artifact.

Silence is not approval. Never overwrite an immutable version. Never claim that
ratification is legal, security, privacy, or compliance certification.

