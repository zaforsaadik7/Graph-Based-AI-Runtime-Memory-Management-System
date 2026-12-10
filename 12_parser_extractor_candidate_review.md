# Parser and Extractor Candidate Review

**Milestone:** Prototype readiness, parser/extractor selection  
**Status:** Research review and recommended candidates; no tool is selected as the measured winner.  
**Inputs:** Approved inventory in [`10_parser_input_inventory.md`](10_parser_input_inventory.md), approved synthetic corpus in [`11_prototype_corpus_spec.md`](11_prototype_corpus_spec.md), and layered source/interpretation design in [`09_heterogeneous_memory_record_design.md`](09_heterogeneous_memory_record_design.md).

## 1. Decision boundary

The intake path must preserve the original source item first. A parser may then produce text, fields, layout, or other structure; a separate LLM-assisted extraction step may interpret that representation into typed memories. The parser does not decide that a fact is true, and the semantic extractor does not replace the original source.

This review records the original candidate shortlist and routing rationale. The [M6 public implementation report](docs/implementation/modules/M6-input-family-parser-routing.md) summarizes the evaluation scopes and prototype verification. Final parser selection requires the broader comparisons.

## 2. Recommended overall design

Use a small **content-aware dispatcher** followed by modality-specific adapters:

1. Preserve bytes/text, declared type, source context, access scope, timestamps, digest, and provenance.
2. Detect the actual content type using signatures and safe format inspection; treat filename and user-declared media type as clues, not proof.
3. Apply size, time, recursion, and resource limits before parsing untrusted content.
4. Route to a deterministic format parser or modality-specific extractor.
5. Keep extracted text/structure and its locations as derived records linked to the source.
6. Run LLM-assisted semantic extraction only on the supported parsed representation, requiring schema-valid output and source evidence. If evidence cannot support a typed record, abstain or preserve only the source/parsed artifact.
7. Record adapter/model version, status (`complete`, `partial`, `failed`, `unsupported`), warnings, and cost/latency for every attempt.

Apache Tika is a strong **candidate for broad file-type detection and fallback text/metadata extraction**: its documentation describes byte-based type identification, a common parser interface, and broad format coverage. It should not be the only parser. The supported-format documentation itself distinguishes formats that yield text/metadata from those that are only detected, and its audio/video coverage is often metadata-oriented. [Apache Tika overview](https://tika.apache.org/docs/) · [Supported formats](https://tika.apache.org/3.2.3/formats.html) · [Parser interface](https://tika.apache.org/3.2.0/parser.html)

For untrusted archives and office/document parsing, enforce explicit resource limits and isolate parsers. Tika documents robustness/security controls; Python's `zipfile` documentation also warns about resource exhaustion from decompression bombs. A detected type is not a safety verdict. [Tika documentation](https://tika.apache.org/docs/) · [Python ZIP file documentation](https://docs.python.org/3/library/zipfile.html)

## 3. Candidate matrix by input family

| Input family | Candidate path to compare | What it is suited to | Main limitation / risk to measure |
|---|---|---|---|
| Conversation and plain text | Preserve turn/message boundaries; deterministic text decoding and segmentation; LLM semantic extraction with evidence spans | Corrections, speaker attribution, plans, negation, temporal facts, conversational references | Semantic errors are not solved by text parsing; quoted claims and pronouns can be misattributed. The LLM must cite source spans and abstain when attribution is unclear. |
| JSON and API records | Standard JSON parser plus schema validation where a schema exists; preserve unknown fields and raw payload | Nested structures, identifiers, nulls, typed timestamps and tool results | Malformed or schema-versioned payloads; validation says “shape conforms,” not that values are true. |
| XML and YAML | Hardened XML parser and a YAML parser with safe mode; retain source paths/locations when available | Structured records and configuration | XML entity/security risks; YAML has rich types and parser-specific behavior. Never use unsafe object construction on untrusted YAML. |
| CSV/TSV and copied tables | Deterministic delimited-text parser; preserve row, column, header, units, and cell positions | Exact tabular values and IDs | Delimiter/encoding/header ambiguity; flattened text loses row-column meaning. |
| XLSX and spreadsheets | OpenPyXL as a direct structural candidate; Docling and/or Unstructured as document-layout candidates | Sheets, cells, formula text, workbook structure, tables | Formula text is not a calculated result; cached values may be absent or stale. OpenPyXL does not calculate formulas. Compare formulas, displayed values, merged cells, hidden sheets, and provenance separately. [OpenPyXL tutorial](https://openpyxl.readthedocs.io/en/stable/tutorial.html) |
| DOCX/PPTX and office documents | Docling vs Unstructured; Tika as broad fallback; native XML-level extraction only as a diagnostic/reference where necessary | Sections, paragraphs, slide text, tables, reading order and layout-aware elements | Conversion/layout choices may change ordering or omit embedded objects. Both systems have dependency and configuration costs; measure structure and source locations, not only extracted text. [Docling supported formats](https://docling-project.github.io/docling/usage/supported_formats/) · [Unstructured partitioning](https://unstructured.readthedocs.io/en/latest/core/partition.html) |
| PDF (born-digital) | PyMuPDF fast text extraction vs Docling vs Unstructured fast strategy | Text, page locations, basic layout | Reading order and columns can be wrong even when all words are present. PyMuPDF documents that plain text extraction may not follow visual reading order. [PyMuPDF text recipes](https://pymupdf.readthedocs.io/en/latest/recipes-text.html) |
| PDF (scan, mixed, table-heavy) | Docling OCR/layout path vs Unstructured `hi_res`/OCR strategies vs PaddleOCR PP-Structure; OCR-only fallback where layout detection fails | OCR, page layout, tables, scanned or image-based pages | OCR errors, table cell alignment, multilingual quality, compute/latency. Unstructured documents different PDF strategies and notes fast mode is not appropriate for image-only PDFs. [Unstructured strategies](https://unstructured.readthedocs.io/en/main/best_practices/strategies.html) · [Docling supported formats](https://docling-project.github.io/docling/usage/supported_formats/) · [PaddleOCR PP-Structure](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version2.x/ppstructure/quick_start.en.md) |
| Images and screenshots | OCR/layout candidate (PaddleOCR or Docling) plus a vision-capable model for visual meaning; keep text OCR and visual interpretation as distinct outputs | Printed text, page regions, chart/diagram descriptions | OCR identifies text but does not by itself establish that a label connects to a particular arrow, person, or object. Vision model output needs evidence regions and may hallucinate relationships. Handwriting and charts require separate slices in evaluation. |
| Audio | Whisper candidate for transcription; compare at least one alternative later if speech quality warrants; optionally add pyannote.audio for speaker diarization | Speech-to-text, language detection/transcription; optional time-bounded speaker turns | Word errors on names, numbers, accents, overlap, code-switching, and noise. Diarization labels speakers but does not establish their real-world identities. Whisper's word-level timing is not a substitute for validating timestamps. [OpenAI Whisper](https://github.com/openai/whisper) · [pyannote.audio](https://github.com/pyannote/pyannote-audio) |
| Video | FFmpeg/ffprobe for stream metadata and controlled audio/frame extraction; Whisper for audio transcript; image OCR/vision on selected timestamped frames; optionally PySceneDetect for scene-change sampling | Video is a bundle of streams; each extracted transcript/frame remains linked to its timestamp | Sparse frames can miss a brief event; audio and frames can be unsynchronized or missing; scene boundaries are not semantic relevance. The approved corpus has only a minimal video fixture, so first evaluation can test pipeline integrity, not broad video quality. [FFprobe documentation](https://ffmpeg.org/ffprobe.html) · [PySceneDetect manual](https://www.scenedetect.com/docs/latest/) |
| Code and repositories | Tree-sitter for syntax structure and error-tolerant parsing; deterministic file/log/config parsers; LLM interpretation only with file/line evidence | Functions, declarations, syntax structure, partially edited code | Grammar coverage varies by language; syntax parsing does not reveal runtime behavior or prove code was executed. Preserve path, commit/version, and line ranges. [Tree-sitter](https://github.com/tree-sitter/tree-sitter) |
| Archives and multi-file bundles | Safe archive enumeration, then dispatch each member independently; Tika package parsing can be compared as a candidate | Nested files and parent/member provenance | Decompression bombs, path traversal, encrypted members, partial extraction, duplicate paths. Apply allowlists and size/depth/time limits; retain archive-member identity. [Tika supported formats](https://tika.apache.org/3.2.3/formats.html) · [Python ZIP documentation](https://docs.python.org/3/library/zipfile.html) |
| Web pages, email, and tool results | HTML/email parser or typed JSON parser; preserve URL/tool/request/response metadata and retrieval time; LLM extraction from parsed content | Browser observations, API results, email bodies/attachments, pagination and errors | A snippet is not the whole source; content may be stale or untrusted. Tool output must retain who/what produced it and must not be recast as a user statement. |
| Unknown, malformed, or unsupported payload | Type detection plus safe generic source envelope; no forced semantic extraction | Broad intake and future reprocessing | The system can promise preservation subject to storage/size policy, but cannot promise correct interpretation. Mark status and keep original bytes. |

### Candidate families worth direct comparison

- **Docling vs Unstructured** for document-level layout and multi-format extraction. Docling offers a unified document representation across a broad set of formats; Unstructured provides partitioning and multiple PDF strategies. Neither documentation page proves which produces better evidence locations or factual extraction for our use cases.
- **PyMuPDF vs Docling vs Unstructured** for born-digital PDFs; then compare OCR-capable paths separately for scans. Avoid comparing only a single PDF score that mixes fundamentally different document classes.
- **PaddleOCR vs document pipelines** for image-heavy scans and table/layout extraction. It may be a complementary stage rather than a universal replacement.
- **Whisper alone vs Whisper plus diarization** for audio. Add diarization only if speaker attribution is an evaluated requirement and the added compute improves the correct attribution rate.
- **Tree-sitter vs plain text/regex** for source code and partially malformed files; keep language-specific coverage explicit.
- **Tika as detector/fallback vs direct specialized routing**. The eventual dispatcher may use Tika, file signatures, or both; test misclassification and fallback behavior.

## 4. Where an ensemble is justified

An ensemble here means a **complementary pipeline**, not several models voting on the same output by default.

1. **Scanned PDF:** OCR/layout extraction, followed by deterministic parsing of recognized regions. A second OCR engine can be an evaluation comparator or a fallback for low-confidence pages.
2. **Image/diagram:** OCR regions plus a vision model that interprets spatial relationships; the relation must refer to visible regions and remain marked as model interpretation.
3. **Audio:** ASR transcript plus diarization only when speaker turns matter. Their outputs must retain their own time ranges and uncertainty.
4. **Video:** stream extraction plus speech transcription and timestamped sampled frames; link the products by media time rather than flattening them into one text block.
5. **LLM semantic extraction:** a single schema-constrained extraction is the baseline. A second model/review pass is only a candidate for ambiguous/high-impact cases and must be tested against the single-pass system for accuracy, abstention, latency, and cost. Model agreement alone is not ground truth.

Do not ensemble deterministic parsers that already return the same fields unless there is a measured reason. Preserve each tool's output separately so disagreements are inspectable. A merge step must not silently choose the more confident-sounding output.

## 5. Validation between parsing and graph construction

The parser/extractor boundary should emit **evidence-bearing candidates**, not graph mutations directly:

```text
raw source
  → parser output (structure + source locations)
  → LLM-assisted typed candidate (schema + evidence references + uncertainty)
  → deterministic schema/provenance checks
  → entity resolution and write-admission checks
  → accepted source-linked memory records and semantic edges
```

Pydantic or JSON Schema validation can check output shape and required fields; it cannot verify that a statement is supported by the source. Preserve the exact source region cited by the extractor, then check that it exists and is within the correct access scope. Conflicting/uncertain entity matches should remain unresolved rather than being forced together. [Pydantic structured outputs](https://pydantic.dev/docs/ai/core-concepts/output/) · [JSON Schema specification](https://json-schema.org/specification)

## 6. How to choose the eventual adapter per family

Use the existing evaluation dimensions in the approved inventory, with a few explicit controls:

1. Split cases by meaningful subtype (e.g. born-digital vs scanned PDF, clean vs noisy audio), not just file extension.
2. Score parser fidelity separately from semantic-memory extraction and downstream retrieval/answer quality.
3. Check source-location accuracy: page/paragraph, row/cell, JSON path, file/line, or media time as appropriate.
4. Include partial, malformed, unsupported, duplicate, and wrong-extension cases.
5. Record compute/API cost, latency, retries, memory use, and operational dependencies.
6. Compare each ensemble against the best single adapter on the same cases and retain it only if the improvement is material under a predeclared cost/quality rule.
7. Freeze adapter versions and configurations for each experiment; log any later changes.

The current 40-case corpus is a useful first integration and error-analysis set, but its tiny per-family sample is not sufficient to establish that one adapter is generally best. The corpus needs gold-label review before parser scoring, then should be expanded for any family that becomes central to the paper. See [`data/prototype_corpus/COVERAGE_AUDIT.md`](data/prototype_corpus/COVERAGE_AUDIT.md).

## 7. Current recommendation

For a first implementation comparison, shortlist:

- **General detection/fallback:** Apache Tika.
- **Documents/PDF layout:** Docling and Unstructured, with PyMuPDF as a focused born-digital PDF baseline.
- **Scanned images/tables:** PaddleOCR as a specialized OCR/layout candidate.
- **Spreadsheets:** OpenPyXL plus a document-level candidate for comparison.
- **Audio:** Whisper; pyannote.audio only for the diarization slice.
- **Video:** FFmpeg/ffprobe plus the audio and image paths above; scene detection optional.
- **Code:** Tree-sitter.
- **Structured JSON/CSV/XML/YAML and tool payloads:** deterministic parsers with strict safe configuration and schema validation where a schema exists.
- **Semantic graph extraction across families:** a constrained LLM stage with source evidence and validation, evaluated separately from the parsers.

This is a **candidate shortlist**, not a claim that these are state of the art for every language, domain, modality, or deployment setting. It is also not a promise that all adapters belong in the first prototype. The corpus comparison should decide which are retained and which input families receive only source preservation at first.

## 8. Questions to close this item

1. Is this candidate shortlist an acceptable set to benchmark against the approved corpus?
2. Should Tika be included as a baseline detector/fallback, or should the first comparison focus only on direct specialist adapters?
3. Are the recommended complementary ensembles acceptable as test candidates, with no ensemble enabled until it beats the best single path under measured quality/cost?

No parser winner or production routing policy is finalized until these points are reviewed and the comparison is run.

## References

- Apache Tika documentation, parser interface, and supported formats: [overview](https://tika.apache.org/docs/), [parser interface](https://tika.apache.org/3.2.0/parser.html), [formats](https://tika.apache.org/3.2.3/formats.html)
- Docling: [supported formats](https://docling-project.github.io/docling/usage/supported_formats/)
- Unstructured: [partitioning](https://unstructured.readthedocs.io/en/latest/core/partition.html), [PDF strategies](https://unstructured.readthedocs.io/en/main/best_practices/strategies.html)
- PyMuPDF: [text extraction recipes](https://pymupdf.readthedocs.io/en/latest/recipes-text.html)
- PaddleOCR: [PP-Structure quick start](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version2.x/ppstructure/quick_start.en.md)
- OpenPyXL: [tutorial](https://openpyxl.readthedocs.io/en/stable/tutorial.html)
- Whisper: [official repository](https://github.com/openai/whisper)
- pyannote.audio: [official repository](https://github.com/pyannote/pyannote-audio)
- FFmpeg: [ffprobe documentation](https://ffmpeg.org/ffprobe.html)
- PySceneDetect: [manual](https://www.scenedetect.com/docs/latest/)
- Tree-sitter: [official repository](https://github.com/tree-sitter/tree-sitter)
- Python standard library: [ZIP files](https://docs.python.org/3/library/zipfile.html)
- Structured output validation: [Pydantic AI](https://pydantic.dev/docs/ai/core-concepts/output/), [JSON Schema](https://json-schema.org/specification)

## Current M6 status update — 2026-12-04

This earlier shortlist is background research. The internal M6 evaluation considered PaddleOCR-VL-1.6 and the PaddleOCR-VL-1.8 candidate approved on 2026-12-04. It records the disabled MinerU 4.3.0 Flash route and the separate DocVortex native PDF candidate approved on 2026-12-07. PyMuPDF remains excluded pending acceptable licensing. Route selection follows the R3 comparison. [M6 public implementation report](docs/implementation/modules/M6-input-family-parser-routing.md)
