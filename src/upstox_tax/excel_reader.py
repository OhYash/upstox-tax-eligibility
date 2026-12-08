"""Lightweight, zero-dependency .xlsx workbook reader using Python stdlib."""

from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"main": MAIN_NS, "r": REL_NS}


@dataclass(frozen=True)
class WorksheetData:
    """Raw 2D table representation of an Excel worksheet."""

    name: str
    rows: list[list[str]]


def _col_ref_to_index(cell_ref: str) -> int:
    col_part = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in col_part:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(idx - 1, 0)


def _read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    t_tag = f"{{{MAIN_NS}}}t"
    for si in root.findall("main:si", NS):
        strings.append("".join(t.text or "" for t in si.iter(t_tag)))
    return strings


def _extract_cell_text(cell: ET.Element, shared_strings: list[str]) -> str:
    ctype = cell.attrib.get("t", "")
    v = cell.find("main:v", NS)
    is_elem = cell.find("main:is", NS)

    if ctype == "s" and v is not None and v.text is not None:
        idx = int(v.text)
        return shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
    if ctype == "inlineStr" and is_elem is not None:
        t_tag = f"{{{MAIN_NS}}}t"
        return "".join(t.text or "" for t in is_elem.iter(t_tag))
    if ctype == "b" and v is not None and v.text is not None:
        return "TRUE" if v.text == "1" else "FALSE"
    if v is not None and v.text is not None:
        return v.text
    return ""


def read_xlsx_sheets(path: str | Path) -> list[WorksheetData]:
    """Read all worksheets from an .xlsx workbook into dense string rows."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Excel file not found: {file_path}")

    with zipfile.ZipFile(file_path, "r") as zf:
        shared_strings = _read_shared_strings(zf)
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}

        sheets: list[WorksheetData] = []
        for sheet_elem in wb_root.findall(".//main:sheet", NS):
            name = sheet_elem.attrib.get("name", "Sheet")
            rid = sheet_elem.attrib.get(f"{{{REL_NS}}}id", "")
            target = rel_map.get(rid, "").lstrip("/")
            if not target:
                continue
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            if target not in zf.namelist():
                continue

            s_root = ET.fromstring(zf.read(target))
            parsed_rows: list[list[str]] = []
            last_row_num = 0
            for row_elem in s_root.findall(".//main:sheetData/main:row", NS):
                row_num_raw = row_elem.attrib.get("r")
                row_num = int(row_num_raw) if row_num_raw and row_num_raw.isdigit() else last_row_num + 1
                while last_row_num + 1 < row_num:
                    parsed_rows.append([])
                    last_row_num += 1
                last_row_num = row_num

                row_cells: dict[int, str] = {}
                max_col = -1
                for idx_fallback, cell in enumerate(row_elem.findall("main:c", NS)):
                    ref = cell.attrib.get("r", "")
                    col_idx = _col_ref_to_index(ref) if ref else idx_fallback
                    val = _extract_cell_text(cell, shared_strings)
                    row_cells[col_idx] = val
                    if col_idx > max_col:
                        max_col = col_idx

                row_list = [""] * (max_col + 1)
                for col_idx, val in row_cells.items():
                    row_list[col_idx] = val
                parsed_rows.append(row_list)

            sheets.append(WorksheetData(name=name, rows=parsed_rows))
        return sheets
