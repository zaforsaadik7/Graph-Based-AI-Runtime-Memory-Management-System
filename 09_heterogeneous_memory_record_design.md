# Heterogeneous Memory Record Design

**Milestone:** Prototype-readiness, item 3: node/edge record contract.  
**Status:** The user has approved the universal-preservation requirement, layered model, minimum source envelope, common typed-record wrapper, typed semantic frames, graph-projection/extensibility baseline, and the detailed Fact/Claim payload together with the research outputs and mitigation plan. The source and memory schema remain extensible; approval does not claim universal semantic coverage or settle implementation/evaluation details. Unprocessable inputs remain preserved as generic source records for later retrieval/reprocessing.  
**Requirement:** The memory intake should accept any kind of record without forcing it into a fact triple or discarding its original content.

## 1. What can be guaranteed

The design can guarantee **intake and preservation** for payloads the storage layer can receive: retain the original bytes or text, record their declared media type and provenance, and keep them available even if no parser understands them.

It cannot honestly guarantee that the system will correctly interpret every future file format, modality, domain-specific structure, or corrupted payload. Understanding needs a suitable parser/model, and that component can fail or be unavailable. Therefore, distinguish:

- **Accepted and preserved:** the original input is safely recorded, identified, scoped, and retrievable as a source item.
- **Parsed:** a format-aware component can read its structure or content.
- **Semantically interpreted:** a validated extractor produces typed memory records or graph relationships.
- **Indexed for retrieval:** available modalities are indexed using their supported search methods.

Unsupported or failed parsing must never erase the original item or cause invented graph facts. It should be marked `unsupported`, `failed`, or `partially_processed` and remain available for later reprocessing when a suitable adapter exists.

## 2. Research basis

- **Media type standards:** IANA media types provide a standard way to label payload formats; RFC 6838 describes media-type registration and is updated by RFC 9694 for top-level media types. This is a useful content-type identifier, not a promise that our system has a parser for every type. [RFC 6838](https://www.rfc-editor.org/rfc/rfc6838/) [RFC 9694](https://www.rfc-editor.org/rfc/rfc9694)
- **Provenance:** W3C PROV-O models provenance using entities, activities, and agents. It is a useful conceptual basis for recording original inputs, processing steps, and the model/tool responsible for derived records. We need not adopt PROV-O serialization or an RDF database to use these ideas. [PROV-O](https://www.w3.org/TR/prov-o/)
- **Linked graph representation:** JSON-LD offers an extensible JSON serialization for linked data. It can help express typed records and links across changing schemas, but it is not itself a storage engine or a requirement to use RDF. [JSON-LD 1.1](https://www.w3.org/TR/json-ld/)
- **Agent-memory precedent:** Graphiti keeps episode content as source records and represents extracted semantic facts as named, time-aware relationships linked to their source episodes. This supports preserving source material alongside graph interpretation; its model is a precedent, not an automatic answer for every modality. [Graphiti source episode model](https://github.com/getzep/graphiti/blob/main/graphiti_core/nodes.py) [Graphiti fact relationship model](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py)

## 3. Recommended three-layer model

### Layer A: Immutable source item

Every accepted input first becomes a source item, independent of whether semantic extraction succeeds.

Recommended common fields:

- Stable `source_id`.
- Payload reference: inline text/JSON for small records, or a storage pointer for larger/binary content.
- Declared media type (for example, `text/plain`, `application/pdf`, `image/png`, `audio/...`, or a vendor-specific type) and optional file name/encoding.
- Original source/conversation/turn/span identifiers, when applicable.
- Scope/access-control identifier.
- `recorded_at` (when our system received it) and any source-provided timestamp kept separately.
- Provenance: who/what supplied it and any parent/source item it came from.
- Content digest for detecting accidental changes and duplicate payloads; this is a normal content hash, not a Merkle-tree retrieval design.
- Processing state and the parser/extractor versions attempted.

The stored original is the evidence of record. A normalized or extracted representation never replaces it.

### Approved minimum source-item envelope

Every accepted input should use the same required envelope, regardless of modality. The payload is stored inline only when practical; otherwise the envelope contains a durable object-storage reference. Exactly one payload form is required.

| Field | Required? | Purpose |
|---|---|---|
| `source_id` | Yes | Stable unique ID for this received source item. |
| `scope_id` | Yes | User/workspace/agent access boundary inherited by derived records. |
| `payload` or `payload_ref` | One required | Original text/structured value, or a durable reference to original bytes. Never replace it with parsed text. |
| `declared_media_type` | Yes, `unknown` allowed | Sender-provided type, if any; record `unknown` rather than guessing. |
| `recorded_at` | Yes | Time the memory service received the item. This is not necessarily when the content was true or created. |
| `provenance` | Yes | Origin kind and source identity where available (for example, conversation turn, user upload, API/tool result, or imported file). |
| `content_digest` | Yes when payload bytes can be read | Detect accidental changes and byte-identical duplicates; record the hash algorithm with the digest. It is an integrity aid, not a semantic identity test. |
| `source_metadata` | Optional extensible object | Original filename, encoding, URL, message/channel IDs, source-provided timestamps, locale, and modality-specific metadata. Unknown fields are retained. |
| `parent_source_id` / `container_locator` | Optional | Links a file extracted from an archive/email/document to its parent and identifies its position, such as archive member path or attachment ID. |
| `supersedes_source_id` | Optional | Links a corrected/re-uploaded source item to the earlier item without erasing it. This is source revision/provenance, not the graph fact `UPDATES` relation. |

Parser and extractor attempts should be recorded as separate **processing-run records**, each with its own run ID, source ID, adapter/model name and version, configuration, start/end time, status (`complete`, `partial`, `failed`, `unsupported`), warnings, and output IDs. This lets the same original source be reprocessed with a new adapter without changing its source envelope or losing earlier outputs. The processing-run record may itself be represented as provenance metadata; the prototype storage encoding remains open.

Illustrative shape (not a finalized serialization or database schema):

```json
{
  "source_id": "src_...",
  "scope_id": "scope_...",
  "payload_ref": "object://...",
  "declared_media_type": "application/pdf",
  "recorded_at": "2026-11-27T10:30:00Z",
  "provenance": {"kind": "user_upload", "actor_id": "user_..."},
  "content_digest": {"algorithm": "sha256", "value": "..."},
  "source_metadata": {"filename": "notes.pdf"}
}
```

**Decision:** Approved by the user on 2026-11-27. These are the minimum source-envelope fields, with parser attempts kept in separate processing-run records and modality-specific fields stored under extensible metadata. The serialization/storage implementation remains open.

### Layer B: Typed memory records

Zero or more typed interpretations may be attached to a source item. Each derived record has its own stable ID, type, schema version, source links, creation/recorded time, confidence or validation state where applicable, and typed payload.

Initial type families to support through extensible schemas:

- `Fact` or claim: subject, meaningful relation, object/value, qualifiers, valid-time interval, recorded time, assertion status, and evidence references.
- `Event`: event type, participants/entities, event time or interval, location/context if present, and evidence references.
- `Preference`, `GoalOrPlan`, `Procedure`, `ObservationOrExperience`, and `Summary`: typed data with explicit source links and a label distinguishing directly stated content from derived interpretation.
- `ArtifactOrDocument`: metadata plus a pointer to the preserved source; parsed sections/chunks may be attached as additional source-derived records.
- `GenericRecord`: fallback for a supported payload whose semantics are unknown or not yet modeled. It preserves declared metadata and source linkage without fabricated facts.

The list is extensible. A newly encountered record type can be preserved as generic first, then receive a parser/schema later. Adding a type must not require changing the core source envelope.

### Approved common wrapper for each typed memory record

Each interpretation produced from a source should have a common wrapper, while its `payload` follows the schema for its record type. This keeps provenance, time, validation, and lifecycle fields consistent across facts, events, preferences, procedures, summaries, and generic records.

| Field | Required? | Purpose |
|---|---|---|
| `memory_id` | Yes | Stable unique ID for this derived record/version. |
| `record_type` | Yes | Type such as `Fact`, `Event`, `Preference`, `GoalOrPlan`, `Procedure`, `ObservationOrExperience`, `Summary`, `ArtifactOrDocument`, or `GenericRecord`. |
| `schema_version` | Yes | Identifies the payload schema used to interpret the record. |
| `payload` | Yes | Type-specific structured content; it may be opaque text for `GenericRecord`, but must not be forced into a fact triple. |
| `source_refs` | Yes | One or more source IDs and precise locators where available (turn/span, JSON path, row/cell, page/region, file/line, or media time). |
| `interpretation_kind` | Yes | Distinguishes `direct` source content from `derived` interpretation. Query-time inferences are labeled separately and are not automatically stored as direct facts. |
| `recorded_at` | Yes | When this memory version was created in the system. Kept distinct from source receipt time and the time the content was true. |
| `valid_time` | For time-bearing content; otherwise unknown | When the claim/event applies, including start/end and whether boundaries are known, approximate, or open. Unknown time is explicitly unknown, not guessed. |
| `validation_state` | Yes | Processing/review state such as `candidate`, `validated`, `needs_review`, or `rejected`; extraction confidence alone does not mean validated. |
| `confidence` | Optional | Calibratable extraction estimate, kept separate from evidence and validation state. |
| `lifecycle_state` | Yes | System availability state using the P-09 lifecycle vocabulary: `ACTIVE`, `ARCHIVED`, `DELETE_PENDING`, or `DELETED`. Temporal version status (for example, a version no longer selected for current-state queries because a supported successor updates it) is separate; historical versions remain addressable when authorized and not deleted. |
| `scope_id` | Yes | Must match or be narrower than the source access scope; a derived item cannot widen access. |

Example shape (illustrative; not a finalized storage schema):

```json
{
  "memory_id": "mem_...",
  "record_type": "Fact",
  "schema_version": "1.0",
  "payload": {
    "subject": "Project Atlas",
    "relation": "USES_FRAMEWORK",
    "object": "FastAPI",
    "assertion_status": "asserted"
  },
  "source_refs": [{"source_id": "src_...", "locator": {"kind": "turn_span", "start": 18, "end": 42}}],
  "interpretation_kind": "direct",
  "recorded_at": "2026-11-27T10:31:00Z",
  "valid_time": {"start": null, "end": null, "precision": "unknown"},
  "validation_state": "candidate",
  "lifecycle_state": "active",
  "scope_id": "scope_..."
}
```

The detailed Fact/Claim payload, including qualifiers, negation, uncertainty, attribution, and temporal intervals, is approved in the later Fact/Claim section of this document and its linked mitigation review. Implementation thresholds and experimental validation remain outstanding. The common wrapper does not replace meaningful graph relations or the accepted `UPDATES` and `EXTENDS` links between memory versions.

**Decision:** Approved by the user on 2026-11-27. Every typed memory record uses the shared wrapper, with semantic fields held in a versioned type-specific `payload` and each record linked to source evidence.

### Approved typed semantic-frame representation

I recommend improving the simple subject–relation–object shape into a **typed semantic frame** inside the already-approved typed-record wrapper. The frame represents one meaning-bearing item, with a frame kind and named roles. A binary fact remains easy to express, but a relation that naturally has three or more participants does not have to be squeezed into a binary edge plus vague qualifiers.

The W3C note on n-ary relations describes this exact modeling issue: purchases, for example, can involve buyer, seller, item, price, and purpose; it recommends representing a relation instance when the relationship itself has several meaningful participants or attributes. This is a design precedent, not a requirement to adopt RDF/OWL. [W3C: Defining N-ary Relations on the Semantic Web](https://www.w3.org/TR/swbp-n-aryRelations/)

#### A. Common frame shape

| Field | Required? | Purpose |
|---|---|---|
| `frame_kind` | Yes | Identifies what is being represented, such as `state_claim`, `relation_claim`, `event`, `rule`, `definition`, or `procedure_step`. Detailed type schemas remain separate. |
| `predicate` | Yes for claim/relation/event frames | The meaningful relation, action, state, or concept, such as `USES_FRAMEWORK`, `FRIEND_OF`, `TRANSFER`, or `LOCATED_IN`. It should resolve to a versioned definition when one exists. |
| `arguments` | Yes | A list of named roles and values. A simple binary fact uses roles such as `subject` and `object`; a transfer event can use `lender`, `borrower`, `amount`, and `currency`. |
| `qualifiers` | Optional | Additional typed context not already represented by a participant role. Each qualifier is explicitly classified as either `extra_detail` (adds information without changing the claim's truth scope) or `truth_scope` (limits when/where/for whom/under what condition the claim applies). |
| `polarity` | Yes for claims | Positive or negative proposition. |
| `epistemic_status` | Yes for claims | Whether the content is asserted, possible, uncertain, disputed, or unknown; this describes the claim's status, not objective truth. |
| `modality` | Yes for claims | Whether it is actual, planned, hypothetical, conditional, or counterfactual. This is separate from polarity and epistemic status. |
| `attribution` | Optional | Who is presented as making or endorsing this claim, distinct from who supplied the source item. Nested or quoted claims can be separate linked frames if needed. |

The approved common memory wrapper continues to carry source references/locations, direct-versus-derived status, recorded time, valid time, validation state, lifecycle state, and access scope. A source with no known date keeps valid time unknown. Query-time inference remains labeled derived and linked to its supporting records.

#### B. Typed role values

Each argument and qualifier value should have an explicit kind:

- **Entity reference:** stable entity ID when resolved; otherwise retain an unresolved mention and its source location. Do not merge uncertain entities.
- **Literal value:** datatype plus original wording; optionally add a normalized value without discarding the original. For example, “about 1,000 taka” keeps the word “about,” the original text, a numeric value, and the `BDT` unit/currency.
- **Memory/source reference:** a link to another typed memory, event, definition, or evidence item.
- **Structured value:** a nested object for ranges, intervals, quantities, lists, or other values that have internal structure.

Quantifiers such as “some,” “all,” “at least three,” and “usually” must remain represented. They may be a role constraint or a typed qualifier depending on the frame definition; they must not disappear during extraction. Contexts such as “in Bangladesh,” “during 2024,” “for adults,” or “only when approved” normally constrain truth scope and must not be treated as harmless descriptive details. Work on contextualized KGs explicitly distinguishes additive qualifiers from contextual qualifiers that can change the claim's truth conditions. [CoaKG](https://drops.dagstuhl.de/storage/08tgdk/tgdk-vol003/tgdk-vol003-issue001/html/TGDK.3.1.4/TGDK.3.1.4.html)

#### C. Why separate frame kinds are needed

The frame is a shared representational pattern, not a claim that every memory is a fact triple. A preference, event, rule, definition, plan, procedure, experience, or summary still has its own `record_type` and type-specific schema in the approved wrapper. For example:

- “Saadik transferred 1,000 taka to Raihan yesterday” is an **event** with roles `sender`, `recipient`, and `amount`, plus event time.
- “Saadik lends money to a friend if asked” is a **rule/conditional claim**, not evidence that a particular loan happened.
- “The server is not in Dhaka” is a **negative state claim**, not a positive `LOCATED_IN` fact.
- “Mina may move to Dhaka next year” is a **possible planned event**, not a completed move.

This keeps the representation broad while preventing unrelated record types from being forced into the same Fact fields. A source that cannot be represented faithfully still remains preserved as a generic record, with no fabricated frame.

#### D. Example: binary fact and multi-role event

“Project Atlas uses FastAPI”:

```json
{
  "frame_kind": "relation_claim",
  "predicate": "USES_FRAMEWORK",
  "arguments": [
    {"role": "subject", "value": {"kind": "entity", "entity_id": "entity_atlas", "source_mention": "Project Atlas"}},
    {"role": "object", "value": {"kind": "entity", "entity_id": "entity_fastapi", "source_mention": "FastAPI"}}
  ],
  "qualifiers": {},
  "polarity": "positive",
  "epistemic_status": "asserted",
  "modality": "actual"
}
```

“Mina sold her laptop to Omar for 20,000 taka”:

```json
{
  "frame_kind": "event",
  "predicate": "SALE",
  "arguments": [
    {"role": "seller", "value": {"kind": "entity_mention", "text": "Mina"}},
    {"role": "buyer", "value": {"kind": "entity_mention", "text": "Omar"}},
    {"role": "item", "value": {"kind": "entity_mention", "text": "her laptop"}},
    {"role": "price", "value": {"kind": "quantity", "original_text": "20,000 taka", "value": 20000, "unit": "BDT"}}
  ]
}
```

The event is projected into the graph with a named event/claim node and meaningful role edges. Simple relations can still appear as direct semantic edges for efficient traversal, with the versioned fact record retaining qualifiers, evidence, and time. The logical projection rules are approved below; physical encoding and database mapping remain implementation details.

#### E. Remaining design and implementation details

The approved graph-projection baseline and detailed Fact/Claim payload are specified below. The P-05.2 relation-registry governance and P-04b semantic-projection rules are approved; remaining work is to populate the initial registry, calibrate its numeric promotion/high-impact thresholds, and implement and evaluate entity-resolution and event-versus-state extraction behavior under P-05/P-06. These are execution and calibration tasks, not unapproved graph-projection or Fact/Claim architecture decisions. Relation definitions must specify meaning and expected roles/value types; unsupported relations remain provisional or held. A corrected fact remains a new version linked by `UPDATES`; compatible additional detail uses `EXTENDS`; prior versions and evidence remain available.

**Decision:** Approved by the user on 2026-11-27. Adopt typed semantic frames with named-role arguments as the general representation pattern, while retaining separate typed memory records for facts, events, rules, definitions, plans, procedures, and other memory types. The user also approved preserving information that the proposal cannot process as generic source records for later use.

### Layer C: Semantic graph projection

Create meaningful graph relationships when there is evidence and a known type. For example:

```text
Atlas --USES_FRAMEWORK--> FastAPI
```

The relationship carries or points to a fact-version record with its stable ID, source IDs, qualifiers, valid/recorded times, and status. This preserves the actual relation in graph traversal and diagrams; generic `SUBJECT`/`OBJECT` edges are not the only visible relation.

Not every source or typed record must produce graph edges. A document with no extracted entities can remain a retrievable artifact; an image whose content is not understood remains an image source item. Events, procedures, and other records may be represented by typed nodes connected to entities through meaningful relations. Relation/version links such as `UPDATES` and `EXTENDS` connect the applicable fact versions as already accepted in the architecture.

### Approved logical graph-projection rules

The graph projection exposes meaningful relationships for traversal while retaining each full typed memory record as the versioned evidence-bearing unit. These approved logical rules are independent of the eventual graph database or physical encoding.

1. **Entity references:** create or reuse an entity node only when entity resolution passes the accepted evidence checks. If identity is uncertain, retain an unresolved entity mention/reference and do not merge it into a known entity.
2. **Simple binary state/relation claim:** preserve each source-backed assertion as its own versioned claim/statement record. Project its actual predicate as a meaningful semantic edge between the subject and object entity nodes (for example, `Project Atlas --USES_FRAMEWORK--> FastAPI`) and link that edge to the claim record. The claim record is authoritative for qualifiers, polarity, epistemic/modality fields, validity, evidence, attribution, and lifecycle state; the edge is the graph traversal projection. Multiple sources or viewpoints remain separate claim records even when they express the same proposition. Do not silently merge them into one unsupported “truth.”
3. **Literal-valued claim:** represent the predicate as a semantic edge from subject to a typed value node/value record, preserving datatype, unit/currency, original wording, and normalized value where available. Do not turn a literal such as `about 1,000 taka` into an exact unqualified number.
4. **Event or n-ary frame:** create a typed event/relationship-instance node, then connect participants and values using their named roles (for example, `TRANSFER --SENDER--> Saadik`, `TRANSFER --RECIPIENT--> Raihan`, `TRANSFER --AMOUNT--> 1000 BDT`). Do not flatten a multi-participant event into unrelated binary facts that lose which values belong to which event.
5. **Rules, definitions, procedures, preferences, and other typed records:** retain their type-specific record node and create only the meaningful role/semantic edges required for lookup and traversal. A conditional rule is not projected as proof that its conclusion occurred.
6. **Evidence and provenance:** link each claim/memory record to its source item(s) with `SUPPORTED_BY`/equivalent provenance links, while preserving precise locators in the record. These provenance links supplement the semantic relationship; they do not replace it. A citation shows where a claim came from; it does not by itself prove the claim is true.
7. **Version history:** keep each new memory version addressable. Preserve accepted `UPDATES` and `EXTENDS` links between the applicable versions. Historical versions remain retrievable for historical questions.
8. **Unprocessed source items:** keep the generic source item retrievable through its source ID, metadata, scope, and available indexes. Do not invent semantic entity or relation edges. It may be reprocessed later when a suitable adapter becomes available.

Example simple claim:

```text
Project Atlas --USES_FRAMEWORK--> FastAPI
                         |
                         +-- claim memory_id, time, qualifiers, and status
                         +-- SUPPORTED_BY --> source turn/span
```

Example event frame:

```text
                 SENDER  --> Saadik
TRANSFER event --RECIPIENT--> Raihan
                 AMOUNT  --> 1,000 BDT
                     |
                     +-- SUPPORTED_BY --> source turn/span
```

This keeps the actual domain relationship visible while preserving the richer statement, event roles, temporal history, and evidence. The graph edge/node mapping, index strategy, and exact storage format remain open until this proposal is reviewed.

### Coverage boundary and additional extensibility patterns

This projection is **not sufficient to encode every possible scenario**, and the system must not claim that it is. It is a general starting pattern for common entity relations, claims, and multi-role events. To cover more difficult structures without flattening or corrupting them, the logical model should also permit:

- **Nested or attributed claims:** a statement such as “Raihan said that Mina owns the laptop” has a claim/statement record as the object of a `SAID`/`REPORTED` relation, with the speaker, reported proposition, source evidence, and time kept distinct. This follows the general idea of representing statements or beliefs as resources that can themselves participate in relationships; RDF 1.2 describes this pattern, but adopting RDF is not required. [RDF 1.2 Concepts: reification](https://www.w3.org/TR/rdf12-concepts/)
- **Rules and conditions:** represent a rule as a typed record with explicit premise/condition and conclusion roles. “If a person is a friend, Saadik may lend money” is not a loan event and must not be traversed as proof that a loan occurred.
- **Ordered sequences and collections:** procedures, itineraries, and ordered histories need explicit item order or step links; a plain unordered set of edges loses sequence. The W3C n-ary-relations note separately highlights ordered arguments/lists as a different modeling case. [W3C n-ary relations](https://www.w3.org/TR/swbp-n-aryRelations/)
- **Structured, domain-specific values:** retain nested values for ranges, units, spatial coordinates, measurements, and other specialized structures when an adapter can interpret them; otherwise retain the source representation.
- **Multiple claims about the same subject:** retain each source-backed claim/version with its own polarity, time, attribution, and evidence. Do not merge separate claims into a single unqualified “truth.” The existing TERRA grader remains the answer-level evidence check; this adds no separate contradiction-checking subsystem.

These are extensibility patterns, not a requirement to build every specialized schema in the first prototype. The relation/frame catalog can grow through the accepted LLM-assisted proposal and validation path. A new or uncertain relation stays a candidate until its meaning and role/value constraints are checked; it must not create an unreviewed graph merge or unsupported semantic edge.

### What “support any input” means in this design

The agreed guarantee is **accept and preserve the original input when storage succeeds**. For an input with no suitable parser/extractor, the system can still retrieve the source item by ID and available metadata, return the original artifact, or reprocess it later. It cannot reliably answer meaning-based questions about opaque bytes or unparsed content. If partial parsing is possible, it can index the extracted portion while retaining the original and marking the result partial. This distinction prevents a broad intake promise from becoming a false promise of universal understanding.

**Approved decision:** The user adopted the listed projection rules as the extensible baseline for common cases, including explicit nested-claim, rule/condition, and ordered-sequence patterns, while preserving unsupported inputs without claiming universal semantic coverage.

**Decision:** Approved by the user on 2026-11-27. Adopt these graph-projection and extensibility rules as the baseline, with the stated boundary that they do not provide universal semantic coverage. Preserve unsupported inputs as generic source records without invented graph structure.

### Research cross-check for this proposal

The expanded projection is informed by related work, but none of these sources establishes that our proposed system will work across arbitrary conversational memory:

- **StarE — Message Passing for Hyper-Relational Knowledge Graphs (EMNLP 2020):** represents a main triple with any number of typed qualifier pairs and preserves the difference between the main relation and qualifier relations. Its link-prediction results support retaining qualifier structure; its task and benchmarks are KG completion, not conversational memory ingestion or source-faithfulness. Paper: [ACL Anthology](https://aclanthology.org/2020.emnlp-main.596/) · Code: [migalkin/StarE](https://github.com/migalkin/StarE).
- **StarQE — Query Embedding on Hyper-relational Knowledge Graphs (ICLR 2022):** studies conjunctive/multi-hop queries with qualifiers and reports that qualifier information helps query answering. This supports preserving qualifiers through retrieval, but does not provide an input parser or complete agent-memory lifecycle. Paper: [OpenReview](https://openreview.net/forum?id=4rLw09TgRw9) · Code: [DimitrisAlivas/StarQE](https://github.com/DimitrisAlivas/StarQE).
- **HyNT — Representation Learning on Hyper-Relational and Numeric Knowledge Graphs with Transformers (KDD 2023):** explicitly handles numeric literals in statements and qualifiers. This supports typed numeric values with units rather than coercing every value to an entity or plain string. Paper: [arXiv](https://arxiv.org/abs/2305.18256).
- **CoaKG — A Contextualized Knowledge Graph Approach for Exploratory Search and Decision Making (TGDK 2024):** separates additive qualifiers from contextual qualifiers that restrict the truth scope, and explores retrieval with explicit/inferred context. This motivates the `extra_detail` versus `truth_scope` qualifier distinction. Paper: [Dagstuhl publication](https://drops.dagstuhl.de/entities/document/10.4230/TGDK.3.1.4).
- **Wikibase Data Model Primer:** models statements as claims plus optional qualifiers and references, allows multiple statements and divergent viewpoints, and explicitly cautions that references do not automatically establish truth. This supports keeping source-backed assertion records distinct. [Wikibase primer](https://www.mediawiki.org/wiki/Wikibase/DataModel/Primer).
- **Zep — A Temporal Knowledge Graph Architecture for Agent Memory (2025) / Graphiti:** provides a close agent-memory precedent for preserving source episodes and linking extracted edges to provenance and temporal validity. Its implementation uses entity-to-entity edges with temporal fields, so our named-role/event representation is a proposed extension for richer multi-participant records, not a feature we attribute to Graphiti. Paper: [arXiv](https://arxiv.org/abs/2501.13956) · Code: [getzep/graphiti](https://github.com/getzep/graphiti), [edge model](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py), [episode/edge extraction](https://github.com/getzep/graphiti/blob/main/graphiti_core/utils/maintenance/edge_operations.py).
- **RDF 1.2 Concepts (Candidate Recommendation Draft as checked 2026-11-27):** its reification model illustrates that a statement/proposition can be represented by a resource and discussed without asserting it as true. This is conceptual evidence for statement nodes, not a recommendation to adopt a draft standard or RDF storage. [W3C RDF 1.2 Concepts](https://www.w3.org/TR/rdf12-concepts/).

**Research conclusion:** The current mitigation plan covers common binary relations, qualified claims, multi-role events, temporal versions, source attribution, nested claims, rules, and ordered sequences more safely than a plain triple graph. It still cannot semantically cover every domain or modality. The intended guarantee remains broad source preservation plus extensible, evidence-checked interpretation. Qualifier kind, source-backed statement records, and named roles should be retained in the proposal; actual retrieval quality and added graph complexity must be tested later.

## Approved P-03 decision: detailed Fact/Claim payload

### What the research changes

The basic distinction “positive/negative + certain/possible + actual/planned” is useful but still too coarse if it is stored as one status on a proposition. Event-factuality research treats a mentioned event's factuality as **relative to a source/holder**; a narrator can be unsure about an event that a quoted speaker presents as certain. FactBank explicitly annotates events against relevant sources, including embedded sources, and separates factuality degree from polarity. Later work on generative event-factuality prediction also models holders, targets, and factuality values. [FactBank annotation guidelines](https://www.cs.brandeis.edu/~roser/pubs/fb_annotGuidelines.pdf) · [Murzaku et al., 2023](https://aclanthology.org/2023.findings-acl.44/) · [MoNTEE, 2021](https://aclanthology.org/2021.case-1.6/)

The research also warns against treating an extracted event as an actual event merely because it appears in text. MAVEN-Fact evaluates factuality across event mentions and reports that this remains difficult for LLMs; the paper reports only 42.8 macro-F1 for GPT-4 on its tested factuality task. It also finds that adding arguments/relations helped fine-tuned models but did not help the tested LLMs. This is a reason to preserve explicit evidence and measure extraction quality, not to expect a richer schema alone to fix interpretation. [MAVEN-Fact paper](https://arxiv.org/abs/2407.15352) · [dataset/code](https://github.com/THU-KEG/MAVEN-FACT)

### Approved Fact/Claim record

Treat a `Fact` as a **source-backed claim record about a proposition**, not as a system guarantee that the proposition is true. Keep the approved shared wrapper and typed semantic-frame structure. The approved payload structure is:

| Component | What it records | Why it is separate |
|---|---|---|
| `proposition` | The approved semantic frame: kind, versioned predicate, named-role arguments, typed values, and structured qualifiers. | Captures what is being claimed. |
| `factuality_assessments[]` | One assessment per relevant holder/source: `holder_ref`, `factuality_degree`, `polarity`, and cue/evidence locator. | A narrator and a quoted speaker can express different views of the same embedded event. |
| `world_mode` | Whether the proposition is presented in the actual-world, intended, hypothetical, conditional, counterfactual, or unknown frame, when that distinction applies. | A possible future event must not be mistaken for an intention or a completed event. |
| `discourse_act` | Optional cue such as assertion, question, request, instruction, proposal, or report. | A question or suggestion should not automatically become an asserted personal fact or completed plan. |
| `claim_links[]` | Links to nested claims with a typed relation such as `REPORTS`, `BELIEVES`, `DENIES`, or `ASKS_ABOUT`. | Preserves the scope of “A said that B happened” without flattening A's saying and B's alleged event into one claim. |
| `qualifiers[]` | Typed property/value pairs; each is marked `extra_detail` or `truth_scope`, with original wording and normalized typed value when available. | Additional detail and restrictions on when/where/for whom a proposition applies do different semantic jobs. |

Keep two confidence notions separate:

- **Source factuality/commitment:** what a particular speaker or source presents as certain, probable, possible, negative, or uncommitted. This is not objective truth.
- **Extraction confidence/validation:** how confident the system is that it parsed the source correctly. This stays in the shared wrapper/processing record and does not increase the truth of the claim.

#### Compact example

Source sentence: **“Raihan said Mina might sell her laptop next year, but she has not decided.”**

Store the text as separate linked records, not one flattened fact:

```text
Claim A: Raihan SAID [Claim B]
  Claim B: Mina SELL her laptop
    holder assessment: Raihan presents the sale as possible and positive
    world mode: actual-world possibility (not an intention or a completed sale)
    valid time: next year (normalized only if the reference date is known)
    cue spans: “said”, “might”, “next year”, “has not decided”
```

The source message itself supports that the statement was made. It does not prove that Mina will sell the laptop. If a later message says she sold it, that is a new event claim with its own source and time, connected by the appropriate temporal/version relationship; it does not rewrite the earlier plan.

#### Approved factuality fields; value mapping remains provisional

For each assessment, record:

```json
{
  "holder_ref": {"kind": "entity_mention", "text": "Raihan"},
  "factuality_degree": "possible",
  "polarity": "positive",
  "evidence_locator": {"source_id": "src_...", "start": 18, "end": 22}
}
```

Provisional value sets (to be calibrated against the corpus):

- `factuality_degree`: `certain`, `probable`, `possible`, `uncommitted`, `unknown`, or `other/unspecified`.
- `polarity`: `positive`, `negative`, `underspecified`.
- `world_mode`: `actual_world`, `intended`, `hypothetical`, `conditional`, `counterfactual`, `unknown`.

These are independent axes. For example, negative polarity is not the same as uncertainty; “might happen next year” can be possible but not intended; “plans to do it” can be intended but not yet completed. Time is still stored in the shared wrapper. A claim may have more than one holder assessment. An omitted or ambiguous cue is recorded as unknown/underspecified rather than inferred as certainty. The exact controlled vocabulary and mapping from natural language cues remain implementation/evaluation choices.

### Research and implementation precedents reviewed

- **FactBank and generative factuality research:** supports per-holder assessments and nested-source handling, rather than one global truth/confidence score. FactBank is an annotation framework for news/event text, so its full taxonomy should not be copied blindly into conversational memory. [FactBank](https://www.cs.brandeis.edu/~roser/pubs/fb_annotGuidelines.pdf) · [ACL 2023 paper](https://aclanthology.org/2023.findings-acl.44/)
- **MoNTEE — Modality and Negation in Event Extraction:** demonstrates explicit modality/negation tagging as useful for downstream QA and KG construction. It is a specialized extraction approach, not a complete memory schema. [ACL paper](https://aclanthology.org/2021.case-1.6/)
- **MAVEN-Fact:** supplies event factuality labels, event arguments/relations, and evidence cues, plus an implementation that shows these can be stored separately. It also documents that LLM factuality prediction is still error-prone. [Paper](https://arxiv.org/abs/2407.15352) · [GitHub](https://github.com/THU-KEG/MAVEN-FACT)
- **Who said it, and Why? Provenance for Natural Language Claims:** models source/claim nodes and labeled links among claims, supporting the use of linked nested claim records when claims are relayed or influenced. The paper addresses claim-provenance reconstruction, not long-term conversational memory. [ACL 2020 paper](https://aclanthology.org/2020.acl-main.406/)
- **Wikibase:** stores a statement as property/value plus qualifiers and references and allows multiple divergent statements. This supports separate source-backed claim records; references are evidence pointers, not truth certificates. [Official data-model primer](https://www.mediawiki.org/wiki/Wikibase/DataModel/Primer) · [RDF dump format](https://www.mediawiki.org/wiki/Wikibase/Indexing/RDF_Dump_Format/en)
- **Graphiti:** an implementation precedent for original episodes linked to extracted temporal edges. Its edge schema carries source episode links and time fields, but it does not implement the full per-holder factuality structure proposed here. [Edges](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py) · [Nodes/episodes](https://github.com/getzep/graphiti/blob/main/graphiti_core/nodes.py)

### Decision recorded

**Approved by the user on 2026-11-27**, including the research outputs and the extensive failure-mode mitigation plan in [`14_fact_claim_mitigation_review.md`](14_fact_claim_mitigation_review.md). The approved payload uses a proposition frame plus **per-holder factuality assessments**, separate polarity and world mode, optional discourse act, nested-claim links, and typed qualifiers, while keeping source evidence and extraction confidence separate in the shared wrapper. The mitigation review's unknown/abstain, evidence-checking, preservation, and evaluation safeguards are part of this approved proposal. Literal universal understanding is not claimed; implementation thresholds and experimental validation remain future work.

## 4. Modality adapter contract

Each parser/extractor should declare:

1. Which media types and schema versions it accepts.
2. Whether it parses structure, extracts text/transcript, produces semantic records, or creates modality-specific search features.
3. Output schema version and provenance for every derived item.
4. Failure, partial-processing, and unsupported-type behavior.
5. Whether output is deterministic or model-generated and how it is validated.

Examples of adapters that could be added later include document text/table extraction, image OCR/captioning, audio transcription, video frame/transcript extraction, and code parsing. These are examples, not a commitment that every adapter belongs in the first prototype.

## 5. Retrieval implications

- The directory still routes to candidate graphs before internal graph search.
- Within selected graphs, exact identifiers and lexical/semantic indexes can search supported textual/typed fields; modality-specific indexes are optional adapters.
- Search results always point back to source items and typed interpretations.
- If only the raw artifact is available, return or disclose that source rather than pretending a semantic graph was built.
- Query-time `DERIVES` may combine supported records, but derived answers remain labeled and evidence-linked; they are not silently promoted to source facts.

## 6. Safety, scope, and lifecycle implications

- Access scope applies to the source item and all derived records/index entries; a parser must not widen the source's scope.
- A source update/correction creates a new version or provenance event; it does not silently overwrite the original evidence.
- Deletion and reversible archival must cover source items, derived records, graph links, search indexes, summaries, and caches according to the established lifecycle policy.
- Large binary payloads should be stored outside the graph database, with the graph retaining stable references and metadata. This is a storage-boundary recommendation, not a database selection.
- Processing failures are observable and retryable; retries must not create duplicate derived records.

## 7. Main trade-offs

- **Generic envelope:** broad acceptance and future extensibility, but generic records may initially have limited semantic search.
- **Typed adapters:** stronger search and reasoning for supported types, but each adds implementation, evaluation, and maintenance cost.
- **Raw preservation plus derived graph:** avoids loss when extraction is incomplete, but requires provenance/version management and storage for source payloads.
- **No universal semantic guarantee:** avoids false promises; the system reports what it could and could not parse or interpret.

## 8. Recommendation for prototype scope

Adopt the universal source envelope and generic fallback from the start. For the first prototype, implement only the adapters needed for the approved synthetic conversation scenarios (text messages and structured metadata). Define the adapter interface so additional media types can be added without changing the core record contract. Do not claim multimodal understanding until modality-specific adapters have been built and evaluated.

## 9. Remaining implementation decision

1. **Approved:** the three-layer model: source item → zero or more typed memory records → optional meaningful graph projection.
2. **Approved:** any received payload is preserved when storage succeeds; correct semantic interpretation is limited to supported adapters.
3. **Still to configure for implementation:** which record families are mandatory in the first prototype versus deferred adapters, consistent with the approved input inventory and prototype scope.

The user-approved design decisions in this document are part of the accepted architecture. This document does not select a physical graph database, object store, schema language, or modality model; those implementation choices remain governed by their respective approved proposals and readiness gates.

