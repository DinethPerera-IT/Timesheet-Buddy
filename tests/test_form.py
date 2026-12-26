"""Filling in a workplace's own form. The form here is made up, with the same cells as a real one."""
import io
from datetime import datetime, time, timedelta

import openpyxl
import pytest
from openpyxl.styles import Border, Protection, Side
from pypdf import PdfReader

from app import config, form
from test_jobs import fill
from test_whatsapp import count, meta, phone, settings  # noqa: F401  (fixtures)

URL = "/timesheet/2026-12-14"


@pytest.fixture
def template(tmp_path, monkeypatch):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Timesheet"
    ws["A1"], ws["C3"], ws["R3"], ws["T3"], ws["T34"] = "Example Company", "Employee Name:", "Branch:", "North", "XX"
    ws.page_setup.orientation = "landscape"
    for first in form.WEEKS:
        for i, name in enumerate("Monday Tuesday Wednesday Thursday Friday Saturday Sunday Other".split()):
            r = first + i
            ws[f"A{r}"], ws[f"J{r}"] = name, f'=IF(C{r}="",0,H{r}-C{r}-IF(E{r}="",0,F{r}-E{r}))'
            ws[f"J{r}"].number_format = "h:mm"
            for col in "CEFHRT":
                ws[f"{col}{r}"].protection = Protection(locked=False)
                ws[f"{col}{r}"].border = Border(left=Side("thin"), bottom=Side("medium"))
        ws[f"J{first + 8}"] = f"=SUM(J{first}:J{first + 7})"
        ws[f"L{first + 8}"] = f"=SUM(L{first}:L{first + 7})"
    ws["J31"] = "=J16+J29"
    for a in ("J16", "J29", "J31"):
        ws[a].number_format = "[h]:mm;@"
    ws.merge_cells("E6:F6")
    ws["E6"] = "Lunch"
    ws.protection.sheet = True
    ws.protection.password = "secret"
    b = wb.create_sheet("branches")
    for row in (["Branches"], [None], ["North"], ["South"]):
        b.append(row)
    path = tmp_path / "timesheet-template.xlsx"
    wb.save(path)
    monkeypatch.setattr(config, "TEMPLATE", str(path))
    return path


def sheets(person):
    raw = person.get(URL + ".xlsx").content
    return [openpyxl.load_workbook(io.BytesIO(raw), data_only=v).worksheets[0] for v in (True, False)]


def test_the_form_is_filled_in(ana, template):
    fill(ana)
    shown, kept = sheets(ana)
    assert (shown["F3"].value, shown["T3"].value) == ("Test Person", "North")
    assert (shown["A7"].value, shown["A20"].value) == (datetime(2026, 12, 14), datetime(2026, 12, 21))
    assert [shown[a].value for a in ("C8", "E8", "F8", "H8")] == [time(8), time(12, 30), time(13), time(18)]
    assert [shown[a].value for a in ("C9", "E9", "F9", "H9", "R9")] == [time(8, 10), None, None, time(17, 5), "TP"]
    assert shown["C10"].value is None and shown["R10"].value is None and shown["T10"].value is None   # a day off
    assert shown["T11"].value == "Not recorded"
    assert shown["C21"].value == time(9, 30)
    # The form's own formulas are kept, and phones can still see the results.
    assert kept["J31"].value == "=J16+J29" and str(kept["J8"].value).startswith("=IF")
    assert shown["J31"].value == timedelta(hours=29, minutes=25) and shown["J16"].value == timedelta(hours=18, minutes=25)
    assert kept.protection.sheet and kept.protection.password and not kept["C8"].protection.locked


def test_the_pdf_shows_the_same(ana, template):
    fill(ana)
    r = PdfReader(io.BytesIO(ana.get(URL + ".pdf").content))
    words = r.pages[0].extract_text()
    assert len(r.pages) == 1 and r.pages[0].mediabox.width > r.pages[0].mediabox.height
    for w in ("Example Company", "Test Person", "14/12/2026", "8:10", "17:05", "18:25", "29:25", "Not recorded"):
        assert w in words, w


def test_the_managers_box_is_left_empty(ana, template):
    assert sheets(ana)[0]["T34"].value is None
    assert "XX" not in PdfReader(io.BytesIO(ana.get(URL + ".pdf").content)).pages[0].extract_text()


def test_the_file_is_in_the_persons_name(ana, template):
    wb = openpyxl.load_workbook(io.BytesIO(ana.get(URL + ".xlsx").content))
    assert wb.properties.creator == wb.properties.lastModifiedBy == "Test Person"


def test_choosing_a_branch(ana, template):
    base = {"name": "=1+1", "initials": "=A1", "start": "2026-12-14"}
    assert "<option selected>North</option>" in ana.get("/setup").text
    ana.post("/setup", base | {"branch": "South"})
    fill(ana)
    ws = sheets(ana)[1]
    assert ws["T3"].value == "South" and ws["F3"].data_type == ws["R8"].data_type == "s"
    assert "Choose a branch" in ana.post("/setup", base | {"branch": "Mars"}).text


def test_the_form_needs_a_monday(ana, template):
    assert "choose a Monday" in ana.post("/setup", {"name": "A", "initials": "A", "start": "2026-12-16"}).text


def test_without_a_usable_template_the_plain_layout_is_used(ana, tmp_path, monkeypatch, caplog):
    fill(ana)
    assert "Branch" not in ana.get("/setup").text
    for name, make in (("empty.xlsx", lambda p: openpyxl.Workbook().save(p)), ("broken.xlsx", lambda p: p.write_bytes(b"no"))):
        make(tmp_path / name)
        monkeypatch.setattr(config, "TEMPLATE", str(tmp_path / name))
        assert "29:25" in PdfReader(io.BytesIO(ana.get(URL + ".pdf").content)).pages[0].extract_text()
    assert "isn't laid out as expected" in caplog.text and "can't be opened" in caplog.text


def test_whatsapp_sends_the_form(ana, phone, meta, template):  # noqa: F811
    fill(ana)
    phone.say("timesheet")
    assert [m["document"]["filename"][-4:] for m in meta.sent if m["type"] == "document"] == [".pdf", "xlsx"]
    assert len(meta.files) == 2 and count("outbox", "failed") == 0
