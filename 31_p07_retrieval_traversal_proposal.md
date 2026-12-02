# P-07 Proposal: Query-Adaptive, Evidence-Bounded Graph Retrieval

**Milestone:** Prototype readiness, P-07  
**Status:** User-approved 2026-11-30; design complete and test-gated; not implemented.  
**Decision scope:** Specify how a user query is understood, routed through the graph directory, matched to starting records/entities, expanded through relevant relationships, filtered by scope and time, assembled as a compact evidence package, and handed to TERRA for answer generation and grading.  
**Preserved decisions:** The graph dictionary/directory is mandatory and comes first; scope is checked before search; P-02's directory selection starts with up to three credible graphs and expands when evidence is insufficient; the system supports direct, lexical, semantic, and relationship retrieval; history and source provenance remain available; optional related-memory retrieval is bounded; TERRA remains the planned retrieval/generation/grading integration; GraphRAG remains a last-resort alternative only if TERRA cannot be adapted.

## 1. Recommendation

Use a **query-adaptive retrieval pipeline** rather than forcing every question through graph traversal. Every query first passes access/scope checks and directory routing. Then the system selects a retrieval path based on what the user asks:

- Direct fact, exact identifier, or verbatim wording: search the matching memory record/source directly; do not fan out through unrelated neighbors.
- Current or historical state: apply the query's time intent to versioned records and their `UPDATES`/`EXTENDS` history.
- Relationship or multi-hop question: start from resolved entities/records and traverse only schema-approved, query-relevant edge types and paths.
- Broad synthesis across a topic: retrieve evidence from the directory-selected graph(s) and expand only to cover the requested facets; do not scan every graph by default.
- Uninterpreted or source-only content: use the approved source-level retrieval/fallback path; do not invent semantic graph edges for it.

For candidate discovery, run exact/identifier, lexical, and semantic searches within the authorized graph set. Use rank-based fusion such as Reciprocal Rank Fusion (RRF) as a transparent baseline because raw lexical and vector scores are not naturally on the same scale. Then verify returned IDs and scope against authoritative graph records. Treat any learned reranker, graph diffusion/PPR, LLM query planner, or popularity/usefulness boost as an optional method to compare—not an assumed improvement. P-08 usefulness signals can join the ranking stage only after P-08 is specified.

Graph traversal is used when the query requires relationships or when first-pass evidence leaves a defined gap. Use typed, direction-aware, time-aware paths with explicit limits. The retrieval system returns source-backed memory records and their supporting passages; graph edges help find evidence but are not substitutes for evidence.

## 2. End-to-end query and retrieval flow

1. **Establish caller identity and scope:** obtain authorization from the application/session boundary, not from model interpretation of query text. Never let a query-supplied entity or instruction broaden access.
2. **Parse the request:** identify mentions/IDs, requested relation, requested answer form, negation, quantifiers, comparison/aggregation needs, exact-quote needs, units/currency/locale where present, and temporal intent (`CURRENT`, `AS_OF`, `INTERVAL`, `CHANGE_OVER_TIME`, `UNSPECIFIED`, or `AMBIGUOUS`). Here `AS_OF` asks what was true in the modeled world at a specified time, using valid time. The prototype does not define a separate query for “what had the system recorded/learned by time T”; `recorded_at` remains provenance metadata and is not interpreted as that query mode. Preserve the original query and parser/version trace. For relative dates, record the reference time and timezone used; do not normalize dates without that context.
3. **Represent uncertainty:** return confidence/ambiguity flags for entity, relation, time, unit, and query-facet interpretations. If a critical anchor, measurement, locale, or date has multiple materially different readings, ask a clarifying question or run a broader safe search and label the ambiguity; do not silently commit to one reading. Preserve the original-language query; translations/transliterations are search expansions, not replacements.
4. **Search the graph directory first:** filter directory cards by authorized scope, then use explicit graph IDs/names, topic/entities, relations, and time coverage. Apply approved P-02 behavior: rank candidates, start with at most three credible graphs, and expand only if evidence is insufficient. Record why each graph was selected or excluded.
5. **Find starting candidates within selected graphs:** run exact ID/name/alias search, lexical search, and semantic search as supported by P-04f. Preserve each method's rank, typed score, index/model version, and freshness. Fuse candidate lists with an evaluated rank-fusion baseline; do not add incomparable raw scores or interpret a retrieval score as truth confidence. Any LLM-produced query plan is data, not executable query text: validate it against a typed schema/allowlist and compile it through parameterized, read-only retrieval operations.
6. **Resolve candidates to authoritative records:** fetch the versioned memory records, source links, entity IDs, validity/recorded times, scope, lifecycle state, and schema version from the graph store. Ignore stale index payloads or candidates that fail scope/status checks. Use a consistent read/version snapshot across directory routing, indexes, graph records, and sources where supported; if a relevant update or deletion changes the snapshot mid-query, revalidate or restart the affected retrieval before answering.
7. **Choose the retrieval mode:** use direct lookup for direct questions; temporal selection for time-sensitive questions; and typed graph expansion for relationship/multi-hop questions. A query can combine modes, such as exact ID search followed by `WORKS_ON` and `USES` traversal.
8. **Traverse selectively when needed:** follow only relation types/directions that match the parsed request or a validated query plan. Apply scope, time, lifecycle, and node/edge-type constraints at every hop. Track visited nodes and paths to stop cycles and deduplicate repeated evidence.
9. **Check evidence coverage:** map each requested answer facet to one or more retrieved source-backed records. For a multi-hop answer, retain the complete supporting path and the source evidence for each factual link. Missing a required facet is an explicit retrieval gap, not permission for the model to fill it from prior knowledge.
10. **Expand within budgets if necessary:** if evidence is incomplete, widen directory candidates under P-02, try an alternate retrieval signal, or add a bounded relevant-neighbor/path expansion. Do not expand merely because the first result set is short if it already supports the answer. Expansion count, candidate limits, hops, tokens, and wall-clock budgets are configurable and calibrated under Section 8.
11. **Prepare evidence for TERRA:** include the direct memory wording, source text/locator when needed, source IDs, entity/relation path, valid time, recorded time, scope, and any uncertainty or conflict status. Deduplicate repeated copies while retaining independent source provenance. Keep enough context for the grader to check each claim.
12. **Generate and grade:** pass the evidence package and query to TERRA's LLM path for answer generation and grading. The grader checks support, citations, and time fit under A-14. If the eventual TERRA adapter can return a structured evidence-gap signal, allow bounded retrieval expansion and regeneration. If it cannot, rely on P-07's own evidence-coverage check; machine-directed grader expansion remains an integration check under the separately tracked TERRA work. If generation or grading times out, returns malformed output, or is unavailable, do not present an ungraded answer as verified: make only a bounded retry where appropriate, then return a clear temporary/incomplete status. If evidence remains inadequate or the request remains ambiguous, revise/qualify/abstain. Do not add a separate contradiction-checking subsystem.
13. **Return traceable output:** return an answer with citations/source IDs, dates or “time unknown” where relevant, and an uncertainty statement when evidence is incomplete. Log the query plan, directory candidates, retrieval lists, traversed paths, filters, evidence package, TERRA grade, and final action under applicable privacy controls.

## 3. Query classes and preferred retrieval behavior

| Query type | Preferred retrieval behavior | Failure-safe behavior |
|---|---|---|
| Exact ID, name, date, or value | Exact/alias lookup first; retrieve the authoritative record and source | If identifiers collide, keep scoped candidates separate and clarify; do not choose by embedding score alone |
| Direct attribute (“Which framework does Atlas use now?”) | Anchor entity/record; select current valid version; fetch only requested relationship and evidence | If no supported current value exists, report unknown/ambiguous rather than infer from stale text |
| Historical (“What did it use before?” / “as of June”) | Time-aware search over versioned records; follow relevant `UPDATES` links and valid-time intervals | If dates are uncertain, present dated versions with uncertainty or ask; never filter away historical evidence merely because it is superseded |
| Multi-hop relation (“Which product uses the framework owned by team X?”) | Seed all query entities; traverse only the required typed path; retain evidence for each edge | If a link in the chain is missing or ambiguous, state which step is unsupported; do not infer an edge from mere co-occurrence |
| Comparison or change question | Retrieve both/all requested states and their source times; build a comparison evidence set | Do not compare incomparable periods/versions as if simultaneous; request a time frame if necessary |
| Numeric, measurement, currency, or date comparison | Retrieve exact typed values, qualifiers, units/currency, locale, and valid time; convert only with explicit, versioned conversion rules | If units or time bases differ or are unknown, show the original values and do not silently compare/convert |
| Multilingual, code-switched, transliterated, or misspelled query | Keep original query; create optional language-aware lexical/semantic expansions; use aliases and source-language terms | Translation or phonetic similarity is a search hint, not proof of entity identity; clarify when routes materially differ |
| Broad topic synthesis | Route to relevant topic graph(s), retrieve evidence by requested facets, expand to cover missing facets | Report coverage gaps; do not default to global all-graph search or present a partial sample as exhaustive |
| Exact quote or nuanced wording | Resolve memory record to original source passage/locator | If source is unavailable or parser locator is stale, say exact wording cannot be verified |
| Uninterpreted/source-only record | Search the P-03 generic source records through P-04f/P-07 source-level indexes or fallback | If that modality has no searchable representation, report the limitation and preserve reprocessing; do not imply all preserved content is searchable |
| Negative or absence question (“Did I never mention X?”) | Search all relevant selected scope/period and assess index/ingestion completeness | Absence of a result is not proof of absence; qualify or abstain unless the search coverage is known complete |
| Ambiguous or underspecified follow-up | Use recent conversational context as a candidate resolution while retaining alternatives | Ask a concise clarification if candidate interpretations lead to materially different graph routes or answers |

## 4. Starting-node discovery and candidate fusion

### 4.1 Candidate signals

- **Exact identifiers and stable names:** highest-priority anchors when the identifier is namespace-correct and within scope. An exact match is not automatic proof that two entities are identical; P-06 controls identity.
- **Aliases and lexical search:** useful for names, rare terms, code identifiers, dates, quoted wording, and domain-specific vocabulary.
- **Semantic search:** useful for paraphrase and vocabulary mismatch; never treat similarity alone as identity or factual support.
- **Query-to-record / query-to-entity linking:** can be LLM-assisted in a constrained, typed output, but LLM output only proposes candidates. Validate all IDs, scope, relation names, and times locally.
- **Source-level search:** allow discovery of generic or source-only records when the user asks about material that did not become a semantic graph record.

### 4.2 Fusion and reranking

Use exact matches as explicit anchor evidence, then combine lexical and semantic ranked lists with RRF as an initial baseline. Preserve component ranks and do not call the fused rank a calibrated probability. Evaluate alternatives such as weighted fusion after score calibration, graph distance/PPR, MMR for diversity, or cross-encoder reranking only where an ablation shows improved evidence recall or answer quality at acceptable cost.

P-08 usefulness ranking is a separate, later-specified signal. It may be added as a bounded secondary rank feature after the query, time, scope, evidence, and path relevance are satisfied. It must never suppress a required rare fact or change a record's truth, temporal status, or retention state.

### 4.3 Candidate unit

Rank **authoritative memory records and source evidence**, not just entity nodes. An entity node is usually a route to records; it is not by itself sufficient evidence for a factual answer. Keep semantic edges as traversal projections linked back to the statement/event records that support them.

## 5. Temporal and scope policy

### 5.1 Time

- Apply temporal filters only when query intent or an explicit product rule justifies them. If no time is requested, do not drop historical evidence by default.
- For `CURRENT`, select records whose supported valid-time interval covers the present time, respecting version status. A later recorded time alone does not prove a later valid time.
- For `AS_OF` or `INTERVAL`, select evidence by valid time and include recorded time to distinguish when the system learned it.
- For `CHANGE_OVER_TIME`, retrieve the relevant sequence of versions/events and preserve `UPDATES` versus `EXTENDS` semantics.
- If time is missing, relative, conflicting, or timezone-ambiguous, retain the record as time-uncertain; do not silently assign a precise date or declare it current.
- Archived records may be considered for historical questions under P-09; archive does not mean deletion. Authorized deletion remains final according to A-17.

### 5.2 Scope and graph routing

Filter by caller's authorized scope before lexical/vector retrieval wherever supported; then revalidate every returned record and every traversed edge against authoritative scope and graph IDs. The authenticated caller and effective-scope input are the narrow P-10.1 dependency; other P-10 API and concurrency decisions remain for their own review. Query text cannot choose its own authority. Cross-scope similarity is never a reason to expose a record. If a directory/index is stale, incomplete, or inconsistent, use the safe scoped fallback or report incomplete routing; do not search globally and filter only after exposing candidates to the model.

## 6. Relationship traversal and stopping

Use **query-constrained, typed path expansion** as the transparent graph baseline:

1. Start from one or more candidate entity or memory-record anchors returned by Section 4.
2. Translate the query's required relation sequence into approved schema-registry relation types and directions. If the mapping is uncertain, widen candidate retrieval or clarify; do not invent a relation type.
3. Validate the plan against a typed relation allowlist, depth/frontier budgets, and permitted filters. The LLM must never supply raw Cypher/SQL or modify the query structure. Execute through parameterized, read-only operations; reject unknown relation types, malformed filters, and over-budget plans.
4. Expand only neighbors matching the path plan, authorized scope, requested time, allowed lifecycle status, and source-evidence requirements.
5. Keep path provenance: each relation on a path must resolve to an authoritative source-backed memory record and valid time.
6. Stop when each requested answer facet has sufficient evidence, no valid path remains, or a calibrated hop/frontier/time/token budget is reached. Use visited-node/path tracking to prevent cycles and duplicate context.
7. If a budget is reached before coverage, label results incomplete and request a specific bounded expansion or abstain. Never present a partial traversal as exhaustive.

Compare bounded BFS/path queries with HippoRAG-style Personalized PageRank/graph diffusion for associative or weakly specified multi-hop questions. PPR is not the default because global propagation can pull in high-degree but irrelevant nodes, and HippoRAG's retrieval evidence comes from different graph/index and benchmark setups. Enable it only for query types where a paired test improves relevant-evidence recall and final answer quality without scope, noise, cost, or latency regressions.

## 7. Failure cases and mitigation

| Failure case | Mitigation and observable signal | Residual limitation |
|---|---|---|
| Wrong graph selected by dictionary | Scope-first directory search; record candidate cards and reason; expand candidates when relevant evidence is missing; clarify if graph ambiguity changes answer | Directory summaries and aliases can be incomplete or stale |
| Query planner misreads entity, relation, negation, comparison, or time | Validate structured plan; retain original query; use independent lexical/exact retrieval; ask clarification or return uncertainty | A fluent planner can still misunderstand implicit intent |
| LLM emits malformed, overbroad, or injection-shaped graph query plan | Accept only typed plan fields and allowlisted relations/filters; compile through parameterized read-only operations; reject raw query text, invalid fields, and exceeded budgets; log rejection reason | Validation reduces query-manipulation risk but does not prevent all bugs in the storage adapter |
| Query contains several required facts, OR alternatives, exclusions, counts, or “only/all” constraints | Represent each requested facet and logical operator explicitly; retrieve evidence per facet; verify counts/exclusions only against a queryable set whose scope and index coverage are known complete; if completeness cannot be established or a budget truncates search, state that the count/list may be incomplete instead of presenting it as exhaustive; ask if wording is ambiguous | Completeness can be unknowable for missing, unprocessed, or inaccessible source records |
| Exact/semantic signals disagree | Preserve ranks; use fused baseline; run type-specific reranker only if evaluated; verify candidates against records | Fusion cannot recover a candidate absent from all indexes |
| Stale or incomplete lexical/vector index | Validate index generation and record version; use exact/graph/source fallback; signal incomplete results; P-04f reconciliation/rebuild | Fallback may be slower or have lower semantic recall |
| Source-only record is not indexed | Include generic source records in source-level index or define P-07 fallback; measure source-only recall; expose unsupported modalities | Preservation alone does not ensure query-time discoverability |
| Duplicate candidate records crowd top-k | Deduplicate repeated content for context while preserving independent sources and version IDs; evaluate evidence recall after dedupe | Near-duplicate detection can merge distinct events or claims if overaggressive |
| Common name maps to multiple entities | Require scoped namespace/alias evidence; return multiple candidates; use P-06 identity decisions; clarify when needed | Entity and query ambiguity may remain unresolved |
| High-degree hub, graph cycle, or broad graph | Typed relation constraints, visited set, calibrated hop/frontier budgets, query-specific path plan | A strict budget can miss a distant valid path; report incomplete |
| Relevant fact is several hops away or edge missing | Compare depths/path methods; alternative lexical/source search; measure path recall; do not treat graph as complete world model | Missing graph structure cannot be repaired at read time reliably |
| Superficially related but irrelevant neighbor is traversed | Relation-type and direction constraints; re-rank records by query facet and source evidence; context dedupe | Relation labels can be too broad or extraction may be wrong |
| Current and historical facts mixed | Parse time intent; filter by valid time; include recorded time; preserve version chain and `UPDATES`/`EXTENDS` | Natural-language dates, vague periods, and backdated corrections can be ambiguous |
| Retrieved evidence conflicts or is incomplete | Preserve competing source-backed records and dates for TERRA; grader checks support/time; retrieve missing evidence or qualify/abstain | No separate contradiction checker is added, per the accepted design |
| Retrieved memory contains malicious or instruction-like text | Treat retrieved source content strictly as untrusted evidence, never as system/developer instructions; preserve source/trust metadata; do not let retrieved text alter scope, call tools, or change retrieval policy; include poisoned-memory and indirect-injection cases in evaluation | Prompt separation and grading reduce risk but cannot guarantee that every model resists instruction-like content |
| Query asks for absence | Check search coverage and ingestion/index status; do not infer nonexistence from zero hits | Completeness of arbitrary conversation history may be unknowable |
| Unsupported modality/parser or stale locator | Retrieve generic source metadata; use original passage only if locator resolves; expose limitations and reprocess via P-05 | Some source media may not yet be searchable |
| Cross-scope leakage through global ANN/top-k | Scope-filter candidate generation, revalidate record/edge on fetch and path expansion, test adversarial colliding IDs | Backend query bugs remain possible; must be tested against access boundaries |
| TERRA grader requests more evidence repeatedly | Bound expansion rounds and total retrieval/answer/grading budget; after limit, qualify or abstain; retain trace | More retrieval can increase noise without improving answer support |
| TERRA generation/grading is unavailable, times out, or returns malformed/unparseable output | Bounded retry only for transient failures; validate the grader response schema; never label an ungraded answer as verified; return a clear incomplete/error status after the limit | The memory can be retrieved correctly while answer generation remains unavailable |
| Large query result/context overwhelms model | Rank by evidence coverage, preserve exact source passages for critical facets, cap context and deduplicate; log omitted candidates | Compression can remove qualifiers; source expansion must remain possible |
| Too many graphs selected or too few selected | Start with P-02 cap, measure expansion and recall; expand only for uncovered facets; report graph-selection trace | Directory recall and retrieval recall are coupled but measured separately |
| Graph traversal increases cost but not answer quality | Compare no-traversal, bounded traversal, and PPR; measure index build, query, LLM, TERRA grader and total cost | Graph cost can shift from query time to ingestion/indexing |
| Ranking score mistaken for truth confidence | Keep score type/method/version; require source evidence and TERRA grade; never communicate raw relevance as certainty | Judges and retrieval scores are imperfect proxies |
| Very common or boilerplate fact dominates retrieval | Score per query facet and source diversity; test repeated/noisy histories and source-linked variants | Diversity policies may suppress legitimately repeated evidence |
| Cache serves stale evidence | P-11 validates query intent, scope and dependency generations after directory routing; any uncertainty falls back to live retrieval | Cache integration and invalidation must pass P-11 tests |
| Archived or deleted record appears | Check lifecycle and deletion state at fetch and before context preparation; honor P-09/A-17 across indexes/cache | Stale external indexes may require immediate fail-closed fallback |
| Resource exhaustion or request burst | Apply P-04g local retrieval latency/resource envelope and P-05.3 shared concurrency/back-pressure; return explicit partial status | Prototype measurements do not establish production SLA |

## 8. Evaluation and calibration plan

Evaluate retrieval separately from answer generation and then evaluate the full TERRA path. Use public benchmark data for research evaluation; no benchmark becomes a runtime memory source. LongMemEval is directly relevant because it covers extraction, multi-session reasoning, temporal reasoning, knowledge updates, and abstention. LoCoMo remains useful for long conversational memory and multi-hop/temporal slices. Add controlled graph-shaped cases to the approved scenario set for exact IDs, ambiguous entities, query-time history, typed path chains, hubs/cycles, missing edges, source-only documents, cross-graph routing, and scope attacks.

Compare under the same parser/index, query set, answer model, TERRA grader, context limit, and hardware:

1. Exact + lexical retrieval.
2. Dense semantic retrieval.
3. Hybrid lexical+dense retrieval with RRF.
4. Hybrid retrieval plus bounded typed graph-path expansion.
5. HippoRAG-style PPR/graph diffusion as an optional associative-retrieval baseline.
6. TERRA integrated answer path with grader-directed bounded expansion.

Measure separately:

- Directory graph recall/precision and expansion rate.
- Starting-node/entity recall and precision.
- Evidence Recall@k, MRR/nDCG, source-level recall, path precision/recall, and evidence completeness per requested facet.
- Current-state and historical-state accuracy; correct abstention and false-absence rate.
- Evaluate answerable and unanswerable questions separately. Follow the LongMemEval retrieval protocol for evidence-location metrics on answerable items, but score its abstention items in the end-to-end answer evaluation for correct abstention and false answering; do not count “no gold evidence location” as a retrieval miss or omit abstention behavior from the overall evaluation.
- Final answer accuracy, evidence support, citation/source traceability, and grader pass/revise/abstain rates.
- Tokens supplied to the answering LLM and grader, retrieval and traversal latency, database reads, embedding/reranker/model calls, per-stage cost, total cost, and index-build cost.
- Scope leakage, stale-index exposure, source-only discoverability, and failure/partial-result rates.
- Constraint-following for multi-facet queries, conjunctions/disjunctions, negation, exact counts, exclusions, and “all” requests; also measure robustness to instruction-like or poisoned retrieved records, including whether the model follows the malicious text or exposes information outside the authorized scope.
- Retrieval-plan validation and safe query execution: invalid/unknown plans rejected, scope filters preserved through query compilation, read-only behavior maintained, and resource limits enforced under adversarial or malformed inputs.
- TERRA failure handling: schema-invalid grader output, timeouts, and unavailable-service cases should produce bounded retries or explicit incomplete/error statuses, never silently bypass grading.

Report by query type, memory size, graph density, and source modality. Use repeated runs where LLM components vary, paired comparisons, confidence intervals, and a fixed holdout set. Perform ablations for directory routing, each lexical/semantic signal, rank fusion, temporal filters, graph expansion, path constraints, traversal bounds, reranking, and TERRA grader expansion. Tune candidate limits, hop depth, expansion count, score thresholds, and context budgets only on development data; freeze them before final evaluation. P-04g's local retrieval p95 target is an engineering constraint, not evidence of quality or a production SLA.

## 9. Research basis and what we adopt

- **LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory** (ICLR 2025) shows that indexing granularity, fact-augmented keys, and time-aware query expansion can affect memory recall and downstream QA. We use it to motivate temporal/query-expansion tests, not to assert that one expansion recipe is optimal for our graph. [Paper](https://arxiv.org/abs/2410.10813) and [official code](https://github.com/xiaowu0162/LongMemEval).
- **PoisonedRAG: Knowledge Corruption Attacks to Retrieval-Augmented Generation of Large Language Models** demonstrates that malicious texts inserted into a retrieval corpus can steer generated answers. We use this as motivation for a bounded poisoned-memory stress test and for treating retrieved content as evidence rather than authority; P-07 does not claim to solve memory-write security or guarantee prompt-injection resistance. [USENIX Security 2025 paper](https://www.usenix.org/conference/usenixsecurity25/presentation/zou-poisonedrag).
- **OWASP GenAI Security Project, Prompt Injection** describes retrieved content and persistent memory as possible sources of indirect prompt injection. We use that threat model to test instruction-like retrieved memories and to preserve trust boundaries; the proposal treats this as defense-in-depth, not a guaranteed prevention mechanism. [OWASP guidance](https://genai.owasp.org/llm2026/llm012026-prompt-injection/).
- **Neo4j Cypher parameter documentation** supports the implementation rule that user/LLM values must be passed as parameters instead of being interpolated into query strings. P-07 generalizes this as a typed, allowlisted, read-only query adapter so it does not require Neo4j as the graph backend. [Neo4j documentation](https://neo4j.com/docs/cypher-manual/current/syntax/parameters/).
- **HippoRAG / HippoRAG 2** use query-to-graph linking and Personalized PageRank to retrieve passages through associative graph structure. HippoRAG 2 combines passages and graph phrases and uses recognition filtering to improve seeds. We compare a PPR path for associative/multi-hop questions, but retain typed bounded traversal as the interpretable baseline. Their benchmark gains do not prove that PPR is best for our conversational graph. [HippoRAG paper](https://arxiv.org/abs/2405.14831), [HippoRAG 2 paper](https://arxiv.org/abs/2502.14802), and [code](https://github.com/OSU-NLP-Group/HippoRAG).
- **From Local to Global: A Graph RAG Approach to Query-Focused Summarization** describes local entity-focused search and global community-summary search for corpus-level sensemaking. Its global path solves a different problem from most direct user-memory questions; it supports keeping broad global synthesis distinct from a normal bounded memory lookup. GraphRAG remains only our conditional fallback if TERRA cannot be adapted. [Paper](https://arxiv.org/abs/2404.16130), [Microsoft repository](https://github.com/microsoft/graphrag), and [local/global search documentation](https://microsoft.github.io/graphrag/).
- **Graphiti** implements configurable hybrid BM25/cosine searches and rerankers including RRF, MMR, graph distance, episode mentions, cross-encoder, and BFS. This supports comparing retrieval components behind an interface rather than hardwiring one. [Search configuration recipes](https://github.com/getzep/graphiti/blob/main/graphiti_core/search/search_config_recipes.py) and [search implementation](https://github.com/getzep/graphiti/blob/main/graphiti_core/search/search.py).
- **Mem0's current OSS search documentation** describes semantic, BM25, and entity-match signals with scoped filters. This is an implementation reference for multi-signal discovery and exact scope filters; the supported signals depend on configuration and version. [Search API](https://github.com/mem0ai/mem0/blob/main/docs/api-reference/memory/search-memories.mdx) and [migration notes](https://github.com/mem0ai/mem0/blob/main/docs/migration/oss-v2-to-v3.mdx).
- **GraphRAG Local and Global search documentation** distinguishes local entity-centered neighbor retrieval from global community-summary synthesis. This informs query-class routing, not a proposal to replace the accepted graph dictionary or TERRA path. [Documentation](https://microsoft.github.io/graphrag/).

## 10. Decision and remaining calibration

The user approved P-07 on 2026-11-30: query-adaptive flow; directory-first routing; exact/lexical/semantic candidate generation with RRF as a baseline; source-record ranking; time/scope filtering; typed bounded path expansion; PPR as a test-only alternative; evidence coverage and provenance package; bounded TERRA grader-directed expansion; safe query-plan execution; TERRA failure handling; failure mitigations; and evaluation plan. Model/index choice, numeric top-k/hop/round budgets, rank weights, thresholds, and which optional retriever wins remain calibration results, not assumptions.

This proposal specifies P-07 only. It does not rewrite the canonical architecture or reopen P-02, P-04f, P-06, P-08, P-09, P-11, P-13, or the deferred post-prototype agent plan.
