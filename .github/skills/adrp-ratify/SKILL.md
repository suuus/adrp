---
name: adrp-ratify
description: >-
  Human approval gate for ADRP drafts. USE FOR: creating a new immutable
  ratified version after complete review. DO NOT USE FOR: automated approval,
  specialist certification, overwrite, commits, or pushes.
license: MIT
metadata:
  version: 0.1.0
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
  `--ratifier-domain <domain>` for governed records) to a new `vNNN.json`, run
  `adrp validate --require-ratified`, then `adrp render` to a new Markdown view.
- **Revise:** change only the mutable draft, then repeat validation and review.
- **Stop:** write no ratified artifact.

Silence is not approval. Never overwrite an immutable version. Never claim that
ratification is legal, security, privacy, or compliance certification.

