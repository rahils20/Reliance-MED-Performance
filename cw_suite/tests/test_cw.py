"""All exchangers here are made up. Do not add site data: this repository is public."""
import datetime as dt
import io
import math
import os
import sys

import numpy as np
import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cw_calc as C                                 # noqa: E402
import cw_import as I                               # noqa: E402
import cw_store as S                                # noqa: E402
from cw_report import survey_report                 # noqa: E402

HEAD = ["DATE", "Actual Flow", "Actual Vel.", "CWS Valve", "CWR Valve", "CWS Tem.", "CWR Tem.",
        "Process Tem.(I/L)", "Process Tem.(O/L)", "Remarks"]


def reg(**kw):
    base = {"Exchanger": "901-S1", "Tower": "T1", "Unit": "U", "Design Flow": 100, "Design Velocity": 1.5}
    return S.tidy(pd.DataFrame([{**base, **kw}]), "register")


def reads(*rows):
    return S.tidy(pd.DataFrame([{"Exchanger": "901-S1", **r} for r in rows]), "readings")


def full(date, flow=100, cws=30, cwr=40, pin=80, pout=40, **kw):
    return {"Date": date, "Flow": flow, "CWS Temp": cws, "CWR Temp": cwr, "Process In": pin, "Process Out": pout, **kw}


def workbook(tabs):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in tabs.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("text,key", [
    ("ME-XXZ901-S02", "901-S2"), ("901-S-213 A", "901-S213A"), ("Z901 S-13AB", "901-S13AB"), ("Z901-S08A/B", "901-S8AB"),
    ("ME-Z901-S- 05", "901-S5"), ("ME-XXZ-901-DP105", "901-DP105"), ("ME-PPZ901-E4009 A", "901-E4009A"),
    ("Summary", None), ("Consolidate Data", None)])
def test_tag_spellings(text, key):
    assert I.tag_key(text) == key


def test_two_tags_in_one_cell():
    assert I.parse_tags("ME-PPZ901-E10/ME-PPZ901-E20") == [("901-E10", ""), ("901-E20", "")]


def test_hand_calculation():
    r = C.evaluate(reads(full("2026-01-01")), reg(**{"Area m2": 200})).iloc[0]
    assert r["Duty kW"] == pytest.approx(100 * 994 * 4.178 / 3600 * 10)
    assert r["LMTD"] == pytest.approx((40 - 10) / math.log(4))
    assert r["UA"] == pytest.approx(r["Duty kW"] / r["LMTD"])
    assert r["U"] == pytest.approx(r["UA"] * 1000 / 200)
    assert r["Velocity"] == pytest.approx(1.5)


def test_fouling_factor_matches_definition():
    r = C.evaluate(reads(full("2026-01-01")), reg(**{"Area m2": 200, "Reference UA": 80})).iloc[0]
    assert r["Fouling Factor"] == pytest.approx(1 / r["U"] - 1 / (80 * 1000 / 200))


def test_impossible_temperatures_are_not_used():
    ev = C.evaluate(reads(full("2026-01-01", cwr=29), full("2026-02-01", pout=25), full("2026-03-01", pin=35),
                          full("2026-04-01", cwr=31)), reg())
    assert ev["UA"].isna().all()
    assert (ev["Data Issues"] != "").tolist() == [True, True, True, False]      # last: sound, but the rise is too small


def test_one_low_ua_is_not_called_a_loss():
    good = [full(f"2025-0{m}-01") for m in range(1, 7)]
    low = dict(cwr=33, pin=80, pout=45)
    one = C.evaluate(reads(*good, full("2025-08-01", **low)), reg()).iloc[-1]
    assert one["UA %"] < 75 and one["Status"] == C.OK
    two = C.evaluate(reads(*good, full("2025-08-01", **low), full("2025-10-01", **low)), reg()).iloc[-1]
    assert two["Status"] == C.FOUL


@pytest.mark.parametrize("row,status", [
    ({"Flow": 60, "CWR Valve": 100, "CWS Valve": 100}, C.RESTRICTED), ({"Flow": 60, "CWR Valve": 20}, C.THROTTLED),
    ({"Flow": 60}, C.LOW_UNKNOWN), ({"Flow": 130}, C.HIGH), ({"Flow": 100}, C.OK), ({"Flow": 0}, C.OUT),
    ({"State": "Isolated"}, C.OUT), ({"State": "Signal problem"}, C.NO_DATA), ({"Remarks": "x"}, C.NO_DATA)])
def test_status(row, status):
    assert C.evaluate(reads({"Date": "2026-01-01", **row}), reg()).iloc[0]["Status"] == status


def test_no_design_flow_is_not_judged():
    assert C.evaluate(reads({"Date": "2026-01-01", "Flow": 50}), reg(**{"Design Flow": None})).iloc[0]["Status"] == C.NO_DESIGN


def survey_tab(rows, tag="ME-XXZ901-S01"):
    return [["TAG NO", tag], ["PRODUCT", "Test cooler"], ["DESIGN FLOW", 100], ["DESIGN VELOCITY", 1.5],
            ["DESIGN TEM.(CWS)", "32 deg C"], [], HEAD] + rows


def test_read_survey():
    d = dt.datetime
    data = workbook({"Summary": [["title"]], "Z901-S01": survey_tab([
        [d(2025, 1, 1), 90, .1, "-", 100, 30, 40, 80, "44,4", "fine"],
        ["26/10/2025", "Isolated", None, None, None, 0, 0, None, None, None],
        [d(2025, 11, 1), 80], [d(2025, 11, 1), 85], ["31/31/2025", 70], [d(2025, 5, 1), 95, None, 4000]])})
    r = I.read_survey(data, "Modified_ZTest_CT-Z9.xlsx")
    x = r.readings.set_index("Date")
    assert r.skipped == ["Summary"]
    assert r.register.iloc[0][["Exchanger", "Unit", "Tower", "Service", "Design Flow", "Design CWS"]].tolist() == \
        ["901-S1", "ZTest", "CT-Z9", "Test cooler", 100, 32]
    assert x.loc["2025-01-01", "Process Out"] == 44.4
    assert x.loc["2025-10-26", "State"] == "Isolated" and math.isnan(x.loc["2025-10-26", "CWS Temp"])
    assert x.loc["2025-11-01", "Flow"] == 85
    assert math.isnan(x.loc["2025-05-01", "CWS Valve"])
    text = " ".join(n["Note"] for n in r.notes)
    for part in ("read as 44.4", "Two rows", "not readable", "earlier than", "not possible"):
        assert part in text


def test_read_older_layout():
    head = [None] * 9 + ["Date", "CW flow (m3/hr)", "CW velocity (m/sec)", "Signal strength  ( % )", "CW I/L valve opening ( % )",
                         "CWO/L valve opening ( % )", "CW  TEMP (0C) inlet", "CW TEMP (0C) outlet", "Process TEMP (0C) inlet",
                         "Process TEMP (0C)  outlet", "Remarks"]
    p = [None] * 9
    r = I.read_survey(workbook({"Z901 S40 ": [head, p + ["Design", 65], p + [dt.datetime(2026, 4, 1), 58, None, 70, 100, 90, 30, 38, 51, 37]]}),
                      "To be modifed_A ,B_CT-Z4.xls")
    assert r.register.iloc[0]["Design Flow"] == 65
    assert r.readings.iloc[0][["Flow", "CWS Valve", "CWR Valve", "CWS Temp", "CWR Temp", "Process In", "Process Out"]].tolist() == \
        [58, 100, 90, 30, 38, 51, 37]


def test_critical_list():
    row = [1, "T1", "U", "ME-XXZ901-S01A/B", "COOLER", 32, 42, 60, 40, .02, .025, 500, 6, None, None] + [None] * 4 + [30, 40, 80, 41]
    bad = [2, "T1", "U", "ME-XXZ901-S02", "COOLER", 32, 42, 60, 40, .021, .019, 500, 6, None, None] + [None] * 8
    gone = [3, "T1", "U", "ME-XXZ999-S09", "COOLER"] + [None] * 20
    r = S.tidy(pd.DataFrame({"Exchanger": ["901-S1A", "901-S1B", "901-S2", "901-S3"]}), "register")
    out, notes = I.apply_critical_list(r, I.read_critical_list(workbook({"Sheet1": [["x"], row, bad, gone]})))
    out = S.tidy(out, "register").set_index("Exchanger")
    assert out["Critical"].tolist() == ["Yes", "Yes", "Yes", ""]
    assert out.loc["901-S1A", "Tube OD mm"] == 25 and math.isnan(out.loc["901-S1A", "Tube Count"])    # count is shared: not guessed
    assert math.isnan(out.loc["901-S2", "Tube OD mm"]) and out.loc["901-S2", "Tube Count"] == 500
    assert len(notes) == 3


def test_merge_rules():
    old = reads({"Date": "2026-01-01", "Flow": 90, "Remarks": "a"}, {"Date": "2026-02-01", "Flow": 80})
    new = reads({"Date": "2026-01-01", "Flow": 95}, {"Date": "2026-03-01", "Flow": 0})
    up = S.merge(old, new, "readings").set_index("Date")
    assert up["Flow"].tolist() == [95, 80, 0] and up.loc["2026-01-01", "Remarks"] == "a"
    assert S.merge(old, new, "readings", fill_only=True).set_index("Date").loc["2026-01-01", "Flow"] == 90
    assert S.merge(old, new, "readings", clear_blanks=True).set_index("Date").loc["2026-01-01", "Remarks"] == ""


class FakeSheet:
    def __init__(self):
        self.cells, self.row_count, self.col_count, self.fail = [], 5, 5, False

    def get_all_values(self, **_):
        rows = [list(r) for r in self.cells]
        while rows and all(v == "" for v in rows[-1]):
            rows.pop()
        return rows

    def resize(self, rows, cols):
        self.row_count, self.col_count = rows, cols

    def update(self, values, where, raw):
        if self.fail:
            raise RuntimeError("quota")
        assert where == "A1" and raw and len(values) <= self.row_count and len(values[0]) <= self.col_count
        self.cells = [list(r) for r in values] + self.cells[len(values):]


@pytest.fixture(params=["local", "cloud"])
def store(request, tmp_path, monkeypatch):
    if request.param == "local":
        return S.LocalStore(str(tmp_path))
    tabs = {}
    s = S.SheetStore(None)
    monkeypatch.setattr(s, "_tab", lambda t, create=False: tabs.setdefault(t, FakeSheet()) if create else tabs.get(t))
    s.tabs = tabs
    return s


def test_store_round_trip_keeps_blank_and_zero_apart(store):
    assert store.load("readings").empty
    store.save("readings", reads({"Date": "2026-01-01", "Flow": 0}, {"Date": "2026-02-01", "CWS Temp": 30.5}))
    got = store.load("readings").set_index("Date")
    assert got.loc["2026-01-01", "Flow"] == 0 and np.isnan(got.loc["2026-02-01", "Flow"])


def test_two_people_saving(store):
    store.save("readings", reads({"Date": "2026-01-01", "Flow": 1}))
    store.save("readings", reads({"Date": "2026-02-01", "Flow": 2}))
    assert store.load("readings")["Flow"].tolist() == [1, 2]


def test_failed_cloud_save_is_reported_and_changes_nothing(monkeypatch):
    sheet, s = FakeSheet(), S.SheetStore(None)
    monkeypatch.setattr(s, "_tab", lambda t, create=False: sheet)
    s.save("readings", reads({"Date": "2026-01-01", "Flow": 1}))
    sheet.fail = True
    with pytest.raises(S.StoreError):
        s.save("readings", reads({"Date": "2026-02-01", "Flow": 2}))
    assert s.load("readings")["Flow"].tolist() == [1]


def test_configured_sheet_never_falls_back_to_local(tmp_path):
    with pytest.raises(S.StoreError):
        S.open_store({"gcp_service_account": {"private_key": "bad"}}, str(tmp_path))


def test_report_builds():
    r = reg(Critical="Yes")
    ev = C.evaluate(reads({"Date": "2026-01-01", "Flow": 60, "CWR Valve": 100}), r)
    assert survey_report(C.latest(ev, r), "U", dt.date(2026, 2, 1), C.DEFAULT_SETTINGS)[:2] == b"PK"


APP = os.path.join(os.path.dirname(__file__), "..", "app.py")


def run_app(tmp_path, monkeypatch, secrets):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("CW_DATA_DIR", str(tmp_path))
    a = AppTest.from_file(APP, default_timeout=60)
    for k, v in secrets.items():
        a.secrets[k] = v
    return a.run()


def test_connected_app_will_not_open_without_a_password(tmp_path, monkeypatch):
    a = run_app(tmp_path, monkeypatch, {"gcp_service_account": {"private_key": "x"}})
    assert "no password" in a.error[0].value and not a.sidebar.radio


def test_password(tmp_path, monkeypatch):
    a = run_app(tmp_path, monkeypatch, {"cw_password": "made-up"})
    assert not a.sidebar.radio
    a.text_input[0].set_value("wrong")
    a.button[0].click().run()
    assert a.error[0].value == "Incorrect password." and not a.sidebar.radio
    a.text_input[0].set_value("made-up")
    a.button[0].click().run()
    assert a.sidebar.radio and not a.exception


DESIGN = {"Design CWS": 30, "Design CWR": 40, "Design Process In": 80, "Design Process Out": 40}


def test_area_without_counting_tubes():
    # 100 m3/h at 1.5 m/s through 20 mm bore is 58.9 tubes a pass
    a = C.with_area(reg(**{"Tube OD mm": 25, "Tube ID mm": 20, "Tube Length m": 6, "Tube Passes": 2})).iloc[0]
    tubes = 100 / 3600 / 1.5 / (math.pi / 4 * 0.02 ** 2) * 2
    assert a["Area Used"] == pytest.approx(math.pi * 0.025 * 6 * tubes) and a["Area Source"] == "from design velocity"


def test_design_ua_decides_where_known():
    good = [full(f"2025-0{m}-01", cwr=41) for m in range(1, 7)]
    low = [full(f"2025-{m}-01", cwr=36, pin=80, pout=46) for m in (10, 11, 12)]
    assert C.evaluate(reads(*good, *low), reg()).iloc[-1]["Status"] == C.FOUL
    easy = {**DESIGN, "Design Process Out": 60}                 # design asks for much less than it can do
    assert C.evaluate(reads(*good, *low), reg(**easy)).iloc[-1]["Status"] == C.DECLINED


def test_low_load_is_not_fouling():
    rows = [full(f"2025-0{m}-01") for m in range(1, 7)] + [full(f"2025-{m}-01", cwr=33, pout=45) for m in (10, 11, 12)]
    assert C.evaluate(reads(*rows), reg()).iloc[-1]["Status"] == C.FOUL
    r = C.evaluate(reads(*rows), reg(**{"Design CWS": 30, "Design CWR": 40})).iloc[-1]
    assert r["Load %"] == pytest.approx(30) and r["Status"] == C.OK


def test_error_of_ua_matches_simulation():
    r = C.evaluate(reads(full("2026-01-01")), reg()).iloc[0]
    g = np.random.default_rng(1)
    n = 40000
    sim = C._ua(*(pd.Series(x) for x in (100 * (1 + g.normal(0, .05, n)), *(v + g.normal(0, .5, n) for v in (30, 40, 80, 40)))))
    assert r["UA Error %"] == pytest.approx(np.std(sim) / r["UA"] * 100, rel=0.03)


def test_ideal_flow():
    d = {"Design CWS": 30, "Design CWR": 40}
    ev = C.evaluate(reads(full("2026-01-01", flow=90, cwr=42), full("2026-02-01", flow=60, cwr=32), full("2026-03-01", flow=60, cwr=40),
                          full("2026-04-01", flow=100, cws=38, cwr=43, pout=45)), reg(**d))
    assert ev["Ideal Flow"].tolist() == pytest.approx([108, 100 / 1.5, 100 / 1.5, 100 * 5 / 7])
    assert ev["Ideal Set By"].tolist() == ["heat load", "minimum velocity", "minimum velocity", "heat load"]
    shut = C.evaluate(reads(full("2026-01-01", flow=60, cwr=50, **{"CWR Valve": 30})), reg(**d)).iloc[0]
    assert shut["Status"] == C.OVERLOADED           # throttled, but starved: must not be passed as intentional
    hot = C.evaluate(reads(full("2026-01-01", flow=90, cwr=44)), reg(**d)).iloc[0]
    assert hot["Status"] == C.OVERLOADED


def test_slow_but_cool_is_not_called_short_for_its_heat():
    r = C.evaluate(reads(full("2026-01-01", flow=85, cwr=33)), reg(**{"Design Velocity": 0.8})).iloc[0]
    assert r["Flow % Ideal"] < 90 and r["Status"] == C.OK


def test_supply_problem_is_told_from_choking():
    tags = [f"901-S{i}" for i in range(1, 9)]
    rg = S.tidy(pd.DataFrame([{"Exchanger": t, "Unit": "U", "Design Flow": 100, "Design Velocity": 1.5} for t in tags]), "register")

    def says(first, others):
        rd = pd.DataFrame([{"Exchanger": t, "Date": "2026-01-01", "Flow": 100} for t in tags]
                          + [{"Exchanger": t, "Date": "2026-02-01", "Flow": first if t == "901-S1" else others} for t in tags])
        la = C.latest(C.evaluate(S.tidy(rd, "readings"), rg), rg)
        return " ".join(x["Finding"] for x in C.diagnose(la[la["Exchanger"] == "901-S1"].iloc[0]))
    assert "Choking" in says(70, 100) and "Supply problem" in says(70, 72)


def test_trend():
    dates = pd.date_range("2024-01-01", periods=9, freq="120D")
    slope, p = C.flow_trend(dates, [100 - 3 * i for i in range(9)])
    assert slope == pytest.approx(-3 / 120 * 365.25 / 88 * 100, rel=0.01) and p < 0.01
    assert C.flow_trend(dates, [100, 90, 104, 97, 101, 95, 103, 98, 100])[1] > 0.3
    assert math.isnan(C.flow_trend(dates[:4], [1, 2, 3, 4])[0])


def test_what_if_returns_the_measured_state_and_conserves_heat():
    rg = reg(**{"Tube OD mm": 25, "Tube ID mm": 20, "Tube Length m": 6, "Tube Passes": 2})
    r = C.latest(C.evaluate(reads(full("2026-01-01")), rg), rg).iloc[0]
    assert C.what_if(r, r["Flow"], r["UA"]) == pytest.approx((40, 40, r["Duty kW"]))
    pout, cwr, q = C.what_if(r, 150, r["UA"])
    assert pout < 40 and q == pytest.approx(150 * C.KW_PER_M3H_K * (cwr - 30))


def test_water_film_against_a_worked_value():
    # Dittus-Boelter at 1.5 m/s, 20 mm, 35 C gives about 6500 W/m2K; the two agree within 15%
    re = 994 * 1.5 * 0.02 / 7.19e-4
    assert C.water_film_htc(1.5, 20) == pytest.approx(0.023 * re ** 0.8 * 4.83 ** 0.4 * 0.622 / 0.02, rel=0.15)


def test_estimate_never_sets_a_status():
    r = C.evaluate(reads(*[full(f"2026-0{m}-01", pin=None) for m in range(1, 7)]), reg(**{"Typical Process In": 80})).iloc[-1]
    assert math.isnan(r["UA"]) and r["UA Estimate Low"] < r["UA Estimate"] < r["UA Estimate High"] and r["Status"] == C.OK


def test_qr_labels():
    from docx import Document
    from cw_report import qr_labels
    d = Document(io.BytesIO(qr_labels(reg(), "https://example.streamlit.app/")))
    assert "901-S1" in d.tables[0].cell(0, 0).text and len(d.inline_shapes) == 1
