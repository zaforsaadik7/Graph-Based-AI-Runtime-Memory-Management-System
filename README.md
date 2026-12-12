# Graph-Based AI Runtime Memory Management System

This repository is the canonical, version-controlled project record for the current graph-based AI memory research. It contains the approved architecture and its detailed design decisions, the prototype implementation reference, the user's implementation rules, the synthetic regression corpus, and the current architecture diagram source.

## Current status

- The design and six-phase cross-plan audit are complete.
- M1–M9 passed closeout within the approved Windows prototype scope. M8 provides scoped candidate search, offline identity decisions, and read-only correction previews. M9 provides read-only evidence-gated write admission across Step 1 (evidence, authorship, permission, lifecycle, and dependency checks), Step 2 (bounded semantic snapshot, lineage grouping, `LINK_EVIDENCE`, historical/disputed preservation, chain-tip `UPDATES`/`EXTENDS`, and trusted `PriorRecordAuthorship`), and Step 3 (provisional deterministic shadow-only value rubric with P-14/P-10.1/P-09 scope-pseudonymized shadow telemetry and mandatory idle-expiry sweeping). Enforced rubric mode and LLM utility calls remain deferred pending P-15 calibration; M6 parser routes remain provisional, and live extraction evaluation remains research work. [M9 closeout](docs/implementation/modules/M9-windows-closeout.md) · [M9 implementation report](docs/implementation/modules/M9-evidence-gated-write-admission.md) · [M8 closeout](docs/implementation/modules/M8-windows-closeout.md) · [M7 closeout](docs/implementation/modules/M7-windows-offline-closeout.md)
- The current design is conversation-driven and domain-general. No judicial dataset is required at runtime.
- The old pilot experiments did not test graph traversal and are not evidence that this architecture works.
- CrackGraph belongs to a dropped earlier design and is excluded from the current project.
- Optional cache/background modules remain test-gated. Action-taking-agent memory is a required post-prototype extension.

## Read these first

1. [`06_main_architecture.md`](06_main_architecture.md) — current architecture and complete flow diagrams.
2. [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md) — approved decisions, open implementation choices, and status boundaries.
3. [`46_prototype_implementation_reference.md`](46_prototype_implementation_reference.md) — consolidated implementation handoff, approved architecture constraints, audit corrections, and module dependencies.
4. [`47_prototype_implementation_working_rules.md`](47_prototype_implementation_working_rules.md) — rules governing the plan, implementation, checks, reporting, repository hygiene, and future user-added rules.
5. [`48_prototype_implementation_plan.md`](48_prototype_implementation_plan.md) — active full-scope module-by-module implementation plan and checks.
6. [`42_cross_plan_audit_register.md`](42_cross_plan_audit_register.md) and [`45_phase6_consistency_review.md`](45_phase6_consistency_review.md) — audit scope and closure.

The active module contracts and completion reports are kept under `docs/implementation/modules/`. The [M6 report](docs/implementation/modules/M6-input-family-parser-routing.md) is the current record for parser scope and verification.

The M4 completeness audit and completed remediation record are available at [`docs/implementation/audits/M4-completeness-audit.md`](docs/implementation/audits/M4-completeness-audit.md).

The numbered `08`–`41` documents contain the detailed scenario, data, storage, API, retrieval, lifecycle, security, TERRA, observability, and evaluation decisions. The `data/prototype_corpus/` directory contains the approved synthetic regression fixtures; its gold labels still require adjudication before scoring.

`43_audit_file_manifest.csv` is the frozen file/hash record from the completed planning audit, not a live inventory of this Git repository. Repository setup intentionally excludes selected historical/local artifacts and adds the implementation handoff; do not interpret those expected differences as a failed current-project integrity check.

## Repository layout

- Numbered Markdown documents in the root: architecture, decision ledger, detailed proposals, and audit history.
- `data/prototype_corpus/`: synthetic parser/retrieval/regression corpus and generator.
- `output/pdf/main_architecture_diagrams.tex` and `.pdf`: current architecture diagram source and reader-facing export.
- `output/pdf/`: only the current architecture diagram build files are tracked; superseded proposal PDFs and generated build clutter are ignored.
- `prototype/` contains the active, modular implementation. M1 provides the locked Python environment and local Neo4j setup; M2 defines trusted caller/scope contracts and source/record envelopes. Later modules add the memory behavior in the order described by the implementation plan.

## Historical-data boundary

The current workstation still contains local historical material under `pilot/`, `archive_excluded/`, and `memory_forgetting_architectures/`. These paths are excluded from Git and must not be treated as current architecture, prototype code, benchmark results, or evidence. Pilot outputs and benchmark data with unreviewed redistribution terms are not published in this repository. If historical material is later needed for a specific audit, place it in an explicitly labeled archive and link it from the relevant record.

## Change discipline

- Make small commits that correspond to a reviewed module or approved document correction.
- Before each commit, inspect the staged file list and diff; before each push, confirm the target branch and remote.
- Do not commit credentials, local Neo4j files, private data, unreviewed benchmark data, caches, bytecode, temporary files, or superseded outputs.
- Keep one clear current version of each governing document. Update links and status labels when approved decisions change; preserve history in Git rather than maintaining competing current copies.
- Every implementation module must have its agreed checks and a plain-English report before the next dependent module begins.

