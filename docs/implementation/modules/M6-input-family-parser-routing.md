# M6 Windows parser routing

M6 is complete for the Windows prototype with provisional parser routes. It reads authorized, immutable source bytes through M5 and returns source-linked parse blocks, status, warnings, and coverage. M7 owns semantic extraction and checks evidence against the source preserved by M5. See the [M7 closeout](M7-windows-offline-closeout.md). M6 adds an internal service and keeps the public API at `GET /health`.

## Default routing and evaluation candidates

- The installed document extra enables local PDF, Office, spreadsheet, and image metadata routes. The default registry also handles conversation/text, structured records, delimited tables, saved email and HTML, code without execution, and bounded archives. Unsupported inputs retain their original bytes and an explicit status. The verified development setup exposed 34 default registry entries.
- Windows parser work runs in a restricted AppContainer with a time limit, memory limit, bounded output, and bounded concurrency. Other platforms require a validated isolation provider before they can run this path.
- Tree-sitter, DocVortex, Docling, Unstructured, PP-OCRv6 Small, Silero VAD, and Whisper have evaluation-specific profiles. The default registry leaves audio and video parsing disabled. PyAV is an explicit local opt-in for media evaluation. Model weights, third-party wheels, and bundled FFmpeg binaries are distributed through their respective upstream channels and are absent from this release.

## Running the public checkout

Follow [prototype setup](../../../prototype/README.md) for locked dependencies and the configured local Neo4j test runner. The public regression suite includes small engineering fixtures and generated controls. Optional evaluator tests depend on local provisioning. The original exploratory runs used a separate internal corpus, reviewed references, and environment pins. Their frozen replay is available only in the research workspace.

## Recorded prototype evidence

The internal closeout run collected 1,859 Windows tests with live Neo4j Community 5.26.34. It recorded 1,858 passes, one strict expected Whisper Bangla failure, and zero unexpected failures or ordinary skips. Both real Windows video timeout and retry tests passed. The two local, same-version Neo4j restore exercises passed and provide prototype recovery evidence. These totals describe that internal snapshot.

The six internal exploratory batches covered 20 eligible source–task rows across safe fallback, ordered upload, printed-image OCR, scanned-PDF OCR, video track inventory, and sampled-frame coverage. The scanned-PDF run matched all five raster text regions and reported one missing space. The video runs matched all six track identities and codecs. The two-second frame schedule covered all eight target times and captured two of three reviewed events. These small, synthetic results describe the tested cases. Broader comparisons, independently adjudicated references, sealed evaluation, and final parser selection remain research work.
