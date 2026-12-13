---
name: adrp-write
description: >-
  Draft ADRP records from explicit or strongly evidenced decisions. USE FOR:
  decision-bearing intent in prose, policy, meetings, or conventional ADRs. DO
  NOT USE FOR: generic goals, facts, silent ratification, or invented policy.
license: MIT
metadata:
  version: 0.2.0
  user-invocable: true
---

## Inputs

Use accessible source material, user statements, and existing records. Preserve
literal source locations. Classify source authority separately from location.

## Procedure

1. Resolve the `adrp` CLI and run `--version`.
2. Detect existing `ape-decision-record/v1` documents first. Route those to
   `adrp-read` or `adrp-import`; never duplicate them as candidates.
3. Separate goals, facts, constraints, guidance, and choices.
4. Create a candidate only for an explicit or strongly evidenced choice.
5. Present statement, scope, standing, alternatives, rationale, four-domain
   trade-offs, consequences, autonomy, lifecycle, relationships, and gaps.
   Propose an `execution_contract` with `mapped_controls` only when existing
   ASRP gate and Evidence IDs are known; otherwise use `unresolved`. A
   deliberate `no_additional_controls` disposition needs a concise basis.
   Never invent controls or claim that a mapping proves legal or regulatory
   compliance. The contract is a proposal until a human confirms it at
   ratification.
6. Ask `Draft`, `Revise`, or `Skip`.
7. On `Draft`, scaffold the record with `adrp new` at
   `.github/decision-drafts/<ID>.json`. Drafts always go there, never under
   `.github/decisions/`: ISEE digests that governed directory, so a changing
   draft makes preflight stale and would share identity with its ratified
   copy. Ratified records go under `.github/decisions/` (for example
   `.github/decisions/<ID>/v001.json`), written only by `adrp ratify`.
   It writes canonical JSON with status `draft`, `ratification:null`, a fresh
   `record_id`, honest unknowns (`unknown`, `null`, empty arrays), and the
   missing information in `gaps`. It refuses to overwrite an existing file.

   ```bash
   adrp new --decision-id ADR-EXAMPLE --title "Short title" \
     --statement "The decision as stated by its authority." \
     --scope "exact scope" [--scope …] [--owner "Owning team"] \
     [--authority-status user-confirmed|authoritative|advisory|conflicting|unknown] \
     [--proceed "action"] [--always-ask "action"] [--never "action"] \
     [--control GATE_ID:EVIDENCE_REQUIREMENT_ID … | --no-additional-controls "basis"] \
     [--source-uri "literal source location"] \
     --output .github/decision-drafts/ADR-EXAMPLE.json
   ```

   - `--control` proposes a blocking `mapped_controls` entry requiring
     `passed`; `--no-additional-controls` records a deliberate
     `no_additional_controls` basis. Without either the contract is
     `unresolved` and `adrp ratify` refuses it.
   - `--authority-status` defaults to `unknown`. `adrp resolve` treats a
     ratified record as active only when it is `authoritative` or
     `user-confirmed`; set it only when the user or source establishes it.
8. Then edit only the fields you have evidence for (problem, stakeholders,
   drivers, alternatives, rationale, trade-offs, deciders, sources, lifecycle,
   consequences, implementation, relationships) and remove each gap you close.
   Leave the rest as scaffolded. Do not read the installed `adrp` package
   source to learn the format; use `adrp new`, `adrp new --help`, and the
   validator's error messages.
9. Run `adrp validate --target <draft>` and `adrp fingerprint --target <draft>`.
10. Report the proposed contract, path, identity, fingerprint, remaining gaps,
    and that the draft is inactive.

Never invent authority, people, dates, evidence, policy, or alternatives.
Validation failure leaves no success claim. Do not ratify, commit, or push.

