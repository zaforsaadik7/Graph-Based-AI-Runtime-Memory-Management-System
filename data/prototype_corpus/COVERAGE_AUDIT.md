# Corpus Coverage Audit Against the Approved Design

**Purpose:** Show what the current synthetic input corpus directly exercises, what is represented only as a system-level scenario, and what still requires a live prototype integration test. This prevents the parser corpus from being mistaken for proof that the whole architecture has been tested.

## Audit result

The first 26-case draft was too narrow as a complete prototype fixture. It primarily represented modality parsing and a small project timeline. The expanded corpus now has **40 source cases** across conversation turns and supported file/media types, plus separate graph-directory, retrieval-topology, query, and module scenario fixtures. This adds the main missing content cases: backdated correction, explicit `UPDATES` and `EXTENDS`, attributed and unconfirmed claims, negation, relative time, approximate duration, low-value conversation, duplicate restatement, new-analyst ambiguity, and a proposed relation type.

This is still an integration-test design corpus. It does not execute or validate the architecture by itself. Every expected label remains synthetic and requires review before scoring.

## Coverage crosswalk

| Approved area | Fixture coverage | Remaining boundary |
|---|---|---|
| Heterogeneous intake and source preservation | `manifest.json`; conversation, JSON/YAML/XML, CSV/XLSX, Markdown, PDF/scanned PDF, DOCX/PPTX, PNG/SVG, WAV, AVI, code, ZIP, HTML/API error, unknown/corrupt inputs | Human review must verify that each generated file matches its expected parse annotation; no parser has been selected or benchmarked. |
| Entity identity, aliases, similar names, partial identification | `TXT-08`, `TXT-12`–`TXT-16`; XLSX and directory cards; `entity_resolution_scenarios.json` | Runtime entity merge/split and uncertain pronoun handling still need implementation-level traces. |
| Semantic extraction and write admission | Plans vs completed events, negation, attribution, approximate/unauthorized retention policy, small talk, malformed structured input, unsupported payload; `MOD-SCHEMA-01` | Malformed LLM output, partial evidence, low-value admission thresholds, and retry idempotency require prototype fault-injection tests. |
| Valid time, recorded time, `UPDATES`, `EXTENDS`, history | Framework/database timeline, Mar 10 backdated ownership correction, relative date, staging vs production, region extension; `time_semantic_scenarios.json` | Interval overlap and equal-authority source conflicts are specified as fixtures but still need gold review and runtime behavior. |
| Graph directory and scope-first routing | `graph_directory_fixture.json`; multiple similar topic graphs and a private scope; archived fact versions remain inside the Fieldnote Engineering graph, consistent with the accepted one-graph-per-topic partition | Need instrumented runtime traces to prove directory lookup occurs before node search and scope filtering cannot be bypassed. |
| Node anchors, traversal, hubs, cycles, stopping | `retrieval_topology_fixture.json` includes a hub, cycle, distractor graph, and expected paths | P-07's retrieval method is approved. Numerical hop/frontier/time/token budgets and their calibration remain to be set during implementation/evaluation under the approved method; corpus fixtures cannot select them without measurement. |
| Ranking, rare-fact protection, context preparation | `ranking_fixture.json`; query set includes stable ID and historical evidence; topology includes a high-degree hub | Context/token comparison needs prototype instrumentation before ranking or efficiency claims. |
| Query-time `DERIVES`, grader, abstention | Q14 is an explicit date calculation; Q09/Q12/Q13 require abstention or correction | TERRA must be adapted and exercised with external evidence; the current fixture only states expected behavior. |
| Audit, rollback, archive, deletion | `MOD-ROLLBACK-01`, `MOD-ARCHIVE-01`, `MOD-DELETE-01` | Require implementation-level state transitions and checks across graph, source store, indexes, summaries, and caches. |
| Forgetting/lifecycle prioritization | Reversible archive scenario plus `ranking_fixture.json` rare-fact protection; permanent deletion is explicit-request/retention-policy only | The exact archive eligibility/forgetting score and thresholds remain open; this corpus does not select or claim a validated forgetting algorithm. |
| Cache and background maintenance (test-gated) | `MOD-CACHE-*`, `MOD-BG-01`; freshness and summary expectations | These remain disabled/shadow until standalone and integrated runtime tests pass. |
| Shared LLM access and concurrency | `MOD-SHARED-01`, `MOD-CONCURRENCY-01`, `MOD-SCOPE-01` | Requires real multi-client tests, authorization enforcement, and conflict traces. |
| TERRA and conditional GraphRAG fallback | `MOD-TERRA-01`, `MOD-TERRA-FAIL-01` | TERRA success/failure and inability-to-adapt criteria require a separate compatibility experiment; GraphRAG stays conditional. |
| Cost, latency, observability, recovery | `MOD-COST-01`, `MOD-INDEX-RECOVERY-01` | Need instrumentation and interruption/failure tests; no efficiency or reliability result is claimed. |

## Additional fixture cases added after the audit

The corpus generator includes these additions beyond the initial 26-case draft:

- six additional conversation turns for unresolved identity, tentative schema relation, explicit negative claim, ambiguous pronoun, small talk, and duplicate restatement;
- Office Open XML DOCX and PPTX samples and a separate API-error result;
- a two-speaker synthetic audio item and a second low-resolution image case;
- retrieval topology with a cycle and high-degree project hub;
- test-gated cache, background, archive, rollback, deletion, shared-model, concurrency, TERRA, cost, directory refresh, idempotency, and index-recovery scenarios.
- explicit entity-resolution, temporal/semantic edge-case, rare-fact ranking, and graph traversal topology fixtures.

## What this audit does not claim

- The generated assets are not a public benchmark and do not establish general modality coverage.
- Synthetic speech is clean computer-generated speech; it does not represent accent, noise, emotion, or realistic speaker variability. The currently stored two-speaker WAV has no recorded voice-identity metadata, so voice distinctness remains unverified until regenerated with the guarded audio builder.
- The AVI and WAV are separate linked fixtures, not a synchronized audiovisual recording.
- No MP4 video fixture is present yet; AVI exercises video-frame extraction only, not MP4-specific support.
- There is no genuine handwriting sample in this corpus; low-resolution visual text is only a limited OCR stress case.
- One or two examples for some modalities are not enough to estimate reliable parser accuracy.
- The system-level scenarios describe expected outcomes; they have not been run against a prototype.
