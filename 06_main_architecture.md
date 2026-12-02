# Main Proposed Architecture: Domain-General Graph Memory for LLMs

**Status:** Accepted working design; not experimentally validated.  
**Scope:** A conversation-driven, domain-general prototype with heterogeneous source intake for one or more LLMs. No application-specific or judicial dataset is required at runtime; public benchmarks are used only for research evaluation. Full action-taking-agent memory (actions, tool episodes, and reusable procedures) is deferred to the required post-prototype extension.

## Complete architecture picture

Read each operational flow from top to bottom. The four diagrams together cover the full proposed system: write and storage, query and answer, test-gated maintenance, and offline evaluation. The first three are system behavior; the fourth is the research evaluation plan.

### 1. Conversation and source intake, graph construction, and memory lifecycle

```mermaid
flowchart TD
  W1["1. Conversation turns, uploads, tool/API records,<br/>and other permitted source inputs; domain-general"]
  W2["2. Shared memory API<br/>authorized user / agent / workspace scope"]
  W3["3. Preserve original as shared SourceItem envelope<br/>bytes/reference, scope, provenance, media type,<br/>receipt time and source/revision links<br/>[Zep / Graphiti]"]
  W3R["3a. Commit operational IntakeReceipt with SourceItem metadata<br/>RECEIVED; caller-bound idempotency key/fingerprint;<br/>stable source ID and reserved processing-run ID<br/>Parser ProcessingRun starts only when work begins"]
  W3A["3b. Validate intake and record declared type;<br/>keep original source authoritative"]
  W3B{"3c. Detect/confirm input family<br/>from content and safe metadata"}
  W3C["3d. Route to the best validated family adapter<br/>from P-16 comparison; ensemble only if measured<br/>to improve results at acceptable cost"]
  W3D["3e. Record parser/model ProcessingRun version,<br/>status, warnings, cost/latency and source-mapped locators;<br/>partial output stays marked partial"]
  W4["4. LLM extracts candidate entities, facts, events,<br/>semantic relations, qualifiers, and time<br/>from located parser output<br/>[Mem0] [A-MEM]"]
  W5["5. Propose relation/schema types; normalize synonyms;<br/>version schema and validate constraints"]
  W6["6. Resolve entities<br/>stable ID -> aliases -> context -> LLM evidence check;<br/>uncertain = separate / abstain"]
  W7["7. Validate source support, relation meaning,<br/>time, scope, and confidence"]
  W8{"8. Write-admission gate<br/>supported and useful enough to store?"}
  W9["9. Commit semantic graph<br/>entity / fact / event records, meaningful edges<br/>(e.g. FRIEND_OF / WORKS_ON / USES), source links;<br/>common core + typed extensions if needed"]
  W10["10. Preserve valid time (when true) and recorded time (when learned);<br/>UPDATES/EXTENDS arrows run prior → newer;<br/>append chronologically; traverse backward for history<br/>[Zep / Graphiti] [Supermemory Graph Memory]"]
  W11["11. Update graph directory card and indexes<br/>summary, names / aliases, relations, time coverage, scope,<br/>active / archived status; lexical / semantic / ID indexes<br/>[Team graph-directory design]"]
  W12["12. Keep audit trail, version history, and source evidence;<br/>support review and rollback to a prior valid version"]
  W13["13. Estimate memory usefulness after retrieval;<br/>use score for retrieval priority and protect rare facts;<br/>does not change truth, edges, or retention<br/>[AMV-L] [MEMOIR]"]
  W14["14. Lifecycle policy may move eligible memories<br/>to reversible archive; thresholds remain to be tested;<br/>low score / age alone never means permanent deletion"]
  W15["15. Permanent deletion only for explicit user request<br/>or applicable retention policy; respect required source / audit handling"]
  W16{"Rollback required<br/>after review?"}
  W17["Restore selected prior version;<br/>refresh graph indexes / directory"]
  W18["No rollback; keep current version"]
  WOBS["P-14 telemetry/accounting lane<br/>content-free by default; stage/attempt, usage, cost,<br/>latency, outcome, retry/failure; separate sink;<br/>P-10 access and P-09 retention/deletion controls"]
  DELETE_REQUEST["Explicit deletion request<br/>or retention-policy trigger"]
  D1["Authorize target and scope; mark DELETE_PENDING<br/>and revoke every read/cache/model path immediately"]
  D2["Purge verified dependency closure across source,<br/>records, graph, directory/indexes, cache, and jobs;<br/>track acknowledgments; never expose pending data"]
  D3["Mark DELETED only after required cleanup verifies;<br/>otherwise remain inaccessible with pending/partial status"]
  RESTORE["Stage backup in isolation; replay deletion ledger<br/>and active suppression before serving"]
  R2["Rebuild/reconcile indexes and caches;<br/>verify integrity and revocation state;<br/>expose service only after checks pass"]
  SUPPRESS["Optional, separately requested scoped<br/>future no-store rule; enforced by retries and background jobs"]
  ACTIVE["Active graph records"]
  ARCHIVE["Reversible archive<br/>historical evidence remains recoverable"]
  HOLD["Hold candidate or abstain;<br/>no uncertain link is committed"]
  SOURCE_ONLY["Unsupported, unsafe-to-process, corrupt, or failed:<br/>preserve where policy permits; mark GenericRecord/source-only;<br/>no invented graph facts; state search limits"]
  SOURCE["Raw source store"]
  INDEX["Graph and lexical / semantic / identifier indexes"]
  W1 --> W2 --> W3 --> W3R --> W3A --> W3B
  W3B -->|Supported family| W3C --> W3D --> W4 --> W5 --> W6 --> W7 --> W8
  W3B -->|Unknown / unsupported / failed| SOURCE_ONLY
  W8 -->|Accept| W9
  W8 -->|Reject / uncertain| HOLD
  W3 --> SOURCE
  SOURCE_ONLY --> SOURCE
  W9 --> INDEX
  W9 --> W10 --> W11
  W9 --> W12
  W9 --> W13
  W9 --> W14
  W14 -->|Retain active| ACTIVE
  W14 -->|Archive reversibly| ARCHIVE
  DELETE_REQUEST --> W15 --> D1 --> D2 --> D3
  RESTORE --> R2
  SUPPRESS -. "separate future-write control" .-> D2
  W12 -. "if review finds an error" .-> W16
  W16 -->|Yes| W17
  W16 -->|No| W18
  W17 --> W11
  ACTIVE --> W11
  ARCHIVE --> W11
  D1 --> W11
  D2 --> W11
  D2 --> INDEX
  D2 --> SOURCE
  W2 -. "content-free event" .-> WOBS
  W8 -. "content-free event" .-> WOBS
  W12 -. "content-free event" .-> WOBS
  D1 -. "content-free event" .-> WOBS
  D2 -. "content-free event" .-> WOBS
```

### 2. Query routing, selective retrieval, and answer

```mermaid
flowchart TD
  Q0["0. Authenticate caller; derive effective authorized scope<br/>from trusted server-side identity; fail closed if uncertain<br/>[P-10.1 / P-10.2]"]
  Q1["1. Receive user question"]
  Q2["2. Parse entities / unique IDs, requested relation,<br/>answer type, and current / historical time intent"]
  Q3["3. Search graph directory<br/>only within authorized scope"]
  Q4["4. Select candidate graph(s)<br/>and note active / archived records"]
  Q6["6. If enabled, recheck scope and source/version freshness;<br/>then check versioned evidence cache within selected scope"]
  Q7["7. Memory provider finds starting nodes in selected graph(s)<br/>identifier + lexical + semantic search;<br/>include archived evidence when relevant to query / time intent"]
  Q8["8. Memory provider performs optional related-memory retrieval;<br/>bounded by scope, evidence, token, and latency limits;<br/>traverse relevant semantic, UPDATES, and EXTENDS links"]
  Q9["9. Filter and rank by query/time fit, source support,<br/>path usefulness, and past value; protect rare facts<br/>[AMV-L] [MEMOIR]"]
  Q10["10. Memory provider packages concise, source-backed evidence<br/>with IDs, dates, paths, and expandable source passages<br/>[MemGPT / Letta]"]
  Q5["11. TERRA adapter may request bounded evidence expansion;<br/>memory provider executes it; TERRA does not run graph search<br/>[TERRA repository]"]
  Q11["12. TERRA LLM generates from the authorized evidence;<br/>DERIVES only at query time, labeled as inference<br/>with its supporting evidence trail"]
  Q12["13. TERRA LLM grader checks source support,<br/>citations, and current / historical time fit;<br/>no separate second contradiction checker"]
  Q13["14. Revalidate authorization before returning;<br/>return grounded answer with sources and uncertainty"]
  Q14["Revise or abstain"]
  Q15["A later user turn with memory-worthy information<br/>re-enters the write / admission path"]
  CACHE["Valid cache entry"]
  FALLBACK["Conditional research fallback:<br/>GraphRAG only if TERRA cannot be adapted<br/>[GraphRAG: From Local to Global]"]
  Q0 --> Q1 --> Q2 --> Q3 --> Q4 --> Q6
  Q6 -->|Valid and fresh| CACHE --> Q10
  Q6 -->|Disabled, miss, or stale| Q7 --> Q8 --> Q9 --> Q10
  Q10 --> Q5 --> Q11 --> Q12
  Q12 -->|Supported| Q13
  Q12 -->|Unsupported| Q14
  Q12 -. "More evidence needed" .-> Q7
  Q13 -. "Next user turn" .-> Q15
  Q5 -. "Only after scoped TERRA adaptation fails and separate approval is given" .-> FALLBACK
  OBS["P-14 cross-cutting trace/accounting lane<br/>stage + attempt IDs; usage, latency, cost, outcome,<br/>retries/failures across writes, retrieval, cache, background,<br/>TERRA/grader, and response; separate telemetry sink;<br/>no prompt/answer/source content by default; P-10/P-09 controls"]
  Q0 -. "content-free event" .-> OBS
  Q3 -. "content-free event" .-> OBS
  Q6 -. "content-free event" .-> OBS
  Q12 -. "content-free event" .-> OBS
  Q13 -. "content-free event" .-> OBS
```

The memory provider always consults the authorized graph directory before searching nodes, and executes graph search, bounded traversal, temporal selection, and evidence packaging. TERRA may plan/request bounded evidence expansion and then handles answer generation and grading; it does not own or bypass graph retrieval. Cache lookup happens after graph selection. A stale cache is treated as a miss, so the system uses live graph retrieval. Usefulness ranking changes retrieval priority only; it does not alter truth, graph relationships, write admission, or retention. Archival remains a separate reversible P-09 lifecycle operation.

### 3. Integrated background maintenance and recurring-query memory

```mermaid
flowchart TD
  subgraph P12["P-12 — asynchronous source-linked summaries"]
    M1["1. Trigger from committed source/record changes;<br/>queue review without interrupting active conversation"]
    M2["2. Review bounded recent source and memory range;<br/>preserve original history and source/version links"]
    M3["3. Propose a labeled summary candidate;<br/>distinguish direct content from cross-record interpretation"]
    M4["4. Validate evidence coverage, source versions,<br/>scope, time, schema, and direct/derived status"]
    M5{"5. Candidate passes normal<br/>write-admission rules?"}
    M6["6. Commit through approved P-04d transaction/outbox;<br/>never write directly into the graph"]
    M7["7. Summary becomes an ordinary source-linked record<br/>and is retrieved only through normal P-07 rules"]
    M8["Hold/reject or leave source-only;<br/>record outcome; do not publish unsupported summary"]
    M1 --> M2 --> M3 --> M4 --> M5
    M5 -->|Accept| M6 --> M7
    M5 -->|Reject / uncertain| M8
  end

  subgraph P11["P-11 — optional recurring-query evidence cache"]
    C1["1. Query passes authorization and graph-directory routing;<br/>run normal live P-07 retrieval"]
    C2{"2. Retrieval successful<br/>and sufficiently complete?"}
    C3["3. Cache only the admitted, source/version-linked<br/>evidence package; never cache a final answer"]
    C4["4. Later query still rechecks authorization and directory;<br/>validate intent/time, coverage, dependencies, and versions"]
    C5{"5. Evidence cache hit is<br/>valid and fresh?"}
    C6["Use cached evidence package;<br/>continue to TERRA generation and grading"]
    C7["Cache miss / stale / disabled / uncertain:<br/>use live graph retrieval; TTL is backup only"]
    C1 --> C2
    C2 -->|Yes| C3
    C2 -->|No| C7
    C4 --> C5
    C5 -->|Yes| C6
    C5 -->|No| C7
  end

  P12_UNIT["P-12 component tests"] --> P12_INT["P-12 integrated test with core architecture"]
  P11_UNIT["P-11 component tests"] --> P11_INT["P-11 integrated test with core architecture"]
  P12_INT -. "if P-12 is proposed for activation" .-> COMBO{"Integrated test only for the proposed enabled set;<br/>test P-11/P-12 interaction only if both are proposed"}
  P11_INT -. "if P-11 is proposed for activation" .-> COMBO
  COMBO -->|Pass for enabled set| ENABLE["Enable only modules that pass<br/>their own and applicable integrated gates"]
  COMBO -->|Fail / needs revision| SHADOW["Keep affected module(s) disabled or shadow-only"]

  MOBS["P-14 background/cache telemetry<br/>job/attempt IDs, resource use, outcomes and failures;<br/>no source text, summary content, or cached passages by default;<br/>P-10 access and P-09 deletion controls"]
  WRITEPATH["Return accepted P-12 summary through<br/>Diagram 1's ordinary write/admission path"]
  QUERYFLOW["Connect P-11 query path to Diagram 2:<br/>directory-first routing, retrieval, evidence preparation,<br/>TERRA generation and grading"]
  M6 --> WRITEPATH
  M2 -. "content-free event" .-> MOBS
  M6 -. "content-free event" .-> MOBS
  C1 -. "content-free event" .-> MOBS
  C3 -. "content-free event" .-> MOBS
  C6 --> QUERYFLOW
  C7 --> QUERYFLOW
```

P-12 and P-11 are separate optional modules. A background worker may propose source-linked summaries, but it cannot create a P-11 cache entry. The cache is populated only from successful, sufficiently complete live P-07 retrieval. Every later cache hit rechecks authorization, directory selection, query/time intent, evidence coverage, dependencies, and current source versions; uncertain freshness falls back to live retrieval. A cache hit still proceeds to TERRA answer generation and grading. Each module must pass its own component and integrated gates; cross-module behavior is tested only for the module combination proposed for activation. Measure evidence/answer quality, stale-result rate, traceability, tokens, latency, and total maintenance cost before enabling either module.

### 4. Offline research evaluation

```mermaid
flowchart TD
  E1["1. Approved evaluation set<br/>cleaned LongMemEval-S primary; LoCoMo secondary<br/>held-out query-stream supplement; MemConflict conditional<br/>P-18 regression/fault only; MemoryAgentBench after agent extension"]
  E2["2. Compare matched systems<br/>full context, BM25, dense / hybrid,<br/>Mem0, Zep / Graphiti, A-MEM, and suitable memory baselines"]
  E3["3. Hold answer model, judge,<br/>context budget, and data split comparable"]
  E4["4. Measure answer, evidence, entity / relation,<br/>current / historical correctness, and cross-model consistency"]
  E5["5. Count full cost: ingestion, updates,<br/>maintenance, retrieval, answer, grader; plus latency"]
  E6["6. Run component ablations, repeated trials,<br/>uncertainty estimates, and test-gated module checks"]
  E7["7. Report where the architecture helps,<br/>where it fails, and whether claims are supported"]
  E1 --> E2 --> E3 --> E4 --> E5 --> E6 --> E7
```

**Research boundary:** Pilot 1 tested extracted facts, not graph traversal. It motivates targeted graph experiments but does not establish that this architecture wins. Novelty and Q1 acceptance are not guaranteed. Runtime memory is conversation-driven with heterogeneous source intake; evaluation datasets are not runtime dependencies, and a judicial corpus is not required. The approved general graph unit is one durable topic/work area within an authorized memory scope. Full action-taking-agent memory is deferred until after the current prototype experiments; MemoryAgentBench is deferred to that extension.

**Merkle:** intentionally excluded from the retrieval design. The searchable graph directory is the chosen tool for finding relevant graphs. Merkle trees would address integrity proofs, a separate feature not currently selected.
## What each part does

### 1. Shared API and source preservation — accepted

Multiple LLMs use the same memory service under the approved caller-identity, effective-scope, grant, and shared-API contracts in P-10. Conversation turns, uploads, tool/API records, and other permitted inputs enter a common `SourceItem` envelope. The original source is retained with stable IDs, scope, provenance, and available timestamps before parsing. Episode provenance is informed by **Zep / Graphiti**. P-10 also specifies guarded concurrent writes and cross-store authorization fencing. Implementation, integration, and adversarial verification remain; these design decisions are not open.

P-16 routes each input family to its best validated parser/extractor adapter; an ensemble is used only when family-specific comparison shows a useful gain at acceptable cost. Parser output and locators stay linked to the original source and processing-run version. If an item is unsupported, unsafe to process, corrupt, or fails parsing, preserve it as source-only/`GenericRecord` where policy permits, record its status, and create no invented graph facts. Retrieval may then be limited to the preserved source or report that it cannot interpret the content. This design does not promise that every arbitrary byte sequence can be safely stored or semantically understood.

### 2. Automated extraction, schema evolution, and validation — accepted

An LLM proposes entities, facts, events, semantic relations, qualifiers, and time. It may propose relation types or schema refinements. A versioned schema manager normalizes synonyms and checks entity types, relation constraints, source examples, and retrieval usefulness. This automates routine schema work; uncertain changes remain provisional or are held for review.

**Mem0** and **A-MEM** inform LLM-assisted extraction and linking. The system checks entity identity using stable IDs first, then aliases and context, with LLM comparison of ambiguous candidates. If still uncertain, it keeps nodes separate or abstains. These safeguards reduce mistakes but cannot guarantee zero errors.

Before a candidate becomes a graph memory, the write-admission gate checks its support and value. A candidate that fails is not promoted to the graph. Admission criteria and confidence thresholds still need testing.

### 3. Semantic graph, time, and memory links — accepted

Nodes represent entities and useful memory records such as facts or events. Edges describe real meanings such as FRIEND_OF, WORKS_ON, or USES, rather than reducing all relationships to generic subject/object links. Use a common core format where it fits and typed extensions or separate structures where it does not.

Keep source, qualifiers, and available time with memory. The accepted time model distinguishes **valid time** (when the information was true) from **recorded time** (when the system learned it).

- **UPDATES:** a newer fact changes the current value; retain the earlier version for historical questions.
- **EXTENDS:** new information adds detail; both records remain valid.
- The stored `UPDATES` and `EXTENDS` arrows run from the prior record to the newer record. New versions append chronologically; historical queries can traverse the chain backward.
- **DERIVES:** compute an inference only when a query needs it; label it and retain its evidence trail, but do not automatically store it as an observed fact.

The link vocabulary is informed by **Supermemory Graph Memory**; time-aware history is informed by **Zep / Graphiti**. Exact fields, time precision, and disputed or undated cases remain implementation choices.

### 4. Graph directory — accepted and required

Each graph has a searchable directory card with the approved fields: stable graph ID, access scope, topic label and summary, key entity names/aliases/IDs, relation and topic labels, time coverage, lifecycle state, and a version/update marker. Scope is filtered before routing. The query planner uses explicit IDs/names and query topic/time, then lexical and semantic signals to select one or more candidate graphs before searching for starting nodes inside them. The approved provisional candidate cap is three, with bounded expansion when evidence is insufficient and clarification/abstention when no credible graph is found. Numeric thresholds remain a P-07 calibration task. The general graph unit is one durable topic/work area within an authorized scope; one judicial case per graph is conditional on a future judicial-domain study.

### 5. Selective retrieval, ranking, and answer preparation — accepted

The query planner identifies entities or unique IDs, requested relations, answer type, and time intent. The memory provider routes through the authorized graph directory, then combines identifier, lexical, and semantic search. It can optionally fetch related memories and traverse only relations useful to the query, within time, scope, evidence, token, and latency limits. TERRA may request a bounded expansion through the adapter; the provider executes it and returns source-backed evidence.

Rank evidence using query fit, relation/path relevance, requested time, source support, and past usefulness. **AMV-L** and **MEMOIR** inform usefulness-aware prioritization and evidence protection. Ranking changes retrieval priority only; it does not change truth, graph edges, or retention. Preserve access to rare but important memories.

The context preparer supplies concise evidence with source IDs and dates, and can expand to the original text for exact wording. **MemGPT / Letta** informs selective context use; its full paging architecture is not adopted.

### 6. TERRA adapter, memory-provider retrieval, and fallback — accepted

The memory provider owns authorization-aware directory routing, starting-node search, bounded graph traversal, temporal/version selection, and evidence provenance. The **TERRA adapter/LLM** may help plan the request and ask for bounded evidence expansion; the provider executes those requests. TERRA then generates the answer from the evidence and grades source support, citations, and time fit. Any derived conclusion is labeled as inference. If evidence is insufficient, the provider may retrieve more, or the system revises or abstains. No separate second contradiction checker is included.

**GraphRAG** is only a last-resort candidate: first document the TERRA incompatibility and attempt one scoped adapter design; if that fails, compare GraphRAG and return the choice for separate approval. It is not an automatic switch or the normal path. TERRA’s fit with general conversational memory still needs implementation and evaluation.

### 7. Forgetting and rollback — accepted policy; thresholds open

Keep an audit trail, preserve history, and support rollback after a mistaken update or consolidation. Superseded memories stay available for historical queries. Old or rarely used memories are not permanently deleted just for age or low use. Reversible archival may reduce the active retrieval set; permanent deletion requires an explicit user or retention-policy reason. Archive thresholds and recovery behavior must be measured.

Usefulness ranking, archival, and deletion are separate operations.

### 8. Background consolidation, experiences, and recurring-question summaries — included, activation gated by tests

These modules are part of the complete proposed architecture, connected to the memory lifecycle and query path, but they remain inactive or in shadow mode until they pass tests:

1. A non-blocking background process reviews recent conversations and graph memories for duplicates and safe reorganization without interrupting the active conversation.
2. An experience/observation module stores source-linked summaries. It distinguishes directly stated facts from conclusions inferred across several memories.
3. A recurring-question summary/cache prepares concise evidence for repeated query types. It is a cache, not a replacement for source memories or the graph directory.

Each summary records the IDs and versions of its supporting memories. An UPDATE, EXTENDS, deletion, or other relevant source change marks it stale. If stale or not yet enabled, retrieval continues through the live graph. A time-to-live is a backup refresh rule.

Test each module alone against the current core, then test the combined architecture on held-out conversations. Measure answer and evidence quality, stale-answer rate, traceability, tokens, latency, and graph-maintenance cost. Enable a module only after both tests show repeatable value without unacceptable regressions. A summary that passes must still enter through source validation and the write-admission gate.

## Worked example

The memory receives: “Atlas inventory uses Flask and PostgreSQL.” Later it receives: “Atlas moved its inventory API from Flask to FastAPI; PostgreSQL remains.”

The system preserves both passages, resolves both Atlas mentions to the same service, and checks that the new fact is supported and worth storing. The graph retains the USES relationships and links the FastAPI fact to the earlier Flask fact with UPDATES; PostgreSQL stays valid. For “Which framework does Atlas use now, and what did it use before?”, the query planner checks the directory, selects the Atlas graph, and traverses only its service, technology, and update links. The answer includes the supporting passages and dates; TERRA's grader checks the claims. This example does not choose a dataset or domain.

## Evaluation and research claims

The architecture is domain-general, but experiments need public benchmark data. The approved set is cleaned **LongMemEval-S** as the primary benchmark and **LoCoMo** as the secondary benchmark. **MemConflict** is a conditional diagnostic only if data-use rights and labels are cleared. **MemoryAgentBench** is deferred until the post-prototype agent extension. The P-18 synthetic corpus is for regression/fault injection, not publication claims; a separately authored held-out query-stream challenge set supplements the public benchmarks. Exact data revisions/hashes and run manifests are execution setup, not an open benchmark-selection decision.

Compare against strong text retrieval and memory baselines under matched models and context budgets. Measure answer accuracy by query type, evidence support, graph extraction and entity-link quality, current/historical correctness, tokens and full lifecycle cost (ingest, update, retrieval, answer, grading), latency, scaling, archive recovery, and stale-cache errors. Test each auxiliary module alone and then in the integrated system. Use repeated runs, uncertainty estimates, and ablations.

Pilot 1 tested extracted facts, not graph traversal. Its temporal result motivates further testing; it does not establish that this graph architecture wins. Novelty and Q1 acceptance are not guaranteed.

## Source names used on the diagram

- **[Mem0]** “Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory” — extraction and memory management.
- **[A-MEM]** “A-MEM: Agentic Memory for LLM Agents” — dynamic memory linking.
- **[Zep / Graphiti]** “Zep: A Temporal Knowledge Graph Architecture for Agent Memory” and the Graphiti repository — provenance and time-aware graph memory.
- **[Supermemory Graph Memory]** Supermemory graph-memory documentation — UPDATES / EXTENDS / DERIVES vocabulary; query-time-only DERIVES is our adaptation.
- **[AMV-L]** “AMV-L: Value-Based Lifecycle Management” — usefulness-aware priority.
- **[MEMOIR]** “MEMOIR: Learn Usefulness After Retrieval, Protect Evidence Before Compression” — retrieval feedback and evidence preservation; verify publication status before citing as peer-reviewed.
- **[MemGPT / Letta]** “MemGPT: Towards LLMs as Operating Systems” — context as a scarce working area.
- **[TERRA repository]** “TERRA: Temporal Evolution and Reasoning Trace RAG” — selected retrieval, generation, and grading integration.
- **[GraphRAG]** “From Local to Global: A Graph RAG Approach to Query-Focused Summarization” — conditional fallback.
- **[LongMemEval]** “LongMemEval: Benchmarking Long-Term Memory in ChatGPT” — candidate benchmark.
- **[Team graph-directory design]** Searchable per-graph catalog confirmed in our discussion; it is not attributed to Merkle trees.

Merkle trees are intentionally excluded from the retrieval design. If integrity verification is later required, Merkle's work and Certificate Transparency's Merkle inclusion/consistency proofs are references for that separate feature.

