# Phase 6 — Final Consistency Review

**Status:** Complete (2026-12-02). The ten cross-document assertions and approved status corrections have been reviewed against the Phase 6 gate in `42_cross_plan_audit_register.md`. This verifies planning consistency only; it does not prove implementation behavior or change approved design decisions.

## Review sequence

The ten cross-document assertions in Section 5 of the audit register are reviewed in order. Each check records the controlling decisions, current documents compared, result, residual implementation/evaluation work, and any correction awaiting user approval.

| Check | Assertion | Status |
|---|---|---|
| 1 | Graph-directory lookup precedes graph/node search and remains in the flow | **Pass at design level** |
| 2 | Graph partition, scope filtering, and sharing agree across routing, API, access, and concurrency documents | **Pass at design level after approved status correction; implementation detail remains** |
| 3 | Source preservation, semantic records, and provenance agree | **Pass at design level after approved status correction** |
| 4 | Valid/recorded time, `UPDATES`, `EXTENDS`, and query-time `DERIVES` agree | **Pass at design level** |
| 5 | Parser/extractor selection and unsupported-input fallback agree | **Pass at design level; winners remain test-gated** |
| 6 | TERRA/provider boundary and conditional GraphRAG fallback agree | **Pass at design level; integration remains unimplemented** |
| 7 | Cache and background summaries obey scope, version, provenance, invalidation, admission, and deletion rules | **Pass at design level; modules remain test-gated** |
| 8 | Archive, rollback, deletion, backup, indexes, workers, and restore replay agree | **Pass at design level; recovery drills remain unrun** |
| 9 | Shared access, revocation, multi-scope operations, and concurrent-write guards agree | **Pass after approved status correction; implementation remains** |
| 10 | Test-gated modules, deferred agent memory, benchmarks, and production requirements have accurate status | **Pass after approved status correction; evaluation remains unrun** |

## Check 1 — Graph-directory routing order

**Result:** Pass at design level.

- `06_main_architecture.md` states the provider consults the authorized graph directory before node search and preserves the directory as the first routing step.
- `31_p07_retrieval_traversal_proposal.md` orders authorization/scope establishment before directory search, then candidate-node search within selected graphs. It retains the provisional cap of three credible graph candidates and bounded expansion.
- `24_p04_remaining_decisions_proposal.md` and `25_neo4j_graph_storage_layout_proposal.md` define the directory card and require lookup before graph-node search.
- `34_p10_1_caller_identity_scope_proposal.md` requires the directory to be filtered by the caller's effective authorized scopes before candidate discovery.

No design contradiction was found. Runtime proof that every API/cache/index path preserves this order, scope filter, and safe fallback remains an implementation and P-15 evaluation requirement.

## Check 2 — Graph partition, scope, sharing, and access

**Result:** Pass at design level after an approved status correction; graph-local versus shared entity representation remains an implementation detail.

- `06_main_architecture.md`, `24_p04_remaining_decisions_proposal.md`, and `25_neo4j_graph_storage_layout_proposal.md` use one logical graph per durable topic/work area within an authorized scope. The prototype stores logical graphs with `graph_id` and `scope_id`; it does not create a physical database per topic.
- `34_p10_1_caller_identity_scope_proposal.md` requires trusted caller context, mandatory scope, directory filtering before search, checks at record/edge/path/cache/model boundaries, and explicit grants for sharing. Graph selection cannot widen scope.
- `35_p10_2_shared_memory_api_contract_proposal.md` prevents prompt-supplied scope authority and requires API transports to use the same authorization-enforcing service.
- `36_p10_3_scope_grant_administration_proposal.md` uses explicit direct scope grants; graph edges do not confer access; sharing is private by default and revocable through authorization epochs.
- `37_p10_4_concurrent_write_conflict_policy_proposal.md` binds conflict guards and prepared writes to scope and authorization epochs.
- **Stale wording corrected:** `08_prototype_scenario_catalog.md` §4 had said “exact scope rules remain open.” With user approval, it now states the approved scope/grant rules and preserves graph-local versus shared entity representation as an implementation choice.

**Correction applied:** The scenario now distinguishes approved authorization semantics from the still-open physical/logical entity-representation choice.

No architecture decision changed. This was a status correction in the scenario catalog.



## Check 3 — Source preservation, typed records, and provenance

**Result:** Pass at design level after an approved status-only correction in `09_heterogeneous_memory_record_design.md`.

- `09_heterogeneous_memory_record_design.md` preserves immutable source items, separate processing runs, zero-or-more typed interpretations, source locators/evidence, meaningful semantic graph projections, and a GenericRecord/source-only fallback when interpretation is unsupported. The detailed Fact/Claim payload and projection baseline are approved.
- `27_p04d_ingestion_transactions_proposal.md` commits the intake receipt independently from accepted materialization, links accepted records and directory/index work to the source, and retains the source when extraction/admission yields no graph record or fails.
- `30_p06_4_write_admission_proposal.md` keeps source preservation independent from graph admission; rejected, held, quarantined, or unsupported candidates do not become accepted semantic facts.
- `38_p13_terra_compatibility_proposal.md` requires answer citations to resolve to supplied record IDs and source records/locators.
- **Stale status wording corrected with approval:** The document status and decision sections approved the common wrapper, graph-projection baseline, and detailed Fact/Claim payload, while earlier subsection headings/paragraphs called them next decisions. The approved correction changes only those labels and the status summary; it retains open registry population, thresholds, implementation, and evaluation work.

The source/provenance requirements agree. Parser fidelity, locator resolution, storage round-trips, and runtime preservation still require implementation and evaluation. The design does not guarantee semantic interpretation of every possible input.

## Check 4 — Temporal semantics and query-time inference

**Result:** Pass at design level.

- `09_heterogeneous_memory_record_design.md` separates valid time (when a claim/event applies) from recorded time (when the system learned/recorded it), retains uncertain or unknown time, and distinguishes temporal version status from P-09 lifecycle state.
- `15_event_memory_record_proposal.md` keeps occurrence time distinct from receipt/record time and uses the approved `UPDATES`/`EXTENDS` meanings; it says event order alone does not prove causality.
- `31_p07_retrieval_traversal_proposal.md` selects by valid time for current/as-of/interval questions, preserves recorded time and history, and treats query-time derivations as evidence-linked inference rather than stored source fact.
- `38_p13_terra_compatibility_proposal.md` requires TERRA to preserve valid/recorded times and version links, and to label `DERIVES` only when needed for the current query.
- The accepted meaning remains: `UPDATES` changes the selected state while preserving the prior version; `EXTENDS` adds co-valid detail without invalidating it; `DERIVES` is query-time-only inference.

No semantic contradiction was found. Date parsing, interval boundaries, recorded-as-of query behavior, and model wording remain implementation/calibration and evaluation concerns; they do not change the accepted time model.


## Check 5 — Parser/extractor selection and unsupported-input fallback

**Result:** Pass at design level; parser winners remain test-gated.

- `10_parser_input_inventory.md` defines expected input families and coverage tiers while explicitly selecting no parser or modality winner.
- `12_parser_extractor_candidate_review.md` keeps candidates shortlisted and requires per-family comparisons; complementary ensembles are retained only when measured quality gains justify their cost and complexity.
- P-16 in `07_prototype_readiness_decision_log.md` approves type/subtype routing, per-family winner selection, and a complementary pipeline only when testing supports it. It distinguishes candidate-pool approval from tool adoption.
- `09_heterogeneous_memory_record_design.md` and `22_extraction_schema_interface_proposal.md` preserve unsupported/failed inputs as source or GenericRecord material, keep parser output separate from LLM interpretation, and prohibit invented semantic edges.
- P-18 is an integration/regression corpus; its small per-family sample cannot establish broad parser superiority. P-15 governs the larger reviewed evaluation needed for research claims.

No contradiction was found. Selection by input family, ensemble conditions, and preservation fallback agree. Actual parser/tool winners, coverage thresholds, and expanded gold-labeled evaluation remain execution work.

## Check 6 — TERRA/provider ownership and GraphRAG fallback

**Result:** Pass at design level; integration remains unimplemented.

- `06_main_architecture.md` assigns authorization-aware directory routing, starting-node search, temporal selection, graph traversal, and evidence packaging to the memory provider. TERRA may plan/request bounded expansion, then generates and grades.
- `31_p07_retrieval_traversal_proposal.md` supplies the detailed query flow: the memory provider performs directory and graph search, while the evidence packet is handed to TERRA. Its broad summary calls TERRA the planned retrieval/generation/grading integration; the detailed steps and P-13 contract make clear that this does not transfer graph-search ownership.
- `38_p13_terra_compatibility_proposal.md` fixes the injected-provider boundary, prevents silent use of TERRA's judicial collection in general-memory mode, and reserves GraphRAG for a documented failed adapter-feasibility attempt followed by comparison and separate user approval.
- The current diagram source/PDF repeats this provider/TERRA split and labels GraphRAG as a non-automatic last-resort option requiring separate approval.

No design conflict was found. TERRA adapter implementation, compatibility demonstration, exact model/provider configuration, and P-15 verification remain open; modifications to the separate TERRA repository are not included in this planning audit.

## Check 7 — Cache and background summaries

**Result:** Pass at design level; P-11 and P-12 remain optional and test-gated.

- `28_p11_cache_contract_proposal.md` stores source-linked evidence, not final answers. Cache lookup occurs only after authorization and graph-directory routing; hits recheck scope, query/time intent, evidence coverage, source versions, dependency generations, and current permissions. Every uncertain, stale, unavailable, or failed check becomes a live P-07 retrieval miss. TERRA generation and grading still run after a hit.
- P-11 uses authoritative dependency-generation changes for immediate hit correctness; the P-04d outbox handles asynchronous stale-entry cleanup/reconciliation. TTL is a backup, not the primary freshness guarantee. P-09 deletion remains authoritative for cache copies.
- `29_p12_background_consolidation_proposal.md` reviews committed sources asynchronously and never delays foreground conversation. Its candidates retain source/version/locator links, distinguish direct content from derived synthesis, and return through schema, entity, evidence, scope/time, admission, and P-04d transaction/outbox checks. It cannot overwrite source history, silently settle conflicts, or write directly to the graph.
- `06_main_architecture.md` represents P-11 and P-12 as separate optional modules, with independent component and integrated gates; it tests their interaction only when both are proposed for activation. P-12 summaries become ordinary source-linked records retrieved through P-07.
- P-08 usefulness affects eligible evidence ranking only and does not determine cache eviction, truth, archive, or deletion. P-09 lifecycle controls apply to summaries and caches.

No design contradiction was found. Cache thresholds, dependency-key granularity, capacity, and failure-injection results remain calibration/implementation work. P-12 trigger thresholds, schema support, and benefit also remain test-gated. The agent-action/tool-experience extension remains explicitly deferred to the post-prototype plan and is checked again in Check 10.

## Check 8 — Lifecycle, transactions, indexes, backups, and restore

**Result:** Pass at design level; implementation and recovery drills remain outstanding.

- `33_p09_archive_rollback_deletion_proposal.md` distinguishes reversible logical archive, targeted history-preserving rollback, existing-copy deletion, and separately requested future no-store suppression. It requires immediate read revocation at the authoritative tombstone/revocation commit, followed by verified dependency-closure cleanup. Uncertain descendants are quarantined/reported rather than silently over-deleted; deletion takes precedence over restore/rollback.
- P-09 requires deletion status to distinguish immediate inaccessibility from verified purge and from backup-held copies awaiting configured expiry/erasure. It requires P-04e deletion-ledger replay before a restored service can become visible; missing/unreconciled ledger means fail closed.
- `27_p04d_ingestion_transactions_proposal.md` puts accepted graph changes and durable outbox intent in a bounded Neo4j transaction, then processes external/deferred index work at least once with idempotent version-aware workers, leases, retries, quarantine, and reconciliation. Canonical graph/source records remain authoritative; native Neo4j indexes are maintained by Neo4j, while external indexes are reconciled/rebuilt through workers.
- P-11 disables cache serving across restore until the cache epoch and derived views are reconciled. P-12 candidates must honor deletion/suppression fences and use the normal write/outbox path. The architecture diagram carries revocation, purge acknowledgment, isolated restore, deletion-ledger replay, and index/cache reconciliation.
- P-09 is explicit that backup-retention duration, erasure feasibility, authorization configuration, and operational timing targets are deployment settings coordinated with P-04e/P-10; these are not presented as already measured implementation guarantees.

No cross-document design contradiction was found. Actual outbox crash recovery, index rebuild, deletion-closure proof, backup restore, deletion replay, archive/rollback preservation, and concurrency behavior require the specified fault-injection and recovery drills before implementation can be considered verified.

## Check 9 — Shared access, revocation, scopes, and concurrent writes

**Result:** Approved semantics are consistent; several already-approved P-10 documents retain stale pre-approval wording. Status-only corrections are listed below for user review and have not been applied.

- `34_p10_1_caller_identity_scope_proposal.md` establishes trusted caller identity, operation-specific effective scopes, scope-filtered directory-first search, per-edge/record/cache/handoff revalidation, and fail-closed behavior. Its cross-component summary at §12 still says P-10.2 and later items “remain for their own review,” although P-10.2, P-10.3, and P-10.4 are approved.
- `35_p10_2_shared_memory_api_contract_proposal.md` specifies the common API and authorization boundary. Its opening says P-10.3 “will handle” grants and P-10.4 “will handle” conflicts, and §11.1 calls both items separate remaining work. Those design items are now approved; implementation and integration remain. §11.1 item 1 also asks whether to confirm REST/OpenAPI plus optional MCP, although §13 recommends that boundary and the P-10.2 design is recorded as approved; mark that choice approved while retaining the other provider/client/transport configuration questions.
- `36_p10_3_scope_grant_administration_proposal.md` is approved. Its §4.2 still said P-10.4 “will define” the wider concurrency protocol; §10 said concurrent grant changes “still need” concurrency semantics; §10.1 labeled approved choices as recommendations still “for user review”; and its closing paragraph said P-10.4 “must still resolve” concurrent updates. These were stale status statements and have now been corrected. The underlying approved grant model, capability/role decisions, recovery controls, and concurrency boundary were not reopened.
- `37_p10_4_concurrent_write_conflict_policy_proposal.md` is approved and supplies the shared conflict/invariant guards, lock-before-read validation, scope authorization fencing, and deletion/rollback/outbox race behavior. Its §9 heading called decisions “choices to settle,” its table header said “Status if P-10.4 is approved,” and the section ended by recommending that P-10.4 be approved. These labels have now been corrected to reflect the recorded approval without changing policy or implementation requirements.
- `06_main_architecture.md` and the current P-10 row in `07_prototype_readiness_decision_log.md` correctly state that P-10.1–10.4 are approved at design level while implementation and adversarial tests remain. Older dated entries in `07` explicitly record the historical state at the time and should remain historical.

**Correction applied with approval:** revised stale next/pending/recommendation wording throughout the approved P-10 summaries: §§3/12 and the final recommendation in `34`; the out-of-scope note, opening, §5 operation note, §11.1 item 1, and §13 summary in `35`; §§4, 4.2, 10, 10.1, §12, and the closing status sentence in `36`; and §9 plus its recommendation summary in `37`. The REST/OpenAPI plus optional MCP boundary is marked approved; remaining provider/client/transport configuration, implementation, integration, and testing are retained. No design statement or dated historical decision entry was removed.

## Check 10 — Test gates, agent extension, benchmarks, and production status

**Result:** The underlying plan is consistent. The approved benchmark and scoring plan now have consistent status wording; no performance result or implementation completion is claimed.

- `06_main_architecture.md` describes an accepted working design that is not experimentally validated. P-11/P-12 and other auxiliary modules remain test-gated; the core, adapter, and integrated system still require implementation and evaluation.
- `19_post_prototype_agent_extension_plan.md` correctly records full action-taking-agent memory as mandatory deferred work after the conversational-memory prototype experiments. `06` and P-15 defer MemoryAgentBench until that extension. Neither document claims the current prototype already supports agent actions, tool episodes, or reusable procedures.
- `40_p15_prototype_acceptance_evaluation_proposal.md`, the current P-15 row in `07`, and `41_p15_benchmark_selection_review.md` agree on the approved set: cleaned LongMemEval-S primary, LoCoMo secondary, MemConflict conditional on rights/label review, MemoryAgentBench deferred, P-18 regression/fault testing only, plus a separately authored held-out query stream. The scoring protocol is approved. Dataset hashes, adapters, model versions, thresholds, and execution remain open setup work; evaluation has not run.
- `41_p15_benchmark_selection_review.md` still titles §5 “Scoring protocol recommendation,” despite its front matter and §1 saying the protocol is approved. Its §7 begins “If approved and executed,” which makes the approved benchmark decision sound pending. Proposed wording is “Approved scoring protocol” and “When executed as specified.” This is a status-only correction; it must not suggest that evaluation has already happened.
- P-04/P-15 distinguish prototype acceptance and measured capacity from production claims. The plans retain a production-suitable design path, identify deployment and capacity inputs that must be measured/configured, and do not call the prototype a production deployment or SLA. The required post-prototype agent extension is an explicit exception to current scope, not a dropped requirement.
- Earlier pending statements in dated history sections of `07` describe the state before approval and are not current conflicts. The active decision table and later approval entries are the current status sources.

**Correction applied with approval:** changed the stale “proposed” benchmark-protocol heading in §4 and the stale scoring/review labels in §§5 and 7 of `41`; scoring details, evaluation requirements, production caveats, and historical entries remain unchanged. These edits do not suggest that the evaluation has run.

## Phase 6 correction gate

Checks 1–10 have been reviewed. The user-approved status corrections for Checks 9–10 have been applied and rechecked against the main architecture and active decision log. The ten design-level consistency checks pass. This completes Phase 6 and, with the user's confirmation that Phase 4 and Phase 5 were completed earlier, closes the six-phase planning audit. Implementation, security/concurrency drills, and benchmark evaluation remain unrun and are not claimed as verified behavior.
