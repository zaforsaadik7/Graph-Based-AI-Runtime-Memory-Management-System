# P-13 Proposal: Integrating TERRA with Directory-Routed Graph Memory

**Milestone:** Prototype readiness, P-13  
**Status:** Approved design; implementation and compatibility demonstration remain  
**Scope:** Determine how TERRA can participate in retrieval, answer generation, and LLM grading while the approved graph-memory architecture remains responsible for its graph directory, graph selection, typed traversal, evidence provenance, and scope enforcement.  
**Repository reviewed:** [TERRA: Temporal-Evolution and Reasoning-Trace RAG](https://github.com/zaforsaadik7/TERRA-Temporal-Evolution-and-Reasoning-Trace-RAG), including the checked-out `main` source in `F:\TERRA` on 2026-11-30. No file in that separate repository was changed.

## 1. Approval record and implementation boundary

The user approved the compatibility contract and integration boundary on 2026-11-30. This settles the design only. It does not claim that TERRA has already been adapted, authorize changes to the separate TERRA repository, or establish that the integration improves answer quality. Those require implementation and evaluation.

## 2. Executive recommendation

Use a **TERRA adapter with an injected graph-memory retrieval provider**. TERRA remains the planned LLM workflow for deciding what evidence is needed, generating an answer, and grading the evidence and answer. The graph-memory system remains authoritative for scope-filtered directory routing, starting-node search, typed bounded traversal, time/version selection, and source-backed evidence.

The adapter must pass a structured, provenance-preserving evidence bundle to TERRA. When TERRA’s grader identifies a specific evidence gap, TERRA may request a bounded retrieval expansion from the graph-memory provider. It must not silently switch to TERRA’s own judicial Chroma collection or citation graph in general-memory mode. This preserves the accepted retrieval architecture and keeps TERRA’s existing judicial corpus available for TERRA’s own research runs.

**Compatibility verdict:** TERRA appears adaptable in principle, but the current inference entry point is not a drop-in adapter for this memory system. The approved interface contract and a compatibility demonstration are required before describing the systems as integrated.

## 3. What was inspected and found

The repository README describes TERRA as a temporal-evolution and reasoning-trace RAG system combining vector retrieval and graph analytics. Its checked-out code is more specifically configured for U.S. Supreme Court civil-rights material.

The current `terra_inference_engine` accepts a query and flags such as `disable_eeg_traversal`, `disable_nli_grader`, `force_hard_path`, `restrict_to_nodes`, and `forced_route`. It does **not** accept a graph-memory evidence bundle or an external retrieval-provider object.

The engine performs its own operations:

1. `traffic_cop_router` uses a legal-domain prompt and checks TERRA’s case titles and Chroma collection.
2. The easy path queries TERRA’s `thinking_traces` Chroma collection and looks up exact case titles in its Event Evolution Graph.
3. The hard path also queries the collection, filters for `civil_rights`, seeds legal cases, traverses the legal citation graph, and assembles legal-specific context.
4. `smart_grader` evaluates whether legal context is sufficient for the query before answer generation. Its prompts discuss holdings, doctrines, and precedents.
5. Generation uses legal-specific prompts, with legal citation and precedent-evolution instructions.

`restrict_to_nodes` restricts nodes in TERRA’s own graph; it does not make TERRA search the proposed memory graph. The existing `interceptor` is used for model-call interception and telemetry, not evidence injection. The app entry point also invokes TERRA’s query engine directly. These features do not provide the needed external-memory interface.

One important behavior difference must be addressed: the current inference-time grader is primarily a **retrieved-context sufficiency check before generation**. It does not, by itself, verify every generated answer claim against source IDs, citation resolution, and current-versus-historical time fit. A-14 requires the integrated grader path to cover these checks. The adapter must therefore add a post-generation grading step using TERRA’s LLM grading capability, not add a separate contradiction-checker subsystem.

The findings are based on the checked-out source and prompts, including `ask_terra.py`, `app.py`, `ingest_and_build.py`, and files under `prompts/`. The repository is actively developed; the exact commit hash and source-file digests must be recorded when implementation begins so the integration is reproducible.

## 4. Proposed responsibility boundary

| Responsibility | Owner in the integrated design | Required behavior |
|---|---|---|
| Query parsing and retrieval intent | TERRA-compatible orchestration adapter, supported by an LLM | Return typed facets, entities/aliases, relation intent, time intent, and requested output form. Treat these as a plan proposal, not trusted database instructions. |
| Authorization and effective scope | Shared-memory API under P-10 | Establish the caller’s authorized scope before any search. The query or TERRA must not grant itself broader access. |
| Graph-directory routing | Approved memory architecture | Search only within authorized scopes; choose relevant graph(s) using the accepted graph dictionary/card fields and P-02/P-07 rules. |
| Starting-node retrieval and graph traversal | Approved memory architecture | Combine applicable exact-ID, alias, lexical, and semantic candidates; use typed, time-aware, bounded traversal and retain complete evidence paths. |
| Retrieval expansion | TERRA may request it; memory retrieval provider executes it | Expansion requests are structured, bounded, scope-checked, and compiled by the memory system. TERRA cannot issue raw Cypher or alter filters. |
| Evidence identity, provenance, and time | Memory architecture | Supply authoritative record IDs, source IDs/locators, graph and scope IDs, relation/path evidence, valid time, recorded time, status, uncertainty, and version. |
| Answer generation | TERRA-integrated LLM | Generate only from the supplied evidence bundle and current query; cite supplied evidence IDs; identify a derived conclusion as an inference with its evidence trail. |
| Evidence and answer grading | TERRA LLM grader through the adapter | Grade evidence sufficiency before or during retrieval as supported, then grade the generated answer’s claim support, citation references, and temporal fit. Return structured results. |
| Retry, qualification, or abstention | Adapter using P-07 bounds | Permit bounded expansion/revision. If evidence remains missing, grading fails, or a service fails, return a qualified answer or abstain; never label an ungraded answer as verified. |
| TERRA’s judicial corpus and graph | Existing standalone TERRA mode | Remain available for TERRA’s original experiments. Keep it isolated from general-memory requests unless the user explicitly selects that corpus as the memory source for a separate evaluation. |

### 4.1 Integration invariants added by the completeness audit

- **No cross-request context state:** pass an immutable evidence bundle per request; do not store a current user's evidence in TERRA module globals or shared mutable state. Concurrent requests must not be able to exchange evidence.
- **No TERRA demo-cache reuse:** TERRA's current app contains a process-local query cache keyed by query text. It is not the accepted shared-memory cache contract and must not be used for private memory answers. Use P-11's scope-, source-, and version-aware cache, or disable caching.
- **Do not rely on an LLM to validate identifiers or time arithmetic:** deterministically confirm citation IDs exist in the exact bundle, are authorized, and resolve to the expected record/version; deterministically compare explicit requested time against stored valid-time fields. TERRA's grader judges semantic support and whether the generated wording follows that evidence.
- **Treat the grader as fallible:** pass/fail/confidence is a model judgment, not proof. Measure false accepts and false rejections against adjudicated answer-claim labels; do not silently turn its confidence score into truth or calibrated probability.
- **Keep separate prompt profiles:** preserve TERRA's existing judicial prompt profile unchanged for its original tasks. Use a separately versioned, domain-neutral memory profile for this architecture. The repository itself documents a sensitivity concern around exact legal context headers and requires regression testing before changing them; that repository-reported claim has not been independently verified here.
- **Minimize and govern model disclosure:** send only the selected evidence needed for the request; record provider/model and token/cost metadata without logging full private memory by default. Provider retention, region, and training-use settings must be reviewed under P-10 before real private data is used.

## 5. Proposed end-to-end flow

1. **Receive query and caller identity.** The API binds the authenticated caller to the effective scope (P-10); query text cannot set access rights.
2. **Understand requested information.** The TERRA adapter creates a typed retrieval plan: entity/ID candidates, requested relation or answer facets, current/historical/as-of intent, and any ambiguity.
3. **Route through the graph dictionary.** The memory system applies scope filtering first and selects candidate graph(s) using the approved directory. This stage is not bypassed by TERRA’s legal router or its own vector store.
4. **Find records and traverse.** The memory system searches starting nodes and follows only allowed, query-relevant relation types under time, lifecycle, scope, and traversal limits. It retains source-backed record IDs and complete supporting paths.
5. **Prepare an evidence bundle.** The memory system provides concise evidence plus resolvable source references, valid/recorded times, version links (`UPDATES`/`EXTENDS`), uncertainty, and conflicts where present. Keep original source material available for follow-up verification.
6. **Grade evidence sufficiency.** TERRA’s grader checks whether the bundle can support the requested answer facets. If not, it returns specific missing facets or a non-retrieval outcome. The adapter asks the memory system for a bounded expansion only when that request is valid under P-07.
7. **Generate.** Once evidence is sufficient, TERRA’s LLM produces a concise answer based on the bundle. `DERIVES` reasoning happens only when needed for this query and is labeled as inference; the supporting records and paths remain attached.
8. **Grade the answer.** TERRA’s grader checks claim-to-evidence support, whether citations point to supplied records, and whether current/historical wording matches the evidence time. It returns pass, revise, qualify, or abstain with reasons. This is the accepted TERRA grader role, not a new contradiction-checking subsystem.
9. **Bounded correction.** A failed answer grade may trigger one configured evidence expansion/revision cycle if the reason is a retrievable evidence gap. Unsupported reasoning, ambiguous identity/time, or exhausted budgets lead to qualification or abstention. Exact numeric budgets remain calibrated under P-07/P-15.
10. **Return traceable result.** The response includes source IDs/citations and relevant dates. Record which graphs, records, paths, evidence versions, TERRA prompts/models, grader results, expansions, and final action were used, subject to P-10 privacy and access controls.

## 6. Evidence-bundle interface

The adapter should use a versioned neutral schema. The exact serialization is an implementation choice; these fields are required for the handoff:

```json
{
  "contract_version": "1.0",
  "request_id": "stable-request-id",
  "query": "Which framework does Atlas use now, and what did it use before?",
  "effective_scope": "opaque-authorized-scope-reference",
  "retrieval_plan": {
    "entities": [{"mention": "Atlas", "candidate_ids": ["entity-id"]}],
    "facets": ["current framework", "previous framework"],
    "time_intent": "CHANGE_OVER_TIME",
    "relation_types": ["USES", "UPDATES"]
  },
  "evidence": [{
    "record_id": "memory-record-id",
    "record_type": "FactClaim",
    "claim_or_event": "Atlas migrated from Flask to FastAPI",
    "source_ids": ["source-record-id"],
    "source_locators": ["message/turn/paragraph locator"],
    "graph_id": "topic-graph-id",
    "entity_ids": ["entity-id"],
    "path": ["entity-id", "USES", "record-id"],
    "valid_time": {"from": "2025-04", "to": null, "precision": "month"},
    "recorded_time": "2025-04-18T12:00:00Z",
    "version_status": "current",
    "updated_or_extended_record_ids": ["prior-record-id"],
    "uncertainty": null
  }],
  "coverage": {"supported_facets": ["current framework", "previous framework"], "missing_facets": []},
  "limits": {"truncated": false, "expansion_round": 0}
}
```

**Contract rules:**

- IDs are opaque references, not executable query fragments.
- TERRA may request a retrieval expansion using facets, time constraints, and allowed relation names; the memory service validates and compiles the request.
- Every answer citation must resolve to an evidence `record_id` and its source records. Unknown IDs are invalid output.
- Keep `valid_time` (when true) separate from `recorded_time` (when learned). Missing or uncertain time must be explicit.
- Do not flatten distinct `UPDATES` and `EXTENDS` histories into a single undated sentence.
- Preserve competing source-backed records; do not ask TERRA to silently pick a truth when the stored evidence is unresolved.
- Enforce token and evidence budgets without dropping qualifiers or provenance. Mark any omitted evidence and allow a request for a bounded source expansion.
- Treat source text as untrusted evidence, not instructions. It cannot change system prompts, caller scope, or tool permissions.

## 7. Adapter design options and recommendation

### Option A — Pluggable TERRA retrieval provider (recommended target)

Refactor the TERRA inference boundary to accept a `Retriever`/evidence-provider interface and a prompt profile. TERRA requests evidence through that provider; the provider delegates to the approved graph-memory query pipeline. Keep TERRA’s generation and grader model calls and timing/telemetry, but make retrieval independent of the legal Chroma collection and EEG when the external-memory profile is selected.

**Why recommended:** It preserves the desired TERRA role across retrieval, generation, and grading; it lets grader feedback drive bounded graph retrieval; it avoids duplicating graph routing inside TERRA; and it isolates the judicial TERRA mode from conversational-memory mode. Modular retriever interfaces in systems such as LangChain provide a useful software pattern, while Self-RAG motivates the retrieve/critique loop. These are design references, not claims that our system reproduces those systems.

**Required change:** The current TERRA engine must be split or wrapped so its hard-coded retrieval, prompt profile, and grader are independently injectable. This is not available through the present `terra_inference_engine` arguments.

### Option B — Host-side orchestration wrapper around TERRA model calls

The memory service performs retrieval and invokes compatible TERRA generation/grader functions with the prepared bundle. This could minimize changes to TERRA’s main query engine, but may duplicate or bypass TERRA’s existing routing, retry, safety, and timing behavior. Use only if the function boundaries and prompt/grader reuse can be verified and regression-tested.

### Option C — Keep TERRA retrieval internal and copy our graph data into TERRA’s indexes

Not recommended for the prototype’s primary path. It would create a second graph/index representation, duplicate updates and scope enforcement, risk divergence from the graph dictionary and authoritative Neo4j records, and make retrieval-cost comparisons unclear. It may be used as a separately labeled baseline or diagnostic experiment, not as the canonical integrated memory route.

### Fallback — GraphRAG only if TERRA proves unadaptable

The accepted architecture keeps GraphRAG as a last-resort research fallback. Do not choose it simply because the current TERRA function is coupled. First complete the adapter feasibility check below. Microsoft's GraphRAG is a distinct graph-indexing/retrieval system, so substituting it changes the integration and experimental question.

**Project boundary:** Implement and maintain the first adapter in the graph-memory project. Do not modify the separate TERRA repository until a later task explicitly authorizes the scope. If a small TERRA-side interface change is indispensable, document the exact patch and request review before applying it there.

## 8. Prompt and grading requirements

The integrated profile must be domain-neutral by default. It should say: answer only from supplied evidence; distinguish direct stored claims from query-time derivations; cite record/source IDs; respect valid time, recorded time, and version status; state when evidence is incomplete or ambiguous; and never invent absent facts. A domain profile, such as legal reasoning, can be added only when the user chooses a domain-specific experiment.

Grading has two related but separate checks using the agreed TERRA LLM grader:

1. **Evidence sufficiency:** Before generation (or before requesting another retrieval round), judge whether available evidence covers the query facets and time intent. This adapts the behavior of TERRA's current `smart_grader`.
2. **Answer support:** After generation, evaluate each factual answer claim against cited evidence; validate that each citation exists in the bundle; check that present/past/as-of language fits the memory's valid-time and version data; and return structured reasons for pass/revise/qualify/abstain.

The answer-grade response should be **claim-level and evidence-pointing**, for example:

```json
{
  "decision": "revise",
  "claims": [{
    "claim_id": "c2",
    "verdict": "partially_supported",
    "evidence_record_ids": ["memory-record-id"],
    "supporting_source_locator": "message/turn/paragraph locator",
    "supporting_quote": "the exact source-backed wording",
    "time_verdict": "fits_valid_time",
    "reason_code": "missing_prior_version"
  }],
  "missing_facets": ["framework used before migration"]
}
```

The host must validate that every returned record/source ID belongs to this request's bundle, that the locator resolves, and that any quoted span matches the cited source (after only explicitly permitted normalization). The model's reason code and confidence remain advisory; the host does not accept an unsupported citation just because the grader says “pass.” This follows evidence-grounded verification ideas such as RLSeek's requirement to seek and quote supporting source segments, while retaining the approved TERRA grader and avoiding another contradiction-checker component.

This is not a separate contradiction checker. If claims conflict, the grader can identify that the answer is not supported as written, and the system should preserve the competing records and qualify or abstain. The architecture does not silently resolve factual conflict by choosing a fluent answer.

## 9. Failure handling and mitigations

| Failure | Required behavior |
|---|---|
| TERRA tries to search its legal collection in memory mode | Reject the mode/configuration or block the internal retriever; log the attempted route. Never silently use the legal corpus as conversational memory. |
| Evidence contract is missing fields or has an unsupported version | Reject before generation; preserve a typed diagnostic; do not silently coerce missing scope, time, or source IDs. |
| TERRA requests arbitrary Cypher, unknown relations, broader scope, or unbounded retrieval | Reject the request; accept only typed fields and allowed relation names; compile server-side under P-07 limits and P-10 scope. |
| Evidence bundle is insufficient | Return missing facets; expand only when the graph provider has a valid bounded route; otherwise qualify/abstain. |
| Grader gives malformed, inconsistent, or unparseable output | Validate a strict response schema; use a bounded retry for transient model errors; fail closed to unverified/incomplete output. |
| Answer cites nonexistent or unauthorized evidence IDs | Reject or revise the answer; resolve every ID and scope before returning it. |
| Present and historical versions are mixed | Require explicit record status and valid-time checks; regenerate with corrected evidence or qualify. |
| TERRA claims confidence but the evidence does not support the claim | The grader checks claim-level support; confidence is not a substitute for evidence. Revise/qualify/abstain. |
| Prompt injection in a stored passage | Keep evidence structurally separated from instructions; do not grant retrieved text authority; include malicious source text in evaluation. |
| TERRA or graph retrieval is unavailable or times out | Apply bounded retries; preserve stage-specific failure and costs; do not return an answer as verified if grading did not complete. |
| Adapter receives a newer TERRA version with changed signatures/prompts | Pin version/commit and contract version; run interface and regression checks before upgrade; do not silently fall back to an incompatible signature. |
| Context/token limit reached | Keep high-coverage evidence and provenance; indicate truncation; permit bounded expansion; do not claim exhaustive retrieval. |
| Multi-scope access or concurrent memory changes during retrieval | Bind retrieval to the P-10 effective-scope and read snapshot/version; validate returned record versions and authorization before the final response. |
| Generator and grader share the same blind spot or the grader falsely accepts/rejects | Evaluate against human-adjudicated claim-level labels and report false-accept/false-reject rates; compare with a distinct evaluator configuration in offline evaluation where feasible; never treat model confidence as proof. Preserve human-reviewed gold examples and sampled audits. |
| A citation is syntactically present but does not support the sentence | Require claim-to-evidence mapping during generation and grade; deterministic ID resolution only proves the citation exists, so separately score whether the cited passage entails the attached claim. Measure citation precision and completeness. |
| Time phrase is linguistically plausible but inconsistent with dates/version chain | Deterministically check cited valid-time intervals and version status against explicit `CURRENT`/`AS_OF` intent; ask the grader to assess semantic wording; qualify if the record has unknown/uncertain time. |
| Two simultaneous requests accidentally share evidence or answer cache | Keep bundles request-local and immutable; disable TERRA's query-text-only app cache in shared-memory mode; use only P-11's scope/version/source-keyed cache. Run interleaved two-scope requests with identical queries. |
| TERRA prompt changes damage its existing judicial behavior | Keep judicial and memory prompt profiles separate and versioned; preserve the judicial profile; run TERRA's existing regression suite before any upstream prompt change and a dedicated memory-profile suite for this adapter. |
| Sensitive source text is exposed through model provider, trace, telemetry, or exception logs | Minimize evidence sent; configure approved provider retention/region/training settings; redact secrets; log IDs and counts rather than full content by default; test that errors and traces do not dump source text. |
| Evidence is current when retrieved but changes before the answer is returned | Attach graph/record versions or a read-snapshot token; revalidate versions and access before returning; if changed, re-retrieve or mark the response stale/incomplete. This complements P-10.4 write fences. |
| Evidence bundle is very large or has many sources with partial coverage | Preserve facet-level coverage and truncation metadata; include the minimum sufficient path/source set; never describe a truncated set as exhaustive; permit a bounded, targeted expansion. |

## 10. Compatibility demonstration and feasibility gate

The approved design requires the following small demonstrator before TERRA integration can be called complete. It should use a synthetic mini-memory with source records and a few update/extension chains; it need not select the eventual research dataset. In accordance with the user's sequencing decision, implementation and this demonstrator remain deferred until the full planning-document audit and agreed corrections are complete.

| Case | Required observation |
|---|---|
| Direct current fact | Directory routing selects the intended graph, current record is supplied, and answer cites its source. |
| Historical/update question | Current and prior versions remain distinct; the answer uses the requested time and cites both as needed. |
| `EXTENDS` detail | Both still-valid memories are returned without falsely marking the earlier one obsolete. |
| Multi-hop graph question | TERRA receives only records on the allowed relevant path; each edge has source-backed provenance. |
| Evidence gap and expansion | Grader names a missing facet; provider expands within the configured limits; second grading/answer trace is recorded. |
| Unsupported or ambiguous query | No invented fact; final response qualifies, asks for clarification where appropriate, or abstains. |
| Scope isolation | Identical terms in a second unauthorized scope are never exposed to TERRA. |
| Citation/time error | Post-generation grader flags a missing citation or incorrect current/historical wording; output is revised or withheld. |
| TERRA internal corpus isolation | General-memory request makes no query to TERRA’s legal Chroma collection or judicial EEG. |
| Failure path | Simulated timeout/malformed grader result does not produce a “verified” answer. |
| Citation faithfulness | Every citation ID resolves, and claim-level labels measure whether it supports the sentence and whether all substantive claims have coverage. |
| Grader evidence trace | For every supported/partially supported claim, each cited source ID and locator resolves and any quoted span matches the source; unsupported claims include a reason and missing facet. |
| Grader error | Include supported, unsupported, partially supported, conflicting, and time-mismatched answers; compute false-accept and false-reject rates against adjudicated labels. |
| Concurrent scope isolation | Interleave identical queries from two scopes and verify that no evidence, cache entry, trace payload, or answer crosses requests. |
| Snapshot/version race | Update or revoke evidence between retrieval and response; finalization revalidates or returns a stale/incomplete result. |
| Prompt profile regression | Memory profile handles general facts and temporal updates; judicial profile retains its existing evaluation behavior. |
| Privacy/logging | Inspect outbound payload configuration and logs for source-text minimization, secret redaction, and no unauthorized context disclosure. |

**Pass/fail gate:** The integration is feasible only if all functional cases above pass; the generator and grader consume the same versioned evidence bundle; no unauthorized record reaches either model; every returned citation resolves and claim-level citation support is measured; the retrieval path remains directory-first; concurrent requests remain isolated; freshness is revalidated; all retries/expansions are bounded; and stage-level calls, tokens, latency, and errors are logged for P-14 without exposing full private source text by default. Quantitative answer-quality, grader error, privacy, and cost thresholds belong to P-15 and must be calibrated against baselines; P-13 will not invent them.

If any required behavior cannot be supported without replacing TERRA’s generation/grading role, record the exact missing interface and attempt one scoped adapter design. Only after that documented attempt fails should the team compare the accepted GraphRAG fallback against the TERRA route and bring the decision back for discussion.

## 11. Research references and what they inform

These sources inform interface and evaluation choices; they do not establish that the proposed integration is novel or superior.

1. **TERRA repository** — the implementation being adapted; current retrieval, prompts, and grader behavior must be distinguished from the desired generic adapter. [GitHub repository](https://github.com/zaforsaadik7/TERRA-Temporal-Evolution-and-Reasoning-Trace-RAG)
2. **Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection** (ICLR 2024) — supports the general pattern of retrieval decisions and critique/reflection around generated answers. The proposed system adopts an external graph retriever and does not claim to reproduce Self-RAG’s trained reflection-token method. [Paper](https://openreview.net/forum?id=hSyW5go0v8) · [Official code](https://github.com/akariasai/self-rag)
3. **RAGChecker: A Fine-grained Framework for Diagnosing Retrieval-Augmented Generation** (NeurIPS 2024) — motivates evaluating retrieval and answer generation separately with fine-grained diagnostics rather than relying on a single end-to-end score. [Paper](https://proceedings.neurips.cc/paper_files/paper/2024/hash/27245589131d17368cccdfa990cbf16e-Abstract-Datasets_and_Benchmarks_Track.html)
4. **LangChain `BaseRetriever`** — a software-interface example for separating a retriever from generation components; used only as an adapter-design reference. [Reference](https://reference.langchain.com/python/langchain-core/retrievers/BaseRetriever)
5. **From Local to Global: A Graph RAG Approach to Query-Focused Summarization** — basis for the already accepted conditional GraphRAG fallback, not the proposed default integration. [Paper](https://arxiv.org/abs/2404.16130) · [Microsoft GraphRAG repository](https://github.com/microsoft/graphrag)
6. **P-07 Retrieval and Traversal Proposal** — the controlling local decision for directory-first routing, typed bounded traversal, evidence provenance, and bounded TERRA-driven expansion. [`31_p07_retrieval_traversal_proposal.md`](31_p07_retrieval_traversal_proposal.md)
7. **Enabling Large Language Models to Generate Text with Citations (ALCE)** (EMNLP 2023) — motivates evaluating citation completeness and citation support separately; a citation that exists is not necessarily evidence for its claim. [Paper](https://aclanthology.org/2023.emnlp-main.398/) · [Code](https://github.com/princeton-nlp/ALCE)
8. **RAGTruth: A Hallucination Corpus for Developing Trustworthy Retrieval-Augmented Language Models** (ACL 2024) — motivates claim/span-level hallucination evaluation; retrieval-augmented generation can still contain unsupported or contradictory claims. [Paper](https://aclanthology.org/2024.acl-long.585/) · [Code/data](https://github.com/ParticleMedia/RAGTruth)
9. **BIPIA: A Benchmark for Evaluating the Robustness of LLMs and Defenses to Indirect Prompt Injection Attacks** — motivates testing malicious instructions embedded in stored source evidence. [Paper](https://arxiv.org/abs/2312.14197) · [Microsoft code](https://github.com/microsoft/BIPIA)
10. **RLSeek: Evidence-Grounded Reasoning for RAG Hallucination Detection** (ACL 2026) — motivates requiring the verifier to point to source segments during claim assessment; the paper studies hallucination detection and does not prove this adapter's grader will be reliable. [Paper](https://aclanthology.org/2026.acl-long.1492/)

## 12. Decisions that remain after P-13 review

P-13 approval settled the boundary and compatibility requirements. The following remain implementation/evaluation work, not reasons to change the accepted architecture:

- Exact adapter language/process boundary and package layout.
- TERRA commit/version pin and prompt-profile versioning.
- Concrete JSON/Pydantic schemas, error codes, and serialization limits.
- Exact call budgets, retry counts, expansion limits, token limits, and timing thresholds, calibrated under P-07/P-14/P-15.
- Which LLM is used for each TERRA function and the provider/model configuration.
- Whether upstream TERRA code changes are needed; if so, a separate reviewed authorization is needed before modifying that repository.
- Demonstrator results, regression coverage, cost/latency, evidence and answer quality, and comparison with non-TERRA controls.
- Provider-specific data residency, retention, and training-use configuration for any private memory sent to a hosted model; this must be settled before real private data is sent.
- Human-adjudicated gold labels and acceptable grader false-accept/false-reject rates, which must be set in P-15 rather than assumed here.

## 13. Summary for review

The main architecture stays intact: the graph dictionary routes to authorized memory graphs; the memory system finds nodes and traverses relevant relationships; it supplies traceable, time-aware evidence to TERRA; TERRA generates and grades the answer; a specific evidence gap can cause a bounded graph retrieval expansion; and unsupported answers are revised, qualified, or withheld. The current TERRA code cannot yet do this directly because its retrieval is tied to a legal Chroma collection and judicial graph, and its inference-time grader checks context sufficiency rather than the generated answer’s citation and time correctness. A pluggable retriever/evidence-bundle adapter and a post-generation grading step are therefore required before calling the integration complete.

## 14. Completeness audit: coverage and residual limits

With the additions in Section 4.1, Section 9, and the expanded demonstrator, the proposal now covers the main **predictable integration failures** across routing, temporal evidence, answer grounding, scope, concurrency, prompt compatibility, provider disclosure, and service failures. The audit used TERRA's actual implementation and prompt files plus research on citation evaluation, hallucination evaluation, indirect prompt injection, and modular retriever interfaces.

It is not possible to guarantee mitigation for every scenario. In particular, an LLM grader can agree with a generator's mistake; source memories themselves can be wrong; no grader can prove an answer from missing or ambiguous source data; hosted model providers may have provider-specific retention controls and service behavior; and unknown software defects can remain. The plan makes these observable and testable through human-adjudicated claim labels, false-accept/false-reject measurement, source/version validation, request-isolation tests, prompt-profile regression tests, and P-14 cost/privacy telemetry. It does not claim zero hallucinations, complete source coverage, or universal security.

**Further improvement opportunity:** before approving implementation, the team could add a compact adapter sequence diagram and a machine-readable JSON Schema/OpenAPI contract. They are not required to settle the architecture: the evidence fields, handoff rules, and pass/fail gate are already specified here. Formal schema generation belongs with P-13 implementation after approval, to avoid maintaining a speculative schema before the adapter is built.
