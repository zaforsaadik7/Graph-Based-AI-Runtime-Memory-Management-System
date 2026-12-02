# Prototype Corpus: Scope and Reference Annotations

**Milestone:** Prototype-readiness, next step after the approved input inventory and scenario catalog.  
**Status:** User approved the expanded synthetic corpus for now. Source assets and draft gold annotations are present; annotation adjudication remains required before scoring. This is not an architecture change or a parser benchmark result.  
**Related decisions:** [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md), [`08_prototype_scenario_catalog.md`](08_prototype_scenario_catalog.md), [`10_parser_input_inventory.md`](10_parser_input_inventory.md).

## 1. What this corpus is for

This small synthetic corpus is intended to debug the intake-to-memory workflow across the approved input families. Each source is evaluated first for faithful parsing and provenance, then separately for typed memory extraction, graph links, retrieval, and answer evidence.

It is an engineering pilot corpus. A few examples per family can expose obvious failures and compare candidate tools for triage, but cannot establish statistically reliable performance or support a journal-level superiority claim. A larger, independently reviewed evaluation set will be needed for research claims.

## 2. Proposed fictional scenario

All examples concern **Aster Labs** and its fictional internal project **Fieldnote**. The corpus uses synthetic people, IDs, dates, and records only.

Canonical facts for annotation:

- **Maya Rahman** (`person-104`) owns Fieldnote. **Mira Rahman** (`person-208`) is a different colleague with a similar name; she is not the project owner.
- On **2026-01-08**, Fieldnote used **Flask** and **SQLite**.
- On **2026-02-04**, a move to **FastAPI** was only planned; at that point Flask remained current.
- On **2026-02-20**, FastAPI was running in staging while production remained on Flask and SQLite.
- On **2026-02-22**, production cut over to FastAPI; SQLite remained in use.
- On **2026-03-03**, Fieldnote's database migration to **PostgreSQL** was completed. SQLite is historical after that date.
- A field-test screenshot folder is a user preference recorded on **2026-02-12**; it is not a technical stack fact.
- An attachment with an unknown/corrupt payload has no recoverable semantic content and must not generate graph facts.

The original source remains authoritative evidence. The canonical facts above are annotation targets for this synthetic corpus, not instructions to force an extractor to produce them when a particular source does not support them.

## 3. Proposed source-case inventory

Each case needs a stable source ID, original payload, media type, received time, source location, parser reference output, and expected memory interpretation. “Expected interpretation” may be empty when the source is ambiguous, unsupported, or not an assertion.

| Case ID | Input family / asset to create | Intended challenge | Parser-level reference | Memory-level reference |
|---|---|---|---|---|
| TXT-01–TXT-18 | Conversation messages in JSONL | Initial state; plan vs completion; staging vs production; preference; backdated owner correction; attributed claim; unapproved policy proposal; relative date; approximate duration; separate project; unidentified analyst; relation proposal; negation; ambiguous pronoun; small talk; duplicate restatement | Preserve exact turn, speaker, timestamp, and source ID | Case-specific memories, uncertainty, admission, and duplicate handling are in `gold_source_annotations.json` |
| JSON-01 | Nested JSON API response | Structured IDs, unknown fields, timestamps | Preserve nesting, values, nulls, unknown fields, and source metadata | Link project owner only using `person-104`; no facts from unknown fields without interpretation |
| JSON-02 | JSON with schema variation | Missing optional field and added version key | Parse valid known fields and preserve new key | Do not invent omitted values; retain schema/version provenance |
| JSON-03 | Malformed JSON | Parser error/repair behavior | Report exact parse failure; preserve original bytes | No graph facts unless a validated repair is explicitly produced and reviewed |
| TAB-01 | CSV/TSV deployment history | Rows encode state over time | Preserve headers, rows, dates, and units | Flask/SQLite → FastAPI/SQLite → FastAPI/PostgreSQL timeline |
| TAB-02 | XLSX or pasted table | Multiple sheets/formulas and similar names | Preserve sheet/cell coordinates and formula/value distinction | A name in a contact sheet is not an ownership relation without supporting column semantics |
| DOC-01 | Markdown design note | Headings, bullets, quote from old plan | Preserve section hierarchy and quote boundary | Planned FastAPI move must not be mistaken for completed migration |
| DOC-02 | Text PDF | Layout and page provenance | Recover text and page location | Supports FastAPI and PostgreSQL state |
| DOC-03 | Scanned PDF | OCR, page provenance, confidence | Recover visible text with page location and confidence | Uncertain OCR must not be asserted as fact |
| DOC-04 | DOCX | Similar names and stable identifiers | Recover paragraphs and locations | Distinguish Maya and Mira |
| DOC-05 | PPTX | Current stack and regions on a slide | Recover slide text and location | Supports current stack, owner, and regions |
| IMG-01 | Screenshot containing a deployment diagram | Visual labels and arrows | Identify text and spatial/link structure with image-region references | Create only relationships clearly supported by labels/arrows; retain image evidence |
| IMG-02 | Low-resolution topology image | Small labels and OCR uncertainty | Preserve uncertainty and region references | Do not fill unreadable details from model expectation |
| AUD-01 | Short synthetic speech recording | Clear statement plus spoken date | Transcript with time span; preserve uncertain proper names if any | Support a claim only from the spoken content and timestamp |
| AUD-02 | Two-speaker synthetic recording | Speaker attribution and correction | Separate turns/speakers; flag uncertain attribution | Do not attribute another speaker's statement to the user without evidence |
| VID-01 | Silent synthetic AVI plus separately recorded audio item | Timestamped deployment frames plus attributed speech; files are associated but not synchronized | Keep video frames and audio transcript as separate evidence streams | Do not assume frame/audio synchronization |
| CODE-01 | Config, deployment log, and archived code | Current and historical files disagree | Preserve file path and revision | Do not treat archived Flask code as the current production version |
| ZIP-01 | Multi-file archive with supported and unsupported members | Partial extraction, duplicates | Inventory members and per-member processing state | Supported member facts retain member provenance; unsupported binary creates no fact |
| ZIP-02 | Nested archive with duplicate filename | Safe member identity and duplicate detection | Preserve full paths and distinguish same-name files | Do not overwrite or merge evidence based only on filename |
| WEB-API-01 | HTML release note or web result | Boilerplate, source URL, publication date | Preserve URL, page title, date, and relevant content location | A public release note is not automatically a fact about the user's own project |
| WEB-API-02 | Tool/API result with status and error fields | Structured result plus failure | Distinguish successful payload from error/status metadata | A failed request does not prove the underlying project state |
| FALLBACK-01 | Unknown media type | No registered adapter | Preserve bytes, detected/declared type, hash, and unsupported status | No semantic memory until a validated adapter exists |
| FALLBACK-02 | Truncated/corrupt attachment | Partial payload/parser crash | Preserve received payload and failure details; no fabricated parse | No graph facts; conversation text in the same turn can still be processed |

The generated manifest contains **40 source cases**: 18 conversation turns and 22 structured, document, media, code, bundle, web/tool, or fallback cases. Case payloads and IDs are recorded in `data/prototype_corpus/manifest.json`. The set covers representative input families and selected failure modes; it is not balanced enough for final statistical evaluation.

## 4. Reference annotation contract

For every case, annotators should fill the fields that apply and use an explicit `not_applicable`, `unknown`, or `ambiguous` value rather than guessing.

### A. Source and parsing reference

- `case_id`, `source_id`, `scope_id`, declared/detected media type, filename, source time, received time, and parent/bundle ID.
- Exact source payload or immutable payload path and digest.
- Expected extracted content, preserving meaningful order and structure.
- Expected source locations: turn/span, JSON path, row/cell, page/paragraph, image region, audio/video timestamp, or file path/line.
- Expected warnings: ambiguity, low confidence, missing data, unsupported type, partial parse, or corruption.

### B. Memory reference

For each supported candidate memory:

- record type (fact, event, preference, plan, artifact, or other approved type);
- subject/entity ID, meaningful relation, object/value, qualifiers, polarity, attribution, and status/modality;
- valid time and recorded time, preserving uncertainty;
- evidence source ID and exact source location;
- expected graph link(s), including `UPDATES` or `EXTENDS` only when justified;
- admission expectation: accept, hold for ambiguity/validation, reject as unsupported/low-value, or preserve only as a source item.

### C. Query/answer reference

For each query:

- target question and time intent (current, historical, or unspecified);
- expected answer or expected abstention/clarification;
- required source IDs and graph path/evidence chain;
- known distractor sources that should not support the answer;
- whether the answer is a direct fact or a query-time inference.

## 5. Initial query set for this corpus

The initial 20 questions, expected answers or abstentions, source IDs, time intent, and directory targets are recorded in `data/prototype_corpus/gold_queries.json`. They include current and historical state, plan vs completion, temporal comparison, identity, preference, evidence selection, unsupported input, query-time inference, relative dates, `EXTENDS`, uncertainty, false premise, and rare-fact retrieval. Retrieval topology checks are separate in `data/prototype_corpus/retrieval_topology_fixture.json`.

## 6. Parser comparison protocol for this corpus

1. Run each candidate parser/extractor on the same immutable source cases.
2. Save raw outputs, tool/version/configuration, status, latency, and cost; do not overwrite the sources.
3. Score parser fidelity against the source-level annotations before graph extraction.
4. Feed approved parsed outputs into the same memory extraction/admission configuration and score the resulting typed records and links against the memory annotations.
5. Evaluate directory routing, retrieval paths, answer evidence, and token/cost use separately from parser fidelity.
6. Compare ensembles only against the best single candidate for that input family, using the same cases and references.
7. Report unsupported, partial, uncertain, and failed outcomes explicitly. Do not count a plausible answer as a successful parse if its evidence chain is wrong.

## 7. Limits and remaining work

- Whether 40 source cases are a suitable initial engineering fixture size.
- Final human confirmation of source-level evidence locations and memory labels.
- Human review of the generated office documents, image/OCR inputs, synthetic speech, and AVI behavior in candidate parsers.
- The annotator agreement and adjudication procedure.
- The eventual larger evaluation set and benchmark choice for research claims.
- Parser/extractor tools, model providers, thresholds, or production modality support.

The user approved the corpus scope and assets for the initial engineering comparison. These remaining items do not reverse that approval: labels still require review/adjudication before scoring; the corpus does not select tools or establish performance claims.
