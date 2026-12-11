# M8 Windows closeout for entity resolution

**Status.** M8 passed the approved Windows and live local Neo4j closeout. The tested scope covers scoped candidate search, offline identity decisions and read-only split and compensation previews.

## Full Windows and Neo4j verification

- The internal full Windows suite collected **2,181 tests** and finished with **2,180 passed, one strict expected failure, zero skips, and zero unexpected failures** in 54 minutes and 14 seconds. The expected failure was the same pinned Whisper Base Bangla script-admission case as M7. The ZIP duplicate-name fixture emitted its expected warning. Collection preserved all 2,052 M7-baseline cases and added only the 129 M8 cases. [M7 comparison baseline](M7-windows-offline-closeout.md)
- All 129 M8 cases passed, including 28 candidate-search tests, 71 offline identity tests, and 30 correction-preview tests. The live M7 intake/extraction handoff and both live M8 checks ran. They verified scoped search, the hold for missing identity or correction metadata, preserved source bytes and history links, and rejection of stale graph generations. [Candidate and decision handoff test](../../../prototype/tests/integration/test_m8_candidate_search.py) · [Correction test](../../../prototype/tests/integration/test_m8_correction_preview.py)
- Neo4j Community 5.26.34 passed connection, transaction, rollback and cleanup checks on the configured local database. Its before and after fingerprints matched, covering 42 nodes, 6 relationships, 6 migration records, 15 constraints and 29 indexes, including data properties and schema details. The owned server logged a clean stop and both listeners closed.
- The dependency lock, Ruff lint, formatting for changed Python files, and Git whitespace checks passed. The repository-wide format check reported the same 23 existing files as M7. The executable checkout matched its pre-test hash inventory.

## Consistency with the approved design

- **P-06.1 candidate search.** The service starts with a server-selected graph and verified M7 mentions. It ranks separate identity signals, checks scope, and exposes capped, stale or incomplete searches. The live Windows test uses actual source bytes and Neo4j. [Step 1 report](M8-scoped-candidate-search.md)
- **P-06.2 identity decisions.** The offline resolver distinguishes match, propose-new and unresolved. Its checks cover scoped catalog coverage, independent source evidence, identifier and alias rules, and a versioned, narrowly authorized scripted comparator. The current live catalog provides safe holds where richer identity metadata is required. [Step 2 report](M8-offline-identity-decisions.md)
- **P-06.3 corrections.** The preview binds exact source roles and evidence to a complete fixture impact inventory and current graph versions. It preserves factual history, identifies projections and dependent views that would need refreshing, and holds incomplete, stale or unsafe changes. The live M4 catalog returns a hold where it cannot establish full impact. [Step 3 report](M8-identity-correction-preview.md)
- **Module handoffs.** M7 provides evidence-linked extraction. M9 owns write admission. M10 owns guarded graph commits, durable idempotency and outbox processing. P-09 lifecycle execution and P-10.4 write guards remain separately governed. [Decision log](../../../07_prototype_readiness_decision_log.md) · [Correction transaction handoff](../../../27_p04d_ingestion_transactions_proposal.md#integration-supplement-p-063-identity-corrections)

## Public verification scope

The public checkout includes the M8 implementation and engineering tests for all three M8 steps. The full-suite totals above describe the internal research snapshot. Frozen M6 inputs, private replay tests, and raw run evidence remain in the research workspace.
