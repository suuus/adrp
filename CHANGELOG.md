# Changelog

All notable changes to ADRP will be documented here.

## Unreleased

## 0.3.0 - 2026-12-10

### Added

- Federated Intent: optional `governance` block with kind, altitude, issuing
  authority, topics, and `derives_from` lineage.
- `meta-spine` registry records with enumerated topics, registered sources, an
  optional court domain, and an enterprise `enumerated_topic_mode`
  (`exclusive` or `floor`).
- Resolution applies standing and traceability, silencing, precedent, and
  enumerated supremacy, and reports per-topic control (precedent, ordering,
  enumerated supremacy, lex specialis, lex superior, lex posterior).
- `adrp autonomy` escalates `PROCEED` to `ALWAYS_ASK` on unresolved conflicts
  of laws and reports `escalated_topics`.
- `adrp import --registry` checks standing; sidecars record `standing`.
- `adrp ratify --ratifier-domain`; governed records require a cross-domain
  ratifier, forbid self-ratification, and must set `expires_at`.
- `docs/FEDERATION.md` and an example meta-spine registry.

### Compatibility

- Records without `governance` validate, fingerprint, and resolve unchanged.
  Resolution output gains a `governance` object; existing keys are unchanged.

## 0.2.0

- Add human-confirmed, fingerprinted execution contracts to ADRP Intent.
- Require a confirmed, resolved contract before ratification.
- Position ADRP as the durable Intent record layer of the ISEE Framework.
- Document the fingerprint-preserving handoff from ADRP Intent to AERP Evidence.
- Add an end-to-end ADRP and AERP setup guide.

## 0.1.0 - 2026-10-01

### Added

- Ape Decision Record Profile v1 and source-sidecar schema.
- Standard-library `adrp` CLI.
- Validation, canonical fingerprints, lifecycle assessment, immutable
  ratification, Markdown rendering, verbatim imports, and source refresh checks.
- Record inspection, set verification, scope resolution, autonomy evaluation,
  and relationship graphs.
- ADRP agent with write, read, import, quality, resolve, ratify, and drift
  skills.
- CAFE(S) source-intake, intent-fitness, record-fitness, and
  projection-fitness assessments with a deterministic validation contract.
- Human and agent documentation with a schema-valid worked example.
- Unit, integration, resolution, tamper, lifecycle, and packaging tests.
