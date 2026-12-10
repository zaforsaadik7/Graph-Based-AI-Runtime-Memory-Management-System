"""Content-first family detection; metadata and suffixes are secondary hints."""

from __future__ import annotations

import json
import re
import zipfile
from io import BytesIO
from pathlib import PurePosixPath

from memory_service.core.parsing.models import Detection, InputFamily

_TEXT_SUFFIXES = {
    ".txt": InputFamily.CONVERSATION,
    ".md": InputFamily.CONVERSATION,
    ".markdown": InputFamily.CONVERSATION,
    ".py": InputFamily.CODE,
    ".js": InputFamily.CODE,
    ".ts": InputFamily.CODE,
    ".java": InputFamily.CODE,
    ".c": InputFamily.CODE,
    ".cpp": InputFamily.CODE,
    ".h": InputFamily.CODE,
    ".go": InputFamily.CODE,
    ".rs": InputFamily.CODE,
    ".sql": InputFamily.CODE,
    ".yaml": InputFamily.STRUCTURED,
    ".yml": InputFamily.STRUCTURED,
    ".xml": InputFamily.STRUCTURED,
    ".json": InputFamily.STRUCTURED,
    ".csv": InputFamily.TABLE,
    ".tsv": InputFamily.TABLE,
    ".html": InputFamily.WEB_EMAIL,
    ".htm": InputFamily.WEB_EMAIL,
    ".eml": InputFamily.WEB_EMAIL,
    ".log": InputFamily.CODE,
}


def _source_filename(metadata: dict[str, object]) -> str | None:
    for key in ("filename", "file_name", "original_filename", "name"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _zip_subtype(data: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            names = set(archive.namelist())
            if "[Content_Types].xml" in names:
                if any(name.startswith("word/") for name in names):
                    return "docx"
                if any(name.startswith("ppt/") for name in names):
                    return "pptx"
                if any(name.startswith("xl/") for name in names):
                    return "xlsx"
            return "zip"
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return "zip_malformed"


def _text_detection(
    text: str, suffix: str | None
) -> tuple[InputFamily, str, float, tuple[str, ...]]:
    stripped = text.lstrip("\ufeff\x00 \t\r\n")
    lowered = stripped[:512].lower()
    if re.match(r"<svg(?:\s|>)", lowered):
        return InputFamily.IMAGE, "svg", 0.98, ("svg_root_signature",)
    if lowered.startswith("<!doctype html") or re.search(r"<html(?:\s|>)", lowered):
        return InputFamily.WEB_EMAIL, "html", 0.99, ("html_root_signature",)
    if stripped.startswith("<?xml") or re.match(r"<[A-Za-z_:][\w:.-]*(?:\s|>)", stripped):
        return InputFamily.STRUCTURED, "xml", 0.95, ("xml_markup",)
    if stripped.startswith(("{", "[")):
        if suffix in {".jsonl", ".ndjson"}:
            return InputFamily.STRUCTURED, "jsonl", 0.9, ("jsonl_extension_hint",)
        try:
            json.loads(stripped)
            return InputFamily.STRUCTURED, "json", 0.99, ("valid_json",)
        except (json.JSONDecodeError, RecursionError):
            if suffix in {".json", ".jsonl"}:
                return InputFamily.STRUCTURED, "json_malformed", 0.8, ("json_like_prefix",)
    if re.search(r"(?m)^\s*(From|To|Subject|Date):\s+", text[:4096]) and "\n\n" in text:
        return InputFamily.WEB_EMAIL, "email", 0.9, ("email_headers",)
    if suffix in {".yaml", ".yml"}:
        return InputFamily.STRUCTURED, "yaml", 0.85, ("yaml_extension_hint",)
    if suffix in {".jsonl", ".ndjson"}:
        return InputFamily.STRUCTURED, "jsonl", 0.85, ("jsonl_extension_hint",)
    if suffix == ".csv":
        return InputFamily.TABLE, "csv", 0.85, ("csv_extension_hint",)
    if suffix == ".tsv":
        return InputFamily.TABLE, "tsv", 0.85, ("tsv_extension_hint",)
    if suffix in {".html", ".htm"}:
        return InputFamily.WEB_EMAIL, "html", 0.8, ("html_extension_hint",)
    if suffix == ".eml":
        return InputFamily.WEB_EMAIL, "email", 0.85, ("email_extension_hint",)
    if suffix in {".md", ".markdown"}:
        return InputFamily.CONVERSATION, "markdown", 0.85, ("markdown_extension_hint",)
    if suffix in _TEXT_SUFFIXES:
        family = _TEXT_SUFFIXES[suffix]
        return family, suffix.lstrip("."), 0.8, ("text_extension_hint",)
    if not text.strip():
        return InputFamily.UNKNOWN, "empty_text", 0.0, ("empty_content",)
    return InputFamily.CONVERSATION, "plain_text", 0.7, ("valid_utf8_text",)


def detect_input(
    data: bytes, *, declared_media_type: str, source_metadata: dict[str, object]
) -> Detection:
    """Classify input bytes, retaining conflicts and treating declarations as hints."""
    filename = _source_filename(source_metadata)
    suffix = PurePosixPath(filename).suffix.lower() if filename else None
    declared = declared_media_type.split(";", 1)[0].strip().lower()
    evidence: list[str] = []
    warnings: list[str] = []

    if not data:
        return Detection(
            family=InputFamily.UNKNOWN,
            subtype="empty",
            confidence=0.0,
            evidence=("empty_source",),
            warnings=("source_contains_no_bytes",),
            supported=False,
        )

    family: InputFamily
    subtype: str
    confidence: float

    if data.startswith(b"%PDF-"):
        family, subtype, confidence = InputFamily.PDF, "pdf", 1.0
        evidence.append("pdf_signature")
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        family, subtype, confidence = InputFamily.IMAGE, "png", 1.0
        evidence.append("png_signature")
    elif _valid_bmp_header(data):
        family, subtype, confidence = InputFamily.IMAGE, "bmp", 0.98
        evidence.append("bmp_signature")
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        family, subtype, confidence = InputFamily.IMAGE, "webp", 1.0
        evidence.append("webp_riff_signature")
    elif data.startswith(b"\xff\xd8\xff"):
        family, subtype, confidence = InputFamily.IMAGE, "jpeg", 1.0
        evidence.append("jpeg_signature")
    elif data.startswith((b"GIF87a", b"GIF89a")):
        family, subtype, confidence = InputFamily.IMAGE, "gif", 1.0
        evidence.append("gif_signature")
    elif data.startswith((b"II*\x00", b"MM\x00*")):
        family, subtype, confidence = InputFamily.IMAGE, "tiff", 1.0
        evidence.append("tiff_signature")
    elif data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WAVE":
        family, subtype, confidence = InputFamily.AUDIO, "wav", 1.0
        evidence.append("riff_wave_signature")
    elif data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"AVI ":
        family, subtype, confidence = InputFamily.VIDEO, "avi", 1.0
        evidence.append("riff_avi_signature")
    elif data.startswith(b"fLaC"):
        family, subtype, confidence = InputFamily.AUDIO, "flac", 1.0
        evidence.append("flac_signature")
    elif data.startswith(b"OggS"):
        family, subtype, confidence = InputFamily.AUDIO, "ogg", 0.98
        evidence.append("ogg_container_signature")
    elif data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        family, subtype, confidence = InputFamily.AUDIO, "mp3", 0.95
        evidence.append("mp3_frame_or_id3_signature")
    elif len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12].lower()
        if brand in {b"m4a ", b"m4b ", b"f4a ", b"f4b "}:
            family, subtype, confidence = InputFamily.AUDIO, "m4a", 0.99
            evidence.append("iso_bmff_audio_brand")
        else:
            family, subtype, confidence = InputFamily.VIDEO, "mp4", 0.99
            evidence.append("iso_bmff_ftyp_signature")
    elif data.startswith(b"\x1a\x45\xdf\xa3"):
        family = InputFamily.VIDEO
        subtype = suffix.lstrip(".") if suffix in {".webm", ".mkv"} else "matroska"
        confidence = 0.98
        evidence.append("matroska_ebml_signature")
    elif data.startswith(b"\x1f\x8b"):
        family, subtype, confidence = InputFamily.ARCHIVE, "gzip", 0.98
        evidence.append("gzip_signature")
    elif len(data) >= 262 and data[257:262] == b"ustar":
        family, subtype, confidence = InputFamily.ARCHIVE, "tar", 0.99
        evidence.append("tar_ustar_signature")
    elif data.startswith(b"PK\x03\x04"):
        subtype = _zip_subtype(data)
        family = {
            "docx": InputFamily.DOCUMENT,
            "pptx": InputFamily.DOCUMENT,
            "xlsx": InputFamily.TABLE,
            "zip": InputFamily.ARCHIVE,
            "zip_malformed": InputFamily.UNKNOWN,
        }[subtype]
        confidence = 0.99
        evidence.append("zip_container_signature")
    else:
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            if data.startswith((b"\xff\xfe", b"\xfe\xff")):
                try:
                    text = data.decode("utf-16", errors="strict")
                    evidence.append("utf16_bom")
                except UnicodeDecodeError:
                    text = ""
            else:
                text = ""
        if text:
            family, subtype, confidence, text_evidence = _text_detection(text, suffix)
            evidence.extend(text_evidence)
            yaml_media_types = {"application/yaml", "text/yaml", "application/x-yaml"}
            if subtype == "plain_text" and declared in yaml_media_types:
                family, subtype, confidence = InputFamily.STRUCTURED, "yaml", 0.72
                evidence.append("declared_yaml_media_type_hint")
        elif suffix == ".svg" and b"<svg" in data[:4096].lower():
            family, subtype, confidence = InputFamily.IMAGE, "svg", 0.9
            evidence.append("svg_root_signature")
        else:
            family, subtype, confidence = InputFamily.UNKNOWN, "binary", 0.0
            evidence.append("unrecognized_binary")

    if suffix and subtype not in {"zip_malformed"}:
        expected = _TEXT_SUFFIXES.get(suffix)
        suffix_family = expected
        if suffix == ".pdf":
            suffix_family = InputFamily.PDF
        elif suffix in {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".svg", ".bmp", ".webp"}:
            suffix_family = InputFamily.IMAGE
        elif suffix in {".wav", ".mp3", ".m4a", ".flac", ".ogg"}:
            suffix_family = InputFamily.AUDIO
        elif suffix in {".mp4", ".avi", ".mov", ".mkv", ".webm"}:
            suffix_family = InputFamily.VIDEO
        elif suffix in {".docx", ".pptx"}:
            suffix_family = InputFamily.DOCUMENT
        elif suffix == ".xlsx":
            suffix_family = InputFamily.TABLE
        elif suffix in {".zip", ".tar", ".tgz", ".gz"}:
            suffix_family = InputFamily.ARCHIVE
        if suffix_family is not None and suffix_family != family:
            warnings.append("filename_extension_conflicts_with_detected_content")

    if declared not in {"", "unknown", "application/octet-stream"}:
        type_family = _media_type_family(declared)
        if type_family is not None and type_family != family:
            warnings.append("declared_media_type_conflicts_with_detected_content")
        else:
            evidence.append("declared_media_type_agrees_or_is_generic")

    return Detection(
        family=family,
        subtype=subtype,
        confidence=confidence,
        evidence=tuple(evidence),
        warnings=tuple(warnings),
        supported=family != InputFamily.UNKNOWN,
    )


def _media_type_family(media_type: str) -> InputFamily | None:
    if media_type in {"text/csv", "text/tab-separated-values"}:
        return InputFamily.TABLE
    if media_type.startswith(("text/html", "message/rfc822")):
        return InputFamily.WEB_EMAIL
    if media_type.startswith(("text/",)):
        return InputFamily.CONVERSATION
    if media_type in {"application/json", "application/xml", "text/xml", "application/yaml"}:
        return InputFamily.STRUCTURED
    if media_type == "application/pdf":
        return InputFamily.PDF
    if media_type.startswith("image/"):
        return InputFamily.IMAGE
    if media_type.startswith("audio/"):
        return InputFamily.AUDIO
    if media_type.startswith("video/"):
        return InputFamily.VIDEO
    if media_type in {"application/zip", "application/x-tar", "application/gzip"}:
        return InputFamily.ARCHIVE
    if media_type in {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}:
        return InputFamily.DOCUMENT
    if media_type in {"application/vnd.openxmlformats-officedocument.presentationml.presentation"}:
        return InputFamily.DOCUMENT
    if media_type in {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}:
        return InputFamily.TABLE
    return None


def _valid_bmp_header(data: bytes) -> bool:
    if len(data) < 14 or not data.startswith(b"BM"):
        return False
    declared_size = int.from_bytes(data[2:6], "little")
    pixel_offset = int.from_bytes(data[10:14], "little")
    return 14 <= declared_size <= len(data) and 14 <= pixel_offset <= declared_size
