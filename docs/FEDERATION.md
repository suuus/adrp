# Federated Intent: a rule of law for decision records

ADRP 0.3 lets an enterprise keep Intent where each authority already works. Business,
security, legal and platform domains can each publish valid decision records from
their own SharePoint library, repository or policy system. ADRP decides,
deterministically, which of those records bind an agent for a given scope and
action.

The model follows the governance theory of the ISEE Framework. Authority comes from
an enumerated constitution, not from location. A record is legitimate only if it
can trace a chain to a higher authority. Conflicts between authorities are resolved
by published rules rather than by whoever wrote last.

Everything here is optional and additive. A record without a `governance` block
validates, fingerprints and resolves exactly as it did in ADRP 0.2.

## Contents

1. [Altitudes and kinds](#1-altitudes-and-kinds)
2. [The meta-spine registry](#2-the-meta-spine-registry)
3. [Standing and traceability](#3-standing-and-traceability)
4. [Resolution order](#4-resolution-order)
5. [Silencing, ordering and precedent](#5-silencing-ordering-and-precedent)
6. [Separation of powers at ratification](#6-separation-of-powers-at-ratification)
7. [Importing from federated sources](#7-importing-from-federated-sources)
8. [Challenges and Evidence](#8-challenges-and-evidence)
9. [Enterprise choices](#9-enterprise-choices)

## 1. Altitudes and kinds

```mermaid
flowchart TD
    EXT["External · imported statute<br/>regulator or binding standard<br/>de_jure | de_facto"]
    subgraph ORG["Organisation"]
        direction LR
        SPINE[["Meta-spine registry<br/>topics · sources · court<br/>exclusive | floor"]]
        CONST["Constitution"]
    end
    subgraph DOM["Domain authorities"]
        direction LR
        SEC["Security<br/>identity · secrets"]
        BIZ["Business<br/>pricing"]
        LEG["Legal<br/>data residency · retention"]
    end
    CELL["Cell · team statute"]
    AGENT["Agent · operating record"]
    EXT -. authorises .-> LEG
    SPINE --> CONST
    CONST --> SEC & BIZ & LEG
    SEC --> CELL
    CELL --> AGENT
```

Arrows point from the authority to the record that cites it in `derives_from`.

Intent flows down: lower altitudes may tighten higher law, never loosen it.
Legitimacy is traced up through `derives_from`.

A `governance` block places a record in the hierarchy of law:

```json
"governance": {
  "kind": "statute",
  "altitude": "domain",
  "authority_domain": "security",
  "topics": ["identity"],
  "derives_from": ["CONST-001"]
}
```

`altitude` is where the record sits. Lower altitudes may tighten higher law, but
they may not loosen it.

| Altitude | Typical author |
|---|---|
| `external` | Regulator, law, binding standard |
| `organisation` | Board, executive or constitutional body |
| `domain` | Security, business, legal, platform |
| `cell` | A team or product cell |
| `agent` | An agent-specific operating record |

`kind` says what the record does:

| Kind | Purpose | Kind-specific key |
|---|---|---|
| `constitution` | Root organisational law; may enumerate topics | none |
| `statute` | Ordinary Intent issued by an authority | none |
| `imported-statute` | External law adopted as `de_jure` (binding) or `de_facto` (adopted practice). Always `external` altitude | `force` |
| `meta-spine` | The registry of authorities, topics, sources and the enterprise conflict rule | `registry` |
| `silencing` | A time-bounded, scoped suspension of named records | `suspension` |
| `ordering` | A scoped lexical priority between domains on one topic | `priority` |
| `precedent` | A ruling on a challenge that confirms or suspends records | `ruling` |

`constitution`, `statute` and `imported-statute` records must declare at least one
topic. The procedural kinds (`meta-spine`, `silencing`, `ordering` and `precedent`)
govern other records rather than topics.

## 2. The meta-spine registry

The meta-spine is a ratified record, usually scoped to `*`, that makes the
federation explicit:

```json
"governance": {
  "kind": "meta-spine",
  "altitude": "organisation",
  "authority_domain": "board",
  "topics": [],
  "derives_from": [],
  "registry": {
    "enumerated_topic_mode": "exclusive",
    "court_domain": "governance-court",
    "authorities": [
      {
        "domain": "security",
        "altitude": "domain",
        "topics": ["identity", "secrets"],
        "sources": ["https://contoso.sharepoint.com/sites/security/Decisions/"]
      }
    ]
  }
}
```

- `authorities` lists every domain with standing, its altitude, the topics
  enumerated to it, and the source prefixes it may publish from.
- A topic may be enumerated to only one authority.
- `court_domain`, when set, is the only domain whose precedents have jurisdiction.
- `enumerated_topic_mode` is the enterprise's rule for trespass:
  - `exclusive` (the default recommendation): a record from another domain on an
    enumerated topic is **void**.
  - `floor`: the record stays active but its `proceed` statements are stripped,
    so it can only tighten (`always_ask`, `never`) and never grant permission.

At most one meta-spine may be active for a scope. Two active registries are a
resolution error, and ISEE preflight stops.

```mermaid
flowchart LR
    subgraph SP["SharePoint, repositories, policy systems"]
        S1["sites/security/Decisions"]
        S2["sites/business/Decisions"]
        S3["sites/legal/Decisions"]
    end
    REG[["Meta-spine<br/>security → identity, secrets<br/>business → pricing<br/>legal → data residency"]]
    IMP{{"adrp import --registry"}}
    REPO[".github/decisions<br/>snapshot + standing sidecar"]
    S1 & S2 & S3 --> IMP
    REG -. checks authority, source,<br/>topics, lineage .-> IMP
    IMP -- "standing: granted" --> REPO
    IMP -- "standing: denied" --> REVIEW["needs_review"]
```

See [the example meta-spine](examples/SPINE-ENTERPRISE.v1.json).

## 3. Standing and traceability

Legitimacy flows down an unbroken `derives_from` chain:

- `meta-spine`, `constitution`, `imported-statute` and any `external` record are
  roots.
- Every other governed record must name at least one ancestor in `derives_from`,
  and every ancestor must be active, governed, and at the same or a higher
  altitude.
- The chain must actually reach a root. Circular lineage, such as two statutes
  deriving from each other, has no standing.
- When a meta-spine is active, the issuing `authority_domain` must be registered.
  The court domain counts as registered.

A record that fails any of these checks is excluded with an `untraceable:` or
`no standing:` reason. The check runs again after silencing, precedent and
supremacy. A suspended or voided ancestor therefore takes its descendants with it.

Effects follow legitimacy. If a silencing, precedent, supersession or invalidation
issuer loses standing during resolution, the resolver discards its effects and
runs again until no effect rests on an illegitimate issuer.

## 4. Resolution order

`adrp resolve` keeps its existing stages for lifecycle, local import standing,
scope, highest version, supersession, invalidation and dependencies. It then
applies federated law in this order:

1. **Registry:** find the single active meta-spine.
2. **Standing and traceability:** exclude records without standing or lineage.
3. **Silencing:** exclude records named by an in-scope, unexpired silencing record
   that has authority over them.
4. **Precedent:** exclude records suspended by a precedent with jurisdiction.
   Governed records then apply their own `supersedes` and `invalidates` targets.
   This also needs authority over the target. Ungoverned records keep their
   ADRP 0.2 behaviour among themselves but cannot supersede or invalidate a
   governed record (`relationship_without_authority`).
5. **Enumerated supremacy:** void trespassing records (`exclusive`) or strip their
   `proceed` statements (`floor`). Constitutions and `external` records are exempt.
6. **Standing again:** remove descendants of anything excluded above and any
   record whose `depends_on` lost an active target, repeating until stable.
7. **Topic control:** for every topic with more than one active record, name the
   controlling record using the first rule that decides:
   1. `precedent`: a ruling names the controlling record;
   2. `ordering`: an in-scope ordering record ranks the domains;
   3. `enumerated_supremacy`: the registry enumerates the topic to one domain;
   4. `lex_specialis`: one record derives, directly or transitively, from all the
      others;
   5. `lex_superior`: one record sits at a strictly higher altitude;
   6. `lex_posterior`: all records share one authority and exactly one has the
      latest effective instant, compared in UTC; ties stay unresolved;
   7. otherwise `unresolved`, with a `topic_conflict_unresolved` warning.

```mermaid
flowchart TD
    A["Active, in-scope, highest versions"] --> B["1 · Standing<br/>registered authority, lineage reaches a root"]
    B --> C["2 · Silencing<br/>scoped, expiring"]
    C --> D["3 · Precedent<br/>ruling on a challenge"]
    D --> E["4 · Supremacy<br/>exclusive: void · floor: strip PROCEED"]
    E --> F["5 · Standing and dependencies again"]
    F --> G["6 · Topic control"]
    G --> H{"Autonomy<br/>NEVER > ALWAYS ASK > PROCEED"}
    F -. "an issuer lost standing:<br/>discard its effects and rerun" .-> B
```

```mermaid
flowchart TD
    T["Several active records on one topic"] --> P{"Precedent names<br/>a controlling record?"}
    P -- yes --> W1["precedent"]
    P -- no --> O{"Ordering ranks<br/>the domains?"}
    O -- yes --> W2["ordering"]
    O -- no --> N{"Topic enumerated<br/>to one domain?"}
    N -- yes --> W3["enumerated_supremacy"]
    N -- no --> L{"One derives from<br/>all the others?"}
    L -- yes --> W4["lex_specialis"]
    L -- no --> U{"One sits strictly<br/>higher?"}
    U -- yes --> W5["lex_superior"]
    U -- no --> Q{"Same authority, one<br/>latest effective?"}
    Q -- yes --> W6["lex_posterior"]
    Q -- no --> X["unresolved<br/>PROCEED becomes ALWAYS ASK"]
```

The result gains a `governance` object:

```json
"governance": {
  "registry": "SPINE-001",
  "enumerated_topic_mode": "exclusive",
  "topics": [
    {"topic": "identity", "records": ["SEC-001", "SEC-002"], "controlling": "SEC-002", "rule": "lex_specialis"}
  ]
}
```

Active entries for governed records also carry `governance` and `effective_at`. In
floor mode they carry `voided_autonomy`. Existing keys are unchanged, so ASRP and
ISEE keep working.

### Autonomy

`adrp autonomy` still merges matched boundaries strictly:

```text
NEVER > ALWAYS ASK > PROCEED
```

A floor never becomes a ceiling, because a stricter record always wins. There is
one new rule: if every matching permission comes from records on topics whose
conflict is `unresolved`, the outcome becomes `ALWAYS_ASK` and those topics are
listed in `escalated_topics`. An independent, uncontested permission still
yields `PROCEED`. An unresolved conflict of laws cannot authorise autonomous
action.

### Exclusive or floor

```mermaid
flowchart LR
    R["Business record on identity<br/>(owned by Security)<br/>PROCEED: disable MFA on kiosks<br/>NEVER: share admin accounts"]
    R -- exclusive --> V["void<br/>whole record excluded"]
    R -- floor --> F["kept, tightening only<br/>PROCEED removed<br/>NEVER kept"]
```

## 5. Silencing, ordering and precedent

**Silencing** suspends named records for a scope until `lifecycle.expires_at`,
which is mandatory. A silencing record has authority over a target when it comes
from the target's own domain or from the same or a higher altitude. A `de_jure`
imported statute can only be silenced from `external` altitude. The active
meta-spine cannot be silenced, suspended or superseded; it changes only through
a new ratified version. A silencing record without authority is ignored, with a
`silencing_without_authority` warning.

**Ordering** records a scoped lexical priority, such as
`["security", "business"]` for `data residency`, so a known tension is settled
once rather than argued case by case.

**Precedent** records a ruling. It must cite at least one challenge in
`challenge_refs`. It may name a `controlling` record for the topic and may suspend
others. When the registry names a `court_domain`, only that domain's precedents
have jurisdiction. Without one, precedents need `organisation` altitude or higher.
Otherwise the ruling is ignored, with a `precedent_without_jurisdiction` warning.

## 6. Separation of powers at ratification

For any record with a `governance` block, `adrp ratify` requires:

- `--ratifier-domain`, which must differ from the record's `authority_domain`, so
  at least one approver sits outside the proposing domain;
- a `--confirmed-by` identity that is neither a listed decider nor the decision
  owner, so nobody ratifies their own law;
- a set `lifecycle.expires_at`, so law sunsets by default and must be renewed
  deliberately.

The ratifier domain is stored as `ratification.ratifier_domain`. It is outside the
fingerprint, like the rest of the envelope, so `adrp validate` enforces these rules
on every ratified governed record, not only during `adrp ratify`. Editing the
envelope cannot bypass them. These rules do not apply to records without a
governance block.

A meta-spine may go further with a `ratification_policy`: Entra-verified
ratifier identity, membership of a per-authority `ratifier_group`, and a Key
Vault signature over the fingerprint and envelope. Records that fail it lose
standing. See [PLATFORMS.md](PLATFORMS.md#4-ratify-with-entra-key-vault-and-purview).

## 7. Importing from federated sources

```bash
adrp import --target fetched/SEC-001.json \
  --snapshot .github/decisions/imported/SEC-001/v001.json \
  --metadata-output .github/decisions/imported/SEC-001/v001.source.json \
  --source-uri "https://contoso.sharepoint.com/sites/security/Decisions/SEC-001.json" \
  --registry .github/decisions \
  --confirm-scope --accept-authority \
  --acceptance-basis "Registered security source" --accepted-by "platform owner"
```

With `--registry`, ADRP resolves the candidate together with the registry set,
so import and resolution apply one rule. It confirms that:

- the record carries a governance block;
- its authority is registered, or it is an `external` record;
- the source URI starts with one of that authority's registered sources;
- no topic trespasses on another authority's enumeration in `exclusive` mode;
- the record would survive resolution: registered authority, root-reaching
  lineage, active dependencies, not void, silenced, suspended or invalidated;
- it would not change or remove the active registry.

A court domain has standing for precedents but publishes only from sources it is
given. List it in `registry.authorities`, with its sources, to import its
rulings.

The sidecar records `standing` as `granted` or `denied` with reasons. An import
without standing is never `accepted`. It stays `needs_review` even when the
acceptance flags are passed.

Discovery tools such as Work IQ or the Microsoft 365 SharePoint MCP server may
find candidate records. Only the exact bytes, fetched and imported this way,
become Intent. `adrp pull` runs this import for every registered source, and
`adrp discover` classifies search hits against the registry. See
[Federated Intent on Microsoft 365 and Foundry](PLATFORMS.md).

## 8. Challenges and Evidence

```mermaid
sequenceDiagram
    participant D as ADRP decision
    participant E as AERP Evidence
    participant C as Court domain
    participant R as adrp resolve
    E->>D: assessment or drift bound to the decision fingerprint
    C->>C: ratify precedent citing the Evidence in challenge_refs
    C-->>D: ruling.suspended or ruling.controlling
    R->>R: exclude the suspended record, the topic follows the ruling
```

A challenge is Evidence, not Intent. Capture it in AERP as an assessment or drift
record bound to the challenged decision's fingerprint. The ruling is Intent: a
ratified `precedent` record whose `challenge_refs` cite that Evidence. An upheld
challenge suspends the decision through `ruling.suspended`. A rejected challenge can
confirm the controlling record. Either way, the trail runs from Evidence to Intent
and is replayable.

## 9. Enterprise choices

ADRP enforces the mechanism. The enterprise decides the rule:

| Choice | Where it lives |
|---|---|
| Exclusive or floor for enumerated topics | `registry.enumerated_topic_mode` |
| Which domains have standing and which topics they own | `registry.authorities` |
| Where each authority may publish | `registry.authorities[].sources` |
| Who rules on challenges | `registry.court_domain` |
| Standing priorities between domains | `ordering` records |
| How long law lasts | `lifecycle.expires_at` on every governed record |

Changing any of these is itself a decision: a new, ratified, immutable version of
the meta-spine.
