# Parser and Extractor Input Inventory

**Milestone:** Prototype-readiness, parser/extractor selection: define expected input families and difficult cases.  
**Status:** Input-family inventory and coverage tiers approved by the user for now; no parser, extractor, modality, or prototype coverage is selected by this document.  
**Architecture boundary:** Every successfully received input is first preserved as a source item. Parsing and semantic interpretation are separate, optional processing stages. See [`09_heterogeneous_memory_record_design.md`](09_heterogeneous_memory_record_design.md).

## 1. Purpose

This inventory defines candidate input families for comparing parsers and extractors. It is a planning checklist, not a claim that one prototype can understand every possible format. Before selecting tools, we should approve which families are expected in the first prototype, which are evaluated as extensions, and which only need raw preservation at first.

For each selected family, the evaluation set should include ordinary examples and cases likely to cause extraction errors. Each test item should retain its original source and have a human-reviewed reference for content, structure, key facts, provenance locations, and uncertainty where applicable.

## 2. Candidate input families

| Family | Examples | Difficult cases to include | Candidate processing |
|---|---|---|---|
| Conversation text | User/agent turns, pasted notes, email-like messages | Corrections, quoted text, negation, plans vs completed actions, aliases, pronouns, mixed languages, long turns | Preserve turn structure; extract typed facts/events only with source spans and validation |
| Structured records | JSON objects/arrays, API payloads, key-value records | Nested or optional fields, schema versions, missing/null values, unknown fields, invalid JSON, timestamps in different zones | Parse structure deterministically; map known fields; preserve unknown fields and original payload |
| Tabular data | CSV/TSV, copied tables, spreadsheet sheets | Headers on later rows, merged or blank cells, units, formulas, duplicate rows, multiple sheets, quoted delimiters | Preserve rows/columns and cell provenance; interpret values only with schema/context |
| Text documents | TXT, Markdown, HTML, email, DOCX/PPTX | Headings, lists, footnotes, quoted/replied email, tables, embedded content, reading order | Format-aware parsing into sections/elements, retaining locations and hierarchy |
| PDF documents | Text-based and scanned PDFs | Multi-column layout, page headers/footers, tables across pages, rotated pages, poor scan quality, mixed text and image pages | PDF parser plus OCR/layout path where needed; record page-level provenance |
| Images | Screenshots, photos of notes/documents, diagrams | Small text, handwriting, charts, labels linked by arrows, low resolution, irrelevant background | Preserve image; use OCR/vision adapter when selected; distinguish transcription from visual interpretation |
| Audio | Voice messages, meeting recordings | Multiple speakers, overlap, accents, noise, names, numbers, timestamps, language switching | Preserve audio; transcription with time spans and speaker uncertainty; semantic extraction from transcript as a separate step |
| Video | Recorded meetings, demonstrations, screen recordings | Relevant content only in a brief frame, speech plus on-screen text, long duration, scene changes | Preserve video; selectively extract transcript and timestamped frames; link each interpretation to time ranges |
| Code and technical artifacts | Source files, configuration, logs, stack traces | Multiple files, version changes, secrets, generated output mixed with source, code comments contradicting behavior | Preserve repository/file/version context; parse syntax or logs with specialized adapters; do not infer execution behavior from text alone |
| Events and activity records | Calendar entries, task updates, transaction-like logs, audit events | Out-of-order timestamps, retries/duplicates, event time vs ingestion time, partial updates, conflicting event status | Parse typed event fields and preserve event time separately from recorded time |
| Web, API, and agent-tool results | Web pages, search results, browser observations, tool calls/results, API responses | HTML boilerplate, snippets without full source, pagination, structured and free text mixed, tool errors, untrusted instructions in retrieved content | Preserve request/result and source URL/tool identity; parse HTML/JSON or text with the matching adapter; keep tool output distinct from user claims |
| Archives and multi-file bundles | ZIP, TAR, project folders, exported conversation bundles | Nested archives, duplicate paths, unsupported files inside, partial extraction, path traversal or unsafe contents | Preserve the original bundle; enumerate members safely; process supported members individually and retain bundle/member provenance |
| Live or streaming inputs | Ongoing voice, event feeds, incremental tool output, sensor/event streams | Partial messages, ordering, late events, reconnects, duplicated chunks, mutable/incomplete state | Preserve chunks and ordering metadata; assemble only under a defined stream/session contract; otherwise treat chunks as separate source items |
| Unknown or unsupported payloads | New media types, binary attachments, malformed/corrupt files | Misleading extension, missing media type, truncated payload, parser crash/timeout | Preserve if storage succeeds; record detection/processing status; do not create unsupported semantic facts |

## 3. Cross-cutting complications

Each family should be checked for the complications that apply:

- Declared format disagrees with the actual content.
- Payload is empty, truncated, corrupt, encrypted, or too large for configured limits.
- The same item arrives more than once or is later corrected.
- Content includes multiple languages, scripts, or mixed modalities.
- A parser returns partial results or drops layout/ordering information.
- Important facts are ambiguous, attributed to someone else, hypothetical, negated, or time-dependent.
- Sensitive or access-scoped content must not leak into a wider memory scope.
- A tool/model times out, returns malformed output, or cannot process the input.
- Reprocessing with a newer adapter must not overwrite the source or silently duplicate derived records.

## 4. Proposed coverage tiers for review

These tiers are approved as the current planning inventory. They define representative families for comparison, not guaranteed semantic support for every format.

### Tier A — mainstream assistant input baseline to compare

1. Conversation text and pasted content, including quoted material, corrections, and mixed languages.
2. Structured text and records: JSON, XML, YAML, and Markdown/HTML.
3. Common documents and presentations: PDF, DOCX, PPTX, and plain text.
4. Tables and spreadsheets: pasted tables, CSV/TSV, and XLSX.
5. Images, screenshots, and diagrams.
6. Audio recordings and voice messages.
7. Video clips, including speech plus selected visual frames.
8. Code files and a small repository/project bundle.
9. Archive or multi-file upload handling, at least for safe member discovery and per-file routing.
10. Web/API/tool results, represented as source records and routed by their actual content type.
11. Unknown, malformed, or unsupported input fallback, to verify preservation and safe failure.

This is a **representative family-level comparison**, not a requirement to support every extension or to run every modality through the same parser. For example, a PDF text parser, OCR/layout parser, and image understanding model may be separate candidates or stages. Audio/video support may have strict length, language, and cost limits.

### Tier B — deeper or specialized adapter evaluation

1. Handwriting and low-quality scans; complex tables and charts.
2. Long recordings, diarization, noisy or multilingual speech, and timestamp alignment.
3. Long videos, dense screen recordings, and audio/frame synchronization.
4. Large repositories, dependency/configuration analysis, and linked code/log traces.
5. Deep archive hierarchies, email mailboxes, and large multi-file exports.
6. Live streams requiring incremental updates and state reconstruction.

### Tier C — later, if required by intended users or study scope

1. Specialized database exports, domain-specific schemas, and uncommon binary formats.
2. Sensor/telemetry, geospatial, scientific, and other domain-specific records.
3. Real-time multimodal streams or inputs requiring specialized hardware/services.

Even for Tier B/C, the source-preservation and generic-record path should work from the beginning; semantic support can be added adapter by adapter.

## 5. How each family will be evaluated

For a family to be assigned a parser/extractor, compare candidates on the same reviewed examples and record:

1. **Coverage:** supported formats and failure rate.
2. **Content fidelity:** omissions, additions, transcription errors, and preservation of ordering/structure.
3. **Provenance:** ability to point from each extracted item to a turn, field, row/cell, page/span, timestamp, or file location.
4. **Semantic quality:** correctness of the typed memory records and meaningful relationships, judged against references.
5. **Uncertainty behavior:** whether ambiguous or unsupported content is flagged rather than guessed.
6. **Operational cost:** latency, compute/API cost, retries, and maintenance burden.
7. **Downstream effect:** retrieval/answer quality and token use after the extracted records enter the proposed graph pipeline.

An ensemble is tested only for families where there is a reason to combine tools (for example, parser plus OCR, or two independent extraction candidates). Compare it against the best single tool on the same cases. Keep it only if gains in fidelity, coverage, robustness, or downstream answer quality justify its extra cost and complexity. Agreement between two tools is not by itself proof that an output is correct.

## 7. Practical reference point: major assistant inputs

Current official product documentation supports using text/documents, spreadsheets, presentations, and images as a common baseline; audio and video are also accepted in some products and workflows, with differences in availability, limits, and processing. Gemini documentation additionally lists code/repository and archive workflows. These product surfaces are useful for choosing representative input families, but they are not a stable standard and do not establish that our system has equivalent understanding. Compare the actual supported modalities and limits again when freezing the prototype scope. See [ChatGPT file and audio uploads](https://help.openai.com/en/articles/8555545-uploading-files-and-audio-to-chatgpt), [ChatGPT capability overview](https://help.openai.com/en/articles/9260256-chatgpt-capabilities-overview), [Gemini file uploads](https://support.google.com/gemini/answer/14903178), [Gemini file types](https://support.google.com/gemini/answer/17094507), and [Claude PDF support](https://docs.anthropic.com/en/docs/build-with-claude/pdf-support).

## 8. Decision status

The user approved the broadened inventory for now. It is paired with the expanded synthetic corpus in [`11_prototype_corpus_spec.md`](11_prototype_corpus_spec.md). The inventory remains extensible if later requirements reveal a missing family. Parser/tool comparison is the next task; this document itself does not select winners.
