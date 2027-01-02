"""
Core OOXML (.xlsx) styling, worksheet, chart, drawing, and zip-packaging helpers
using only the Python 3 standard library.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape


# Palette (slate/navy/teal/amber/coral cohesive theme)
NAVY = "1E293B"
SLATE_HEADER = "334155"
SUBHEADER_BG = "E2E8F0"
ZEBRA_BG = "F8FAFC"
WHITE = "FFFFFF"
BORDER_GRAY = "CBD5E1"
ACCENT_BLUE = "2563EB"
ACCENT_TEAL = "0D9488"
ACCENT_AMBER = "D97706"
ACCENT_CORAL = "DC2626"
ACCENT_INDIGO = "4F46E5"
ACCENT_EMERALD = "059669"
WIN_BG = "DCFCE7"
WIN_FG = "166534"
LOSS_BG = "FEE2E2"
LOSS_FG = "991B1B"
DRAW_BG = "FEF3C7"
DRAW_FG = "92400E"
KPI_BG = "EFF6FF"
SUBTOTAL_BG = "E0E7FF"


@dataclass
class CellVal:
    value: Any
    style: int = 0
    formula: Optional[str] = None
    is_string_formula: bool = False


@dataclass
class ChartSeriesSpec:
    name: str
    name_formula: str
    cat_formula: str
    categories: List[str]
    val_formula: str
    values: List[float]
    color_hex: str


@dataclass
class ChartSpec:
    title: str
    chart_type: str  # "bar_clustered" | "bar_stacked" | "line"
    y_axis_title: str
    y_num_fmt: str
    series: List[ChartSeriesSpec]
    y_min: Optional[float] = None
    y_max: Optional[float] = None
    from_col: int = 0
    from_row: int = 0
    to_col: int = 8
    to_row: int = 18


def col_letter(col_idx: int) -> str:
    out: List[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def cell_ref(row_idx: int, col_idx: int, abs_col: bool = False, abs_row: bool = False) -> str:
    c = f"${col_letter(col_idx)}" if abs_col else col_letter(col_idx)
    r = f"${row_idx}" if abs_row else str(row_idx)
    return f"{c}{r}"


def range_ref(sheet: str, r1: int, c1: int, r2: int, c2: int, absolute: bool = True) -> str:
    needs_quote = any(ch in sheet for ch in (" ", "-", "(", ")", "&"))
    quoted = f"'{sheet}'" if needs_quote else sheet
    return f"{quoted}!{cell_ref(r1, c1, absolute, absolute)}:{cell_ref(r2, c2, absolute, absolute)}"


def single_ref(sheet: str, r: int, c: int, absolute: bool = True) -> str:
    needs_quote = any(ch in sheet for ch in (" ", "-", "(", ")", "&"))
    quoted = f"'{sheet}'" if needs_quote else sheet
    return f"{quoted}!{cell_ref(r, c, absolute, absolute)}"


class SharedStrings:
    def __init__(self) -> None:
        self._index: Dict[str, int] = {}
        self._items: List[str] = []

    def add(self, text: str) -> int:
        if text not in self._index:
            self._index[text] = len(self._items)
            self._items.append(text)
        return self._index[text]

    def to_xml(self) -> str:
        items_xml = "".join(
            f'<si><t xml:space="preserve">{escape(s)}</t></si>' for s in self._items
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'count="{len(self._items)}" uniqueCount="{len(self._items)}">'
            f"{items_xml}</sst>"
        )


def build_styles_xml() -> str:
    """
    Workbook style IDs:
      0: Default
      1: Title banner (white bold 15pt on NAVY)
      2: Subtitle (slate italic 10pt on SUBHEADER_BG)
      3: Table header (white bold 10pt on SLATE_HEADER, center, wrap)
      4 / 5: Body text left / zebra (wrapText=1)
      6 / 7: Int center (#,##0) / zebra
      8 / 9: Pct right (0.0%) / zebra
     10 / 11: Dec1 right (0.0) / zebra
     12 / 13: Dec2 right (0.00) / zebra
     14 / 15 / 16: Win / Loss / Draw badge
     17..21: Subtotal/Total label, int, pct, dec1, dec2
     22: Section header (12pt bold NAVY)
     23..26: KPI label, int, pct, text
     27 / 28: Dec4 right (0.0000) for p-values / zebra
    """
    fonts = [
        '<font><sz val="10"/><color rgb="FF0F172A"/><name val="Calibri"/></font>',  # 0
        '<font><b/><sz val="15"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>',  # 1
        '<font><i/><sz val="10"/><color rgb="FF334155"/><name val="Calibri"/></font>',  # 2
        '<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>',  # 3
        '<font><b/><sz val="10"/><color rgb="FF166534"/><name val="Calibri"/></font>',  # 4 Win
        '<font><b/><sz val="10"/><color rgb="FF991B1B"/><name val="Calibri"/></font>',  # 5 Loss
        '<font><b/><sz val="10"/><color rgb="FF92400E"/><name val="Calibri"/></font>',  # 6 Draw
        '<font><b/><sz val="10"/><color rgb="FF0F172A"/><name val="Calibri"/></font>',  # 7 Subtotal
        '<font><b/><sz val="12"/><color rgb="FF1E293B"/><name val="Calibri"/></font>',  # 8 Section
        '<font><b/><sz val="9"/><color rgb="FF334155"/><name val="Calibri"/></font>',   # 9 KPI lbl
        '<font><b/><sz val="14"/><color rgb="FF1E293B"/><name val="Calibri"/></font>',  # 10 KPI val
        '<font><b/><sz val="14"/><color rgb="FF2563EB"/><name val="Calibri"/></font>',  # 11 KPI pct
        '<font><b/><sz val="10"/><color rgb="FF1E293B"/><name val="Calibri"/></font>',  # 12 KPI txt
        '<font><b/><sz val="14"/><color rgb="FF000000"/><name val="Times New Roman"/></font>',  # 13 Pub title
        '<font><b/><sz val="10"/><color rgb="FF000000"/><name val="Times New Roman"/></font>',  # 14 Pub header/label/caption
        '<font><sz val="10"/><color rgb="FF000000"/><name val="Times New Roman"/></font>',       # 15 Pub body
        '<font><i/><sz val="9"/><color rgb="FF475569"/><name val="Calibri"/></font>',          # 16 Pub footnote
    ]
    fills = [
        '<fill><patternFill patternType="none"/></fill>',  # 0
        '<fill><patternFill patternType="gray125"/></fill>',  # 1
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{NAVY}"/></patternFill></fill>',  # 2
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{SUBHEADER_BG}"/></patternFill></fill>',  # 3
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{SLATE_HEADER}"/></patternFill></fill>',  # 4
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{ZEBRA_BG}"/></patternFill></fill>',  # 5
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{WIN_BG}"/></patternFill></fill>',  # 6
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{LOSS_BG}"/></patternFill></fill>',  # 7
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{DRAW_BG}"/></patternFill></fill>',  # 8
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{SUBTOTAL_BG}"/></patternFill></fill>',  # 9
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{KPI_BG}"/></patternFill></fill>',  # 10
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{WHITE}"/></patternFill></fill>',  # 11 White
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF8FAFC"/></patternFill></fill>',  # 12 Soft pub header
    ]
    borders = [
        "<border><left/><right/><top/><bottom/><diagonal/></border>",
        (
            f'<border><left style="thin"><color rgb="FF{BORDER_GRAY}"/></left>'
            f'<right style="thin"><color rgb="FF{BORDER_GRAY}"/></right>'
            f'<top style="thin"><color rgb="FF{BORDER_GRAY}"/></top>'
            f'<bottom style="thin"><color rgb="FF{BORDER_GRAY}"/></bottom><diagonal/></border>'
        ),
        (
            f'<border><left style="thin"><color rgb="FF{BORDER_GRAY}"/></left>'
            f'<right style="thin"><color rgb="FF{BORDER_GRAY}"/></right>'
            f'<top style="thin"><color rgb="FF{NAVY}"/></top>'
            f'<bottom style="medium"><color rgb="FF{NAVY}"/></bottom><diagonal/></border>'
        ),
        (
            '<border><left style="thin"><color rgb="FF000000"/></left>'
            '<right style="thin"><color rgb="FF000000"/></right>'
            '<top style="thin"><color rgb="FF000000"/></top>'
            '<bottom style="thin"><color rgb="FF000000"/></bottom><diagonal/></border>'
        ),
    ]
    num_fmts = (
        '<numFmts count="5">'
        '<numFmt numFmtId="164" formatCode="#,##0"/>'
        '<numFmt numFmtId="165" formatCode="0.0%"/>'
        '<numFmt numFmtId="166" formatCode="0.0"/>'
        '<numFmt numFmtId="167" formatCode="0.00"/>'
        '<numFmt numFmtId="168" formatCode="0.0000"/>'
        "</numFmts>"
    )

    xfs = [
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',  # 0
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment horizontal="left" vertical="center" indent="1"/></xf>',  # 1
        '<xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center" indent="1" wrapText="1"/></xf>',  # 2
        '<xf numFmtId="0" fontId="3" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',  # 3
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>',  # 4
        '<xf numFmtId="0" fontId="0" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>',  # 5
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 6
        '<xf numFmtId="164" fontId="0" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 7
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 8
        '<xf numFmtId="165" fontId="0" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 9
        '<xf numFmtId="166" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 10
        '<xf numFmtId="166" fontId="0" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 11
        '<xf numFmtId="167" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 12
        '<xf numFmtId="167" fontId="0" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 13
        '<xf numFmtId="0" fontId="4" fillId="6" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 14
        '<xf numFmtId="0" fontId="5" fillId="7" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 15
        '<xf numFmtId="0" fontId="6" fillId="8" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 16
        '<xf numFmtId="0" fontId="7" fillId="9" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>',  # 17
        '<xf numFmtId="164" fontId="7" fillId="9" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 18
        '<xf numFmtId="165" fontId="7" fillId="9" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 19
        '<xf numFmtId="166" fontId="7" fillId="9" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 20
        '<xf numFmtId="167" fontId="7" fillId="9" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 21
        '<xf numFmtId="0" fontId="8" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>',  # 22
        '<xf numFmtId="0" fontId="9" fillId="10" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 23
        '<xf numFmtId="164" fontId="10" fillId="10" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 24
        '<xf numFmtId="165" fontId="11" fillId="10" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 25
        '<xf numFmtId="0" fontId="12" fillId="10" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',  # 26
        '<xf numFmtId="168" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 27
        '<xf numFmtId="168" fontId="0" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>',  # 28
        # Publication-style bordered table styles (matching reference images)
        '<xf numFmtId="0" fontId="13" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>',  # 29 Pub title
        '<xf numFmtId="0" fontId="14" fillId="12" borderId="3" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',  # 30 Pub header center
        '<xf numFmtId="0" fontId="14" fillId="12" borderId="3" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>',  # 31 Pub header left
        '<xf numFmtId="0" fontId="14" fillId="11" borderId="3" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>',  # 32 Pub row label
        '<xf numFmtId="0" fontId="15" fillId="11" borderId="3" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',  # 33 Pub text center
        '<xf numFmtId="164" fontId="15" fillId="11" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 34 Pub int
        '<xf numFmtId="165" fontId="15" fillId="11" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 35 Pub pct 0.0%
        '<xf numFmtId="166" fontId="15" fillId="11" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 36 Pub dec1 0.0
        '<xf numFmtId="167" fontId="15" fillId="11" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>',  # 37 Pub dec2 0.00
        '<xf numFmtId="0" fontId="14" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>',  # 38 Pub caption
        '<xf numFmtId="0" fontId="16" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>',  # 39 Pub footnote
    ]

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{num_fmts}"
        f'<fonts count="{len(fonts)}">{"".join(fonts)}</fonts>'
        f'<fills count="{len(fills)}">{"".join(fills)}</fills>'
        f'<borders count="{len(borders)}">{"".join(borders)}</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )


def render_worksheet_xml(
    rows: Dict[int, Dict[int, CellVal]],
    col_widths: Dict[int, float],
    row_heights: Dict[int, float],
    merged_ranges: List[str],
    shared_strings: SharedStrings,
    freeze_row: int = 0,
    auto_filter_ref: Optional[str] = None,
    has_drawing: bool = False,
) -> str:
    max_row = max(rows.keys(), default=1)
    max_col = max((max(cols.keys(), default=1) for cols in rows.values()), default=1)
    dim = f"A1:{col_letter(max_col)}{max_row}"

    pane_xml = (
        f'<pane ySplit="{freeze_row}" topLeftCell="A{freeze_row + 1}" '
        f'activePane="bottomLeft" state="frozen"/>'
        if freeze_row > 0
        else ""
    )

    cols_xml = ""
    if col_widths:
        col_defs = "".join(
            f'<col min="{c}" max="{c}" width="{w:.2f}" customWidth="1"/>'
            for c, w in sorted(col_widths.items())
        )
        cols_xml = f"<cols>{col_defs}</cols>"

    sheet_rows_xml: List[str] = []
    for r_idx in sorted(rows.keys()):
        cols = rows[r_idx]
        ht_attr = f' ht="{row_heights[r_idx]:.1f}" customHeight="1"' if r_idx in row_heights else ""
        cells_xml: List[str] = []
        for c_idx in sorted(cols.keys()):
            cv = cols[c_idx]
            ref = f"{col_letter(c_idx)}{r_idx}"
            s_attr = f' s="{cv.style}"' if cv.style else ""
            if cv.formula is not None:
                f_xml = f"<f>{escape(cv.formula)}</f>"
                if cv.is_string_formula:
                    v_xml = f"<v>{escape(str(cv.value))}</v>" if cv.value is not None else ""
                    cells_xml.append(f'<c r="{ref}"{s_attr} t="str">{f_xml}{v_xml}</c>')
                else:
                    v_xml = f"<v>{cv.value}</v>" if cv.value is not None else ""
                    cells_xml.append(f'<c r="{ref}"{s_attr}>{f_xml}{v_xml}</c>')
            elif cv.value is None or cv.value == "":
                cells_xml.append(f'<c r="{ref}"{s_attr}/>')
            elif isinstance(cv.value, bool):
                cells_xml.append(f'<c r="{ref}"{s_attr} t="b"><v>{1 if cv.value else 0}</v></c>')
            elif isinstance(cv.value, (int, float)):
                cells_xml.append(f'<c r="{ref}"{s_attr}><v>{cv.value}</v></c>')
            else:
                ss_idx = shared_strings.add(str(cv.value))
                cells_xml.append(f'<c r="{ref}"{s_attr} t="s"><v>{ss_idx}</v></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}"{ht_attr}>{"".join(cells_xml)}</row>')

    auto_filter_xml = f'<autoFilter ref="{auto_filter_ref}"/>' if auto_filter_ref else ""
    merge_xml = (
        f'<mergeCells count="{len(merged_ranges)}">'
        + "".join(f'<mergeCell ref="{rng}"/>' for rng in merged_ranges)
        + "</mergeCells>"
        if merged_ranges
        else ""
    )
    drawing_xml = '<drawing r:id="rId1"/>' if has_drawing else ""

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<dimension ref="{dim}"/>'
        f'<sheetViews><sheetView workbookViewId="0">{pane_xml}</sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="16"/>'
        f"{cols_xml}"
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        f"{auto_filter_xml}"
        f"{merge_xml}"
        '<pageMargins left="0.5" right="0.5" top="0.7" bottom="0.7" header="0.3" footer="0.3"/>'
        f"{drawing_xml}"
        "</worksheet>"
    )


def render_chart_xml(spec: ChartSpec) -> str:
    cat_ax_id = 100001
    val_ax_id = 100002

    series_xml_parts: List[str] = []
    for idx, s in enumerate(spec.series):
        cat_pts = "".join(
            f'<c:pt idx="{i}"><c:v>{escape(cat)}</c:v></c:pt>'
            for i, cat in enumerate(s.categories)
        )
        val_pts = "".join(
            f'<c:pt idx="{i}"><c:v>{val}</c:v></c:pt>'
            for i, val in enumerate(s.values)
        )
        if spec.chart_type == "line":
            sp_pr = (
                f'<c:spPr><a:ln w="28575"><a:solidFill>'
                f'<a:srgbClr val="{s.color_hex}"/></a:solidFill></a:ln></c:spPr>'
                '<c:marker><c:symbol val="circle"/><c:size val="6"/>'
                f'<c:spPr><a:solidFill><a:srgbClr val="{s.color_hex}"/></a:solidFill></c:spPr>'
                "</c:marker>"
            )
            extra_ser = ""
        else:
            sp_pr = (
                f'<c:spPr><a:solidFill><a:srgbClr val="{s.color_hex}"/></a:solidFill>'
                f'<a:ln w="6350"><a:solidFill><a:srgbClr val="{s.color_hex}"/></a:solidFill></a:ln></c:spPr>'
            )
            extra_ser = '<c:invertIfNegative val="0"/>'

        series_xml_parts.append(
            "<c:ser>"
            f'<c:idx val="{idx}"/><c:order val="{idx}"/>'
            "<c:tx><c:strRef>"
            f"<c:f>{escape(s.name_formula)}</c:f>"
            f'<c:strCache><c:ptCount val="1"/><c:pt idx="0"><c:v>{escape(s.name)}</c:v></c:pt></c:strCache>'
            "</c:strRef></c:tx>"
            f"{sp_pr}{extra_ser}"
            "<c:cat><c:strRef>"
            f"<c:f>{escape(s.cat_formula)}</c:f>"
            f'<c:strCache><c:ptCount val="{len(s.categories)}"/>{cat_pts}</c:strCache>'
            "</c:strRef></c:cat>"
            "<c:val><c:numRef>"
            f"<c:f>{escape(s.val_formula)}</c:f>"
            f'<c:numCache><c:formatCode>{escape(spec.y_num_fmt)}</c:formatCode>'
            f'<c:ptCount val="{len(s.values)}"/>{val_pts}</c:numCache>'
            "</c:numRef></c:val>"
            "</c:ser>"
        )

    series_xml = "".join(series_xml_parts)
    if spec.chart_type == "line":
        plot_chart_xml = (
            "<c:lineChart>"
            '<c:grouping val="standard"/>'
            '<c:varyColors val="0"/>'
            f"{series_xml}"
            '<c:marker val="1"/><c:smooth val="0"/>'
            f'<c:axId val="{cat_ax_id}"/><c:axId val="{val_ax_id}"/>'
            "</c:lineChart>"
        )
    else:
        grouping = "stacked" if spec.chart_type == "bar_stacked" else "clustered"
        overlap = "100" if spec.chart_type == "bar_stacked" else "-15"
        plot_chart_xml = (
            "<c:barChart>"
            '<c:barDir val="col"/>'
            f'<c:grouping val="{grouping}"/>'
            '<c:varyColors val="0"/>'
            f"{series_xml}"
            '<c:gapWidth val="110"/>'
            f'<c:overlap val="{overlap}"/>'
            f'<c:axId val="{cat_ax_id}"/><c:axId val="{val_ax_id}"/>'
            "</c:barChart>"
        )

    min_xml = f'<c:min val="{spec.y_min}"/>' if spec.y_min is not None else ""
    max_xml = f'<c:max val="{spec.y_max}"/>' if spec.y_max is not None else ""

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:date1904 val="0"/><c:lang val="en-US"/><c:roundedCorners val="0"/>'
        '<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{BORDER_GRAY}"/></a:solidFill></a:ln></c:spPr>'
        "<c:chart>"
        "<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/>"
        '<a:p><a:pPr><a:defRPr sz="1150" b="1"><a:solidFill><a:srgbClr val="1E293B"/></a:solidFill></a:defRPr></a:pPr>'
        f"<a:r><a:t>{escape(spec.title)}</a:t></a:r></a:p>"
        '</c:rich></c:tx><c:layout/><c:overlay val="0"/></c:title>'
        '<c:autoTitleDeleted val="0"/>'
        "<c:plotArea><c:layout/>"
        f"{plot_chart_xml}"
        "<c:catAx>"
        f'<c:axId val="{cat_ax_id}"/>'
        '<c:scaling><c:orientation val="minMax"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="b"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="850">'
        '<a:solidFill><a:srgbClr val="475569"/></a:solidFill></a:defRPr></a:pPr></a:p></c:txPr>'
        f'<c:crossAx val="{val_ax_id}"/><c:crosses val="autoZero"/>'
        '<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/>'
        "</c:catAx>"
        "<c:valAx>"
        f'<c:axId val="{val_ax_id}"/>'
        f'<c:scaling><c:orientation val="minMax"/>{min_xml}{max_xml}</c:scaling>'
        '<c:delete val="0"/><c:axPos val="l"/>'
        '<c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="E2E8F0"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
        '<c:title><c:tx><c:rich><a:bodyPr rot="-5400000" vert="horz"/><a:lstStyle/>'
        '<a:p><a:pPr><a:defRPr sz="900" b="1"><a:solidFill><a:srgbClr val="475569"/></a:solidFill></a:defRPr></a:pPr>'
        f"<a:r><a:t>{escape(spec.y_axis_title)}</a:t></a:r></a:p>"
        '</c:rich></c:tx><c:layout/><c:overlay val="0"/></c:title>'
        f'<c:numFmt formatCode="{escape(spec.y_num_fmt)}" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="850">'
        '<a:solidFill><a:srgbClr val="475569"/></a:solidFill></a:defRPr></a:pPr></a:p></c:txPr>'
        f'<c:crossAx val="{cat_ax_id}"/><c:crosses val="autoZero"/><c:crossBetween val="between"/>'
        "</c:valAx>"
        "</c:plotArea>"
        '<c:legend><c:legendPos val="b"/><c:layout/><c:overlay val="0"/>'
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="850">'
        '<a:solidFill><a:srgbClr val="334155"/></a:solidFill></a:defRPr></a:pPr></a:p></c:txPr>'
        "</c:legend>"
        '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/>'
        "</c:chart></c:chartSpace>"
    )


def render_drawing_xml(charts: List[Tuple[ChartSpec, int]]) -> Tuple[str, str]:
    anchors: List[str] = []
    rels: List[str] = []
    for rel_idx, (spec, chart_num) in enumerate(charts, start=1):
        rid = f"rId{rel_idx}"
        anchors.append(
            "<xdr:twoCellAnchor>"
            f"<xdr:from><xdr:col>{spec.from_col}</xdr:col><xdr:colOff>120000</xdr:colOff>"
            f"<xdr:row>{spec.from_row}</xdr:row><xdr:rowOff>60000</xdr:rowOff></xdr:from>"
            f"<xdr:to><xdr:col>{spec.to_col}</xdr:col><xdr:colOff>0</xdr:colOff>"
            f"<xdr:row>{spec.to_row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>"
            '<xdr:graphicFrame macro="">'
            "<xdr:nvGraphicFramePr>"
            f'<xdr:cNvPr id="{rel_idx + 1}" name="Chart {chart_num}"/>'
            "<xdr:cNvGraphicFramePr/>"
            "</xdr:nvGraphicFramePr>"
            '<xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>'
            "<a:graphic>"
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            f'r:id="{rid}"/>'
            "</a:graphicData>"
            "</a:graphic>"
            "</xdr:graphicFrame>"
            "<xdr:clientData/>"
            "</xdr:twoCellAnchor>"
        )
        rels.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" '
            f'Target="../charts/chart{chart_num}.xml"/>'
        )

    drawing_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"{''.join(anchors)}</xdr:wsDr>"
    )
    drawing_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(rels)}</Relationships>"
    )
    return drawing_xml, drawing_rels_xml


def package_xlsx(
    output_path: Path,
    sheets: List[Tuple[str, str]],
    sheet_drawings: Dict[int, List[ChartSpec]],  # 1-based sheet index -> chart specs
    shared_strings: SharedStrings,
    styles_xml: str,
) -> int:
    """Write complete OOXML package and return total chart count."""
    all_charts: List[ChartSpec] = []
    drawings_files: Dict[int, Tuple[int, str, str]] = {}  # sheet_idx -> (drawing_num, xml, rels)

    for sheet_idx in sorted(sheet_drawings.keys()):
        specs = sheet_drawings[sheet_idx]
        if not specs:
            continue
        drawing_num = len(drawings_files) + 1
        numbered: List[Tuple[ChartSpec, int]] = []
        for s in specs:
            all_charts.append(s)
            numbered.append((s, len(all_charts)))
        d_xml, d_rels = render_drawing_xml(numbered)
        drawings_files[sheet_idx] = (drawing_num, d_xml, d_rels)

    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    drawing_overrides = "".join(
        f'<Override PartName="/xl/drawings/drawing{d_num}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
        for _, (d_num, _, _) in sorted(drawings_files.items())
    )
    chart_overrides = "".join(
        f'<Override PartName="/xl/charts/chart{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
        for i in range(1, len(all_charts) + 1)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        f"{sheet_overrides}{drawing_overrides}{chart_overrides}"
        "</Types>"
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    sheets_decl = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, start=1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="14000"/></bookViews>'
        f"<sheets>{sheets_decl}</sheets>"
        '<calcPr calcId="191029" fullCalcOnLoad="1"/>'
        "</workbook>"
    )

    n_s = len(sheets)
    wb_rels = "".join(
        f'<Relationship Id="rId{i}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, n_s + 1)
    )
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{wb_rels}"
        f'<Relationship Id="rId{n_s + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        f'<Relationship Id="rId{n_s + 2}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
        "</Relationships>"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/sharedStrings.xml", shared_strings.to_xml())

        for i, (_, xml) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", xml)

        for sheet_idx, (d_num, d_xml, d_rels) in sorted(drawings_files.items()):
            sheet_rels_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
                f'Target="../drawings/drawing{d_num}.xml"/>'
                "</Relationships>"
            )
            zf.writestr(f"xl/worksheets/_rels/sheet{sheet_idx}.xml.rels", sheet_rels_xml)
            zf.writestr(f"xl/drawings/drawing{d_num}.xml", d_xml)
            zf.writestr(f"xl/drawings/_rels/drawing{d_num}.xml.rels", d_rels)

        for idx, spec in enumerate(all_charts, start=1):
            zf.writestr(f"xl/charts/chart{idx}.xml", render_chart_xml(spec))

    return len(all_charts)
