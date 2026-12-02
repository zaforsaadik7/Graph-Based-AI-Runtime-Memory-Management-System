# Prototype Scenario Catalog

**Milestone:** Prototype-readiness, item 1: define scenarios and inputs.  
**Status:** User-approved scenario catalog, expanded on 2026-11-27 to cover representative parser/extractor input families; detailed fixtures and sizes remain to be specified.  
**Canonical architecture:** [`06_main_architecture.md`](06_main_architecture.md)  
**Decision log:** [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md)

## Purpose and boundaries

The prototype should be challenged with a small, controlled conversation history that combines realistic difficulties. The purpose is to find design and implementation failures before building a larger system.

This catalog does not choose a runtime dataset, application domain, final graph partition, storage technology, model, relation vocabulary, or retrieval threshold. Example topics such as projects and teams are only convenient synthetic content. Where test records are grouped into logical scopes to exercise the graph directory, that grouping is a fixture choice, not a decision that one project (or any other object) must equal one graph.

The scenario set should contain both isolated cases, which make a failure easy to diagnose, and combined cases, which reveal interactions among entity matching, time, retrieval, and evidence selection.

## 1. Entity identity and reference complications

- **Aliases and nicknames:** The same person or project appears under a full name, short name, acronym, spelling variant, or nickname. Expected behavior: resolve to one entity only when evidence supports the match and retain the aliases.
- **Similar names:** Two people have the same first name or similar full names. Expected behavior: do not merge them based only on name similarity.
- **Repeated common entities:** Several conversations mention the same person or project alongside different surrounding facts. Expected behavior: preserve identity while preventing neighboring facts from being attached to the wrong entity.
- **Pronouns and omitted subjects:** A message says “they changed it later” or “that team moved the service.” Expected behavior: resolve the reference only when conversation context supports it; otherwise abstain from linking or preserve the source without a guessed link.
- **Entity merge and split:** New evidence may show that two records refer to the same entity, or that a previously merged entity represents two people. Expected behavior: preserve provenance and make correction/rollback possible; exact automated merge policy remains open.
- **Entity mentioned before it is fully identified:** A person is first called “the new analyst,” then named later. Expected behavior: link only when evidence supports identity, and retain the earlier source.

## 2. Meaning and claim complications

- **Relation paraphrases:** “works on,” “is assigned to,” and “contributes to” may be similar in context but are not automatically interchangeable. Expected behavior: normalize only when the intended meaning is equivalent.
- **Different relations with similar wording:** “manages a project” versus “manages a database” must not be collapsed into one vague edge if the distinction matters.
- **Negation:** “Rina does not own the service.” Expected behavior: retain the negative claim; do not turn it into a positive edge by dropping “not.”
- **Modality and plans:** “We may switch next month” differs from “We switched.” Expected behavior: a proposal or possibility must not become a current fact.
- **Attribution:** “Kai said the release was delayed” records who made the claim; it is not automatically proof that the delay occurred.
- **Fact versus event:** “The service uses FastAPI” differs from “The service migrated to FastAPI on May 12.” Expected behavior: represent the state and the change event with enough source and time information to answer both kinds of question.
- **Quantities and units:** Values such as “1.5 GB,” “1500 MB,” or “about 1.5 GB” may be equivalent, approximate, or materially different depending on the question. Expected behavior: preserve the source value and qualifiers; exact normalization policy remains open.
- **Typed relations and schema proposals:** New information may require a relation or qualifier not previously seen. Expected behavior: schema proposal and validation must not silently invent an accepted relation type or corrupt existing records.

## 3. Time, change, and history complications

- **Current versus historical questions:** Ask what is true now and what was true before an update. Expected behavior: retrieve the right version, not simply the most recently mentioned sentence.
- **Valid time versus recorded time:** A fact can be learned later than the date it became true. Expected behavior: preserve both when available.
- **Relative and incomplete dates:** “Last Tuesday,” “in early May,” or a date with no year. Expected behavior: preserve uncertainty rather than invent precision.
- **Plans that are later confirmed, cancelled, or delayed:** Expected behavior: distinguish planned, completed, and cancelled states; a plan alone must not supersede a current fact.
- **Backdated corrections:** A user may later say an earlier fact was wrong from the start. Expected behavior: preserve the correction and its recording time while representing the corrected validity interval; exact conflict rules remain open.
- **Repeated state statements:** The same current fact may be repeated months later. Expected behavior: avoid unnecessary duplicate memories while retaining useful new provenance.
- **`UPDATES` versus `EXTENDS`:** A framework replacement is an update; adding a second deployment region may extend a still-valid fact. Expected behavior: preserve old history for the former and both valid details for the latter.
- **Conflicting facts without a clear resolution:** Two sources may disagree and neither is clearly authoritative. Expected behavior: do not silently choose newest-wins; retain evidence and expose the conflict or abstain according to the policy still to be specified.
- **Events with overlapping intervals:** A role or preference may be valid during a period rather than changing at one exact instant. Expected behavior: preserve interval and uncertainty where the source supports it.

## 4. Graph-directory and retrieval complications

- **Several candidate graphs match:** A query contains a common person name or term present in multiple directory cards. Expected behavior: rank/select candidate graphs using directory evidence and avoid searching every graph by default.
- **Near-duplicate directory cards:** Two graph summaries use similar names or overlapping topics. Expected behavior: route to the right candidate(s) and retain enough trace to explain selection.
- **Directory metadata changes:** New entities, aliases, time ranges, or scope information may change which graph should be selected. Expected behavior: refresh the relevant card/index and avoid stale routing.
- **Keyword mismatch:** A query uses a synonym or paraphrase not present verbatim in a memory. Expected behavior: use the selected lexical/semantic/identifier signals without dropping directory-first routing.
- **Strong lexical distractor:** An unrelated memory shares many query words. Expected behavior: avoid choosing it solely because of keyword overlap.
- **Cross-scope entity:** A person appears in more than one topic or graph. Expected behavior: apply the approved explicit-grant and effective-scope rules at every directory, record, edge, and evidence boundary; never cross scopes based on graph connectivity alone. Whether an entity node is shared or represented separately across logical topic graphs remains an implementation choice and must not weaken scope isolation.
- **No good starting node:** Expected behavior: return insufficient evidence or ask for clarification rather than beginning a broad uncontrolled traversal.
- **High-degree or hub node:** A person is connected to many projects and topics. Expected behavior: follow query-relevant relationships and avoid flooding context with all neighbors.
- **Cycles and repeated paths:** Graph relationships may lead back to an already visited node. Expected behavior: terminate safely and avoid duplicate evidence.
- **Traversal depth and stopping:** A correct answer may require multiple hops, but deeper traversal can add noise. Expected behavior: define a measurable stop/budget policy before implementation; do not assume unlimited traversal is beneficial.
- **Archived evidence:** A current query should prefer current active information; a historical query may need archived or superseded evidence. Expected behavior: route based on time intent and keep archived evidence recoverable.

## 5. Query and answer complications

- **Single-fact lookup:** Ask for a name, date, value, or technology. Expected behavior: preserve exact source detail where needed.
- **Multi-hop query:** Combine several explicit relationships. Expected behavior: the retrieved path supports every link used in the answer.
- **Temporal comparison:** Ask what changed, when it changed, or what was true at a named time. Expected behavior: use valid-time history and distinguish it from when the system learned the fact.
- **Follow-up and coreference:** “What did they use before that?” depends on the previous turn. Expected behavior: resolve the conversational reference or ask for clarification if ambiguous.
- **Conjunction and multiple requested items:** “Which framework and database are current?” Expected behavior: support every requested part, including unchanged facts that may come from older records.
- **Question contains a false premise:** Expected behavior: answer from evidence and correct the premise when the evidence supports doing so.
- **Unanswerable or out-of-scope question:** Expected behavior: do not fill gaps from model knowledge and do not invent a graph fact.
- **Inference requested by the user:** Expected behavior: if combining facts is appropriate, label the result as an inference, expose its evidence trail, and do not store it as an observed fact. The LLM grader checks evidence support.
- **Exact wording versus concise context:** A compact fact may omit an important qualifier from the original passage. Expected behavior: expand to original source when a precise detail is needed.
- **Evidence disagreement:** The answer may sound plausible while retrieved sources conflict or are incomplete. Expected behavior: grader-driven retrieval/revision/abstention follows the agreed TERRA path; the separate contradiction checker remains excluded.

## 6. Memory write and lifecycle complications

- **Duplicate or paraphrased input:** A later message repeats an existing fact with different wording. Expected behavior: avoid duplicate graph clutter while preserving the new source when useful.
- **Partial extension:** A later message adds one qualifier without replacing the earlier fact. Expected behavior: use `EXTENDS` when both details remain valid.
- **Correction and rollback:** A mistaken extraction, entity link, or consolidation must be inspectable and reversible. Expected behavior: identify affected sources/versions and restore a prior valid state.
- **Admission of low-value content:** Conversation includes small talk, transient wording, or unsupported interpretation. Expected behavior: admission policy can hold or reject candidates without erasing the source episode.
- **Rare but important memory:** A one-time identifier or exception may have low frequency but be important to a later query. Expected behavior: usefulness ranking must not automatically bury or delete it.
- **Archive and restore:** Expected behavior: archive reduces active retrieval where appropriate but allows historical recovery and does not mean permanent deletion.
- **Deletion propagation:** An authorized deletion must consider graph nodes/edges, indexes, caches, summaries, and source storage under the applicable policy.
- **Schema evolution:** A newly proposed relation or qualifier changes how old and new records are interpreted. Expected behavior: version changes are traceable and do not silently reinterpret old data.

## 7. Evidence, admission, and entity-resolution failure cases

- **Unsupported extraction:** The source does not actually state the proposed claim. Expected behavior: source validation rejects or holds it.
- **Partially supported extraction:** Subject and object appear in the passage, but the relation between them does not. Expected behavior: do not create the edge based on co-occurrence alone.
- **Ambiguous match:** Two entities are plausible. Expected behavior: compare evidence and abstain/keep separate if uncertainty remains.
- **LLM returns malformed or incomplete structure:** Expected behavior: bounded repair/retry or hold the candidate; never commit partially validated records as if complete.
- **Repeated retry after timeout:** Expected behavior: avoid duplicate writes using stable operation/source IDs; exact idempotency mechanism remains open.
- **Grader disagreement or failure:** Expected behavior: preserve the retrieved evidence and surface a safe failure/abstention rather than treating grader failure as approval.

## 8. Cross-model and shared-memory complications

- **One model writes, another reads:** Expected behavior: the reader can use the shared schema and evidence without relying on the writer's private context.
- **Different models phrase the same fact differently:** Expected behavior: normalize only when evidence supports equivalence; retain provenance.
- **Models disagree about entity identity or relation type:** Expected behavior: use fixed validation rules and abstain/hold on unresolved ambiguity.
- **Near-simultaneous updates:** Two clients may write changes to the same subject/relation. Expected behavior: no silent lost update; conflict handling and concurrency rules must be specified.
- **Scope isolation:** One user/agent/workspace must not receive another scope's memory without authorization. Expected behavior: retrieval and cache obey scope boundaries.

## 9. Test-gated modules and cache complications

These scenarios apply only when evaluating the optional modules. Their presence in this catalog does not enable them in the core prototype.

- **Background review while a conversation is active:** Expected behavior: maintenance does not block or alter the current response.
- **Experience summary combines multiple memories:** Expected behavior: source links remain available and inferred conclusions are labeled separately from directly stated facts.
- **Recurring question cache hit:** Expected behavior: cache is checked only after directory routing and returns evidence with source IDs/versions.
- **Cache invalidation after `UPDATES`, `EXTENDS`, deletion, or source correction:** Expected behavior: affected entry becomes stale and retrieval falls back to the live graph.
- **Unrelated source update:** Expected behavior: invalidate only dependent cache entries, not every cached answer; exact dependency policy remains open.
- **TTL refresh:** Expected behavior: TTL is a backup freshness rule, not the only invalidation method.
- **Summary or cache produced by a failing component:** Expected behavior: component remains disabled or in shadow mode until both standalone and integrated gates pass.

## 10. Operational and integration complications

- **TERRA receives graph evidence:** Determine whether its current retrieval/generation/grading interfaces can accept externally selected conversational-memory evidence and neutral prompts. Current repository inspection found a judicial-data path and legal-specific prompts; compatibility must be demonstrated rather than assumed.
- **TERRA component failure or timeout:** Expected behavior: record which stage failed and use a defined retry/abstention policy; do not silently route to a different system. GraphRAG remains conditional on TERRA being unadaptable.
- **Token and latency budget:** More evidence can improve recall but increase total cost. Expected behavior: measure ingestion, updates, maintenance, retrieval, answer, and grader separately and in total.
- **Storage/index inconsistency after interrupted update:** Expected behavior: recover or rebuild indexes/directory from authoritative source and graph records; exact transaction strategy remains open.
- **Observability:** Each answer should have a trace of directory candidates, selected graphs, nodes/edges/sources retrieved, context supplied, and grader outcome, subject to access policy.

## 11. Input modality and parser/extractor scenarios

The prototype should test the representative input families approved in [`10_parser_input_inventory.md`](10_parser_input_inventory.md). These are families to evaluate, not a promise that one parser handles every format. Preserve each original source item and link every parsed or extracted result back to the appropriate source location.

### 11.1 Input families to include

- **Conversation and text:** normal turns, quoted/replied text, corrections, mixed languages, and long messages.
- **Structured content:** JSON, XML, YAML, Markdown, and HTML, including nested fields, schema variation, malformed syntax, and unknown fields.
- **Documents and presentations:** PDF, DOCX, PPTX, and plain text, including headings, lists, embedded tables, reading order, and footnotes.
- **Tables and spreadsheets:** pasted tables, CSV/TSV, and XLSX, including multiple sheets, formulas, blank/merged cells, units, and duplicate rows.
- **Images and diagrams:** photographs, screenshots, charts, and diagrams, including small text, handwriting, arrows/labels, low resolution, and irrelevant visual content.
- **Audio:** voice messages and recordings, including noise, multiple speakers, names/numbers, language switching, and uncertain timestamps or speaker labels.
- **Video:** short clips with speech, visible text, and relevant visual events, including cases where the answer depends on matching transcript content to a timestamped frame.
- **Code and repositories:** source/configuration files and small project bundles, including logs mixed with source, multiple files, and version context.
- **Archives and multi-file bundles:** supported and unsupported members, nested paths, duplicate files, and partial extraction.
- **Web/API/tool results:** HTML pages, search results, structured responses, free-text results, and tool errors; retain source/tool identity and distinguish retrieved content from user assertions.
- **Unknown, malformed, corrupt, or unsupported input:** misleading extensions, missing type labels, truncated content, parser failure, timeout, or no suitable adapter.

### 11.2 What to assess at each stage

Keep two result sets separate so a failure can be attributed to the right part of the system:

1. **Parser/extractor result:** Was the content and structure recovered correctly? Were ordering, fields, tables, speaker/time information, and source locations retained where applicable? Were uncertainty and partial failure reported rather than hidden?
2. **Memory-system result:** Given the parser output, were the right typed memories and meaningful graph relationships created, admitted, routed, retrieved, and used in the answer with evidence?

For both stages, record omissions, incorrect additions, uncertainty behavior, provenance quality, processing status, latency, and cost. A correct final answer does not by itself prove that parsing was faithful; similarly, a faithful transcript does not prove that graph extraction or retrieval was correct.

### 11.3 Cross-family interactions

Include combined cases such as:

1. A scanned PDF contains an old project detail; a later conversation corrects it; a current query must use the correction while a historical query can recover the PDF-backed earlier detail.
2. An audio message mentions a person whose name is ambiguous; a separate structured record contains a stable identifier; the system must link them only when evidence supports the match.
3. A video contains a spoken date and a different date on screen; the system must retain which modality supplied each value and avoid silently treating them as the same claim.
4. A spreadsheet and an API response disagree about a value; the system must preserve both sources and follow the established evidence/conflict behavior rather than flattening them into one unsupported fact.
5. A repository archive contains supported source files and an unsupported binary; process supported members, retain member-level provenance, and preserve the original archive and unsupported member status.
6. An unsupported or corrupt attachment accompanies a normal conversation; the conversation should still be handled, while the attachment remains preserved and explicitly uninterpreted.

### 11.4 Safe fallback expectations

- Unsupported or failed parsing must not discard a source item when storage succeeds.
- Partial extraction must be marked partial and must retain the original input.
- No graph fact or relationship may be invented merely because a parser returned text or because two tools agree.
- Reprocessing the same source must not silently create duplicate derived records or overwrite earlier provenance.
- Scope/access rules must apply to the original input and every derived record, index, transcript, or summary.

## 12. Interactions that should be represented, not just isolated edge cases

At least some scenarios should combine multiple complications:

1. An alias appears in two scopes, a project has a planned then completed migration, and a historical query asks what was true before the change.
2. A person has a similar-name counterpart, several unrelated memories share the query keywords, and the correct answer requires a multi-hop path from one source passage.
3. A direct claim is later corrected, a recurring-query cache was built from the old version, and the next query asks for current state plus the earlier value.
4. Two models write slightly different versions of the same claim at nearly the same time, while an inference depends on both claims.
5. A memory is archived for retrieval efficiency, then a historical question needs it and a rollback review finds a mistaken entity link.

For each combined case, the expected trace must say which component is under examination and which component is merely a distractor. Otherwise a failed answer will be hard to diagnose.

## 13. Provisional size and organization

Initial planning target, subject to review:

- A small synthetic corpus of roughly 25–40 conversation records across several time points.
- Several overlapping topics/scopes, without treating the fixture grouping as the final graph-partition rule.
- Enough entities to include aliases, similar names, shared people, and at least one high-degree entity.
- A mixture of direct facts, events, plans, corrections, extensions, updates, unresolved conflicts, and irrelevant conversational detail.
- A question set grouped by capability and complexity, including expected answer, evidence IDs, expected graph path, excluded distractors, and expected abstention/uncertainty behavior.
- Separate fixtures for optional cache/background modules so their behavior can be evaluated without making them dependencies of the core path.
- A representative fixture for each approved input family, with stage-specific expected outputs for parsing and memory/retrieval behavior. The number of examples per family and total corpus size remain to be set when the concrete test corpus is prepared.

## 14. Proposed acceptance condition for item 1

Item 1 is ready to close when the user approves:

1. Which complexity families are required in the first prototype fixture, including the approved input families.
2. Which are core-flow scenarios and which are reserved for the test-gated modules.
3. Whether the provisional corpus size and per-family coverage are suitable.
4. The rule that each query has expected evidence/path and excluded distractors, not only a reference answer.
5. Separate expected results for parser/extractor quality and downstream memory/retrieval quality.

No scenario results or architecture performance claims are made by this catalog.
