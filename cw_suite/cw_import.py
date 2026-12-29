"""Reads the site's flow survey workbooks and the critical exchanger list.

Every exchanger tab is found by its header row (a Date column beside a flow column) and its columns are
matched by name, so the differences between units' workbooks do not matter. Nothing is dropped silently:
whatever could not be read, or looks wrong, is returned as a note for the user to see.
"""
import datetime as dt
import io
import math
import re
from dataclasses import dataclass, field

import pandas as pd

from cw_calc import READING_COLUMNS, REGISTER_COLUMNS

_TAG = re.compile(r"(\d{3})-?([A-Z]{1,2})-?(\d+)([A-Z/,&]*)")


def parse_tags(text):
    """'ME-XXZ-901-S206 AB/CD' -> [('901-S206', 'ABCD')]. The site writes the same tag many ways."""
    s = re.sub(r"\s+", "", str(text or "").upper())
    out = []
    for part in re.split(r"[/,&](?=ME-)", s):
        m = _TAG.search(part)
        if m:
            out.append((f"{m[1]}-{m[2]}{int(m[3])}", re.sub(r"[^A-Z]", "", m[4])))
    return out


def tag_key(text):
    """One spelling per exchanger, used as its identity everywhere. None if there is no tag in the text."""
    t = parse_tags(text)
    return t[0][0] + t[0][1] if t else None


@dataclass
class ImportResult:
    register: pd.DataFrame
    readings: pd.DataFrame
    notes: list = field(default_factory=list)      # dicts: Sheet, Date, Note
    skipped: list = field(default_factory=list)    # tabs with no survey table


def guess_unit_tower(filename):
    name = re.sub(r"\.xlsx?$", "", filename.rsplit("/", 1)[-1], flags=re.I)
    m = re.search(r"CT[-_ ]?Z?[-_ ]?(\d+)", name, flags=re.I)
    unit = re.sub(r"[-_ ]*CT[-_ ]?Z?[-_ ]?\d+.*$", "", name, flags=re.I)
    unit = re.sub(r"^\s*(to\s+be?\s+modif[a-z]*|modified)[\s_]*", "", unit, flags=re.I).strip(" _-")
    return unit or name, f"CT-Z{m[1]}" if m else ""


def _clean(v):
    return "" if v is None or (isinstance(v, float) and v != v) or v is pd.NaT else re.sub(r"\s+", " ", str(v)).strip()


def to_number(v):
    """(number or NaN, leftover text, was_corrected)."""
    if isinstance(v, bool):
        return math.nan, "", False
    if isinstance(v, (int, float)):
        return (float(v) if v == v else math.nan), "", False
    s = _clean(v)
    if s in ("", "-", "--"):
        return math.nan, "", False
    if re.fullmatch(r"-?\d+,\d{1,2}", s):               # 24,4 typed for 24.4
        return float(s.replace(",", ".")), "", True
    m = re.fullmatch(r"(-?\d[\d,]*\.?\d*)\s*(%|deg\.? ?c|°c|m3/hr?)?", s, flags=re.I)
    if m:
        return float(m[1].replace(",", "")), "", False
    return math.nan, s, False


def to_date(v):
    if isinstance(v, (dt.datetime, dt.date)) and v is not pd.NaT:
        return pd.Timestamp(v).normalize()
    s = _clean(v)
    if not re.search(r"\d", s):
        return None
    iso = re.match(r"\d{4}-\d{2}-\d{2}", s)
    d = pd.to_datetime(iso[0], errors="coerce") if iso else pd.to_datetime(s, errors="coerce", dayfirst=True)
    return None if pd.isna(d) else pd.Timestamp(d).normalize()


def _field(header):
    h = header.lower()
    if h == "date":
        return "Date"
    if "remark" in h:
        return "Remarks"
    if "valve" in h:
        return "CWS Valve" if re.search(r"cws|i/l|inlet", h) else "CWR Valve" if re.search(r"cwr|o/l|outlet", h) else None
    if "tem" in h:
        inlet, outlet = re.search(r"i/l|inlet", h), re.search(r"o/l|outlet", h)
        if "process" in h:
            return "Process In" if inlet else "Process Out" if outlet else None
        return "CWS Temp" if "cws" in h or inlet else "CWR Temp" if "cwr" in h or outlet else None
    if "flow" in h:
        return "Flow"
    return None


def _find_header(rows):
    for i, row in enumerate(rows[:30]):
        cells = [_clean(v) for v in row]
        if any(c.lower() == "date" for c in cells) and any("flow" in c.lower() for c in cells):
            cols = {}
            for j, c in enumerate(cells):
                f = _field(c) if c else None
                if f and f not in cols:
                    cols[f] = j
            if "Date" in cols and "Flow" in cols:
                return i, cols
    return None, None


def _load(data):
    book = pd.ExcelFile(io.BytesIO(data))
    return {s: book.parse(s, header=None).astype(object).values.tolist() for s in book.sheet_names}


def read_survey(data, filename, unit=None, tower=None):
    g_unit, g_tower = guess_unit_tower(filename)
    unit, tower = unit or g_unit, tower or g_tower
    regs, reads, notes, skipped = [], [], [], []
    today = pd.Timestamp.today().normalize()
    for sheet, rows in _load(data).items():
        head, cols = _find_header(rows)
        key = tag_key(sheet)
        if head is None or key is None:
            skipped.append(sheet)
            continue

        def note(text, date=None):
            notes.append({"Exchanger": key, "Date": date.strftime("%Y-%m-%d") if date is not None else "", "Note": text})

        info = dict.fromkeys(REGISTER_COLUMNS, "")
        info.update(Exchanger=key, Tag=sheet.strip(), Unit=unit, Tower=tower)
        labels = {"PRODUCT": "Service", "SERVICE": "Service", "DESIGN FLOW": "Design Flow",
                  "DESIGN VELOCITY": "Design Velocity", "DESIGN TEM.(CWS)": "Design CWS",
                  "DESIGN TEM.(CWR)": "Design CWR", "TUBE METAL": "Tube Metal"}
        for row in rows[:head]:
            label, val = _clean(row[0]).upper().rstrip(":"), row[1] if len(row) > 1 else None
            if label.startswith("TAG NO") and _clean(val):
                if tag_key(val) == key:
                    info["Tag"] = _clean(val)
                else:
                    note(f"The tab is named {sheet.strip()} but its TAG NO cell says {_clean(val)}. The tab name was used.")
            elif label in labels:
                col = labels[label]
                if col.startswith("Design"):
                    num, text, _ = to_number(val)
                    info[col] = num if num > 0 else ""
                    if text:
                        note(f"{label.capitalize()} is not a number: '{text}'")
                else:
                    info[col] = _clean(val)

        prev, seen = None, {}
        for row in rows[head + 1:]:
            raw = {f: row[j] if j < len(row) else None for f, j in cols.items()}
            if _clean(raw["Date"]).lower().startswith("design"):
                num = to_number(raw["Flow"])[0]
                if num > 0:
                    info["Design Flow"] = num
                continue
            if all(not _clean(v) for v in raw.values()):
                continue
            date = to_date(raw["Date"])
            if date is None:
                if to_number(raw["Flow"])[0] > 0:
                    note(f"Row left out, date not readable: '{_clean(raw['Date'])}'")
                continue
            rec = {"Exchanger": key, "Date": date.strftime("%Y-%m-%d"), "State": "", "Remarks": _clean(raw.get("Remarks"))}
            if rec["Remarks"] in ("0", "-"):
                rec["Remarks"] = ""
            texts = []
            for f in ("Flow", "CWS Valve", "CWR Valve", "CWS Temp", "CWR Temp", "Process In", "Process Out"):
                num, text, fixed = to_number(raw.get(f))
                if fixed:
                    note(f"{f} '{_clean(raw[f])}' read as {num:g}", date)
                if f not in ("Flow", "CWS Valve", "CWR Valve") and num == 0:
                    num = math.nan                     # 0 C is a blank, not a cooling water temperature
                if num < 0 or (f.endswith("Valve") and num > 100):
                    note(f"{f} of {num:g} is not possible and was left blank", date)
                    num = math.nan
                rec[f] = num
                if text:
                    texts.append(text)
                    if f == "Flow":
                        rec["State"] = text
            if not rec["State"] and texts and not rec["Flow"] > 0:
                rec["State"] = texts[0]
            if not rec["State"] and all(rec[f] != rec[f] for f in rec if f not in ("Exchanger", "Date", "State", "Remarks")) \
                    and not rec["Remarks"]:
                continue
            if date > today:
                note("Date is in the future", date)
            if prev is not None and date < prev:
                note(f"Date is earlier than the row above it ({prev:%Y-%m-%d}). Day and month may be swapped.", date)
            prev = date
            if rec["Date"] in seen:
                note("Two rows for this date. The lower one was kept.", date)
                reads[seen[rec["Date"]]] = rec
            else:
                seen[rec["Date"]] = len(reads)
                reads.append(rec)
        regs.append(info)
        if not seen:
            note("No readings on this tab")
    dup = pd.Series([r["Exchanger"] for r in regs]).duplicated()
    for k in {regs[i]["Exchanger"] for i in dup[dup].index}:
        notes.append({"Exchanger": k, "Date": "", "Note": "Two tabs have this tag"})
    return ImportResult(pd.DataFrame(regs, columns=REGISTER_COLUMNS), pd.DataFrame(reads, columns=READING_COLUMNS),
                        notes, skipped)


# ---- critical exchanger list / design data ------------------------------------------------------

_DESIGN = ["Design CWS", "Design CWR", "Design Process In", "Design Process Out",
           "Tube ID mm", "Tube OD mm", "Tube Count", "Tube Length m", "Area m2"]
_ACTUAL = ["CWS Temp", "CWR Temp", "Process In", "Process Out"]


def read_critical_list(data):
    """The 'Critical heat exchanger list' layout: tag in column D, DESIGN block from F, ACTUAL block from T."""
    rows = next(iter(_load(data).values()))
    out = []
    for n, row in enumerate(rows, 1):
        tags = parse_tags(row[3]) if len(row) > 14 else []
        if not tags:
            continue
        rec = {"Row": n, "Tag": _clean(row[3]), "Service": _clean(row[4]).capitalize(), "_tags": tags}
        for j, f in enumerate(_DESIGN):
            v = to_number(row[5 + j])[0]
            rec[f] = v * 1000 if f.endswith("mm") and v < 1 else v
        for j, f in enumerate(_ACTUAL):
            rec["Listed " + f] = to_number(row[19 + j])[0] if len(row) > 19 + j else math.nan
        out.append(rec)
    return out


def apply_critical_list(register, rows, readings=None):
    """Mark the critical exchangers and fill in design data. Returns (register, notes)."""
    reg = register.copy().astype(object)
    base = {}
    for i, k in reg["Exchanger"].items():
        t = parse_tags(k)
        if t:
            base.setdefault(t[0][0], []).append((i, t[0][1]))
    notes, seen = [], {}
    for rec in rows:
        def note(text):
            notes.append({"Exchanger": rec["Tag"], "Date": "", "Note": text})
        hits = [i for b, suffix in rec["_tags"] for i, have in base.get(b, [])
                if not suffix or not have or set(have) <= set(suffix) or set(suffix) <= set(have)]
        if not hits:
            note("On the critical list but not in any survey workbook")
            continue
        if tuple(hits) in seen:
            note(f"Listed twice (rows {seen[tuple(hits)]} and {rec['Row']})")
        seen[tuple(hits)] = rec["Row"]
        od, idia = rec["Tube OD mm"], rec["Tube ID mm"]
        bad_size = idia >= od
        if bad_size:
            note(f"Tube ID {idia:g} mm is not smaller than OD {od:g} mm. Tube sizes were not used.")
        for i in hits:
            reg.at[i, "Critical"] = "Yes"
            pin = rec["Listed Process In"]
            if pin == pin and (readings is None or not readings.loc[readings["Exchanger"] == reg.at[i, "Exchanger"],
                                                                    "Process In"].notna().any()):
                reg.at[i, "Typical Process In"] = pin      # the surveys never record it here
            if not reg.at[i, "Service"]:
                reg.at[i, "Service"] = rec["Service"]
            for f in _DESIGN:
                shared = f in ("Tube Count", "Area m2") and len(hits) > 1
                if rec[f] == rec[f] and not shared and not (bad_size and f in ("Tube ID mm", "Tube OD mm")):
                    reg.at[i, f] = rec[f]
        if len(hits) > 1 and rec["Tube Count"] == rec["Tube Count"]:
            note(f"One tube count ({rec['Tube Count']:g}) is given for {len(hits)} exchangers. "
                 "Is it the total or per exchanger? Area is left blank until confirmed.")
        if readings is not None and len(hits) == 1:
            _compare(rec, reg.at[hits[0], "Exchanger"], readings, note)
    return reg, notes


def _compare(rec, key, readings, note):
    """The list's ACTUAL block should repeat a survey. Say so where it does not."""
    r = readings[readings["Exchanger"] == key]
    r = r[r[_ACTUAL].notna().any(axis=1)].sort_values("Date")
    if r.empty:
        return
    listed = {f: rec["Listed " + f] for f in _ACTUAL if rec["Listed " + f] == rec["Listed " + f]}
    if len(listed) < 2:
        return
    def wrong(row):
        return [f for f, v in listed.items() if row[f] == row[f] and abs(row[f] - v) > 0.3]
    if any(not wrong(row) for row in r.to_dict("records")):
        return
    last = r.iloc[-1]
    note(f"ACTUAL temperatures differ from the latest survey ({last['Date']}): "
         + ", ".join(f"{f} listed {listed[f]:g}, survey {last[f]:g}" for f in wrong(last)))


def missing_design(register):
    """What still has to be collected per exchanger. Nameplate items only: nobody needs to count tubes."""
    from cw_calc import with_area
    reg = with_area(register)
    out = []
    for r in reg.to_dict("records"):
        def blank(c):
            return not to_number(r[c])[0] > 0
        need = [c for c in ("Design Flow", "Design Velocity", "Design CWS", "Design CWR", "Design Process In", "Design Process Out")
                if blank(c)]
        if not r["Area Used"] > 0:
            size = [c for c in ("Tube OD mm", "Tube ID mm", "Tube Length m", "Tube Passes") if blank(c)]
            need = ["Area, or " + ", ".join(size or ["correct tube sizes"])] + need
        out.append("; ".join(need))
    return out
