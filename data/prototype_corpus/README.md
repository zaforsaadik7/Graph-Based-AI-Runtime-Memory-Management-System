# Synthetic Graph-Memory Parser Corpus

This is a deterministic, fictional prototype fixture. It contains no real people or company records. Start with `manifest.json`; reference claims and queries are in `gold_memory_facts.json` and `gold_queries.json`. Graph routing and test-gated modules are specified in their own fixtures. Original input payloads are under `sources/`.

**Status:** The user approved this corpus for prototype integration and error discovery. Its gold labels remain drafts and require human review before they support accuracy scoring. The [M6 verification summary](../../docs/implementation/modules/M6-input-family-parser-routing.md#recorded-prototype-evidence) describes the source-verified subset used for the six local parsing batches. Unsupported payloads are retained as test inputs and must preserve their source without inferred facts.

The fixtures intentionally contain distinct scopes, overlapping names, temporal changes, plan/completion differences, an `UPDATES` chain, an `EXTENDS` relation, an unapproved proposal, approximate quantities, a backdated ownership correction, and source types with different provenance locations. See `COVERAGE_AUDIT.md` for coverage limits.

## Rebuild on this Windows environment

Install PyMuPDF and openpyxl before running `build_corpus.py`; both are required to create all declared fixture families. The generator now stops with an explicit incomplete-build error if a required payload is missing or empty, rather than writing a complete-looking manifest with null payload hashes. It regenerates source fixtures, `manifest.json`, and `gold_source_annotations.json`, but does not rewrite this approval/status README or `COVERAGE_AUDIT.md`. After regeneration, inspect the changed files and refresh the audit manifest deliberately.

On Windows, run `build_audio.ps1` first. The multi-speaker WAV requires two distinct installed Windows speech voices; the script stops with the available voice list if it cannot provide them, rather than creating a misleading one-voice fixture. Voice identities are written to `sources/media/fieldnote_two_speakers.voice_metadata.json`. Audio bytes may vary by voice installation. The currently stored WAV predates this identity record, so its two-voice distinction is unverified until regenerated; do not score speaker separation from it. Expected text and attribution limits are in `gold_source_annotations.json`.
