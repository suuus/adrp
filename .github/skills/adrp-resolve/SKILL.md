---
name: adrp-resolve
description: >-
  Resolve applicable active ADRP records and agent autonomy for a scope or
  proposed action. USE FOR: plans, implementation choices, guardrails, and
  permission questions. DO NOT USE FOR: inventing scope or resolving authority
  conflicts without a human.
license: MIT
metadata:
  version: 0.2.0
  user-invocable: true
---

## Procedure

1. Resolve the `adrp` CLI.
2. Obtain exact scope values; do not broaden or paraphrase them.
3. Run `adrp resolve <paths> --scope "<scope>"`.
4. Inspect `active`, `excluded`, `warnings`, `errors`, `governance`, and
   `summary`. Report void, untraceable, silenced, and suspended exclusions, and
   the controlling record and rule for each governed topic.
5. If the user proposes an action, run:
   `adrp autonomy <paths> --scope "<scope>" --action "<action>"`.
6. Apply outcomes:
   - `NEVER`: refuse while applicable;
   - `ALWAYS_ASK`: obtain specific approval immediately before action;
   - `PROCEED`: proceed only within the resolved scope;
   - `UNRESOLVED`: ask for clarification or a decision.
   An `ALWAYS_ASK` caused by `escalated_topics` means an unresolved conflict of
   laws; route it to an ordering record or precedent rather than choosing.
7. Retain decision ID, record ID, version, fingerprint, scope, and outcome in the
   plan or trace.

Exclusions such as `identity not verified`, `unsigned`, or `invalid signature`
mean the record failed the meta-spine's ratification policy; report them and
suggest `adrp verify-signatures <paths> --registry <paths>`.

Outside a repository, the same resolution is available from `adrp mcp` (stdio)
or an `adrp serve` endpoint as the `adrp_resolve` and `adrp_autonomy` tools.

Errors block a resolved-policy claim. Warnings and gaps remain visible. Never
select between genuine authority conflicts by convenience, recency, or source
prestige.

