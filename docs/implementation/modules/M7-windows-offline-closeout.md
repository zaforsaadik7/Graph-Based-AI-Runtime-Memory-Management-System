# M7 Windows closeout for offline extraction

**Status.** M7 passed the Windows and live local Neo4j closeout for original-source verification, scripted candidate validation, and bounded offline recovery. Hosted provider selection and live extraction measurements remain open.

## Test results and database evidence

- The internal full Windows run collected **2,052 tests** and finished with **2,051 passed, one strict expected failure, zero skips, and zero unexpected failures** in 45 minutes and 40 seconds. The expected failure was the pinned Whisper Base Bangla script-admission test. Its test identity, reason, and exception-specific strict marker matched the M6 baseline. The duplicate-name ZIP fixture emitted its expected warning.
- The full run included **191 M7 cases**. The live handoff test used an actual persisted M5 receipt, the isolated Windows M6 parser, and M7's scripted adapter. It rejected an unauthorized caller, located the proposed `USES` claim in the original bytes, read those bytes back from M5, and found no changes to graph counts or the receipt's `RECEIVED` state. [Live handoff test](../../../prototype/tests/integration/test_m7_live_neo4j_handoff.py)
- The configured Neo4j Community 5.26.34 service and both the default and explicit database sessions resolved to the same local `neo4j` database. The transaction smoke test wrote and read a disposable marker, then rolled it back. The before and after inventories matched at **15 constraints, 29 indexes, 42 nodes, 6 relationships, and 6 applied migration records**. Property fingerprints, migration records, and index details matched. The shutdown checkpoint completed, Neo4j logged `Stopped.`, and both listeners closed.
- Whole-repository Ruff lint, the dependency lock check, and Git whitespace checks passed. Formatting passes for every changed Python file. The repository-wide format check still lists the same 23 pre-existing files recorded in the M6 closeout.

The full rerun followed fixes to the historical parser regression setup and test fixture cleanup. The original exploratory inputs and their recorded results were preserved.

## Consistency with the approved design

- **P-05.1**. The M5 read and M6 parser result anchor M7 evidence to the authorized source, digest, scope, and parser run. Exact byte ranges are verified for the supported UTF-8 source formats. Candidate-level checks keep schema validity, citation integrity, and semantic support distinct. Formats without verified mappings remain explicitly pending or source-only. [Source verification](M7-source-evidence-verification.md) · [Offline validation](M7-offline-extraction-validation.md)
- **P-05.2**. All five approved schemas were exercised through local validation. Relation and event-kind registries retain independent versions and enforce the existing approval boundary. Unknown or stale labels cannot pass as active relations. Transfer eligibility was demonstrated with a test-only predicate and remains pending under the prototype's default registry when the supporting claim predicate is missing. [Registry and validation rules](../../../22_extraction_schema_interface_proposal.md#6-schema-evolution-and-relation-proposals)
- **P-05.3**. The offline controller classifies failures, reserves each dispatch against shared limits, and preserves partial work and uncertain usage. Recovery retains its original deadline and budget within the process. The tests cover replay, cancellation, source coverage, and late responses. Model calls and production billing remain separate validation work. [Offline recovery](M7-offline-provider-recovery.md)
- **Handoffs**. M7 returns evidence-linked candidates. M8 resolves identity, M9 decides what to keep, and M10 owns durable restart, write fencing, and graph materialization. This checkout provides no public extraction endpoint. [Module responsibilities](../../../48_prototype_implementation_plan.md#4-module-plan)

## Public verification scope

The public checkout includes the M7 implementation and engineering tests using controlled inputs. The aggregate results above describe the internal research snapshot. Its frozen M6 data and replay tests remain in the research workspace.
