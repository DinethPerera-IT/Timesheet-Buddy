"""Fills in a workplace's own Excel timesheet, and draws the same form as a PDF.

The form is private/timesheet-template.xlsx on the server. It's never in git, because it belongs to
the workplace. Without one, timesheet.py uses its own plain layout.

The form must have two Monday to Sunday blocks in the cells below. The PDF is drawn from the
template itself, so its headings, borders and sizes always match the Excel file.
"""
import io
import logging
import re
import zipfile
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

import openpyxl
from fpdf import FPDF

from app import config

log = logging.getLogger("timesheet.form")
FONTS = Path(__file__).parent / "fonts"
WEEKS = (8, 21)                   # the row for each week's Monday
BEGINNING = ("A7", "A20")         # the "week beginning" dates
NAME, BRANCH, MANAGER = "F3", "T3", "T34"
COLS = {"start": "C", "lunch_from": "E", "lunch_to": "F", "finish": "H"}
WORKED, SIGNED, COMMENTS = "J", "R", "T"
WEEK_TOTALS, TOTAL = ("J16", "J29"), "J31"


@lru_cache(maxsize=2)
def _read(path, _changed):
    raw = Path(path).read_bytes()
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    ws = wb.worksheets[0]
    is_formula = lambda a: str(ws[a].value or "").startswith("=")
    if not (all(str(ws[f"A{r}"].value).strip() == "Monday" and is_formula(f"{WORKED}{r}") for r in WEEKS)
            and all(map(is_formula, (*WEEK_TOTALS, TOTAL)))):
        log.error("The timesheet template isn't laid out as expected, so the plain layout is being used")
        return None
    names = [str(c.value).strip() for c in wb["branches"]["A"][1:] if c.value] if "branches" in wb.sheetnames else []
    return raw, tuple(names), str(ws[BRANCH].value or "")


def template():
    """(file, branch names, usual branch), or None if there's no usable template."""
    try:
        return _read(config.TEMPLATE, Path(config.TEMPLATE).stat().st_mtime_ns)
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("The timesheet template can't be opened, so the plain layout is being used")
        return None


def branches():
    t = template()
    return list(t[1]) if t else []


def fits(data):
    """The form's rows are named Monday to Sunday, so the fortnight has to start on a Monday."""
    return bool(template()) and date.fromisoformat(data["start"]).weekday() == 0


def fill(data):
    """(filled workbook, the worked-out value of each formula as a part of a day)"""
    wb = openpyxl.load_workbook(io.BytesIO(template()[0]))
    ws = wb.worksheets[0]
    start = date.fromisoformat(data["start"])
    ws[NAME] = data["name"]
    ws[NAME].data_type = "s"      # a name can never be a formula
    if data.get("branch"):
        ws[BRANCH] = data["branch"]
        ws[BRANCH].data_type = "s"
    ws[MANAGER] = None            # only the manager signs this off
    for cell, days in zip(BEGINNING, (0, 7)):
        ws[cell] = datetime.combine(start + timedelta(days=days), time())
    results = {c.coordinate: 0 for row in ws.iter_rows() for c in row if c.data_type == "f"}
    for i, d in enumerate(data["days"]):
        row = WEEKS[i // 7] + i % 7
        for key, col in COLS.items():
            ws[f"{col}{row}"] = time.fromisoformat(d[key]) if d[key] else None
        if d["start"]:
            ws[f"{SIGNED}{row}"] = data["initials"]
            ws[f"{SIGNED}{row}"].data_type = "s"
            results[f"{WORKED}{row}"] = d["minutes"] / 1440
        elif d["note"] == "Not recorded":
            ws[f"{COMMENTS}{row}"] = d["note"]
    results |= {a: m / 1440 for a, m in zip((*WEEK_TOTALS, TOTAL), (*data["weeks"], data["minutes"]))}
    wb.properties.creator = wb.properties.lastModifiedBy = data["name"]
    wb.calculation.fullCalcOnLoad = True
    return wb, results


def xlsx(data, _made_at=None):
    wb, results = fill(data)
    first = io.BytesIO()
    wb.save(first)
    # openpyxl saves formulas without their results, and phone previews don't work them out.
    # Add the results, or the totals look empty in WhatsApp.
    def add(m):
        return f"{m[1]}<v>{results[m[2]]!r}</v>" if m[2] in results else m[0]
    out = io.BytesIO()
    with zipfile.ZipFile(first) as a, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as b:
        for item in a.infolist():
            body = a.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                body = re.sub(r'(<c r="([A-Z]+\d+)"[^>]*><f>[^<]*</f>)<v ?/>', add, body.decode().replace("<v></v>", "<v/>")).encode()
            b.writestr(item, body)
    return out.getvalue()


# --- drawing the form as a PDF ---

LINE = {"thin": .18, "medium": .5, "thick": .8, "double": .5, "hair": .08}


def _show(cell, results):
    if cell.coordinate in results:
        m = round(results[cell.coordinate] * 1440)
        return f"{m // 60}:{m % 60:02d}"
    v = cell.value
    if isinstance(v, datetime):
        return f"{v.day:02d}/{v.month:02d}/{v.year}"
    if isinstance(v, time):
        return f"{v.hour}:{v.minute:02d}"
    return "" if v is None else str(v)


def pdf(data, made_at):
    wb, results = fill(data)
    ws = wb.worksheets[0]
    last_col, last_row = ws.max_column, ws.max_row
    width = {}
    for dim in ws.column_dimensions.values():
        for i in range(dim.min or 0, (dim.max or 0) + 1):
            width[i] = dim.width
    usual = ws.sheet_format.defaultColWidth or 8.43
    xs, ys = [0], [0]              # the edges of every column and row, in points
    for i in range(1, last_col + 1):
        xs.append(xs[-1] + (width.get(i, usual) * 7 + 5) * .75)
    for r in range(1, last_row + 1):
        ys.append(ys[-1] + (ws.row_dimensions[r].height or ws.sheet_format.defaultRowHeight or 15))

    wide = ws.page_setup.orientation == "landscape"
    p = FPDF(orientation="L" if wide else "P", unit="pt", format="A4")
    p.set_auto_page_break(False)
    for style, f in (("", "Arimo_400Regular"), ("B", "Arimo_700Bold")):
        p.add_font("A", style, FONTS / f"{f}.ttf")
    p.set_title("Timesheet")
    p.set_author(data["name"])
    p.set_creation_date(made_at)
    p.add_page()
    margin = 28
    k = min((p.w - 2 * margin) / xs[-1], (p.h - 2 * margin) / ys[-1])
    left, top = (p.w - xs[-1] * k) / 2, margin
    X, Y = (lambda i: left + xs[i] * k), (lambda i: top + ys[i] * k)

    merged = {(m.min_row, m.min_col): (m.max_row, m.max_col) for m in ws.merged_cells.ranges}
    inside = {(r, c): m for m in ws.merged_cells.ranges for r in range(m.min_row, m.max_row + 1)
              for c in range(m.min_col, m.max_col + 1)}
    used = {(c.row, c.column) for row in ws.iter_rows() for c in row if _show(c, results)}
    for row in ws.iter_rows():
        for c in row:
            m = inside.get((c.row, c.column))   # no lines through the middle of a merged heading
            hidden = {s for s, edge in (("left", c.column != m.min_col), ("right", c.column != m.max_col),
                                        ("top", c.row != m.min_row), ("bottom", c.row != m.max_row)) if edge} if m else ()
            for side, a, b in (("left", (c.column - 1, c.row - 1), (c.column - 1, c.row)), ("right", (c.column, c.row - 1), (c.column, c.row)),
                               ("top", (c.column - 1, c.row - 1), (c.column, c.row - 1)), ("bottom", (c.column - 1, c.row), (c.column, c.row))):
                style = getattr(getattr(c.border, side), "style", None)
                if style and side not in hidden:
                    p.set_line_width(LINE.get(style, .18) * 72 / 25.4)
                    p.line(X(a[0]), Y(a[1]), X(b[0]), Y(b[1]))
            text = _show(c, results)
            if not text:
                continue
            end_row, end_col = merged.get((c.row, c.column), (c.row, c.column))
            x, w, size = X(c.column - 1), X(end_col) - X(c.column - 1), (c.font.sz or 11) * k
            p.set_font("A", "B" if c.font.b else "", size)
            # Text may run into empty cells beside it, as it does in Excel. Otherwise shrink it to fit.
            room, i = w, end_col + 1
            while c.alignment.horizontal not in ("center", "right") and i <= last_col and (c.row, i) not in used:
                room, i = room + X(i) - X(i - 1), i + 1
            if c.alignment.horizontal == "right":
                i = c.column - 1
                while i >= 1 and (c.row, i) not in used:
                    room, i = room + X(i) - X(i - 1), i - 1
            need = p.get_string_width(text) + 3 * k
            if need > room:
                p.set_font_size(size * room / need)
            tw = p.get_string_width(text)
            tx = {"center": x + (w - tw) / 2, "right": x + w - tw - 1.5 * k}.get(c.alignment.horizontal, x + 1.5 * k)
            p.text(tx, Y(end_row) - 3.6 * k, text)
    return bytes(p.output())
