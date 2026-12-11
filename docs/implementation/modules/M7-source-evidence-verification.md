# M7 Step 1 — Source and evidence verification

**Status:** Step 1 is implemented. The next stage uses this evidence in the implemented offline adapter and candidate validation. [Step 2 implementation](M7-offline-extraction-validation.md) · [Approved extraction contract](../../../22_extraction_schema_interface_proposal.md#11-decisions-requested-for-this-item)

## How the handoff works

1. An internal caller supplies an intake ID and scope. M5 checks read access before looking up the saved receipt. The caller uses the same authorized source in all subsequent steps.
2. The verifier calls the configured M6 parser for that receipt and attempt. It checks that the returned blocks belong to that source and parser run, and match the run's output list. The entry point takes a saved receipt ID. It has no caller-supplied parser result argument.
3. M7 reads through M5 again and checks the SHA-256 of the actual bytes it received. It verifies each eligible block against those bytes. Exact locations use zero-based, half-open byte ranges from the beginning of the source. A JSON Lines locator also identifies the physical record and its `text` field. The evidence ID binds the scope, source revision, run, parser configuration, block, and selector contract.
4. The result carries the original parser status and completeness information alongside the M7 decision. `verified` means all expected text units passed. `partial` means some units passed and coverage is incomplete. `pending` means there is no eligible exact text to use yet. `source_only` means the original is available through M5 and this path supplies no exact text evidence. An authorization, source-integrity, or run-integrity error stops the handoff. The default verification caps are 100 MiB of readback and 10,000 units. M6 keeps its independent parser limits.

The record fields `source_id`, `speaker`, and `recorded_at` inside a saved conversation are quoted source data. They do not establish an authenticated identity or event date. An exact range establishes which bytes the source contained. Semantic support, attribution, and confidence are evaluated in later extraction work. No provider, public API route, or graph write was added in Step 1.

## Input-family coverage

- **Conversation and pasted text.** Exact for BOM-free UTF-8 pasted text and `.txt`. Saved conversations use the bounded flat JSON Lines shape with a string `text` and optional string `source_id`, `speaker`, and `recorded_at`. Duplicate keys or authored IDs are held. Escaped text fields are held until their decoded characters can be mapped back to the original bytes. Markdown follows the source-preserving path in this step.
- **Structured records.** JSON Lines with the supported conversation shape can supply exact text. Other JSON Lines shapes, standalone JSON, YAML, and XML need field-specific mappings.
- **Common documents and presentations.** Preserve the original. PDF page and region transforms, document structure, and slide locators need dedicated verification.
- **Tables and spreadsheets.** Preserve the original. Row, sheet, cell, formula, and stored-value positions need dedicated verification.
- **Images, screenshots, and diagrams.** Preserve the original. OCR or layout coordinates need a verified map back to the source image.
- **Audio and voice.** Preserve the original. Transcript time and sample positions need dedicated verification.
- **Video.** Preserve the original. Track and frame times need dedicated verification.
- **Code and project files.** Preserve the original. Relative path, revision, and line positions need dedicated verification.
- **Archives and multi-file uploads.** Preserve the original. Member chains and verified child-to-parent associations need dedicated verification.
- **Web, email, API, and tool results.** Preserve the original. Content transforms, quoted attribution, and structured result paths need dedicated verification.
- **Unknown, malformed, and unsupported inputs.** Preserve the original and carry the applicable pending or source-only outcome. Incomplete supported input may return individually verified siblings while keeping the parent partial.

## Findings and tests

- Luna 6 identified that a caller could submit an internally consistent parse result with an invented parser run. The entry point now obtains the stored M5 receipt and calls M6 itself. Luna checked the updated path and found no remaining actionable issue within this step.
- The encoding tests confirmed that UTF-8 BOM and UTF-16 big-endian JSON Lines can appear complete to M6 even when their offsets are unsuitable. M7 holds those blocks. The UTF-16 little-endian fixture follows M6's existing potential-MP3 route and stays source-only. The first test expected a completed text parse for that fixture. The corrected regression checks the observed unsupported route and requires original-byte preservation with no text evidence. M6 parser code and frozen evaluation artifacts were left as recorded.
- The dedicated Step 1 run passed 58 tests. Tests exercise the real Windows parser on pasted text, `.txt`, saved conversations, SVG, a truncated PDF, and unknown bytes. Additional fault fixtures cover byte and unit limits, authorization, altered digest and source or run identity, invalid encodings, ambiguous JSON fields, repeated text, forged locators, missing blocks, and incorrect order. The surrogate coverage includes a real parser failure and a separately constructed partial handoff that retains a safe sibling.
- The combined run passed 251 tests with zero failures or skips, including the 58 Step 1 tests. It also covered M5 intake, M6 routing and deterministic parsers, and the isolated Windows plain-text, conversation, and JSON Lines runners, including their real timeout and retry controls. Ruff and the Git whitespace check passed for the Step 1 changes.

[Step 2](M7-offline-extraction-validation.md) adds candidate-level byte binding and offline validation. The [M7 closeout](M7-windows-offline-closeout.md) records the full Windows and live local Neo4j results. A live provider, extraction-accuracy evaluation, and richer format mappings remain later work.
