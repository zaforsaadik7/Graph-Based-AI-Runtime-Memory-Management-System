# Phase 5 Correction Batch Plan

**Purpose:** Apply the user-reviewed corrections recorded in `42_cross_plan_audit_register.md` without reopening accepted architecture decisions or maintaining competing versions.

**Status:** Phase 5 complete. The user confirms all approved correction batches were completed before Phase 6 began. Batches 7A–8B and final manifest reconciliation are recorded in `44_phase5_correction_log.md`. Historical PDFs and pilot reports remain preserved and clearly indexed; no architecture decision or prior experimental result was altered.

## Working rules

1. Work from the controlling decision log and approved proposals. The audit register identifies what is stale or missing; it does not override an approved decision.
2. Consolidate repeated findings into one canonical correction. Update dependent copies only after the canonical source is reviewed.
3. Before each batch, show the exact affected files, finding IDs, intended wording/diagram change, and checks. Apply only that batch after the user approves it.
4. Preserve dated decision history. Correct current summaries and status labels without rewriting past approvals or rejected alternatives.
5. Keep design corrections separate from implementation, runtime tests, and claims of measured performance.
6. After each batch, compare the changed files against their controlling proposals and record what changed, what remains open, and what was not changed.

## Proposed batches

| Batch | Scope and main findings | Intended result |
|---|---|---|
| **1. Query authorization and observability** | FR-01–FR-02; CDA-10-F1/F2; relevant D55/D57/D59/D60 repeats | Show authenticated caller/effective scope before directory search; show authorized processor handoff and revalidation; add the cross-cutting, content-minimal P-14 trace/accounting lane. |
| **2. Temporal state and deletion/recovery** | FR-03–FR-05; CDA-07-F1; D55-F6 and repeats | Separate truth/version status from lifecycle/access status; decide and label the recorded-as-of query boundary; make revocation, dependency cleanup, deletion ledger, restore replay, and optional future-write suppression distinct and ordered. |
| **3. Source intake and parser routing** | FR-37; D05-F1; CDA-05; connected P-03/P-16/P-17/P-18 findings | Show the common source envelope, family detection and selected adapter, preserved source provenance, and GenericRecord/source-only fallback for unsupported or failed inputs. Retain parser comparison/ensemble gates; do not imply universal input understanding. |
| **4. Retrieval ownership and approved architecture status** | FR-18–FR-19, FR-22–FR-27, FR-38, FR-40 and repeated D55/D57/D59/D60/CDA findings | Synchronize the canonical architecture and decision/status summaries: graph-directory order and accepted graph unit, memory-provider versus TERRA responsibilities, GraphRAG last-resort condition, approved benchmarks, agent-memory deferral, test gates, and usefulness/archive separation. |
| **5. Write admission, background summaries, and evidence cache** | FR-06; CDA-09-F1; D53-F3/F4 and related repeats | Separate P-12 source-linked summary production from P-11 query evidence-cache construction; route both writes through approved validation/admission; preserve cache freshness, live fallback, deletion propagation, and independent test gates. |
| **6. Proposal, decision-log, and milestone status cleanup** | D06–D39 and other planning-document findings, including P-04 through P-15 status drift | Correct stale “open/pending/proposed” headers and dependencies where approvals already exist; retain genuinely unresolved thresholds, configurations, implementation evidence, and runtime tests as open. Update controlling files before derivative summaries. |
| **7. Diagrams, source maps, and literature artifacts** | D45–D61 and other diagram/reference findings; FR-19 and related source-attribution entries | Correct diagram routing/labels, source-vs-paper scope, citations and bibliography metadata, benchmark/scope notes, and readability. Keep historical snapshots labeled/archived; regenerate PDFs only from reviewed sources. |
| **8. Corpus, pilot records, and generated artifacts** | D40–D44, D62–D64 and any remaining fixture findings | Fix generator/status mismatches and fixture provenance/labels where approved; preserve old pilot reports as historical non-graph evidence; do not modify or reinterpret old results unless separately authorized. Rebuild generated outputs only after source corrections and verify manifests. |

## Batch count and sequencing

There are **8 proposed batches**. Several audit findings repeat across multiple files; those are handled once in the controlling source and then propagated, rather than counted as separate fixes. Batches 1–5 establish the architecture's consistent semantic flow before the broader status and presentation cleanup in batches 6–8.

The batch boundaries are a working execution plan, not new architecture decisions. If preparing a batch reveals that a proposed edit would change an accepted decision, that change is excluded and returned for separate discussion. If two batches share a source dependency, the dependency is handled first and the later batch verifies the propagated wording rather than making another independent edit.

## Verification and handoff to Phase 6

After all eight batches are reviewed and applied, Phase 6 will compare the canonical architecture, decision log, approved proposals, implementation-readiness plans, diagrams, TeX/PDF exports, corpus documentation, and historical-artifact boundaries. It will verify that all accepted components remain represented, no rejected/obsolete design has re-entered the active plan, approvals and open calibration work are distinguished, and all unresolved items have an explicit owner or future gate. No prototype implementation starts until Phase 6 is complete and the user confirms the resulting plan is ready.





