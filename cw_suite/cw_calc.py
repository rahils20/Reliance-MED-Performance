"""Cooling water exchanger calculations. No Streamlit, no storage: tables in, tables out.

Heat transfer area is not needed for most of this. Duty / LMTD gives U x A directly, and the area of an
exchanger does not change, so a fall in UA is a fall in U. Area is only needed to state U in W/m2K and the
fouling factor in m2K/W, so those two appear for the exchangers whose area is known.
"""
import math

import numpy as np
import pandas as pd

# kW per (m3/h x deg C): water at about 35 C, 994 kg/m3 x 4.178 kJ/kgK / 3600 s
KW_PER_M3H_K = 994.0 * 4.178 / 3600.0

REGISTER_COLUMNS = [
    "Exchanger", "Tag", "Unit", "Tower", "Service", "Critical",
    "Design Flow", "Design Velocity", "Design CWS", "Design CWR", "Design Process In", "Design Process Out",
    "Tube OD mm", "Tube ID mm", "Tube Count", "Tube Length m", "Area m2", "Tube Metal",
    "Last Cleaned", "Reference UA", "Notes",
]
READING_COLUMNS = [
    "Exchanger", "Date", "Flow", "CWS Valve", "CWR Valve", "CWS Temp", "CWR Temp",
    "Process In", "Process Out", "State", "Remarks",
]
REGISTER_TEXT = ["Exchanger", "Tag", "Unit", "Tower", "Service", "Critical", "Tube Metal", "Last Cleaned", "Notes"]
READING_TEXT = ["Exchanger", "Date", "State", "Remarks"]

# Screening limits. Editable on the Settings page.
DEFAULT_SETTINGS = {
    "low_flow_pct": 80.0,        # below this % of design flow = low
    "high_flow_pct": 120.0,      # above this = more water than it needs
    "throttled_valve_pct": 60.0, # a valve open less than this explains a low flow
    "ua_loss_pct": 25.0,         # UA this far below the exchanger's reference = heat transfer loss
    "min_cw_dt": 2.0,            # CW temperature rise below this is too small to calculate a duty from
    "min_velocity": 0.9,         # m/s, below this silt settles in the tubes
    "min_ref_readings": 4.0,     # usable readings needed before a reference is set automatically
    "stale_days": 270.0,         # no reading for this long = overdue (surveys are 3 a year)
}

OUT, NO_DATA = "Not in service", "No flow reading"
LOW_FLOW_FOUL = "Low flow and heat transfer loss"
FOUL, RESTRICTED = "Heat transfer loss", "Low flow, valves open"
THROTTLED, LOW_UNKNOWN = "Low flow, throttled", "Low flow, valve position not recorded"
HIGH, OK, NO_DESIGN = "High flow", "Normal", "No design flow"

# Worst first. Drives ranking everywhere.
STATUS_ORDER = [LOW_FLOW_FOUL, FOUL, RESTRICTED, LOW_UNKNOWN, THROTTLED, HIGH, NO_DESIGN, NO_DATA, OUT, OK]
ATTENTION = STATUS_ORDER[:4]

ACTIONS = {
    LOW_FLOW_FOUL: "Backflush with N2 rumbling, then re-measure flow and all four temperatures. If UA does not "
                   "recover, plan cleaning at the next opportunity.",
    FOUL: "Flow is adequate but heat transfer has dropped. Re-check the temperatures; if confirmed, plan cleaning.",
    RESTRICTED: "Valves are open but flow is low, which points to choking or low supply pressure. Backflush with N2 "
                "rumbling and re-measure.",
    LOW_UNKNOWN: "Record both valve positions. If they are open, backflush and re-measure.",
    THROTTLED: "Flow is held low by the valve. Confirm it is intentional and that tube velocity is not below the minimum.",
    HIGH: "Throttle the return valve towards design flow and release the water to exchangers that are short.",
    NO_DESIGN: "Design flow is needed before this exchanger can be judged.",
    NO_DATA: "Measure at the next survey.",
    OUT: "None while isolated. Keep it drained or in circulation, not stagnant.",
    OK: "Continue routine monitoring and periodic backflushing.",
}


def lmtd(process_in, process_out, cws, cwr):
    """Counter-current log mean temperature difference, or NaN if the temperatures cross."""
    d1, d2 = process_in - cwr, process_out - cws
    if not (d1 > 0 and d2 > 0):
        return math.nan
    return d1 if abs(d1 - d2) < 1e-6 else (d1 - d2) / math.log(d1 / d2)


def tube_area(od_mm, length_m, count):
    """Outside tube surface, m2."""
    try:
        a = math.pi * float(od_mm) / 1000.0 * float(length_m) * float(count)
    except (TypeError, ValueError):
        return math.nan
    return a if a > 0 else math.nan


def _num(s):
    return pd.to_numeric(s, errors="coerce")


def with_area(register):
    """Add 'Area Used' (entered area, else tube geometry) and 'Area Source'."""
    reg = register.copy()
    entered = _num(reg["Area m2"])
    entered = entered.where(entered > 0)
    od, idia = _num(reg["Tube OD mm"]), _num(reg["Tube ID mm"])
    calc = pd.Series([tube_area(o, l, n) for o, l, n in
                      zip(od, _num(reg["Tube Length m"]), _num(reg["Tube Count"]))], index=reg.index, dtype=float)
    calc = calc.where(~(idia >= od))        # inside diameter larger than outside: the sizes are wrong
    reg["Area Used"] = entered.fillna(calc)
    reg["Area Source"] = np.where(entered.notna(), "entered", np.where(calc.notna(), "from tubes", ""))
    return reg


def _checks(r, cfg):
    """Physical checks on one reading's temperatures. Returns a list of plain-language problems."""
    out = []
    cws, cwr, pin, pout = r["CWS Temp"], r["CWR Temp"], r["Process In"], r["Process Out"]
    if cwr < cws:
        out.append("CW return colder than supply")
    if pout < cws:
        out.append("Process outlet colder than CW supply")
    if pin < pout:
        out.append("Process inlet colder than outlet")
    if pin < cwr:
        out.append("CW return hotter than process inlet")
    return out


def evaluate(readings, register, settings=None):
    """One row per reading with everything calculated from it."""
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    reg = with_area(register).drop_duplicates("Exchanger").set_index("Exchanger")
    df = readings.copy()
    for c in READING_COLUMNS:
        if c not in df:
            df[c] = "" if c in READING_TEXT else np.nan
        if c not in READING_TEXT:
            df[c] = _num(df[c])
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values(["Exchanger", "Date"]).reset_index(drop=True)

    def reg_num(col):
        s = df["Exchanger"].map(_num(reg[col])).astype(float)
        return s.where(s > 0)

    design, vel, area = reg_num("Design Flow"), reg_num("Design Velocity"), reg_num("Area Used")
    df["Design Flow"] = design
    df["Flow %"] = df["Flow"] / design * 100
    # Velocity always scales from this exchanger's own design figures.
    df["Velocity"] = df["Flow"] / design * vel
    df["CW Rise"] = df["CWR Temp"] - df["CWS Temp"]
    df["Approach"] = df["Process Out"] - df["CWS Temp"]
    issues = [_checks(r, cfg) for r in df[["CWS Temp", "CWR Temp", "Process In", "Process Out"]].to_dict("records")]
    df["Data Issues"] = ["; ".join(i) for i in issues]
    sound = df["Data Issues"].eq("")
    running = df["Flow"] > 0
    measurable = sound & running & (df["CW Rise"] >= cfg["min_cw_dt"])
    df["Duty kW"] = (df["Flow"] * KW_PER_M3H_K * df["CW Rise"]).where(measurable)
    df["LMTD"] = [lmtd(*t) for t in zip(df["Process In"], df["Process Out"], df["CWS Temp"], df["CWR Temp"])]
    df["UA"] = (df["Duty kW"] / df["LMTD"]).where(measurable)
    df["U"] = df["UA"] * 1000 / area

    refs = reference_ua(df, reg, cfg)
    df["Reference UA"] = df["Exchanger"].map(refs["Reference UA"]).astype(float)
    df["UA %"] = df["UA"] / df["Reference UA"] * 100
    # One UA reading moves a lot with process load and small temperature errors, so a loss is only called when
    # the middle of the last three usable readings is low too.
    usable = df.dropna(subset=["UA %"])
    trend = usable.groupby("Exchanger")["UA %"].rolling(3, min_periods=2).median()
    df["UA Trend %"] = trend.reset_index(level=0, drop=True).reindex(df.index)
    df["Fouling Factor"] = (area / 1000 * (1 / df["UA"] - 1 / df["Reference UA"])).clip(lower=0)
    df["Status"] = [_status(r, cfg) for r in df[["Flow", "Flow %", "UA %", "UA Trend %", "CWS Valve", "CWR Valve", "State",
                                                  "Design Flow"]].to_dict("records")]
    return df


def reference_ua(df, reg, cfg):
    """The 'good condition' UA of each exchanger.

    A value set in the register wins. Otherwise it is the upper quartile of the exchanger's own usable
    readings: a level it has actually reached repeatedly, without letting one freak reading set it.
    """
    g = df.dropna(subset=["UA"]).groupby("Exchanger")["UA"]
    auto = g.quantile(0.75).where(g.count() >= cfg["min_ref_readings"])
    fixed = _num(reg["Reference UA"])
    fixed = fixed.where(fixed > 0)
    out = pd.DataFrame({"Reference UA": fixed.combine_first(auto)})
    out["Source"] = np.where(fixed.reindex(out.index).notna(), "set", np.where(out["Reference UA"].notna(), "own history", ""))
    return out


def _status(r, cfg):
    flow = r["Flow"]
    if flow == 0 or (r["State"] and not flow > 0):
        return OUT if flow == 0 or is_out(r["State"]) else NO_DATA
    if not flow > 0:
        return NO_DATA
    limit = 100 - cfg["ua_loss_pct"]
    lost = r["UA %"] < limit and r["UA Trend %"] < limit
    if not r["Design Flow"] > 0:
        return FOUL if lost else NO_DESIGN
    if r["Flow %"] < cfg["low_flow_pct"]:
        if lost:
            return LOW_FLOW_FOUL
        valves = [v for v in (r["CWS Valve"], r["CWR Valve"]) if v == v]
        if any(v < cfg["throttled_valve_pct"] for v in valves):
            return THROTTLED
        return RESTRICTED if r["CWR Valve"] == r["CWR Valve"] else LOW_UNKNOWN
    if lost:
        return FOUL
    return HIGH if r["Flow %"] > cfg["high_flow_pct"] else OK


def is_out(text):
    t = str(text or "").lower()
    return any(w in t for w in ("isolat", "m&i", "s/b", "stand", "stop", "not in", "shut", "u/m", "maint", "blind"))


def latest(evaluated, register, as_of=None, settings=None):
    """The register with each exchanger's newest reading beside it, worst first."""
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    ev = evaluated if as_of is None else evaluated[evaluated["Date"] <= pd.Timestamp(as_of)]
    last = ev.groupby("Exchanger").tail(1).drop(columns=["Design Flow", "Reference UA"])
    # Heat transfer is not measured at every survey, so carry the newest usable result with its own date.
    ua = ev.dropna(subset=["UA %"]).groupby("Exchanger").tail(1)[["Exchanger", "Date", "UA %", "UA Trend %"]]
    ua.columns = ["Exchanger", "UA Date", "Last UA %", "Last UA Trend %"]
    refs = ev.groupby("Exchanger")["Reference UA"].last().rename("Reference UA Used")
    out = (with_area(register).merge(last, on="Exchanger", how="left").merge(ua, on="Exchanger", how="left")
           .merge(refs, on="Exchanger", how="left"))
    out["Status"] = out["Status"].fillna(NO_DATA)
    end = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today().normalize()
    out["Days Since"] = (end - out["Date"]).dt.days
    out["Overdue"] = ~(out["Days Since"] <= cfg["stale_days"])
    out["Action"] = out["Status"].map(ACTIONS)
    rank = {s: i for i, s in enumerate(STATUS_ORDER)}
    out["_r"] = out["Status"].map(rank)
    out["_c"] = out["Critical"].astype(str).str.lower().ne("yes")
    out["_f"] = out["UA %"].fillna(out["Flow %"])
    return out.sort_values(["_r", "_c", "_f"]).drop(columns=["_r", "_c", "_f"]).reset_index(drop=True)


def water_balance(latest_rows):
    """Per tower: flow over design that could be released, and flow short of design."""
    d = latest_rows[(latest_rows["Flow"] > 0) & (_num(latest_rows["Design Flow"]) > 0)].copy()
    diff = d["Flow"] - _num(d["Design Flow"])
    d["Above design"], d["Below design"] = diff.clip(lower=0), (-diff).clip(lower=0)
    d["Design"] = _num(d["Design Flow"])
    out = d.groupby("Tower").agg(Exchangers=("Exchanger", "count"), Measured=("Flow", "sum"), Design=("Design", "sum"),
                                 Above=("Above design", "sum"), Below=("Below design", "sum")).reset_index()
    return out.rename(columns={"Above": "Above design", "Below": "Below design"})
