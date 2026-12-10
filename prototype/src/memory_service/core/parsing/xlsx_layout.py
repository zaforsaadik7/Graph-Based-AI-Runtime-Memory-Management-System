"""Read bounded worksheet layout evidence before openpyxl builds dense rows."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

_PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_RELATION = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_MAX_XML_DEPTH = 128
MAX_ROWS, MAX_COLUMNS = 1_048_576, 16_384
_A1 = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_ROW = re.compile(r"[0-9]{1,7}")


@dataclass(frozen=True)
class WorksheetLayout:
    name: str
    state: str
    part: str
    height: int
    width: int
    empty: bool

    @property
    def slots(self) -> int:
        return self.height * self.width


def cell_coordinates(address: str) -> tuple[int, int]:
    match = _A1.fullmatch(address) if isinstance(address, str) else None
    if not match:
        raise ValueError("xlsx_invalid_cell_coordinate")
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - ord("A") + 1
    row = int(match[2])
    if row > MAX_ROWS or column > MAX_COLUMNS:
        raise ValueError("xlsx_invalid_cell_coordinate")
    return row, column


def _xml_nodes(
    archive: ZipFile, part: str, root: str
) -> Iterator[tuple[tuple[str, ...], dict[str, str]]]:
    try:
        with archive.open(part) as source:
            parents = []
            for event, element in ElementTree.iterparse(
                source, events=("start", "end"), forbid_dtd=True
            ):
                if event == "start":
                    if not parents and element.tag != root:
                        raise ValueError("xlsx_unexpected_xml_root")
                    parents.append(element)
                    if len(parents) > _MAX_XML_DEPTH:
                        raise ValueError("xlsx_xml_depth_limit_reached")
                    yield tuple(parent.tag for parent in parents), element.attrib
                else:
                    parents.pop()
                    if parents:
                        parents[-1].remove(element)
                    element.clear()
    except (DefusedXmlException, ParseError) as exc:
        raise ValueError("xlsx_invalid_package_xml") from exc
    except KeyError as exc:
        raise ValueError("xlsx_missing_package_part") from exc


def _relationships(archive: ZipFile, part: str) -> dict[str, tuple[str, str, str]]:
    root = _PACKAGE + "Relationships"
    relationships = {}
    for path, attrs in _xml_nodes(archive, part, root):
        if path == (root, _PACKAGE + "Relationship"):
            identity, kind, target = (attrs.get(key, "") for key in ("Id", "Type", "Target"))
            if not identity or not kind or not target or identity in relationships:
                raise ValueError("xlsx_invalid_package_relationship")
            relationships[identity] = (kind, target, attrs.get("TargetMode", "Internal"))
    return relationships


def _local_part(archive: ZipFile, parent: str, target: str, mode: str) -> str:
    if mode != "Internal" or any(char in target for char in "\\:?#"):
        raise ValueError("xlsx_invalid_worksheet_target")
    if target.startswith("/"):
        part = posixpath.normpath(target[1:])
    else:
        part = posixpath.normpath(posixpath.join(parent, target))
    if part in {".", ".."} or part.startswith(("/", "../")):
        raise ValueError("xlsx_invalid_worksheet_target")
    try:
        member = archive.getinfo(part)
    except KeyError as exc:
        raise ValueError("xlsx_missing_package_part") from exc
    if member.is_dir():
        raise ValueError("xlsx_invalid_worksheet_target")
    return part


def _worksheet_shape(archive: ZipFile, part: str) -> tuple[int, int]:
    sheet_data = (_MAIN + "worksheet", _MAIN + "sheetData")
    row_path = (*sheet_data, _MAIN + "row")
    cell_path = (*row_path, _MAIN + "c")
    seen_data = False
    row, column, height, width = 0, 0, 0, 0
    for path, attrs in _xml_nodes(archive, part, sheet_data[0]):
        if path == sheet_data:
            if seen_data:
                raise ValueError("xlsx_duplicate_sheet_data")
            seen_data = True
        elif path == row_path:
            position = attrs.get("r", str(row + 1))
            if not _ROW.fullmatch(position) or not row < int(position) <= MAX_ROWS:
                raise ValueError("xlsx_invalid_row_coordinate")
            row, column = int(position), 0
        elif path == cell_path:
            address = attrs.get("r")
            cell_row, cell_column = (
                (row, column + 1) if address is None else (cell_coordinates(address))
            )
            if cell_row != row or not column < cell_column <= MAX_COLUMNS:
                raise ValueError("xlsx_invalid_cell_coordinate")
            column = cell_column
            height, width = row, max(width, column)
        elif path[: len(row_path)] == row_path and len(path) == len(cell_path):
            # openpyxl treats all direct children of a row as cell records.
            raise ValueError("xlsx_unexpected_row_child")
        elif path[-1] in {_MAIN + "row", _MAIN + "c"}:
            raise ValueError("xlsx_unexpected_cell_location")
    if not seen_data:
        raise ValueError("xlsx_missing_sheet_data")
    return height, width


def workbook_layout(archive: ZipFile) -> tuple[WorksheetLayout, ...]:
    package_links = _relationships(archive, "_rels/.rels")
    main_parts = [
        (target, mode)
        for kind, target, mode in package_links.values()
        if kind == _RELATION + "/officeDocument"
    ]
    if len(main_parts) != 1:
        raise ValueError("xlsx_invalid_workbook_relationship")
    workbook = _local_part(archive, "", *main_parts[0])
    folder, filename = posixpath.split(workbook)
    relationships = _relationships(archive, posixpath.join(folder, "_rels", filename + ".rels"))
    root = _MAIN + "workbook"
    sheet_path = (root, _MAIN + "sheets", _MAIN + "sheet")
    sheets = []
    seen_names, seen_parts = set(), set()
    for path, attrs in _xml_nodes(archive, workbook, root):
        if path != sheet_path:
            continue
        name, state = attrs.get("name", ""), attrs.get("state", "visible")
        identity = attrs.get("{" + _RELATION + "}id", "")
        if not name or name.casefold() in seen_names or identity not in relationships:
            raise ValueError("xlsx_invalid_worksheet_relationship")
        if state not in {"visible", "hidden", "veryHidden"}:
            raise ValueError("xlsx_invalid_worksheet_state")
        seen_names.add(name.casefold())
        kind, target, mode = relationships[identity]
        part = _local_part(archive, folder, target, mode)
        if part in seen_parts:
            raise ValueError("xlsx_duplicate_worksheet_target")
        seen_parts.add(part)
        if kind == _RELATION + "/chartsheet":
            continue
        if kind != _RELATION + "/worksheet":
            raise ValueError("xlsx_invalid_worksheet_relationship")
        height, width = _worksheet_shape(archive, part)
        sheets.append(WorksheetLayout(name, state, part, height or 1, width or 1, height == 0))
    if not sheets:
        raise ValueError("xlsx_no_regular_worksheets")
    return tuple(sheets)
