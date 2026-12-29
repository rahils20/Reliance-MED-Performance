"""Word survey report."""
import datetime as dt
from io import BytesIO

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

import cw_calc as C


def _fmt(v, dp=0, unit=""):
    return "-" if v is None or v != v else f"{v:,.{dp}f}{unit}"


def _table(doc, headers, rows, widths):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Light Grid Accent 1"
    t.autofit = False
    repeat = OxmlElement("w:tblHeader")
    repeat.set(qn("w:val"), "true")
    t.rows[0]._tr.get_or_add_trPr().append(repeat)
    for col, w in zip(t.columns, widths):
        col.width = Pt(w)
    for cells, values in [(t.rows[0].cells, headers)] + [(t.add_row().cells, r) for r in rows]:
        for c, v, w in zip(cells, values, widths):
            c.width = Pt(w)
            c.text = ""
            run = c.paragraphs[0].add_run(str(v))
            run.font.size = Pt(8)
            run.bold = values is headers
    for row in t.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    doc.add_paragraph()


def survey_report(latest, title, as_of, settings, author=""):
    d = latest
    doc = Document()
    s = doc.sections[0]
    s.orientation, s.page_width, s.page_height = WD_ORIENT.LANDSCAPE, s.page_height, s.page_width
    s.left_margin = s.right_margin = Pt(40)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10)
    h = doc.add_heading("Cooling Water Exchanger Survey Report", 0)
    h.runs[0].font.color.rgb = RGBColor(0x00, 0x4A, 0xA6)
    doc.add_paragraph(f"{title}  |  Latest readings up to {as_of:%d-%m-%Y}" + (f"  |  Prepared by {author}" if author else ""))

    att, crit = d[d["Status"].isin(C.ATTENTION)], d["Critical"].eq("Yes")
    doc.add_heading("Summary", 1)
    n_loss = int(d["Status"].isin([C.LOW_FLOW_FOUL, C.FOUL]).sum())
    for line in (
        f"{len(d)} exchangers are covered; {int(d['Date'].notna().sum())} have readings.",
        f"{len(att)} need attention, {int((crit & d['Status'].isin(C.ATTENTION)).sum())} of them critical.",
        f"{int((d['Flow % Ideal'] < 90).sum())} have less water than their ideal flow; {int((d['Flow % Ideal'] > 130).sum())} have at "
        "least 30% more than they need.",
        f"{n_loss} show heat transfer loss (UA at least {settings['ua_loss_pct']:.0f}% below design, or below their own reference where "
        "design temperatures are not known).",
        f"Without a usable heat transfer result: {int(d['Last UA %'].isna().sum())}. Temperatures are missing "
        "or fail the checks, or there are too few good readings to set a reference.",
    ):
        doc.add_paragraph(line, style="List Bullet")

    wb = C.water_balance(d)
    if not wb.empty:
        doc.add_heading("Cooling water distribution (m3/h)", 1)
        _table(doc, ["Tower", "Exchangers", "Measured", "Design", "More than needed", "Short of need"],
               [[r["Tower"], r["Exchangers"]] + [_fmt(r[c]) for c in ("Measured", "Design", "Surplus", "Short")]
                for r in wb.to_dict("records")], [90, 80, 100, 100, 130, 130])

    def rows(part, action):
        out = []
        for r in part.to_dict("records"):
            row = [r["Exchanger"] + (" *" if r["Critical"] == "Yes" else ""), r["Service"], r["Unit"],
                   f"{r['Date']:%d-%m-%Y}" if r["Date"] == r["Date"] else "-", _fmt(r["Flow"]), _fmt(r["Ideal Flow"]), _fmt(r["Flow %"], 0, "%"),
                   _fmt(r["Velocity"], 2), _fmt(r["CW Rise"], 1), _fmt(r["UA %"], 0, "%"), r["Status"]]
            out.append(row + [r["Action"]] if action else row)
        return out
    head = ["Exchanger", "Service", "Unit", "Date", "Flow m3/h", "Ideal m3/h", "% design", "Vel. m/s", "CW rise C", "UA % of ref.", "Status"]
    doc.add_heading("Exchangers needing attention", 1)
    if att.empty:
        doc.add_paragraph("None.")
    else:
        _table(doc, head + ["Recommended action"], rows(att, True), [58, 90, 52, 54, 42, 42, 42, 38, 38, 45, 78, 155])
    doc.add_heading("All exchangers", 1)
    _table(doc, head, rows(d, False), [65, 150, 65, 60, 50, 50, 50, 50, 50, 55, 120])
    p = doc.add_paragraph(
        "* Critical exchanger. Ideal flow is the larger of the water needed for the heat being removed now and the water that keeps "
        "silt moving in the tubes. UA is duty divided by log mean temperature difference, compared with the exchanger's own "
        "reference level. It is a screening indicator: it also moves with process load and with small temperature errors, so "
        "confirm with a repeat measurement before opening an exchanger.")
    p.runs[0].font.size = Pt(8)
    doc.add_paragraph(f"Generated {dt.datetime.now():%d-%m-%Y %H:%M}").runs[0].font.size = Pt(8)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def qr_labels(rows, url):
    """Labels for the exchangers, three across. Each opens the app's field page on that exchanger."""
    import segno
    from urllib.parse import quote
    doc = Document()
    rows = rows.to_dict("records")
    t = doc.add_table(rows=0, cols=3)
    for i in range(0, len(rows), 3):
        line = t.add_row()
        line._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, r in zip(line.cells, rows[i:i + 3]):
            png = BytesIO()
            segno.make(f"{url.strip().rstrip('/')}/?ex={quote(r['Exchanger'])}", error="q").save(png, kind="png", scale=8)
            p = cell.paragraphs[0]
            p.alignment = 1
            p.add_run().add_picture(png, width=Pt(110))
            run = p.add_run("\n" + r["Exchanger"])
            run.bold, run.font.size = True, Pt(14)
            p.add_run("\n" + str(r["Service"])[:40]).font.size = Pt(8)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
