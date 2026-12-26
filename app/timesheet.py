"""The timesheet files. If there's a workplace template, form.py fills that in. This file has the
plain layout used otherwise. The PDF, the Excel file and the website all use shifts.fortnight(),
so they can't disagree.

A timesheet is made from a saved copy of the data (the exports table). That is also how the app
knows that hours have changed since someone's last copy.
"""
import io
from datetime import date, datetime, timedelta
from pathlib import Path

import xlsxwriter
from fpdf import FPDF
from psycopg.types.json import Jsonb

from app import config, form, shifts

FONTS = Path(__file__).parent / "fonts"
MIME = {"pdf": "application/pdf",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
NOTES = {"off": "Day off", "usual_off": "Day off", "missing": "Not recorded", "today": "Not recorded"}
HEAD = ["Day", "Start", "Lunch from", "Lunch to", "Finish", "Hours", "Notes"]
INDIGO, PALE, INK, SOFT, WARN = (83, 87, 207), (236, 236, 248), (29, 28, 58), (95, 94, 128), (154, 78, 0)


# --- the data ---

def snapshot(c, user, day):
    f = shifts.fortnight(c, user, day)
    branch = c.execute("SELECT branch FROM settings WHERE user_id = %s", (user["id"],)).fetchone()["branch"]
    rows = [{"date": d["date"].isoformat(), "minutes": d["minutes"],
             "note": NOTES.get(d["status"], "") if d["status"] != "worked" else "",
             **{k: (d["entry"] or {}).get(k) for k in shifts.TIMES}}
            for w in f["weeks"] for d in w["days"]]
    return {"name": user["name"], "initials": user["initials"], "branch": branch, "start": f["start"].isoformat(),
            "days": rows, "weeks": [w["minutes"] for w in f["weeks"]], "minutes": f["minutes"]}


def latest(c, user_id, start):
    return c.execute("SELECT * FROM exports WHERE user_id = %s AND start_date = %s ORDER BY id DESC LIMIT 1",
                     (user_id, start)).fetchone()


def make(c, user, day):
    """Save a copy of this fortnight, or reuse the last one if nothing has changed."""
    data = snapshot(c, user, day)
    old = latest(c, user["id"], data["start"])
    if old and old["data"] == data:
        return old
    return c.execute("INSERT INTO exports (user_id, start_date, data) VALUES (%s, %s, %s) RETURNING *",
                     (user["id"], data["start"], Jsonb(data))).fetchone()


def is_stale(c, user, day):
    """True if this fortnight's hours have changed since the last copy was made."""
    data = snapshot(c, user, day)
    old = latest(c, user["id"], data["start"])
    keep = lambda x: ([{k: d[k] for k in ("date", *shifts.TIMES, "minutes")} for d in x["days"]], x["name"], x["initials"])
    return bool(old) and keep(old["data"]) != keep(data)


# --- words ---

def dates(start):
    a = date.fromisoformat(start) if isinstance(start, str) else start
    b = a + timedelta(days=13)
    return f"{a.day} {a:%b} to {b.day} {b:%b} {b:%Y}"


def not_recorded(data):
    return [date.fromisoformat(d["date"]) for d in data["days"] if d["note"] == "Not recorded"]


def filename(data, kind):
    who = "".join(ch if ch.isalnum() else "-" for ch in data["name"]).strip("-") or "timesheet"
    return f"Timesheet {who} {data['start']}.{kind}"


def render(export, kind):
    data = export["data"]
    layout = {"pdf": form.pdf, "xlsx": form.xlsx} if form.fits(data) else {"pdf": pdf, "xlsx": xlsx}
    return layout[kind](data, export["made_at"])


def _made(made_at):
    m = made_at.astimezone(config.TZ)
    return f"Made with Timesheet Buddy on {m.day} {m:%b %Y} at {shifts.clock(m.strftime('%H:%M'))}"


def _day(iso):
    d = date.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b}"


# --- PDF ---

def pdf(data, made_at):
    p = FPDF(format="A4")
    p.set_auto_page_break(False)
    p.set_margins(16, 16, 16)
    p.add_font("M", "", FONTS / "Montserrat_400Regular.ttf")
    p.add_font("M", "B", FONTS / "Montserrat_700Bold.ttf")
    p.set_title(f"Timesheet, {dates(data['start'])}")
    p.set_author(data["name"])
    p.set_creation_date(made_at)
    p.add_page()
    wide = p.epw

    def line(text, size, h, bold=False, color=INK):
        p.set_font("M", "B" if bold else "", size)
        p.set_text_color(*color)
        while p.get_string_width(text) > wide and size > 7:   # very long names
            size -= 1
            p.set_font_size(size)
        p.cell(wide, h, text, new_x="LMARGIN", new_y="NEXT")

    line("Timesheet", 22, 11, True, INDIGO)
    line(f"{data['name']} ({data['initials']})", 13, 7, True)
    line(dates(data["start"]), 11, 6, color=SOFT)
    p.ln(4)

    cols = [28, 21, 25, 22, 21, 21, wide - 138]
    for week in (0, 1):
        p.set_font("M", "B", 11)
        p.set_text_color(*INK)
        p.cell(wide, 8, f"Week {week + 1}", new_x="LMARGIN", new_y="NEXT")
        p.set_font("M", "B", 8.5)
        p.set_fill_color(*INDIGO)
        p.set_text_color(255, 255, 255)
        for w, h in zip(cols, HEAD):
            p.cell(w, 7.5, h, fill=True, align="R" if h == "Hours" else "L")
        p.ln(7.5)
        p.set_draw_color(214, 214, 232)
        for d in data["days"][week * 7:week * 7 + 7]:
            t = lambda k: shifts.clock(d[k]) if d[k] else ""
            cells = [_day(d["date"]), t("start"), t("lunch_from"), t("lunch_to"), t("finish"),
                     f"{d['minutes'] // 60}:{d['minutes'] % 60:02d}" if d["start"] else "", d["note"]]
            for i, (w, text) in enumerate(zip(cols, cells)):
                missing = i == 6 and text == "Not recorded"
                p.set_font("M", "B" if i in (0, 5) or missing else "", 9.5)
                p.set_text_color(*(WARN if missing else SOFT if i == 6 else INK))
                p.cell(w, 7.5, ("  " if i == 6 else "") + text, border="B", align="R" if i == 5 else "L")
            p.ln(7.5)
        p.set_fill_color(*PALE)
        p.set_font("M", "B", 9.5)
        p.set_text_color(*INK)
        m = data["weeks"][week]
        p.cell(sum(cols[:5]), 8, f"Week {week + 1} total", fill=True)
        p.cell(cols[5], 8, f"{m // 60}:{m % 60:02d}", fill=True, align="R")
        p.cell(cols[6], 8, "", fill=True)
        p.ln(13)

    p.set_fill_color(*INDIGO)
    p.set_text_color(255, 255, 255)
    p.set_font("M", "B", 13)
    m = data["minutes"]
    p.cell(sum(cols[:5]) - 10, 12, "  Total hours", fill=True)
    p.cell(cols[5] + 10, 12, f"{m // 60}:{m % 60:02d}", fill=True, align="R")
    p.cell(cols[6], 12, "", fill=True)
    p.ln(16)
    p.set_font("M", "", 8.5)
    p.set_text_color(*SOFT)
    gaps = not_recorded(data)
    note = "Hours are finish minus start, minus lunch, shown as hours:minutes."
    if gaps:
        note += f" {len(gaps)} day{'s' if len(gaps) > 1 else ''} not recorded, so the real total may be higher."
    p.multi_cell(wide, 4.6, note + "\n" + _made(made_at), new_x="LMARGIN", new_y="NEXT")
    return bytes(p.output())


# --- Excel ---

def xlsx(data, made_at):
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
    wb.set_properties({"title": f"Timesheet, {dates(data['start'])}", "author": data["name"]})
    wb.set_calc_mode("auto")
    ws = wb.add_worksheet("Timesheet")
    hexed = lambda c: "#%02x%02x%02x" % c
    fmt = lambda **k: wb.add_format({"font_name": "Arial", "font_size": 11, "valign": "vcenter", "font_color": hexed(INK), **k})
    line = {"bottom": 1, "bottom_color": "#d6d6e8"}
    time = fmt(num_format="h:mm AM/PM", align="right", **line)
    hours = fmt(num_format="[h]:mm", bold=True, align="right", **line)
    note, warn = fmt(font_color=hexed(SOFT), indent=1, **line), fmt(font_color=hexed(WARN), bold=True, indent=1, **line)
    day = fmt(num_format="ddd d mmm", bold=True, align="left", **line)
    head = fmt(bold=True, font_color="#ffffff", bg_color=hexed(INDIGO))
    head_r = fmt(bold=True, font_color="#ffffff", bg_color=hexed(INDIGO), align="right")
    tot, tot_h = fmt(bold=True, bg_color=hexed(PALE)), fmt(bold=True, bg_color=hexed(PALE), num_format="[h]:mm", align="right")
    big, big_h = (fmt(bold=True, font_size=13, font_color="#ffffff", bg_color=hexed(INDIGO), **k)
                  for k in ({}, {"num_format": "[h]:mm", "align": "right"}))

    for i, w in enumerate([14, 11, 12, 11, 11, 10, 18]):
        ws.set_column(i, i, w)
    ws.hide_gridlines(2)
    ws.set_paper(9)
    ws.fit_to_pages(1, 1)
    ws.center_horizontally()
    ws.set_row(0, 30)
    ws.write_string(0, 0, "Timesheet", fmt(bold=True, font_size=20, font_color=hexed(INDIGO)))
    ws.write_string(1, 0, f"{data['name']} ({data['initials']})", fmt(bold=True, font_size=13))
    ws.write_string(2, 0, dates(data["start"]), fmt(font_color=hexed(SOFT)))

    as_time = lambda t: shifts.to_min(t) / 1440
    row, totals = 4, []
    for week in (0, 1):
        ws.write_string(row, 0, f"Week {week + 1}", fmt(bold=True, font_size=12))
        row += 1
        for i, h in enumerate(HEAD):
            ws.write_string(row, i, h, head if i in (0, 6) else head_r)
        row += 1
        first = row
        for d in data["days"][week * 7:week * 7 + 7]:
            ws.set_row(row, 19)
            ws.write_datetime(row, 0, datetime.fromisoformat(d["date"]), day)
            for i, k in enumerate(("start", "lunch_from", "lunch_to", "finish"), 1):
                if d[k]:
                    ws.write_number(row, i, as_time(d[k]), time)
                else:
                    ws.write_blank(row, i, None, time)
            r = row + 1
            # The worked-out value is stored too, because phone previews don't run formulas.
            ws.write_formula(row, 5, f'=IF(OR(B{r}="",E{r}=""),"",E{r}-B{r}-(D{r}-C{r}))', hours,
                             d["minutes"] / 1440 if d["start"] else "")
            ws.write_string(row, 6, d["note"], warn if d["note"] == "Not recorded" else note)
            row += 1
        ws.set_row(row, 19)
        for i in range(7):
            ws.write_blank(row, i, None, tot)
        ws.write_string(row, 0, f"Week {week + 1} total", tot)
        ws.write_formula(row, 5, f"=SUM(F{first + 1}:F{row})", tot_h, data["weeks"][week] / 1440)
        totals.append(f"F{row + 1}")
        row += 2
    ws.set_row(row, 26)
    for i in range(7):
        ws.write_blank(row, i, None, big)
    ws.write_string(row, 0, "Total hours", big)
    ws.write_formula(row, 5, "=" + "+".join(totals), big_h, data["minutes"] / 1440)
    ws.write_string(row + 2, 0, _made(made_at), fmt(font_size=9, font_color=hexed(SOFT)))
    ws.print_area(0, 0, row + 2, 6)
    wb.close()
    return out.getvalue()
