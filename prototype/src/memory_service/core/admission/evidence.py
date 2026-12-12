"""Bind M7 evidence to the authorized original bytes used for admission."""

from memory_service.core.contracts import Locator, SourceItem
from memory_service.core.extraction.candidates import BoundCitation
from memory_service.core.extraction.evidence import EVIDENCE_SELECTOR_VERSION, VerifiedText
from memory_service.core.extraction.service import ExtractionReport


def _byte_range(locator: Locator, data: bytes, text: str) -> bool:
    start = locator.coordinates.get("byte_start")
    end = locator.coordinates.get("byte_end")
    try:
        encoded = text.encode("utf-8")
        return (
            type(start) is int
            and type(end) is int
            and 0 <= start < end <= len(data)
            and end - start == len(encoded)
            and data[start:end] == encoded
        )
    except UnicodeEncodeError:
        return False


def verified_units(
    report: ExtractionReport, source: SourceItem, data: bytes
) -> dict[str, VerifiedText] | None:
    evidence = report.evidence
    run = evidence.parser_run
    if (
        not evidence.source_bytes_verified
        or (evidence.source_id, evidence.scope_id, evidence.source_digest)
        != (source.source_id, source.scope_id, source.content_digest)
        or run.source_id != source.source_id
        or len(set(run.output_ids)) != len(run.output_ids)
    ):
        return None
    block_ids = {block.block_id for block in evidence.blocks}
    unit_ids = {block.unit_id for block in evidence.blocks}
    if (
        len(block_ids) != len(evidence.blocks)
        or len(unit_ids) != len(evidence.blocks)
        or not block_ids.issubset(run.output_ids)
        or (
            evidence.status in {"verified", "partial"}
            and report.recovery_operation_id is None
            and tuple(block.block_id for block in evidence.blocks) != run.output_ids
        )
    ):
        return None
    units = {}
    for block in evidence.blocks:
        unit = block.evidence
        if unit is None:
            if evidence.status == "verified":
                return None
            continue
        if (
            unit.selector_version != EVIDENCE_SELECTOR_VERSION
            or unit.locator.kind not in {"source_byte_range", "jsonl_text_byte_range"}
            or not _byte_range(unit.locator, data, unit.text)
        ):
            return None
        if unit.locator.kind == "source_byte_range" and (
            unit.locator.coordinates["byte_start"] != 0
            or unit.locator.coordinates["byte_end"] != len(data)
        ):
            return None
        units[block.unit_id] = unit
    return units


def citations_match(
    citations: tuple[BoundCitation, ...], units: dict[str, VerifiedText], data: bytes
) -> bool:
    if len({item.citation_id for item in citations}) != len(citations):
        return False
    for citation in citations:
        unit = units.get(citation.unit_id)
        if (
            unit is None
            or citation.selector_version != unit.selector_version
            or citation.locator.kind != unit.locator.kind
            or not _byte_range(citation.locator, data, citation.quote)
        ):
            return False
        coordinates = citation.locator.coordinates
        original = unit.locator.coordinates
        if not (
            original["byte_start"] <= coordinates["byte_start"]
            and coordinates["byte_end"] <= original["byte_end"]
            and coordinates
            == {
                **original,
                "byte_start": coordinates["byte_start"],
                "byte_end": coordinates["byte_end"],
            }
        ):
            return False
    return True
