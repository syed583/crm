"""A tiny reader and writer for .xlsx files, with the standard library only (no new package on the server).

read_cells(path) gives every cell of the first sheet as {"A1": {"v": value, "f": formula or None, "t": "n"|"s"|"b"|"e"}}; numbers come back as Decimal,
text as str, so a text "00" is told apart from a number 0. write_sheet(path, rows) writes one sheet; a cell is a number, a string, or {"f": "C2*B1"} for a
formula (it is calculated when Excel opens the file). Only what the Group sheet needs: no styles beyond a bold header row and number formats.
"""

from __future__ import annotations

import re
import zipfile
from decimal import Decimal
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
MOST_BYTES = 20 * 1024 * 1024


def column_letters(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def read_cells(path: str) -> dict:
    with zipfile.ZipFile(path) as z:
        if any(i.file_size > MOST_BYTES for i in z.infolist()):
            raise ValueError("The workbook is too big to read.")
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                strings.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    cells = {}
    for c in sheet.iter("{%s}c" % NS["m"]):
        ref, kind = c.get("r"), c.get("t", "n")
        f, v = c.find("m:f", NS), c.find("m:v", NS)
        if kind == "inlineStr":
            value, kind = "".join(t.text or "" for t in c.iter("{%s}t" % NS["m"])), "s"
        elif v is None or v.text is None:
            value = None
        elif kind == "s":
            value = strings[int(v.text)]
        elif kind == "str":
            value, kind = v.text, "s"                                     # the text a formula gave
        elif kind in ("b", "e"):
            value = v.text
        else:
            value, kind = Decimal(v.text), "n"
        if value is None and f is None:
            continue
        cells[ref] = {"v": value, "f": None if f is None else (f.text or ""), "t": kind}
    return cells


def split_ref(ref: str) -> tuple[str, int]:
    m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
    return m.group(1), int(m.group(2))


def write_sheet(path: str, rows: list[list], widths: list[int] | None = None, bold_rows: tuple = (), money_columns: tuple = ()) -> None:
    """rows: a list of rows; a cell is None, a number (int / float / Decimal), a str, or {"f": "formula"}. money_columns: 1-based columns shown with 2 decimals."""
    def cell(ref: str, v, row_no: int, col_no: int) -> str:
        style = ' s="1"' if row_no in bold_rows else (' s="2"' if col_no in money_columns else "")
        if v is None:
            return ""
        if isinstance(v, dict):
            return f'<c r="{ref}"{style}><f>{escape(v["f"])}</f></c>'
        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
            return f'<c r="{ref}"{style}><v>{format(Decimal(str(v)), "f")}</v></c>'
        return f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'
    body = []
    for i, row in enumerate(rows, 1):
        body.append(f'<row r="{i}">' + "".join(cell(f"{column_letters(j)}{i}", v, i, j) for j, v in enumerate(row, 1)) + "</row>")
    cols = "".join(f'<col min="{j}" max="{j}" width="{w}" customWidth="1"/>' for j, w in enumerate(widths or [], 1))
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             + (f"<cols>{cols}</cols>" if cols else "") + "<sheetData>" + "".join(body) + "</sheetData></worksheet>")
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
              '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs></styleSheet>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Group sheet" sheetId="1" r:id="rId1"/></sheets>'
                   '<calcPr fullCalcOnLoad="1"/></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
