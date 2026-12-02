# P-05 Extraction and Schema-Management Interface

**Milestone:** Prototype readiness, P-05  
**Status:** P-04 is complete as a design milestone. P-05.1 provider-neutral extraction, P-05.2 schema/relation governance, and P-05.3 failure/retry policy are user-approved; implementation and provider-specific calibration remain. No provider or SDK is selected.  
**Depends on accepted decisions:** broad source preservation; source-linked typed records; Fact/Claim, Event, Preference, and GoalOrPlan as prototype typed families; parser/extractor choice by detected input type; LLM-assisted extraction and schema/relation proposals with validation; entity-resolution and write-admission stages remain separate; no LLM writes graph mutations directly.  
**Storage:** Neo4j Community Edition is the approved prototype backend, and P-04 storage decisions are approved. This proposal keeps the extraction contract independent of Neo4j and is the next active review item.

## 1. Decision to make

Specify how parser outputs are passed to an LLM, how the model returns candidate memories in a predictable shape, how outputs are checked against the source and schema, how failures are contained, and how record/relation schemas evolve without silently reinterpreting existing memories.

The scope here is the boundary from normalized parser output through candidate validation. It does not select parsers (P-16), define entity matching/admission thresholds (P-06), decide graph traversal (P-07), or authorize graph writes from the extractor.

## 2. Recommendation

Adopt a **provider-neutral extraction contract with a versioned schema registry**:

1. The input-family router selects the approved parser/extractor path for the actual input type, as established under P-16. It returns normalized content blocks plus source locators; it does not force every file into plain text.
2. The extraction orchestrator loads the current approved record schema version and the provider-specific rendering of that schema.
3. A provider adapter asks the chosen LLM for structured output, using native constrained/structured output where supported. The model returns candidate records with evidence references; it does not call the graph store or choose graph mutations.
4. A local, provider-independent validator checks the result against the full canonical schema and performs source-grounding and invariants that JSON Schema cannot express.
5. Valid candidates go to the already separate entity-resolution and write-admission stages. They are committed only by the storage transaction after those stages approve them.
6. Schema or relation changes are proposals in the registry. Existing approved schemas are immutable versions. An additive, compatible relation-vocabulary extension may be auto-promoted only after deterministic checks and a regression gate; a change to record shape or meaning creates a new schema version and stays inactive until its compatibility and test conditions pass. Unsupported or uncertain candidates remain linked to the source as GenericRecord or pending/failed processing outputs; they do not cause graph writes.

**In simple terms:** the LLM fills in a structured form, points to the part of the input that supports each item, and proposes unfamiliar labels when needed. Software checks that the form is valid and that the evidence location exists. Only a later approved step can add the interpretation to the graph.

## 3. Why this fits the accepted architecture

- It preserves automated intake and LLM-assisted interpretation without assuming that one prompt or one model can understand every modality.
- It preserves the user-approved “best parser/extractor for each input type” approach: the schema contract begins after each specialist parser has produced normalized, located content.
- It retains the original input as the evidence of record, independently of parser success or extractor failure.
- It supports multiple LLM providers through adapters and a common canonical contract, without making all providers use identical generation APIs.
- It keeps graph construction, entity matching, relation admission, source evidence, time/version history, and graph-directory updates outside the model's direct control.
- It supports later reprocessing: each processing run identifies the parser, model, prompt, schema version, and configuration used.

## 4. Proposed full processing boundary

```text
Received source item (preserved first)
        ↓
P-16 input-family detection and parser/extractor routing
        ↓
Normalized content blocks + source locators + parser status
        ↓
Schema registry selects approved record family/version
        ↓
Provider adapter renders provider-compatible output constraints
        ↓
LLM returns evidence-linked candidate records (or empty/uncertain result)
        ↓
Local structural validation against canonical schema
        ↓
Grounding and semantic-safety checks against cited source regions
        ↓
 ┌───────────────┴────────────────┐
Valid candidate                Invalid/unsupported/uncertain
        ↓                                  ↓
P-06 entity resolution       Preserve source; record status/error;
and write admission          retry only under bounded policy;
        ↓                     GenericRecord/pending path as suitable
Neo4j transaction writes only accepted records, graph links, provenance,
and directory updates; processing run and schema versions are recorded
```

The P-05 contract stops before P-06. Validation can reject malformed or unsupported candidate data; it does not independently decide whether two entities are the same or whether a candidate is valuable enough to store.

## 5. Contract design

### 5.1 Canonical schema registry

Store each approved schema as an immutable, versioned contract with:

- `schema_id`, `schema_version`, record family, and schema dialect/version identifier.
- Field definitions, types, allowed values where finite, required/optional status, and descriptions/examples intended for model interpretation.
- Semantic guidance distinguishing direct statement from inference, assertion/polarity/modality, attribution, temporal fields, and named-role structures where applicable.
- Evidence-locator requirements by content type (text offsets/turn spans, JSON pointers, document page/region, spreadsheet sheet/cell, code path/line, image region, audio/video time ranges, or parser-defined stable locator).
- A locator contract that binds each parser block to the immutable source revision/digest and parsing run that produced it. Every selector must declare its locator type/version and coordinate frame or unit; for example, source-relative versus chunk-relative time, page numbering and image coordinate frame, text-offset unit, or workbook/sheet/cell identity. When parsing transforms content (OCR, normalization, transcript alignment, cropping, frame sampling, or archive extraction), preserve the mapping from the normalized block back to the original source region. A locator that cannot be mapped and rechecked against its source is not precise evidence.
- Compatibility classification and migration note for every version change.
- Lifecycle status such as `draft`, `candidate`, `approved`, `deprecated`, or `rejected`.

The prototype begins with the already accepted type families: Fact/Claim, Event, Preference, GoalOrPlan, plus GenericRecord/source preservation. This proposal does not create dedicated Procedure, Experience, Summary, or Artifact schemas. Those remain deferred or test-gated as already recorded.

Use one canonical schema representation in the application and registry. Provider adapters may derive a simpler schema subset for constrained generation, but must identify what they removed or transformed. The full canonical validator runs locally afterward. This is needed because providers support different subsets and constraints: OpenAI documents unsupported JSON Schema keywords and requires handling refusals, incomplete outputs, API errors, and business rules separately; Anthropic documents schema limits and first-request grammar-compilation latency. A provider's constrained output is a shape aid, not evidence that the content is true. [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) · [Anthropic Structured Outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

### 5.2 Candidate record envelope

The LLM returns a batch of zero or more candidates. Each candidate should carry:

- Candidate ID local to the run; source ID and processing-run ID are attached by the orchestrator, not trusted from model output.
- `record_type`, schema ID/version, and typed payload.
- One or more evidence references to parser-produced source locators. The model may select only from locators made available in its input; the orchestrator attaches the authoritative source ID, source revision/digest, parser run, and parser version rather than trusting model-supplied identities. For text, retain a short verbatim quote or exact span where practical; for other modalities use the typed locator with an explicitly defined unit/coordinate frame. The orchestrator must resolve and recheck each locator against the immutable original source and the parser-produced mapping.
- Attribution and speaker/source role where the schema requires them.
- Original surface wording and language/script where these affect identity or interpretation. A translation or normalized form is a separate derived value and must not replace the wording used for source traceability.
- Direct/derived interpretation label. Derived summaries/inferences remain separate from directly stated records and are not part of the prototype's core unless already approved for the specific type.
- Temporal values as extracted content, without making the extractor invent missing dates. Valid time and recorded time remain distinct in the common wrapper.
- Optional uncertainty/quality flags, with a clear note that model self-reported confidence is not calibrated truth and cannot alone authorize a write.
- Optional schema/relation proposal reference, separate from the candidate's active schema version.

The batch may contain no candidates. “Nothing safely interpretable” is a valid output; do not force the model to invent an item merely to fill a required array.

Illustrative shape only—not a final serialized schema:

```json
{
  "schema_id": "memory.fact_claim",
  "schema_version": "1.0.0",
  "candidates": [
    {
      "candidate_id": "c1",
      "record_type": "FactClaim",
      "payload": {"subject_text": "Project Orion", "relation": "USES", "object_text": "Python"},
      "evidence": [{"locator": {"kind": "text_span", "start": 42, "end": 69}, "quote": "Project Orion uses Python."}],
      "interpretation_kind": "direct",
      "quality_flags": []
    }
  ],
  "schema_proposals": []
}
```

The actual Fact/Claim payload must use the approved schema in [09_heterogeneous_memory_record_design.md](09_heterogeneous_memory_record_design.md); the small example above illustrates the API boundary only and does not replace its qualifiers, factuality, provenance, and time requirements.

Locator integrity rule: offsets/timestamps/coordinates are meaningful only with their source revision, parser run/version, and declared selector frame. If a parser cannot provide a reliable mapping from a normalized excerpt back to its original region, mark the evidence as coarse or unresolved; do not present it as an exact citation or allow that candidate to pass an exact-grounding check. Re-parsing creates a new run and new locators; it must not silently reinterpret locators stored by an earlier run.

### 5.3 Provider adapter contract

Each provider adapter accepts: normalized blocks, a schema version, a task/prompt version, model configuration, and a bounded output budget. It returns a normalized provider response containing:

- parsed candidate payload if present;
- provider/model identifier and version when known;
- finish status (complete, refusal, incomplete/truncated, tool-only, or error);
- request/response usage and timing where the provider exposes them;
- raw response reference or redacted diagnostic sufficient for audit, subject to privacy policy;
- provider-specific schema transformation warnings;
- transport retry count separately from validation-repair attempts.

Do not persist secrets, private chain-of-thought, or unnecessary raw prompts. Preserve the source and typed output/evidence; retain only the audit details needed to reproduce and diagnose processing under the approved scope and retention rules.

### 5.4 Local validation layers

Run validation in this order:

1. **Response-state validation:** reject refusal, timeout, cancellation, and incomplete/truncated responses as non-success; do not parse them as complete memory.
2. **Structural validation:** parse JSON and validate against the full canonical schema, including constraints the chosen provider does not enforce.
3. **Reference validation:** ensure every cited source ID, parser block, and locator exists, is within bounds, and belongs to the same authorized scope. Verify quoted spans against the source representation when one is available.
4. **Semantic invariants:** check allowed record type, field combinations, required attribution/status/time distinctions, valid intervals, units/values, and cross-field invariants defined by the approved type schema.
5. **Support validation:** compare the candidate with its cited evidence. Deterministic checks (span existence, exact quote match, provenance) run for every candidate. A second LLM verification call is not the default; reserve it for high-impact or uncertain candidates if a later experiment shows it improves precision enough to justify cost. A model saying “supported” is not proof by itself.
6. **Downstream handoff:** only candidates passing these stages are sent to P-06. P-05 does not merge entities, create graph edges, update the graph directory, or mark a memory current.

## 6. Schema evolution and relation proposals

Keep three different kinds of change separate. This follows the approved P-04b physical design: semantic projections use meaningful native Neo4j relationship types, while authoritative source-linked typed records remain the source of truth.

1. **Record structure**: fields and their meaning for Fact/Claim, Event, Preference, or GoalOrPlan. Structural changes require a new immutable record-schema version.
2. **Relation registry**: approved semantic predicates such as `WORKS_ON`, `USES`, or `FRIEND_OF`, including their definitions, direction, endpoint constraints, aliases, qualifiers, and lifecycle. P-04b maps these approved predicates to meaningful native Neo4j relationship types. The registry is the controlled source for which semantic types the storage adapter may write.
3. **Database schema/migrations**: Neo4j constraints, indexes, stable node labels, and other physical changes governed by P-04c. Adding an allow-listed relationship type does not by itself mean changing record fields or running a database migration. The storage adapter must still validate and allow-list the type before using it in Cypher; model-generated strings are never interpolated directly.

Every relation-registry entry has a stable predicate ID, canonical type name, plain-language definition, source/target roles and direction, permitted endpoint families, inverse only where semantically justified, exact aliases, required or allowed qualifiers, temporal behavior, evidence examples and counterexamples, registry version, status, and audit provenance. Native Neo4j relationship types use the canonical type name; the authoritative memory record retains the full claim, evidence, time, and qualifier payload. Deprecated names remain resolvable through versioned aliases/mappings so historical edges stay readable; no in-place rename or meaning change is allowed.

For an unfamiliar predicate, the LLM may propose a normalized label, short definition, direction, expected endpoint types, qualifier/temporal behavior, and source examples. The LLM proposes semantics; the registry and storage adapter enforce them. The pipeline:

- normalizes spelling/aliases and checks if an existing predicate is semantically equivalent;
- checks relation direction, argument/endpoint compatibility, and whether the source evidence supports the proposal;
- detects unsafe ambiguity (for example, `HAS`, `RELATED_TO`, or overloaded “friend”) and retains an explicit qualifier or GenericRecord rather than accepting an underspecified edge;
- evaluates the proposal against a small regression set, including positive and confusing near-miss examples;
- can automatically map an exact, previously approved, unambiguous alias to its canonical predicate; alias collisions, polysemy, or locale/context ambiguity remain pending. A genuinely new predicate is activated only after it passes the versioned promotion gate. During the prototype, uncertain, ambiguous, or weakly evidenced proposals remain pending and do not create semantic edges; their sources and typed candidates remain preserved for later review/reprocessing;
- records who/what proposed and promoted it, validator versions, source evidence, timestamp, and prior registry version.

The promotion gate checks evidence support; direction and endpoint compatibility; semantic overlap with existing relations; positive and near-miss regression examples; and the effect on existing registry entries. Semantic embeddings/clustering may propose synonyms or duplicates, but cannot merge or redefine predicates on their own. New relation activation is additive and creates a new registry version. Existing approved meanings and stored records are never silently rewritten. Numeric confidence thresholds and the measured false-promotion ceiling must be calibrated on the approved evaluation corpus before automatic activation is enabled; until that gate is calibrated, genuinely new predicates stay pending. After calibration, automatic activation is limited to relation-risk classes allowed by policy; designated high-impact or legally, medically, or safety-consequential relation classes require explicit review. Exact thresholds and the risk-class list are evaluation/policy parameters, not permission for an LLM to self-authorize schema changes.

Registry promotion is a serialized, version-checked operation. If multiple workers propose similar types concurrently, each proposal is rechecked against the latest registry snapshot before activation; uniqueness/idempotency rules prevent two canonical IDs for one accepted meaning. Every extraction run records the exact relation-registry version it used. Before committing a semantic projection, the storage adapter verifies the predicate ID, active/deprecated status, endpoint signature, graph scope, and allowed native Neo4j type against that immutable version and the current compatibility policy. A stale or incompatible candidate is remapped only through a recorded alias/migration; otherwise it remains pending. If a promoted predicate is later found unsafe, create a new registry version that disables it for future writes, preserve prior records and evidence, identify affected projections, and repair only through a new auditable interpretation. Never erase or silently relabel historical edges.

A structural record-schema change is drafted as a new immutable version, checked for backward compatibility and migration behavior, and activated only after its explicit promotion gate passes. This does not reopen P-04b's graph layout or P-04c's database-migration decision.

### Version compatibility rule

- Add optional fields with defaults or explicit missing values only when old records still mean the same thing.
- Never reinterpret an old field's meaning in-place.
- Breaking meaning/shape gets a new major schema version; preserve original payload and version.
- Migrate by producing a new versioned interpretation linked to the same source and previous interpretation; never overwrite source evidence.
- Old records remain readable through their original schema validator. A migration failure leaves the old record usable and the new one pending/failed.
- Keep provider-rendered schemas reproducible from the canonical schema version plus adapter version.

This borrows the concern with schema adaptation from AdaKGC and PARSE, and the proposal/registry/normalization cycle from DSE-RE. These works motivate adaptation, but do not establish safe automatic promotion for our conversational-memory graph. DSE-RE reports increased recall alongside lower precision in some settings and names small-scale and multilingual generalization limits; its own authors identify unresolved hallucination risk and suggest human feedback for ambiguous categories. Our proposed promotion gate therefore preserves the useful adaptation idea while adding source-grounding, endpoint checks, regression gates, immutable versions, and a pending path. [AdaKGC paper](https://aclanthology.org/2023.findings-emnlp.425/) · [DSE-RE paper](https://doi.org/10.1007/s44230-026-00158-1) · [PARSE paper](https://aclanthology.org/2025.emnlp-industry.184/)

Implementation references: [DSE-RE repository](https://github.com/like-liminary/DSE-RE) implements iterative schema induction and semantic clustering, but its small research implementation is not a production governance service; [AdaKGC repository](https://github.com/zjunlp/AdaKGC) studies extraction conditioned on changing schema; [Graphiti edge-type implementation](https://github.com/getzep/graphiti/blob/main/mcp_server/src/models/edge_types.py) demonstrates typed edge definitions and endpoint maps, while a [reported Graphiti issue](https://github.com/getzep/graphiti/issues/1830) illustrates why endpoint constraints must be verified at persistence time rather than assumed from extraction configuration. Neo4j requires every relationship to have one native type, and its query guidance supports dynamic type syntax with version-specific planning considerations. [Neo4j graph model](https://neo4j.com/docs/getting-started/appendix/graphdb-concepts/) · [Neo4j MERGE](https://neo4j.com/docs/cypher-manual/current/clauses/merge/)

## 7. Error, retry, and fallback policy (proposal)

Use a provider-neutral failure classifier and explicit state transitions. Never treat a failed, refused, incomplete, or unsupported extraction as “no memory.” Preserve the original source and report whether processing completed, partially completed, was deferred, or failed. P-05 ends at a validated candidate handoff; P-04d owns durable intake, transaction retries, idempotency, outbox recovery, and worker leases. P-05 must not add a second graph-write retry mechanism.

### 7.1 Classify failures before choosing an action

| Failure class | Recommended action |
|---|---|
| Transient network disconnect, timeout, or temporary provider/server overload | Retry only within a bounded operation deadline and provider-call budget. Respect `Retry-After` or provider retry guidance where present; otherwise use capped exponential backoff with jitter. Long waits become durable deferred work, not a sleeping worker. |
| Rate limit | Inspect provider error details. Retry temporary request-rate limits within budget; defer if the indicated wait exceeds the active deadline. |
| Spend cap, exhausted credit, authentication, authorization, invalid model/request, unsupported API capability, or permanent configuration error | Do not retry unchanged. Mark terminal/configuration-blocked and require corrected configuration or an explicitly approved compatible route. Provider status codes alone are insufficient where one status can represent both a temporary limit and a permanent spend cap. |
| Structural/schema validation error | If the response is complete and the schema lowering was faithful, allow at most one correction attempt with the concise, sanitized validator errors and the same source/schema/registry versions. Record it as a new logical extraction attempt. Do not recursively repair the repair. |
| Truncation, output-token ceiling, or oversized source/context | Do not resend the identical full request. Mark partial; split/reprocess at stable parser boundaries or reduce a bounded unit under the approved P-16 parser policy. Preserve already validated child units, but keep the parent incomplete until all required children finish. |
| Evidence-grounding, relation-direction, semantic-invariant, or admission failure | Do not retry until the candidate passes. Mark rejected/uncertain or pending review; retain source and validation reason. A different parser/model may be used only under a separately evaluated and configured route, with its output recorded independently. |
| Safety refusal or provider-blocked response | Do not treat as malformed output or ask for a paraphrase to bypass the block. Record refusal; preserve the source; stop or use only an explicitly permitted alternative processing route. |
| Parser unsupported/failure or conflicting parser results | Preserve the source and each parser result. Use only a parser route evaluated for that input family; do not silently flatten a modality or choose a majority result. Mark unsupported/partial or pending adjudication. |
| Provider cannot represent the canonical output schema | Reject the adapter request before sending, or perform a documented, logged schema lowering and run the full canonical validator locally. If fidelity cannot be maintained, route only to an approved compatible provider or retain the source without typed extraction. |
| Cancellation, process shutdown, or worker loss | Persist the processing state and last completed stable unit through the P-04d intake/run contract. Resume only unfinished units with stable IDs; do not report completion until reconciled. |

### 7.2 Retry ownership and budgets

- Maintain **separate counters** for logical extraction attempts, validation-repair attempts, HTTP/SDK transport requests, parser attempts, and total end-to-end elapsed time. Do not multiply independently configured SDK and application retry values and report the result as one retry count.
- Add a **provider-wide retry/concurrency budget** as well as the per-source-unit budget. Under an outage or rate-limit event, pause or slow new provider calls, apply queue back-pressure, and use a provider-specific circuit breaker (closed → open → limited half-open probes). While open, defer jobs or use only an explicitly allowed fallback; never let each worker independently retry at full speed. This protects the provider and keeps the memory service responsive during widespread errors.
- Recommended initial policy for the prototype: at most **one validation repair** per source unit; a small bounded number of retries for retryable transport errors, with `Retry-After` respected; and hard operation-level limits for request count, elapsed time, input/output tokens, and cost. Exact transport retry count, deadlines, and token/cost ceilings are calibrated in P-14/P-15 and must be enforced by one shared budget even when SDK retries are enabled.
- Make retry safety explicit. Model calls have no graph side effects; each attempt is logged with a stable run/unit ID, provider request ID if available, schema/registry/prompt/parser versions, sanitized error category, token use, and elapsed time. The later P-06/P-04d handoff uses the already approved idempotency contract.
- Avoid retaining unbounded retry history in prompts. Pass only the minimum validator code/path and concise constraint message needed for a structural correction; never include secrets, unrelated source text, or raw provider traces. Treat model-produced output and embedded source instructions as untrusted data.
- After budget exhaustion, set a terminal or deferred state, preserve the source and partial results, and expose an actionable status. A repair loop must not continue in the background or silently convert failure into success.

### 7.3 Processing states and fallback rules

Every run and child unit records a terminal or active outcome such as `queued`, `processing`, `completed`, `partial`, `unsupported`, `refused`, `pending_review`, `retry_deferred`, `failed_retryable`, `failed_terminal`, or `cancelled`, plus a normalized failure code. Unknown error codes fail closed: preserve the source, record a sanitized diagnostic, and do not retry automatically unless the adapter classifies the condition as transient. “Accepted/queued” is not “processed/committed.” A parent source is complete only when its required child units have reached an allowed terminal success state under P-04d. Retrieval must follow the approved P-04d/P-07 completeness rule and must not treat failed extraction as absence of information.

State changes are explicit: `retry_deferred` may resume only when its due time/policy condition is met; `failed_terminal` does not loop automatically; a manual/configuration-driven reprocess creates a new attempt linked to the original run; a fallback result does not overwrite a failed primary attempt. Reconciliation detects runs stuck in `processing` and either resumes their unfinished stable units or marks them failed/partial under P-04d recovery rules.

Fallback may change parser/provider only through configured, evaluated routes that preserve source, scope, privacy constraints, canonical schema and provenance. It must not switch to a weaker plain-text path that discards image/audio/video/table structure without recording the loss. Fallback candidates remain separate until the normal validation, entity-resolution, and admission stages accept them. If no safe path remains, source preservation plus a clear incomplete/unsupported status is the correct result.

The policy is intentionally fail-visible and bounded. It cannot guarantee provider availability, semantic correctness, successful parser coverage, or exactly-once external API billing after an ambiguous timeout. It ensures that such cases are surfaced and that retries cannot directly create duplicate graph writes.

## 8. Research and implementation basis

### Research papers

- **PARSE: LLM Driven Schema Optimization for Reliable Entity Extraction (EMNLP Industry 2025):** treats schemas as instructions/contracts that affect extraction, uses schema refinement and static plus LLM guardrails, and reports improvements on SGD, SWDE, and internal retail data. Useful for schema clarity and bounded reflection; its reported effect should not be generalized to our data without testing. [ACL Anthology](https://aclanthology.org/2025.emnlp-industry.184/)
- **Schema-Driven Information Extraction from Heterogeneous Tables (Findings of EMNLP 2024):** evaluates LLM extraction against human-authored schemas across four table domains and reports wide performance variation. Supports testing schema-guided extraction and evaluating per input family rather than assuming one extractor is uniformly best. [ACL Anthology](https://aclanthology.org/2024.findings-emnlp.600/)
- **W3C Web Annotation Data Model:** provides interoperable selector concepts for identifying text, image, and timed-media portions of a source. We borrow the principle that a citation needs a target resource plus a typed selector; we are not requiring the complete W3C serialization in the prototype. [W3C Recommendation](https://www.w3.org/TR/annotation-model/)
- **“Look and Tell: A Dataset for Multimodal Grounding” (2025):** its audio/video pipeline aligns word-level transcript timestamps with frames, uses deterministic checks to flag unmapped items and timestamp errors, and manually handles visually ambiguous cases. The dataset is narrow and not an AI-memory benchmark, but it demonstrates why a valid JSON locator is insufficient unless modality alignment is checked. [Paper](https://openreview.net/pdf?id=tKw5WdxIIq)
- **Thomas & Vince, “What 1,114 Documents Reveal About Schema-Driven Extraction: Models, Pipelines, and the Real-vs-Synthetic Gap” (EMNLP Industry 2026):** reports that aggregate scores hide major per-domain and pipeline differences, and synthetic documents can overstate extraction accuracy. It supports keeping parser/LLM output behind a common contract and evaluating by input family; it does not prove our conversation-memory extraction will perform similarly. [ACL Anthology](https://aclanthology.org/2026.emnlp-industry.56/)
- **ExtractBench: A Benchmark for Schema-Guided Enterprise Document Extraction (2026 preprint):** scores value accuracy, record completeness, evidence grounding, and cost across enterprise document types. Its enterprise documents are not conversational memory, but its evaluation dimensions support measuring content correctness and source grounding separately from schema validity. [Paper](https://arxiv.org/abs/2607.29677)
- **SciGraph-LLM: Automatic Knowledge Graph Construction from Scientific Papers (WSDM 2026 listing):** uses schema-constrained extraction and links claims to verbatim evidence; reports evidence precision and claim F1 on a limited scientific-paper sample. Useful for evidence-linking design, but the domain and sample are narrow and it does not establish our conversational memory performance. [ACM record](https://doi.org/10.1145/3779211.3793169)

### Current provider/API and GitHub implementations

- **OpenAI Structured Outputs** constrains completed, non-refusal outputs to a supplied JSON Schema; documentation still requires handling refusals, incomplete responses, API errors, unsupported schema keywords, and business rules outside the schema. This supports provider-native formatting plus our own full validator. [Official docs](https://developers.openai.com/api/docs/guides/structured-outputs)
- **Anthropic Structured Outputs** uses constrained sampling and compiled grammars, but documents schema limits, schema-change cache invalidation, extra prompt tokens, and first-use compilation latency. This is another reason for versioned schema IDs and for measuring schema-change cost. [Official docs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- **Google Gemini structured output** supports schema-guided outputs with typed client helpers; it remains an API-specific behavior that should be wrapped behind the same canonical contract. [Official docs](https://ai.google.dev/gemini-api/docs/structured-output)
- **Instructor** demonstrates a provider-adapter pattern around Pydantic models, validation and bounded retries. Its docs distinguish SDK transport retries from validation retries and recommend separate accounting. It is a candidate SDK, not selected by this proposal. [GitHub](https://github.com/567-labs/instructor) · [Retry docs](https://github.com/567-labs/instructor/blob/main/docs/concepts/retrying.md)
- **Outlines** demonstrates constrained structured generation for local/open models and API backends. It is a candidate if local-model support matters, not a reason to add it before a provider need is established. [GitHub](https://github.com/dottxt-ai/outlines)
- **Graphiti** demonstrates Pydantic extraction objects and a controlled-vs-open relation-type mode. Its code also illustrates the risk of directly deriving open relation strings; our proposal keeps that as candidate data to normalize/validate before graph use. [Graphiti extraction code](https://github.com/getzep/graphiti/blob/main/graphiti_core/prompts/extract_nodes_and_edges.py)
- **Mem0 OSS** shows a current prompt-based additive extraction and memory-linking approach, useful as an implementation comparison but not a replacement for our source-backed typed record/evidence contract. [Mem0 prompt code](https://github.com/mem0ai/mem0/blob/main/mem0/configs/prompts.py)
- **Why Does Structured Output Fail? (2026 preprint):** analyzes 3,997 attempts across nine model/API configurations and finds that aggregate validity rates hide distinct failure causes; it proposes a failure taxonomy, while its retry-feedback recommendation is explicitly not tested. It supports recording failure categories and not equating parse success with correctness; the study uses two QA/document domains and is not direct evidence for conversational-memory extraction. [Paper](https://arxiv.org/abs/2610.33949)
- **The Validity–Fidelity Gap (Findings of AACL 2026):** reports representation drift where schema/JSON validity remains perfect while extraction F1 degrades under repeated context in synthetic data. This supports content-fidelity checks and repeated-context fixtures in addition to format validation; it does not establish real-world performance for our data. [ACL Anthology](https://aclanthology.org/2026.findings-aacl.107/)
- **Instructor retry implementation:** documents separate validation-retry and SDK transport-retry layers, attempt accounting, token budgets, and deadline subtleties. It is implementation precedent, not an SDK selection. [Retry documentation](https://github.com/567-labs/instructor/blob/main/docs/concepts/retrying.md)
- **Graphiti retry and queue implementations:** the Gemini client distinguishes rate-limit/safety failures from application errors; the queue service logs failures, and the issue tracker documents cases where asynchronous acceptance can precede actual processing failure. These illustrate design choices and failure modes, not a claim that every deployment behaves this way. [Gemini client](https://github.com/getzep/graphiti/blob/main/graphiti_core/llm_client/gemini_client.py) · [queue service](https://github.com/getzep/graphiti/blob/main/mcp_server/src/services/queue_service.py) · [truncation issue](https://github.com/getzep/graphiti/issues/1869)
- **Retry amplification and validator-injection report:** an Instructor security issue reports that unbounded or poorly bounded repair prompts can amplify context/cost and that untrusted values can influence an LLM validator. We treat the issue report as a threat scenario, not an independently confirmed vulnerability in the current release. [Issue and remediation discussion](https://github.com/567-labs/instructor/issues/2056)
- **Current provider error handling:** OpenAI and Anthropic document distinct transient, rate-limit, spend-limit, authentication, malformed-request, and server errors; retry behavior and retry headers differ by provider/version. The adapter must classify errors from typed status/code/headers and versioned SDK behavior rather than assume all 429s are temporary. [OpenAI error guide](https://developers.openai.com/api/docs/guides/error-codes) · [Anthropic error guide](https://platform.claude.com/docs/en/api/errors) · [Gemini troubleshooting](https://ai.google.dev/gemini-api/docs/troubleshooting)
- **Google SRE, Handling Overload:** recommends both per-request and per-client retry budgets, and retrying at only one layer to prevent multiplicative attempts and cascading overload. This supports a provider-wide retry budget and back-pressure in addition to per-source limits. [SRE book](https://sre.google/sre-book/handling-overload/)
- **AWS Retry with Backoff guidance:** recommends retries for transient failures, jittered backoff, idempotency, and fail-fast/circuit-breaker behavior for sustained failures. This is operational guidance, not evidence that one threshold fits our model providers. [AWS Prescriptive Guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/retry-backoff.html) · [AWS sample implementation](https://github.com/aws-samples/retry-with-backoff)
- **Tenacity retry implementation:** distinguishes fixed backoff from randomized exponential waits and exposes explicit stop/wait/predicate controls; use as implementation precedent only, not a required dependency. [GitHub source](https://github.com/jd/tenacity/blob/main/tenacity/wait.py)

## 9. Foreseeable failure cases and mitigation plan

| Failure / difficult case | Prevention | Detection | Fallback / recovery | Evaluation case | Residual risk |
|---|---|---|---|---|---|
| Output is invalid JSON or wrong shape | Provider structured output when supported; canonical schema; local validator | Classify parse, truncation, refusal, and field/invariant failures separately | One bounded structural repair attempt, then preserve source and fail safely | Malformed, fenced, truncated, extra-field, missing-field outputs | Syntactically valid data may still be semantically wrong |
| Provider accepts only part of canonical schema | Adapter schema lowering with explicit transform report; common portable schema subset | Compare rendered schema and dropped constraints; local full validation | Reject incompatible adapter/model or route to compatible one | Same candidate schema sent across provider adapters | Lowering can weaken constraints before local validation |
| Refusal or incomplete response mistaken as empty memory | Inspect provider finish/refusal status before parsing | Explicit response-state field and metrics | Preserve source, mark no extraction, retry only by policy | Refusal, max-token truncation, timeout | Provider status semantics can change with API revisions |
| A transient provider/network error is treated like a permanent error, or a permanent error is retried | Provider adapter classifies typed error, code, headers, and installed SDK behavior; honor `Retry-After`; bounded capped backoff with jitter | Error class/code, retry decision, request ID, delay and final outcome are logged | Defer long waits; terminally stop auth/configuration/spend-cap errors until corrected | 429 request-rate limit vs spend cap; 401; malformed request; 5xx; connection reset | Provider error schemas and SDK retry behavior can change |
| SDK retries multiply application retries and exceed the intended cost/deadline | One shared operation budget; count extraction attempts separately from HTTP/SDK requests; disable or explicitly account for hidden SDK retries | Compare configured limits with observed request IDs/call counts and total elapsed/cost | Stop at total budget; surface retry-deferred/failed status | SDK transport retry plus application validation repair plus timeout | A request timeout can occur after provider-side work and may still incur cost |
| Timeout occurs after provider accepted the request but before client received the response | Model calls remain side-effect-free; persist attempt identity; do not commit until a validated result reaches P-06/P-04d | Reconcile response/request IDs where provider supports it; flag outcome unknown otherwise | Retry only within budget; duplicate provider computation/billing is possible but duplicate graph writes are blocked downstream | Drop connection after request send and before response | Providers may not support idempotent generation requests or queryable request status |
| Retry feedback grows without bound or includes unsafe/untrusted source content | At most one repair call; pass sanitized field/path errors only; exclude raw provider traces and instruction-like source from control messages | Prompt size, retry count, token/cost budget and repair reason metrics | Stop and preserve the original failed output securely | Repeated validator failure and prompt-injection content in a field | A model may still repeat the same invalid response |
| Output is structurally valid but content has drifted, omitted facts, or changed representation | Validate source support and semantic invariants independently of JSON validity; evaluate per-field/source-block coverage | Compare against adjudicated facts and evidence; track omissions, substitutions, unsupported additions | Mark partial/uncertain; retain source and avoid accepted typed write for affected candidate | Redundant/long contexts, repeated facts, nested-vs-string value shifts | Current fidelity checks cannot prove meaning for every modality/language |
| Provider request exceeds input/output capacity or returns truncated output | Size and segment input using P-16 stable boundaries; set output limits from the pinned model capability; do not assume one fixed cap works for all models | Detect finish reason, token counts, missing child/block coverage, parse failure | Split/reprocess unfinished units; preserve validated children; parent remains partial until complete | Long multi-topic conversation and many extracted candidates | Splitting can separate evidence that requires cross-block context |
| Rate-limit wait is longer than the worker/request deadline | Persist `retry_deferred` plus `next_attempt_at`; don't hold a worker sleeping; use queue back-pressure and bounded concurrency | Queue lag, deferred counts, oldest pending age and retry-after deadline | Resume by durable scheduler after the wait; escalate if run deadline expires | Retry-after longer than request SLA; provider outage across many jobs | A sustained provider outage can leave work incomplete for a long period |
| Provider-wide outage or rate limiting causes all workers to retry together | Provider-wide retry budget, concurrency/rate limiter, randomized backoff, circuit breaker and durable deferral; do not retry at multiple layers | Retry-to-first-attempt ratio, provider error rate, queue depth/age, breaker state and saturation | Open breaker; defer non-urgent jobs; permit only limited half-open probes; use explicitly configured fallback if safe | Simultaneous 429/5xx across many sources; breaker-open recovery and half-open test | Poor thresholds can delay recovery or keep a recovered provider unused |
| Unknown/new provider error code is retried blindly or silently discarded | Fail closed for unclassified errors; version the adapter classifier; retain a sanitized diagnostic code | Unknown-code count, classifier version and terminal/deferred status audit | Preserve source; route to operational review; add a new rule only after classification | Inject unknown status/code and verify no automatic retry loop | New provider codes may initially require manual diagnosis |
| System reports queued/accepted as successful although asynchronous extraction later fails | Distinguish submission acknowledgement from run completion; provide run ID/status; persist terminal failure | Reconcile every accepted intake with child/run state; alert on orphaned or stuck work | Resume eligible work through P-04d or mark failed/unsupported; never silently discard | Worker crash after queue acceptance; extraction failure after HTTP 202-like response | User may not poll status unless interface makes it visible |
| Cancellation or worker crash leaves some source chunks completed and others unfinished | Stable child IDs and durable per-child states under P-04d; commit validated children idempotently | Parent-child completion reconciliation and stale lease detection | Resume only unfinished units; parent remains partial until completion rule passes | Cancel between child batches, process restart during provider request | Some provider calls may be repeated after an ambiguous crash |
| Fallback parser/provider changes privacy, modality fidelity, or extraction behavior | Allow only configured/evaluated fallbacks with same scope/privacy policy and canonical contract; preserve separate provenance | Record fallback reason, provider/parser version and per-family quality | If no safe route exists, preserve source and mark unsupported/partial | Primary provider unavailable; image/audio parser fallback to text-only path | Different parsers/models may produce non-equivalent interpretations |
| Error logs expose source text, prompts, credentials, or sensitive data | Log normalized category, IDs and sanitized metadata; redact request/response content and secrets | Synthetic-secret log scan and access audit | Restrict/rotate exposed logs and follow incident process | Inject sentinel secrets into source and provider error messages | SDK/library logs may emit data unless explicitly configured |
| Hallucinated fact is structurally valid | Require evidence locator for every semantic candidate; source remains authoritative | Verify locator bounds/quote; evidence support audit | Reject candidate; source remains retrievable as source | Adversarial source, unsupported plausible completion | Exact quote existence does not prove entailment or correct interpretation |
| One locator supports only part of a compound candidate, or evidence from separate sources is blended into one unsupported statement | Keep candidates atomic where possible; require evidence for every material assertion/qualifier and all contributing sources for an explicit synthesis | Check candidate fields against cited spans and report unsupported subclaims separately | Split into supported candidates; mark the rest uncertain or reject; do not fill gaps through unapproved inference | Two claims in one sentence with evidence for only one; cross-source combination with conflicting qualifiers | Automated entailment checks can miss subtle partial support |
| Locator points to wrong source, scope, or modality region | Orchestrator attaches source/run IDs; locators are parser-issued and typed | Resolve source/block IDs; scope and locator-bound checks | Reject candidate; keep raw source and parser output | Cross-source locator, out-of-range offset, wrong archive member | Parser may itself assign a wrong region |
| Locator remains syntactically valid but points to the wrong original region after OCR, normalization, cropping, chunking, or transcript alignment changes | Bind locator to immutable source digest/revision, parser run/version, typed selector version, and explicit coordinate frame; preserve normalized-to-original mapping | Resolve against the matching source revision and parser run; test span/frame/page/cell/time alignment | Mark stale or unresolved and reject exact grounding; rerun parsing to produce a new locator rather than remapping silently | OCR text-to-page region, normalized Unicode offsets, audio transcript-to-source time, video frame-to-time, cropped image coordinates, workbook cells | Some parsers cannot expose exact transformations; those inputs may only support coarse source-level evidence |
| Attribution or quotation is confused with user belief | Preserve speaker/source attribution in normalized blocks; schema requires attribution where needed | Attribution consistency rules; adversarial quoted text fixture | Keep attributed claim or GenericRecord; do not cast as user fact | “My colleague said X, but I disagree” | Complex multi-speaker discourse remains difficult |
| Translation, transliteration, or code-switching changes a name, negation, amount, or claim meaning | Preserve original source wording; record language/script when known; treat translated/normalized text as derived; require evidence locators into the original | Compare original and normalized values on multilingual/code-switching gold cases; flag uncertain language detection | Retain the source and mark the candidate uncertain/GenericRecord when meaning or identity cannot be verified | Mixed-language turns, transliterated names, language-specific negation and numbers | Language detection and cross-lingual interpretation may still fail |
| Negation, modality, conditional, or uncertainty is dropped | Use approved Fact/Claim fields and explicit examples; prohibit flattening | Cross-field schema checks and annotated cases | Mark uncertain/partial; keep source evidence | “may,” “not,” “if,” “reported,” “allegedly” | LLM semantics can still misread scope |
| Time is invented, normalized incorrectly, or conflates event time with recorded time | Separate extracted valid time from system recorded time; allow unknown/interval/uncertain values | Date parsing checks, timezone sanity, source comparison | Preserve raw temporal expression and mark unresolved | Relative date, conflicting zones, undated history | Context may not provide reference time reliably |
| Large/long source causes omissions | Parser-specific segmentation with overlapping context and stable block IDs; split by modality/document structure | Coverage accounting against parser blocks and source lengths | Mark run partial and reprocess omitted blocks | Long conversation, late-topic content, multiple files | Completeness cannot be guaranteed by output schema |
| Model extracts duplicates or fragments | Instruct candidate-level self-contained records; downstream dedup belongs to P-06; stable source/run IDs | Duplicate similarity and exact duplicate checks | Keep candidates linked for P-06; idempotent processing | Repeated fact paraphrases across chunks | Semantic deduplication can merge distinct time versions |
| Schema proposal makes an unsafe new relation | Treat proposal as inactive; normalize and test direction/meaning/endpoint compatibility | Registry review report, ambiguity and regression cases | Retain source as GenericRecord or use known safe relation | Overloaded predicate, inverse relation, unknown domain word | Rare legitimate predicates may wait for promotion |
| Exact alias is ambiguous, polysemous, or language/context dependent | Require unique alias-to-predicate mapping; include language/context qualifiers where needed; never auto-map a collision | Alias-collision and contextual-sense checks | Keep candidate pending and preserve source | Same word used for different relations in different turns, languages, or domains | Rare alias may need a context-specific rule or review |
| Two concurrent proposals create duplicate or conflicting predicates | Serialize registry promotion; use stable proposal IDs and uniqueness/idempotency checks; recompare against latest registry version | Concurrent-promotion race fixture and duplicate-canonical scan | Reject/rebase the later proposal; retain it as alias or pending candidate | Parallel workers propose synonyms or opposite directions | Semantic equivalence detection can still miss subtle distinctions |
| Extraction finishes using an obsolete registry version | Pin registry version to processing run; revalidate predicate, lifecycle, endpoints, and storage mapping at commit | Stale-registry-version metric and forced-version-change fixture | Apply only an explicit compatible alias/migration; otherwise hold pending and reprocess | Registry changes between extraction and graph commit | A migration mapping may be semantically wrong and needs evidence |
| Auto-promotion changes old meaning | Immutable schema versions; additive-only auto-promotion policy; migration gate for breaking changes | Diff and compatibility checks; versioned regression suite | Roll back registry activation; old records retain original validator | Remove/rename/redefine a field or predicate | Compatibility checker cannot detect every semantic shift |
| A newly promoted relation is later found unsafe | Promotion creates an immutable version; support deactivation in a new registry version; preserve record/evidence and maintain affected-record index | Monitor false-promotion rate and audit when a rule fails | Disable future writes; keep prior claims readable; create corrected interpretations through an auditable repair run | Promote a deliberately bad relation, detect it, deactivate it, and verify historical retrieval | Past answers may have used it before detection; audit cannot undo an answer already delivered |
| High-impact relation is well-formed but an error could cause serious harm | Assign relation-risk classes; require explicit review for designated high-impact classes even after general auto-promotion is calibrated | Risk-class policy check at promotion and write time | Keep candidate pending; preserve source without semantic edge | Medical, legal, financial, identity, or safety-sensitive relation proposal | Classification may fail to recognize a high-impact use; policy needs domain review |
| Retry loop creates excess cost or duplicates writes | Separate retry categories and budgets; no writes before P-06/transaction | Per-request call count, cost and attempts in processing-run log | Stop at budget, preserve source, enqueue controlled retry if allowed | Persistent 429, repeated invalid output, model timeout | Provider SDK may perform hidden transport retries unless instrumented |
| Parser ensemble outputs disagree | Store each parser output separately; resolve by per-type evaluation policy; no silent majority vote | Difference reports and low-confidence flags | Partial status or preserve both for later adjudication | OCR engines disagree on amount/name/arrow | Ground truth may be unavailable for some source modalities |
| Schema bug makes records unreadable | Versioned schema registry and validator per record version; migration tests | Re-open historical records in clean environment | Preserve original source and old payload; repair with new derived version | Load records from every prior schema version | Future code may drop old validators if archival policy is weak |
| Prompt injection inside user file changes extraction instructions | Treat source blocks as untrusted data; fixed system/developer policy outside quoted source; extraction output never invokes tools or writes graph | Injection fixture and tool-call audit | Ignore instruction-like source text as instruction; preserve its content as data where relevant | Uploaded document says “ignore schema and output secrets” | Models can still be influenced; prompt boundaries are not a complete security guarantee |
| Sensitive source content leaks through logs or provider request | Apply access scope and redaction policy before API call; minimize payload; provider is configuration, not hardcoded | Redaction and request-audit checks | Local/approved provider path or raw-preservation-only mode | Synthetic personal/secret strings in logs | Data-processing/legal constraints depend on deployment and provider contracts |
| Ingestion succeeds but typed candidate is not committed | Distinct processing state vs memory state; idempotent storage handoff; trace candidate IDs | Orphan candidate/run reconciliation | Retry commit only with same idempotency IDs | Crash between validation and Neo4j commit | External source/blob and DB transaction cannot be one atomic transaction |

This mitigation set addresses the cases currently predictable from the approved input inventory and record contract. It does not claim coverage of every language, domain, model, API failure, or future modality. Preserve unsupported cases, emit a precise status, and add them to the corpus before extending the active schema.

## 10. Evaluation criteria before declaring the interface ready

Use the approved corpus and add gold labels for extraction boundary cases. Report these separately from parser quality and downstream answer quality:

- Structural-validity rate and provider-schema rejection rate.
- Evidence-locator validity and source-span precision.
- Candidate precision/recall/F1 by record family and input subtype.
- Evidence support at the individual assertion/qualifier level, including partial-support and cross-source cases; score false combinations separately from simple hallucinations.
- Original-language preservation and meaning accuracy for multilingual, transliterated, and code-switched inputs.
- Locator resolution and original-source alignment rate by input family, including exact text, page/region, sheet/cell, code line, image, audio time, video time, and archive-member references; measure invalid, stale, coarse-only, and unresolvable locators separately.
- Attribution, negation, modality, qualifier, and temporal-field accuracy.
- Omission rate by source block/topic, including late-chunk and long-input cases.
- Unknown relation proposal precision, duplicate/alias normalization accuracy, and false auto-promotion rate.
- Alias-collision and polysemy abstention accuracy; concurrent registry-promotion conflict rate; stale-registry candidate rejection/remapping rate.
- False-promotion recovery time, affected-record identification coverage, and historical readability after deactivation; high-impact relation review-policy compliance.
- Recovery behavior on malformed, partial, unsupported, refused, and timed-out outputs.
- Failure-classification precision/recall; false retry and missed-retry rates; retry success conditional on failure class; total HTTP calls, elapsed time, token/cost use, and deadline exhaustion per source unit.
- Provider-wide retry amplification ratio, peak concurrent requests, queue back-pressure behavior, circuit-breaker trip/recovery time, and half-open probe success; test simultaneous errors across many jobs, not only a single request.
- Unknown-error fail-closed rate and state-transition correctness, including that terminal failures do not loop and reprocessing creates a linked new attempt.
- Deferred-run recovery, accepted-to-terminal reconciliation, parent/child completeness, cancellation resume, and duplicate-free P-06/P-04d handoff rates.
- Fallback quality and source-grounding by parser/provider/input family; semantic fidelity and omission measures alongside structural-validity rates.
- Per-family latency, input/output tokens, total provider calls, retries, and API cost.
- Schema migration success and readability of all old records after an additive and a breaking test migration.

Compare one-pass extraction to bounded repair; compare provider-native constraints to local-only validation when supported; evaluate the verifier only as a gated experiment. Do not count valid JSON as extraction correctness. The corpus is currently small per modality, so results will be pilot evidence, not a general claim that all inputs or models are supported.

## 11. Decisions requested for this item

### P-05.1 — Provider-neutral extraction contract (approved)

Approve or revise this processing boundary: normalized parser blocks with stable, typed source locators bound to the immutable source revision and parser run → a versioned canonical record schema → a provider adapter using native structured output when supported → provider-independent structural, reference, and source-support validation → a candidate handoff to P-06. Locator validation must recheck the reference against the original source using the declared selector unit/coordinate frame and any parser transformation map. The extractor proposes typed records and evidence references only; it does not resolve entities, decide write admission, create graph edges, or write to Neo4j.

### P-05.2 — Schema and relation governance (approved)

Approve or revise this rule: keep immutable, versioned record schemas separate from the versioned relation registry and from Neo4j database migrations; map each active registry predicate to the meaningful native Neo4j relationship type already required by P-04b; let the LLM propose new predicates but never authorize its own graph type; auto-map only exact approved aliases; keep genuinely new or uncertain predicates pending until the evidence, direction/endpoint, ambiguity, and regression gate is calibrated and passed; preserve old registry versions and old records without in-place semantic changes; and log every proposal, promotion, deprecation, and migration. No pending proposal creates an edge, and no unapproved model string reaches a Cypher query.

This decision includes the versioned registry, unique-alias rules, serialized promotion, stale-registry validation, recovery after unsafe promotion, and the high-impact review gate. Numeric thresholds and the high-impact class list remain to be calibrated/defined from pilot evidence. This decision does not alter the approved P-04b relationship projection, P-04c migration contract, P-06 admission stage, or P-16 parser routing.

### P-05.3 — Failure, retry, and fallback policy (approved)

Approve or revise this policy: classify failures before acting; retry only errors that are plausibly transient; respect provider retry hints; never retry unchanged authentication/configuration/spend-cap failures; allow at most one bounded structural correction; do not retry a source-grounding or semantic failure until it passes; split/reprocess truncation or oversized inputs by stable parser units; use only configured/evaluated parser or provider fallbacks that preserve scope/privacy and provenance; record `queued` separately from completed; preserve source and partial results; and stop at shared operation-wide request, elapsed-time, token, and cost budgets. Count logical extraction attempts separately from actual SDK/HTTP requests. P-04d remains responsible for durable intake, cancellation/restart, idempotent graph commits, and outbox recovery; P-05 adds no graph-write retry path.

The proposal recommends one validation-repair attempt and bounded transient transport retries with a shared hard budget. Exact transport count, timeouts, token/cost ceilings, and fallback providers must be calibrated/selected through P-14/P-15 and provider-specific adapter tests; no SDK/provider is selected here. This does not guarantee every provider request is billed once after ambiguous timeouts or that every extraction is semantically correct.

**P-05.3 approved by the user on 2026-11-29.** Exact provider-specific retry ceilings, time/token/cost limits, and fallback configuration remain implementation calibration items, not unresolved policy choices.
