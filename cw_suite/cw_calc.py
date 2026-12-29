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
    "Tube OD mm", "Tube ID mm", "Tube Count", "Tube Length m", "Tube Passes", "Area m2", "Tube Metal",
    "Last Cleaned", "Typical Process In", "Reference UA", "Notes",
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
    "low_load_pct": 40.0,        # below this % of design duty, UA says little about fouling
    "max_cwr": 45.0,             # C, CW return hotter than this scales and corrodes faster
    "ideal_velocity": 1.0,       # m/s to keep silt moving when working out ideal flow
    "typical_rise": 10.0,        # C, CW rise to design for when the design temperatures are not known
    "flow_error_pct": 5.0,       # clamp-on ultrasonic meter
    "temp_error": 0.5,           # C, each temperature
}

OUT, NO_DATA = "Not in service", "No flow reading"
LOW_FLOW_FOUL = "Low flow and heat transfer loss"
FOUL, RESTRICTED = "Heat transfer loss", "Low flow, valves open"
OVERLOADED = "Short of water for its heat load"
DECLINED, ENOUGH = "Below its own best, meets design", "Below design flow, enough for its load"
THROTTLED, LOW_UNKNOWN = "Low flow, throttled", "Low flow, valve position not recorded"
HIGH, OK, NO_DESIGN = "High flow", "Normal", "No design flow"

# Worst first. Drives ranking everywhere.
STATUS_ORDER = [LOW_FLOW_FOUL, FOUL, RESTRICTED, OVERLOADED, LOW_UNKNOWN, THROTTLED, DECLINED, HIGH, ENOUGH, NO_DESIGN,
                NO_DATA, OUT, OK]
ATTENTION = STATUS_ORDER[:5]

ACTIONS = {
    LOW_FLOW_FOUL: "Backflush with N2 rumbling, then re-measure flow and all four temperatures. If UA does not "
                   "recover, plan cleaning at the next opportunity.",
    FOUL: "Flow is adequate but heat transfer has dropped. Re-check the temperatures; if confirmed, plan cleaning.",
    RESTRICTED: "Valves are open but flow is low, which points to choking or low supply pressure. Backflush with N2 "
                "rumbling and re-measure.",
    LOW_UNKNOWN: "Record both valve positions. If they are open, backflush and re-measure.",
    OVERLOADED: "The heat it is removing needs more water than it gets. If a valve is part closed, open it in steps. If the "
                "valves are open, find water on exchangers with a surplus and check why the process load is high.",
    DECLINED: "Still at or above design heat transfer, but lower than it has been. Watch the next survey.",
    ENOUGH: "No action for flow. Low heat load means it does not need design flow today; re-check when load rises.",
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
    # Design flow / design velocity is the flow area of one pass, so it gives the tubes per pass. With the number of
    # passes that is the tube count, without having to count tubes.
    bore = _num(reg["Design Flow"]) / 3600 / _num(reg["Design Velocity"]).where(lambda x: x > 0)
    per_pass = bore / (math.pi / 4 * (idia / 1000) ** 2)
    reg["Implied Passes"] = _num(reg["Tube Count"]) / per_pass
    tubes = per_pass * _num(reg["Tube Passes"])
    derived = (math.pi * od / 1000 * _num(reg["Tube Length m"]) * tubes).where(~(idia >= od))
    derived = derived.where(derived > 0)
    reg["Area Used"] = entered.fillna(calc).fillna(derived)
    reg["Area Source"] = np.select([entered.notna(), calc.notna(), derived.notna()],
                                   ["entered", "from tube count", "from design velocity"], "")
    rise = _num(reg["Design CWR"]) - _num(reg["Design CWS"])
    reg["Design Rise"] = rise.where(rise > 0)
    reg["Design Duty kW"] = _num(reg["Design Flow"]) * KW_PER_M3H_K * reg["Design Rise"]
    reg["Design LMTD"] = _lmtd(*(_num(reg[c]) for c in ("Design Process In", "Design Process Out", "Design CWS", "Design CWR")))
    reg["Design UA"] = reg["Design Duty kW"] / reg["Design LMTD"]
    return reg


def _lmtd(pin, pout, cws, cwr):
    """lmtd() for whole columns."""
    d1, d2 = pin - cwr, pout - cws
    ok = (d1 > 0) & (d2 > 0)
    d1, d2 = d1.where(ok), d2.where(ok)
    same = (d1 - d2).abs() < 1e-6
    return d1.where(same, (d1 - d2) / np.log((d1 / d2).where(~same, 2.0)))


def _ua(flow, cws, cwr, pin, pout):
    return flow * KW_PER_M3H_K * (cwr - cws) / _lmtd(pin, pout, cws, cwr)


def ua_error_pct(flow, cws, cwr, pin, pout, cfg):
    """One standard error of UA, %, from the instruments alone. Each input is nudged in turn, so the temperatures that
    appear in both duty and LMTD are handled correctly."""
    base = _ua(flow, cws, cwr, pin, pout)
    total = (cfg["flow_error_pct"] / 100) ** 2
    for i in range(1, 5):
        up, down = [flow, cws, cwr, pin, pout], [flow, cws, cwr, pin, pout]
        up[i], down[i] = up[i] + 0.05, down[i] - 0.05
        slope = (_ua(*up) - _ua(*down)) / 0.1
        total = total + (slope * cfg["temp_error"] / base) ** 2
    return np.sqrt(total) * 100


def water_film_htc(velocity, tube_id_mm, temp_c=35.0):
    """Heat transfer coefficient of the cooling water inside the tubes, W/m2K (Gnielinski)."""
    d = tube_id_mm / 1000.0
    mu = 2.414e-5 * 10 ** (247.8 / (temp_c + 273.15 - 140.0))        # Pa s
    k = 0.5650 + 0.00190 * temp_c - 0.0000080 * temp_c ** 2         # W/mK
    re, pr = 994.0 * velocity * d / mu, 4178.0 * mu / k
    if not re > 3000:
        return math.nan
    f = (0.79 * math.log(re) - 1.64) ** -2
    return k / d * (f / 8) * (re - 1000) * pr / (1 + 12.7 * math.sqrt(f / 8) * (pr ** (2 / 3) - 1))


def predict(flow, cws, pin, c_hot, ua):
    """Outlet temperatures and duty of a counter-current exchanger: (process out, CW return, duty kW)."""
    c_cold = flow * KW_PER_M3H_K
    if not (c_cold > 0 and c_hot > 0 and ua > 0 and pin > cws):
        return math.nan, math.nan, math.nan
    lo, hi = min(c_cold, c_hot), max(c_cold, c_hot)
    ntu, cr = ua / lo, lo / hi
    e = ntu / (1 + ntu) if abs(1 - cr) < 1e-9 else (1 - math.exp(-ntu * (1 - cr))) / (1 - cr * math.exp(-ntu * (1 - cr)))
    q = e * lo * (pin - cws)
    return pin - q / c_hot, cws + q / c_cold, q


def what_if(row, flow, ua, cws=None):
    """The same process stream through the same exchanger with another flow, UA or supply temperature."""
    c_hot = row["Duty kW"] / (row["Process In"] - row["Process Out"]) if row["Process In"] > row["Process Out"] else math.nan
    # More water also improves the water film. Only known where tube size and area are; otherwise UA is left alone,
    # which understates the benefit of extra flow.
    od, idia, area, vel = (row.get(c, math.nan) for c in ("Tube OD mm", "Tube ID mm", "Area Used", "Velocity"))
    if area > 0 and idia > 0 and od > idia and vel > 0:
        now, new = water_film_htc(vel, idia), water_film_htc(vel * flow / row["Flow"], idia)
        change = od / idia * (1 / new - 1 / now) / area * 1000        # K/kW
        if change == change and 1 / ua + change > 0:
            ua = 1 / (1 / ua + change)
    return predict(flow, row["CWS Temp"] if cws is None else cws, row["Process In"], c_hot, ua)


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
    t4 = [df[c] for c in ("CWS Temp", "CWR Temp", "Process In", "Process Out")]
    df["LMTD"] = _lmtd(t4[2], t4[3], t4[0], t4[1])
    df["UA"] = (df["Duty kW"] / df["LMTD"]).where(measurable)
    df["UA Error %"] = ua_error_pct(df["Flow"], *t4, cfg).where(df["UA"].notna())
    df["Load %"] = df["Duty kW"] / reg_num("Design Duty kW") * 100
    df["Design UA"] = reg_num("Design UA")
    df["UA % Design"] = df["UA"] / df["Design UA"] * 100
    _estimate(df, reg_num, measurable)
    _ideal_flow(df, reg_num, sound & running, cfg)
    _neighbours(df, reg)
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
    df["Status"] = [_status(r, cfg) for r in df[["Flow", "Flow %", "UA %", "UA Trend %", "UA % Design", "UA Error %", "Load %",
                                                  "Flow % Ideal", "Ideal Set By", "CWS Valve", "CWR Valve", "State",
                                                  "Design Flow"]].to_dict("records")]
    return df


def _estimate(df, reg_num, measurable):
    """HTC where the process inlet was not measured: use its typical (or design) value and show the range.

    Kept in its own columns. It never sets a status, because the result is only as good as the assumed temperature.
    """
    typical = reg_num("Typical Process In")
    assumed = typical.fillna(reg_num("Design Process In"))
    use = measurable & df["Process In"].isna() & df["Process Out"].notna() & (assumed > df["Process Out"])
    df["Assumed Process In"] = assumed.where(use)
    df["Assumed From"] = np.where(~use, "", np.where(typical.notna(), "typical", "design"))
    lo, mid, hi = (_ua(df["Flow"], df["CWS Temp"], df["CWR Temp"], df["Assumed Process In"] + d, df["Process Out"])
                   for d in (5.0, 0.0, -5.0))
    df["UA Estimate"], df["UA Estimate Low"], df["UA Estimate High"] = mid, lo, hi


def _ideal_flow(df, reg_num, usable, cfg):
    """Water the exchanger needs for the heat it is actually removing.

    It is the larger of the flow that carries the heat away within the design temperature rise (and without the return
    passing the hot limit) and the flow that keeps silt moving. The silt flow is never set above design flow.
    """
    rise = reg_num("Design Rise").fillna(cfg["typical_rise"])
    allowed = np.minimum(rise, cfg["max_cwr"] - df["CWS Temp"]).clip(lower=3.0)
    heat = (df["Flow"] * df["CW Rise"] / allowed).where(usable & df["CW Rise"].notna())
    design = df["Design Flow"]
    silt = np.minimum(design / reg_num("Design Velocity") * cfg["ideal_velocity"], design)
    df["Ideal Flow"] = np.fmax(heat, silt.where(heat.notna()))
    df["Ideal Set By"] = np.where(heat.isna(), "", np.where(~(silt > heat), "heat load", "minimum velocity"))
    df["Flow % Ideal"] = df["Flow"] / df["Ideal Flow"] * 100


def _neighbours(df, reg):
    """Change since the exchanger's previous reading, beside the change of the rest of its unit at the same survey."""
    ln = np.log(df["Flow"].where(df["Flow"] > 0))
    step = ln - ln.groupby(df["Exchanger"]).ffill().groupby(df["Exchanger"]).shift()
    df["Flow Change %"] = (np.exp(step) - 1) * 100
    g = step.groupby([df["Exchanger"].map(reg["Unit"]), df["Date"]])
    df["Unit Change %"] = ((np.exp(g.transform("median")) - 1) * 100).where(g.transform("count") >= 6)


def flow_trend(dates, flows, years=3.0, min_n=6):
    """(change per year as % of the current level, p-value) by Theil-Sen slope and Mann-Kendall test."""
    d = pd.DataFrame({"t": pd.to_datetime(dates), "f": flows}).dropna()
    d = d[(d["f"] > 0)]
    d = d[d["t"] >= d["t"].max() - pd.Timedelta(days=365.25 * years)] if len(d) else d
    n = len(d)
    if n < min_n:
        return math.nan, math.nan
    t, f = d["t"].map(pd.Timestamp.toordinal).to_numpy(float) / 365.25, d["f"].to_numpy(float)
    i, j = np.triu_indices(n, 1)
    dt_, df_ = t[j] - t[i], f[j] - f[i]
    keep = dt_ != 0
    slope = float(np.median(df_[keep] / dt_[keep]))
    s = np.sign(df_[keep] * np.sign(dt_[keep])).sum()
    ties = pd.Series(f).value_counts()
    var = (n * (n - 1) * (2 * n + 5) - (ties * (ties - 1) * (2 * ties + 5)).sum()) / 18
    z = 0.0 if s == 0 or var <= 0 else (s - np.sign(s)) / math.sqrt(var)
    return slope / float(np.median(f)) * 100, math.erfc(abs(z) / math.sqrt(2))


def flow_trends(ev):
    return {k: flow_trend(g["Date"].to_numpy(), g["Flow"].to_numpy()) for k, g in ev.groupby("Exchanger")}


def reference_ua(df, reg, cfg):
    """The 'good condition' UA of each exchanger.

    A value set in the register wins. Otherwise it is the upper quartile of the exchanger's own usable
    readings: a level it has actually reached repeatedly, without letting one freak reading set it.
    """
    judged = df[df["UA"].notna() & ~(df["Load %"] < cfg["low_load_pct"])]
    g = judged.groupby("Exchanger")["UA"]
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
    heat = _heat_verdict(r, cfg)
    if not r["Design Flow"] > 0:
        return FOUL if heat == FOUL else NO_DESIGN
    need = r["Flow % Ideal"]
    if r["Flow %"] < cfg["low_flow_pct"]:
        if heat == FOUL:
            return LOW_FLOW_FOUL
        if need >= 90:                              # does not need design flow for the heat it carries today
            return heat or ENOUGH
        valves = [v for v in (r["CWS Valve"], r["CWR Valve"]) if v == v]
        if any(v < cfg["throttled_valve_pct"] for v in valves):
            # A part-closed valve explains the low flow; it does not excuse starving the exchanger.
            return OVERLOADED if need < 90 and r["Ideal Set By"] == "heat load" else THROTTLED
        return RESTRICTED if r["CWR Valve"] == r["CWR Valve"] else LOW_UNKNOWN
    if heat == FOUL:
        return FOUL
    if need < 90 and r["Ideal Set By"] == "heat load":
        return OVERLOADED
    if r["Flow %"] > cfg["high_flow_pct"] and not need < 130:
        return HIGH
    return heat or OK


def _heat_verdict(r, cfg):
    """FOUL, DECLINED or None. Design UA decides where it is known; the exchanger's own history decides otherwise.

    A loss must be larger than the measurement error, be there in repeated readings, and not be a low-load reading.
    """
    if r["Load %"] < cfg["low_load_pct"]:
        return None
    limit = 100 - cfg["ua_loss_pct"]

    def below(pct):
        return pct * (1 + r["UA Error %"] / 100) < limit
    fallen = below(r["UA %"]) and r["UA Trend %"] < limit
    if r["UA % Design"] == r["UA % Design"]:
        return FOUL if below(r["UA % Design"]) else DECLINED if fallen else None
    return FOUL if fallen else None


def is_out(text):
    t = str(text or "").lower()
    return any(w in t for w in ("isolat", "m&i", "s/b", "stand", "stop", "not in", "shut", "u/m", "maint", "blind"))


def latest(evaluated, register, as_of=None, settings=None, trends=None):
    """The register with each exchanger's newest reading beside it, worst first."""
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    ev = evaluated if as_of is None else evaluated[evaluated["Date"] <= pd.Timestamp(as_of)]
    last = ev.groupby("Exchanger").tail(1).drop(columns=["Design Flow", "Design UA", "Reference UA"])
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
    if trends is None:
        trends = flow_trends(ev)
    out["Flow Trend %/yr"] = [trends.get(k, (math.nan,) * 2)[0] for k in out["Exchanger"]]
    out["Trend p"] = [trends.get(k, (math.nan,) * 2)[1] for k in out["Exchanger"]]
    out["Action"] = out["Status"].map(ACTIONS)
    rank = {s: i for i, s in enumerate(STATUS_ORDER)}
    out["_r"] = out["Status"].map(rank)
    out["_c"] = out["Critical"].astype(str).str.lower().ne("yes")
    out["_f"] = out["UA %"].fillna(out["Flow %"])
    return out.sort_values(["_r", "_c", "_f"]).drop(columns=["_r", "_c", "_f"]).reset_index(drop=True)


def water_balance(latest_rows):
    """Per tower: water beyond what each exchanger needs, and water it is short of, against design and ideal flow."""
    d = latest_rows[(latest_rows["Flow"] > 0) & (_num(latest_rows["Design Flow"]) > 0)].copy()
    d["Design"] = _num(d["Design Flow"])
    d["Above design"], d["Below design"] = (d["Flow"] - d["Design"]).clip(lower=0), (d["Design"] - d["Flow"]).clip(lower=0)
    d["Surplus"], d["Short"] = (d["Flow"] - d["Ideal Flow"]).clip(lower=0), (d["Ideal Flow"] - d["Flow"]).clip(lower=0)
    cols = {"Exchangers": ("Exchanger", "count"), "Measured": ("Flow", "sum"), "Design": ("Design", "sum"),
            "Above design": ("Above design", "sum"), "Below design": ("Below design", "sum"),
            "With ideal flow": ("Ideal Flow", "count"), "Surplus": ("Surplus", "sum"), "Short": ("Short", "sum")}
    return d.groupby("Tower").agg(**cols).reset_index()


def htc_blockers(row):
    """What stops this exchanger's HTC being calculated from its latest survey, in the order to fix it."""
    out = []
    names = {"Flow": "CW flow", "CWS Temp": "CW supply temperature", "CWR Temp": "CW return temperature",
             "Process In": "process inlet temperature", "Process Out": "process outlet temperature"}
    gone = [n for c, n in names.items() if not row[c] == row[c]]
    if gone:
        out.append("Measure " + ", ".join(gone))
    elif row["Data Issues"]:
        out.append("Re-measure: " + row["Data Issues"])
    elif not row["UA"] > 0:
        out.append("CW rise too small to calculate a duty")
    if not row["Area Used"] > 0:
        out.append("Tube size, length and passes (or area)")
    return out


def diagnose(r, cfg=None):
    """Findings for one exchanger's latest reading: (level, finding, evidence, what to do). Level 1 is most serious."""
    cfg = {**DEFAULT_SETTINGS, **(cfg or {})}
    out = []

    def add(level, title, why, do):
        out.append({"Level": level, "Finding": title, "Evidence": why, "Do": do})
    if not r["Flow"] > 0:
        return out
    pct, need, unit, step = r["Flow %"], r["Flow % Ideal"], r["Unit Change %"], r["Flow Change %"]
    if r["Data Issues"]:
        add(2, "The temperatures cannot all be right", r["Data Issues"] + ".",
            "Re-measure before acting on any heat transfer result.")
    if need < 90:
        do = ACTIONS[r["Status"]] if r["Status"] in ATTENTION + [THROTTLED] else "Raise the flow when water is available."
        if r["Ideal Set By"] == "heat load":
            add(1, "Not enough water for its heat load", f"It carries {r['Flow']:,.0f} m\u00b3/h; the present load needs about "
                f"{r['Ideal Flow']:,.0f} m\u00b3/h.", do)
        else:
            add(2, "Enough for the heat, too slow to keep clean", f"It carries {r['Flow']:,.0f} m\u00b3/h; about "
                f"{r['Ideal Flow']:,.0f} m\u00b3/h is needed to keep silt moving in the tubes.", do)
    if step < -10 and unit == unit:
        if unit < -7:
            add(1, "Supply problem, not this exchanger",
                f"Its flow changed {step:+.0f}% since the last reading and the whole unit's typical change was {unit:+.0f}%.",
                "Check header pressure, pumps in service and other users before backflushing.")
        elif unit > -4:
            add(1, "Choking in this exchanger or its own piping",
                f"Its flow changed {step:+.0f}% since the last reading while the rest of the unit was steady ({unit:+.0f}%).",
                "Check its valves first, then backflush with N2 rumbling and re-measure.")
    slope, p = r["Flow Trend %/yr"], r["Trend p"]
    if slope < -3 and p < 0.05:
        left = (pct - cfg["low_flow_pct"]) / (-slope * pct / 100) if pct > cfg["low_flow_pct"] else math.nan
        add(2, "Flow is steadily falling",
            f"About {-slope:.0f}% a year over the last three years, which is unlikely to be chance (p = {p:.2f})."
            + (f" At this rate it reaches {cfg['low_flow_pct']:.0f}% of design in {left:.1f} years." if left < 5 else ""),
            "Plan backflushing now and cleaning at the next opportunity.")
    if r["Status"] in (FOUL, LOW_FLOW_FOUL):
        basis = (f"{r['UA % Design']:.0f}% of design" if r["UA % Design"] == r["UA % Design"]
                 else f"{r['UA %']:.0f}% of its own reference; design temperatures are not known, so this is less certain")
        add(1, "Heat transfer loss", f"UA is {basis}. Measurement error is about \u00b1{r['UA Error %']:.0f}%.", ACTIONS[FOUL])
    elif r["Status"] == DECLINED:
        add(3, DECLINED, f"UA is {r['UA %']:.0f}% of its reference but {r['UA % Design']:.0f}% of design.", ACTIONS[DECLINED])
    if r["Load %"] < cfg["low_load_pct"]:
        add(3, "Low heat load", f"It is removing {r['Load %']:.0f}% of design duty, so its UA cannot be used to judge fouling.",
            "Judge it at a survey with normal load.")
    if r["CWR Temp"] > cfg["max_cwr"]:
        add(2 if r["CWR Temp"] < 50 else 1, "Cooling water return is hot",
            f"{r['CWR Temp']:.1f} \u00b0C, above {cfg['max_cwr']:.0f} \u00b0C. Calcium salts are less soluble when hot, so the tube wall "
            "scales first.", "Raise flow, and check hardness, phosphate and the scale inhibitor dose.")
    if r["Velocity"] < cfg["min_velocity"] and not (need < 90 and r["Ideal Set By"] != "heat load"):
        add(2, "Low tube velocity", f"{r['Velocity']:.2f} m/s against a minimum of {cfg['min_velocity']:g}. Silt settles and corrosion "
            "starts under the deposit.", "Raise flow, or backflush more often if it must stay throttled.")
    if pct > cfg["high_flow_pct"] and need > 130:
        add(3, "More water than it needs", f"{r['Flow'] - r['Ideal Flow']:,.0f} m\u00b3/h could be released (CW rise is only "
            f"{r['CW Rise']:.1f} \u00b0C).", "Throttle the return valve in steps and watch the process outlet temperature.")
    return sorted(out, key=lambda x: x["Level"])
