"""Read the two tabular sheets of the organizer's v5 workbook."""

from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def _text(element):
    return "".join(node.text or "" for node in element.iterfind(".//{*}t"))


def _read_rows(archive, target, shared_strings, columns, optional_columns):
    sheet = ET.fromstring(archive.read(target))
    headers = {}
    for index, row in enumerate(sheet.iterfind("./{*}sheetData/{*}row")):
        cells = {}
        for cell in row.iterfind("{*}c"):
            column = cell.attrib["r"].rstrip("0123456789")
            value = cell.findtext("{*}v")
            if cell.get("t") == "s" and value is not None:
                value = shared_strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = _text(cell)
            cells[column] = value
        if index == 0:
            headers = {value: column for column, value in cells.items()}
            missing = set(columns) - headers.keys()
            if missing:
                raise ValueError(f"Required XLSX columns missing: {', '.join(sorted(missing))}")
        elif any(value is not None and value != "" for value in cells.values()):
            yield {name: cells.get(headers.get(name)) or "" for name in (*columns, *optional_columns)}
    if not headers:
        raise ValueError("XLSX sheet is missing its header row")


def read_workbook(path, sheets, *, optional_columns=None):
    """Return selected rows keyed by column names, including sparse cell references."""
    with ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {node.attrib["Id"]: node.attrib["Target"] for node in relationships}
        sheet_targets = {}
        for sheet in workbook.iterfind("./{*}sheets/{*}sheet"):
            relation = next(value for name, value in sheet.attrib.items() if name.endswith("}id"))
            target = targets[relation]
            sheet_targets[sheet.attrib["name"]] = (
                target.lstrip("/") if target.startswith("/") else str(PurePosixPath("xl") / target)
            )

        shared_strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared_strings = [_text(node) for node in shared.iterfind("{*}si")]

        result = {}
        for name, columns in sheets.items():
            if name not in sheet_targets:
                raise ValueError(f"Required XLSX sheet missing: {name}")
            optional = (optional_columns or {}).get(name, ())
            result[name] = list(_read_rows(archive, sheet_targets[name], shared_strings, columns, optional))
        return result
