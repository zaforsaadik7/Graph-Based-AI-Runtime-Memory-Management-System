# Prototype runtime setup

This package implements the approved graph-based runtime memory architecture in modules. M5 provides authorized durable intake and an `IntakeReceipt`. M6 provides provisional Windows parser routing with deterministic text and structured parsing, local PDF/Office and image metadata parsing, non-executing code parsing, and bounded archive-member routing. Optional OCR, speech, and PyAV routes have local evaluation scopes. All six exploratory batches have run. M7 verifies original-source evidence and validates scripted extraction with bounded offline recovery. M8 provides scoped candidate search, offline identity decisions, and read-only correction previews. M9 provides read-only evidence-gated write admission (evidence/authorship/lifecycle gates, bounded semantic snapshot and history proposals, and provisional deterministic shadow-only rubric evaluation with P-14/P-10.1/P-09 shadow-log controls; enforced rubric mode and LLM utility calls remain deferred pending P-15 calibration). M10 atomic materialization and durable outbox is next. Live provider evaluation, richer live identity metadata, retrieval, graph materialization, and TERRA integration remain future work. [M6 scope and verification](../docs/implementation/modules/M6-input-family-parser-routing.md) · [M7 closeout](../docs/implementation/modules/M7-windows-offline-closeout.md) · [M8 closeout](../docs/implementation/modules/M8-windows-closeout.md) · [M9 closeout](../docs/implementation/modules/M9-windows-closeout.md) · [M9 implementation report](../docs/implementation/modules/M9-evidence-gated-write-admission.md)

## Prerequisites

- Windows x64 with the AppContainer worker available
- Python 3.12.16
- `uv`
- Neo4j Community Edition 5.26.34
- Azul Zulu JDK 21.0.13.1
- Maven 3.9.16 (on `PATH`) for the pinned Liquibase migration runner

The official archives are not stored in Git. Their SHA-256 values are recorded in `../docs/implementation/modules/M1-runtime-setup.md` and must be checked when downloading them.

## Python environment

From the `prototype` directory:

```powershell
uv sync --locked --all-groups --extra m6-documents
uv run --no-sync pytest
uv run --no-sync ruff check src tests scripts
```

Optional M6 document and media adapters are pinned separately. The `m6-video` extra uses PyAV wheels with bundled FFmpeg; the current build list includes x264 and an [upstream PyAV issue](https://github.com/PyAV-Org/PyAV/issues/2270) records a GPL licensing concern. Review the exact wheel terms before using or redistributing the optional bundle. Even when installed, PyAV routes are disabled in the default registry and require explicit `include_pyav_media=True` after review. The base install continues to provide safe source preservation and deterministic text parsing without these optional packages.

On Windows x64, `./scripts/prepare-m6-parser-candidate.ps1 -Candidate docling-parse` provisions the separate embedded-PDF evaluation worker. Use `-Candidate tree-sitter-python` to provision Tree-sitter for Python evaluation. Both commands use the pinned prototype Python 3.12.16 interpreter and a separate AppContainer profile and package directory per candidate. Normal intake keeps the existing PDF and Python routes.

For Unstructured embedded-PDF evaluation, use `./scripts/prepare-m6-parser-candidate.ps1 -Candidate unstructured-pdf -WheelDirectory <verified-wheel-directory>`.

For DocVortex native PDF evaluation, use `./scripts/prepare-m6-parser-candidate.ps1 -Candidate docvortex-native-pdf`. Add `-WheelDirectory <verified-wheel-directory>` for installation without an index. The application-only entry point `ParserService.evaluate_docvortex_source` reads the authorized M5 receipt and creates a separate evaluation run. Ordinary PDF intake uses `pdfplumber`.

For PP-OCRv6 Small evaluation, stage the exact files listed in the [model lock](config/m6-ppocr-v6-small-models.json) in its two named subdirectories. Run `./scripts/prepare-m6-parser-candidate.ps1 -Candidate ppocr-v6-small -ModelDirectory <verified-model-directory>`. The installer checks or creates the dedicated worker environment. The internal `ParserService.evaluate_ppocr_source` entry point requires an authorized M5 receipt and a reviewer-supplied `evaluation_language="en"`. It records a separate evaluation result for printed PNG/JPEG and eligible raster PDF pages.

For Whisper Base CPU evaluation, stage the verified `whisper-base/ggml-base.bin` according to the [model lock](config/m6-whisper-base-cpu-models.json), then run `./scripts/prepare-m6-parser-candidate.ps1 -Candidate whisper-base-cpu -ModelDirectory <verified-model-directory>`. The internal `ParserService.evaluate_whisper_source` entry point takes an authorized M5 receipt and a trusted `en` or `bn` evaluation label. Output is unverified and source-bound. Bangla remains diagnostic for this checkpoint.

For Silero VAD v6.2.3 evaluation, stage the ONNX model and its license in the `silero-vad` subdirectory defined by the [model lock](config/m6-silero-vad-6-2-3-models.json). Run `./scripts/prepare-m6-parser-candidate.ps1 -Candidate silero-vad-6-2-3 -ModelDirectory <verified-model-directory>`. The internal `ParserService.evaluate_silero_source` entry point takes an authorized M5 receipt and returns a separate result containing speech scores and original-sample ranges for eligible mono 16-bit PCM WAV at 16 or 22.05 kHz.

Run the local API with `uv run memory-service`. It binds to `127.0.0.1` only. `GET /health` confirms that the HTTP process responds and does not contact Neo4j or an external model.

## M4–M5 Neo4j storage and migrations

Migrations are an explicit operator command; the app does not apply schema changes during startup. From `prototype/`, with local Neo4j running and `.env` filled:

```powershell
# Preview the migration plan
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run-migrations.ps1 -DryRun

# Apply approved, checksummed changes
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run-migrations.ps1
```

The migration runner rejects non-loopback Bolt endpoints and uses Liquibase Core and the Neo4j plugin pinned to 5.0.4. The reviewed cleanup command permits local Bolt or a verified TLS Bolt/Neo4j+S endpoint without embedded credentials. Do not edit a changeset after it has been applied; add a new changeset instead. To clear a stale Liquibase lock, first establish that no migration is active, then use `-ReleaseStaleLock -NoActiveMigrationConfirmed`. The switch is an explicit operator assertion, not an automated lock timeout.

## M5 durable source intake

For local mode, set `SOURCE_STORE_BACKEND=file` and `SOURCE_STORE_ROOT` to a directory outside this repository. For shared mode, set `SOURCE_STORE_BACKEND=s3`, `SOURCE_STORE_BUCKET`, and `SOURCE_STORE_STAGING_ROOT` (a local directory outside this repository on each worker). The bucket must have versioning enabled. AWS credentials use the standard SDK credential chain. `SOURCE_STORE_MAX_BYTES` defaults to 100 MiB; the current single-request S3 adapter supports up to 5 GiB. The adapter streams input in bounded chunks, stores exact bytes under a scope-isolated SHA-256 content address, and verifies the object when it is read. It then registers the `SourceItem` metadata and `IntakeReceipt` in the same Neo4j transaction that holds a shared per-payload lifecycle lock. Reusing the same key for the same caller and request returns the existing receipt; reusing it for a different source, scope, media type, provenance, or metadata is rejected. The receipt reserves a processing-run ID; M6 creates an actual parser `ProcessingRun` when processing starts.

Neo4j and blob storage do not share one transaction, so a failed Neo4j registration can leave an unreferenced blob. M5 includes an explicit plan/review/apply reconciliation command that checks Neo4j references while holding the same database lock as intake. S3 cleanup records and removes the exact reviewed object version, so an older delayed cleanup cannot remove a later re-upload. First create and review a manifest, then apply that exact manifest:

```powershell
. .\scripts\load-local-env.ps1
uv run python .\scripts\reconcile-source-store.py plan
# Copy the manifest filename printed by the plan command into this command.
uv run python .\scripts\reconcile-source-store.py apply cleanup-PASTE-PLAN-FILENAME.json
```

The plan command writes a candidate manifest under the configured store's `.cleanup-plans` directory and never deletes source objects. Review the listed opaque references before applying that exact manifest. Apply rechecks references in the lock-holding Neo4j transaction and skips objects that became referenced, changed identity, or disappeared. S3 manifests can be applied by another worker using the same endpoint, bucket, and prefix; worker-local staging entries are bound to their originating staging store and safely skipped elsewhere. Run the plan/apply commands on each worker to clear its local abandoned staging files. Cleanup is operator-invoked, not run automatically at service startup. This design does not use file timestamps or system-clock time to decide whether deletion is allowed. Windows publication uses a no-replace write-through move when supported by the local filesystem. Process-crash tests cover staging, publication, and committed intake with a lost response; no universal physical power-loss guarantee is claimed.

The Neo4j changeset `m5-002-source-reference-index` indexes `SourceItem.payload_ref` for reconciliation checks. The additive changeset `m5-003-payload-lifecycle-guard` ensures each shared payload has one lock record. The focused integration test confirms the exact reference query uses an index seek. To measure local lookup latency at increasing fixture sizes, load the local environment and run `python scripts/benchmark-source-reference-lookup.py`; it only permits a loopback Bolt endpoint and removes its uniquely prefixed fixture nodes when it finishes.

For the full test suite, including the live Neo4j integration tests, start the configured local Neo4j
server and run this from `prototype/`:

```powershell
$env:UV_NO_SYNC = '1'
.\scripts\run-full-tests.ps1
```

These commands run the tests shipped in this checkout. Optional candidate and media checks depend on their documented local prerequisites. The six frozen research replays require the local reference corpus. Windows AppContainer profiles are tied to the checkout that created them. Use a fresh Windows account for a parallel checkout when the existing profile must stay available.

The full-suite command loads `prototype/.env`, rejects non-loopback database addresses, performs the disposable
Neo4j connectivity and rollback check, and then runs pytest. It stops before pytest if the database is
unavailable, so the M4/M5 database tests cannot silently skip in the documented full-suite run. A plain
`uv run pytest` remains useful for fast unit checks and may skip database integration tests when
`NEO4J_PASSWORD` is not loaded.

## Local Neo4j

1. Download the verified JDK and Neo4j Community ZIP archives from the official URLs listed in the M1 module record.
2. Extract them beneath `%LOCALAPPDATA%\GraphMemoryRuntime\tools\`.
3. Copy `.env.example` to `.env`. Fill `JAVA_HOME`, `NEO4J_HOME`, `NEO4J_DATA_DIR`, and `NEO4J_LOG_DIR` with local paths. Set a unique strong `NEO4J_PASSWORD`. Do not commit `.env`.
4. Run `scripts/initialize-neo4j.ps1` once, before the first database start.
5. Run `scripts/start-neo4j.ps1` in a PowerShell window and leave it open while using the database. It runs Neo4j in the foreground and binds Bolt and HTTP to loopback only. Stop with Ctrl+C.
6. In another PowerShell window, enter the `prototype` directory and run `uv run python scripts/neo4j-connectivity-check.py`. The check writes a random disposable node inside a transaction, reads it, rolls the transaction back, and verifies that no test node remains.

Neo4j data, logs, Java, Neo4j binaries, and credentials stay outside version control. Migration source files are tracked under `migrations/`; generated Maven output and database state remain local/ignored.
