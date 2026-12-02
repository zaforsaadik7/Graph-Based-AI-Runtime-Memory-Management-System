# Prototype Implementation Plan

**Status:** Full-scope implementation selected by the user on 2026-12-02; module plan active. M1–M5 are complete, including the M5 final audit and live database checks on 2026-12-03. Current module: M6. The only running API endpoint remains the local health endpoint; M5 adds an internal durable intake service, not a public memory endpoint.
**Plan date:** 2026-12-02 (Asia/Dhaka)
**Governing architecture:** [`06_main_architecture.md`](06_main_architecture.md)
**Detailed handoff:** [`46_prototype_implementation_reference.md`](46_prototype_implementation_reference.md)
**Standing rules:** [`47_prototype_implementation_working_rules.md`](47_prototype_implementation_working_rules.md)
**Repository:** [Graph-Based-AI-Runtime-Memory-Management-System](https://github.com/zaforsaadik7/Graph-Based-AI-Runtime-Memory-Management-System)

## 1. Purpose and decision boundary

This plan turns the approved architecture into small, ordered, reviewable implementation modules. Every module has a clear purpose, prerequisites, expected files, checks, and a completion gate. After each module, the user receives a plain-English report before work moves to the next dependent module.

This plan does not change the approved architecture. In particular, it preserves the mandatory graph directory before node search, source-first storage, the approved typed record families, temporal/version links, bounded graph retrieval, the memory-provider/TERRA boundary, scope checks, lifecycle safeguards, and the P-15 evaluation protocol.

The GitHub repository is connected and contains the approved architecture, implementation plan, and active prototype. The user selected the full implementation path in Section 5. Work proceeds module by module, with checks and a report after each module.

## 2. Rules applied to every module

1. **Small module:** implement one coherent behavior at a time. Before coding, provide its goal, inputs/outputs, dependencies, likely files, test cases, and completion conditions.
2. **Test before moving on:** run the module's agreed unit, integration, failure, security, or recovery checks as applicable. Also check its interaction with already completed modules and the relevant architecture invariants. A failing or unrun required check means the module is not complete.
3. **No shortcut that weakens quality:** the three-day deadline does not justify skipping design requirements, tests, security controls, or evidence. If schedule and approved scope conflict, stop and present a smaller explicit scope for approval.
4. **Simple implementation by default:** select the cleanest approach that fulfills the approved contract. If a different approach could materially improve quality or create a research contribution, explain the evidence, added complexity, risks, and test plan to the user before choosing it.
5. **No silent stack decisions:** exact runtime/library versions, API framework, identity provider, LLM/extractor, embedding provider, and TERRA model/provider are not currently approved. Recommend a simple default and check compatibility before pinning versions. Ask the user before a choice changes the approved architecture or research claim.
6. **One report after each module:** explain in plain English what changed, why, which files changed, commands and actual check results, remaining risks/failures, deviations, commit ID, and the next dependency.
7. **Commit discipline:** inspect the complete diff and staged file list; commit only a coherent completed module after its checks pass; push to `main`; record the commit hash in the module report. Never force-push. Do not publish secrets, local database files, private data, unreviewed benchmark data, caches, bytecode, or superseded artifacts.
8. **Keep old work out:** do not import pilot code/caches/results or CrackGraph. The synthetic parser fixtures under `data/prototype_corpus/sources/` are intentional test inputs; for example, `old_flask/app.py` is a tiny fictional parser fixture, not prototype application code.
9. **Keep research claims bounded:** distinguish implemented, tested, measured, and merely designed. A synthetic regression corpus alone cannot establish publication-level performance. A conference-style coursework paper and the longer Q1-journal goal are separate outcomes.

## 3. Proposed code and evidence layout

Keep the existing approved design documents and numbered proposals in the repository root for now; their relative links work there. Add implementation artifacts in a clear package layout rather than mixing source code with planning files:

```text
prototype/
  pyproject.toml                 # pinned app dependencies and tool settings
  src/memory_service/            # application package
    api/                          # REST boundary; optional MCP adapter
    core/                         # scope, records, policies, orchestration
    extraction/                   # parser and LLM provider adapters
    storage/                      # GraphStore and Neo4j adapter
    retrieval/                    # directory routing, search, traversal
    lifecycle/                    # archive, rollback, deletion, restore
    terra/                        # provider-injected TERRA adapter
  migrations/                    # ordered, checksummed database migrations
  config/                         # safe templates only; no credentials
  tests/
    unit/
    integration/
    security/
    recovery/
  scripts/                        # local setup/start/stop and repeatable runs
  runs/                           # ignored local outputs; export only reviewed artifacts
docs/implementation/              # module contracts and completion reports
artifacts/evaluation/             # approved manifests, scored results and plots
```

The exact app language and framework remain implementation choices. The current recommendation is Python because the approved Neo4j ingestion proposal uses the official Python driver and the approved corpus already has a Python generator. A small HTTP framework can be selected after version compatibility review; the API contract remains framework-neutral. This recommendation is not yet a user-approved stack decision.

The corpus at `data/prototype_corpus/` remains the deterministic regression fixture. Public benchmark data is fetched or mounted according to its access and redistribution rules; it is not copied into Git until its license and handling terms are checked. Large run outputs and secrets stay local and ignored; reviewed, reproducible result summaries belong in the repository.

## 4. Module plan

The modules below form the full approved implementation path. Several are too large for one coding session, so each must be split further if its contract or test report becomes hard to review. Do not combine modules just to fit a calendar day.

| Module | Build | Main checks before completion |
|---|---|---|
| **M0 — Repository baseline (complete)** | GitHub repository connection, initial architecture/docs/corpus commit, ignore rules, current diagram export, and clean `main` tracking. | Confirm `main` tracks `origin/main`; confirm excluded paths are ignored; inspect pushed commit and working tree. Completed as commits `c320f5e` and `0dc8a8e`. |
| **M1 — Runtime and local setup (complete)** | Python 3.12.16, FastAPI/Pydantic/Uvicorn, Neo4j Python driver, pytest/Ruff/HTTPX; Neo4j Community 5.26.34 with user-local Zulu JDK 21; locked dependencies; minimal loopback-only health API; local-only configuration and foreground Neo4j scripts. | Clean locked environment, unit test, Ruff, lock check, real API process, loopback socket checks, Neo4j version/edition and transactional rollback check passed. Full record: [`docs/implementation/modules/M1-runtime-setup.md`](docs/implementation/modules/M1-runtime-setup.md). |
| **M2 — Core contracts and caller context (complete)** | Define typed Python contracts for `CallerContext`, verified principal/client context, server-computed effective scopes and operations, `SourceItem`, `ProcessingRun`, the common `MemoryRecord` wrapper, `EvidenceRef`, directory entries, policy/validation decisions, and operation status. Type-specific payload schemas are M3. | 33 tests pass; clean locked environment, JSON schema generation, deep immutability, JSON round trips, identity/policy consistency, default-deny/operation/scope filters, source-scope non-widening checks, timezone/temporal checks, and M1 path-safety tests pass. Full record: [`docs/implementation/modules/M2-core-contracts.md`](docs/implementation/modules/M2-core-contracts.md). |
| **M3 — Versioned schemas and relation/event-kind registries (complete)** | Encode the approved Fact/Claim, Event, Preference, GoalOrPlan, and GenericRecord structures; keep payload-schema versions, relation-registry versions, event-kind-registry versions, and database migrations separate; add named-role semantic frames and the approved Fact/Claim distinctions. Seed only the three approved example predicates and four event kinds named in the approved Event proposal. Unknown or stale labels stay pending; promotion is disabled. | M3 contract tests cover payload families, semantic distinctions, separate registry version checks, aliases, unknown/stale/deprecated labels, endpoint compatibility, and 11 source-locator families. Full suite and current checks are recorded in the M3 report. Full record: [`docs/implementation/modules/M3-versioned-schemas.md`](docs/implementation/modules/M3-versioned-schemas.md). |
| **M4 — Neo4j layout, IDs, constraints, and migrations (complete after approved remediation)** | Implements app-generated IDs and validated mappings for logical graphs, directory cards, source/run/memory records, graph-local entities, typed literal values, source/evidence links, event roles/event relations, semantic projections, and prior→newer `UPDATES`/`EXTENDS` history. The full typed record remains authoritative; semantic edges retain claim ID, scope, registry/schema versions, time, factuality/world mode, and qualifiers. Includes versioned registry snapshot decoding and changeset history checks. Actual writes remain M10's atomic-materialization responsibility. | Exact Neo4j 5.26.34 + Liquibase Core/plugin 5.0.4 + Azul Zulu JDK 21.0.13.1 + Maven 3.9.16 compatibility verified; third additive changeset applied and repeat apply was a no-op; preflight checks target/version/ordered migration history, populated-store backup assertion, and postflight checks constraints/index readiness; live Bolt round trip verified rollback and chronological history direction; **135 tests passed**, Ruff, format, and lock checks passed. No old application schema existed to transform. Full report: [`docs/implementation/modules/M4-neo4j-layout-migrations.md`](docs/implementation/modules/M4-neo4j-layout-migrations.md). |
| **M5 — Durable source intake (complete)** | Accept an authorized source; stream exact bytes into a scope-isolated content-addressed `SourceStore`; assign stable caller-bound intake/source/reserved-run IDs; fingerprint scope, digest, media type, provenance, and source metadata; atomically create `SourceItem` metadata plus a separate `IntakeReceipt(RECEIVED)` before parser/model work. The actual `ProcessingRun` begins when M6/M10 starts a parser attempt. | Verified same caller/key/request replay; mismatch conflicts; separate caller key namespace; concurrent retry convergence; authorization-before-read; bounded chunks and byte limit; tamper/missing-object rejection; atomic Neo4j receipt/source rollback; replay validates source metadata against receipt; migration guards and repeat-apply behavior. **151 tests passed** including both live Neo4j integration suites; Ruff check/format, lock check, and migration postflight passed. M5 report: [`docs/implementation/modules/M5-durable-source-intake.md`](docs/implementation/modules/M5-durable-source-intake.md). Cross-store orphan and stale-staging cleanup remain later reconciliation/lifecycle responsibilities. Power-loss persistence is not claimed. Source-only search remains a later retrieval capability/limitation. |
| **M6 — Input-family parser routing** | Implement content/safe-metadata family detection and provider-neutral parser adapters. Compare candidate parsers/extractors by input family; select winners only from measured results. Use an ensemble only when measured gains justify its cost. | Run the approved corpus by family and compare coverage, content fidelity, structure, source locators, partial/error behavior, latency and cost. Include malformed/unsupported/oversize fixtures. Preserve original source and mark partial/failed/unsupported accurately. Do not claim every modality is semantically supported. |
| **M7 — LLM extraction and schema validation** | Implement provider-neutral structured-output extraction from parser blocks. LLM proposes typed candidates/entities/predicates/event kinds; local validation checks schema, source locators against original source, source support, scope, time, relation and event-kind registries, and processing-run version. Unknown, stale, or deprecated labels remain pending/rejected; M7 cannot promote or write registry entries. | Valid and invalid structured responses; hallucinated locator; incorrect scope; unsupported predicate/event kind; stale relation and event-kind versions independently; provider timeout/429; bounded one-time structural repair only; transient retries obey shared request/time/token/cost caps; no model output can execute graph writes, registry promotion, or Cypher. |
| **M8 — Entity candidate search and identity correction** | Candidate generation in authorized scope, then stable-ID/alias/context resolution and evidence-checked LLM comparison only for ambiguous matches. Support match/create/abstain and audited correction paths. | Same entity with aliases; same name/different entities; cross-scope names; missing identifiers; uncertain candidate; correction conflicts; historical records keep provenance; uncertain identities remain separate/held rather than forced to merge. |
| **M9 — Evidence-gated write admission** | Evaluate each atomic candidate and choose `PROMOTE`, `LINK_EVIDENCE`, `HOLD`, or `SOURCE_ONLY`. Keep source preservation independent. Add type-aware durable-value signals and reason codes; LLM can recommend but deterministic policy maps to outcomes. | Mixed message admits one supported fact and holds another; unsupported inference is not promoted; repeated evidence links rather than duplicates; time/scope/identity uncertainty holds; candidate budget exhaustion defers; rejected semantics leave source intact and retrievable; policy version and concise decision reason recorded. |
| **M10 — Atomic materialization and outbox** | Prepare outside Neo4j; atomically commit each bounded accepted unit, directory update and durable outbox intent. Add leases/fencing, stable child units for large inputs, idempotent worker/reconciliation, and explicit processing states. M15 writes registry-change notification intents in the same transaction as registry snapshots and audit records; M10 dispatches them to dependent caches/indexes. | Inject failures before/during/after commit; retry does not duplicate records, history, or registry notifications; stale worker cannot commit; incomplete parent resumes from child unit; outbox replay is at-least-once and idempotent; poison event quarantined; index failure does not lose canonical graph/source/registry state. |
| **M11 — Directory-first graph and lexical/vector indexes** | Keep directory as mandatory first retrieval stage; build approved Neo4j full-text/vector indexes behind replaceable interfaces; index entity names/aliases and appropriate source-linked text; apply scope/status/time filters and authoritative candidate validation. | Assert no node/index search runs before authorized directory selection; stale directory triggers bounded same-scope fallback/reconciliation; stale/unauthorized index hits are rejected; index outage falls back to exact/lexical/graph path; concurrent update/delete and backfill reconciles versions. Embedding provider/settings remain a recorded selection. |
| **M12 — Query understanding and bounded traversal** | Extract entity/ID, requested relation/answer type and time intent; select up to three credible graph candidates initially; search starting nodes; traverse relevant semantic/`UPDATES`/`EXTENDS` paths under evidence, scope, node, hop, token and latency bounds; assemble source-backed evidence. | Query suite covers exact IDs, aliases, distractors, multi-graph queries, no-match, current/as-of/history/interval questions, negation/uncertainty, related-memory expansion, and incomplete evidence. Verify irrelevant neighbors are excluded, every returned fact resolves to source, scope holds across paths, bounded expansion/abstention works. Calibrate numeric limits rather than treating provisional values as results. |
| **M13 — Shared API and authorization** | Implement versioned REST/JSON/OpenAPI service for source submission, evidence retrieval, operation status and guarded lifecycle requests. Use a common authorization service and a verified caller identity. Optional MCP stays a thin adapter. Do not expose arbitrary Cypher/raw graph writes. | Scope isolation and default-deny integration tests; caller spoofing, wrong audience, expired/revoked token, grant changes, unknown tool args, upload size/SSRF and idempotency/status replay cases; REST/MCP parity if MCP is built; remote use remains disabled until a real identity provider and recipient policy are configured. Provider/framework are selected only after compatibility review. |
| **M14 — TERRA adapter, generation, and grader** | Pass request-local immutable evidence bundle to TERRA; provider executes bounded evidence expansion; TERRA generates answer and grades support/citations/time; deterministic adapter checks citation IDs, scope, versions and allowed time behavior. | Compatibility demonstrator with supplied evidence; TERRA cannot query the judicial collection/Neo4j directly; request interleaving cannot cross-contaminate evidence; stale citations fail; grader false accept/reject and citation faithfulness are measured; timeout/error/insufficient evidence leads to bounded retry/revision/abstention. GraphRAG is not activated unless the approved failure gate and separate approval occur. |
| **M15 — Concurrent-write and conflict guards** | Implement versioned read sets and keyed shared invariant guards. Acquire relevant Neo4j locks in deterministic order before rereading and validating; on stale inputs, discard and re-run resolution/admission; atomically advance guard versions with graph commit. Own serialized relation/event-kind registry governance: check expected version and calibrated evidence/review gate, require human review for high-impact types, append an immutable snapshot plus audit record, and write the M10 outbox intent in one transaction. Audit entries bind the proposer/approver, evidence, validator versions, prior/new registry versions, action, and time. Reject stale proposals; corrections create compensating versions without rewriting history. | Multi-process lost-update and write-skew tests; distinct writes that jointly violate a shared invariant; concurrent promotions from one base version; duplicate/alias collision; stale proposal/revoked authority; failed promotion leaves neither partial snapshot, audit record, nor outbox intent; compensating version preserves history; deadlock and hot-key; crash at commit/response/outbox boundaries. Compare keyed guards with a serial-per-scope fallback; never use weaker record-only checking as production behavior. |
| **M16 — Archive, rollback, deletion, and restore** | Implement reversible logical archive, targeted source-preserving rollback, immediate deletion revocation, dependency-closure purge and acknowledgement, deletion ledger, backup/restore isolation, deletion replay, and index/cache/worker reconciliation. | Archive can be restored without source loss; old versions remain historically queryable when allowed; delete immediately disappears from all read paths; unverified descendants are quarantined rather than over-deleted; partial purge stays inaccessible; restore replays deletion before service; stale worker/cache cannot resurrect deleted records. Run an actual backup/restore drill. |
| **M17 — P-14 observability and complete accounting** | Add correlated request/stage/attempt/run/record/outbox/registry-change events, content-minimal by default. Track provider tokens vs estimates, dated cost calculation, local resources, latency, errors, logical vs transport retries, cache/background costs, registry proposals/promotions/deprecations/recovery, and invoice reconciliation fields. | Synthetic trace confirms each pipeline stage and failure; account for ingestion, update, parser/extraction, admission, indexing, retrieval, TERRA/grader, registry lifecycle, and maintenance; do not emit prompts/source text by default; verify retention/access/deletion rules; compare recorded totals against controlled known calls. |
| **M18 — P-11 evidence cache (test-gated)** | Only after core retrieval and deletion work, cache source/version-linked evidence packages after successful live retrieval. Recheck permission, directory, time/query intent, evidence coverage and dependency generations; TTL is secondary. Keep disabled/shadow until its gates pass. | Valid hit vs stale source/version, changed directory, grant revocation, deletion, restore, partial retrieval, bad cache record and outage; every uncertain check becomes live retrieval; cache never bypasses TERRA generation/grading; quantify quality, stale rate, total cost and latency. |
| **M19 — P-12 background consolidation/experience summaries (test-gated)** | Non-blocking worker proposes source-linked summaries from a bounded range; distinguishes direct content from cross-record inference; candidates pass normal schema, identity, evidence, scope/time, admission, transaction and deletion rules. Keep disabled/shadow until gates pass. | Foreground conversation does not wait; source/version references resolve; unsupported/contradictory summaries held; concurrent update/revocation/deletion cannot resurrect data; failure/retry/back-pressure works; compare summary quality and total maintenance cost against core-only. Test interaction with P-11 only if both are proposed for activation. |
| **M20 — P-15 acceptance and evaluation** | Adjudicate synthetic corpus labels; freeze LongMemEval-S primary, LoCoMo secondary, held-out query-stream set, conditionally cleared MemConflict, systems/baselines, model/judge/context settings, hashes, run manifest and thresholds. Run ablations and component/integrated gates. | Fair matched comparison; quality/evidence/current-history, extraction/identity/relation, token and total lifecycle cost, latency, scalability, safety/integrity, recovery, cache freshness and cross-model consistency. Repeated trials, uncertainty estimates, human adjudication, failure coverage and complete run artifacts. P-18 synthetic corpus is regression-only, not publication evidence. MemoryAgentBench stays deferred until agent extension. |
| **M21 — Research handoff and paper evidence** | Produce a version-linked system description, diagrams, methods, data permissions, baseline/config records, limitations, ablation/evaluation results, and reproducibility instructions. Separate implemented behavior from design claims and separate coursework conference-level output from the longer Q1-journal program. | Independent reader can reproduce a run from commit/config/data manifest; all paper claims map to results; null/mixed outcomes and limitations are reported; no novelty or Q1 guarantee is stated without evidence. |

## 5. Three-day schedule and scope conflict

The approved plan contains 21 implementation modules (M1–M21) plus the completed M0 repository baseline: 22 module entries total. It includes broad parser comparison, source-preserving transactional ingestion, guarded multi-scope API, race-safe writes/deletion/restore, TERRA compatibility, gated maintenance modules, and a research evaluation across approved benchmarks. **The user selected Option A: keep the full approved scope and allow the time required to implement and check it.** The three-day coursework slice is not the selected path. Completing and thoroughly checking all of the approved work in three days is not a credible commitment; this is an engineering feasibility judgment from the listed scope, not a measured project estimate.

The no-quality-reduction rule means there are only two honest ways to proceed:

### Option A — keep the full approved scope (selected)

Implement and check modules M1–M21 in order, with realistic time beyond the three-day window. This supports the full approved architecture, gated features, robust recovery/security checks, and the full P-15 study. No exact duration is promised before the environment/provider choices and test runtime are known. **Selected by the user on 2026-12-02.**

### Option B — three-day coursework vertical slice

Use the three days to deliver a narrow end-to-end demonstration: one local caller and one scope; conversation/text ingestion; source preservation; one validated parser/extractor path selected from the relevant candidates; Fact/Claim and basic Event support; Neo4j record/history/directory; directory-first retrieval with bounded time-aware traversal; one TERRA evidence/generation/grading path; essential scope checks; content-minimal tracing; and a focused regression/evidence test set. P-11 and P-12 stay disabled. Full grant administration, remote OAuth deployment, broad modality winners, production recovery drills, all concurrency adversarial cases, and full LongMemEval-S/LoCoMo research runs would remain uncompleted and must be clearly labeled as such. This is a reduced deliverable, not a claim that the full architecture is complete.

The 3-day slice must still pass its own agreed tests. If its checks do not pass, the slice is not complete. Do not hide omitted modules in wording or describe a partial test run as full P-15 evaluation. The team must decide whether to extend the timeline or approve this explicit narrower coursework slice before implementation begins.

## 6. Per-module completion and reporting gate

Each module uses this same record before and after coding:

### Before coding

- Module ID and approved architecture decisions it implements.
- Plain-language behavior and boundaries.
- Input/output contracts and dependencies.
- Files likely to change and why.
- Success cases, failure cases, interaction checks, and any security/recovery checks.
- External provider/permission/environment dependency and fallback.
- Whether a design choice is routine/reversible or could change the research contribution; discuss the latter first.

### After coding

- Commit hash and pushed branch.
- Files added/changed/moved/removed.
- What the code now does, plainly described.
- Each planned check with exact command and pass/fail/result; tests are run only when the plan/user authorizes them, which this plan does for each module.
- Any failures, skipped checks, limitations, new risks, dependency changes, and deviations.
- Architecture-consistency result and next module's prerequisites.

Only when every required check passes and the user has the report does the next dependent module start. A discovered architecture conflict stops that module; we report the evidence and discuss a correction rather than quietly changing the design.

## 7. Current implementation module

**M1 — Runtime and local setup, M2 — Core contracts and caller context, M3 — Versioned schemas plus relation/event-kind registry validation, M4 — Neo4j layout and migrations, and M5 — Durable source intake are complete.** Current module: **M6 — Input-family parser routing**. M5 does not implement parsing, extraction, retrieval, or graph materialization.

## 8. Decisions that must be made before dependent code

These choices were left open by the approved architecture and must not be silently filled in:

1. The M1 Python, FastAPI, Pydantic, Uvicorn, Neo4j and driver versions are selected and locked. Revisit them only for a demonstrated compatibility/security issue.
2. Identity provider and whether local development needs a clearly isolated test identity adapter before remote OAuth is configured.
3. LLM/extraction provider, parser candidates to compare per family, embedding provider/model, and TERRA model/provider.
4. Optional MCP adapter implementation timing relative to the REST core.
5. Access to evaluation benchmarks and permission/label review for conditional datasets.

Any recommendation for these choices will include the simplest compatible option, alternatives, impact on research claims, and verification plan. Choices that would alter approved architecture or create a new research contribution return to the user before coding.

## 9. Reference decisions by module

- Architecture, record model, temporal semantics and graph directory: [`06_main_architecture.md`](06_main_architecture.md), [`09_heterogeneous_memory_record_design.md`](09_heterogeneous_memory_record_design.md), P-02/P-03 in [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md).
- Input routing/extraction/record admission: [`10_parser_input_inventory.md`](10_parser_input_inventory.md), [`12_parser_extractor_candidate_review.md`](12_parser_extractor_candidate_review.md), [`22_extraction_schema_interface_proposal.md`](22_extraction_schema_interface_proposal.md), [`30_p06_4_write_admission_proposal.md`](30_p06_4_write_admission_proposal.md).
- Neo4j, migration, transactions, backup, indexes and scale: [`23_neo4j_prototype_deployment_proposal.md`](23_neo4j_prototype_deployment_proposal.md), [`24_p04_remaining_decisions_proposal.md`](24_p04_remaining_decisions_proposal.md), [`25_neo4j_graph_storage_layout_proposal.md`](25_neo4j_graph_storage_layout_proposal.md), [`26_p04c_schema_migrations_proposal.md`](26_p04c_schema_migrations_proposal.md), [`27_p04d_ingestion_transactions_proposal.md`](27_p04d_ingestion_transactions_proposal.md).
- Retrieval/ranking/lifecycle/cache/background: [`31_p07_retrieval_traversal_proposal.md`](31_p07_retrieval_traversal_proposal.md), [`32_p08_usefulness_scoring_proposal.md`](32_p08_usefulness_scoring_proposal.md), [`33_p09_archive_rollback_deletion_proposal.md`](33_p09_archive_rollback_deletion_proposal.md), [`28_p11_cache_contract_proposal.md`](28_p11_cache_contract_proposal.md), [`29_p12_background_consolidation_proposal.md`](29_p12_background_consolidation_proposal.md).
- Identity/API/grants/concurrency/TERRA/measurement: [`34_p10_1_caller_identity_scope_proposal.md`](34_p10_1_caller_identity_scope_proposal.md), [`35_p10_2_shared_memory_api_contract_proposal.md`](35_p10_2_shared_memory_api_contract_proposal.md), [`36_p10_3_scope_grant_administration_proposal.md`](36_p10_3_scope_grant_administration_proposal.md), [`37_p10_4_concurrent_write_conflict_policy_proposal.md`](37_p10_4_concurrent_write_conflict_policy_proposal.md), [`38_p13_terra_compatibility_proposal.md`](38_p13_terra_compatibility_proposal.md), [`39_p14_observability_accounting_proposal.md`](39_p14_observability_accounting_proposal.md), [`40_p15_prototype_acceptance_evaluation_proposal.md`](40_p15_prototype_acceptance_evaluation_proposal.md), [`41_p15_benchmark_selection_review.md`](41_p15_benchmark_selection_review.md).
- Agent extension after this prototype: [`19_post_prototype_agent_extension_plan.md`](19_post_prototype_agent_extension_plan.md).

---

**Execution status:** Full-scope implementation is underway. M1 through M5 are complete; M6 is next.
