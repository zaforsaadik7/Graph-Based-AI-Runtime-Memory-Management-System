# Event Memory Record: Research-Informed Proposal

**Milestone:** Prototype-readiness, item P-03: node/edge record contract  
**Status:** Approved by the user for the prototype on 2026-11-27. The approved Fact/Claim payload remains unchanged. The user requires this Event design to be revisited when updating the main architecture after prototype work. The expanded failure-mode review is in [`16_event_record_mitigation_review.md`](16_event_record_mitigation_review.md).  
**Purpose:** Specify how the memory can represent a particular event and its participants/time without confusing an event mention with proof that the event happened.

## 1. Recommendation in brief

Use an `Event` typed memory record when the source describes a particular event instance (for example, a meeting, transfer, decision, move, or project milestone). Represent the event with the already-approved typed semantic frame and named roles. Link the event record to the approved source-backed Fact/Claim record that captures what the source asserts about it, including holder, factuality, polarity, world mode, qualifiers, and evidence.

The event record describes **which event instance is being discussed and its participants/time**. It does not by itself declare the event objectively true. A claim such as “Raihan may move next year” may describe a possible event, but should not become a completed-move event in the graph. The original source remains authoritative, and the claim's factuality assessment governs whether the event is treated as asserted, possible, denied, or unresolved.

## 2. Why distinguish an event from a claim?

- **Event:** a particular occurrence or occurrence candidate, with roles such as actor, recipient, object, location, and time.
- **Claim:** what a speaker/source says, believes, denies, questions, or suggests about that occurrence.
- **Source item:** the original message, document, recording, or structured record from which the interpretation came.

These are connected but not interchangeable. “Mina said the transfer happened” is evidence that Mina made a report. It is not automatically independent evidence that the transfer happened. The event record should therefore link to one or more claim records and their evidence, preserving who said what.

## 3. Proposed Event payload

Use the common typed-record wrapper already approved. The proposed `Event` payload is:

| Field | Required? | Purpose |
|---|---|---|
| `event_kind` | Yes | Versioned event type or predicate, such as `MONEY_TRANSFER`, `MEETING`, `MIGRATION`, or `DECISION`. Unknown types remain candidate proposals rather than silently invented schema. |
| `participants[]` | Yes when participants are expressed; otherwise empty/unknown | Named roles and typed values using approved semantic-frame arguments (e.g. `sender`, `recipient`, `amount`, `currency`). Each entity may be resolved or retained as an unresolved source mention. |
| `event_time` | Yes, unknown allowed | Raw time phrase, normalized interval when supported, precision/boundary status, and reference time used to resolve relative language. Do not guess missing dates. |
| `location` | Optional | Typed entity/value plus source wording and evidence locator. |
| `event_attributes[]` | Optional | Typed values that belong to this event instance and are not participants or truth-scope qualifiers. Preserve units, ranges, quantifiers, and original wording. |
| `claim_refs[]` | Yes | Links to Fact/Claim records that report, assert, deny, question, or otherwise characterize this event. A claim can link to more than one event only when the source supports that segmentation. |
| `event_relations[]` | Optional | Explicitly supported links to other events, such as `BEFORE`, `AFTER`, `PART_OF`, or `CAUSES`. Do not infer causality from sequence alone; uncertain links remain candidates. |

The common wrapper continues to hold source references/locators, direct-versus-derived interpretation, system `recorded_at`, valid/occurrence time where applicable, validation state, lifecycle state, scope, and schema version. Each event and claim interpretation remains linked to the immutable source.

### Example

Source: “On Monday, Raihan transferred about 1,000 taka to Mina.”

```text
Source item: original message, with exact source span

Claim C1:
  proposition: TRANSFER(sender=Raihan, recipient=Mina, amount≈1000, currency=BDT)
  holder: source author
  factuality/polarity: as expressed in the message
  world mode: actual-world, unless cues indicate otherwise
  evidence: source span covering the transfer statement

Event E1:
  event_kind: MONEY_TRANSFER
  participants: sender=Raihan; recipient=Mina; amount≈1000; currency=BDT
  event_time: raw="Monday"; normalized only if the reference date is known
  claim_refs: C1
```

If the source instead says, “Raihan might transfer about 1,000 taka to Mina,” keep the claim as possible. The system may retain an event candidate for retrieval, but must not treat it as a completed transfer. If the model cannot distinguish the event's status safely, preserve the claim/source and do not assert an occurrence edge.

## 4. Time and temporal links

Keep three notions separate:

1. **Occurrence time:** when the event happened or is expected to happen, with raw wording and normalized interval if justified.
2. **Recorded time:** when the memory system received or derived the record (already in the common wrapper).
3. **Claim validity/history:** when a state or proposition was true, and how a later claim updates or extends an earlier one under the accepted `UPDATES`/`EXTENDS` rules.

Events may have fuzzy or partially known time. Preserve uncertainty and granularity (e.g. “early 2025”, “sometime last week”, or a known start but unknown end) rather than converting every phrase to an exact timestamp. Relative expressions require a reference time, preferably the source-message time, not the time of later reprocessing.

Create event-to-event temporal or causal relations only when directly supported or separately validated. An event sequence does not alone prove causality. Keep inference links distinct and apply query-time `DERIVES` only when needed, as already accepted.

## 5. Proposed extraction and validation safeguards

- Extract multiple events from one source separately; retain the full source and exact trigger/argument spans.
- Validate every role and value against the source evidence; missing or ambiguous participants remain unknown/unresolved.
- Keep event mention detection separate from factuality classification. A detected event trigger is not proof of occurrence.
- Resolve relative time only with an explicit reference timestamp; otherwise keep raw wording and unknown normalized time.
- Preserve approximations, ranges, currencies, units, and negation/modality through the linked claim.
- Do not create unsupported `CAUSES`, `BEFORE`, or `AFTER` links from narrative order alone.
- Keep candidate events separate from validated graph projections; a failed parser or uncertain extraction leaves the source available for later processing.
- Use immutable source links, schema/extractor versions, and versioned corrections so errors can be reviewed and rolled back.

### Foreseeable residual failures

| Failure | Mitigation | Residual risk |
|---|---|---|
| Event boundary is wrong or several events are merged | Split candidates by evidence spans; test multi-event and coordinated sentences | Event boundaries can be linguistically ambiguous |
| Participant roles are swapped or omitted | Named roles plus source-grounded span checks; unresolved role fallback | Implicit roles and pronouns can remain unclear |
| Reported or hypothetical event is treated as actual | Link to Fact/Claim; use its holder-specific factuality and world mode; no occurrence edge on uncertainty | Factuality extraction itself can be wrong; evaluate independently |
| Relative/fuzzy time is over-normalized | Store raw phrase, reference time, normalized interval, and precision separately | Time-zone, calendar, and vague-expression ambiguity remains |
| Sequence is treated as causation | Require explicit causal evidence or a separately validated inference | Text may imply causal relationships without stating them |
| Event type is unsupported | Keep a candidate/unknown type and preserve source; version schema only after review | New domains will require schema growth |
| Duplicate event mentions create duplicate instances | Idempotency plus evidence-aware candidate linking; preserve separate sources | Paraphrases may refer to same or different events |
| Different claims disagree about one event | Retain all claim records with source/time; let query-time grounding choose or abstain | Correct resolution may need user or domain context |

## 6. Research basis and limits

- **EventGraph: Event Extraction as Semantic Graph Parsing (You et al., CASE 2022)** treats event triggers and arguments jointly as graph structures, supporting an event instance with role-linked participants and multi-event extraction. Its benchmark is ACE2005 socio-political text, not conversational memory, so its schema cannot be copied wholesale. [Paper](https://aclanthology.org/2022.case-1.2/)
- **Event Time Extraction and Propagation via Graph Attention Networks (Wen et al., NAACL 2021)** addresses ambiguous/fuzzy event time and propagation across document-level event graphs. Its benchmark reports that over 78% of events lacked an explicit local time span, reinforcing that missing time should not be guessed. [Paper](https://aclanthology.org/2021.naacl-main.6/)
- **EventKG** argues that entity-centric graphs often underrepresent events and temporal relations, and demonstrates an event-centric temporal graph. This supports giving event instances explicit representation rather than flattening all events into static entity facts. [Paper](https://arxiv.org/abs/1905.08794)
- **Graphiti code** preserves raw episodes and extracts temporal relationships tied to source episodes; its implementation uses episode-level time context during extraction. This is a practical precedent for source-linked event time, but episode-level provenance is not the same as precise source-span evidence. [Edge extraction](https://github.com/getzep/graphiti/blob/main/graphiti_core/utils/maintenance/edge_operations.py) · [edge model](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py) · [episode model](https://github.com/getzep/graphiti/blob/main/graphiti_core/nodes.py)
- **FactBank, MoNTEE, and MAVEN-Fact** inform the separation of occurrence/event detection from what a holder claims about an event, including negation, modality, and uncertainty. Their taxonomies and results are task/domain-specific; the approved Fact/Claim model remains the holder of those judgments. [FactBank](https://www.cs.brandeis.edu/~roser/pubs/fb_annotGuidelines.pdf) · [MoNTEE](https://aclanthology.org/2021.case-1.6/) · [MAVEN-Fact](https://arxiv.org/abs/2407.15352)

## 7. Evaluation cases before implementation

Include at least these contrasts in the approved prototype corpus or a later event-specific evaluation set:

1. Completed event vs planned, possible, denied, counterfactual, or merely asked-about event.
2. Multiple events in one sentence, including shared participants.
3. Same participants with different role assignments (sender/recipient, buyer/seller).
4. Explicit, relative, vague, missing, and conflicting event times.
5. A source reporting a claim versus a source independently confirming the event.
6. Approximate numbers, ranges, currencies, quantities, and omitted units.
7. Event sequence versus explicit causal relation.
8. Duplicate/paraphrased reports versus distinct events with similar descriptions.
9. Corrections, `UPDATES`, and added detail, `EXTENDS`, without erasing historical claims.
10. Parser/OCR/ASR uncertainty and unsupported event types.

Measure event trigger/boundary quality, role-aware participant precision/recall, factuality-conditioned occurrence errors, temporal normalization accuracy, evidence-span support, unsupported-edge rate, abstention quality, retrieval/answer grounding, and added latency/token cost. Use separate error breakdowns; one aggregate score could hide an unsafe event-occurrence error.

## 8. Decision recorded

**Approved for the prototype by the user on 2026-11-27.** The approved prototype payload uses a versioned event kind, named participants, explicitly uncertain occurrence time, optional location/attributes, linked Fact/Claim records, and evidence-supported event relations, with factuality judgments remaining in the already-approved Fact/Claim payload and source-preservation/abstention safeguards retained. This is a prototype approval, not a final main-architecture decision; revisit it after the prototype when updating the main architecture.


