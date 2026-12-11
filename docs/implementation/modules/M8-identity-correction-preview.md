# M8 Step 3 — Read-only identity correction preview

The planner prepares an evidence-backed split or targeted compensation inside one topic graph. It returns a preview ready for review, a hold with a reason, a stale result, or a request-key conflict. The preview contains proposed changes and the versions needed to verify them. The original source, graph records, and factual history stay intact during planning.

## How the preview works

1. **Check permission and scope.** Require both current record-read access and permission for the correction operation. Checking a proposed compensation uses rollback permission. Both permissions are checked again around the catalog and evidence reads. A denied or changed grant produces no preview.
2. **Inventory the affected references.** The offline catalog contract supplies the graph generation, restore and lifecycle versions, the original entity and destination versions or expected identifier availability, source versions, and exact references such as a role occurrence, alias, or identifier. It also accounts for semantic projections, the graph directory, lexical and vector indexes, caches, and summaries. A configured disabled view has a versioned entry. Missing coverage, incomplete enumeration, and a scan cap hold the whole correction.
3. **Check the evidence for each assignment.** The trusted review ledger binds the reviewer, correction intent, inventory snapshot, and per-reference judgment. For a move or a reviewed keep, the planner requires both the original source location for that role and evidence for the judgment. M5 readback verifies the approved original and passage hashes and byte bounds. A known active role with insufficient evidence can remain unresolved. An identity, role, or source marked archived, deleted, deletion-pending, or suppressed cannot be reassigned using this preview.
4. **Describe the proposed change.** Each reference keeps its previous assignment, original evidence, version and factual time. The preview lists separate keep, move and unresolved decisions, plus versioned work for affected views. A newly proposed destination has a stable preview ID. The database entity would be created only after later commit checks. A preview with disputed roles identifies the need to withhold those assignments from current use alongside the eventual correction.
5. **Bind the preview to the state used to prepare it.** The approval fingerprint covers the exact intent, approved review, versions, proposed changes, and planned view work. Repeating the same request against the same evidence and state produces the same preview. Reusing a supplied previous key with a different request yields a conflict. The planner rereads the impact inventory before release, so observed source, role, alias, index or restore changes make the plan stale.

In the split test, two roles in the same event initially point to one combined entity. The reviewed source shows which role stays and which moves to the other person. A third, ambiguous occurrence stays unresolved. The review separately identifies which alias and identifier should move. The original bytes and event time are verified afterward. The live fixture also checks that the preview preserves the existing `UPDATES` and `EXTENDS` links.

Compensation uses the recorded earlier correction and checks the current entity and version of each role it would reverse. Later independent assignments stay outside the change. Overlapping changes and incomplete evidence hold the compensation for review.

## Verification and boundaries

The final focused Windows run passed **407 tests, including 30 Step 3 cases, with zero failures, errors, or skips**. Ruff lint and formatting passed. The live database data and schema fingerprints matched before and after, and Neo4j shut down cleanly.

Independent static review and the final tests covered separate read and correction grants, scope and history preservation, and the compensation boundary.

The live M4 Neo4j adapter reads the authorized graph's generation. It returns an explicit hold because the current store cannot supply a complete versioned impact inventory. Complete manifests and successful split previews are exercised with trusted fixtures connected to the real M5 source readback. The live tests cover safe holding on missing coverage, scope denial, unchanged historical links, and detection of a generation change.

The preview is an input to M10. M10 will recheck the approved versions and absence conditions under transaction guards, then commit new assignments and refresh work atomically. Durable idempotency, outbox recovery, and protecting reads while views refresh remain integration work. The [M8 closeout](M8-windows-closeout.md) records the full Windows and live Neo4j verification.

Design references are [P-06.3 identity correction](../../../07_prototype_readiness_decision_log.md), [P-04d identity correction handoff](../../../27_p04d_ingestion_transactions_proposal.md), [P-09 targeted compensation](../../../33_p09_archive_rollback_deletion_proposal.md), and [P-10.4 transaction guards](../../../37_p10_4_concurrent_write_conflict_policy_proposal.md).
