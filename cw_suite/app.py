"""Cooling Water Management Suite. Separate from the MED/RO app: own page, own storage, no shared code.

No site data belongs in this repository. Exchangers and readings are loaded from the uploaded workbooks.
"""
import datetime as dt
import hmac
import io
import os
import re
import sys

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import cw_calc as C                                                                    # noqa: E402
import cw_import as I                                                                  # noqa: E402
from cw_report import survey_report                                                    # noqa: E402
from cw_store import StoreError, open_store, settings_from                             # noqa: E402

st.set_page_config(page_title="Cooling Water Management Suite", layout="wide")

BLUE, ORANGE, AQUA, YELLOW, GREY = "#257de0", "#f47230", "#00b894", "#f2a600", "#7A8A99"
ICON = {C.LOW_FLOW_FOUL: "🔴", C.FOUL: "🔴", C.RESTRICTED: "🟠", C.LOW_UNKNOWN: "🟠", C.THROTTLED: "🟡", C.HIGH: "🔵",
        C.NO_DESIGN: "⚪", C.NO_DATA: "⚪", C.OUT: "⚪", C.OK: "🟢"}
# Remarks that report work done, not the far more common ones that recommend it.
CLEANED = re.compile(r"(clean|m&i|bundle|passivat|hydro.?jet).{0,60}(done|carried out|complete|replaced|place)|"
                     r"(opened|cleaned|new bundle|replaced)", re.I)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ---- access and data ----------------------------------------------------------------------------

def secrets():
    try:
        return st.secrets.to_dict()
    except Exception:           # no secrets file: running on a desktop
        return {}


def gate(sec):
    password = str(sec.get("cw_password", ""))
    if not password:
        if "gcp_service_account" in sec:
            st.error("This app is connected to the site database but has no password. Add `cw_password` to the app's "
                     "secrets to open it.")
            st.stop()
        return
    if st.session_state.get("signed_in"):
        return
    st.title("Cooling Water Management Suite")
    with st.form("sign_in"):
        entered = st.text_input("Password", type="password")
        if st.form_submit_button("Open", type="primary"):
            if hmac.compare_digest(entered.encode(), password.encode()):
                st.session_state.signed_in = True
                st.rerun()
            st.error("Incorrect password.")
    st.stop()


@st.cache_resource(ttl=1800, show_spinner=False)
def get_store():
    return open_store(secrets(), os.environ.get("CW_DATA_DIR", os.path.join(HERE, "data")))


@st.cache_data(ttl=600, show_spinner="Loading survey data...")
def load_all():
    s = get_store()
    register, readings, settings = s.load("register"), s.load("readings"), settings_from(s.load("settings"))
    return register, readings, settings, C.evaluate(readings, register, settings)


def save(jobs, message):
    """jobs: (table, rows, options). Reports success only once the store has accepted everything."""
    done = []
    try:
        for table, rows, how in jobs:
            get_store().save(table, rows, **how)
            done.append(table)
    except StoreError as e:
        load_all.clear()
        part = f" ({', '.join(done)} did go through.)" if done else ""
        st.error(f"NOT SAVED: the database could not be updated.{part} Wait a minute and save again before leaving "
                 f"this page. Detail: {e}")
        st.stop()
    load_all.clear()
    st.session_state.flash = message
    st.session_state.saves = st.session_state.get("saves", 0) + 1
    st.rerun()


def excel(sheets):
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, df in sheets.items():
            df.to_excel(w, sheet_name=name, index=False)
            ws = w.sheets[name]
            ws.freeze_panes = "B2"
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(45, max(len(str(c.value or "")) for c in col) + 2)
    return buf.getvalue()


# ---- shared pieces ------------------------------------------------------------------------------

def filters(reg, key):
    a, b, c = st.columns([1, 2, 1], vertical_alignment="bottom")
    towers = a.multiselect("Tower", sorted(reg["Tower"].unique()), key=key + "_t", placeholder="All towers")
    pool = reg[reg["Tower"].isin(towers)] if towers else reg
    units = b.multiselect("Unit", sorted(pool["Unit"].unique()), key=key + "_u", placeholder="All units")
    critical = c.toggle("Critical only", key=key + "_c")
    if units:
        pool = pool[pool["Unit"].isin(units)]
    return pool[pool["Critical"] == "Yes"] if critical else pool


def status_table(d, height=420):
    show = pd.DataFrame({
        "Exchanger": d["Exchanger"], "Status": d["Status"].map(lambda s: f"{ICON[s]} {s}"),
        "Critical": d["Critical"], "Service": d["Service"], "Unit": d["Unit"], "Tower": d["Tower"],
        "Surveyed": d["Date"], "Flow m³/h": d["Flow"], "% of design": d["Flow %"], "Velocity m/s": d["Velocity"],
        "CW rise °C": d["CW Rise"], "UA % of reference": d["UA %"], "Last UA result": d["Last UA %"], "On": d["UA Date"],
        "Action": d["Action"], "Site remark": d["Remarks"],
    })
    n = st.column_config.NumberColumn
    st.dataframe(show, hide_index=True, height=height, width="stretch", column_config={
        "Exchanger": st.column_config.TextColumn(pinned=True),
        "Surveyed": st.column_config.DateColumn(format="DD-MM-YYYY"), "On": st.column_config.DateColumn(format="DD-MM-YYYY"),
        "Flow m³/h": n(format="%.0f"), "% of design": n(format="%.0f%%"), "Velocity m/s": n(format="%.2f"),
        "CW rise °C": n(format="%.1f"), "UA % of reference": n(format="%.0f%%"), "Last UA result": n(format="%.0f%%"),
        "Action": st.column_config.TextColumn(width="large"), "Site remark": st.column_config.TextColumn(width="large")})


def grid_key(name, rows):
    """An editable grid remembers edits by row number, so it must start afresh when its rows change or are saved."""
    return f"{name}_{hash(tuple(rows))}_{st.session_state.get('saves', 0)}"


def need_data(reg):
    if reg.empty:
        st.info("No exchangers yet. Open **Upload** and add the survey workbooks.")
        st.stop()


# ---- pages --------------------------------------------------------------------------------------

def page_overview():
    reg, _, cfg, ev = load_all()
    st.title("Cooling Water Overview")
    need_data(reg)
    pool = filters(reg, "ov")
    d = C.latest(ev, pool, settings=cfg)
    if d.empty:
        st.info("No exchangers match these filters.")
        return
    att, crit = d["Status"].isin(C.ATTENTION), d["Critical"].eq("Yes")
    wb = C.water_balance(d)
    k = st.columns(5)
    k[0].metric("Exchangers", len(d))
    k[1].metric("Need attention", int(att.sum()))
    k[2].metric("Critical, need attention", f"{int((att & crit).sum())} of {int(crit.sum())}")
    k[3].metric("Heat transfer loss", int(d["Status"].isin([C.LOW_FLOW_FOUL, C.FOUL]).sum()),
                help=f"UA at least {cfg['ua_loss_pct']:.0f}% below the exchanger's own reference, confirmed by the middle of "
                     "its last three usable readings.")
    k[4].metric("Overdue for survey", int(d["Overdue"].sum()), help=f"No reading in the last {cfg['stale_days']:.0f} days.")

    st.subheader("Exchangers, worst first")
    pick = st.pills("Status", [s for s in C.STATUS_ORDER if (d["Status"] == s).any()], selection_mode="multi",
                    format_func=lambda s: f"{ICON[s]} {s} ({int((d['Status'] == s).sum())})", label_visibility="collapsed")
    status_table(d[d["Status"].isin(pick)] if pick else d)

    if not wb.empty:
        st.subheader("Cooling water distribution")
        st.caption("Latest measured flow of each exchanger against its design. Flow above design on one exchanger is water that "
                   "could go to one that is short. The readings of a tower are not all from the same day.")
        long = wb.melt("Tower", ["Above design", "Below design"], var_name="Kind", value_name="m³/h")
        long["label"] = long["m³/h"].map("{:,.0f}".format)
        base = alt.Chart(long).encode(
            y=alt.Y("Tower:N", title=None), yOffset=alt.YOffset("Kind:N", sort=["Above design", "Below design"]),
            x=alt.X("m³/h:Q", title="m³/h", axis=alt.Axis(grid=True, tickCount=5)),
            tooltip=["Tower", "Kind", alt.Tooltip("m³/h:Q", format=",.0f")])
        bars = base.mark_bar(size=13, cornerRadiusEnd=4).encode(color=alt.Color("Kind:N", title=None, legend=alt.Legend(orient="top"),
                             scale=alt.Scale(domain=["Above design", "Below design"], range=[BLUE, ORANGE])))
        st.altair_chart((bars + base.mark_text(align="left", dx=5, color="#1B2A38").encode(text="label:N"))
                        .properties(height=52 * len(wb) + 60), width="stretch")
        st.dataframe(wb, hide_index=True, width="stretch",
                     column_config={c: st.column_config.NumberColumn(format="%.0f") for c in wb.columns[2:]})


def line(df, col, title, color=BLUE, ref=None, ref_label="", events=None, fmt=".0f"):
    d = df.dropna(subset=[col])
    if d.empty:
        st.caption(f"{title}: no usable readings.")
        return
    x = alt.X("Date:T", title=None, axis=alt.Axis(format="%Y", grid=False, tickCount="year"),
              scale=alt.Scale(domain=[df["Date"].min().isoformat(), df["Date"].max().isoformat()]))
    y = alt.Y(f"{col}:Q", title=None, axis=alt.Axis(tickCount=5), scale=alt.Scale(zero=True))
    tip = [alt.Tooltip("Date:T", format="%d-%m-%Y"), alt.Tooltip(f"{col}:Q", format=fmt, title=title), alt.Tooltip("Remarks:N")]
    layers = [alt.Chart(d).mark_line(color=color, strokeWidth=2).encode(x=x, y=y),
              alt.Chart(d).mark_circle(color=color, size=70, opacity=1).encode(x=x, y=y, tooltip=tip)]
    if ref is not None and ref == ref:
        r = pd.DataFrame({"v": [ref], "t": [f"{ref_label} {ref:,.0f}"], "Date": [df["Date"].min()]})
        layers += [alt.Chart(r).mark_rule(color=GREY, strokeDash=[5, 4]).encode(y="v:Q"),
                   alt.Chart(r).mark_text(align="left", dy=-8, dx=4, color="#5A6B7B").encode(x="Date:T", y="v:Q", text="t:N")]
    if events is not None and not events.empty:
        layers.append(alt.Chart(events).mark_rule(color=AQUA, strokeWidth=2).encode(
            x="Date:T", tooltip=[alt.Tooltip("Date:T", format="%d-%m-%Y"), alt.Tooltip("Remarks:N", title="Remark")]))
    st.markdown(f"**{title}**")
    st.altair_chart(alt.layer(*layers).properties(height=230), width="stretch")


def page_exchanger():
    reg, _, cfg, ev = load_all()
    st.title("Exchanger")
    need_data(reg)
    pool = filters(reg, "ex")
    if pool.empty:
        st.info("No exchangers match these filters.")
        return
    order = C.latest(ev, pool, settings=cfg)
    names = dict(zip(order["Exchanger"], order["Service"]))
    key = st.selectbox("Exchanger (worst first)", list(names), format_func=lambda k: f"{k}  ·  {names[k]}" if names[k] else k)
    r = order[order["Exchanger"] == key].iloc[0]
    h = ev[ev["Exchanger"] == key]
    st.markdown(f"### {ICON[r['Status']]} {r['Status']}")
    st.write(r["Action"])
    if h.empty:
        return

    def f(v, dp=0, u=""):
        return "–" if v != v else f"{v:,.{dp}f}{u}"
    k = st.columns(6)
    k[0].metric("Flow", f(r["Flow"], 0, " m³/h"), help=f"Design {f(r['Design Flow'], 0)} m³/h")
    k[1].metric("Of design", f(r["Flow %"], 0, "%"))
    k[2].metric("Tube velocity", f(r["Velocity"], 2, " m/s"))
    k[3].metric("CW rise", f(r["CW Rise"], 1, " °C"))
    k[4].metric("UA of reference", f(r["Last UA %"], 0, "%"),
                help="Newest usable result" + (f", from {r['UA Date']:%d-%m-%Y}." if r["UA Date"] == r["UA Date"] else "."))
    k[5].metric("U", f(r["U"], 0, " W/m²K"), help="Needs the heat transfer area.")
    st.caption(f"Last surveyed {r['Date']:%d-%m-%Y}. {len(h)} surveys since {h['Date'].min():%Y}."
               + (f" Data check: {r['Data Issues']}." if r["Data Issues"] else ""))
    if r["Velocity"] < cfg["min_velocity"]:
        st.warning(f"Tube velocity is below {cfg['min_velocity']:g} m/s, where silt and biofilm settle.")
    if h["UA"].notna().sum() == 0:
        gone = [n for n, c in (("process inlet", "Process In"), ("process outlet", "Process Out"),
                               ("CW supply", "CWS Temp"), ("CW return", "CWR Temp")) if h[c].notna().sum() == 0]
        st.info("Heat transfer cannot be calculated: " + (f"{' and '.join(gone)} temperature has never been recorded."
                if gone else "no survey has all four temperatures passing the checks with a large enough CW rise."))

    # The same remark is often repeated survey after survey; the first one is the event.
    ev_rows = h[h["Remarks"].map(lambda t: bool(CLEANED.search(t)))].drop_duplicates("Remarks")[["Date", "Remarks"]]
    a, b = st.columns(2)
    with a:
        line(h, "Flow", "Cooling water flow, m³/h", ref=r["Design Flow"], ref_label="Design", events=ev_rows)
        temps = h.melt("Date", ["CWS Temp", "CWR Temp", "Process In", "Process Out"], var_name="Point", value_name="°C").dropna()
        if not temps.empty:
            st.markdown("**Temperatures, °C**")
            pts = ["CWS Temp", "CWR Temp", "Process In", "Process Out"]
            st.altair_chart(alt.Chart(temps).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=50)).encode(
                x=alt.X("Date:T", title=None, axis=alt.Axis(format="%Y", grid=False, tickCount="year")), y=alt.Y("°C:Q", title=None),
                color=alt.Color("Point:N", title=None, sort=pts, legend=alt.Legend(orient="top"),
                                scale=alt.Scale(domain=pts, range=[BLUE, ORANGE, AQUA, YELLOW])),
                tooltip=[alt.Tooltip("Date:T", format="%d-%m-%Y"), "Point", alt.Tooltip("°C:Q", format=".1f")])
                .properties(height=230), width="stretch")
    with b:
        line(h, "UA %", "UA, % of reference", ref=100 - cfg["ua_loss_pct"], ref_label="Limit", events=ev_rows)
        line(h, "Approach", "Process outlet above CW supply, °C", events=ev_rows, fmt=".1f")
    if not ev_rows.empty:
        st.caption("Green lines mark the first survey whose remark reports cleaning or maintenance. The work was done before "
                   "that date. Hover over a line to read the remark.")
    st.markdown("**Survey history**")
    cols = ["Date", "Flow", "Flow %", "Velocity", "CWS Valve", "CWR Valve", "CWS Temp", "CWR Temp", "Process In", "Process Out",
            "Duty kW", "LMTD", "UA", "UA %", "U", "Fouling Factor", "Status", "Data Issues", "Remarks"]
    st.dataframe(h[cols].iloc[::-1], hide_index=True, width="stretch", column_config={
        "Date": st.column_config.DateColumn(format="DD-MM-YYYY"),
        **{c: st.column_config.NumberColumn(format="%.0f") for c in ("Flow", "Flow %", "Duty kW", "UA", "UA %", "U")},
        **{c: st.column_config.NumberColumn(format="%.2f") for c in ("Velocity", "LMTD")},
        "Fouling Factor": st.column_config.NumberColumn(format="%.6f")})


def page_entry():
    reg, reads, _, _ = load_all()
    st.title("Enter Survey")
    need_data(reg)
    a, b = st.columns(2)
    unit = a.selectbox("Unit", sorted(reg["Unit"].unique()))
    date = b.date_input("Survey date", dt.date.today(), max_value=dt.date.today(), format="DD/MM/YYYY").strftime("%Y-%m-%d")
    part = reg[reg["Unit"] == unit]
    have = reads[reads["Date"] == date]
    grid = part[["Exchanger", "Service", "Design Flow"]].merge(have.drop(columns=["Date"]), on="Exchanger", how="left")
    text = ["State", "Remarks"]
    grid[text] = grid[text].fillna("")
    st.caption("Leave a cell blank if it was not measured. Record all four temperatures: without the process inlet the heat "
               "transfer cannot be calculated. Use State for isolated or standby exchangers.")
    n = st.column_config.NumberColumn
    edited = st.data_editor(grid, hide_index=True, width="stretch", key=grid_key("survey", [unit, date]), disabled=["Exchanger", "Service", "Design Flow"],
                            column_config={"Flow": n("Flow m³/h", min_value=0.0),
                                           "CWS Valve": n("CWS valve %", min_value=0.0, max_value=100.0),
                                           "CWR Valve": n("CWR valve %", min_value=0.0, max_value=100.0),
                                           **{c: n(f"{c} °C", min_value=0.0, max_value=600.0) for c in
                                              ("CWS Temp", "CWR Temp", "Process In", "Process Out")},
                                           "Remarks": st.column_config.TextColumn(width="large")})
    rows = edited.drop(columns=["Service", "Design Flow"]).assign(Date=date)
    rows[text] = rows[text].fillna("")
    values = [c for c in C.READING_COLUMNS if c not in ("Exchanger", "Date")]
    filled = rows[values].replace("", np.nan).notna().any(axis=1) | rows["Exchanger"].isin(have["Exchanger"])
    rows = rows[filled]
    if not rows.empty:
        bad = C.evaluate(rows, part)
        bad = bad[bad["Data Issues"] != ""]
        for r in bad.to_dict("records"):
            st.warning(f"{r['Exchanger']}: {r['Data Issues']}. Check the reading.")
    if st.button(f"Save {len(rows)} exchangers", type="primary", disabled=rows.empty):
        save([("readings", rows, {"clear_blanks": True})], f"Saved {len(rows)} readings for {unit} on {date}.")


def page_upload():
    reg, reads, _, _ = load_all()
    st.title("Upload")
    t1, t2 = st.tabs(["Survey workbooks", "Critical exchanger list"])
    with t1:
        st.write("Add the unit workbooks as they are. Each exchanger tab is read; readings already stored are updated, never "
                 "duplicated. Nothing is saved until you press Save.")
        files = st.file_uploader("Workbooks", type=["xlsx", "xls"], accept_multiple_files=True, key="surveys")
        got = []
        for f in files:
            unit, tower = I.guess_unit_tower(f.name)
            try:
                res = read_survey(f.getvalue(), f.name)
            except Exception as e:
                st.error(f"{f.name} could not be opened: {e}")
                continue
            if res.register.empty:
                st.error(f"{f.name}: no exchanger survey tabs found, so nothing was read from it. It needs one tab per exchanger "
                         "with a DATE column, like the other units' workbooks.")
                continue
            with st.container(border=True):
                a, b, c = st.columns([3, 2, 1])
                a.markdown(f"**{f.name}**  \n{len(res.register)} exchangers, {len(res.readings):,} readings, "
                           f"{res.readings['Date'].min()} to {res.readings['Date'].max()}")
                unit = b.text_input("Unit", unit, key=f"u_{f.name}")
                tower = c.text_input("Tower", tower, key=f"t_{f.name}")
                if res.notes:
                    with st.expander(f"{len(res.notes)} things to check"):
                        st.dataframe(pd.DataFrame(res.notes), hide_index=True, width="stretch")
                st.caption("Tabs not read (no survey table): " + (", ".join(s.strip() for s in res.skipped) or "none"))
            got.append((res.register.assign(Unit=unit.strip(), Tower=tower.strip()), res.readings))
        if got:
            new_reg, new_reads = (pd.concat([g[i] for g in got], ignore_index=True) for i in (0, 1))
            twice = new_reg.loc[new_reg["Exchanger"].duplicated(), "Exchanger"].tolist()
            if twice:
                st.warning("In more than one workbook: " + ", ".join(twice))
            if st.button(f"Save {len(new_reads):,} readings from {len(got)} workbooks", type="primary"):
                # Register details corrected in the app are kept: a workbook only fills what is blank.
                save([("register", new_reg, {"fill_only": True}), ("readings", new_reads, {})],
                     f"Saved {len(new_reg)} exchangers and {len(new_reads):,} readings.")
    with t2:
        st.write("Marks the critical exchangers and fills in whatever design data the list has. Upload the survey workbooks first.")
        f = st.file_uploader("Critical exchanger list", type=["xlsx", "xls"], key="critical")
        if f and reg.empty:
            st.info("Upload the survey workbooks first.")
        elif f:
            try:
                rows = I.read_critical_list(f.getvalue())
                new, notes = I.apply_critical_list(reg, rows, reads)
            except Exception as e:
                st.error(f"The list could not be read: {e}")
                return
            st.write(f"{len(rows)} lines read. {int((new['Critical'] == 'Yes').sum())} exchangers will be marked critical.")
            if notes:
                st.markdown(f"**{len(notes)} things to check with the site**")
                st.dataframe(pd.DataFrame(notes)[["Exchanger", "Note"]], hide_index=True, width="stretch")
            if rows and st.button("Save critical list", type="primary"):
                save([("register", new[new["Critical"] == "Yes"], {})], "Critical list saved.")


@st.cache_data(show_spinner="Reading workbook...")
def read_survey(data, name):
    return I.read_survey(data, name)


def page_design():
    reg, _, _, _ = load_all()
    st.title("Design Data")
    need_data(reg)
    pool = filters(reg, "ds")
    miss = pool.assign(**{"Still needed": I.missing_design(pool)})
    miss = miss.sort_values(["Critical", "Unit", "Exchanger"], ascending=[False, True, True])
    area = C.with_area(pool)["Area Used"].notna()
    a, b, c = st.columns(3)
    a.metric("Exchangers", len(pool))
    b.metric("Heat transfer area known", int(area.sum()))
    c.metric("Complete", int((miss["Still needed"] == "").sum()))
    st.write("Area is only needed for U in W/m²K and the fouling factor. Flow, duty and the UA trend work without it. Give either "
             "the area, or tube OD, length and count for that exchanger (all shells together).")
    front = ["Exchanger", "Still needed"]
    st.download_button("Download data collection sheet", excel({"Design data": miss[front + [x for x in C.REGISTER_COLUMNS if x != "Exchanger"]]}),
                       "CW_design_data_to_collect.xlsx", XLSX)
    up = st.file_uploader("Upload the completed sheet", type=["xlsx"], key="design_up")
    if up:
        try:
            new = pd.read_excel(up, dtype=object)
        except Exception as e:
            st.error(f"The sheet could not be read: {e}")
            return
        if "Exchanger" not in new:
            st.error("This is not the data collection sheet: it has no Exchanger column.")
            return
        new = new[[x for x in C.REGISTER_COLUMNS if x in new]]
        unknown = sorted(set(new["Exchanger"].dropna().astype(str)) - set(reg["Exchanger"]))
        if unknown:
            st.warning("Not in the register and will be ignored: " + ", ".join(unknown))
        new = new[new["Exchanger"].isin(reg["Exchanger"])]
        text_cells = [f"{r['Exchanger']} {c}" for r in new.to_dict("records") for c in new.columns
                      if c not in C.REGISTER_TEXT and I.to_number(r[c])[1]]
        if text_cells:
            st.error("These cells must be plain numbers and will be left out: " + ", ".join(text_cells[:20]))
        if st.button(f"Save design data for {len(new)} exchangers", type="primary", disabled=new.empty):
            save([("register", new, {})], "Design data saved.")
    st.subheader("Edit here")
    edited = st.data_editor(pool[C.REGISTER_COLUMNS], hide_index=True, width="stretch", disabled=["Exchanger"],
                            key=grid_key("reg", pool["Exchanger"]),
                            column_config={"Critical": st.column_config.SelectboxColumn(options=["", "Yes"]),
                                           "Reference UA": st.column_config.NumberColumn(
                                               "Reference UA kW/K", help="Leave blank to use the exchanger's own history.")})
    same = (edited.fillna("").astype(str) == pool[C.REGISTER_COLUMNS].fillna("").astype(str)).all(axis=1)
    if st.button(f"Save {int((~same).sum())} changed rows", disabled=bool(same.all())):
        save([("register", edited[~same], {"clear_blanks": True})], "Design data saved.")


def page_checks():
    reg, _, cfg, ev = load_all()
    st.title("Data Checks")
    need_data(reg)
    pool = filters(reg, "ck")
    h = ev[ev["Exchanger"].isin(pool["Exchanger"])]
    if h.empty:
        st.info("No readings for this selection.")
        return
    st.subheader("Which units can be judged on heat transfer")
    st.caption("All four temperatures from the same survey are needed. Counts are for the last two years.")
    recent = h[h["Date"] >= h["Date"].max() - pd.DateOffset(years=2)].merge(pool[["Exchanger", "Unit"]], on="Exchanger")
    cover = recent.groupby("Unit").agg(Readings=("Flow", "size"), **{c: (c, "count") for c in
                                       ("Flow", "CWS Temp", "CWR Temp", "Process In", "Process Out")}, Usable=("UA", "count")).reset_index()
    st.dataframe(cover.rename(columns={"Usable": "Usable for heat transfer"}), hide_index=True, width="stretch")
    st.subheader("Readings that fail a physical check")
    st.caption("These temperatures cannot all be right. They are kept but not used for heat transfer.")
    bad = h[h["Data Issues"] != ""].sort_values("Date", ascending=False)
    st.dataframe(bad[["Exchanger", "Date", "Data Issues", "CWS Temp", "CWR Temp", "Process In", "Process Out", "Remarks"]],
                 hide_index=True, width="stretch", column_config={"Date": st.column_config.DateColumn(format="DD-MM-YYYY")})


def page_report():
    reg, _, cfg, ev = load_all()
    st.title("Survey Report")
    need_data(reg)
    pool = filters(reg, "rp")
    a, b = st.columns(2)
    as_of = a.date_input("Readings up to", dt.date.today(), format="DD/MM/YYYY")
    author = b.text_input("Prepared by")
    d = C.latest(ev, pool, as_of=as_of, settings=cfg)
    if d.empty or d["Date"].notna().sum() == 0:
        st.info("No readings for this selection.")
        return
    units, towers = sorted(pool["Unit"].unique()), sorted(pool["Tower"].unique())
    title = ", ".join(units) if len(units) <= 3 else ", ".join(towers)
    st.write(f"{len(d)} exchangers, {int(d['Status'].isin(C.ATTENTION).sum())} needing attention.")
    st.download_button("Download Word report", survey_report(d, title, as_of, cfg, author),
                       f"CW_Survey_Report_{as_of:%Y-%m-%d}.docx", type="primary")
    st.download_button("Download table (Excel)", excel({"Latest": d.drop(columns=["Overdue"])}), f"CW_Latest_{as_of:%Y-%m-%d}.xlsx", XLSX)


def page_settings():
    _, _, cfg, _ = load_all()
    st.title("Settings")
    st.write("Screening limits. They are starting values from general cooling water practice, not contract limits.")
    names = {"low_flow_pct": "Low flow, below % of design", "high_flow_pct": "High flow, above % of design",
             "throttled_valve_pct": "Valve counts as throttled below % open", "ua_loss_pct": "Heat transfer loss, UA % below reference",
             "min_cw_dt": "Smallest usable CW rise, °C", "min_velocity": "Minimum tube velocity, m/s",
             "min_ref_readings": "Readings needed to set a reference", "stale_days": "Survey overdue after, days"}
    with st.form("settings"):
        cols = st.columns(2)
        new = {k: cols[i % 2].number_input(n, value=float(cfg[k]), min_value=0.0) for i, (k, n) in enumerate(names.items())}
        if st.form_submit_button("Save", type="primary"):
            save([("settings", pd.DataFrame({"Setting": list(new), "Value": list(new.values())}), {})], "Settings saved.")
    st.subheader("How it is calculated")
    st.markdown(f"""
- **Duty (kW)** = CW flow × CW rise × {C.KW_PER_M3H_K:.3f}
- **LMTD** uses counter-current flow, with no correction for multi-pass exchangers.
- **UA (kW/K)** = Duty ÷ LMTD. Area does not change, so a falling UA is a falling U. No area is needed.
- **Reference UA** is the value set in Design Data, or the upper quartile of the exchanger's own usable readings.
- **Heat transfer loss** needs both the newest UA and the middle of the last three to be below the limit.
- **U** = UA ÷ area, and **fouling factor** = 1/U − 1/U at reference. Only shown where the area is known.
- **Tube velocity** = design velocity × flow ÷ design flow.
""")


def main():
    gate(secrets())
    logo = os.path.join(HERE, "..", "chembond_logo.png")
    if os.path.exists(logo):
        st.sidebar.image(logo, width="stretch")
    pages = {"Overview": page_overview, "Exchanger": page_exchanger, "Enter Survey": page_entry, "Upload": page_upload,
             "Design Data": page_design, "Data Checks": page_checks, "Report": page_report, "Settings": page_settings}
    choice = st.sidebar.radio("Cooling Water Management Suite", list(pages))
    try:
        store = get_store()
        load_all()
    except StoreError as e:
        st.error("The database could not be read. Nothing has been lost, but the app is locked until it loads so that a save "
                 f"cannot overwrite the stored records. Detail: {e}")
        if st.button("Try again"):
            st.cache_resource.clear()
            st.cache_data.clear()
            st.rerun()
        st.stop()
    if store.kind == "local":
        st.sidebar.warning("Running on local files. Data is kept only on this machine.")
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))
    pages[choice]()


main()
