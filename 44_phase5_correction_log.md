# Phase 5 Correction Log

This log records user-approved corrections applied during Phase 5. It supplements `43_phase5_correction_batch_plan.md`; it does not replace the approved decision ledger or alter architecture decisions. Historical decision records remain unchanged.

## Batch 7A — reference diagrams D45–D51

**Status:** Applied.

- D45: Added an explicit arrowhead path to the synthetic topology SVG so the raster renderer preserves direction; regenerated PNG derivatives and refreshed the IMG-01 payload hashes in `data/prototype_corpus/manifest.json`.
- D46: Clarified that the diagram is the paper-level Graphiti graph-memory core within the Zep context-service context, not the full Zep service.
- D47: Identified the ACL 2026 paper snapshot; added the behavioral-profile input and opinion-update path; moved consolidation and routed its related connectors and labels to improve separation.
- D48: Separated MemVault, MemGovernance, and MemStore; added MemLoader/MemDumper; showed scheduler inputs for access frequency, context relevance, and lineage; rerouted lifecycle and scheduler paths.
- D49: Distinguished agent and conversation selector budgets/windows, training-label alternatives, paper citation, and repository.
- D50: Added trace-based region-rate calibration and separated decayed priority, attention importance, and clock refresh; corrected the repository description to the experimental evaluation harness.
- D51: Renamed decoder signal as query states for the next compression interval; added offline training and separated it from online fast-state updates; corrected ICML/PMLR provenance and IndexMem++ scope.
- Updated the diagram generator and regenerated its SVG outputs. Updated affected SVG hashes in `43_audit_file_manifest.csv`.

**Verification:** Confirmed IMG-01's PNG visibly contains the FastAPI-to-PostgreSQL arrow. Rendered and visually reviewed the revised reference diagrams in Edge. No project-architecture component or research result was changed.

## Batch 7B — restore-counterfactual evaluation diagram D52

**Status:** Applied.

- Added the clean-gold oracleability gate; only questions the same reader can answer with complete gold evidence enter the error bins.
- Split the realistic top-k run from the forced-gold control and documented that the forced-gold recoverable bin is zero by construction.
- Corrected the tested policy names and added the no-evict reference and information-density destructive control; identified the tested policies as baselines.
- Labeled answer correctness, memory-token budget, retained evidence, and failure-bin rates; separated operational cost measurement.
- Added the source-to-claim/node provenance requirement for adapting the diagnostic to graph memory and kept oracle evidence evaluator-only.
- Corrected the Chen Shen/COLM workshop citation and stated that the repository currently has code under organizational review.
- Rerouted the baseline, restore, and evidence-retention paths and reduced overlapping edge labels.

**Verification:** Rendered and visually inspected the revised SVG in Edge. The diagram remains an evaluation-method reference and is not part of the proposed memory architecture.

## Batch 7C — proposal source and PDF D53–D54

**Status:** Applied.

- Replaced stale dataset-dependent scope with the approved conversation-driven runtime; public datasets are evaluation workloads only, and no judicial corpus is required.
- Restored the accepted logical graph unit (one durable topic/work area in an authorized scope) and directory-first routing before node search.
- Corrected the TERRA boundary: the memory provider performs authorization, graph routing/search, temporal selection, traversal, and evidence packaging; TERRA may request bounded expansion, then generates and grades provider-supplied evidence. GraphRAG is identified only as a last-resort if the TERRA adapter is shown infeasible.
- Added P-06.4 write-admission outcomes; P-09 archive/restore/rollback and deletion propagation; P-08 usefulness ranking; separate P-11 evidence cache and P-12 source-linked background summaries with independent test gates; P-10 scope/concurrency/exposure-permit controls; P-14 content-minimal accounting; and the required post-prototype agent-memory boundary.
- Updated evaluation to the approved benchmark roles: LongMemEval-S primary, LoCoMo secondary, conditional MemConflict, held-out query-stream supplement, P-18 regression/fault injection only, and MemoryAgentBench after the agent extension. Added the approved targeted-score hierarchy and key statistical/cost controls.
- Added A-MEM, AMV-L, MEMOIR, and MemGPT/Letta to comparison and references; corrected the prior author metadata and labeled cited mechanisms as inspiration/comparators rather than evidence of benefit.
- Added reproducible Tectonic build instructions. Tectonic 0.17.0+20260731 was available in the bundled runtime; no external installation was needed.
- Updated the audit manifest hashes and byte counts for the proposal TeX and PDF.

**Verification:** Rebuilt the six-page A4 PDF from the TeX source. A clean build in a separate directory produced the same PDF byte-for-byte and identical extracted text on all six pages. Visually inspected rendered pages 1–6, including the full zig-zag flow: corrected an initial note/box overlap and confirmed the final figure has no overlap or clipping. The clean TeX log had no unresolved citations, missing glyphs, or layout warnings; Tectonic printed a Fontconfig initialization warning that did not affect the output. The PDF does not claim implementation results, benchmark performance, or established novelty.

## Batch 7D — current architecture export and historical snapshots D55–D56

**Status:** Applied.

- Preserved `output/pdf/main_architecture_a3_review.pdf` (D55) and `output/pdf/main_architecture_debug.pdf` (D56) byte-identical; both remain historical snapshots, with D56 still the debug artifact.
- Established `output/pdf/main_architecture_diagrams.pdf`, built from the reviewed diagram source aligned to canonical `06_main_architecture.md`, as the current reader-facing four-flow architecture handout. It carries forward approved scope, graph-directory-first retrieval, provider-owned retrieval/TERRA boundary, P-10 authorization/exposure checks, P-09 lifecycle and deletion safeguards, benchmark roles, agent-memory deferral, and named source attribution.

**Verification:** Confirmed D55/D56 hashes remain unchanged. The current handout is five A3 landscape pages. All five rendered pages were visually inspected; no clipping or overlapping boxes were observed.

## Batch 7E — diagram source and reproducible build record D57–D58

**Status:** Applied.

- Updated `output/pdf/main_architecture_diagrams.tex` to match the accepted full architecture flows and the canonical architecture decisions, including the source key identifying related papers and systems.
- Added `output/pdf/main_architecture_diagrams_BUILD.md` with the compiler, build command, page format, and verification details.
- Updated manifest entries for the current diagram source, PDF, and build record. D55/D56 historical PDFs remain unchanged.

**Verification:** Tectonic 0.17.0+20260731 built the five-page A3 landscape PDF successfully. The clean separate-directory build had the same page count and identical extracted text on all pages; PDF byte hashes differ between runs due to generated PDF metadata. Rendered every deliverable page and visually inspected them. Tectonic reported a Fontconfig initialization warning and two underfull-box layout warnings; there were no missing glyphs, clipped content, or overlapping boxes. These warnings are recorded rather than described as a warning-free build.

## Batch 7F — architecture PDF status and duplicate labeling D59–D61

**Status:** Applied.

- Added `output/pdf/README.md` to distinguish the current proposal and architecture diagram handouts from historical architecture snapshots.
- Identified D59's misleading “final” filename status and D60/D61's duplicate relationship. Preserved all historical PDFs unchanged because their source TeX is absent and the audit record must remain traceable.
- Added the index to the audit manifest. No architecture decision or PDF content changed.

**Verification:** Confirmed D60 and D61 remain byte-identical by their matching SHA-256 hashes. Confirmed historical PDFs remain unchanged and the index names the current reader-facing outputs and their source/build records.

## Batch 8A — corpus generator, status, and coverage records D40–D41

**Status:** Applied.

- Updated the corpus README and generator so regeneration preserves the approved-for-now corpus status. The README now warns that regeneration rewrites source fixtures, the manifest, and draft gold annotations; it also requires deliberate manifest review afterward.
- Made PyMuPDF and openpyxl explicit required dependencies. The generator now fails before publishing a complete-looking manifest if any declared payload is missing or empty; silent omission of spreadsheet, PDF, raster, or other payloads can no longer be reported as a complete 40-case build.
- Hardened the audio builder to require distinct installed female/male voices for the multi-speaker fixture, record the selected voice identities, and fail with the available voice list when it cannot create that fixture. The currently stored WAV remains unchanged and is marked unverified for voice distinctness until rebuilt.
- Expanded the draft DOC-03 OCR annotation to include the visible expected text and approximate page-point regions, while retaining human adjudication as a prerequisite for scoring. Clarified the current AUD-02 uncertainty in the annotations and corpus manifest.
- Corrected the coverage crosswalk: P-07's retrieval method is approved; only numeric budgets and calibration remain to be set under that method.

**Verification:** Read the edited source and metadata; confirmed the DOC-03 and AUD-02 records reflect the safeguards. No generator, parser, or tests were run, so generated media and other fixture payloads were not rewritten. PyMuPDF/openpyxl version pinning remains for reproducibility setup. The current corpus stays synthetic, pending gold-label review, and non-evaluative until prototype runs.

## Batch 8B — historical pilot and remaining fixture status D42–D44, D62–D64

**Status:** Applied.

- Kept the three legacy pilot result documents and their numbers unchanged, and added `pilot/README.md` to clearly separate them from the accepted graph-memory architecture and approved P-15 evaluation. The note identifies Pilot 1/1b as extracted-fact experiments without graph traversal, and the LoCoMo cost ratios as simulations rather than measured architecture savings.
- Added a short scope banner to `pilot_locomo_results.md`, the only report that lacked a clear opening historical/non-graph warning. It does not alter reported results.
- Confirmed D42 and D44 remain appropriate synthetic fixtures for their narrow searchable-PDF and malformed-PDF roles. D43 now has draft expected OCR text and approximate page-point regions; it remains a clean OCR baseline, not degraded-scan robustness evidence. Gold review remains pending.
- Recorded unresolved pilot provenance limitations (Pilot 1 fact/embedding count; Pilot 1b arm/configuration and baseline differences) for any future reuse, without attempting to reconstruct old runs or alter their findings.

**Verification:** Inspected the report openings, corpus labels, and fixture inventory. No old pilot code/results were rerun; no parser or benchmark tests were run. Added the pilot index and updated hashes in the audit manifest.

**Final manifest reconciliation:** Refreshed 18 stale size/SHA-256 rows for already-approved current artifacts (the canonical architecture, accepted specification/proposal files, and the corrected D45 SVG). All manifest paths exist; zero entries are missing. Original audit baselines remain in `42_cross_plan_audit_register.md`, so historical comparisons are preserved.
