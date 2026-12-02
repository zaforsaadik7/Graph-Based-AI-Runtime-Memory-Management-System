# Build record — Current full architecture diagrams

**Source:** main_architecture_diagrams.tex  
**Generated PDF:** main_architecture_diagrams.pdf  
**Canonical architecture:** 06_main_architecture.md  
**Build date:** 2026-12-02  
**Compiler:** Tectonic 0.17.0+20260731 (bundled Codex runtime)

From the workspace root, run:

    tectonic --keep-logs --keep-intermediates --outdir output/pdf output/pdf/main_architecture_diagrams.tex

The five-page A3 landscape PDF was rendered to PNG pages and all five pages were visually inspected. A clean build to a separate directory produced the same five-page count and identical extracted text on every page. Its PDF byte hash differs from the primary build because generated PDF metadata varies between runs. Tectonic reported a Fontconfig initialization warning and two underfull-box layout warnings; no missing glyphs, clipped content, or overlapping boxes were found.
