---
name: adrp-import
description: >-
  Preserve external ADRP records verbatim and record local standing in a source
  sidecar. USE FOR: SharePoint, repository, catalogue, or policy-system ADRP
  sources. DO NOT USE FOR: converting prose or modifying source records.
license: MIT
metadata:
  version: 0.2.0
  user-invocable: true
---

## Procedure

1. Resolve the `adrp` CLI.
2. Retrieve the canonical JSON without rewriting it.
3. Run `adrp validate`, `adrp assess`, and `adrp fingerprint`.
4. Present source URI, exact identity, fingerprint, lifecycle, authority, scope,
   and assessment.
5. Ask `Accept`, `Preserve`, or `Ignore`.
6. `Accept` requires eligibility plus explicit local scope confirmation,
   authority acceptance, acceptance basis, and confirming identity.
7. Run `adrp import` with the approved disposition inputs. When the repository
   has a meta-spine registry, pass `--registry <decision paths>` so standing
   (registered authority, registered source, enumerated topics, lineage) is
   checked; denied standing keeps the import at `needs_review`.
8. Validate the new sidecar with `adrp validate-source`.
9. Report snapshot and sidecar paths separately.

## Pulling registered sources

When the meta-spine registers SharePoint or folder sources, prefer `adrp pull`
over one-by-one imports:

1. Run `adrp pull --registry <decision paths> --destination <imported dir>
   --dry-run` (add `--authority <domain>` or `--source <url>` to narrow it).
2. Present `would_import`, `skipped`, `conflict`, and `rejected` items with
   their standing reasons.
3. Only after the human approves acceptance, rerun without `--dry-run` with
   `--confirm-scope --accept-authority --acceptance-basis … --accepted-by …`.
4. Treat any `conflict` (changed bytes for an immutable version) as drift: do
   not overwrite; ask the source authority to publish a new `record_version`.

Graph access uses `az login` or `ADRP_GRAPH_TOKEN`. Never paste tokens into
chat or records.

Never inject source URI, ETag, retrieval time, or local acceptance into canonical
JSON. Future, expired, review-due, unratified, or authority-unresolved records
cannot be accepted. Do not transfer acceptance to changed bytes.

