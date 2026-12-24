import threading
import streamlit as st
import datetime
import pandas as pd
import numpy as np
import io
import os
import time
import math
import joblib
import base64
import altair as alt
from io import BytesIO
from docx import Document
from docx.shared import RGBColor, Pt, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from med_units import MedUnit, MED3

def standardize_dates(date_series):
    """Robust master parser for multi-format date registries.
    Intercepts any format (1-Apr-26, 2026-04-01, 01/04/2026, 01-04-2026) and aligns them.
    All ambiguous numeric formats (slash or hyphen) are treated as DAY-FIRST (DD-MM-YYYY),
    matching the plant's standard convention. Never falls back to pandas' default
    month-first interpretation, which was silently swapping day/month for any
    day-of-month <= 12 (e.g. 09-07-2026 read as 7 September instead of 9 July)."""
    parsed = pd.to_datetime(date_series, format='%d-%b-%y', errors='coerce')
    parsed = parsed.fillna(pd.to_datetime(date_series, format='%d-%b-%Y', errors='coerce'))
    parsed = parsed.fillna(pd.to_datetime(date_series, format='%Y-%m-%d', errors='coerce'))
    parsed = parsed.fillna(pd.to_datetime(date_series, format='%d/%m/%Y', errors='coerce'))
    parsed = parsed.fillna(pd.to_datetime(date_series, format='%d-%m-%Y', errors='coerce'))
    # Final catch-all: force dayfirst=True instead of pandas' default month-first
    # inference, so any leftover ambiguous numeric date is still read as DD-MM-YYYY.
    parsed = parsed.fillna(pd.to_datetime(date_series, errors='coerce', dayfirst=True))

    # ---- Numeric cells --------------------------------------------------------------------------
    # A bare number in a date column used to come back as a 1970 epoch timestamp rather than NaT,
    # because pandas reads plain integers as nanoseconds since 1970. A single stray cell (the Apr-Jul
    # plant file has one holding "20") was therefore enough to inject a phantom 01-Jan-1970 row into
    # the registry, which then widened every "period covered" line and date filter back to 1970.
    #
    # Numbers in a date column are almost always Excel serial dates, so those are converted properly
    # from the 1899-12-30 origin. Anything outside a plausible serial range is rejected as NaT rather
    # than being silently mapped to 1970.
    EXCEL_SERIAL_MIN, EXCEL_SERIAL_MAX = 20000, 60000   # ~1954 to ~2064
    raw = pd.Series(date_series).reset_index(drop=True)
    parsed = pd.Series(parsed).reset_index(drop=True)
    numeric = pd.to_numeric(raw, errors='coerce')
    is_num = numeric.notna() & ~raw.astype(str).str.contains(r'[-/:a-zA-Z]', na=False)
    if is_num.any():
        serial_ok = is_num & numeric.between(EXCEL_SERIAL_MIN, EXCEL_SERIAL_MAX)
        parsed.loc[is_num] = pd.NaT                     # discard the bogus epoch reading
        if serial_ok.any():
            parsed.loc[serial_ok] = pd.to_datetime(
                numeric[serial_ok], unit='D', origin='1899-12-30', errors='coerce'
            )

    # Belt and braces: nothing before 1990 is a real MED-4 operating date.
    parsed = parsed.where(parsed.isna() | (parsed.dt.year >= 1990), pd.NaT)

    parsed.index = pd.Series(date_series).index
    return parsed

def upsert_daily_logs(existing_df, new_df):
    """Merge new_df into existing_df by Date, updating ONLY the columns new_df actually provides for
    matching dates, and leaving every other existing column for that date untouched. New rows are
    appended for dates that don't exist yet.

    This replaces the old concat + drop_duplicates(keep='last') pattern, which does a destructive
    whole-row replace: uploading a narrower file (e.g. HTC-only data) for a date that already has
    operational data would silently wipe that operational data out, since the "new" row for that
    date wouldn't have those columns at all. With separate Operational / HTC / Water Quality bulk
    uploads now sharing the same master registry, that whole-row-replace behavior would destroy data
    on every single upload - this function is what makes running them independently safe.
    """
    new_df = new_df.copy()
    new_df['Date'] = standardize_dates(new_df['Date']).dt.strftime('%Y-%m-%d')
    new_df = new_df.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').set_index('Date')

    if existing_df is None or existing_df.empty or 'Date' not in existing_df.columns:
        return new_df.reset_index()

    existing_df = existing_df.copy()
    existing_df['Date'] = standardize_dates(existing_df['Date']).dt.strftime('%Y-%m-%d')
    existing_df = existing_df.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').set_index('Date')

    # Make sure both frames share the same columns before combining, so combine_first has a clean
    # NaN to fall back on rather than silently dropping a column one side doesn't have.
    for col in new_df.columns:
        if col not in existing_df.columns:
            existing_df[col] = np.nan
    for col in existing_df.columns:
        if col not in new_df.columns:
            new_df[col] = np.nan

    # new_df's non-null values always win (it's the fresh upload); anything new_df leaves null
    # (including entire columns it doesn't cover) falls back to whatever existing_df already had.
    merged = new_df.combine_first(existing_df)
    return merged.reset_index()


# One save at a time across every open session: they all run in one process, and this module is imported
# once, so the lock is shared. It covers the read-merge-write below.
SAVE_LOCK = threading.Lock()


def _cell(v):
    """Comparable form of a registry cell. The sheet stores blanks as 0, so blank and 0 are equal."""
    if v is None or (isinstance(v, float) and v != v):
        return 0.0
    try:
        return round(float(str(v).replace(',', '').strip() or 0), 9)
    except ValueError:
        return str(v).strip()


def merge_session_changes(baseline, session, stored):
    """Apply what THIS session changed to what is stored NOW, so saves from other sessions survive.

    baseline: the registry as this session last loaded or saved it
    session:  the registry as it stands in this session, including the change being saved
    stored:   the registry read from the sheet a moment ago

    Only cells that differ between baseline and session are written over the stored ones. Rows the
    session removed are removed; rows somebody else added or removed stay that way. Columns the session
    does not carry (the registry editor shows a subset) are left as stored.
    """
    def by_date(df):
        if df is None or df.empty or 'Date' not in df.columns:
            return [], {}
        df = df.copy()
        df['Date'] = standardize_dates(df['Date']).dt.strftime('%Y-%m-%d')
        df = df.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').set_index('Date')
        return list(df.columns), df.astype(object).to_dict('index')

    base_cols, base = by_date(baseline)
    my_cols, mine = by_date(session)
    their_cols, theirs = by_date(stored)

    if not theirs:
        their_cols, theirs = base_cols, base    # the sheet was emptied: restore from what we last saw

    out = {d: dict(row) for d, row in theirs.items() if d in mine or d not in base}
    for d, row in mine.items():
        old = base.get(d)
        changed = [c for c, v in row.items() if _cell(v) != _cell((old or {}).get(c))]
        if d not in out:
            if old is None or changed:
                out[d] = {**(old or {}), **row}
            continue
        for c, v in row.items():
            if c in changed or _cell(v) == _cell(out[d].get(c)):
                out[d][c] = v
    cols = my_cols + [c for c in their_cols if c not in my_cols]
    dates = sorted(out)
    return pd.DataFrame({'Date': dates, **{c: [out[d].get(c, np.nan) for d in dates] for c in cols}})


# Readings the Operational bulk sheet has no column for, so the only way they reach the registry is
# by being typed in on the Inputs tab and saved. Before this existed they lived only in the session:
# once the browser closed they were gone and could not be retrieved for past dates.
MANUAL_ONLY_FIELDS = {
    # registry column            : session var
    'Sea Water Pressure': 'sw_press',
    'LP Steam Pressure': 'stm_press',
    'Brine Discharge Pressure': 'brine_press',
    'CW Flow': 'cw_flow',
    'Condensate Conductivity': 'cond_cond',
}

def _is_blank_remark(v):
    """True for a remark that carries no text. save_database() fills NaN with 0, so an empty remark
    comes back from the sheet as 0 / '0' / '0.0' and must not be shown as if someone typed '0'."""
    s = str(v).strip() if v is not None else ""
    return s.lower() in ("", "0", "0.0", "nan", "none", "null", "na")

def blank_remarks_to_nan(series):
    """Bulk uploads used to write Remarks = "" for every row. upsert_daily_logs treats "" as a real
    value, so re-uploading a sheet that covers past dates wiped the remarks typed for those dates.
    Blank remarks are turned into NaN so the merge keeps whatever remark the registry already has."""
    return series.where(~series.map(_is_blank_remark), np.nan)

# MED GLOBAL CONSTANTS
# ---------------------------------------------------------------------------------------------
# MRA PREDICTOR SPECIFICATION (revised for Reliance, replacing the original 2014 7-input model)
#
# One row per predictor, so the live prediction, the variance table, the training pipeline and the
# bulk template all read from a SINGLE definition. Adding or removing a predictor is now a one-line
# change here rather than eight parallel edits that could silently drift out of alignment.
#
#   coef_key      key used in the saved calibration config
#   db_column     column name in the master registry / training CSV
#   live_var      session-state variable feeding the live daily prediction
#   label         human-readable name shown in the UI
#   fallback_base provisional reference value, used ONLY until a calibration writes the real
#                 post-cleaning mean for this plant (see BASE_ prefixed keys in the config)
#
# Anti_PPM (antiscalant residual) was REMOVED at Reliance's instruction - the residual measurement
# was judged unreliable and was degrading the fit. Its contribution at the old baseline dosing
# (-7.0301 x 4.82 ppm = -33.885) has been folded into the default intercept below, so a provisional
# prediction made at typical dosing lands in the same place it used to rather than jumping ~34 m3/h.
#
# LLP steam flow/temperature, 1st effect flow, desuperheating water flow and FFC tube side pressure
# were requested but are NOT included: the first three could not be mapped to an existing tag with
# confidence, and the last two have no column or history in the registry. Columns for the latter two
# are reserved in EXACT_DB_COLUMNS so capture can begin now and they can join the model later.
MED_MRA_PARAMS = [
    # coef_key,          db_column,                    live_var,         label,                          fallback_base
    ("LP_Steam",         "LP Steam consumption",       "steam",          "LLP steam flow",                 69.91),
    ("Steam_Inlet_Temp", "Steam Inlet Temp",           "steam_in_t",     "Motive steam inlet temperature",         175.79),
    ("SW_Feed_Total",    "Sea Water Feed",             "sw_total",       "Seawater feed to MED",         2029.77),
    ("Press_1st",        "1st effect vapour pressure", "mra_press",      "1st effect pressure",           235.40),
    ("Temp_1st",         "1st Effect Vapour Temp",     "mra_t1",         "1st effect vapour temperature",  69.73),
    ("Brine_Temp_1st",   "1st effect brine temp",      "mra_bt1",        "1st effect brine temperature",   66.49),
    ("Cond_Flow",        "Condensate Return",          "cond_flow",      "Condensate flow",               101.15),
    ("Brine_11th_Temp",  "11th Effect Brine Temp",     "brine_11",       "Brine temperature",              42.27),
    ("Feed_1st_Flow",    "HTC1_Feed_Flow",             "htc1_feed_flow", "1st effect flow",               523.35),
]

# Requested but NOT included, because the plant records contain no data for them:
#   - Desuperheating Water Flow : no column anywhere in the operational sheet.
#   - FFC Tube Side Pressure    : the sheet carries FFC inlet/outlet TEMPERATURES only, no pressure.
# Both are reserved in EXACT_DB_COLUMNS so capture can start now and they can join the model later.
#
# Note on "Brine Temperature": this maps to 11th Effect Brine Temp (Z711TIT411), NOT Brine Discharge
# Temp (Z711TIT421). The discharge tag is present as a column but is EMPTY on every row of the
# Apr-Jul plant file, so fitting against it would have trained a permanently dead input.
#
# Fallback baselines above are the Apr-Jul 2026 operating means from the plant file, replaced by the
# real post-cleaning means as soon as a calibration is committed (stored as BASE_<coef_key>).
MRA_UNAVAILABLE_PARAMS = ["Desuperheating Water Flow", "FFC Tube Side Pressure"]

MRA_COEF_KEYS   = [p[0] for p in MED_MRA_PARAMS]
MRA_DB_COLUMNS  = [p[1] for p in MED_MRA_PARAMS]
MRA_LIVE_VARS   = [p[2] for p in MED_MRA_PARAMS]
MRA_LABELS      = [p[3] for p in MED_MRA_PARAMS]
N_MRA_PREDICTORS = len(MED_MRA_PARAMS)

# Provisional references. These are overwritten per-plant by the calibration run, which stores the
# actual mean of each predictor over the clean post-cleaning window under "BASE_<coef_key>". That
# is what the deviation column in the variance table is supposed to measure against - this plant
# when clean, not a generic design figure.
MRA_BASELINE = {p[0]: p[4] for p in MED_MRA_PARAMS}

# Default coefficients. The six predictors carried over from the previous model keep their 2014
# values; the four newly added inputs start at 0.0 because no fit exists for them yet. "calibrated"
# stays 0 until a real calibration is committed, which drives the warning banner on the dashboard.
# This is deliberately a PROVISIONAL state, not a pretend-fitted model.
MED_MRA_COEF_DEFAULT = {
    "model_type": "OLS",
    "calibrated": 0,
    # No fitted coefficients exist for this predictor set yet. Every weight starts at zero and the
    # intercept holds the mean observed production, so an uncalibrated model returns a sensible
    # constant instead of a confident-looking number derived from a different set of inputs.
    "Intercept": 677.96,
    "LP_Steam": 0.0, "Steam_Inlet_Temp": 0.0, "SW_Feed_Total": 0.0, "Press_1st": 0.0,
    "Temp_1st": 0.0, "Brine_Temp_1st": 0.0, "Cond_Flow": 0.0, "Brine_11th_Temp": 0.0,
    "Feed_1st_Flow": 0.0,
}

# Kept as an alias so nothing that still imports the old name breaks.
MRA_COEF_2014 = MED_MRA_COEF_DEFAULT

BASE_EFFECTS = pd.DataFrame({
    "Effect ID": [f"Effect {i}" for i in range(1, 12)],
    "Base Vapor (°C)": np.round(np.linspace(69.0, 42.0, 11), 1),
    "Base Brine (°C)": np.round(np.linspace(66.3, 40.0, 11), 1),
    "Base HTC": np.round(np.linspace(2800.0, 1500.0, 11), 1) 
})

WATER_SPECS = {
    "Feed": {
        "pH": {"lim": (7.5, 9.2), "var": "f_ph", "db_col": "Feed_pH", "avg": 8.14},
        "Turbidity (NTU)": {"lim": (0.0, 5.0), "var": "f_turb", "db_col": "Feed_Turbidity", "avg": 3.2},
        "TSS (ppm)": {"lim": (0.0, 10.0), "var": "f_tss", "db_col": "Feed_TSS", "avg": 6.5},
        "TDS (ppm)": {"lim": (0.0, 42000.0), "var": "f_tds", "db_col": "Feed_TDS", "avg": 41000.0},
        "Total Alkalinity": {"lim": (160.0, 190.0), "var": "f_alk", "db_col": "Feed_Alkalinity", "avg": 170.0},
        "Calcium Hardness": {"lim": (950.0, 1100.0), "var": "f_ca", "db_col": "Feed_Calcium", "avg": 1040.0},
        "Mg Hardness": {"lim": (5400.0, 5700.0), "var": "f_mg", "db_col": "Feed_MgHardness", "avg": 5550.0},
        "Total Hardness": {"lim": (0.0, 7000.0), "var": "f_hard", "db_col": "Feed_TotalHardness", "avg": 6640.0},
        "Conductivity (μs/cm)": {"lim": (0.0, 70000.0), "var": "f_cond", "db_col": "Feed_Cond", "avg": 57000.0},
        "Silica": {"lim": (0.0, 0.67), "var": "f_sio2", "db_col": "Feed_Silica", "avg": 0.3},
        "Chlorides": {"lim": (21000.0, 22000.0), "var": "f_cl", "db_col": "Feed_Chlorides", "avg": 21500.0},
        "Sulphate": {"lim": (3050.0, 3250.0), "var": "f_so4", "db_col": "Feed_Sulphate", "avg": 3150.0},
        "Sulphide": {"lim": (0.0, 1.0), "var": "f_sulfide", "db_col": "Feed_Sulphide", "avg": 0.0}
    },
    "Product": {
        "pH": {"lim": (5.5, 7.0), "var": "p_ph", "db_col": "Product_pH", "avg": 6.5},
        "Turbidity (NTU)": {"lim": (0.0, 1.0), "var": "p_turb", "db_col": "Product_Turbidity", "avg": 0.1},
        "Conductivity (μs/cm)": {"lim": (0.0, 15.0), "var": "p_cond", "db_col": "Product_Cond", "avg": 4.6},
        "TDS (ppm)": {"lim": (0.0, 10.0), "var": "p_tds", "db_col": "Product_TDS", "avg": 2.5},
        "Total Alkalinity": {"lim": (0.0, 10.0), "var": "p_alk", "db_col": "Product_Alkalinity", "avg": 2.0},
        "Calcium Hardness": {"lim": (0.0, 1.0), "var": "p_ca", "db_col": "Product_Calcium", "avg": 0.0},
        "Mg Hardness": {"lim": (0.0, 1.0), "var": "p_mg", "db_col": "Product_MgHardness", "avg": 0.0},
        "Total Hardness": {"lim": (0.0, 0.1), "var": "p_hard", "db_col": "Product_TotalHardness", "avg": 0.0},
        "Total Iron": {"lim": (0.0, 0.1), "var": "p_iron", "db_col": "Product_Iron", "avg": 0.05},
        "Silica": {"lim": (0.0, 0.02), "var": "p_sio2", "db_col": "Product_Silica", "avg": 0.0},
        "Chlorides": {"lim": (0.0, 5.0), "var": "p_cl", "db_col": "Product_Chlorides", "avg": 0.0},
        "Sulphate": {"lim": (0.0, 1.0), "var": "p_so4", "db_col": "Product_Sulphate", "avg": 0.0}
    }
}

# Brine water analysis - right-hand block of the 'Feed & Brine Water Analysis' sheet.
# The sheet lists no specified limits for brine, so these are tracked/trended, not pass-fail graded.
# --- Display subset for product water -------------------------------------------------------------
# Reliance asked for the Product analysis to stay in the tool but show pH and conductivity ONLY.
# This governs the on-screen matrix only: WATER_SPECS["Product"] is unchanged, every Product_* column
# is still written by the Desal Analysis bulk upload, and the Word reports still carry the full set.
PRODUCT_DISPLAY_PARAMS = ["pH", "Conductivity (\u03bcs/cm)"]

# --- Colour convention for measured vs derived values ---------------------------------------------
# Reliance asked for entered and calculated figures to be visually distinct. One convention is used
# everywhere: BLUE = a number a person typed or uploaded, GREEN = a number the tool worked out from
# those inputs. The label text repeats the distinction so it survives greyscale printing.
COLOR_INPUT = "#0072FF"     # measured / entered
COLOR_CALC  = "#00875A"     # derived / calculated

_LEGEND_HTML = (
    f"<span style='color:{COLOR_INPUT};font-weight:600'>&#9632; Measured input</span>"
    f"&nbsp;&nbsp;&nbsp;<span style='color:{COLOR_CALC};font-weight:600'>&#9632; Calculated value</span>"
)


def _fmt_metric(value, unit="", derived=False, dp=2):
    """Render a value in the convention above. `derived=True` marks a calculated figure."""
    col = COLOR_CALC if derived else COLOR_INPUT
    try:
        txt = f"{float(value):,.{dp}f}"
    except (TypeError, ValueError):
        txt = "-"
    return f"<span style='color:{col};font-weight:600'>{txt}</span>{(' ' + unit) if unit else ''}"


BRINE_SPECS = {
    "pH": {"var": "b_ph", "db_col": "Brine_pH", "avg": 8.4},
    "Turbidity (NTU)": {"var": "b_turb", "db_col": "Brine_Turbidity", "avg": 14.0},
    "Conductivity (μs/cm)": {"var": "b_cond", "db_col": "Brine_Cond", "avg": 80500.0},
    "TDS (ppm)": {"var": "b_tds", "db_col": "Brine_TDS", "avg": 52325.0},
    "Total Alkalinity": {"var": "b_alk", "db_col": "Brine_Alkalinity", "avg": 218.0},
    "Calcium Hardness": {"var": "b_ca", "db_col": "Brine_Calcium", "avg": 1790.0},
    "Mg Hardness": {"var": "b_mg", "db_col": "Brine_MgHardness", "avg": 10710.0},
    "Total Hardness": {"var": "b_hard", "db_col": "Brine_TotalHardness", "avg": 12500.0},
    "Silica": {"var": "b_sio2", "db_col": "Brine_Silica", "avg": 0.0},
    "Chlorides": {"var": "b_cl", "db_col": "Brine_Chlorides", "avg": 31200.0},
}
# Resolved after WATER_SPECS so the limits/vars/db_cols stay in one place.
PRODUCT_DISPLAY_SPECS = {k: v for k, v in WATER_SPECS["Product"].items() if k in PRODUCT_DISPLAY_PARAMS}


EXACT_DB_COLUMNS = [
    "Date", "Sea Water Upper", "Sea Water Lower", "Sea Water Feed", "Sea Water Pressure",
    "Brine Water Return", "Desal production", "LP Steam consumption", "LP Steam Pressure",
    "Condensate Return", "condensate temp", "Condensate Conductivity",
    "1st Effect Vapour Temp", "1st effect brine temp", "11th Effect Brine Temp", "Feed Temp to Cold Group",
    "Intermediate Effects Avg Brine Temp", "Delta T", "1st effect vapour pressure", "Brine Discharge Temp", "Brine Discharge Pressure",
    "Sea Water cond I/L temp", "Sea Water Condenser O/L Temp", 
    # NOTE: "STEC" and "Overall HTC" are retained as columns ONLY so historical rows already written
    # to the cloud sheet remain readable. Both were removed from the tool at Reliance's request and
    # are no longer calculated, populated, displayed or reported.
    "CW supply", "CW Return", "CW Flow", "Gross production", "GOR", "STEC", "Overall HTC", "1st Effect HTC", 
    "Residual", "Antiscalant (kg)", "Antifoam (kg)", "Anti_PPM", "Foam_PPM", "Area_1st", "Area_Overall", "Remarks",
    # --- Operational sheet extras ---
    "Steam Inlet Temp", "Recovery", "Conversion", "Steam Economy", "Overall Delta T",
    "Anti_PPM_Hot", "Anti_PPM_Brine", "Anti_PPM_Cold",
    # --- Reserved for the two MRA tags Reliance requested that have no history yet. Capturing them
    #     from now on means they can be added to the model once enough rows accumulate.
    "Desuperheating Water Flow", "FFC Tube Side Pressure",
    # --- 1st Effect HTC sheet: its OWN inputs. "Feed flow" here is flow to the 1st effect (~514 m3/hr)
    #     and "Feed Temp" here is the AVG BRINE TEMP OF EFFECTS 4,5,6,7 (~49C) - both are physically
    #     different measurements from the identically-named columns on the Overall-HTC sheet.
    "HTC1_Feed_Flow", "HTC1_Product_Flow", "HTC1_Cond_Flow", "HTC1_Steam_TPH",
    "HTC1_Feed_Temp_Eff4to7", "HTC1_Brine_Temp", "HTC1_Vapor_Temp", "HTC1_Cond_Temp",
    "HTC1_dT1", "HTC1_dT2", "HTC1_LMTD", "HTC1_Q_Steam", "HTC1_Fouling", "HTC1_Rf",
    # --- Overall HTC sheet: its OWN inputs. "Feed flow" here is TOTAL seawater feed (~2062 m3/hr)
    #     and "Feed Temp" here is the FEED TEMP TO COLD GROUP (~40C). Area is 11x12950x1.15.
    "HTCO_Feed_Flow", "HTCO_Product_Flow", "HTCO_Cond_Flow", "HTCO_Steam_TPH",
    "HTCO_Feed_Temp_ColdGrp", "HTCO_Brine_Disch_Temp", "HTCO_Vapor_Temp", "HTCO_Cond_Temp",
    "HTCO_dT1", "HTCO_dT2", "HTCO_LMTD", "HTCO_Q_Steam", "HTCO_Fouling", "HTCO_Rf",
    # --- Chemicals doses sheet: antiscalant (Kem Watreat r 3687) + antifoam (Kem Antifoam 1795).
    #     Dosing derived from tank level drop: (Initial + Top-up - Final) over N hrs -> LPH -> Kg/hr -> PPM.
    "AS_Initial", "AS_Topup", "AS_Final", "AS_LevelDrop", "AS_Hours", "AS_LPH", "AS_KgHr", "AS_PPM",
    "AF_Initial", "AF_Topup", "AF_Final", "AF_LevelDrop", "AF_Hours", "AF_LPH", "AF_KgHr", "AF_PPM",
    # MMC stock (KG): opening / received / consumed / closing for each chemical.
    "AS_Stock_Open", "AS_Stock_Recd", "AS_Stock_Consumed", "AS_Stock_Close",
    "AF_Stock_Open", "AF_Stock_Recd", "AF_Stock_Consumed", "AF_Stock_Close",
]
for cat in ['Feed', 'Product']:
    for param, details in WATER_SPECS[cat].items(): 
        EXACT_DB_COLUMNS.append(details['db_col'])
for param, details in BRINE_SPECS.items():
    EXACT_DB_COLUMNS.append(details['db_col'])

RIL_EXCEL_HEADERS = [
    'Parameter', 'Sea water Upper', 'Sea water Lower', 'Sea water feed', 'Brine return', 
    ' Desal Production', 'LP Steam Consumption', 'Condensate return', 'Condensate Temp', 
    "1'st effect vapour Temp", '1st Effect Brine Temp', '(1st effect vapour-1st effect brine) Delta Temp', 
    '1st Effect Vapour pres', 'Steam Inlet Temp', 'Brine DischargeTemp', 'Sea water cond (FFC) I/L temp', 
    'Sea water cond (FFC) o/L temp', 'CW (FCC) supply', 'CW (FCC) return', 
    'Gross desal water production', 'Recovery', 'Conversion (Product to Feed)', 'Gain Output Ratio', 
    '11 effect brine Temp', 'Overall delta T(1st eff brine temp - 11th eff brine temp)', 
    'Steam Economy (Steam/Desal)', 'Antiscalant residual (Cold group)', 'Antiscalant residual (Hot group)', 
    'Antiscalant residual (Brine)', 'Feed Temp to Cold Group', 'Intermediate Effects Avg Brine Temp (4,5,6,7)', 'Remarks'
]

# --- HTC reference constants, read straight off rows 5 (Design) and 6 (SOR/Baseline) of the two HTC sheets.
# Rf (fouling resistance) = 1/U_actual - 1/U_clean, where the sheets use the SOR baseline as "clean".
HTC_1ST_AREA = 12950.013120000001      # 1st effect-HTC!K  = pi * 5.5m * 31244 tubes * 0.024m OD
HTC_OVERALL_AREA = 163818.0            # Overall-HTC!K     = 11 effects * 12950 * 1.15
# 1st-effect HTC at the 18-20 Sep 2026 SOR, adopted on Pramod Dubey's confirmation (24 Nov 2026).
# Computed with this tool's own formula from the RIL "MED-4 SOR Performance" document:
#   Q    = 90.3 TPH x 1000 x 2330 kJ/kg x 1000 / 3600          = 58.44 MW
#   dT1  = 1st effect vapour 71.41 - 1st effect brine 68.58     = 2.83 C
#   dT2  = condensate 69.0 - avg brine of effects 4-7 51.95     = 17.05 C
#          (effects 4-7 = 58.97 / 47.65 / 51.42 / 49.76 C, from the document's effect-to-effect brine dTs)
#   LMTD = 7.918 C,  U = Q / (12950 m2 x LMTD)                  = 569.96 W/m2K
# Previous cycle's baseline was 415.31. The condensate TT is flagged faulty, so revisit once it is fixed.
HTC_1ST_U_SOR = 569.9635802909081      # steam condensation basis, 18-20 Sep 2026 SOR
HTC_OVERALL_U_SOR = 17.726796070321715 # Overall-HTC!AA6   (steam condensation basis, SOR baseline)
CP_WATER_KJ_KGC = 4.186                # specific heat, both sheets col P

# --- 1st Effect HTC bulk template: mirrors the '1st effect-HTC' sheet's INPUT columns (A-K) exactly.
# Everything from dT1 onward (L..AC) is recomputed by the calculator, not read from the file.
HTC_1ST_BULK_HEADERS = [
    'Date', 'Feed flow', 'Product flow', 'Condensate Flow', 'Steam consumption rate',
    'Feed Temp', 'Brine Temp', '1st effect vapor temp', 'Condensate temperature', 'Heat Transfer Area'
]

# (Overall HTC bulk template removed - the Overall HTC calculation is no longer part of the tool.)

# --- Feed & Brine Water Analysis template: mirrors that sheet's columns A-X.
FEEDBRINE_BULK_HEADERS = [
    'Date', 'pH', 'Turbidity', 'TSS', 'Conductivity', 'TDS', 'Total Alkalinity', 'Calcium Hardness',
    'Mg Hardness', 'Total Hardness', 'Silica', 'Chloride', 'Sulphate', 'Sulphide',
    'Brine pH', 'Brine Turbidity', 'Brine Conductivity', 'Brine TDS', 'Brine Total Alkalinity',
    'Brine Calcium Hardness', 'Brine Mg Hardness', 'Brine Total Hardness', 'Brine Silica', 'Brine Chloride',
    'REMARKS'
]

# --- Desal (product) Analysis template: mirrors that sheet's columns A-N.
DESAL_BULK_HEADERS = [
    'Date', 'pH', 'Turbidity', 'Conductivity', 'TDS', 'Total Alkalinity', 'Calcium Hardness',
    'Mg Hardness', 'Total Hardness', 'Chloride', 'Total Iron', 'Silica', 'Sulphate', 'REMARKS'
]

# --- Chemical Doses template: mirrors the 'Chemicals doses' sheet. Only the raw INPUTS are uploaded
# (tank initial/top-up/final levels, hours, and MMC stock movements). LPH, Kg/hr and PPM are recomputed.
CHEM_BULK_HEADERS = [
    'Date',
    'AS Initial', 'AS Top-up', 'AS Final', 'AS Nos of Hrs',
    'AF Initial', 'AF Top-up', 'AF Final', 'AF Nos of Hrs',
    'AS Stock Opening', 'AS Stock Received', 'AS Stock Consumed', 'AS Stock Closing',
    'AF Stock Opening', 'AF Stock Received', 'AF Stock Consumed', 'AF Stock Closing',
    'Remarks'
]
# Physical constants, reverse-engineered exactly from the 'Chemicals doses' sheet's own ratios:
#   LPH        = (level drop / hours) x 23      (tank litres per unit of level drop)
#   AS kg/hr   = LPH x 1.20                     (Kem Watreat r 3687 density)
#   AF kg/hr   = LPH x 0.02                     (Kem Antifoam 1795 effective density factor)
#   PPM        = kg/hr x 1000 / feed(m3/hr)     (dose relative to seawater feed)
LITRES_PER_LEVEL_UNIT = 23.0
AS_DENSITY = 1.20
AF_DENSITY = 0.02

# --- Operational Data bulk template: throughput/production/chemicals only. Matches your existing
# 'Operational data' sheet / DCS export format exactly, so your existing file works unmodified.
# Computes GOR and MRA Residual - never touches any HTC field.
OPERATIONAL_BULK_HEADERS = [
    'Parameter', 'Sea water Upper', 'Sea water Lower', 'Sea water feed', 'Brine return',
    ' Desal Production', 'LP Steam Consumption', 'Condensate return', 'Condensate Temp',
    "1'st effect vapour Temp", '1st Effect Brine Temp', '1st Effect Vapour pres',
    'Steam Inlet Temp', 'Brine DischargeTemp',
    'Sea water cond (FFC) I/L temp', 'Sea water cond (FFC) o/L temp',
    'CW (FCC) supply', 'CW (FCC) return', 'Gross desal water production', '11 effect brine Temp',
    'Antiscalant residual (Cold group)', 'Antiscalant residual (Hot group)', 'Antiscalant residual (Brine)',
    'Remarks'
]
# Derived on the sheet, deliberately NOT in the template: Delta Temp, Recovery, Conversion,
# Gain Output Ratio, Overall delta T, Steam Economy. The calculator recomputes all of these.

# --- HTC Data bulk template: mirrors your '1st effect-HTC' and 'Overall-HTC' calculation sheets exactly.
# Column names are unambiguous about which effect they belong to (unlike the source sheets, which reuse
# generic names like "Feed Temp" for two physically different measurements - that ambiguity is exactly
# what's been causing confusion). Computes Overall HTC and 1st Effect HTC via LMTD - never touches any
# operational/production field.
HTC_BULK_HEADERS = [
    'Date', 'LP Steam Consumption (TPH)', '1st Effect Vapour Temp (C)', 'Condensate Temp (C)',
    '1st Effect Brine Temp (C)', 'Intermediate Effects Avg Brine Temp 4-5-6-7 (C)',
    'Brine Discharge Temp (C)', 'Feed Temp to Cold Group (C)',
    '1st Effect Vapour Pressure (optional)', '11th Effect Brine Temp (optional)', 'Remarks'
]

DEFAULTS = {
    'steam': 71.75, 'stm_press': 4.3, 'desal': 800.0, 'gross': 801.4, 'sw_upper': 553.63, 'sw_total': 2100.0, 'sw_press': 1.7, 
    'brine_ret': 1275.5, 'brine_press': 1.3,
    'sw_in_t': 30.0, 'brine_out_t': 41.0, 'vap_out_t': 70.0, 'mra_press': 231.76, 'mra_t1': 68.47, 'mra_bt1': 65.46,
    'brine_11': 40.17, 'feed_cold': 40.0, 'mid_effects_temp': 49.14, 'htc1_feed_flow': 514.0,
    'steam_in_t': 172.34,
    'f_ph': 8.14, 'f_turb': 3.2, 'f_tss': 6.5, 'f_tds': 41000.0, 'f_alk': 170.0, 'f_ca': 1040.0, 'f_mg': 5550.0,
    'f_hard': 6640.0, 'f_cond': 57000.0, 'f_sio2': 0.3, 'f_cl': 21500.0, 'f_so4': 3150.0, 'f_sulfide': 0.0,
    'p_ph': 6.5, 'p_turb': 0.1, 'p_cond': 4.6, 'p_tds': 2.5, 'p_alk': 2.0, 'p_ca': 0.0, 'p_mg': 0.0,
    'p_hard': 0.0, 'p_iron': 0.05, 'p_sio2': 0.0, 'p_cl': 0.0, 'p_so4': 0.0,
    'b_ph': 8.4, 'b_turb': 14.0, 'b_cond': 80500.0, 'b_tds': 52325.0, 'b_alk': 218.0, 'b_ca': 1790.0,
    'b_mg': 10710.0, 'b_hard': 12500.0, 'b_sio2': 0.0, 'b_cl': 31200.0,
    'chem_anti_ppm': 4.82, 'chem_anti_cons': 13.5, 'chem_foam_ppm': 0.0, 'chem_foam_cons': 0.0,
    # Area_1st = pi * tube_length(5.5m) * tube_count(31244) * tube_OD(0.024m); Area_Overall = 11 effects * Area_1st * 1.15
    # (correction factor). Previous defaults (1757.49 / 19332.0) were roughly 7-8x too small, which alone made HTC
    # numbers wrong by close to an order of magnitude regardless of anything else. See tube-geometry calc sheet.
    'skip_eff': False, 'skip_wq': False, 'remarks': "", 'area_1st': HTC_1ST_AREA, 'area_overall': HTC_OVERALL_AREA,
    'sw_lower': 1269.41, 'cond_flow': 101.15, 'cond_temp': 0.0, 'htc1_cond_temp': 0.0, 'htco_cond_temp': 0.0, 'cond_cond': 3.0, 'sw_out_t': 0.0, 'cw_supply': 0.0, 'cw_return': 0.0, 'cw_flow': 2726.0
}

SYNC_MAP = {
    'steam': ['in_steam', 't5_steam'], 'stm_press': ['in_stm_press'], 'desal': ['in_desal'], 'gross': ['in_gross'],
    'sw_upper': ['in_sw_up', 't5_sw_up', 't2_sw_up'], 'sw_total': ['in_sw_tot', 't4_sw_tot', 't2_sw_tot'], 'sw_press': ['in_sw_press'],
    'brine_ret': ['in_brine', 't5_bflow'], 'brine_press': ['in_brine_press'], 
    'sw_in_t': ['in_sw_in', 't2_sw_in'], 'brine_out_t': ['in_brine_out', 't2_brine_out'], 
    'vap_out_t': ['in_vap_out', 't2_vap_out'], 'mra_press': ['in_press', 't5_press'], 
    'mra_t1': ['in_t1', 't5_t1', 't2_t1'], 'mra_bt1': ['in_bt1', 't5_bt1', 't2_bt1'], 
    'brine_11': ['in_brine_11'], 'feed_cold': ['in_feed_cold', 't2_feed_cold'],
    'mid_effects_temp': ['in_mid_effects_temp', 't2_mid_effects_temp'],
    'htc1_feed_flow': ['in_htc1_feed_flow', 't2_htc1_feed_flow'], 'steam_in_t': ['in_steam_in_t'],
    'f_ph': ['in_f_ph', 't3_f_ph'], 
    'f_turb': ['in_f_turb', 't3_f_turb'], 'f_tss': ['in_f_tss', 't3_f_tss'], 'f_tds': ['in_f_tds', 't3_f_tds'],
    'f_alk': ['in_f_alk', 't3_f_alk'], 'f_ca': ['in_f_ca', 't3_f_ca'], 'f_mg': ['in_f_mg', 't3_f_mg'],
    'f_hard': ['in_f_hard', 't3_f_hard'], 'f_cond': ['in_f_cond', 't3_f_cond'],
    'f_sio2': ['in_f_sio2', 't3_f_sio2'], 'f_cl': ['in_f_cl', 't3_f_cl'], 'f_so4': ['in_f_so4', 't3_f_so4'],
    'f_sulfide': ['in_f_sulfide', 't3_f_sulfide'],
    'p_ph': ['in_p_ph', 't3_p_ph'], 'p_turb': ['in_p_turb', 't3_p_turb'], 'p_cond': ['in_p_cond', 't3_p_cond'],
    'p_tds': ['in_p_tds', 't3_p_tds'], 'p_alk': ['in_p_alk', 't3_p_alk'], 'p_ca': ['in_p_ca', 't3_p_ca'],
    'p_mg': ['in_p_mg', 't3_p_mg'], 'p_hard': ['in_p_hard', 't3_p_hard'], 'p_iron': ['in_p_iron', 't3_p_iron'],
    'p_sio2': ['in_p_sio2', 't3_p_sio2'], 'p_cl': ['in_p_cl', 't3_p_cl'], 'p_so4': ['in_p_so4', 't3_p_so4'],
    'b_ph': ['in_b_ph'], 'b_turb': ['in_b_turb'], 'b_cond': ['in_b_cond'], 'b_tds': ['in_b_tds'],
    'b_alk': ['in_b_alk'], 'b_ca': ['in_b_ca'], 'b_mg': ['in_b_mg'], 'b_hard': ['in_b_hard'],
    'b_sio2': ['in_b_sio2'], 'b_cl': ['in_b_cl'],
    'chem_anti_ppm': ['in_anti_ppm', 't4_anti_ppm', 't5_anti'], 'chem_anti_cons': ['in_anti_cons', 't4_anti_cons'],
    'chem_foam_ppm': ['in_foam_ppm', 't4_foam_ppm'], 'chem_foam_cons': ['in_foam_cons', 't4_foam_cons'],
    'remarks': ['in_remarks', 't0_remarks'],
    'area_1st': ['in_area_1st', 't2_area_1st'], 'area_overall': ['in_area_overall', 't2_area_overall'],
    'sw_lower': ['in_sw_low'], 'cond_flow': ['in_cond_flow'], 'cond_temp': ['in_cond_temp'], 'htc1_cond_temp': [], 'htco_cond_temp': [], 'cond_cond': ['in_cond_cond'],
    'sw_out_t': ['in_sw_out'], 'cw_supply': ['in_cw_supply'], 'cw_return': ['in_cw_return'], 'cw_flow': ['in_cw_flow']
}

LATENT_HEAT_STEAM_KJ_KG = 2330.0

# Names for the per-unit instrument tag list on the Inputs tab.
_TAG_LABELS = {
    'sw_upper': 'Sea Water Upper', 'sw_lower': 'Sea Water Lower', 'sw_total': 'Sea Water Feed (total)',
    'brine_ret': 'Brine Water Return', 'desal': 'Desal Production (net)', 'steam': 'LP Steam Consumption',
    'cond_flow': 'Condensate Return', 'cond_temp': 'Condensate Temp', 'mra_t1': '1st Effect Vapour Temp',
    'mra_bt1': '1st Effect Brine Temp', 'mra_press': '1st Effect Vapour Pressure',
    'steam_in_t': 'Motive Steam Inlet Temp', 'brine_out_t': 'Brine Discharge Temp',
    'sw_in_t': 'SW Condenser (FFC) I/L Temp', 'sw_out_t': 'SW Condenser (FFC) O/L Temp',
    'cw_supply': 'CW Supply Temp', 'cw_return': 'CW Return Temp', 'brine_11': '11th Effect Brine Temp',
    'stm_press': 'LP Steam Pressure', 'cw_flow': 'CW Flow', 'htc1_feed_flow': 'Feed Flow to 1st Effect',
    'mid_effects_temp': 'Avg Brine Temp of Effects 4-5-6-7',
}

# --- Auto-registration of tab-mirrored widget keys -------------------------------------------------
# Widget keys are seeded from SYNC_MAP on first load, and reloaded into it whenever a date is opened
# or a bulk upload lands. A widget whose key is NOT in SYNC_MAP therefore renders permanently blank -
# it never receives the stored value and never writes back.
#
# That is exactly what happened to the Brine matrix on the Water Quality tab (t3_b_*) and to the
# rebuilt Prediction controls (t5_*): both were added with generated keys that were never registered
# here, so they displayed nothing. Rather than hand-maintain the list and risk the same silent
# breakage next time a control moves, the mirrored keys are now derived from the same definitions
# that create the widgets, so the two cannot drift apart.
for _p, _d in BRINE_SPECS.items():                       # Water Quality tab mirrors of the Brine inputs
    SYNC_MAP.setdefault(_d['var'], [])
    _k = f"t3_{_d['var']}"
    if _k not in SYNC_MAP[_d['var']]:
        SYNC_MAP[_d['var']].append(_k)

for _key, _dbcol, _var, _lbl, _base in MED_MRA_PARAMS:   # Prediction tab what-if controls
    SYNC_MAP.setdefault(_var, [])
    _k = f"t5_{_var}"
    if _k not in SYNC_MAP[_var]:
        SYNC_MAP[_var].append(_k)

# Antiscalant is no longer a model input, so its old Prediction-tab control key is retired. Leaving
# it registered would keep seeding a widget that no longer exists.
if 't5_anti' in SYNC_MAP.get('chem_anti_ppm', []):
    SYNC_MAP['chem_anti_ppm'].remove('t5_anti')

def generate_daily_csv(date, ops, w_data, chem_data, mra, extra_tags):
    data_dict = {
        "Date": date.strftime('%d-%m-%Y'),
        "Sea Water Upper": ops['SW_Feed_1st'], "Sea Water Lower": extra_tags['sw_lower'],
        "Sea Water Feed": ops['SW Total'], "Sea Water Pressure": extra_tags['sw_press'], 
        "Brine Water Return": ops['Brine Return'], "Desal production": ops['Desal'], 
        "LP Steam consumption": ops['Steam'], "LP Steam Pressure": extra_tags['stm_press'],
        "Condensate Return": extra_tags['cond_flow'], "condensate temp": extra_tags['cond_temp'], "Condensate Conductivity": extra_tags['cond_cond'],
        "1st Effect Vapour Temp": ops['Stm In_1st'], "1st effect brine temp": ops['Brine_1st'],
        "11th Effect Brine Temp": extra_tags['brine_11'], "Feed Temp to Cold Group": extra_tags['feed_cold'],
        "Intermediate Effects Avg Brine Temp": extra_tags['mid_effects_temp'],
        "Delta T": ops['dt_1st'], "1st effect vapour pressure": ops['Press_1st'],
        "Brine Discharge Temp": ops['Brine Out_overall'], "Brine Discharge Pressure": extra_tags['brine_press'],
        "Sea Water cond I/L temp": ops['SW In_overall'], "Sea Water Condenser O/L Temp": extra_tags['sw_out_t'],
        "CW supply": extra_tags['cw_supply'], "CW Return": extra_tags['cw_return'], "CW Flow": extra_tags['cw_flow'],
        "Gross production": ops['Gross Prod'], "Recovery (%)": round(ops['Recovery'], 2),
        "GOR": round(ops['GOR'], 2),
        "1st Effect HTC": round(ops['htc_1st'], 2), "Residual": round(mra['Residual'], 2),
        "Antiscalant Dosing (PPM)": chem_data['anti_ppm'], "Antiscalant (kg)": chem_data['anti_cons'],
        "Antifoam Dosing (PPM)": chem_data['foam_ppm'], "Antifoam (kg)": chem_data['foam_cons'],
        "Remarks": extra_tags['remarks']
    }
    for cat in ['Feed', 'Product']:
        for param, details in w_data[cat].items(): data_dict[details['db_col']] = details['val']
        
    df = pd.DataFrame([data_dict])
    return df.to_csv(index=False).encode('utf-8')

# =====================================================================================
# REPORTING ENGINE
# Reports are the deliverable Reliance actually reads, so they must explain WHY the plant
# performed as it did - not just dump numbers. Everything below is built around that:
# consistent rounding, deliberate page breaks, and a narrative layer that interprets
# variance from SOR, assesses fouling, and recommends action.
# =====================================================================================

# Stamped into every generated report so it is immediately obvious which build produced a file.
# If a downloaded report does not show this version in its footer, the app is running older code.
# Bump this string whenever the report OUTPUT changes. It prints in the footer of every generated
# document, so it is the quickest way to confirm which build a report came from. It was previously
# left at v2.0 across a set of substantial report changes, which made it useless as a deployment
# check - the old and new builds produced identical version strings.
#   v2.0 - analysis + charts
#   v3.0 - adds Data Coverage, Water Quality and Chemical Programme sections, water-chemistry and
#          dosing trend charts, expanded aggregates, and explicit "no data" statements in place of
#          silently omitted sections.
REPORT_VERSION = "v3.0 (chemistry + coverage)"

# SOR reference values used for variance analysis and interpretation.
# --- Design (nameplate) references ---------------------------------------------------------------
# Taken from the "Design" row of the plant's own operational sheet, so the figures shown in the tool
# are the same ones Reliance already work to. Where the sheet gives a range (steam 92-94.5 TPH) the
# upper value is used; where it gives no design figure the entry is None and the UI shows "-" rather
# than inventing one.
DESIGN_REF = {
    'Gross_Prod': 1000.0,       # Gross desal water production, m3/hr
    'Desal_Prod': 1000.0,       # Desal production, m3/hr
    'GOR': 10.5,
    'Steam_TPH': 94.5,
    'SW_Feed': 2400.0,          # Sea water feed, m3/hr
    'Brine_Return': 1400.0,
    'Cond_Return': 139.5,
    'Vapour_Temp_1st': 74.0,
    'Brine_Temp_1st': 73.0,
    'Press_1st': 248.0,         # mmHg
    'Recovery': 40.0,
    'Steam_Inlet_Temp': None,   # no design figure on the sheet
    'Brine_11th_Temp': None,
    'Feed_1st_Flow': 580.0,     # 1st effect-HTC design row, feed flow to effect 1
}

# Design value per MRA predictor, keyed to match MED_MRA_PARAMS. None where the plant sheet gives no
# design figure - the variance table renders those as "-" instead of a fabricated number.
MRA_DESIGN = {
    'LP_Steam': DESIGN_REF['Steam_TPH'],
    'Steam_Inlet_Temp': DESIGN_REF['Steam_Inlet_Temp'],
    'SW_Feed_Total': DESIGN_REF['SW_Feed'],
    'Press_1st': DESIGN_REF['Press_1st'],
    'Temp_1st': DESIGN_REF['Vapour_Temp_1st'],
    'Brine_Temp_1st': DESIGN_REF['Brine_Temp_1st'],
    'Cond_Flow': DESIGN_REF['Cond_Return'],
    'Brine_11th_Temp': DESIGN_REF['Brine_11th_Temp'],
    'Feed_1st_Flow': DESIGN_REF['Feed_1st_Flow'],
}

# --- SOR (Start of Run) baseline ---------------------------------------------------------------------
# Single source of truth for every SOR figure in the app: the Daily Analysis tables, KPI cards, report
# narrative and charts all read from here. To re-baseline after the next cleaning, edit this dict only.
#
# Source: "MED-4 SOR Performance.docx", Desal Plant Performance Summary, SOR column, verified by RIL
# CTS-Utilities (26 Oct 2026). Post-cleaning start-up 5 Sep 2026; SOR period 18-20 Sep 2026.
SOR_PERIOD = "18–20 Sep 2026"
SOR_REF = {
    # A) Sea water
    'SW_Temp': 29.54,
    'SW_Press': 1.64,
    'SW_Upper': 820.0,
    'SW_Lower': 1380.0,
    'SW_Total': 2200.0,
    # B) LP steam
    'Steam_TPH': 90.3,            # thermocompressor + NCG
    'Steam_Press': 4.61,
    'Desuperheat_Flow': 13.0,
    'Steam_Inlet_Temp': 176.0,
    # C) Cooling water
    'CW_Flow': 3586.0,
    'CW_Supply_Temp': 34.63,
    'CW_Return_Temp': 41.44,
    # D) Desalinated water
    'Desal_Net': 949.0,
    'Product_Cond': 3.29,
    # E) Brine discharge
    'Brine_Flow': 1238.0,
    'Brine_Temp': 42.25,
    'Brine_Press': 1.19,
    # F) Condensate return
    'Cond_Flow': 123.0,
    'Cond_Temp': 69.0,
    'Cond_Cond': 3.54,
    # G) Plant capacity
    'Gross_Prod': 969.0,
    'Conversion_Pct': 44.06,
    'GOR': 10.73,
    'Steam_Economy': 0.093,       # MT steam / m3 desal
    'Feed_1st_Flow': 516.0,
    'Vapour_Temp_1st': 71.41,
    'Press_1st': 252.0,           # mmHg
    'Brine_Temp_1st': 68.58,
    'Brine_Temp_11th': 43.77,
    'DT_1st': 2.83,               # 1st effect vapour - 1st effect brine
    'DT_Overall': 24.81,          # 1st effect brine - 11th effect brine
    'Feed_Cold_Temp': 38.74,
    # H) Chemical consumption
    'Anti_PPM': 12.33,
    'Foam_PPM': 0.20,
}

# --- Unit profiles ------------------------------------------------------------------------------------
# MED-4 is described by the constants in this file; the other units live in med_units.py. Everything
# below that differs between units reads it from the profile it is handed.
MED4 = MedUnit(
    name="MED-4", number=4, file_prefix="MED4", ns="",
    logs_key="daily_logs", coef_key="mra_coef",
    db_file="MED4_Master_Database.csv", config_file="mra_config.json", model_file="mra_ai_model.pkl",
    sor_ref=SOR_REF, sor_period=SOR_PERIOD, sor_htc_1st=HTC_1ST_U_SOR,
    design_ref=DESIGN_REF, mra_design=MRA_DESIGN,
    tags={'mra_t1': 'Z711TIT414', 'mra_bt1': 'Z711TIT401', 'cond_temp': 'Z711TIT415',
          'htc1_feed_flow': 'Z711FIT424'},
    antifoam_target=0.16,
)
MED_UNITS = {u.name: u for u in (MED3, MED4)}


def _ref_txt(v, dp=1):
    """Format an SOR reference for a report; 'Pending' while the unit has no baseline."""
    return "Pending" if v is None else f"{v:.{dp}f}"


def _num(v, dp=1, dash_if_zero=False):
    """Format a number for a report. Raw floats like 795.3299999999999 are unreadable in a
    client document, so every printed value goes through here."""
    try:
        f = float(v)
        if pd.isna(f):
            return "-"
        if dash_if_zero and f == 0:
            return "-"
        return f"{f:,.{dp}f}"
    except (ValueError, TypeError):
        s = str(v).strip()
        return s if s else "-"


def _safe_pct(actual, ref):
    """Percentage deviation of actual from a reference, or None if not computable."""
    try:
        a, r = float(actual), float(ref)
        if r == 0 or pd.isna(a) or pd.isna(r):
            return None
        return (a - r) / r * 100.0
    except (ValueError, TypeError):
        return None


def _para(doc, text, bold=False, italic=False, size=None, color=None, align=None):
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.bold = bold
    run.italic = italic
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = color
    if align is not None:
        p.alignment = align
    return p


def _table(doc, headers, rows, widths=None):
    """Build a Table Grid with a bolded header row."""
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = 'Table Grid'
    for i, h in enumerate(headers):
        cell = t.rows[0].cells[i]
        cell.text = ""
        r = cell.paragraphs[0].add_run(str(h))
        r.bold = True
    for row in rows:
        rc = t.add_row().cells
        for i, val in enumerate(row):
            rc[i].text = str(val)
    if widths:
        for r_ in t.rows:
            for i, w in enumerate(widths):
                if i < len(r_.cells):
                    r_.cells[i].width = Inches(w)
    return t


def _chart(plot_fn, figsize=(7.2, 2.9)):
    """Render a matplotlib chart to PNG bytes for embedding. Returns None on any failure so a
    charting problem can never prevent the report itself from being produced."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=figsize, dpi=150)
        plot_fn(ax, plt)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception:
        return None


# -------------------------------------------------------------------------------------
# INTERPRETATION ENGINE
# -------------------------------------------------------------------------------------
def build_interpretation(ops, mra, chem_ppm=None, unit=None):
    """Turn the day's numbers into engineering findings, variance explanations and actions.

    Returns a dict with: status, headline, variance (list), fouling (dict), actions (list).
    Kept separate from document formatting so the daily and monthly reports, and the on-screen
    view, all describe the plant the same way.
    """
    unit = unit or MED4
    SOR_REF, HTC_1ST_U_SOR = unit.sor_ref, unit.sor_htc_1st
    out = {'variance': [], 'actions': [], 'fouling': {}, 'status': 'normal', 'headline': ''}

    gor = float(ops.get('GOR') or 0)
    steam = float(ops.get('Steam') or 0)
    gross = float(ops.get('Gross Prod') or 0)
    htc_1 = float(ops.get('htc_1st') or 0)
    recovery = float(ops.get('Recovery') or 0)

    # ---- Efficiency vs SOR ----
    gor_dev = _safe_pct(gor, SOR_REF['GOR'])
    steam_dev = _safe_pct(steam, SOR_REF['Steam_TPH'])

    if gor > 0 and gor_dev is not None:
        if gor_dev < -5:
            out['variance'].append(
                f"Gain Output Ratio was {gor:.2f} against an SOR baseline of {SOR_REF['GOR']:.2f} "
                f"({gor_dev:+.1f}%). GOR is distillate produced per unit of steam, so a shortfall here "
                f"is a thermal efficiency loss rather than a throughput limitation - the unit consumed "
                f"more steam than it should have for the water it made."
            )
        elif gor_dev > 2:
            out['variance'].append(
                f"Gain Output Ratio was {gor:.2f} against an SOR baseline of {SOR_REF['GOR']:.2f} "
                f"({gor_dev:+.1f}%), indicating the unit converted steam to distillate more efficiently "
                f"than the reference condition."
            )
        else:
            out['variance'].append(
                f"Gain Output Ratio was {gor:.2f} against an SOR baseline of {SOR_REF['GOR']:.2f} "
                f"({gor_dev:+.1f}%), essentially in line with the reference condition."
            )

    elif gor > 0 and SOR_REF['GOR'] is None:
        out['variance'].append(
            f"Gain Output Ratio was {gor:.2f} against a design figure of {unit.design_ref['GOR']:.1f}. "
            f"No SOR baseline has been set for {unit.name} yet, so no deviation from clean condition is quoted."
        )

    # ---- Throughput: separate a steam-supply constraint from an efficiency loss ----
    if steam > 0 and steam_dev is not None and steam_dev < -5:
        implied = abs(steam_dev) / 100.0 * SOR_REF['Steam_TPH'] * (gor if gor > 0 else SOR_REF['GOR'])
        out['variance'].append(
            f"LP steam consumption was {steam:.1f} TPH against an SOR of {SOR_REF['Steam_TPH']:.1f} TPH "
            f"({steam_dev:+.1f}%). At the GOR achieved, this reduced steam input alone accounts for "
            f"approximately {implied:.0f} m³/h of the production shortfall. Production below SOR on this "
            f"day is therefore primarily a steam availability constraint, not a fault in the unit."
        )
    elif steam > 0 and steam_dev is not None and steam_dev > 5:
        out['variance'].append(
            f"LP steam consumption was {steam:.1f} TPH against an SOR of {SOR_REF['Steam_TPH']:.1f} TPH "
            f"({steam_dev:+.1f}%). Steam input above the reference with production at or below SOR points "
            f"to reduced heat transfer efficiency rather than a supply limitation."
        )

    if recovery > 0:
        out['variance'].append(
            f"Recovery was {recovery:.1f}% of seawater feed converted to product."
        )

    # ---- Fouling assessment: HTC drop against the SOR-clean baseline ----
    # Overall HTC was removed from the tool at Reliance's request. Fouling is now assessed on the
    # 1st effect coefficient alone, which is the surface the chemical programme actually protects.
    d_1 = _safe_pct(htc_1, HTC_1ST_U_SOR) if htc_1 > 0 else None
    out['fouling'] = {'first_dev': d_1, 'htc_1st': htc_1}

    worst = d_1
    if worst is None and htc_1 > 0 and HTC_1ST_U_SOR is None:
        out['fouling']['verdict'] = (
            f"The 1st effect heat transfer coefficient was {htc_1:.1f} W/m²K. No SOR baseline has been set for "
            f"{unit.name} yet, so it is recorded for trending and cannot be graded for fouling."
        )
        out['fouling']['tier'] = 'pending'
    elif worst is None:
        out['fouling']['verdict'] = "The 1st effect heat transfer coefficient was not calculable for this day, so no fouling assessment can be made."
        out['fouling']['tier'] = 'unknown'
    elif worst >= -5:
        out['fouling']['verdict'] = (
            "The 1st effect heat transfer coefficient is within 5% of the post-clean SOR baseline. The tube surfaces "
            "are effectively clean and no chemical or mechanical intervention is indicated."
        )
        out['fouling']['tier'] = 'clean'
    elif worst >= -15:
        out['fouling']['verdict'] = (
            "The 1st effect heat transfer coefficient has declined between 5% and 15% from the post-clean SOR baseline. "
            "This is the signature of early-stage scale formation. It is recoverable at this stage through "
            "dosing control and does not yet warrant taking the unit offline."
        )
        out['fouling']['tier'] = 'early'
    else:
        out['fouling']['verdict'] = (
            "The 1st effect heat transfer coefficient has declined more than 15% from the post-clean SOR baseline. This "
            "represents established scale on the heat transfer surfaces, which will continue to depress "
            "output and raise specific energy consumption until it is removed."
        )
        out['fouling']['tier'] = 'significant'

    # ---- MRA: measured output against what the calibrated model expects ----
    pred = float(mra.get('Predicted') or 0)
    resid = float(mra.get('Residual') or 0)
    diff_pct = (resid / pred * 100.0) if pred > 0 else 0.0
    out['mra_diff_pct'] = diff_pct
    if pred > 0:
        out['mra_text'] = (
            f"The Multiple Regression Analysis model, calibrated on this unit's own historical operation, "
            f"predicted {pred:.1f} m³/h under the day's operating conditions against an actual "
            f"{float(mra.get('Actual') or 0):.1f} m³/h - a deviation of {diff_pct:+.1f}%. Because the model "
            f"already accounts for steam rate, seawater temperature, pressure and dosing, a persistent "
            f"negative deviation isolates performance loss that operating conditions do not explain, which "
            f"in a thermal desalination unit is characteristically scale."
        )
    elif mra.get('not_calibrated'):
        out['mra_text'] = (
            f"The prediction model has not been calibrated for {unit.name} yet, so no predicted production or "
            f"model-based fouling assessment is given."
        )
    else:
        out['mra_text'] = "The MRA model did not return a valid prediction for this day, so no model-based fouling assessment is available."

    # ---- Overall status ----
    if diff_pct <= -5.0 or out['fouling'].get('tier') == 'significant':
        out['status'] = 'action'
        out['headline'] = "Cleaning intervention recommended"
    elif diff_pct <= -4.0 or out['fouling'].get('tier') == 'early':
        out['status'] = 'watch'
        out['headline'] = "Early performance deviation - corrective dosing advised"
    elif HTC_1ST_U_SOR is None and pred <= 0:
        # Nothing to judge the day against. Saying "within expected envelope" here would be a clean
        # bill of health that nobody has actually established.
        out['status'] = 'pending'
        out['headline'] = "Performance recorded - SOR baseline pending"
    else:
        out['status'] = 'normal'
        out['headline'] = "Operating within expected performance envelope"

    # ---- Recommendations ----
    if out['status'] == 'action':
        out['actions'].append(
            "Schedule a chemical (acid) clean of the heat transfer surfaces at the next available "
            "production window. The combined HTC decline and MRA deviation indicate scale that dosing "
            "alone will not reverse."
        )
        out['actions'].append(
            "Until cleaning is carried out, expect elevated specific energy consumption; steam demand per "
            "m³ of product will remain above the SOR reference."
        )
    elif out['status'] == 'watch':
        out['actions'].append(
            "Increase antiscalant dosing toward the SOR target and hold it there while monitoring HTC daily. "
            "Early-stage scale is normally reversible at this point without taking the unit offline."
        )
        out['actions'].append(
            "Re-assess after seven days. If HTC continues to decline, plan a cleaning window rather than "
            "continuing to increase chemical dosage."
        )
    elif out['status'] == 'pending':
        out['actions'].append(
            f"Establish the {unit.name} SOR baseline from a stable post-cleaning period and calibrate the "
            "prediction model. Fouling assessment and corrective recommendations start once these are in place."
        )
    else:
        out['actions'].append(
            "Continue current operating and dosing regime. No intervention is indicated."
        )

    if chem_ppm is not None:
        try:
            ppm = float(chem_ppm)
            if 0 < ppm < SOR_REF['Anti_PPM'] * 0.8:
                out['actions'].append(
                    f"Antiscalant dosed at {ppm:.2f} ppm against an SOR target of "
                    f"{SOR_REF['Anti_PPM']:.2f} ppm. Under-dosing at this level materially raises scaling "
                    f"risk on the first effect and should be corrected irrespective of current HTC."
                )
            elif ppm > SOR_REF['Anti_PPM'] * 1.3:
                out['actions'].append(
                    f"Antiscalant dosed at {ppm:.2f} ppm against an SOR target of "
                    f"{SOR_REF['Anti_PPM']:.2f} ppm. Dosing above requirement adds chemical cost without "
                    f"proportional scale protection and can be trimmed."
                )
        except (ValueError, TypeError):
            pass

    return out


# -------------------------------------------------------------------------------------
# DAILY REPORT
# -------------------------------------------------------------------------------------
# ---- History helpers for the daily report -----------------------------------------------------
# The daily report used to see only the selected day's live values. The weekly residual table and
# the trend charts need the registry, so it is passed in and sliced here.
REPORT_TREND_DAYS = 30
RESIDUAL_LOOKBACK_DAYS = 7

def _history_window(history, date, days):
    """Registry rows dated within the `days` days ending on `date` (inclusive), oldest first,
    with a parsed '_d' column. Empty frame if there is no usable history."""
    if history is None or getattr(history, 'empty', True) or 'Date' not in history.columns:
        return pd.DataFrame()
    h = history.copy()
    h['_d'] = standardize_dates(h['Date'])
    h = h.dropna(subset=['_d']).sort_values('_d').drop_duplicates(subset=['_d'], keep='last')
    end = pd.Timestamp(date)
    start = end - pd.Timedelta(days=days - 1)
    return h[(h['_d'] >= start) & (h['_d'] <= end)]

def _day_row(history, date):
    w = _history_window(history, date, 1)
    return None if w.empty else w.iloc[-1]

def _pos_num(v):
    """float(v) if it is a positive number, else None. Registry blanks come back as 0."""
    try:
        f = float(str(v).replace(',', ''))
        return f if f > 0 and not pd.isna(f) else None
    except (TypeError, ValueError):
        return None

def _dev_str(actual, ref):
    p = _safe_pct(actual, ref)
    return f"{p:+.1f}%" if p is not None and _pos_num(actual) is not None else '-'

def _trend_figure(window, panels, ncols=2):
    """Small-multiples trend chart (one panel per KPI) as PNG bytes, or None if nothing to plot.
    panels: list of (column, title, unit, ref_value_or_None[, ref_label]) - ref_label defaults to 'SOR'."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        usable = []
        for p in panels:
            col, title, unit, ref = p[:4]
            ref_label = p[4] if len(p) > 4 else 'SOR'
            if col not in window.columns:
                continue
            s = pd.to_numeric(window[col], errors='coerce')
            s = s.where(s > 0)
            if s.notna().sum() >= 2:
                usable.append((s, title, unit, ref, ref_label))
        if not usable:
            return None
        nrows = (len(usable) + ncols - 1) // ncols
        fig, axes = plt.subplots(nrows, ncols, figsize=(7.2, 2.1 * nrows), dpi=150, squeeze=False)
        for i, (s, title, unit, ref, ref_label) in enumerate(usable):
            ax = axes[i // ncols][i % ncols]
            ax.plot(window['_d'], s, marker='o', ms=2.5, lw=1.2, color='#1f77b4')
            if ref:
                ax.axhline(ref, ls='--', lw=1, color='red', label=f"{ref_label} {ref:.4g}")
                ax.legend(fontsize=6, loc='best', frameon=False)
            ax.set_title(f"{title} ({unit})" if unit else title, fontsize=8)
            ax.tick_params(labelsize=6)
            ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=6 if ncols > 1 else 10))
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%d-%b'))
            ax.grid(alpha=0.3)
        for j in range(len(usable), nrows * ncols):
            axes[j // ncols][j % ncols].axis('off')
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception:
        return None


def generate_comprehensive_report(date, ops, sor_dfs, w_data, chem_data, mra, skip_wq, remarks, history=None, unit=None):
    unit = unit or MED4
    SOR_REF, SOR_PERIOD, HTC_1ST_U_SOR = unit.sor_ref, unit.sor_period, unit.sor_htc_1st
    doc = Document()
    for s in doc.sections:
        s.left_margin = Inches(0.8); s.right_margin = Inches(0.8)
        s.top_margin = Inches(0.7); s.bottom_margin = Inches(0.7)

    interp = build_interpretation(ops, mra, chem_data.get('anti_ppm') if isinstance(chem_data, dict) else None, unit)

    # ---- Cover block ----
    doc.add_heading(f'{unit.name} Daily Performance Report', 0).alignment = WD_ALIGN_PARAGRAPH.CENTER
    _para(doc, f'Reliance Industries Limited  |  Multi-Effect Distillation Unit {unit.number}',
          size=11, align=WD_ALIGN_PARAGRAPH.CENTER)
    _para(doc, f"Reporting date: {date.strftime('%d %B %Y')}", bold=True, size=11,
          align=WD_ALIGN_PARAGRAPH.CENTER)
    _para(doc, 'Prepared by Chembond Water Technologies Limited', italic=True, size=10,
          align=WD_ALIGN_PARAGRAPH.CENTER)

    color = {'normal': RGBColor(0, 128, 0), 'watch': RGBColor(216, 130, 43), 'action': RGBColor(200, 40, 40), 'pending': RGBColor(90, 107, 123)}[interp['status']]
    _para(doc, f"Assessment: {interp['headline']}", bold=True, size=12, color=color,
          align=WD_ALIGN_PARAGRAPH.CENTER)

    # ---- 1. Executive summary ----
    doc.add_heading('1. Executive Summary', level=1)
    # The old sentence had two clauses spliced together ("specific thermal energy consumption of
    # Recovery ... Overall plant heat transfer coefficient was the first effect ..."), left over from
    # removing STEC and Overall HTC, and it went out in client reports like that.
    doc.add_paragraph(
        f"On {date.strftime('%d %B %Y')} the {unit.name} unit produced {_num(ops.get('Gross Prod'))} m³/h gross "
        f"at a Gain Output Ratio of {_num(ops.get('GOR'), 2)}, with a steam economy of "
        f"{_num(ops.get('Economy'), 3)} MT steam per m³ desal. Recovery from seawater feed was "
        f"{_num(ops.get('Recovery'))}% and the first effect heat transfer coefficient was "
        f"{_num(ops.get('htc_1st'))} W/m²K."
    )
    doc.add_paragraph(interp['fouling'].get('verdict', ''))

    doc.add_heading('Key indicators', level=2)
    _table(doc,
           ['Indicator', 'Value', f'SOR Reference ({SOR_PERIOD})', 'Deviation'],
           [
               ['Gross production (m³/h)', _num(ops.get('Gross Prod')), _ref_txt(SOR_REF['Gross_Prod'], 1),
                _dev_str(ops.get('Gross Prod'), SOR_REF['Gross_Prod'])],
               ['Gain Output Ratio', _num(ops.get('GOR'), 2), _ref_txt(SOR_REF['GOR'], 2),
                _dev_str(ops.get('GOR'), SOR_REF['GOR'])],
               ['1st Effect HTC (W/m²K)', _num(ops.get('htc_1st')), _ref_txt(HTC_1ST_U_SOR, 1),
                f"{interp['fouling']['first_dev']:+.1f}%" if interp['fouling'].get('first_dev') is not None else '-'],
               ['Recovery (%)', _num(ops.get('Recovery')), _ref_txt(SOR_REF['Conversion_Pct'], 2),
                _dev_str(ops.get('Recovery'), SOR_REF['Conversion_Pct'])],
               # Added at site's request (Pramod, 16 Sep 2026).
               ['Delta T, 1st effect vapour − brine (°C)', _num(ops.get('dt_1st'), 2), _ref_txt(SOR_REF['DT_1st'], 2),
                _dev_str(ops.get('dt_1st'), SOR_REF['DT_1st'])],
               ['Steam Economy, steam / desal (MT/m³)', _num(ops.get('Economy'), 3), _ref_txt(SOR_REF['Steam_Economy'], 3),
                _dev_str(ops.get('Economy'), SOR_REF['Steam_Economy'])],
           ],
           widths=[2.6, 1.2, 1.5, 1.1])

    # ---- 2. Performance interpretation (the part that was missing entirely) ----
    doc.add_heading('2. Performance Analysis', level=1)
    doc.add_paragraph(
        "The following explains how the unit performed relative to its System Operating Reference (SOR) "
        "baseline, and what accounts for any deviation."
    )
    for line in interp['variance']:
        doc.add_paragraph(line, style='List Bullet')

    doc.add_heading('Thermal integrity and fouling', level=2)
    doc.add_paragraph(interp['fouling'].get('verdict', ''))
    _table(doc,
           ['Heat exchanger', 'Measured (W/m²K)', 'Post-clean SOR', 'Deviation'],
           [
               ['First effect', _num(ops.get('htc_1st')), _ref_txt(HTC_1ST_U_SOR, 1),
                f"{interp['fouling']['first_dev']:+.1f}%" if interp['fouling'].get('first_dev') is not None else '-'],
           ],
           widths=[1.8, 1.7, 1.5, 1.4])
    doc.add_paragraph(
        "Heat transfer coefficient is calculated on the steam condensation basis, U = Q / (A x LMTD), using "
        "the log mean temperature difference across each exchanger. A falling coefficient at constant duty "
        "indicates an increasing resistance on the tube surface, which is the direct physical signature of scale."
    )

    doc.add_heading('Model-based assessment (MRA)', level=2)
    doc.add_paragraph(interp['mra_text'])

    doc.add_heading('3. Recommendations', level=1)
    if interp['actions']:
        for i, a in enumerate(interp['actions'], 1):
            doc.add_paragraph(f"{i}. {a}")
    else:
        doc.add_paragraph(
            "No corrective action is indicated for this operating day. All monitored parameters sat "
            "within their expected range against the System Operating Reference."
        )

    # ---- 4. Trends (added at site's request, Pramod 16 Sep 2026) ----
    # Key-indicator trend and sea water / feed TSS trend over the last REPORT_TREND_DAYS days.
    doc.add_heading('4. Performance Trends', level=1)
    _win = _history_window(history, date, REPORT_TREND_DAYS)
    _start = (pd.Timestamp(date) - pd.Timedelta(days=REPORT_TREND_DAYS - 1)).strftime('%d %b %Y')
    doc.add_paragraph(
        f"Key indicators and feed TSS from {_start} to {date.strftime('%d %b %Y')}. "
        + (f"The dashed red line is the SOR baseline ({SOR_PERIOD}) where one applies." if HTC_1ST_U_SOR is not None
           else f"No SOR baseline has been set for {unit.name} yet, so none is drawn.")
    )
    doc.add_heading('Key indicator trend', level=2)
    _kpi_png = _trend_figure(_win, [
        ('Gross production', 'Gross production', 'm³/h', SOR_REF['Gross_Prod']),
        ('GOR', 'Gain Output Ratio', '', SOR_REF['GOR']),
        ('1st Effect HTC', '1st Effect HTC', 'W/m²K', HTC_1ST_U_SOR),
        ('Recovery', 'Recovery', '%', SOR_REF['Conversion_Pct']),
        ('Delta T', 'Delta T 1st effect vapour − brine', '°C', SOR_REF['DT_1st']),
        ('Steam Economy', 'Steam economy', 'MT/m³', SOR_REF['Steam_Economy']),
    ])
    if _kpi_png:
        doc.add_picture(_kpi_png, width=Inches(6.8))
    else:
        doc.add_paragraph("Not enough history in this window to plot the key indicator trend (needs at least two days).")
    doc.add_heading('Sea water / feed TSS trend', level=2)
    _tss_lim = WATER_SPECS['Feed'].get('TSS (ppm)', {}).get('lim', (None, None))[1]
    _tss_png = _trend_figure(_win, [('Feed_TSS', 'Sea water feed TSS', 'ppm', _tss_lim, 'Limit')], ncols=1)
    if _tss_png:
        doc.add_picture(_tss_png, width=Inches(6.0))
    else:
        doc.add_paragraph("Not enough feed TSS results in this window to plot a trend (needs at least two days).")

    # ---- 5. SOR matrix (reference detail, moved onto its own page) ----
    doc.add_page_break()
    doc.add_heading('5. SOR Performance Matrix', level=1)
    doc.add_paragraph(
        "Full parameter-by-parameter comparison against the System Operating Reference. Positive deviations "
        "indicate operation above the reference condition."
    )
    for section_name, df in sor_dfs.items():
        doc.add_heading(str(section_name), level=2)
        rows = []
        for _, row in df.iterrows():
            rows.append([
                str(row.get('Parameter', '')),
                str(row.get('UOM', '')),
                str(row.get('Design', '')),
                _num(row.get('SOR Base'), 2),
                _num(row.get('Actual'), 2),
                _num(row.get('Difference'), 2),
            ])
        _table(doc, ['Parameter', 'UOM', 'Design', 'SOR Base', 'Actual', 'Deviation'], rows,
               widths=[2.2, 1.0, 0.9, 0.9, 0.9, 0.9])

    # ---- 6. Water quality ----
    doc.add_page_break()
    doc.add_heading('6. Water Quality', level=1)
    if skip_wq:
        doc.add_paragraph("Laboratory water quality parameters were not recorded for this operational day.")
    else:
        rows, exceedances = [], []
        for stream_label, key in (('Sea Water Feed', 'Feed'), ('Desal Product', 'Product'),
                                  ('Brine', 'Brine')):
            for param, data in w_data.get(key, {}).items():
                val = data.get('val')
                lo, hi = data.get('min'), data.get('max')
                # Brine has no specified limits, so it is reported without a verdict rather than
                # being graded against a specification that does not exist.
                if lo is None or hi is None:
                    rows.append([str(param), stream_label, '-',
                                 _num(val, 2, dash_if_zero=True), 'Not graded'])
                    continue
                ok = True
                try:
                    if val is not None and float(val) != 0:
                        ok = float(lo) <= float(val) <= float(hi)
                except (ValueError, TypeError):
                    ok = True
                if not ok:
                    exceedances.append(f"{stream_label} {param} ({_num(val, 2)} against {_num(lo, 2)}-{_num(hi, 2)})")
                rows.append([str(param), stream_label, f"{_num(lo, 2)} - {_num(hi, 2)}",
                             _num(val, 2, dash_if_zero=True), 'Within spec' if ok else 'Out of spec'])
        _table(doc, ['Parameter', 'Stream', 'Specification', 'Result', 'Status'], rows,
               widths=[1.8, 1.4, 1.5, 1.0, 1.1])
        if exceedances:
            doc.add_paragraph(
                "The following parameters fell outside specification: " + "; ".join(exceedances) +
                ". Feed side exceedances raise scaling risk and should be reviewed against pretreatment "
                "performance; product side exceedances affect downstream water quality directly."
            )
        else:
            doc.add_paragraph("All recorded parameters were within specification.")

    # ---- 6. Chemical dosing for the day -------------------------------------------------------
    # Chembond's own programme performance was absent from the daily report entirely, despite being
    # the thing the contract is actually about.
    # Trimmed at site's request (Pramod, 16 Sep 2026): Chemical | Dose (ppm) | kg/day | Total stock
    # only. Dose rate (kg/hr), LPH, SOR target and deviation were dropped from the report.
    doc.add_heading('7. Chemical Programme', level=1)
    _row = _day_row(history, date)
    _rv = (lambda c: _pos_num(_row.get(c)) if _row is not None else None)
    _cd = chem_data or {}

    def _stock_total(prefix, density):
        """Total stock (kg) = MMC store closing + day-tank contents from the final tank level,
        converted the same way the Chemical Doses sheet converts level to kg."""
        mmc = _rv(f'{prefix}_Stock_Close')
        lvl = _rv(f'{prefix}_Final')
        tank = lvl * LITRES_PER_LEVEL_UNIT * density if lvl is not None else None
        if mmc is None and tank is None:
            return '-'
        return _num((mmc or 0) + (tank or 0), 0)

    _chem_rows = []
    for name, prefix, ppm_keys, density, dp in (
        ('Kem Watreat R 3687 (antiscalant)', 'AS', ('AS_PPM', 'anti_ppm'), AS_DENSITY, 2),
        ('Kem Antifoam 1795 (antifoam)', 'AF', ('AF_PPM', 'foam_ppm'), AF_DENSITY, 3),
    ):
        ppm = next((v for v in (_pos_num(_cd.get(k)) for k in ppm_keys) if v is not None), None)
        kghr = _pos_num(_cd.get(f'{prefix}_KgHr')) or _rv(f'{prefix}_KgHr')
        _chem_rows.append([name, _num(ppm, dp) if ppm else '-', _num(kghr * 24, 1) if kghr else '-',
                           _stock_total(prefix, density)])
    _table(doc, ['Chemical', 'Dose (ppm)', 'kg/day', 'Total stock, site + MMC (kg)'], _chem_rows,
           widths=[2.5, 1.1, 1.1, 1.9])
    if all(r[1] == '-' and r[2] == '-' for r in _chem_rows):
        doc.add_paragraph(
            "No chemical dosing record was captured for this date. Dosing figures are derived from the "
            "Chemical Doses sheet on the Bulk Uploads tab."
        )

    # Antiscalant residual is sampled weekly, so show the latest sample within the last week.
    doc.add_heading('Antiscalant residual (weekly)', level=2)
    _res_cols = ('Anti_PPM_Cold', 'Anti_PPM_Hot', 'Anti_PPM_Brine')
    _rwin = _history_window(history, date, RESIDUAL_LOOKBACK_DAYS)
    _res = None
    if not _rwin.empty:
        for _, r in _rwin.iloc[::-1].iterrows():
            if any(_pos_num(r.get(c)) is not None for c in _res_cols):
                _res = r
                break
    if _res is not None:
        _vals = [_num(_pos_num(_res.get(c)), 2) if _pos_num(_res.get(c)) is not None else '-' for c in _res_cols]
        _note = f"Sampled {_res['_d'].strftime('%d-%m-%Y')}"
    else:
        _vals = ['-', '-', '-']
        _note = f"No sample in the last {RESIDUAL_LOOKBACK_DAYS} days"
    _table(doc, ['', 'Cold Feed', 'Hot Feed', 'Brine Discharge', 'Remarks'],
           [['Kem Watreat R 3687 residual (ppm)'] + _vals + [_note]],
           widths=[2.0, 0.9, 0.9, 1.1, 1.7])
    doc.add_paragraph(
        "Dosing pattern ratio is 80:20 - about 80% of the total dose goes to the cold group and 20% to the hot group."
    )

    if remarks and str(remarks).strip():
        doc.add_heading('8. Operator Remarks', level=1)
        doc.add_paragraph(str(remarks))

    _para(doc, f"Report generated by the Chembond MED Performance Monitoring System  |  Report engine {REPORT_VERSION}",
          italic=True, size=8, align=WD_ALIGN_PARAGRAPH.CENTER)

    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()


# -------------------------------------------------------------------------------------
# MONTHLY REPORT
# -------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------
# CLEANING (CIP) EVENT REGISTRY
# ---------------------------------------------------------------------------------------------
# A "full cycle" runs from one cleaning to the next, so the tool needs to know when cleanings
# happened. There was no such record before this - the cleaning date only ever existed as a
# throwaway input on the calibration tab. Dates are stored in the same config blob the MRA
# coefficients use, so they persist in the cloud sheet and survive container restarts.
CLEANING_KEY = "cleaning_dates"


def get_cleaning_dates(coef_cfg):
    """Return stored cleaning dates as a sorted list of date objects, newest last."""
    raw = (coef_cfg or {}).get(CLEANING_KEY) or []
    if isinstance(raw, str):
        # The config tab stores this list as text, e.g. "['2026-09-03', '2026-10-01']". The brackets and
        # quotes must go or no date parses, and recorded cleanings vanish on the next app start.
        raw = [x.strip(" []'\"") for x in raw.split(",")]
        raw = [x for x in raw if x]
    out = []
    for item in raw:
        try:
            out.append(pd.to_datetime(item).date())
        except Exception:
            continue
    return sorted(set(out))


def resolve_cycle_window(cleaning_dates, cycle_start, df_dates):
    """Given a chosen cycle start, return (start, end) for that cleaning cycle.

    The cycle ends the day before the NEXT cleaning, or at the last available record if this is
    the current (still-running) cycle. Returns the end as a date object.
    """
    later = [d for d in cleaning_dates if d > cycle_start]
    last_record = max(df_dates) if len(df_dates) else cycle_start
    if later:
        return cycle_start, min(later[0] - datetime.timedelta(days=1), last_record)
    return cycle_start, last_record


# ---------------------------------------------------------------------------------------------
# REPORT SECTION BUILDERS
# ---------------------------------------------------------------------------------------------
# Reliance fed back that generated reports "do not appear to be complete". They were: the period
# report carried a single operational table and three charts, and contained no water chemistry or
# chemical dosing content at all - despite both being captured in the registry and both being
# central to what Chembond is actually contracted to manage. These builders add those sections and,
# just as importantly, make MISSING data explicit rather than silently omitting a section, which is
# what made the output look truncated.

def _series_stats(run, col, dp=2):
    """min / mean / max / n for a column, tolerant of the column being absent entirely."""
    if col not in run.columns:
        return None
    ser = pd.to_numeric(run[col], errors='coerce').dropna()
    if ser.empty:
        return None
    return {'min': ser.min(), 'mean': ser.mean(), 'max': ser.max(), 'n': len(ser), 'dp': dp}


def _wq_group_rows(run, spec_map, graded=True):
    """Build report rows for one water-quality stream.

    Returns (rows, n_graded, n_fail). When `graded` is False (brine, which the source sheet gives no
    limits for) the spec and verdict columns are filled with a dash rather than a fabricated result.
    """
    rows, n_graded, n_fail = [], 0, 0
    for param, d in spec_map.items():
        st_ = _series_stats(run, d.get('db_col'))
        if st_ is None:
            rows.append([param, '-', '-', '-', '-', 'No data'])
            continue
        if graded and 'lim' in d:
            lo, hi = d['lim']
            ser = pd.to_numeric(run[d['db_col']], errors='coerce').dropna()
            fails = int(((ser < lo) | (ser > hi)).sum())
            n_graded += 1
            if fails:
                n_fail += 1
            verdict = 'Within limits' if fails == 0 else f'{fails} of {len(ser)} days outside'
            spec = f"{lo} - {hi}"
        else:
            verdict, spec = '-', '-'
        rows.append([param, spec, _num(st_['min'], 2), _num(st_['mean'], 2), _num(st_['max'], 2), verdict])
    return rows, n_graded, n_fail


def _add_wq_section(doc, run, heading_no):
    """Water quality: feed, product and brine, with limits and exception counts."""
    doc.add_heading(f'{heading_no}. Water Quality', level=1)
    doc.add_paragraph(
        "Laboratory analysis across the reporting period. Feed and product streams are graded against "
        "their specified limits; the brine stream is reported for trending only, as the source analysis "
        "sheet defines no limits for it."
    )
    any_data = False
    for title, spec_map, graded in (
        ('Intake seawater (feed)', WATER_SPECS['Feed'], True),
        ('Product (desal) water', WATER_SPECS['Product'], True),
        ('Brine', BRINE_SPECS, False),
    ):
        rows, n_graded, n_fail = _wq_group_rows(run, spec_map, graded)
        has = any(r[2] != '-' for r in rows)
        any_data = any_data or has
        doc.add_heading(title, level=2)
        if not has:
            doc.add_paragraph(
                "No laboratory analysis was recorded for this stream during the period. Upload the "
                "relevant analysis sheet on the Bulk Uploads tab to include it in future reports."
            )
            continue
        _table(doc, ['Parameter', 'Specified limit', 'Minimum', 'Average', 'Maximum', 'Assessment'],
               rows, widths=[1.7, 1.1, 0.9, 0.9, 0.9, 1.4])
        if graded and n_graded:
            if n_fail == 0:
                _para(doc, f"All {n_graded} graded parameters remained within specification "
                           f"throughout the period.", italic=True, size=9)
            else:
                _para(doc, f"{n_fail} of {n_graded} graded parameters recorded at least one day "
                           f"outside specification.", italic=True, size=9)
    return any_data


def _add_chem_section(doc, run, heading_no, unit=None):
    """Antiscalant and antifoam: consumption, dose rate and delivered ppm against SOR target."""
    SOR_REF = (unit or MED4).sor_ref
    doc.add_heading(f'{heading_no}. Chemical Programme', level=1)
    doc.add_paragraph(
        "Antiscalant and antifoam performance across the period. Dosed ppm is derived from recorded "
        "consumption against seawater feed and compared with the System Operating Reference target."
    )
    rows, any_data = [], False
    for label, col, dp, target in (
        ('Antiscalant consumption (kg/day)', 'Antiscalant (kg)', 1, None),
        ('Antiscalant dose rate (kg/hr)', 'AS_KgHr', 3, None),
        ('Antiscalant dosed (ppm)', 'AS_PPM', 2, SOR_REF.get('Anti_PPM')),
        ('Antifoam consumption (kg/day)', 'Antifoam (kg)', 1, None),
        ('Antifoam dose rate (kg/hr)', 'AF_KgHr', 3, None),
        ('Antifoam dosed (ppm)', 'AF_PPM', 3, SOR_REF.get('Foam_PPM')),
    ):
        st_ = _series_stats(run, col, dp)
        if st_ is None:
            rows.append([label, '-', '-', '-', '-', 'No data'])
            continue
        any_data = True
        if target:
            dev = (st_['mean'] - target) / target * 100
            note = f"{dev:+.0f}% vs SOR {target:g}"
        else:
            note = '-'
        rows.append([label, _num(st_['min'], dp), _num(st_['mean'], dp), _num(st_['max'], dp),
                     f"{st_['n']} days", note])
    _table(doc, ['Parameter', 'Minimum', 'Average', 'Maximum', 'Records', 'Against target'],
           rows, widths=[2.2, 0.9, 0.9, 0.9, 0.8, 1.3])
    if not any_data:
        doc.add_paragraph(
            "No chemical consumption records were found for this period. Dosing figures come from the "
            "Chemical Doses sheet; upload it on the Bulk Uploads tab to include this analysis."
        )
    # Stock movement is a separate question from dosing and is only shown when present.
    stock_rows = []
    for label, cols in (('Antiscalant', ('AS_Stock_Open', 'AS_Stock_Recd', 'AS_Stock_Consumed', 'AS_Stock_Close')),
                        ('Antifoam', ('AF_Stock_Open', 'AF_Stock_Recd', 'AF_Stock_Consumed', 'AF_Stock_Close'))):
        vals = []
        for c in cols:
            ser = pd.to_numeric(run[c], errors='coerce').dropna() if c in run.columns else pd.Series(dtype=float)
            vals.append(ser)
        if all(v.empty for v in vals):
            continue
        stock_rows.append([
            label,
            _num(vals[0].iloc[0], 1) if not vals[0].empty else '-',
            _num(vals[1].sum(), 1) if not vals[1].empty else '-',
            _num(vals[2].sum(), 1) if not vals[2].empty else '-',
            _num(vals[3].iloc[-1], 1) if not vals[3].empty else '-',
        ])
    if stock_rows:
        doc.add_heading('Site stock movement (kg)', level=2)
        _table(doc, ['Product', 'Opening', 'Received', 'Consumed', 'Closing'], stock_rows,
               widths=[1.6, 1.2, 1.2, 1.2, 1.2])
    return any_data


def _add_coverage_section(doc, d, run, heading_no, expected_days=None):
    """State plainly what data the report is built on.

    A report that silently drops sections looks broken. This makes the basis explicit, so a thin
    report reads as 'this data was not supplied' rather than 'the tool failed'.
    """
    doc.add_heading(f'{heading_no}. Data Coverage', level=1)
    total_rows = len(d)
    groups = [
        ('Operational performance', ['Gross production', 'GOR', 'LP Steam consumption']),
        ('Heat transfer', ['1st Effect HTC']),
        ('Feed water analysis', [v['db_col'] for v in WATER_SPECS['Feed'].values()]),
        ('Product water analysis', [v['db_col'] for v in WATER_SPECS['Product'].values()]),
        ('Brine analysis', [v['db_col'] for v in BRINE_SPECS.values()]),
        ('Chemical dosing', ['AS_PPM', 'AF_PPM', 'Antiscalant (kg)', 'Antifoam (kg)']),
    ]
    rows, gaps = [], []
    for name, cols in groups:
        present = [c for c in cols if c in d.columns]
        if not present:
            rows.append([name, '0', 'Not captured']); gaps.append(name); continue
        counts = [pd.to_numeric(d[c], errors='coerce').notna().sum() for c in present]
        best = max(counts) if counts else 0
        pct = (best / total_rows * 100) if total_rows else 0
        status = 'Complete' if pct >= 95 else ('Partial' if pct > 0 else 'Not captured')
        if pct < 95:
            gaps.append(name)
        rows.append([name, f"{best} of {total_rows} days", status])
    _table(doc, ['Data group', 'Days with data', 'Status'], rows, widths=[2.6, 1.8, 1.6])
    if gaps:
        doc.add_paragraph(
            "Sections of this report are limited by the data available. The following groups were "
            "incomplete or absent for the period: " + ", ".join(gaps) +
            ". Where a group is missing the corresponding section states this explicitly rather than "
            "being omitted."
        )
    else:
        doc.add_paragraph("All data groups were fully populated for this period.")


def generate_period_report(df_period, period_label, period_kind="Period", unit=None):
    """Build the aggregate performance report for ANY span of days.

    Previously this was hard-wired to a calendar month (it took a month name and a year and printed
    "Monthly" throughout). Reliance asked to be able to pull a report for an arbitrary start/end date,
    so the period is now passed in as a ready-made label and the wording adapts: 'Monthly' when a whole
    calendar month was selected, otherwise 'Period'. Nothing about the underlying maths changed - it
    always operated on whatever rows it was handed.
    """
    unit = unit or MED4
    SOR_REF, HTC_1ST_U_SOR = unit.sor_ref, unit.sor_htc_1st
    doc = Document()
    for s in doc.sections:
        s.left_margin = Inches(0.8); s.right_margin = Inches(0.8)
        s.top_margin = Inches(0.7); s.bottom_margin = Inches(0.7)

    d = df_period.copy()
    _report_cols = ['Gross production', 'GOR', '1st Effect HTC', 'Desal production',
                    'LP Steam consumption', 'Recovery', 'Anti_PPM',
                    'Sea Water Feed', 'Condensate Return', 'Steam Inlet Temp',
                    '1st Effect Vapour Temp', '1st effect brine temp', '11th Effect Brine Temp',
                    'AS_PPM', 'AF_PPM', 'AS_KgHr', 'AF_KgHr', 'Antiscalant (kg)', 'Antifoam (kg)']
    # Water-quality and stock columns are coerced too, so the new sections can read them.
    _report_cols += [v['db_col'] for v in WATER_SPECS['Feed'].values()]
    _report_cols += [v['db_col'] for v in WATER_SPECS['Product'].values()]
    _report_cols += [v['db_col'] for v in BRINE_SPECS.values()]
    _report_cols += ['AS_Stock_Open', 'AS_Stock_Recd', 'AS_Stock_Consumed', 'AS_Stock_Close',
                     'AF_Stock_Open', 'AF_Stock_Recd', 'AF_Stock_Consumed', 'AF_Stock_Close']
    for c in _report_cols:
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors='coerce')
        else:
            d[c] = np.nan
    if 'Date' in d.columns:
        d['_d'] = standardize_dates(d['Date'])
        d = d.dropna(subset=['_d']).sort_values('_d')

    # Only days the unit actually ran should shape the averages.
    run = d[d['Gross production'].fillna(0) > 0]
    n_days = len(run)
    period = ""
    if '_d' in d.columns and not d.empty:
        period = f"{d['_d'].min().strftime('%d %B %Y')} to {d['_d'].max().strftime('%d %B %Y')}"

    # ---- Cover: the month is now unmistakable ----
    doc.add_heading(f'{unit.name} {period_kind} Performance Report', 0).alignment = WD_ALIGN_PARAGRAPH.CENTER
    _para(doc, period_label, bold=True, size=20, align=WD_ALIGN_PARAGRAPH.CENTER)
    _para(doc, f'Reliance Industries Limited  |  Multi-Effect Distillation Unit {unit.number}', size=11,
          align=WD_ALIGN_PARAGRAPH.CENTER)
    if period:
        _para(doc, f"Period covered: {period}  ({n_days} operating days)", size=10,
              align=WD_ALIGN_PARAGRAPH.CENTER)
    _para(doc, 'Prepared by Chembond Water Technologies Limited', italic=True, size=10,
          align=WD_ALIGN_PARAGRAPH.CENTER)

    if n_days == 0:
        doc.add_paragraph(f"No operating days with recorded production were found in {period_label}.")
        bio = io.BytesIO(); doc.save(bio); return bio.getvalue()

    avg = lambda c: run[c].mean()
    gor_m, htc_1_m = avg('GOR'), avg('1st Effect HTC')

    # Trend across the month: compare first third against last third.
    trend_txt = ""
    if n_days >= 6:
        k = max(2, n_days // 3)
        for label, col, ref in (('First effect HTC', '1st Effect HTC', HTC_1ST_U_SOR),):
            a, b = run[col].head(k).mean(), run[col].tail(k).mean()
            if pd.notna(a) and pd.notna(b) and a > 0:
                ch = (b - a) / a * 100
                direction = "declined" if ch < -1 else "improved" if ch > 1 else "held steady"
                trend_txt += (f"{label} {direction} across the period, averaging {a:.2f} in the opening days "
                              f"against {b:.2f} in the closing days ({ch:+.1f}%). ")

    doc.add_heading('1. Executive Summary', level=1)
    doc.add_paragraph(
        f"Over {n_days} operating days across {period_label}, {unit.name} averaged "
        f"{_num(avg('Gross production'))} m³/h gross production at a Gain Output Ratio of "
        f"{_num(gor_m, 2)}"
        + (f" against an SOR reference of {SOR_REF['GOR']:.2f}" if SOR_REF['GOR'] is not None else "")
        + f". The first effect heat transfer coefficient averaged {_num(htc_1_m)} W/m²K"
        + (f" against an SOR baseline of {HTC_1ST_U_SOR:.0f} W/m²K." if HTC_1ST_U_SOR is not None
           else f". The SOR baseline for {unit.name} is pending.")
    )
    if trend_txt:
        doc.add_paragraph(trend_txt.strip())

    interp_m = build_interpretation(
        {'GOR': gor_m, 'Steam': avg('LP Steam consumption'), 'Gross Prod': avg('Gross production'),
         'htc_1st': htc_1_m, 'Recovery': avg('Recovery')},
        {'Predicted': 0, 'Residual': 0, 'Actual': 0},
        avg('Anti_PPM') if pd.notna(avg('Anti_PPM')) else None,
        unit
    )
    doc.add_paragraph(interp_m['fouling'].get('verdict', ''))

    # ---- 2. Aggregate table ----
    doc.add_heading(f'2. {period_kind} Aggregates', level=1)
    rows = []
    for name, col, dp in (
        ('Gross production (m³/h)', 'Gross production', 1),
        ('Desal production (m³/h)', 'Desal production', 1),
        ('LP steam consumption (TPH)', 'LP Steam consumption', 1),
        ('Gain Output Ratio', 'GOR', 2),
        ('1st Effect HTC (W/m²K)', '1st Effect HTC', 1),
        ('Recovery (%)', 'Recovery', 1),
        ('Sea water feed (m³/h)', 'Sea Water Feed', 1),
        ('Condensate return (m³/h)', 'Condensate Return', 1),
        ('Motive steam inlet temp (°C)', 'Steam Inlet Temp', 1),
        ('1st effect vapour temp (°C)', '1st Effect Vapour Temp', 2),
        ('1st effect brine temp (°C)', '1st effect brine temp', 2),
        ('11th effect brine temp (°C)', '11th Effect Brine Temp', 2),
    ):
        s = run[col].dropna()
        if s.empty:
            rows.append([name, '-', '-', '-', '-'])
        else:
            rows.append([name, _num(s.min(), dp), _num(s.mean(), dp), _num(s.max(), dp), _num(s.std(), dp)])
    _table(doc, ['Metric', 'Minimum', 'Average', 'Maximum', 'Std Dev'], rows,
           widths=[2.4, 1.1, 1.1, 1.1, 1.1])

    # ---- 3. Data coverage ----
    _add_coverage_section(doc, d, run, 3)

    # ---- 4. Charts ----
    doc.add_page_break()
    doc.add_heading('4. Performance Trends', level=1)
    doc.add_paragraph(
        "The charts below show how the unit behaved across the reporting period. "
        + ("Dashed red lines mark the System "
           "Operating Reference, which represents the unit's expected performance in clean condition."
           if HTC_1ST_U_SOR is not None else
           f"No System Operating Reference has been set for {unit.name} yet, so no reference line is drawn.")
    )
    x = run['_d'] if '_d' in run.columns else range(len(run))

    def _prod(ax, plt):
        ax.plot(x, run['Gross production'], marker='o', ms=3, lw=1.4, color='#0072FF', label='Gross production')
        ax.set_ylabel('m³/h'); ax.set_title('Gross Production', fontsize=10)
        ax.grid(alpha=.3); ax.tick_params(labelsize=7)
        plt.setp(ax.get_xticklabels(), rotation=30, ha='right')
    def _gor(ax, plt):
        ax.plot(x, run['GOR'], marker='o', ms=3, lw=1.4, color='#00A06A', label='GOR')
        if SOR_REF['GOR'] is not None:
            ax.axhline(SOR_REF['GOR'], ls='--', color='red', lw=1, label=f"SOR {SOR_REF['GOR']}")
        ax.set_ylabel('GOR'); ax.set_title('Gain Output Ratio vs SOR' if SOR_REF['GOR'] is not None else 'Gain Output Ratio', fontsize=10)
        ax.grid(alpha=.3); ax.legend(fontsize=7); ax.tick_params(labelsize=7)
        plt.setp(ax.get_xticklabels(), rotation=30, ha='right')
    def _htc1(ax, plt):
        ax.plot(x, run['1st Effect HTC'], marker='o', ms=3, lw=1.4, color='#D9822B')
        if HTC_1ST_U_SOR is not None:
            ax.axhline(HTC_1ST_U_SOR, ls='--', color='red', lw=1, label=f"SOR {HTC_1ST_U_SOR:.0f}")
        ax.set_ylabel('W/m²K'); ax.set_title('First Effect HTC vs SOR (fouling indicator)' if HTC_1ST_U_SOR is not None else 'First Effect HTC', fontsize=10)
        ax.grid(alpha=.3); ax.legend(fontsize=7); ax.tick_params(labelsize=7)
        plt.setp(ax.get_xticklabels(), rotation=30, ha='right')

    any_chart = False
    for fn, caption in ((_prod, "Daily gross production."),
                        (_gor, "Thermal efficiency against the SOR reference." if SOR_REF['GOR'] is not None else "Thermal efficiency."),
                        (_htc1, "First effect heat transfer coefficient, the earliest indicator of scaling.")):
        buf = _chart(fn)
        if buf:
            doc.add_picture(buf, width=Inches(6.4))
            _para(doc, caption, italic=True, size=8)
            any_chart = True
    # Water-quality trend charts, added at Reliance's request. Only drawn where data exists, and the
    # absence is stated rather than leaving a silent gap.
    def _wq_chart_factory(col, title, ylabel, limits=None, colour='#7B4FBF'):
        def _fn(ax, plt):
            ser = pd.to_numeric(run[col], errors='coerce')
            ax.plot(x, ser, marker='o', ms=3, lw=1.4, color=colour)
            if limits:
                lo, hi = limits
                ax.axhline(lo, ls='--', color='red', lw=1)
                ax.axhline(hi, ls='--', color='red', lw=1, label=f"limits {lo}-{hi}")
                ax.legend(fontsize=7)
            ax.set_ylabel(ylabel); ax.set_title(title, fontsize=10)
            ax.grid(alpha=.3); ax.tick_params(labelsize=7)
            plt.setp(ax.get_xticklabels(), rotation=30, ha='right')
        return _fn

    _wq_specs = [
        ('Product_Cond', 'Product Water Conductivity', 'μS/cm',
         WATER_SPECS['Product'].get('Conductivity (μs/cm)', {}).get('lim')),
        ('Product_pH', 'Product Water pH', 'pH',
         WATER_SPECS['Product'].get('pH', {}).get('lim')),
        ('Feed_pH', 'Intake Seawater pH', 'pH',
         WATER_SPECS['Feed'].get('pH', {}).get('lim')),
    ]
    _wq_drawn = False
    for col, title, ylab, lims in _wq_specs:
        if col in run.columns and pd.to_numeric(run[col], errors='coerce').notna().any():
            buf = _chart(_wq_chart_factory(col, title, ylab, lims))
            if buf:
                doc.add_picture(buf, width=Inches(6.4))
                _para(doc, f"{title} across the period, against specified limits.", italic=True, size=8)
                any_chart = True
                _wq_drawn = True

    if 'AS_PPM' in run.columns and pd.to_numeric(run['AS_PPM'], errors='coerce').notna().any():
        def _as_chart(ax, plt):
            ax.plot(x, pd.to_numeric(run['AS_PPM'], errors='coerce'), marker='o', ms=3, lw=1.4, color='#00875A')
            if SOR_REF.get('Anti_PPM'):
                ax.axhline(SOR_REF['Anti_PPM'], ls='--', color='red', lw=1,
                           label=f"SOR target {SOR_REF['Anti_PPM']:g}")
                ax.legend(fontsize=7)
            ax.set_ylabel('ppm'); ax.set_title('Antiscalant Dosed vs SOR Target' if SOR_REF.get('Anti_PPM') else 'Antiscalant Dosed', fontsize=10)
            ax.grid(alpha=.3); ax.tick_params(labelsize=7)
            plt.setp(ax.get_xticklabels(), rotation=30, ha='right')
        buf = _chart(_as_chart)
        if buf:
            doc.add_picture(buf, width=Inches(6.4))
            _para(doc, "Antiscalant delivered to the unit against the reference dose." if SOR_REF.get('Anti_PPM')
                  else "Antiscalant delivered to the unit.", italic=True, size=8)
            any_chart = True

    if not _wq_drawn:
        _para(doc, "No water-quality readings were recorded in this period, so no chemistry trend "
                   "charts could be drawn. The Water Quality section below states this per stream.",
              italic=True, size=9)

    if not any_chart:
        doc.add_paragraph("Charts could not be rendered in this environment; the tabulated values above carry the same information.")

    # ---- 5. Water quality ----
    doc.add_page_break()
    _add_wq_section(doc, run, 5)

    # ---- 6. Chemical programme ----
    _add_chem_section(doc, run, 6, unit)

    # ---- 7. Assessment and recommendations ----
    doc.add_page_break()
    doc.add_heading('7. Assessment and Recommendations', level=1)
    if interp_m['variance']:
        for line in interp_m['variance']:
            doc.add_paragraph(line, style='List Bullet')
    else:
        doc.add_paragraph(
            "No parameter deviated from its System Operating Reference by enough to warrant comment "
            "during this period."
        )
    doc.add_heading('Recommended actions', level=2)
    if interp_m['actions']:
        for i, a in enumerate(interp_m['actions'], 1):
            doc.add_paragraph(f"{i}. {a}")
    else:
        doc.add_paragraph(
            "No corrective action is indicated. Continue the current antiscalant programme and "
            "monitoring regime."
        )

    doc.add_heading('Chembond scope', level=2)
    doc.add_paragraph(
        "Chembond Water Technologies maintains continuous performance monitoring of " + unit.name + ", covering thermal "
        "efficiency, heat transfer integrity, water chemistry and antiscalant programme effectiveness. The "
        "analysis above is generated from the unit's own operating data and calibrated against its "
        "post-cleaning reference condition, enabling scale formation to be identified and corrected before "
        "it materially affects output."
    )

    _para(doc, f"Report generated by the Chembond MED Performance Monitoring System  |  Report engine {REPORT_VERSION}",
          italic=True, size=8, align=WD_ALIGN_PARAGRAPH.CENTER)

    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()


def generate_monthly_report(df_month, month_str, year_str, unit=None):
    """Thin wrapper kept so the existing calendar-month button keeps its exact previous behaviour."""
    return generate_period_report(df_month, f"{month_str} {year_str}", period_kind="Monthly", unit=unit)


def render_med_suite(db_conn, LOCAL_DB_FILE, LOCAL_CONFIG_FILE, AI_MODEL_FILE, save_database, save_config,
                     render_chatbot, SKLEARN_INSTALLED, XGB_INSTALLED, PIL_INSTALLED,
                     save_model_blob=None, load_model_blob=None):
    
    # MED Internal State Setup
    if 'vars' not in st.session_state: st.session_state.vars = DEFAULTS.copy()
    for k, v in DEFAULTS.items():
        if k not in st.session_state.vars: st.session_state.vars[k] = v

    def sync_var(var_name, source_key):
        st.session_state.vars[var_name] = st.session_state[source_key]
        for target_key in SYNC_MAP.get(var_name, []):
            if target_key != source_key: st.session_state[target_key] = st.session_state[source_key]

    def get_v(var_name): return st.session_state.vars[var_name]

    # Runs on every render, not just the first: Streamlit discards a control's state while another page
    # is open, and seeding only once left every input reading 0 after a trip to the Central Hub.
    for var_name, keys in SYNC_MAP.items():
        for k in keys:
            if k not in st.session_state: st.session_state[k] = st.session_state.vars[var_name]

    if 'shared_effect_df' not in st.session_state or 'Live Vapor (°C)' not in st.session_state.shared_effect_df.columns:
        st.session_state.shared_effect_df = pd.DataFrame({
            "Effect ID": [f"Effect {i}" for i in range(1, 12)], 
            "Live Vapor (°C)": [np.nan] * 11, 
            "Live Brine (°C)": [np.nan] * 11
        })

    # The chosen unit is kept in a plain variable (not only the widget key) so it survives a visit to
    # another page and can be set by the Central Hub buttons.
    if 'med_unit_choice' not in st.session_state:
        st.session_state.med_unit_choice = "MED-4"
    if 'med_unit_select' not in st.session_state:
        st.session_state.med_unit_select = st.session_state.med_unit_choice
    med_unit_choice = st.sidebar.selectbox("Select Active Unit Train", [f"MED-{unit_idx}" for unit_idx in range(1, 12)],
                                           key="med_unit_select")
    st.session_state.med_unit_choice = med_unit_choice
    if med_unit_choice not in MED_UNITS:
        st.title(f"{med_unit_choice}")
        st.info(f"System data hooks for {med_unit_choice} are under configuration. Diagnostic dashboard metrics will become available upon plant startup.")
        render_chatbot()
        return

    # Everything unit-specific below comes from this profile.
    unit = MED_UNITS[med_unit_choice]
    SOR_REF, SOR_PERIOD, HTC_1ST_U_SOR = unit.sor_ref, unit.sor_period, unit.sor_htc_1st
    DESIGN_REF, MRA_DESIGN = unit.design_ref, unit.mra_design
    sor_pending = HTC_1ST_U_SOR is None
    if unit is not MED4:
        LOCAL_DB_FILE, LOCAL_CONFIG_FILE, AI_MODEL_FILE = unit.db_file, unit.config_file, unit.model_file

    # Switching unit forces the date block below to clear every reading and reload it from the new
    # unit's registry, so one unit's numbers can never be left on screen (or saved) under the other.
    if st.session_state.get('active_med_unit', unit.name) != unit.name:
        st.session_state.last_selected_date = None
        for _area in ('area_1st', 'area_overall'):
            st.session_state.vars[_area] = DEFAULTS[_area]
            for _k in SYNC_MAP[_area]:
                st.session_state[_k] = DEFAULTS[_area]
    st.session_state.active_med_unit = unit.name

    if st.session_state.get(f"load_failed:{LOCAL_DB_FILE}"):
        # Carrying on with an empty registry would let the next save replace the real one.
        st.title(f"{unit.name} Management Suite")
        st.error(f"{unit.name} data could not be read from the cloud sheet. Nothing has been lost, but the suite is "
                 "locked until it loads so that a save cannot overwrite the stored records.")
        if st.button("Try again", key=unit.key("retry_load")):
            st.session_state.pop(unit.logs_key, None)
            st.cache_resource.clear()
            st.rerun()
        render_chatbot()
        return

    _write_database = save_database

    def save_database(db, df, target_file):
        """Stop before the success message if the registry did not reach the cloud sheet."""
        if not _write_database(db, df, target_file):
            st.error(f"NOT SAVED: the {unit.name} cloud sheet could not be updated. Your entries are still on this "
                     "screen - wait a minute and save again before closing the page.")
            st.stop()
        return True
            
    st.sidebar.divider()
    # Build indicator. Lets you confirm at a glance which code Streamlit Cloud is actually serving,
    # without having to generate a report first and inspect its footer.
    st.sidebar.caption(f"Report engine **{REPORT_VERSION}**")
    # Default to the most recent date that actually has data, not today. Defaulting to today meant
    # that whenever the registry lagged the calendar (e.g. data ends 6 Jul, today is 14 Jul) the app
    # opened on a date with no record, reset every field to 0, and showed HTC/KPIs as 0 - even though
    # the registry and the trend charts were perfectly fine.
    _default_date = datetime.date.today()
    _logs0 = st.session_state.get(unit.logs_key)
    if _logs0 is not None and not _logs0.empty and 'Date' in _logs0.columns:
        _d = standardize_dates(_logs0['Date']).dropna()
        if not _d.empty:
            _default_date = _d.max().date()
    # MED-4 keeps its original unkeyed control. Other units need their own, or a date picked for one unit
    # would carry over to the next. The default is part of the key so that the control still jumps to
    # the newest record after an upload, as MED-4's does.
    log_date = st.sidebar.date_input("Date", _default_date, format="DD/MM/YYYY",
                                     key=unit.key(f"date_{_default_date}") if unit.ns else None)
    log_date_str = log_date.strftime('%Y-%m-%d')
    if _default_date != datetime.date.today() and log_date == _default_date:
        st.sidebar.caption(f"Showing latest record ({_default_date.strftime('%d-%m-%Y')}).")
    
    if 'last_selected_date' not in st.session_state: 
        st.session_state.last_selected_date = None

    if log_date_str != st.session_state.last_selected_date:
        st.session_state.last_selected_date = log_date_str
        date_found = False

        # ALWAYS clear every measured field first, then overlay whatever this date's record actually
        # contains. Resetting only when no row exists was unsafe: a row that existed but was blank or
        # only partly filled set date_found=True, skipped the reset, loaded nothing, and left the
        # PREVIOUS date's readings on screen looking like real data for the selected day.
        # Plant CONSTANTS are excluded - the heat transfer areas are fixed equipment geometry, not
        # daily readings, and zeroing them would force HTC to 0 even once valid data is entered.
        PLANT_CONSTANTS = ('area_1st', 'area_overall')
        for var_key, default_val in DEFAULTS.items():
            if var_key in PLANT_CONSTANTS:
                continue
            zero_val = 0.0 if isinstance(default_val, (int, float)) and not isinstance(default_val, bool) else default_val
            if var_key in ('remarks',): zero_val = ""
            if var_key in ('skip_eff', 'skip_wq'): zero_val = False
            st.session_state.vars[var_key] = zero_val
            for tk in SYNC_MAP.get(var_key, []):
                st.session_state[tk] = zero_val

        if not st.session_state[unit.logs_key].empty and 'Date' in st.session_state[unit.logs_key].columns:
            # CORE FIX: Standardize all registry dates right now, extract as safe strings
            db_dates_parsed = standardize_dates(st.session_state[unit.logs_key]['Date'])
            db_dates = db_dates_parsed.dt.strftime('%Y-%m-%d').values
            
            if log_date_str in db_dates:
                date_found = True
                row_idx = np.where(db_dates == log_date_str)[0][-1]
                row = st.session_state[unit.logs_key].iloc[row_idx]
                
                db_to_var_mapping = {
                    'gross': ['Gross production'], 
                    'stm_press': ['LP Steam Pressure'],
                    'sw_press': ['Sea Water Pressure'],
                    'sw_upper': ['Sea Water Upper'], 'sw_lower': ['Sea Water Lower'],
                    'cond_cond': ['Condensate Conductivity'],
                    'sw_out_t': ['Sea Water Condenser O/L Temp'], 
                    'cw_supply': ['CW supply'], 'cw_return': ['CW Return'], 'cw_flow': ['CW Flow'],
                    'chem_anti_cons': ['Antiscalant (kg)'], 'chem_foam_cons': ['Antifoam (kg)'], 
                    'mra_press': ['1st effect vapour pressure'], 
                    'brine_11': ['11th Effect Brine Temp'],
                    'brine_ret': ['Brine Water Return'], 'brine_press': ['Brine Discharge Pressure'],
                    'chem_anti_ppm': ['Anti_PPM'], 'chem_foam_ppm': ['Foam_PPM'],
                    'sw_in_t': ['Sea Water cond I/L temp'], 
                    'vap_out_t': ['Vap_Out_Temp'], 
                    'remarks': ['Remarks'], 'area_1st': ['Area_1st'], 'area_overall': ['Area_Overall'],

                    # --- HTC-critical inputs: list EVERY column that can carry the value, in priority
                    # order, because the same physical reading is stored under different names depending
                    # on which uploader wrote it. Previously these pointed at a single Operational column:
                    #   - 'Feed Temp to Cold Group' is no longer written by ANY uploader (the Overall HTC
                    #     uploader writes HTCO_Feed_Temp_ColdGrp), so feed_cold never loaded.
                    #   - 'Brine Discharge Temp' is '-' (blank) for every row of the Operational sheet,
                    #     so brine_out_t never loaded either.
                    # Both silently stayed 0, which collapsed the Overall HTC driving forces to 0.
                    'feed_cold': ['HTCO_Feed_Temp_ColdGrp', 'Feed Temp to Cold Group'],
                    'brine_out_t': ['HTCO_Brine_Disch_Temp', 'Brine Discharge Temp'],
                    'cond_temp': ['condensate temp', 'HTC1_Cond_Temp', 'HTCO_Cond_Temp'],
                    # Each HTC calc gets its OWN condensate temp, preferring the value from that calc's own
                    # HTC sheet, and only falling back to the shared Operational reading if the HTC sheet
                    # didn't supply one. This is what keeps the live calculator in agreement with the stored
                    # (graphed) HTC: the two source sheets can legitimately disagree on condensate temp
                    # (e.g. the Overall-HTC sheet used 50C from Jun 11 while Operational still read ~76C),
                    # and for HTC purposes the HTC sheet's own value is authoritative.
                    'htc1_cond_temp': ['HTC1_Cond_Temp', 'condensate temp'],
                    'htco_cond_temp': ['HTCO_Cond_Temp', 'condensate temp'],
                    'mra_t1': ['1st Effect Vapour Temp', 'HTC1_Vapor_Temp', 'HTCO_Vapor_Temp'],
                    'mra_bt1': ['1st effect brine temp', 'HTC1_Brine_Temp'],
                    'steam': ['LP Steam consumption', 'HTC1_Steam_TPH', 'HTCO_Steam_TPH'],
                    'sw_total': ['Sea Water Feed', 'HTCO_Feed_Flow'],
                    'desal': ['Desal production', 'HTC1_Product_Flow', 'HTCO_Product_Flow'],
                    'cond_flow': ['Condensate Return', 'HTC1_Cond_Flow', 'HTCO_Cond_Flow'],
                }
                
                for cat in ['Feed', 'Product']:
                    for param, d in WATER_SPECS[cat].items(): 
                        db_to_var_mapping[d['var']] = [d['db_col']]
                for param, d in BRINE_SPECS.items():
                    db_to_var_mapping[d['var']] = [d['db_col']]
                db_to_var_mapping['mid_effects_temp'] = ['HTC1_Feed_Temp_Eff4to7', 'Intermediate Effects Avg Brine Temp']
                db_to_var_mapping['htc1_feed_flow'] = ['HTC1_Feed_Flow']
                db_to_var_mapping['steam_in_t'] = ['Steam Inlet Temp']
                db_to_var_mapping['chem_anti_ppm'] = ['Anti_PPM', 'AS_PPM']
                db_to_var_mapping['chem_foam_ppm'] = ['Foam_PPM', 'AF_PPM']
                db_to_var_mapping['chem_anti_cons'] = ['Antiscalant (kg)', 'AS_KgHr']
                db_to_var_mapping['chem_foam_cons'] = ['Antifoam (kg)', 'AF_KgHr']

                loaded_vars = False
                n_loaded = 0
                for var_key, col_names in db_to_var_mapping.items():
                    for col_name in col_names:
                        if col_name in row.index and pd.notna(row[col_name]):
                            try:
                                val_str = str(row[col_name]).strip()
                                if val_str and val_str.lower() not in ['nan', 'none', 'null', 'na']:
                                    if var_key == 'remarks':
                                        if _is_blank_remark(val_str):
                                            break
                                        val = val_str
                                    else: 
                                        val = float(val_str.replace(',', ''))
                                    # Heat transfer areas are fixed equipment geometry. An old row that
                                    # stored 0/blank must not overwrite the real constant, or every HTC
                                    # on this date silently reads 0.
                                    if var_key in ('area_1st', 'area_overall') and (not val or val <= 0):
                                        break
                                    st.session_state.vars[var_key] = val
                                    for tk in SYNC_MAP.get(var_key, []): 
                                        st.session_state[tk] = val
                                    loaded_vars = True
                                    n_loaded += 1
                                break
                            except: 
                                pass 
                if loaded_vars: 
                    st.session_state.date_status = ('partial' if n_loaded < 12 else 'full')
                    st.session_state.date_status_n = n_loaded
                else:
                    # The date row exists but every mapped field is blank - treat it as no data at all,
                    # which is exactly the case that used to leave another date's readings on screen.
                    st.session_state.date_status = 'blank'
                    st.session_state.date_status_n = 0
                st.rerun()

        if not date_found:
            st.session_state.date_status = 'none'
            st.session_state.date_status_n = 0
            st.rerun()

    st.title(f"{unit.name} Management Suite")
    if sor_pending:
        st.info(f"**{unit.name} SOR baseline pending.** Readings, KPIs, trends and reports work as normal. SOR "
                "comparisons and fouling alerts stay off until a post-cleaning baseline is set.")

    # State plainly what the selected date actually holds. Every field was cleared before loading, so
    # anything not supplied by this date's record reads 0 rather than carrying over from another day.
    _ds = st.session_state.get('date_status', 'none')
    _dn = st.session_state.get('date_status_n', 0)
    _dstr = log_date.strftime('%d-%m-%Y')
    if _ds == 'full':
        st.success(f"Showing logged data for {_dstr} ({_dn} fields).")
    elif _ds == 'partial':
        st.warning(f"Only partial data was logged for {_dstr} ({_dn} fields). Everything not logged that day is shown as 0, not carried over from another date.")
    elif _ds == 'blank':
        st.error(f"A record exists for {_dstr} but it contains no readings. All values are shown as 0 - nothing here is measured data.")
    else:
        st.error(f"No data was logged for {_dstr}. All values are shown as 0 - nothing here is measured data.")

    tabs = st.tabs([
        "Inputs", "Performance", "Heat Transfer", "Water Quality", 
        "Chemicals", "Prediction", "Reports", 
        "Model", "Bulk Upload"
    ])

    ops_data = {
        'Steam': get_v('steam'), 
        'Desal': get_v('desal'), 
        'Gross Prod': get_v('gross'), 
        'SW_Feed_1st': get_v('sw_upper'), 
        'SW Total': get_v('sw_total'), 
        'Brine Return': get_v('brine_ret'),
        'SW In_overall': get_v('sw_in_t'), 
        'Brine Out_overall': get_v('brine_out_t'), 
        'Stm In_1st': get_v('mra_t1'), 
        'Brine_1st': get_v('mra_bt1'), 
        'Press_1st': get_v('mra_press')
    }
    
    ops_data['GOR'] = ops_data['Gross Prod'] / ops_data['Steam'] if ops_data['Steam'] > 0 else 0
    ops_data['Recovery'] = (ops_data['Gross Prod'] / ops_data['SW Total']) * 100 if ops_data['SW Total'] > 0 else 0
    ops_data['Conversion'] = ops_data['Desal'] / ops_data['SW Total'] if ops_data['SW Total'] > 0 else 0
    ops_data['Economy'] = ops_data['Steam'] / ops_data['Desal'] if ops_data['Desal'] > 0 else 0

    display_effect_df = pd.merge(BASE_EFFECTS, st.session_state.shared_effect_df, on="Effect ID")
    for col in ["Base Vapor (°C)", "Live Vapor (°C)", "Base Brine (°C)", "Live Brine (°C)", "Base HTC"]:
        if col not in display_effect_df.columns:
            display_effect_df[col] = np.nan
            
    display_effect_df = display_effect_df[["Effect ID", "Base Vapor (°C)", "Live Vapor (°C)", "Base Brine (°C)", "Live Brine (°C)", "Base HTC"]]

    # ---- HEAT DUTY (steam condensation basis) --------------------------------------------------
    # Mirrors cols V/W/X of BOTH HTC sheets:
    #   ms (kg/hr) = Steam(TPH) x 1000
    #   W  (kJ/hr) = ms x latent heat
    #   Q  (W)     = W x 1000 / 3600
    ops_data['q_1st'] = (ops_data['Steam'] * 1000 * LATENT_HEAT_STEAM_KJ_KG * 1000) / 3600

    def _lmtd_scalar(dt1, dt2):
        """LMTD = (dT1 - dT2) / ln(dT1/dT2), col N of both sheets. Returns 0 when either driving
        force is missing or non-positive, so the HTC downstream honestly reports 0 rather than a
        fabricated number. Note dT2 > dT1 in this plant's data - the formula handles that fine."""
        try:
            if dt1 is None or dt2 is None or pd.isna(dt1) or pd.isna(dt2):
                return 0.0
            if dt1 <= 0 or dt2 <= 0:
                return 0.0
            if dt1 == dt2:
                return float(dt1)
            return (dt1 - dt2) / math.log(dt1 / dt2)
        except Exception:
            return 0.0

    # ---- 1st EFFECT HTC  (sheet: '1st effect-HTC') ----------------------------------------------
    # dT1 = 1st effect vapour temp - 1st effect brine temp        (col L)
    # dT2 = condensate temp - AVG BRINE TEMP OF EFFECTS 4,5,6,7   (col M)
    #       NB: the sheet labels that column "Feed Temp", but its tag row reads "Avg of effects of
    #       7,6,5,4". It is NOT a seawater temperature.
    ops_data['dt_1st'] = get_v('mra_t1') - get_v('mra_bt1')
    _cond_1st = get_v('htc1_cond_temp') or get_v('cond_temp')
    ops_data['dt2_1st'] = _cond_1st - get_v('mid_effects_temp')
    ops_data['lmtd_1st'] = _lmtd_scalar(ops_data['dt_1st'], ops_data['dt2_1st'])
    _a1 = get_v('area_1st')
    ops_data['htc_1st'] = (
        ops_data['q_1st'] / (_a1 * ops_data['lmtd_1st'])
        if ops_data['lmtd_1st'] > 0 and _a1 > 0 else 0
    )
    ops_data['fouling_1st'] = 1 / ops_data['htc_1st'] if ops_data['htc_1st'] > 0 else 0
    # Rf = 1/U_actual - 1/U_SOR_baseline   (col AC)
    ops_data['rf_1st'] = (
        np.nan if sor_pending else
        (1 / ops_data['htc_1st']) - (1 / HTC_1ST_U_SOR) if ops_data['htc_1st'] > 0 else 0
    )

    # ---- OVERALL HTC: REMOVED ------------------------------------------------------------------
    # Reliance asked for the Overall HTC calculation to be taken out of the tool entirely, so it is
    # no longer computed, stored, displayed or reported. Fouling is assessed on the 1st effect
    # coefficient alone. The Overall-HTC input columns remain in EXACT_DB_COLUMNS so that historical
    # rows already written to the sheet stay readable and nothing is silently dropped from the
    # registry - they are simply no longer populated or surfaced.

    # Simple (non-LMTD) cascade delta, shown for reference only.
    ops_data['dt_overall_simple'] = get_v('mra_t1') - get_v('brine_11')

    mra_data = {}
    coefs = st.session_state[unit.coef_key] 
    model_type = coefs.get("model_type", "OLS")

    # Live predictor vector, built straight off MED_MRA_PARAMS so it can never fall out of step with
    # the order the model was trained in - a mismatch here would silently feed the wrong number into
    # the wrong coefficient and produce a confident, completely wrong prediction.
    live_input_arr = [get_v(v) for v in MRA_LIVE_VARS]

    # Per-plant reference values written by the last calibration, falling back to the provisional
    # figures until a calibration has actually been committed.
    # MRA_BASELINE holds MED-4's operating means, so a unit that requires its own calibration gets blanks.
    live_baseline = {k: float(coefs.get(f"BASE_{k}", np.nan if unit.require_calibration else MRA_BASELINE[k]))
                     for k in MRA_COEF_KEYS}

    # Flags the dashboard uses to be upfront about how trustworthy the number is.
    mra_data['calibrated'] = bool(coefs.get("calibrated", 0))
    mra_data['n_predictors'] = N_MRA_PREDICTORS

    def _ols_predict(coef_block):
        """Dot product of the coefficient block with the live inputs. Any predictor absent from the
        block contributes zero rather than raising, so a config saved by an older build still yields
        a usable number instead of crashing the whole dashboard."""
        total = float(coef_block.get("Intercept", 0.0))
        for _k, _v in zip(MRA_COEF_KEYS, live_input_arr):
            total += float(coef_block.get(_k, 0.0)) * float(_v)
        return total

    if model_type == "OLS":
        mra_data['Predicted'] = _ols_predict(coefs)
    else:
        # The trained RF/XGB model is a .pkl on the LOCAL disk, which Streamlit Cloud wipes on every
        # container restart. The calibration coefficients now persist in the Google Sheet, so
        # model_type correctly survives as "Random Forest"/"XGBoost" while the model file itself does
        # not. Previously a bare except swallowed that and silently returned 0. Now we fall back to the
        # OLS formula so a real number is still produced, and flag that the model needs retraining.
        mra_data['model_missing'] = False
        active_model = None
        try:
            active_model = joblib.load(AI_MODEL_FILE)
        except Exception:
            # Local .pkl is gone (ephemeral disk). Rebuild it from the copy kept in the sheet.
            if load_model_blob is not None:
                try:
                    active_model = load_model_blob(db_conn, LOCAL_CONFIG_FILE)
                    if active_model is not None:
                        try:
                            joblib.dump(active_model, AI_MODEL_FILE)  # re-cache locally for this session
                        except Exception:
                            pass
                except Exception:
                    active_model = None
        if active_model is not None:
            try:
                live_df = pd.DataFrame([live_input_arr], columns=MRA_COEF_KEYS)
                mra_data['Predicted'] = float(active_model.predict(live_df)[0])
            except Exception:
                # A stored model trained on the OLD 7-input set will reject this 10-column frame.
                # That is the correct outcome - better to drop to the OLS block than to coerce the
                # columns and predict from a model that was never fitted on these inputs.
                active_model = None
        if active_model is None:
            # Fall back to the CALIBRATED OLS block that is always stored alongside the AI selection,
            # and only drop to the provisional default if even that is absent.
            mra_data['model_missing'] = True
            _b = {k: coefs.get(k, MED_MRA_COEF_DEFAULT.get(k, 0.0)) for k in MED_MRA_COEF_DEFAULT}
            mra_data['Predicted'] = _ols_predict(_b)

    mra_data['Actual'] = ops_data['Gross Prod']
    mra_data['Residual'] = mra_data['Actual'] - mra_data['Predicted']
    mra_pending = unit.require_calibration and not mra_data['calibrated']
    if mra_pending:
        # The default intercept is MED-4's mean production. Predicting from it would raise fouling
        # alerts on this unit from another unit's output.
        mra_data.update(Predicted=0.0, Residual=0.0, not_calibrated=True)

    var_data = []
    for _key, _label, _val in zip(MRA_COEF_KEYS, MRA_LABELS, live_input_arr):
        base = live_baseline[_key]
        design = MRA_DESIGN.get(_key)
        dev = _val - base
        weight = coefs.get(_key, 0.0)
        # Feature importances are not coefficients, so a per-parameter m3/h impact is only
        # meaningful in OLS mode.
        impact = dev * weight if model_type == "OLS" else np.nan
        var_data.append([_label, design, base, _val, dev, weight, impact])

    mra_data['Variance_DF'] = pd.DataFrame(var_data, columns=["Parameter", "Design", "Baseline", "Live Input", "Deviation", "Regression Weight", "Impact (TPH)"])

    def _chem_day_val(col):
        """Read one derived dosing figure for the selected date from the registry.

        The Chemicals tab already does this lookup, but it runs later in the render and its local
        helper is not in scope here, so the daily report was previously built with no dosing data at
        all. Returns None when there is no record, which the report prints as 'No record'.
        """
        try:
            _lg = st.session_state.get(unit.logs_key)
            if _lg is None or _lg.empty or 'Date' not in _lg.columns:
                return None
            _t = _lg.copy()
            _t['Date'] = standardize_dates(_t['Date']).dt.strftime('%Y-%m-%d')
            _hit = _t[_t['Date'] == log_date.strftime('%Y-%m-%d')]
            if _hit.empty or col not in _hit.columns:
                return None
            _v = pd.to_numeric(_hit.iloc[-1][col], errors='coerce')
            return float(_v) if pd.notna(_v) else None
        except Exception:
            return None

    water_data = {'Feed': {}, 'Product': {}, 'Brine': {}}
    for cat in ['Feed', 'Product']:
        for param, details in WATER_SPECS[cat].items():
            val = get_v(details['var'])
            status = "Pass" if details['lim'][0] <= val <= details['lim'][1] else "Fail"
            water_data[cat][param] = {'min': details['lim'][0], 'max': details['lim'][1], 'val': val, 'status': status, 'db_col': details['db_col']}

    # Brine carries no specified limits on the source sheet, so min/max are left as None and the
    # report prints a dash in the specification column rather than grading it against a limit that
    # does not exist. It is included so the daily report covers all three streams.
    for param, details in BRINE_SPECS.items():
        water_data['Brine'][param] = {
            'min': None, 'max': None, 'val': get_v(details['var']),
            'status': 'Not graded', 'db_col': details['db_col']
        }

    chem_data = {
        'anti_ppm': get_v('chem_anti_ppm'),
        'anti_cons': get_v('chem_anti_cons'),
        'foam_ppm': get_v('chem_foam_ppm'),
        'foam_cons': get_v('chem_foam_cons'),
        # Derived dosing figures for the day, read from the stored chemical-dose record when present.
        # Keys match what the daily report's Chemical Programme section looks for.
        'AS_KgHr': _chem_day_val('AS_KgHr'), 'AS_PPM': _chem_day_val('AS_PPM'),
        'AF_KgHr': _chem_day_val('AF_KgHr'), 'AF_PPM': _chem_day_val('AF_PPM'),
    }

    # --- TAB 0: INPUTS & PFD ---
    with tabs[0]:
        tab0_subtabs = st.tabs(["Data Entry", "Live PFD Monitor"])

        with tab0_subtabs[0]:
            st.subheader("Daily Data Entry")
            st.caption(
                "Five sections, one per source sheet in the plant workbook. Shared readings entered under "
                "**Operational** flow straight into the HTC sections - you only re-enter what's genuinely "
                "specific to each HTC calculation."
            )
            if mra_data['Predicted'] > 950:
                st.warning("MRA Prediction is unusually high (>950 m³/h). Check that 'Sea Water Feed' (~2100) wasn't entered into 'Sea Water Upper' (~550).")

            entry = st.tabs([
                "1 · Operational",
                "2 · HTC — 1st Effect",
                "3 · HTC — Overall",
                "4 · Feed & Brine",
            ])

            # ---------------------------------------------------------------- 1 · OPERATIONAL
            with entry[0]:
                st.caption("Source sheet: **Operational data**. Everything the plant logs daily from the DCS.")
                if unit is not MED4:
                    with st.expander(f"{unit.name} instrument tags"):
                        st.dataframe(pd.DataFrame(
                            [(_TAG_LABELS[v], t) for v, t in unit.tags.items()], columns=["Reading", "Tag"]),
                            use_container_width=True, hide_index=True)

                st.markdown("**Flows** — m³/h (steam in TPH)")
                f1, f2, f3, f4 = st.columns(4)
                with f1:
                    st.number_input("Sea Water Upper", key="in_sw_up", on_change=sync_var, args=('sw_upper', 'in_sw_up'), help=unit.tag_help('sw_upper'))
                    st.number_input("Sea Water Lower", key="in_sw_low", on_change=sync_var, args=('sw_lower', 'in_sw_low'), help=unit.tag_help('sw_lower'))
                with f2:
                    st.number_input("Sea Water Feed (total)", key="in_sw_tot", on_change=sync_var, args=('sw_total', 'in_sw_tot'), help=unit.tag_help('sw_total'))
                    st.number_input("Brine Water Return", key="in_brine", on_change=sync_var, args=('brine_ret', 'in_brine'), help=unit.tag_help('brine_ret'))
                with f3:
                    st.number_input("Desal Production (net)", key="in_desal", on_change=sync_var, args=('desal', 'in_desal'), help=unit.tag_help('desal'))
                    st.number_input("Gross Production", key="in_gross", on_change=sync_var, args=('gross', 'in_gross'))
                with f4:
                    st.number_input("LP Steam Consumption (TPH)", key="in_steam", on_change=sync_var, args=('steam', 'in_steam'), help=unit.tag_help('steam'))
                    st.number_input("Condensate Return", key="in_cond_flow", on_change=sync_var, args=('cond_flow', 'in_cond_flow'), help=unit.tag_help('cond_flow'))

                st.divider()
                st.markdown("**Temperatures** — °C")
                t1, t2, t3, t4 = st.columns(4)
                with t1:
                    st.number_input("1st Effect Vapour Temp", key="in_t1", on_change=sync_var, args=('mra_t1', 'in_t1'),
                                    help=f"Tag {unit.tags['mra_t1']}. Feeds BOTH HTC calculations as the hot-side source temp.")
                    st.number_input("1st Effect Brine Temp", key="in_bt1", on_change=sync_var, args=('mra_bt1', 'in_bt1'),
                                    help=f"Tag {unit.tags['mra_bt1']}. Hot-side sink for the 1st Effect HTC.")
                with t2:
                    st.number_input("Condensate Temp", key="in_cond_temp", on_change=sync_var, args=('cond_temp', 'in_cond_temp'),
                                    help=f"Tag {unit.tags['cond_temp']}. Cold-side source for BOTH HTC calculations.")
                    st.number_input("Brine Discharge Temp", key="in_brine_out", on_change=sync_var, args=('brine_out_t', 'in_brine_out'),
                                    help=" ".join(filter(None, [unit.tag_help('brine_out_t'), "Brine discharge temperature (recorded for reference)."])))
                with t3:
                    st.number_input("11th Effect Brine Temp", key="in_brine_11", on_change=sync_var, args=('brine_11', 'in_brine_11'), help=unit.tag_help('brine_11'))
                    st.number_input("Motive Steam Inlet Temp", key="in_steam_in_t", on_change=sync_var, args=('steam_in_t', 'in_steam_in_t'), help=unit.tag_help('steam_in_t'))
                with t4:
                    st.number_input("SW Condenser (FFC) I/L Temp", key="in_sw_in", on_change=sync_var, args=('sw_in_t', 'in_sw_in'), help=unit.tag_help('sw_in_t'))
                    st.number_input("SW Condenser (FFC) O/L Temp", key="in_sw_out", on_change=sync_var, args=('sw_out_t', 'in_sw_out'), help=unit.tag_help('sw_out_t'))

                st.divider()
                st.markdown("**Pressures, Cooling Water & Chemicals**")
                p1, p2, p3, p4 = st.columns(4)
                with p1:
                    st.number_input("1st Effect Vapour Pressure (mmHg)", key="in_press", on_change=sync_var, args=('mra_press', 'in_press'), help=unit.tag_help('mra_press'))
                    st.number_input("LP Steam Pressure (kg/cm²g)", key="in_stm_press", on_change=sync_var, args=('stm_press', 'in_stm_press'), help=unit.tag_help('stm_press'))
                with p2:
                    st.number_input("Sea Water Pressure (kg/cm²g)", key="in_sw_press", on_change=sync_var, args=('sw_press', 'in_sw_press'))
                    st.number_input("Brine Discharge Pressure (kg/cm²g)", key="in_brine_press", on_change=sync_var, args=('brine_press', 'in_brine_press'))
                with p3:
                    st.number_input("CW Supply Temp (°C)", key="in_cw_supply", on_change=sync_var, args=('cw_supply', 'in_cw_supply'), help=unit.tag_help('cw_supply'))
                    st.number_input("CW Return Temp (°C)", key="in_cw_return", on_change=sync_var, args=('cw_return', 'in_cw_return'), help=unit.tag_help('cw_return'))
                    st.number_input("CW Flow (m³/h)", key="in_cw_flow", on_change=sync_var, args=('cw_flow', 'in_cw_flow'), help=unit.tag_help('cw_flow'))
                with p4:
                    st.number_input("Antiscalant Dosed (ppm)", key="in_anti_ppm", on_change=sync_var, args=('chem_anti_ppm', 'in_anti_ppm'))
                    st.number_input("Antiscalant Consumption (kg/hr)", key="in_anti_cons", on_change=sync_var, args=('chem_anti_cons', 'in_anti_cons'))
                    st.number_input("Antifoam Dosed (ppm)", key="in_foam_ppm", on_change=sync_var, args=('chem_foam_ppm', 'in_foam_ppm'))
                    st.number_input("Antifoam Consumption (kg/hr)", key="in_foam_cons", on_change=sync_var, args=('chem_foam_cons', 'in_foam_cons'))

                st.divider()
                st.number_input("Condensate Conductivity (µS/cm)", key="in_cond_cond", on_change=sync_var, args=('cond_cond', 'in_cond_cond'))
                st.text_area("Remarks", key="t0_remarks", on_change=sync_var, args=('remarks', 't0_remarks'), height=68,
                             help="Mirrors the Remarks box on the Reporting tab - edit either one.")

                # ---- Save the hand-entered readings to the registry --------------------------------
                # Pressures, CW flow and condensate conductivity have no column in the Operational bulk
                # sheet, so they must be typed in. This saves ONLY those fields + remarks for the selected
                # date, merging into the existing row - bulk-uploaded data for the date is left untouched.
                st.markdown("**Save manual readings**")
                st.caption(
                    ("Sea water / LP steam / brine pressure, CW flow, condensate conductivity and remarks are not "
                     "in the bulk sheet. " if not unit.op_extra_columns else
                     "Condensate conductivity is not in the bulk sheet; the pressures and CW flow are, but can also be typed here. ")
                    + f"Save them here so they stay in the history for {log_date.strftime('%d-%m-%Y')}. "
                    "Fields left at 0 are skipped, so they never overwrite a value saved earlier."
                )
                m_pwd, m_btn = st.columns([2, 1])
                manual_pwd = m_pwd.text_input("Password", type="password", key=unit.key("pwd_manual"),
                                              label_visibility="collapsed", placeholder="Master password to save")
                if m_btn.button("Save manual readings", use_container_width=True, key=unit.key("b_save_manual")):
                    if manual_pwd == "":
                        st.warning("Enter the master password, then click Save manual readings.")
                    elif manual_pwd == "12345678":
                        manual_row = {'Date': [log_date_str]}
                        for col, var in MANUAL_ONLY_FIELDS.items():
                            v = get_v(var)
                            manual_row[col] = [v if v else np.nan]
                        _rem = get_v('remarks')
                        manual_row['Remarks'] = [np.nan if _is_blank_remark(_rem) else str(_rem).strip()]
                        n_saved = sum(1 for k, v in manual_row.items() if k != 'Date' and pd.notna(v[0]))
                        if n_saved == 0:
                            st.warning("Nothing to save - all the manual fields are 0 and remarks are empty.")
                        else:
                            st.session_state[unit.logs_key] = upsert_daily_logs(
                                st.session_state[unit.logs_key], pd.DataFrame(manual_row))
                            save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                            st.success(f"Saved {n_saved} manual field(s) for {log_date.strftime('%d-%m-%Y')}.")
                            time.sleep(1.0)
                            st.rerun()
                    else:
                        st.error("Incorrect password.")

                # Effect-wise temperature cascade is no longer recorded by the team, so the input UI is
                # hidden. skip_eff is forced True so any downstream logic treats it as intentionally absent.
                if not get_v('skip_eff'):
                    st.session_state.vars['skip_eff'] = True

            # ---------------------------------------------------------------- 2 · HTC 1st EFFECT
            with entry[1]:
                st.caption("Source sheet: **1st effect-HTC**. Heat transfer across the 1st effect tube bundle only.")
                st.success(
                    "**Already taken from Operational** — steam rate, 1st effect vapour temp, 1st effect brine temp, "
                    "condensate temp. Only the two genuinely 1st-effect-specific readings are below."
                )
                h1a, h1b = st.columns(2)
                with h1a:
                    st.number_input(
                        "Avg Brine Temp of Effects 4-5-6-7 (°C)", key="in_mid_effects_temp",
                        on_change=sync_var, args=('mid_effects_temp', 'in_mid_effects_temp'),
                        help="On the source sheet this column is labelled 'Feed Temp', but the tag row reads "
                             "'Avg of effects of 7,6,5,4'. It is the COLD-SIDE reference (ΔT2) for this calculation "
                             "— NOT a seawater temperature. Typically ~49 °C."
                    )
                    st.number_input(
                        "Feed Flow to 1st Effect (m³/h)", key="in_htc1_feed_flow",
                        on_change=sync_var, args=('htc1_feed_flow', 'in_htc1_feed_flow'),
                        help=f"Tag {unit.tags['htc1_feed_flow']} as recorded on the 1st-effect sheet (~514 m³/h). This is NOT the total "
                             "seawater feed (~2062) used on the Overall sheet."
                    )
                with h1b:
                    st.number_input("1st Effect Heat Transfer Area (m²)", key="in_area_1st",
                                    on_change=sync_var, args=('area_1st', 'in_area_1st'),
                                    help="π × 5.5 m × 31,244 tubes × 0.024 m OD = 12,950 m²")

                st.divider()
                d1, d2, d3, d4 = st.columns(4)
                d1.metric("ΔT1 (vapour − brine)", f"{ops_data['dt_1st']:.2f} °C")
                d2.metric("ΔT2 (condensate − eff 4-7)", f"{ops_data.get('dt2_1st', 0):.2f} °C")
                d3.metric("LMTD", f"{ops_data.get('lmtd_1st', 0):.2f} °C")
                d4.metric("1st Effect HTC", f"{ops_data['htc_1st']:.1f} W/m²K")

            # ---------------------------------------------------------------- 3 · HTC OVERALL
            with entry[2]:
                st.caption("Source sheet: **Overall-HTC**. Heat transfer across all 11 effects combined.")
                st.success(
                    "**Already taken from Operational** — steam rate, 1st effect vapour temp, brine discharge temp, "
                    "condensate temp, total seawater feed. Only the two Overall-specific readings are below."
                )
                hoa, hob = st.columns(2)
                with hoa:
                    st.number_input(
                        "Feed Temp to Cold Group (°C)", key="in_feed_cold",
                        on_change=sync_var, args=('feed_cold', 'in_feed_cold'),
                        help="On the source sheet this column is also labelled 'Feed Temp' — but here it means the "
                             "feed temperature into the cold group (~40 °C), a DIFFERENT measurement from the "
                             "'Feed Temp' on the 1st-effect sheet. It is the cold-side reference (ΔT2) here."
                    )
            # ---------------------------------------------------------------- 4 · FEED & BRINE
            with entry[3]:
                st.caption("Source sheet: **Feed & Brine Water Analysis**. Daily lab results.")
                st.checkbox("Skip water analysis today", key="in_skip_wq", on_change=sync_var, args=('skip_wq', 'in_skip_wq'))
                if not get_v('skip_wq'):
                    wf, wb_ = st.columns(2)
                    with wf:
                        st.markdown("**Feed Water (Sea Water)**")
                        for p, dd in WATER_SPECS["Feed"].items():
                            lo, hi = dd['lim']
                            st.number_input(f"{p}", key=f"in_{dd['var']}", on_change=sync_var,
                                            args=(dd['var'], f"in_{dd['var']}"), help=f"Specified limit: {lo} – {hi}")
                    with wb_:
                        st.markdown("**Brine Water**")
                        st.caption("No specified limits on the source sheet — tracked for trending.")
                        for p, dd in BRINE_SPECS.items():
                            st.number_input(f"{p}", key=f"in_{dd['var']}", on_change=sync_var,
                                            args=(dd['var'], f"in_{dd['var']}"))

            # NOTE: The "5 · Desal Product" manual-entry section was removed at Reliance's request.
            # Desal/product water quality is NO LONGER captured or shown on screen anywhere in the app,
            # but it is still ingested through the "Desal (Product) Analysis" bulk-upload tab and stored
            # against the Product_* columns, so the history stays queryable in the backend and the
            # figures continue to appear in the generated Word reports.

        with tab0_subtabs[1]:
            st.markdown("### Process Flow Diagram - Live Tags")
            if PIL_INSTALLED and (os.path.exists("Desal PFD (1).TIF") or os.path.exists("Desal PFD (1).tiff") or os.path.exists("Desal PFD.TIF")):
                try:
                    from PIL import Image
                    file_name = "Desal PFD (1).TIF" if os.path.exists("Desal PFD (1).TIF") else ("Desal PFD (1).tiff" if os.path.exists("Desal PFD (1).tiff") else "Desal PFD.TIF")
                    img = Image.open(file_name).convert("RGB")
                    buffered = BytesIO()
                    img.save(buffered, format="PNG")
                    img_str = base64.b64encode(buffered.getvalue()).decode()
                    
                    html_view = f"""
                    <div style="position: relative; width: 100%; max-width: 1200px; margin: auto; background: #fff; border: 2px solid #ddd; border-radius: 8px; overflow: hidden;">
                        <img src="data:image/png;base64,{img_str}" style="width: 100%; display: block;" alt="MED PFD"/>
                        
                        <div style="position: absolute; top: 5%; left: 2%; background: rgba(0,20,50,0.85); color: #00ff00; padding: 6px 12px; font-family: monospace; border: 1px solid #00ff00; border-radius: 4px; box-shadow: 0 0 8px #00ff00; font-size: 13px;">
                            <strong>SEA WATER SYSTEM</strong><br>
                            Sea Water Feed: {ops_data['SW Total']} m³/h<br>
                            Sea Water Upper: {ops_data['SW_Feed_1st']} m³/h<br>
                            Sea Water Lower: {get_v('sw_lower')} m³/h<br>
                            Sea Water cond I/L temp: {ops_data['SW In_overall']} °C<br>
                            Sea Water Condenser O/L Temp: {get_v('sw_out_t')} °C<br>
                            CW supply: {get_v('cw_supply')}
                        </div>
                        
                        <div style="position: absolute; top: 5%; right: 2%; background: rgba(50,0,0,0.85); color: #ff3333; padding: 6px 12px; font-family: monospace; border: 1px solid #ff3333; border-radius: 4px; box-shadow: 0 0 8px #ff3333; font-size: 13px;">
                            <strong>STEAM & 1ST EFFECT</strong><br>
                            LP Steam consumption: {ops_data['Steam']} TPH<br>
                            1st Effect Vapour Temp: {ops_data['Stm In_1st']} °C<br>
                            1st effect vapour pressure: {ops_data['Press_1st']} mmHg<br>
                            1st effect brine temp: {ops_data['Brine_1st']} °C<br>
                            Delta T: {ops_data['dt_1st']:.2f} °C
                        </div>

                        <div style="position: absolute; bottom: 5%; left: 2%; background: rgba(0,50,50,0.85); color: #00ffff; padding: 6px 12px; font-family: monospace; border: 1px solid #00ffff; border-radius: 4px; box-shadow: 0 0 8px #00ffff; font-size: 13px;">
                            <strong>PRODUCTION</strong><br>
                            Gross production: {ops_data['Gross Prod']} m³/h<br>
                            Desal production: {ops_data['Desal']} m³/h<br>
                            Condensate Return: {get_v('cond_flow')}<br>
                            condensate temp: {get_v('cond_temp')} °C
                        </div>
                        
                        <div style="position: absolute; bottom: 5%; right: 2%; background: rgba(50,25,0,0.85); color: #ff9900; padding: 6px 12px; font-family: monospace; border: 1px solid #ff9900; border-radius: 4px; box-shadow: 0 0 8px #ff9900; font-size: 13px;">
                            <strong>BRINE SYSTEM</strong><br>
                            Brine Water Return: {ops_data['Brine Return']} m³/h<br>
                            Brine Discharge Temp: {ops_data['Brine Out_overall']} °C<br>
                            CW Return: {get_v('cw_return')}
                        </div>
                    </div>
                    """
                    st.components.v1.html(html_view, height=800)
                except Exception as e:
                    st.error(f"Could not render TIF overlay. Error: {e}")
            else:
                st.info("Digital Twin HUD: Please upload 'Desal PFD (1).TIF' into the application directory to unlock the live interactive diagram overlay.")

    # --- TAB 1: FLOW KPIs & SOR MATRIX ---
    with tabs[1]:
        st.subheader("Performance Overview")

        anti_gm_m3 = (get_v('chem_anti_cons') / ops_data['SW Total']) * 1000 if ops_data['SW Total'] > 0 else 0
        foam_gm_m3 = (get_v('chem_foam_cons') / ops_data['SW Total']) * 1000 if ops_data['SW Total'] > 0 else 0
        has_anti_kg = get_v('chem_anti_cons') > 0
        has_foam_kg = get_v('chem_foam_cons') > 0

        # --- Headline KPI cards: the numbers Reliance/Chembond actually track day to day, up front ---
        st.markdown("##### Headline Performance Indicators")
        # Every card here is a DERIVED figure, so the whole row is captioned as calculated rather
        # than colouring each number individually (st.metric does not accept inline HTML).
        st.caption(f"{_LEGEND_HTML} &nbsp;— the cards below are all calculated values.",
                   unsafe_allow_html=True)
        kpi1, kpi2, kpi3, kpi4 = st.columns(4)
        kpi1.metric("GOR", f"{ops_data['GOR']:.2f}", f"{ops_data['GOR'] - SOR_REF['GOR']:+.2f} vs SOR" if SOR_REF['GOR'] is not None else None,
                    help=f"Gain Output Ratio: Gross production / Steam consumption. SOR baseline ({SOR_PERIOD}): {_ref_txt(SOR_REF['GOR'], 2)}")
        kpi2.metric("Gross Production", f"{ops_data['Gross Prod']:.1f} m³/h",
                    f"{ops_data['Gross Prod'] - DESIGN_REF['Gross_Prod']:+.1f} vs design",
                    help="Gross desal water production against the 1000 m³/h design figure.")
        kpi3.metric("1st Effect HTC", f"{ops_data['htc_1st']:.1f} W/m²K",
                    f"{ops_data['htc_1st'] - HTC_1ST_U_SOR:+.1f} vs SOR" if not sor_pending else None,
                    help="First effect heat transfer coefficient (steam condensation basis)")
        kpi4.metric("Recovery", f"{ops_data['Recovery']:.1f}%",
                    f"{ops_data['Recovery'] - DESIGN_REF['Recovery']:+.1f} vs design",
                    help="Gross production / Total sea water feed")
        st.divider()

        def color_diff(val):
            try:
                v = float(val)
                if sor_pending and pd.isna(v):
                    return ''
                color = 'green' if v >= 0 else 'red'
                return f'color: {color}; font-weight: bold'
            except:
                return ''

        def _sor_row(param, uom, design, sor_key, actual):
            """One row of an SOR comparison table. The SOR figure always comes from SOR_REF so the
            tables, KPI cards and report can never disagree about the baseline."""
            sor = SOR_REF[sor_key]
            sor = np.nan if sor is None else sor
            return {"Parameter": param, "UOM": uom, "Design": unit.design_text.get(sor_key, design), "SOR Base": sor,
                    "Actual": actual, "Difference": actual - sor}

        st.caption(f"SOR baseline: {SOR_PERIOD} (post-cleaning start of run, verified by RIL CTS)." if not sor_pending
                   else f"{unit.name} SOR baseline: pending. Design and actual figures are shown; SOR columns fill in once it is set.")

        st.markdown("#### Sea Water")
        df_a = pd.DataFrame([
            _sor_row("Temp.", "°C", "19-35", 'SW_Temp', get_v('sw_in_t')),
            _sor_row("Pressure", "kg/cm2-g", "2.5", 'SW_Press', get_v('sw_press')),
            _sor_row("Total sea water flow to desal unit", "m3/hr", "2400", 'SW_Total', ops_data['SW Total']),
        ])
        st.dataframe(df_a.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.1f}", "Actual": "{:.1f}", "Difference": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### LP Steam")
        df_b = pd.DataFrame([
            _sor_row("Total Flow (Thermocompressor + NCG)", "Tonne/hr", "97.5", 'Steam_TPH', ops_data['Steam']),
            _sor_row("Pressure", "kg/cm2-g", "3.5", 'Steam_Press', get_v('stm_press')),
            _sor_row("Motive Steam Inlet Temp.", "°C", "176", 'Steam_Inlet_Temp', get_v('steam_in_t')),
            _sor_row("First Effect Vapour Temp.", "°C", "69", 'Vapour_Temp_1st', get_v('mra_t1')),
        ])
        st.dataframe(df_b.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.2f}", "Actual": "{:.2f}", "Difference": "{:+.2f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Cooling Water")
        df_c = pd.DataFrame([
            _sor_row("Flow", "m3/hr", "4200", 'CW_Flow', get_v('cw_flow')),
            _sor_row("Cooling Water Supply Temp", "°C", "32", 'CW_Supply_Temp', get_v('cw_supply')),
            _sor_row("Cooling Water Return Temp", "°C", "41", 'CW_Return_Temp', get_v('cw_return')),
        ])
        st.dataframe(df_c.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.1f}", "Actual": "{:.1f}", "Difference": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Desalinated Water")
        df_d = pd.DataFrame([
            _sor_row("Desal water production", "m3/hr", "1000", 'Desal_Net', ops_data['Desal']),
            _sor_row("Conductivity", "microS/cm", "<15", 'Product_Cond', get_v('p_cond')),
        ])
        st.dataframe(df_d.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.1f}", "Actual": "{:.1f}", "Difference": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Brine Discharge")
        df_e = pd.DataFrame([
            _sor_row("Flow", "m3/hr", "1400", 'Brine_Flow', ops_data['Brine Return']),
            _sor_row("Temp.", "°C", "43.5", 'Brine_Temp', ops_data['Brine Out_overall']),
            _sor_row("Pressure", "kg/cm2-g", "6", 'Brine_Press', get_v('brine_press')),
        ])
        st.dataframe(df_e.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.1f}", "Actual": "{:.1f}", "Difference": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Condensate Return")
        df_f = pd.DataFrame([
            _sor_row("Quantity", "m3/hr", "100", 'Cond_Flow', get_v('cond_flow')),
            _sor_row("Temp.", "°C", "70", 'Cond_Temp', get_v('cond_temp')),
            _sor_row("Conductivity", "microS/cm", "<15", 'Cond_Cond', get_v('cond_cond')),
        ])
        st.dataframe(df_f.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.1f}", "Actual": "{:.1f}", "Difference": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Plant Capacity Details")
        df_h = pd.DataFrame([
            _sor_row("Gross desal water production", "tph", "1000", 'Gross_Prod', ops_data['Gross Prod']),
            _sor_row("Conversion (Product to Feed)", "%", "41.6", 'Conversion_Pct', ops_data['Conversion'] * 100),
            _sor_row("GOR / Steam Economy", "-", "10.5", 'GOR', ops_data['GOR']),
            _sor_row("Steam Economy (Steam/Desal)", "Norms", "0.088", 'Steam_Economy', ops_data['Economy']),
            _sor_row("1st effect vapour temp.", "°C", "74", 'Vapour_Temp_1st', get_v('mra_t1')),
            _sor_row("1st effect pressure", "mm Hg", "248", 'Press_1st', get_v('mra_press')),
            _sor_row("1st effect brine temp.", "°C", "69", 'Brine_Temp_1st', get_v('mra_bt1')),
            _sor_row("11th effect brine temp", "°C", "44", 'Brine_Temp_11th', get_v('brine_11')),
            _sor_row("Delta T (1st effect vapour temp -1st effect brine temp)", "°C", "4", 'DT_1st', ops_data['dt_1st']),
            _sor_row("Overall delta T(1st eff brine temp - 11th eff brine temp)", "°C", "25", 'DT_Overall', ops_data['dt_overall_simple']),
            _sor_row("Feed temp to cold group", "°C", "40", 'Feed_Cold_Temp', get_v('feed_cold')),
        ])
        st.dataframe(df_h.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.3f}", "Actual": "{:.3f}", "Difference": "{:+.3f}"}, na_rep="-"), use_container_width=True, hide_index=True)

        st.markdown("#### Chemical Dosing")
        st.caption("Dosing rate (gm/m³) needs a logged kg-consumption figure for the day; the dosed PPM figure is tracked independently.")
        _anti_sor, _foam_sor = (np.nan if SOR_REF[k] is None else SOR_REF[k] for k in ('Anti_PPM', 'Foam_PPM'))
        df_i = pd.DataFrame([
            {"Parameter": "Antiscalant", "UOM": "gm/m3 sea water", "Design": "7", "SOR Base": _anti_sor,
             "Actual": anti_gm_m3 if has_anti_kg else np.nan,
             "Difference": (anti_gm_m3 - _anti_sor) if has_anti_kg else np.nan,
             "Dosed (PPM)": get_v('chem_anti_ppm')},
            {"Parameter": "Antifoam", "UOM": "gm/m3 sea water", "Design": "0.25", "SOR Base": _foam_sor,
             "Actual": foam_gm_m3 if has_foam_kg else np.nan,
             "Difference": (foam_gm_m3 - _foam_sor) if has_foam_kg else np.nan,
             "Dosed (PPM)": get_v('chem_foam_ppm')}
        ])
        st.dataframe(
            df_i.style.map(color_diff, subset=['Difference']).format({"SOR Base": "{:.2f}", "Actual": "{:.2f}", "Difference": "{:+.2f}", "Dosed (PPM)": "{:.2f}"}, na_rep="-" if sor_pending else "No kg data logged"),
            use_container_width=True, hide_index=True
        )
        if not has_anti_kg or not has_foam_kg:
            missing_chem = ([] if has_anti_kg else ["antiscalant"]) + ([] if has_foam_kg else ["antifoam"])
            st.info(f"No {' or '.join(missing_chem)} consumption (kg) is logged for this date, so the gm/m³ dosing rate can't be calculated - only the dosed PPM figure is shown. Log daily kg consumption on the Chemical Dosing tab to enable this.")
        
        sor_export_dfs = {
            "Sea Water": df_a, "LP Steam": df_b, "Cooling Water": df_c, 
            "Desalinated Water": df_d, "Brine Discharge": df_e, 
            "Condensate Return": df_f, "Plant Capacity Details": df_h, 
            "Chemical Consumption": df_i
        }

    # --- TAB 2: OVERALL HTC ---
    with tabs[2]:
        st.subheader("Heat Transfer & Fouling")
        st.caption(
            "Steam-condensation basis: **U = Q / (A × LMTD)**, with "
            "**LMTD = (ΔT1 − ΔT2) / ln(ΔT1/ΔT2)**, exactly as in the `1st effect-HTC` source sheet. "
            "The Overall HTC calculation has been removed from the tool at Reliance's request."
        )

        htc_headline = st.columns(2)
        htc_headline[0].metric("1st Effect HTC", f"{ops_data['htc_1st']:.1f} W/m²K",
                               f"{ops_data['htc_1st'] - HTC_1ST_U_SOR:+.1f} vs SOR ({HTC_1ST_U_SOR:.0f})"
                               if not sor_pending else None)
        htc_headline[1].metric("1st Effect Fouling Rf", "Pending" if sor_pending else f"{ops_data['rf_1st']:.6f}",
                               help="Rf = 1/U_actual − 1/U_SOR. Rising = fouling building up.")

        if ops_data['htc_1st'] == 0:
            st.warning(
                "The HTC reads 0, which means one of its required temperatures is missing or non-physical "
                "(ΔT ≤ 0). Check the Inputs tab — the calculator reports 0 rather than inventing a value."
            )

        st.divider()
        c1 = st.container()

        with c1:
            st.markdown("#### 1st Effect")
            st.caption("Source: `1st effect-HTC` · Area 12,950 m² (single tube bundle)")
            st.number_input("1st Effect Heat Transfer Area (m²)", key="t2_area_1st",
                            on_change=sync_var, args=('area_1st', 't2_area_1st'))
            st.number_input("Avg Brine Temp, Effects 4-5-6-7 (°C)", key="t2_mid_effects_temp",
                            on_change=sync_var, args=('mid_effects_temp', 't2_mid_effects_temp'),
                            help="Cold-side reference. The source sheet calls this 'Feed Temp' — it is not a seawater temp.")
            _htc_steps = pd.DataFrame([
                {"Step": "ΔT1  =  vapour − 1st eff. brine", "Value": ops_data['dt_1st'], "Unit": "°C"},
                {"Step": "ΔT2  =  condensate − eff 4-7 avg", "Value": ops_data['dt2_1st'], "Unit": "°C"},
                {"Step": "LMTD", "Value": ops_data['lmtd_1st'], "Unit": "°C"},
                {"Step": "Q  (heat duty)", "Value": ops_data['q_1st'] / 1000, "Unit": "kW"},
                {"Step": "A  (area)", "Value": get_v('area_1st'), "Unit": "m²"},
                {"Step": "U = Q / (A × LMTD)", "Value": ops_data['htc_1st'], "Unit": "W/m²K"},
            ])
            # "A (area)" is the only entered figure in this table; everything else is derived from
            # the readings, so the two are coloured differently per the convention above.
            _entered_steps = {"A  (area)"}
            st.dataframe(
                _htc_steps.style
                    .format({"Value": "{:,.2f}"})
                    .apply(lambda col: [
                        f"color: {COLOR_INPUT}; font-weight:600" if _htc_steps.loc[i, "Step"] in _entered_steps
                        else f"color: {COLOR_CALC}; font-weight:600"
                        for i in col.index], subset=["Value"]),
                use_container_width=True, hide_index=True)
            st.caption(_LEGEND_HTML, unsafe_allow_html=True)

        st.divider()
        st.markdown("#### Fouling Trend")
        _logs = st.session_state[unit.logs_key]
        if _logs is not None and not _logs.empty and 'Date' in _logs.columns:
            tdf = _logs.copy()
            tdf['Date'] = standardize_dates(tdf['Date'])
            for c in ['1st Effect HTC']:
                tdf[c] = pd.to_numeric(tdf.get(c), errors='coerce')
            tdf = tdf.dropna(subset=['Date']).sort_values('Date')
            tdf = tdf[tdf['1st Effect HTC'].fillna(0) > 0]
            if len(tdf) > 1:
                g1, g2 = st.columns(2)
                for col, metric, base, colr in (
                    (g1, '1st Effect HTC', HTC_1ST_U_SOR, '#1f77b4'),
                ):
                    sub = tdf[tdf[metric] > 0]
                    if len(sub) > 1:
                        ch = alt.Chart(sub).mark_line(point=True, color=colr).encode(
                            x=alt.X('Date:T', title=None),
                            y=alt.Y(f'{metric}:Q', scale=alt.Scale(zero=False), title='W/m²K'),
                            tooltip=['Date:T', f'{metric}:Q'])
                        if base is not None:
                            rule = alt.Chart(pd.DataFrame({'y': [base]})).mark_rule(
                                color='red', strokeDash=[4, 4]).encode(y='y:Q')
                        trend = ch.transform_regression('Date', metric).mark_line(
                            color='black', strokeDash=[5, 5])
                        col.markdown(f"**{metric}** (red = SOR baseline)" if base is not None
                                     else f"**{metric}** (SOR baseline pending)")
                        col.altair_chart(ch + rule + trend if base is not None else ch + trend, use_container_width=True)
                    else:
                        col.info(f"Not enough {metric} history yet.")
            else:
                st.info("No HTC history in the registry yet. Upload HTC data on the Bulk Uploads tab to build a trend.")
        else:
            st.info("No HTC history in the registry yet.")

    # --- TAB 3: WATER ANALYSIS TAB ---
    with tabs[3]:
        st.subheader("Water Quality Analysis")
        st.caption(
            f"{_LEGEND_HTML}  Pass/Fail is graded against the specified limit shown beside each parameter.",
            unsafe_allow_html=True
        )
        if not get_v('skip_wq'):

            def _status_badge(status):
                """Colour-coded Pass/Fail pill. Colour carries the verdict at a glance, and the word
                is kept alongside it so the status is still readable in greyscale print and for
                colour-blind users."""
                if status == "Pass":
                    return ("<span style='background:#E6F4EA;color:#1E7B34;border:1px solid #1E7B34;"
                            "border-radius:10px;padding:2px 10px;font-weight:600;font-size:0.82rem'>PASS</span>")
                return ("<span style='background:#FCE8E6;color:#B3261E;border:1px solid #B3261E;"
                        "border-radius:10px;padding:2px 10px;font-weight:600;font-size:0.82rem'>FAIL</span>")

            w_col1, w_col2, w_col3 = st.columns(3)

            with w_col1:
                st.markdown("**Intake Seawater Matrix**")
                for param, d in WATER_SPECS["Feed"].items():
                    c_in, c_chk = st.columns([2, 2])
                    with c_in:
                        st.number_input(f"{param} ({d['lim'][0]}-{d['lim'][1]})", key=f"t3_{d['var']}",
                                        on_change=sync_var, args=(d['var'], f"t3_{d['var']}"))
                    c_chk.markdown(
                        f"<div style='margin-top:32px'>{_status_badge(water_data['Feed'][param]['status'])}</div>",
                        unsafe_allow_html=True)

            with w_col2:
                # Product analysis retained at Reliance's request, reduced to pH and conductivity only.
                # PRODUCT_DISPLAY_SPECS controls what is SHOWN; the full Product_* column set is still
                # captured through the Desal Analysis bulk upload and still appears in the Word reports.
                st.markdown("**Product (Desal) Matrix**")
                st.caption("pH and conductivity only, as requested.")
                for param, d in PRODUCT_DISPLAY_SPECS.items():
                    c_in, c_chk = st.columns([2, 2])
                    with c_in:
                        st.number_input(f"{param} ({d['lim'][0]}-{d['lim'][1]})", key=f"t3_{d['var']}",
                                        on_change=sync_var, args=(d['var'], f"t3_{d['var']}"))
                    c_chk.markdown(
                        f"<div style='margin-top:32px'>{_status_badge(water_data['Product'][param]['status'])}</div>",
                        unsafe_allow_html=True)

            with w_col3:
                # Brine has no specified limits on the source sheet, so it is trended against its
                # reference average rather than graded pass/fail - showing a PASS badge here would
                # imply a specification that does not exist.
                st.markdown("**Brine Matrix**")
                st.caption("No specified limits on the source sheet — trended against the reference average.")
                for param, d in BRINE_SPECS.items():
                    c_in, c_ref = st.columns([2, 2])
                    with c_in:
                        st.number_input(f"{param}", key=f"t3_{d['var']}", on_change=sync_var,
                                        args=(d['var'], f"t3_{d['var']}"))
                    _bval = get_v(d['var'])
                    _bavg = 0.0 if sor_pending else d.get('avg', 0.0)   # these averages are MED-4's
                    if _bavg and _bval:
                        _bdev = (_bval - _bavg) / _bavg * 100
                        _bcol = "#D9822B" if abs(_bdev) > 15 else "#5A6B7B"
                        _btxt = f"<span style='color:{_bcol}'>{_bdev:+.1f}% vs ref {_bavg:g}</span>"
                    else:
                        _btxt = ("<span style='color:#9AA5B1'>reference pending</span>" if sor_pending and _bval
                                 else "<span style='color:#9AA5B1'>no reading</span>")
                    c_ref.markdown(f"<div style='margin-top:32px'>{_btxt}</div>", unsafe_allow_html=True)
        else:
            st.info("Water analysis is marked as skipped for this date.")

    # --- TAB 4: CHEMICAL DOSING ---
    with tabs[4]:
        st.subheader("Chemical Treatment Monitoring")
        st.caption(
            "Kem Watreat r 3687 (antiscalant) and Kem Antifoam 1795. Dosing is derived from the daily tank-level "
            "drop uploaded on the Chemical Doses bulk tab; the figures below reflect the selected date's record."
        )

        # Pull this date's chemical record straight from the registry.
        chem_row = {}
        _logs = st.session_state[unit.logs_key]
        if _logs is not None and not _logs.empty and 'Date' in _logs.columns:
            _lref = _logs.copy()
            _lref['Date'] = standardize_dates(_lref['Date']).dt.strftime('%Y-%m-%d')
            _match = _lref[_lref['Date'] == log_date_str]
            if not _match.empty:
                chem_row = _match.iloc[-1].to_dict()

        def _cv(col, fallback=0.0):
            try:
                v = float(chem_row.get(col))
                return v if pd.notna(v) else fallback
            except (TypeError, ValueError):
                return fallback

        as_kghr, as_ppm, as_lph = _cv('AS_KgHr'), _cv('AS_PPM'), _cv('AS_LPH')
        af_kghr, af_ppm, af_lph = _cv('AF_KgHr'), _cv('AF_PPM'), _cv('AF_LPH')
        # AS_PPM / AF_PPM are DERIVED from consumption (kg/hr x 1000 / feed m3/hr), so they are a
        # dose figure - which is why the labels here read "Dosed" rather than "Residual".
        # Confirmed with Reliance that the manually-entered ppm field is also a dose figure, so the
        # fallback below is the same quantity and needs no separate labelling.
        if as_ppm == 0:
            as_ppm = get_v('chem_anti_ppm')
        if af_ppm == 0:
            af_ppm = get_v('chem_foam_ppm')

        st.markdown("##### Dosing Snapshot")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Antiscalant Dose", f"{as_kghr:.2f} kg/hr", f"{as_ppm:.2f} ppm")
        m2.metric("Antiscalant LPH", f"{as_lph:.2f} L/hr")
        m3.metric("Antifoam Dose", f"{af_kghr:.3f} kg/hr", f"{af_ppm:.3f} ppm")
        m4.metric("Antifoam LPH", f"{af_lph:.2f} L/hr")

        if not chem_row or (as_kghr == 0 and af_kghr == 0):
            st.info("No derived dosing record found for this date. Upload the Chemical Doses sheet on the Bulk Uploads tab to populate this.")

        st.divider()
        cc1, cc2 = st.columns(2)
        with cc1:
            st.markdown("### Kem Watreat r 3687 — Antiscalant")
            as_target = _anti_sor  # SOR baseline ppm
            df_as = pd.DataFrame([
                {"Metric": "Dose Rate (kg/hr)", "Value": as_kghr},
                {"Metric": "Dose Rate (LPH)", "Value": as_lph},
                {"Metric": "Dosed (ppm)", "Value": as_ppm},
                {"Metric": "SOR Target (ppm)", "Value": as_target},
                {"Metric": "Deviation vs Target (ppm)", "Value": as_ppm - as_target},
            ])
            st.dataframe(df_as.style.format({"Value": "{:.3f}"}, na_rep="Pending"), use_container_width=True, hide_index=True)
            st.markdown("**Site Stock (kg)**")
            st.dataframe(pd.DataFrame([{
                "Opening": _cv('AS_Stock_Open'), "Received": _cv('AS_Stock_Recd'),
                "Consumed": _cv('AS_Stock_Consumed'), "Closing": _cv('AS_Stock_Close')
            }]).style.format("{:.1f}"), use_container_width=True, hide_index=True)

        with cc2:
            st.markdown("### Kem Antifoam 1795 — Antifoam")
            af_target = np.nan if unit.antifoam_target is None else unit.antifoam_target
            df_af = pd.DataFrame([
                {"Metric": "Dose Rate (kg/hr)", "Value": af_kghr},
                {"Metric": "Dose Rate (LPH)", "Value": af_lph},
                {"Metric": "Dosed (ppm)", "Value": af_ppm},
                {"Metric": "SOR Target (ppm)", "Value": af_target},
                {"Metric": "Deviation vs Target (ppm)", "Value": af_ppm - af_target},
            ])
            st.dataframe(df_af.style.format({"Value": "{:.3f}"}, na_rep="Pending"), use_container_width=True, hide_index=True)
            st.markdown("**Site Stock (kg)**")
            st.dataframe(pd.DataFrame([{
                "Opening": _cv('AF_Stock_Open'), "Received": _cv('AF_Stock_Recd'),
                "Consumed": _cv('AF_Stock_Consumed'), "Closing": _cv('AF_Stock_Close')
            }]).style.format("{:.1f}"), use_container_width=True, hide_index=True)

        st.divider()
        st.markdown("#### Dosing Trend")
        if _logs is not None and not _logs.empty and 'Date' in _logs.columns:
            tdf = _logs.copy()
            tdf['Date'] = standardize_dates(tdf['Date'])
            for c in ['AS_KgHr', 'AF_KgHr', 'AS_PPM', 'AF_PPM']:
                tdf[c] = pd.to_numeric(tdf.get(c), errors='coerce')
            tdf = tdf.dropna(subset=['Date']).sort_values('Date')
            tdf = tdf[(tdf['AS_KgHr'].fillna(0) > 0) | (tdf['AF_KgHr'].fillna(0) > 0)]
            if len(tdf) > 1:
                g1, g2 = st.columns(2)
                for col, metric, title, colr in (
                    (g1, 'AS_KgHr', 'Antiscalant Dose (kg/hr)', '#1f77b4'),
                    (g2, 'AF_KgHr', 'Antifoam Dose (kg/hr)', '#ff7f0e'),
                ):
                    sub = tdf[tdf[metric] > 0]
                    if len(sub) > 1:
                        ch = alt.Chart(sub).mark_line(point=True, color=colr).encode(
                            x=alt.X('Date:T', title=None),
                            y=alt.Y(f'{metric}:Q', scale=alt.Scale(zero=False), title='kg/hr'),
                            tooltip=['Date:T', f'{metric}:Q'])
                        col.markdown(f"**{title}**")
                        col.altair_chart(ch, use_container_width=True)
                    else:
                        col.info(f"Not enough history for {title} yet.")
            else:
                st.info("No dosing history in the registry yet. Upload Chemical Doses data to build a trend.")
        else:
            st.info("No dosing history in the registry yet.")

    # --- TAB 5: MRA EVALUATION ENGINE ---
    with tabs[5]:
        st.subheader("Production Prediction")
        st.markdown("Modify process inputs to execute 'What-If' scenarios. Input limits dynamically unbind to prevent system crashes.")
        controls_col, calc_col = st.columns([1, 2])
        
        with controls_col:
            st.markdown("**Model inputs**")
            st.caption("One control per predictor, generated from MED_MRA_PARAMS so the what-if inputs "
                       "always match what the model was fitted on.")
            # Antiscalant PPM was removed from this panel along with its predictor - it is no longer
            # part of the model, so a control here would imply an influence on the prediction that
            # does not exist. Antiscalant residual is still tracked on the Chemicals tab.
            # "Sea Water Upper" has been replaced by "Sea Water Feed (Upper + Lower)", the total
            # feed to the unit, matching the tag the model is now fitted on.
            _UNITS = {
                "LP_Steam": "TPH", "Steam_Inlet_Temp": "°C", "SW_Feed_Total": "m³/h",
                "Press_1st": "mmHg", "Temp_1st": "°C", "Brine_Temp_1st": "°C",
                "Cond_Flow": "m³/h", "Brine_11th_Temp": "°C", "Feed_1st_Flow": "m³/h",
            }
            _CTRL_LABELS = {"SW_Feed_Total": "Sea Water Feed (Upper + Lower)"}
            for _k, _dbcol, _var, _lbl, _base in MED_MRA_PARAMS:
                _shown = _CTRL_LABELS.get(_k, _lbl.capitalize())
                st.number_input(f"{_shown} ({_UNITS.get(_k, '')})", key=f"t5_{_var}",
                                on_change=sync_var, args=(_var, f"t5_{_var}"))
            if MRA_UNAVAILABLE_PARAMS:
                st.caption(
                    "Not in the model: " + ", ".join(MRA_UNAVAILABLE_PARAMS) +
                    " — these tags are not recorded in the plant data, so there is no history to fit them on."
                )

        with calc_col:
            if mra_data.get('model_missing'):
                st.warning(
                    f"The trained {model_type} model file is not available on this server (it is stored on "
                    "local disk, which resets when the app restarts). The prediction below is using the "
                    "baseline OLS formula instead. Retrain the model on the Model tab to restore it."
                )
            k0, k1, k2, k3 = st.columns(4)
            # Design figure shown alongside actual and predicted so the reading is anchored against
            # nameplate as well as against the model.
            k0.metric("Design", f"{DESIGN_REF['Gross_Prod']:.0f} m³/h",
                      help=f"Nameplate gross production for {unit.name}.")
            k1.metric("Actual Gross SCADA", f"{mra_data['Actual']:.1f} m³/h",
                      f"{mra_data['Actual'] - DESIGN_REF['Gross_Prod']:+.1f} vs design")
            _pred_label = "OLS fallback" if mra_data.get('model_missing') else model_type
            if mra_pending:
                k2.metric("Predicted", "Not calibrated")
            else:
                k2.metric(f"Predicted ({_pred_label})", f"{mra_data['Predicted']:.1f} m³/h",
                          f"{mra_data['Predicted'] - DESIGN_REF['Gross_Prod']:+.1f} vs design")
            
            diff_pct = (mra_data['Residual'] / mra_data['Predicted']) * 100 if mra_data['Predicted'] > 0 else 0
            if mra_pending:
                k3.info(f"No fouling alert: calibrate the {unit.name} model on the Model tab first.")
            elif diff_pct <= -5.0: 
                k3.error(f"Residual Gap: {mra_data['Residual']:.1f} TPH ({diff_pct:.1f}%) - Shutdown/Acid Clean Required")
            elif diff_pct <= -4.0: 
                k3.warning(f"Residual Gap: {mra_data['Residual']:.1f} TPH ({diff_pct:.1f}%) - Optimize Scale Treatment Dosing")
            else: 
                k3.success(f"Residual Gap: {mra_data['Residual']:.1f} TPH ({diff_pct:.1f}%) - Operational Thermal Base Clean")
                
            if model_type != "OLS": 
                st.info("Machine Learning Evaluation Mode Active: Multi-variable parameter expansion is only available under pure linear OLS logic.")
            st.dataframe(mra_data['Variance_DF'].style.format({"Design": "{:.1f}", "Baseline": "{:.1f}", "Live Input": "{:.1f}", "Deviation": "{:+.1f}", "Regression Weight": "{:.3f}", "Impact (TPH)": "{:+.1f}"}, na_rep="-"), use_container_width=True, hide_index=True)

    # --- TAB 6: REPORTING & ANALYTICS ---
    with tabs[6]:
        st.subheader("Reports & Historical Data")
        rep_tabs = st.tabs(["Daily Execution Dashboard", "Master Historical Database", "Long-Term Performance Trends", "Interactive Explorer"])
        
        with rep_tabs[0]:
            m_col1, m_col2, m_col3, m_col4 = st.columns(4)
            m_col1.metric("Target Record Date", log_date.strftime('%d-%m-%Y')) 
            m_col2.metric("Gross Volumetric Production", f"{ops_data['Gross Prod']} m³/h", delta=f"{ops_data['Gross Prod'] - 1000:.0f} from Design" if ops_data['Gross Prod'] < 1000 else None)
            m_col3.metric("System GOR", f"{ops_data['GOR']:.2f}", delta=f"{ops_data['GOR'] - 10.5:.2f} from Target" if ops_data['GOR'] < 10.5 else None)
            
            diff_pct = (mra_data['Residual'] / mra_data['Predicted']) * 100 if mra_data['Predicted'] > 0 else 0
            if mra_pending:
                delta_text, d_color = None, "off"
            elif diff_pct <= -5.0: 
                delta_text, d_color = f"{diff_pct:.1f}% (Scaling Critical)", "inverse"
            elif diff_pct <= -4.0: 
                delta_text, d_color = f"{diff_pct:.1f}% (Deviation Warning)", "inverse"
            else: 
                delta_text, d_color = f"{diff_pct:.1f}% (Clean Baseline)", "normal"
                
            m_col4.metric("Twin MRA Performance Gap", "Not calibrated" if mra_pending else f"{mra_data['Residual']:.1f} TPH", delta=delta_text, delta_color=d_color)
            
            st.divider()
            graph_col1, graph_col2 = st.columns(2)
            with graph_col1:
                if model_type == "OLS":
                    st.markdown("#### Parameter Deviation Impact (m³/h)")
                    impact_chart = alt.Chart(mra_data['Variance_DF']).mark_bar().encode(
                        x=alt.X('Impact (TPH):Q'), 
                        y=alt.Y('Parameter:N', sort='-x', title=''), 
                        color=alt.condition(alt.datum['Impact (TPH)'] > 0, alt.value('#2ca02c'), alt.value('#d62728')), 
                        tooltip=['Parameter', 'Impact (TPH)']
                    ).properties(height=300)
                    st.altair_chart(impact_chart, use_container_width=True)
                else:
                    st.markdown("#### Component Weight Importance (ML Mode)")
                    impact_chart = alt.Chart(mra_data['Variance_DF']).mark_bar(color='#1f77b4').encode(
                        x=alt.X('Regression Weight:Q', title="Importance Weight Matrix %"), 
                        y=alt.Y('Parameter:N', sort='-x', title=''), 
                        tooltip=['Parameter', 'Regression Weight']
                    ).properties(height=300)
                    st.altair_chart(impact_chart, use_container_width=True)

            with graph_col2:
                st.markdown("#### Mass Distribution Profile")
                unaccounted = ops_data['SW Total'] - (ops_data['Desal'] + ops_data['Brine Return'])
                mb_data = pd.DataFrame({'Stream': ['Product Net', 'Brine Blowdown', 'Loss Matrix'], 'Volume': [ops_data['Desal'], ops_data['Brine Return'], unaccounted if unaccounted > 0 else 0]})
                donut = alt.Chart(mb_data).mark_arc(innerRadius=50).encode(
                    theta=alt.Theta("Volume:Q"), 
                    color=alt.Color("Stream:N", scale=alt.Scale(scheme='set2')), 
                    tooltip=['Stream', 'Volume']
                ).properties(height=300)
                st.altair_chart(donut, use_container_width=True)

            st.divider()
            st.text_area("Remarks & Performance Observations", key="in_remarks", on_change=sync_var, args=('remarks', 'in_remarks'), placeholder="Record operational shift anomalies, sensor calibrations, or clean notes here...")
            
            st.markdown("### Record and Commit Log Payload")
            c_pwd, c_save, c_export, c_csv = st.columns([1.5, 1, 1, 1])
            with c_pwd: 
                pwd_append = st.text_input("Security Key Access", type="password", key=unit.key("pwd_append"), label_visibility="collapsed", placeholder="Enter Master Security Password to Commit")
            with c_save:
                if st.button("Save Operational Record", use_container_width=True):
                    if pwd_append == "12345678":
                        db_dict = {
                            "Date": [log_date_str], 
                            "Sea Water Upper": [get_v('sw_upper')], 
                            "Sea Water Lower": [get_v('sw_lower')],
                            "Sea Water Feed": [ops_data['SW Total']], 
                            "Sea Water Pressure": [get_v('sw_press')],
                            "Brine Water Return": [ops_data['Brine Return']], 
                            "Desal production": [ops_data['Desal']], 
                            "LP Steam consumption": [ops_data['Steam']],
                            "LP Steam Pressure": [get_v('stm_press')],
                            "Condensate Return": [get_v('cond_flow')], 
                            "condensate temp": [get_v('cond_temp')],
                            "Condensate Conductivity": [get_v('cond_cond')],
                            "1st Effect Vapour Temp": [get_v('mra_t1')], 
                            "1st effect brine temp": [get_v('mra_bt1')], 
                            "11th Effect Brine Temp": [get_v('brine_11')],
                            "Feed Temp to Cold Group": [get_v('feed_cold')],
                            "Intermediate Effects Avg Brine Temp": [get_v('mid_effects_temp')],
                            "Delta T": [ops_data['dt_1st']], 
                            "1st effect vapour pressure": [get_v('mra_press')], 
                            "Brine Discharge Temp": [get_v('brine_out_t')], 
                            "Brine Discharge Pressure": [get_v('brine_press')],
                            "Sea Water cond I/L temp": [get_v('sw_in_t')], 
                            "Sea Water Condenser O/L Temp": [get_v('sw_out_t')], 
                            "CW supply": [get_v('cw_supply')], 
                            "CW Return": [get_v('cw_return')], 
                            "CW Flow": [get_v('cw_flow')],
                            "Gross production": [ops_data['Gross Prod']],
                            "GOR": [round(ops_data['GOR'], 2)], 
                            "1st Effect HTC": [round(ops_data['htc_1st'], 2)], 
                            "Residual": [round(mra_data['Residual'], 1)], 
                            "Antiscalant (kg)": [chem_data['anti_cons']], 
                            "Antifoam (kg)": [chem_data['foam_cons']], 
                            "Anti_PPM": [get_v('chem_anti_ppm')], 
                            "Foam_PPM": [get_v('chem_foam_ppm')], 
                            "Area_1st": [get_v('area_1st')],
                            "Remarks": [np.nan if _is_blank_remark(get_v('remarks')) else get_v('remarks')]
                        }
                        for cat in ['Feed', 'Product']:
                            for param, details in WATER_SPECS[cat].items(): 
                                db_dict[details['db_col']] = [get_v(details['var'])]
                        for param, details in BRINE_SPECS.items():
                            db_dict[details['db_col']] = [get_v(details['var'])]

                        # Persist the HTC sheets' own inputs + derived values so a manually-entered day
                        # appears on the HTC trends exactly like a bulk-uploaded one.
                        db_dict.update({
                            "Steam Inlet Temp": [get_v('steam_in_t')],
                            "HTC1_Feed_Flow": [get_v('htc1_feed_flow')],
                            "HTC1_Steam_TPH": [get_v('steam')],
                            "HTC1_Feed_Temp_Eff4to7": [get_v('mid_effects_temp')],
                            "HTC1_Brine_Temp": [get_v('mra_bt1')],
                            "HTC1_Vapor_Temp": [get_v('mra_t1')],
                            "HTC1_Cond_Temp": [get_v('cond_temp')],
                            "HTC1_dT1": [round(ops_data['dt_1st'], 3)],
                            "HTC1_dT2": [round(ops_data['dt2_1st'], 3)],
                            "HTC1_LMTD": [round(ops_data['lmtd_1st'], 3)],
                            "HTC1_Rf": [round(ops_data['rf_1st'], 8)],
                        })
                        
                        new_log = pd.DataFrame(db_dict)
                        # Merge into the existing row for this date rather than replacing it. The old
                        # concat + drop_duplicates(keep='last') did a whole-row replace, which wiped every
                        # column this form doesn't cover (bulk-uploaded HTC inputs, chemical tank/stock
                        # data, Recovery/Conversion, hot/brine residuals) for the date being saved.
                        st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], new_log)
                        
                        save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                        st.success("Operational record successfully integrated into file engine!")
                        time.sleep(1.0)
                        st.rerun()  
                    elif pwd_append != "": 
                        st.error("Master verification credential failed.")
            with c_export:
                # Generate only on demand. st.download_button needs its data upfront, so calling the
                # report generator inline rebuilt the entire Word document on EVERY script rerun -
                # i.e. on every keystroke while this tab was open. That was the single heaviest
                # per-interaction cost in the app and a direct contributor to CPU throttling.
                if st.button("Generate Word Report (.docx)", use_container_width=True, key=unit.key("gen_daily_docx")):
                    with st.spinner("Building report..."):
                        st.session_state[unit.key('daily_docx')] = generate_comprehensive_report(
                            log_date, ops_data, sor_export_dfs, water_data, chem_data,
                            mra_data, get_v('skip_wq'), get_v('remarks'),
                            history=st.session_state[unit.logs_key], unit=unit)
                        st.session_state[unit.key('daily_docx_date')] = log_date_str
                if st.session_state.get(unit.key('daily_docx')) and st.session_state.get(unit.key('daily_docx_date')) == log_date_str:
                    st.download_button("Download Word Report", data=st.session_state[unit.key('daily_docx')],
                                       file_name=f"{unit.file_prefix}_ExecutiveReport_{log_date_str}.docx",
                                       mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                       use_container_width=True)
                st.caption(f"Report engine {REPORT_VERSION}")
            
            with c_csv:
                csv_file = generate_daily_csv(log_date, ops_data, water_data, chem_data, mra_data, st.session_state.vars)
                st.download_button("Export Tabular Values (.csv)", data=csv_file, file_name=f"{unit.file_prefix}_DataRecord_{log_date_str}.csv", mime="text/csv", use_container_width=True)

        with rep_tabs[1]:
            st.markdown("#### Master System Registry Database")
            display_cols = [c for c in EXACT_DB_COLUMNS if c in st.session_state[unit.logs_key].columns]
            edited_db = st.data_editor(st.session_state[unit.logs_key][display_cols] if not st.session_state[unit.logs_key].empty else st.session_state[unit.logs_key], num_rows="dynamic", use_container_width=True,
                                       key=(unit.key(f"registry_editor_{pd.util.hash_pandas_object(st.session_state[unit.logs_key].astype(str)).sum()}")
                                            # Tied to the data: typed edits are held by row number, so they must not
                                            # carry over once a save has added or moved rows.
                                            if unit.ns else None))
            c_sync_pwd, c_sync, c_dl = st.columns([2, 1, 1])
            with c_sync_pwd: 
                pwd_sync = st.text_input("Database Write-Access Password", type="password", key=unit.key("pwd_sync"), label_visibility="collapsed", placeholder="Enter Database Master Password to Save Modifications")
            with c_sync:
                if st.button("Synchronize Registry", use_container_width=True):
                    if pwd_sync == "12345678":
                        # MASTER DATE FIX: Standardize manually edited database
                        edited_db['Date'] = standardize_dates(edited_db['Date']).dt.strftime('%Y-%m-%d')
                        st.session_state[unit.logs_key] = edited_db.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').reset_index(drop=True)
                        
                        save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                        st.success("Master registry records updated successfully!")
                    else: 
                        st.error("System modification credentials failed.")
            with c_dl:
                st.download_button("Download Database Offline Backup", data=st.session_state[unit.logs_key].to_csv(index=False).encode('utf-8'), file_name=f"{unit.file_prefix}_MasterRegistry_Backup.csv", mime='text/csv', use_container_width=True)

            st.divider()
            st.markdown("#### Aggregated Monthly Performance Generator")
            if not st.session_state[unit.logs_key].empty:
                df_logs = st.session_state[unit.logs_key].copy()
                
                df_logs['Date'] = standardize_dates(df_logs['Date'])
                df_logs = df_logs.dropna(subset=['Date'])
                
                month_data = df_logs[(df_logs['Date'].dt.month == log_date.month) & (df_logs['Date'].dt.year == log_date.year)].copy()
                if not month_data.empty:
                    if st.button("Compile and Generate Monthly Summary (.docx)", use_container_width=True):
                        monthly_doc = generate_monthly_report(month_data, log_date.strftime('%B'), str(log_date.year), unit)
                        st.download_button("Download Monthly Briefing Document", data=monthly_doc, file_name=f"{unit.file_prefix}_MonthlySummary_{log_date.strftime('%b_%Y')}.docx", mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

        with rep_tabs[2]:
            if not st.session_state[unit.logs_key].empty:
                df_logs = st.session_state[unit.logs_key].copy()
                
                df_logs['Date'] = standardize_dates(df_logs['Date'])
                df_logs = df_logs.dropna(subset=['Date'])
                
                if not df_logs.empty:
                    df_logs['Total SW Feed (m3/h)'] = pd.to_numeric(df_logs.get('Sea Water Feed', 0), errors='coerce')
                    df_logs['Recovery (%)'] = np.where(df_logs['Total SW Feed (m3/h)'] > 0, (pd.to_numeric(df_logs.get('Gross production', 0), errors='coerce') / df_logs['Total SW Feed (m3/h)']) * 100, 0)
                    
                    df_logs['Actual Production'] = pd.to_numeric(df_logs.get('Gross production', 0), errors='coerce')
                    df_logs['Residual_Val'] = pd.to_numeric(df_logs.get('Residual', 0), errors='coerce')
                    if unit.require_calibration:
                        # A blank residual is stored as 0, which would plot as a perfect prediction.
                        df_logs['Residual_Val'] = df_logs['Residual_Val'].replace(0, np.nan)
                    df_logs['Predicted Production'] = df_logs['Actual Production'] - df_logs['Residual_Val']
                    df_logs['HTC1_Val'] = pd.to_numeric(df_logs.get('1st Effect HTC', 0), errors='coerce')
                    df_logs['GOR_Val'] = pd.to_numeric(df_logs.get('GOR', 0), errors='coerce')
                    
                    min_date = df_logs['Date'].min().date() 
                    max_date = df_logs['Date'].max().date()
                    
                    st.markdown("##### Performance Evaluation Horizon Filter")
                    d_col1, d_col2 = st.columns(2)
                    with d_col1: 
                        start_date = st.date_input("Start Threshold Date", min_date, key=unit.key("start_d1"))
                    with d_col2: 
                        end_date = st.date_input("End Threshold Date", max_date, key=unit.key("end_d1"))
                    
                    mask = (df_logs['Date'].dt.date >= start_date) & (df_logs['Date'].dt.date <= end_date)
                    df_filtered = df_logs.loc[mask]
                    
                    q_col1, q_col2 = st.columns(2)
                    with q_col1:
                        st.markdown("#### Performance Recovery Rate Deviation Trend")
                        if len(df_filtered) > 1:
                            rec_chart = alt.Chart(df_filtered).mark_circle().encode(x=alt.X('Date:T', title="Evaluation Timeline"), y=alt.Y('Recovery (%):Q', scale=alt.Scale(zero=False)))
                            st.altair_chart(rec_chart + rec_chart.transform_regression('Date', 'Recovery (%)').mark_line(color='red'), use_container_width=True)
                    with q_col2:
                        st.markdown("#### 1st Effect Coefficient Degradation Rate (HTC)")
                        if len(df_filtered) > 1:
                            htc_chart = alt.Chart(df_filtered).mark_line(point=True, color='orange').encode(x=alt.X('Date:T', title="Evaluation Timeline"), y=alt.Y('HTC1_Val:Q', scale=alt.Scale(zero=False), title="1st Effect HTC (W/m²K)"))
                            st.altair_chart(htc_chart + htc_chart.transform_regression('Date', 'HTC1_Val').mark_line(color='black'), use_container_width=True)

                    st.divider()
                    
                    q_col3, q_col4 = st.columns(2)
                    with q_col3:
                        st.markdown("#### Actual Mass Output vs Normalized Twin Output")
                        if len(df_filtered) > 1:
                            fold_df = df_filtered[['Date', 'Actual Production', 'Predicted Production']].melt('Date', var_name='Metric', value_name='Mass Flow Volume (m³/h)')
                            prod_chart = alt.Chart(fold_df).mark_line(point=True).encode(
                                x=alt.X('Date:T', title="Evaluation Timeline"), y=alt.Y('Mass Flow Volume (m³/h):Q', scale=alt.Scale(zero=False)),
                                color=alt.Color('Metric:N', scale=alt.Scale(domain=['Actual Production', 'Predicted Production'], range=['#1f77b4', '#ff7f0e'])),
                                strokeDash=alt.condition(alt.datum.Metric == 'Predicted Production', alt.value([5, 5]), alt.value([0])),
                                tooltip=['Date:T', 'Metric', 'Mass Flow Volume (m³/h)']
                            )
                            st.altair_chart(prod_chart, use_container_width=True)
                    with q_col4:
                        st.markdown("#### Specific Unit Thermal Efficiency GOR Performance")
                        if len(df_filtered) > 1:
                            gor_chart = alt.Chart(df_filtered).mark_line(point=True, color='green').encode(
                                x=alt.X('Date:T', title="Evaluation Timeline"), y=alt.Y('GOR_Val:Q', scale=alt.Scale(zero=False), title="Gain Output Ratio"),
                                tooltip=['Date:T', 'GOR_Val']
                            )
                            st.altair_chart(gor_chart + gor_chart.transform_regression('Date', 'GOR_Val').mark_line(color='red', strokeDash=[5, 5]), use_container_width=True)

                    st.divider()

                    # ---- FULL CYCLE (cleaning to cleaning) REPORT ----------------------------
                    # A cycle runs from one CIP to the next. This reports on the whole cycle
                    # regardless of the date filter above, because the point of a cycle report is to
                    # cover the entire run, not whatever window happens to be on screen.
                    st.divider()
                    st.markdown("#### Full Cycle Report (cleaning to cleaning)")

                    _clean_dates = get_cleaning_dates(st.session_state[unit.coef_key])
                    _all_dates = df_logs['Date'].dropna().dt.date.tolist()

                    with st.expander("Manage cleaning dates", expanded=not _clean_dates):
                        st.caption(
                            "A full cycle is defined by the cleaning dates recorded here. Add each CIP as it "
                            "happens; the cycle then runs from that date to the day before the next cleaning."
                        )
                        _cc1, _cc2 = st.columns([2, 1])
                        with _cc1:
                            _new_clean = st.date_input("Cleaning date to add", value=datetime.date.today(),
                                                       format="DD/MM/YYYY", key=unit.key("cip_add_date"))
                        with _cc2:
                            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
                            if st.button("Add cleaning date", use_container_width=True, key=unit.key("cip_add_btn")):
                                _upd = dict(st.session_state[unit.coef_key])
                                _existing = get_cleaning_dates(_upd)
                                if _new_clean in _existing:
                                    st.warning("That cleaning date is already recorded.")
                                else:
                                    _existing.append(_new_clean)
                                    _upd[CLEANING_KEY] = [d.isoformat() for d in sorted(set(_existing))]
                                    st.session_state[unit.coef_key] = _upd
                                    if save_config(db_conn, _upd, LOCAL_CONFIG_FILE):
                                        st.success(f"Cleaning on {_new_clean:%d %b %Y} recorded.")
                                    else:
                                        st.warning("Recorded locally, but the cloud sheet was unreachable.")
                                    time.sleep(1.0)
                                    st.rerun()
                        if _clean_dates:
                            st.caption("Recorded: " + ", ".join(d.strftime('%d %b %Y') for d in _clean_dates))
                            _rm = st.selectbox("Remove a date", ["—"] + [d.isoformat() for d in _clean_dates],
                                               key=unit.key("cip_rm_sel"))
                            if _rm != "—" and st.button("Remove", key=unit.key("cip_rm_btn")):
                                _upd = dict(st.session_state[unit.coef_key])
                                _upd[CLEANING_KEY] = [d.isoformat() for d in _clean_dates
                                                      if d.isoformat() != _rm]
                                st.session_state[unit.coef_key] = _upd
                                if not save_config(db_conn, _upd, LOCAL_CONFIG_FILE):
                                    st.warning("Removed locally, but the cloud sheet was unreachable.")
                                    time.sleep(1.5)
                                st.rerun()

                    if not _clean_dates:
                        st.info(
                            "No cleaning dates recorded yet, so a full cycle cannot be defined. Add the most "
                            "recent CIP date above to enable this report."
                        )
                    else:
                        _cycle_start = st.selectbox(
                            "Cycle starting from cleaning on",
                            options=list(reversed(_clean_dates)),
                            format_func=lambda d: d.strftime('%d %b %Y'),
                            key=unit.key("cip_cycle_sel")
                        )
                        _cs, _ce = resolve_cycle_window(_clean_dates, _cycle_start, _all_dates)
                        _is_current = _cycle_start == _clean_dates[-1]

                        _cyc = df_logs[
                            (df_logs['Date'].dt.date >= _cs) & (df_logs['Date'].dt.date <= _ce)
                        ].copy()
                        _cyc_run = int((pd.to_numeric(_cyc.get('Gross production', 0), errors='coerce').fillna(0) > 0).sum())

                        _m1, _m2, _m3 = st.columns(3)
                        _m1.metric("Cycle length", f"{(_ce - _cs).days + 1} days")
                        _m2.metric("Operating days", _cyc_run)
                        _m3.metric("Status", "In progress" if _is_current else "Completed")
                        st.caption(
                            f"Cycle window: **{_cs:%d %b %Y} to {_ce:%d %b %Y}**"
                            + ("  ·  still running, so this covers the cycle so far." if _is_current
                               else "  ·  ended the day before the following cleaning.")
                        )

                        if _cyc_run == 0:
                            st.warning("No production was recorded inside this cycle, so there is nothing to report on.")
                        else:
                            _clabel = f"cleaning cycle {_cs:%d %b %Y} to {_ce:%d %b %Y}"
                            try:
                                _cyc_doc = generate_period_report(_cyc, _clabel, period_kind="Full Cycle", unit=unit)
                                st.download_button(
                                    "Download Full Cycle Report (.docx)",
                                    data=_cyc_doc,
                                    file_name=f"{unit.file_prefix}_FullCycle_{_cs:%Y%m%d}_{_ce:%Y%m%d}.docx",
                                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                    use_container_width=True, type="primary", key=unit.key("cip_cycle_dl")
                                )
                            except Exception as _e:
                                st.error(f"Full cycle report could not be generated: {_e}")

                    # ---- Report for the selected horizon -------------------------------------
                    # Uses the SAME start/end filter driving the charts above, so the document
                    # always covers exactly what is on screen. Generated straight into a download
                    # button (no intermediate "compile" click) so it is one action, not two.
                    st.divider()
                    st.markdown("#### Performance Report for the Selected Period")

                    if df_filtered.empty:
                        st.info("No records fall inside the selected dates, so there is nothing to report on yet.")
                    else:
                        _n_run = int((pd.to_numeric(df_filtered.get('Gross production', 0), errors='coerce').fillna(0) > 0).sum())
                        _span_days = (end_date - start_date).days + 1

                        # If the selection happens to be exactly one whole calendar month, label it as a
                        # monthly report so it reads naturally; otherwise use the explicit date span.
                        _is_full_month = (
                            start_date.day == 1
                            and end_date.month == start_date.month
                            and end_date.year == start_date.year
                            and (end_date + datetime.timedelta(days=1)).month != end_date.month
                        )
                        if _is_full_month:
                            _label = start_date.strftime('%B %Y')
                            _kind = "Monthly"
                            _fname = f"{unit.file_prefix}_MonthlyReport_{start_date.strftime('%b_%Y')}.docx"
                        else:
                            _label = f"{start_date.strftime('%d %B %Y')} to {end_date.strftime('%d %B %Y')}"
                            _kind = "Period"
                            _fname = f"{unit.file_prefix}_PeriodReport_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}.docx"

                        rc1, rc2, rc3 = st.columns(3)
                        rc1.metric("Days in selection", _span_days)
                        rc2.metric("Records in range", len(df_filtered))
                        rc3.metric("Operating days", _n_run)

                        st.caption(f"Report period: **{_label}**")

                        if _n_run == 0:
                            st.warning(
                                "None of the records in this range show production above zero, so the report "
                                "would have no operating days to average. Widen the dates or check that "
                                "production data was logged for this period."
                            )
                        else:
                            if _n_run < 6:
                                st.info(
                                    f"Only {_n_run} operating days in range. The report will still generate, but "
                                    "the opening-versus-closing fouling trend needs at least 6 days and will be "
                                    "left out."
                                )
                            try:
                                _period_doc = generate_period_report(df_filtered, _label, period_kind=_kind, unit=unit)
                                st.download_button(
                                    "Download Performance Report (.docx)",
                                    data=_period_doc,
                                    file_name=_fname,
                                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                    use_container_width=True,
                                    type="primary",
                                    key=unit.key("lt_period_report_dl")
                                )
                            except Exception as _e:
                                st.error(f"Report could not be generated: {_e}")
                else:
                    st.info("No valid dates found in registry to draw charts.")

        with rep_tabs[3]:
            st.markdown("#### Multivariable Cross-Correlation Explorer")
            if not st.session_state[unit.logs_key].empty:
                exp_df = st.session_state[unit.logs_key].copy()
                
                exp_df['Date'] = standardize_dates(exp_df['Date'])
                exp_df = exp_df.dropna(subset=['Date'])
                
                if not exp_df.empty:
                    min_date2 = exp_df['Date'].min().date() 
                    max_date2 = exp_df['Date'].max().date()
                    
                    d_col1, d_col2 = st.columns(2)
                    with d_col1: 
                        start_date2 = st.date_input("Start Horizon Date", min_date2, key=unit.key("start_d2"))
                    with d_col2: 
                        end_date2 = st.date_input("End Horizon Date", max_date2, key=unit.key("end_d2"))
                    
                    mask2 = (exp_df['Date'].dt.date >= start_date2) & (exp_df['Date'].dt.date <= end_date2)
                    exp_df = exp_df.loc[mask2]
                    
                    num_cols = [col for col in exp_df.columns if col not in ['Date']]
                    x_c, y_c, t_c = st.columns(3)
                    with x_c: 
                        exp_x = st.selectbox("Select Independent Domain X-Axis", ['Date'] + num_cols, index=0)
                    with y_c: 
                        exp_y = st.selectbox("Select Dependent Variable Y-Axis", num_cols, index=0)
                    with t_c: 
                        exp_type = st.selectbox("Select Functional Chart Variant", ["Line Chart", "Scatter Plot", "Bar Chart"])
                    
                    if exp_type == "Line Chart": 
                        chart = alt.Chart(exp_df).mark_line(point=True).encode(x=alt.X(f"{exp_x}{':T' if exp_x == 'Date' else ':Q'}"), y=alt.Y(f"{exp_y}:Q", scale=alt.Scale(zero=False)), tooltip=[exp_x, exp_y])
                    elif exp_type == "Scatter Plot": 
                        chart = alt.Chart(exp_df).mark_circle(size=80).encode(x=alt.X(f"{exp_x}{':T' if exp_x == 'Date' else ':Q'}"), y=alt.Y(f"{exp_y}:Q", scale=alt.Scale(zero=False)), tooltip=[exp_x, exp_y])
                    else: 
                        chart = alt.Chart(exp_df).mark_bar().encode(x=alt.X(f"{exp_x}{':T' if exp_x == 'Date' else ':N'}"), y=alt.Y(f"{exp_y}:Q"), tooltip=[exp_x, exp_y])
                    st.altair_chart(chart.interactive(), use_container_width=True)
                else:
                    st.info("No active historical registry values detected to perform correlation modeling.")

    # --- TAB 7: AI MODEL SELECTOR ---
    with tabs[7]:
        st.subheader("Prediction Model Setup")
        if not SKLEARN_INSTALLED:
            st.error("Mathematical package 'scikit-learn' is missing from file dependencies.")
        else:
            from sklearn.linear_model import LinearRegression
            from sklearn.ensemble import RandomForestRegressor
            from sklearn.metrics import r2_score
            
            st.warning("Ephemeral Server Parameter Caution: Since this tracking node runs on temporary testing cloud containers, manual machine-learning logic selection targets revert back to historical OLS baseline models after inactive shutdown flags are generated. Selection options remain permanently hardlocked upon local internal node integration.")
            st.markdown("### Manage Baseline Evaluation Multipliers")
            st.markdown(f"**Current Evaluator Logic Subroutine:** `{model_type}`")
            c_reset, _ = st.columns([1, 1])
            with c_reset:
                if st.button("Reset to Default Coefficients", use_container_width=True):
                    st.session_state[unit.coef_key] = MED_MRA_COEF_DEFAULT.copy()
                    _ok = save_config(db_conn, st.session_state[unit.coef_key], LOCAL_CONFIG_FILE)
                    if _ok:
                        st.success("Coefficients reset and saved to the cloud sheet.")
                    else:
                        st.warning("Coefficients reset, but the cloud sheet was unreachable - saved locally only.")
                    time.sleep(1.5)
                    st.rerun()

            st.divider()
            st.markdown("### Prediction Model Builder")
            st.markdown(
                "Calibrate the prediction model against a period of known-good operation. Anchoring to a "
                "cleaning date means the baseline represents this plant when clean, so later deviations "
                "measure real fouling rather than drift from a generic design assumption."
            )

            # Both the required columns and the predictor count come from MED_MRA_PARAMS, so the
            # template, the validation and the fit can never disagree about what the model expects.
            req_cols = ["Date", "Gross production"] + MRA_DB_COLUMNS
            N_PREDICTORS = N_MRA_PREDICTORS

            if not bool(st.session_state[unit.coef_key].get("calibrated", 0)):
                st.warning(
                    f"**The {unit.name} model has not been calibrated yet.** Predictions and fouling alerts stay off "
                    f"until you calibrate below against {unit.name}'s own post-cleaning data."
                    if unit.require_calibration else
                    f"**This model has not been calibrated yet.** It is running on a provisional "
                    f"coefficient set: the six inputs carried over from the previous model keep their "
                    f"old values, and the four new inputs ({', '.join(MRA_LABELS[4:5] + MRA_LABELS[7:])}) "
                    f"currently contribute nothing at all. Predictions are indicative only until you "
                    f"calibrate below against real plant data."
                )

            calib_src = st.radio(
                "Calibration data source",
                ["Historical data after a cleaning", "Upload a CSV"],
                horizontal=True, key=unit.key("calib_source")
            )

            uploaded_file = None

            if calib_src == "Historical data after a cleaning":
                cc1, cc2 = st.columns([2, 1])
                with cc1:
                    clean_date = st.date_input(
                        "Last cleaning date", value=datetime.date.today() - datetime.timedelta(days=90),
                        format="DD/MM/YYYY", key=unit.key("calib_clean_date"),
                        help="Calibration uses operating data starting the day after this cleaning."
                    )
                with cc2:
                    window_days = st.selectbox(
                        "Window", [30, 60, 90, 120, 180, 365], index=3, key=unit.key("calib_window"),
                        help="Days of post-cleaning data to calibrate on. The model now fits "
                             f"{N_MRA_PREDICTORS} inputs, so roughly {N_MRA_PREDICTORS * 10} usable "
                             "rows are needed for a stable fit - noticeably more than the previous "
                             "7-input model required."
                    )

                hist = st.session_state[unit.logs_key]
                if hist is None or hist.empty or 'Date' not in hist.columns:
                    st.info("No historical data in the registry yet.")
                else:
                    h = hist.copy()
                    h['_d'] = standardize_dates(h['Date'])
                    start = pd.Timestamp(clean_date)
                    end = start + pd.Timedelta(days=int(window_days))
                    h = h.dropna(subset=['_d'])
                    h = h[(h['_d'] > start) & (h['_d'] <= end)]

                    missing_cols = [c for c in req_cols if c != "Date" and c not in h.columns]
                    if missing_cols:
                        st.error(f"The registry is missing required columns: {', '.join(missing_cols)}")
                    else:
                        sel = h[['_d'] + [c for c in req_cols if c != "Date"]].copy()
                        sel.rename(columns={'_d': 'Date'}, inplace=True)
                        for c in req_cols:
                            if c != "Date":
                                sel[c] = pd.to_numeric(sel[c], errors='coerce')
                        # A logged-but-empty row is stored as 0; those are not real operating points
                        # and would drag the regression toward the origin, so drop them.
                        sel = sel.dropna(subset=[c for c in req_cols if c != "Date"])
                        sel = sel[(sel['Gross production'] > 0) & (sel['LP Steam consumption'] > 0)]

                        n_rows = len(sel)
                        ratio = n_rows / N_PREDICTORS if N_PREDICTORS else 0
                        m1, m2, m3 = st.columns(3)
                        m1.metric("Usable rows", n_rows)
                        m2.metric("Parameters fitted", N_PREDICTORS)
                        m3.metric("Rows per parameter", f"{ratio:.1f}")

                        if n_rows == 0:
                            st.warning("No usable rows in that window. Check the cleaning date, or upload data for this period first.")
                        elif ratio < 5:
                            st.error(
                                f"Only {ratio:.1f} rows per parameter. This is far too few - the model would "
                                "memorise noise instead of learning plant behaviour, and later predictions would "
                                "drift unpredictably. Use a longer window or a period with more complete logging."
                            )
                        elif ratio < 10:
                            st.warning(
                                f"{ratio:.1f} rows per parameter is on the low side (10+ is comfortable). The fit "
                                "may look better than it really is. Prefer a longer window if the plant stayed "
                                "clean, and treat a very high R² here with suspicion."
                            )
                        else:
                            st.success(f"{n_rows} usable rows covering {window_days} days after cleaning.")

                        if n_rows > 0:
                            sel['Date'] = sel['Date'].dt.strftime('%Y-%m-%d')
                            with st.expander("Preview calibration data"):
                                st.dataframe(sel, use_container_width=True, hide_index=True)
                            # Hand the selected slice to the existing training pipeline as an in-memory CSV,
                            # so the upload path and this path share identical validation and fitting code.
                            uploaded_file = io.StringIO(sel.to_csv(index=False))
            else:
                template_df = pd.DataFrame(columns=req_cols)
                st.download_button(label="Download Training Template", data=template_df.to_csv(index=False).encode('utf-8'), file_name=f'{unit.file_prefix}_ML_CalibrationTemplate.csv', mime='text/csv')
                st.divider()
                uploaded_file = st.file_uploader("Upload Training Data", type=["csv"], key=unit.key("mra_trainer"))
            
            if uploaded_file is not None:
                try:
                    df_train = pd.read_csv(uploaded_file)
                    if not all(col in df_train.columns for col in req_cols): 
                        st.error("The data is missing one or more required columns.")
                    else:
                        for col in req_cols:
                            if col != "Date":
                                if df_train[col].dtype == object: 
                                    df_train[col] = pd.to_numeric(df_train[col].astype(str).str.replace(',', '', regex=False), errors='coerce')
                        
                        df_train = df_train.dropna(subset=[c for c in req_cols if c != "Date"])
                        st.caption(f"Fitting models on {len(df_train)} rows.")
                        
                        if len(df_train) > 0:
                            X = df_train[MRA_DB_COLUMNS].copy()
                            X.columns = MRA_COEF_KEYS   # fit under the coefficient keys the live path uses
                            Y = df_train["Gross production"]
                            
                            model_ols = LinearRegression(fit_intercept=True).fit(X, Y)
                            r2_ols = r2_score(Y, model_ols.predict(X))

                            # Ridge is fitted on standardised inputs, then the coefficients are
                            # converted back to raw units so they drop straight into the same live
                            # prediction path as OLS. Ridge exists here specifically because several
                            # of these predictors are near-duplicates of each other physically; the
                            # penalty shares weight between correlated inputs instead of letting OLS
                            # assign them huge offsetting coefficients.
                            model_ridge = None
                            r2_ridge = np.nan
                            ridge_block = None
                            try:
                                from sklearn.linear_model import RidgeCV
                                _mu, _sd = X.mean(), X.std(ddof=0).replace(0, 1.0)
                                Xs = (X - _mu) / _sd
                                model_ridge = RidgeCV(alphas=np.logspace(-3, 3, 25)).fit(Xs, Y)
                                r2_ridge = r2_score(Y, model_ridge.predict(Xs))
                                _raw = model_ridge.coef_ / _sd.values
                                ridge_block = {"Intercept": float(model_ridge.intercept_ - np.sum(_raw * _mu.values))}
                                for _i, _k in enumerate(MRA_COEF_KEYS):
                                    ridge_block[_k] = float(_raw[_i])
                            except Exception:
                                model_ridge = None

                            model_rf = RandomForestRegressor(n_estimators=100, random_state=42).fit(X, Y)
                            r2_rf = r2_score(Y, model_rf.predict(X))
                            
                            if XGB_INSTALLED:
                                import xgboost as xgb
                                model_xgb = xgb.XGBRegressor(n_estimators=100, random_state=42).fit(X, Y)
                                r2_xgb = r2_score(Y, model_xgb.predict(X))
                            
                            st.markdown("### Algorithm Accuracy Evaluation Matrix")
                            m1, m2, m3, m4 = st.columns(4)
                            m1.metric("1. Linear OLS Fit (R² Coefficient)", f"{r2_ols * 100:.2f}%")
                            m2.metric("2. Ridge (Penalised Linear) R²", f"{r2_ridge * 100:.2f}%" if pd.notna(r2_ridge) else "n/a")
                            m3.metric("3. Random Forest Tree Logic (R²)", f"{r2_rf * 100:.2f}%")
                            if XGB_INSTALLED:
                                m4.metric("4. Extreme Gradient Boost XGB (R²)", f"{r2_xgb * 100:.2f}%")
                            else:
                                m4.warning("Advanced Gradient boosting library dependency not activated.")

                            st.caption(
                                "These R² figures are measured on the same rows the models were trained on, so "
                                "they show fit, not predictive accuracy. Random Forest and XGBoost will almost "
                                "always look near-perfect here; that is memorisation, not skill."
                            )

                            # ---- Collinearity diagnostic ------------------------------------------
                            # Several of these predictors measure nearly the same physical thing:
                            # 1st effect pressure and vapour temperature are a saturation pair, steam
                            # flow and condensate flow are the same stream in and out, and the brine
                            # temperatures track each other closely. OLS can still report a high R²
                            # while assigning individual coefficients that are unstable and can flip
                            # sign - which would make the daily "Parameter Deviation Impact" chart
                            # actively misleading. VIF exposes that before the model is committed.
                            st.markdown("#### Predictor Independence Check (VIF)")
                            try:
                                _c = np.corrcoef(X.values, rowvar=False)
                                _vifs = np.diag(np.linalg.pinv(_c))
                                vif_df = pd.DataFrame({"Parameter": MRA_LABELS, "VIF": np.round(_vifs, 1)})
                                vif_df["Assessment"] = np.where(
                                    vif_df["VIF"] >= 10, "Severe - coefficient unreliable",
                                    np.where(vif_df["VIF"] >= 5, "Moderate - interpret with care", "Acceptable")
                                )
                                vif_df = vif_df.sort_values("VIF", ascending=False)
                                st.dataframe(vif_df, use_container_width=True, hide_index=True)

                                _n_severe = int((vif_df["VIF"] >= 10).sum())
                                if _n_severe:
                                    st.warning(
                                        f"{_n_severe} of {N_MRA_PREDICTORS} predictors show severe collinearity "
                                        "(VIF ≥ 10). The overall prediction stays usable, but the individual "
                                        "coefficients for those inputs are not trustworthy on their own and the "
                                        "per-parameter impact breakdown should not be read as cause and effect. "
                                        "Ridge is the safer choice here than plain OLS."
                                    )
                                else:
                                    st.success("No severe collinearity detected. OLS coefficients can be read individually.")
                            except Exception as _ve:
                                st.info(f"Collinearity check unavailable for this dataset ({_ve}).")
                            
                            st.markdown("#### Dynamic Feature Sensitivity Weights / Scaling Coefficients")
                            comp_dict = {
                                "Parameter": MRA_LABELS,
                                "OLS (Coefficients)": np.round(model_ols.coef_, 4),
                                "Random Forest (Importance %)": np.round(model_rf.feature_importances_ * 100, 2)
                            }
                            if ridge_block is not None:
                                comp_dict["Ridge (Coefficients)"] = np.round([ridge_block[k] for k in MRA_COEF_KEYS], 4)
                            if XGB_INSTALLED: 
                                comp_dict["XGBoost (Importance %)"] = np.round(model_xgb.feature_importances_ * 100, 2)
                            
                            st.dataframe(pd.DataFrame(comp_dict).style.format(precision=4), use_container_width=True, hide_index=True)
                            
                            st.markdown("### Commit & Lock Mathematical Subroutine Target")
                            opts = ["OLS (Linear)"]
                            if ridge_block is not None:
                                opts.append("Ridge (Penalised Linear)")
                            opts.append("Random Forest")
                            if XGB_INSTALLED:
                                opts.append("XGBoost")

                            selected_model = st.radio("Configure Active Live Prediction Logic Block:", opts)

                            if st.button("Confirm & Activate Model", type="primary", use_container_width=True):
                                # The OLS fit is always available here, so persist it EVERY time regardless
                                # of which model is selected. That guarantees a real calibrated fallback
                                # exists if an AI model is ever unavailable - previously selecting an AI
                                # model wiped the OLS coefficients and left only the factory baseline.
                                ols_block = {"Intercept": float(model_ols.intercept_)}
                                for _i, _k in enumerate(MRA_COEF_KEYS):
                                    ols_block[_k] = float(model_ols.coef_[_i])

                                # Store the calibration-period mean of every predictor. The deviation
                                # column on the daily dashboard is meant to measure against THIS plant
                                # in clean condition, so the reference has to come from the calibration
                                # window rather than a generic design figure.
                                base_block = {f"BASE_{_k}": float(X[_k].mean()) for _k in MRA_COEF_KEYS}

                                meta = {
                                    "calibrated": 1,
                                    "n_predictors": N_MRA_PREDICTORS,
                                    "calib_rows": int(len(df_train)),
                                    "calib_r2": float(r2_ols),
                                }

                                _blob_ok = True
                                if selected_model in ("OLS (Linear)", "Ridge (Penalised Linear)"):
                                    # Ridge coefficients have already been converted back to raw units,
                                    # so they slot into the identical live prediction path as OLS.
                                    block = ols_block if selected_model == "OLS (Linear)" else ridge_block
                                    new_coefs = dict(block)
                                    new_coefs.update(base_block)
                                    new_coefs.update(meta)
                                    new_coefs["model_type"] = "OLS"
                                    new_coefs["fit_method"] = selected_model
                                    if selected_model == "Ridge (Penalised Linear)":
                                        new_coefs["calib_r2"] = float(r2_ridge)
                                    st.session_state[unit.coef_key] = new_coefs
                                    _ok = save_config(db_conn, new_coefs, LOCAL_CONFIG_FILE)
                                else:
                                    target_m = model_rf if selected_model == "Random Forest" else model_xgb
                                    # Feature importances are a DIFFERENT quantity from regression
                                    # coefficients, so they are stored under AI_-prefixed keys. Reusing the
                                    # plain names would silently corrupt the OLS block.
                                    ai_coefs = dict(ols_block)
                                    ai_coefs.update(base_block)
                                    ai_coefs.update(meta)
                                    ai_coefs["model_type"] = selected_model
                                    ai_coefs["fit_method"] = selected_model
                                    for _i, _k in enumerate(MRA_COEF_KEYS):
                                        ai_coefs[f"AI_{_k}"] = float(target_m.feature_importances_[_i])
                                    st.session_state[unit.coef_key] = ai_coefs
                                    _ok = save_config(db_conn, ai_coefs, LOCAL_CONFIG_FILE)
                                    # Persist the fitted model itself so it survives container restarts.
                                    _blob_ok = save_model_blob(db_conn, target_m, LOCAL_CONFIG_FILE, AI_MODEL_FILE)

                                if _ok and _blob_ok:
                                    st.success(f"{selected_model} activated on {N_MRA_PREDICTORS} predictors. Calibration and model saved to the cloud sheet.")
                                elif _ok and not _blob_ok:
                                    st.warning(f"{selected_model} activated and calibration saved, but the model file could not be stored in the sheet - it may need retraining after a restart.")
                                else:
                                    st.warning(f"{selected_model} activated, but the cloud sheet was unreachable - saved locally only and may reset on restart.")
                                time.sleep(1.5)
                                st.rerun()
                        else: 
                            st.error("Structural data parsing produced empty float ranges inside parameters.")
                except Exception as e: 
                    st.error(f"Structural data matrix crash: {e}")

    # --- TAB 8: BULK EXCEL UPLOADER PANEL ---
    with tabs[8]:
        st.subheader("Bulk Data Upload")
        st.caption(
            "Each uploader mirrors ONE tab of the plant workbook exactly. Upload only the INPUT columns - "
            "every derived value (LMTD, HTC, GOR, Recovery, Fouling) is recomputed by the calculator "
            "and any such column in your file is ignored. Uploads are merged by date: loading HTC data never "
            "overwrites Operational or Water Quality data for the same day, and vice versa."
        )

        def _clean_num(df, cols):
            """Coerce to numeric. The plant sheets use '-' for 'not measured'; that must become NaN
            (genuinely missing), never 0, because a 0 temperature would silently corrupt an LMTD."""
            for c in cols:
                if c not in df.columns:
                    df[c] = np.nan
                df[c] = pd.to_numeric(
                    df[c].astype(str).str.replace(',', '', regex=False).str.strip().replace({'-': np.nan, '': np.nan}),
                    errors='coerce'
                )
            return df

        def _lmtd(dt1, dt2):
            """LMTD = (dT1 - dT2) / ln(dT1/dT2), exactly as in both HTC sheets (col N).
            Valid only when both driving forces are present and positive. Note dT2 > dT1 in this
            plant's data, which the formula handles fine (both numerator and log go negative)."""
            valid = dt1.notna() & dt2.notna() & (dt1 > 0) & (dt2 > 0) & (dt1 != dt2)
            ratio = np.where(valid, dt1 / dt2, 1.0)
            logr = np.log(np.where(ratio > 0, ratio, 1.0))
            return np.where(valid & (logr != 0), (dt1 - dt2) / logr, np.nan)

        def _backfill_from_db(d, mapping):
            """For any HTC input the uploaded file doesn't supply, fall back to the value already
            stored in the master registry for that same date (typically loaded by the Operational
            upload, which shares most of these readings). HTC is only left blank when a value is
            available NOWHERE - not merely because it was absent from this one file.
            mapping: {htc_column_in_this_file: master_registry_column}"""
            logs = st.session_state[unit.logs_key]
            if logs is None or logs.empty or 'Date' not in logs.columns:
                return d, []
            ref = logs.copy()
            ref['Date'] = standardize_dates(ref['Date']).dt.strftime('%Y-%m-%d')
            ref = ref.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').set_index('Date')
            filled = []
            for htc_col, db_col in mapping.items():
                if db_col not in ref.columns:
                    continue
                src = pd.to_numeric(d['Date'].map(ref[db_col]), errors='coerce')
                if htc_col not in d.columns:
                    d[htc_col] = np.nan
                n_before = int(d[htc_col].isna().sum())
                d[htc_col] = d[htc_col].fillna(src)
                n_after = int(d[htc_col].isna().sum())
                if n_before > n_after:
                    filled.append(f"{htc_col.split('_', 1)[-1].replace('_', ' ')} ({n_before - n_after})")
            return d, filled

        bulk_subtabs = st.tabs([
            "A) Operational Data", "B) 1st Effect HTC", "C) Water Quality", "D) Chemical Doses"
        ])

        # ===================================================================================
        # A) OPERATIONAL DATA  <-  'Operational data' sheet
        # ===================================================================================
        with bulk_subtabs[0]:
            st.markdown(
                "Source: **`Operational data`** tab. Upload the sheet as-is. The calculator recomputes "
                "**Recovery**, **Conversion**, **GOR**, **Steam Economy** and **Overall Delta T** "
                "from the raw readings - the versions of those columns already in your sheet are ignored."
            )
            st.download_button(
                "Download Operational Template", key=unit.key("dl_op"),
                data=pd.DataFrame(columns=list(unit.op_headers or OPERATIONAL_BULK_HEADERS)).to_csv(index=False).encode('utf-8'),
                file_name=f'{unit.file_prefix}_Operational_Template.csv', mime='text/csv'
            )
            st.divider()
            op_file = st.file_uploader("Upload Operational Data CSV", type=["csv"], key=unit.key("op_up"))

            if op_file is not None:
                try:
                    d = pd.read_csv(op_file)
                    if 'Parameter' in d.columns:
                        d = d[~d['Parameter'].astype(str).isin(['Design', 'Unit', 'TAG', 'SOR/  Base line'])]
                    d.rename(columns={
                        'Parameter': 'Date',
                        'Sea water Upper': 'Sea Water Upper', 'Sea water Lower': 'Sea Water Lower',
                        'Sea water feed': 'Sea Water Feed', 'Brine return': 'Brine Water Return',
                        ' Desal Production': 'Desal production', 'Desal Production': 'Desal production',
                        'LP Steam Consumption': 'LP Steam consumption',
                        'Condensate return': 'Condensate Return', 'Condensate Temp': 'condensate temp',
                        "1'st effect vapour Temp": '1st Effect Vapour Temp',
                        '1st Effect Brine Temp': '1st effect brine temp',
                        '1st Effect Vapour pres': '1st effect vapour pressure',
                        'Steam Inlet Temp': 'Steam Inlet Temp',
                        'Brine DischargeTemp': 'Brine Discharge Temp',
                        'Sea water cond (FFC) I/L temp': 'Sea Water cond I/L temp',
                        'Sea water cond (FFC) o/L temp': 'Sea Water Condenser O/L Temp',
                        'CW (FCC) supply': 'CW supply', 'CW (FCC) return': 'CW Return',
                        'Gross desal water production': 'Gross production',
                        '11 effect brine Temp': '11th Effect Brine Temp',
                        # Cold-group RESIDUAL gets its own column. It used to be written to 'Anti_PPM',
                        # which is the antiscalant DOSED ppm that the Chemical Doses upload also writes -
                        # whichever upload ran last overwrote the other.
                        'Antiscalant residual (Cold group)': 'Anti_PPM_Cold',
                        'Antiscalant residual': 'Anti_PPM_Cold',
                        'Antiscalant residual (Hot group)': 'Anti_PPM_Hot',
                        'Antiscalant residual (Brine)': 'Anti_PPM_Brine',
                        'Unnamed: 27': 'Anti_PPM_Hot', 'Unnamed: 28': 'Anti_PPM_Brine',
                        'Remarks': 'Remarks', 'REMARKS': 'Remarks',
                        **({'Motiv Steam Temp': 'Steam Inlet Temp', **unit.op_extra_columns} if unit is not MED4 else {}),
                    }, inplace=True)

                    op_inputs = [
                        'Sea Water Upper', 'Sea Water Lower', 'Sea Water Feed', 'Brine Water Return',
                        'Desal production', 'LP Steam consumption', 'Condensate Return', 'condensate temp',
                        '1st Effect Vapour Temp', '1st effect brine temp', '1st effect vapour pressure',
                        'Steam Inlet Temp', 'Brine Discharge Temp', 'Sea Water cond I/L temp',
                        'Sea Water Condenser O/L Temp', 'CW supply', 'CW Return', 'Gross production',
                        '11th Effect Brine Temp', 'Anti_PPM_Cold', 'Anti_PPM_Hot', 'Anti_PPM_Brine',
                    ] + list(unit.op_extra_columns.values())
                    d = _clean_num(d, op_inputs)
                    d['Date'] = standardize_dates(d['Date']).dt.strftime('%Y-%m-%d')
                    d = d.dropna(subset=['Date'])

                    if len(d) == 0:
                        st.error("No valid dated rows found.")
                    else:
                        steam = d['LP Steam consumption']
                        gross = d['Gross production']
                        desal = d['Desal production']
                        swfeed = d['Sea Water Feed']

                        # Derived - recomputed, never trusted from the file.
                        d['Delta T'] = d['1st Effect Vapour Temp'] - d['1st effect brine temp']
                        d['Overall Delta T'] = d['1st Effect Vapour Temp'] - d['11th Effect Brine Temp']
                        d['GOR'] = np.where(steam > 0, gross / steam, np.nan)
                        d['Recovery'] = np.where(swfeed > 0, (gross / swfeed) * 100, np.nan)
                        d['Conversion'] = d['Recovery'] / 100
                        d['Steam Economy'] = np.where(desal > 0, steam / desal, np.nan)

                        out_cols = ['Date'] + op_inputs + [
                            'Delta T', 'Overall Delta T', 'GOR', 'Recovery', 'Conversion',
                            'Steam Economy'
                        ]
                        ready = d[out_cols].copy()
                        ready['Remarks'] = blank_remarks_to_nan(d.get('Remarks', pd.Series(np.nan, index=d.index)))

                        st.success(f"Recomputed operational KPIs for {len(ready)} rows.")
                        st.dataframe(ready.style.format(precision=2), use_container_width=True, hide_index=True)

                        cp, cs = st.columns([2, 2])
                        pw = cp.text_input("Password", type="password", key=unit.key("pw_op"),
                                           label_visibility="collapsed", placeholder="Master password to sync")
                        if cs.button("Update Database (Operational)", use_container_width=True, key=unit.key("b_op")):
                            if pw == "12345678":
                                st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], ready)
                                save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                                st.success("Operational data synced. HTC and Water Quality untouched.")
                                time.sleep(1.2); st.rerun()
                            elif pw != "":
                                st.error("Incorrect password.")
                except Exception as e:
                    st.error(f"Error processing file: {e}")

        # ===================================================================================
        # B) 1st EFFECT HTC  <-  '1st effect-HTC' sheet
        # ===================================================================================
        with bulk_subtabs[1]:
            st.markdown(
                "Source: **`1st effect-HTC`** tab. Upload only columns **A-K** (the process inputs). "
                "The calculator recomputes ΔT1, ΔT2, LMTD, Heat Duty, HTC and Fouling."
            )
            st.info(
                "**Column meanings on this sheet** (they differ from the Overall-HTC sheet):\n\n"
                "- **Feed flow** = feed to the 1st effect (~514 m³/hr), tag " + unit.tags['htc1_feed_flow'] + "\n"
                "- **Feed Temp** = *average brine temp of effects 4, 5, 6 and 7* (~49 °C) - this is the cold-side reference, not a seawater temp\n"
                "- **Brine Temp** = 1st effect brine temp (~66 °C), tag " + unit.tags['mra_bt1'] + "\n"
                "- **1st effect vapor temp** = ~69 °C, tag " + unit.tags['mra_t1'] + "\n"
                "- **Condensate temperature** = ~75 °C, tag " + unit.tags['cond_temp'] + "\n"
                "- **Heat Transfer Area** = 12,950 m² (leave blank to use this default)\n\n"
                "ΔT1 = vapor − brine · ΔT2 = condensate − Feed Temp(eff 4-7)"
            )
            st.download_button(
                "Download 1st Effect HTC Template", key=unit.key("dl_h1"),
                data=pd.DataFrame(columns=HTC_1ST_BULK_HEADERS).to_csv(index=False).encode('utf-8'),
                file_name=f'{unit.file_prefix}_1stEffect_HTC_Template.csv', mime='text/csv'
            )
            st.divider()
            h1_file = st.file_uploader("Upload 1st Effect HTC CSV", type=["csv"], key=unit.key("h1_up"))

            if h1_file is not None:
                try:
                    d = pd.read_csv(h1_file)
                    first = d.columns[0]
                    d = d[~d[first].astype(str).isin(['Unit ', 'Unit', 'Tag', 'Desigen', 'Design', 'SOR/  Base line'])]
                    d.rename(columns={
                        first: 'Date',
                        'Feed flow': 'HTC1_Feed_Flow', 'Product flow ': 'HTC1_Product_Flow',
                        'Product flow': 'HTC1_Product_Flow',
                        'Condensate Flow ': 'HTC1_Cond_Flow', 'Condensate Flow': 'HTC1_Cond_Flow',
                        'Steam consumption rate': 'HTC1_Steam_TPH',
                        'Feed Temp': 'HTC1_Feed_Temp_Eff4to7',
                        'Brine Temp': 'HTC1_Brine_Temp',
                        '1st effect vapor temp': 'HTC1_Vapor_Temp',
                        ' Condensate temperature': 'HTC1_Cond_Temp',
                        'Condensate temperature': 'HTC1_Cond_Temp',
                        'Heat Transfer Area ': 'HTC1_Area', 'Heat Transfer Area': 'HTC1_Area',
                    }, inplace=True)

                    h1_inputs = ['HTC1_Feed_Flow', 'HTC1_Product_Flow', 'HTC1_Cond_Flow', 'HTC1_Steam_TPH',
                                 'HTC1_Feed_Temp_Eff4to7', 'HTC1_Brine_Temp', 'HTC1_Vapor_Temp',
                                 'HTC1_Cond_Temp', 'HTC1_Area']
                    d = _clean_num(d, h1_inputs)
                    d['Date'] = standardize_dates(d['Date']).dt.strftime('%Y-%m-%d')
                    d = d.dropna(subset=['Date'])

                    # Pull anything this file didn't supply from the registry (Operational upload shares
                    # steam rate, vapour/brine/condensate temps, product and condensate flows).
                    d, filled = _backfill_from_db(d, {
                        'HTC1_Steam_TPH': 'LP Steam consumption',
                        'HTC1_Vapor_Temp': '1st Effect Vapour Temp',
                        'HTC1_Brine_Temp': '1st effect brine temp',
                        'HTC1_Cond_Temp': 'condensate temp',
                        'HTC1_Product_Flow': 'Desal production',
                        'HTC1_Cond_Flow': 'Condensate Return',
                        'HTC1_Feed_Temp_Eff4to7': 'HTC1_Feed_Temp_Eff4to7',
                        'HTC1_Feed_Flow': 'HTC1_Feed_Flow',
                    })
                    if filled:
                        st.info("Filled from existing registry data: " + ", ".join(filled))

                    if len(d) == 0:
                        st.error("No valid dated rows found.")
                    else:
                        d['HTC1_Area'] = d['HTC1_Area'].fillna(HTC_1ST_AREA)

                        # ΔT1 = 1st effect vapor temp - 1st effect brine temp   (sheet col L)
                        # ΔT2 = condensate temp - avg brine temp of effects 4-7 (sheet col M)
                        d['HTC1_dT1'] = d['HTC1_Vapor_Temp'] - d['HTC1_Brine_Temp']
                        d['HTC1_dT2'] = d['HTC1_Cond_Temp'] - d['HTC1_Feed_Temp_Eff4to7']
                        d['HTC1_LMTD'] = _lmtd(d['HTC1_dT1'], d['HTC1_dT2'])

                        # Steam-condensation heat duty (sheet cols V,W,X):
                        # ms(kg/hr) = TPH*1000 ; W(kJ/hr) = ms*lambda ; Q(W) = W*1000/3600
                        d['HTC1_Q_Steam'] = (d['HTC1_Steam_TPH'] * 1000 * LATENT_HEAT_STEAM_KJ_KG * 1000) / 3600

                        # U (steam condensation basis) = Q / (A * LMTD)   (sheet col AA)
                        denom = d['HTC1_Area'] * d['HTC1_LMTD']
                        d['1st Effect HTC'] = np.where(
                            d['HTC1_Q_Steam'].notna() & pd.notna(denom) & (denom > 0),
                            d['HTC1_Q_Steam'] / denom, np.nan
                        )
                        d['HTC1_Fouling'] = np.where(d['1st Effect HTC'] > 0, 1 / d['1st Effect HTC'], np.nan)
                        # Rf = 1/U_actual - 1/U_SOR_baseline   (sheet col AC)
                        d['HTC1_Rf'] = np.where(
                            d['1st Effect HTC'] > 0,
                            (1 / d['1st Effect HTC']) - (np.nan if sor_pending else 1 / HTC_1ST_U_SOR), np.nan
                        )
                        d['Area_1st'] = d['HTC1_Area']

                        ready = d[['Date'] + h1_inputs + [
                            'HTC1_dT1', 'HTC1_dT2', 'HTC1_LMTD', 'HTC1_Q_Steam',
                            '1st Effect HTC', 'HTC1_Fouling', 'HTC1_Rf', 'Area_1st'
                        ]].copy()

                        n_bad = int(ready['1st Effect HTC'].isna().sum())
                        st.success(f"Computed 1st Effect HTC for {len(ready) - n_bad} of {len(ready)} rows.")
                        if n_bad:
                            st.warning(f"{n_bad} row(s) left blank - missing one of: steam rate, vapor temp, "
                                       f"brine temp, condensate temp, or Feed Temp (eff 4-7).")
                        st.dataframe(ready.style.format(precision=2), use_container_width=True, hide_index=True)

                        cp, cs = st.columns([2, 2])
                        pw = cp.text_input("Password", type="password", key=unit.key("pw_h1"),
                                           label_visibility="collapsed", placeholder="Master password to sync")
                        if cs.button("Update Database (1st Effect HTC)", use_container_width=True, key=unit.key("b_h1")):
                            if pw == "12345678":
                                st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], ready)
                                save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                                st.success("1st Effect HTC synced. Operational and Water Quality untouched.")
                                time.sleep(1.2); st.rerun()
                            elif pw != "":
                                st.error("Incorrect password.")
                except Exception as e:
                    st.error(f"Error processing file: {e}")

        # ===================================================================================
        # C) WATER QUALITY  <-  'Feed & Brine Water Analysis' + 'Desal Analysis' sheets
        # ===================================================================================
        with bulk_subtabs[2]:
            st.markdown(
                "Two separate lab sheets, uploaded independently. Both are pure lab readings - nothing is "
                "derived from them, so they are stored exactly as supplied (`-` becomes blank, not 0)."
            )

            st.markdown("##### Feed & Brine Water Analysis")
            st.download_button(
                "Download Feed & Brine Template", key=unit.key("dl_fb"),
                data=pd.DataFrame(columns=FEEDBRINE_BULK_HEADERS).to_csv(index=False).encode('utf-8'),
                file_name=f'{unit.file_prefix}_FeedBrine_Template.csv', mime='text/csv'
            )
            fb_file = st.file_uploader("Upload Feed & Brine Analysis CSV", type=["csv"], key=unit.key("fb_up"))

            if fb_file is not None:
                try:
                    d = pd.read_csv(fb_file)
                    first = d.columns[0]
                    d = d[~d[first].astype(str).isin(['UOM', 'Specified Limit'])]
                    fb_map = {
                        first: 'Date',
                        'pH': 'Feed_pH', 'Turbidity': 'Feed_Turbidity', 'TSS': 'Feed_TSS',
                        'Conductivity': 'Feed_Cond', 'TDS': 'Feed_TDS',
                        'Total Alkalinity': 'Feed_Alkalinity', 'Calcium Hardness': 'Feed_Calcium',
                        'Mg Hardness': 'Feed_MgHardness', 'Total Hardness': 'Feed_TotalHardness',
                        'Silica': 'Feed_Silica', 'Chloride ': 'Feed_Chlorides', 'Chloride': 'Feed_Chlorides',
                        'Sulphate': 'Feed_Sulphate', 'Sulphide': 'Feed_Sulphide',
                        'Brine pH': 'Brine_pH', 'Brine Turbidity': 'Brine_Turbidity',
                        'Brine Conductivity': 'Brine_Cond', 'Brine TDS': 'Brine_TDS',
                        'Brine Total Alkalinity': 'Brine_Alkalinity',
                        'Brine Calcium Hardness': 'Brine_Calcium', 'Brine Mg Hardness': 'Brine_MgHardness',
                        'Brine Total Hardness': 'Brine_TotalHardness', 'Brine Silica': 'Brine_Silica',
                        'Brine Chloride': 'Brine_Chlorides',
                        # Raw sheet exports the brine block with duplicate names, which pandas suffixes '.1'
                        'pH.1': 'Brine_pH', 'Turbidity.1': 'Brine_Turbidity',
                        'Conductivity.1': 'Brine_Cond', 'TDS.1': 'Brine_TDS',
                        'Total Alkalinity.1': 'Brine_Alkalinity', 'Calcium Hardness.1': 'Brine_Calcium',
                        'Mg Hardness.1': 'Brine_MgHardness', 'Total Hardness.1': 'Brine_TotalHardness',
                        'Silica.1': 'Brine_Silica', 'Chloride .1': 'Brine_Chlorides',
                        'Chloride.1': 'Brine_Chlorides',
                        'REMARKS': 'Remarks',
                    }
                    d.rename(columns=fb_map, inplace=True)
                    fb_cols = [c for c in dict.fromkeys(fb_map.values()) if c not in ('Date', 'Remarks')]
                    d = _clean_num(d, fb_cols)
                    d['Date'] = standardize_dates(d['Date']).dt.strftime('%Y-%m-%d')
                    d = d.dropna(subset=['Date'])

                    if len(d) == 0:
                        st.error("No valid dated rows found.")
                    else:
                        ready = d[['Date'] + fb_cols].copy()
                        ready['Remarks'] = blank_remarks_to_nan(d.get('Remarks', pd.Series(np.nan, index=d.index)))
                        st.success(f"Prepared Feed & Brine analysis for {len(ready)} rows.")
                        st.dataframe(ready.style.format(precision=2), use_container_width=True, hide_index=True)

                        cp, cs = st.columns([2, 2])
                        pw = cp.text_input("Password", type="password", key=unit.key("pw_fb"),
                                           label_visibility="collapsed", placeholder="Master password to sync")
                        if cs.button("Update Database (Feed & Brine)", use_container_width=True, key=unit.key("b_fb")):
                            if pw == "12345678":
                                st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], ready)
                                save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                                st.success("Feed & Brine analysis synced.")
                                time.sleep(1.2); st.rerun()
                            elif pw != "":
                                st.error("Incorrect password.")
                except Exception as e:
                    st.error(f"Error processing Feed & Brine file: {e}")

            st.divider()
            st.markdown("##### Desal (Product) Analysis")
            st.download_button(
                "Download Desal Analysis Template", key=unit.key("dl_ds"),
                data=pd.DataFrame(columns=DESAL_BULK_HEADERS).to_csv(index=False).encode('utf-8'),
                file_name=f'{unit.file_prefix}_Desal_Template.csv', mime='text/csv'
            )
            ds_file = st.file_uploader("Upload Desal Analysis CSV", type=["csv"], key=unit.key("ds_up"))

            if ds_file is not None:
                try:
                    d = pd.read_csv(ds_file)
                    first = d.columns[0]
                    d = d[~d[first].astype(str).isin(['UOM', 'Specified Limit'])]
                    ds_map = {
                        first: 'Date',
                        'pH': 'Product_pH', 'Turbidity': 'Product_Turbidity',
                        'Conductivity': 'Product_Cond', 'TDS': 'Product_TDS',
                        'Total Alkalinity': 'Product_Alkalinity', 'Calcium Hardness': 'Product_Calcium',
                        'Mg Hardness': 'Product_MgHardness', 'Total Hardness': 'Product_TotalHardness',
                        'Chloride ': 'Product_Chlorides', 'Chloride': 'Product_Chlorides',
                        'Total Iron ': 'Product_Iron', 'Total Iron': 'Product_Iron',
                        'Silica': 'Product_Silica', 'Sulphate': 'Product_Sulphate',
                        'REMARKS': 'Remarks',
                    }
                    d.rename(columns=ds_map, inplace=True)
                    ds_cols = [c for c in dict.fromkeys(ds_map.values()) if c not in ('Date', 'Remarks')]
                    d = _clean_num(d, ds_cols)
                    d['Date'] = standardize_dates(d['Date']).dt.strftime('%Y-%m-%d')
                    d = d.dropna(subset=['Date'])

                    if len(d) == 0:
                        st.error("No valid dated rows found.")
                    else:
                        ready = d[['Date'] + ds_cols].copy()
                        ready['Remarks'] = blank_remarks_to_nan(d.get('Remarks', pd.Series(np.nan, index=d.index)))
                        st.success(f"Prepared Desal product analysis for {len(ready)} rows.")
                        st.dataframe(ready.style.format(precision=2), use_container_width=True, hide_index=True)

                        cp, cs = st.columns([2, 2])
                        pw = cp.text_input("Password", type="password", key=unit.key("pw_ds"),
                                           label_visibility="collapsed", placeholder="Master password to sync")
                        if cs.button("Update Database (Desal Analysis)", use_container_width=True, key=unit.key("b_ds")):
                            if pw == "12345678":
                                st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], ready)
                                save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                                st.success("Desal product analysis synced.")
                                time.sleep(1.2); st.rerun()
                            elif pw != "":
                                st.error("Incorrect password.")
                except Exception as e:
                    st.error(f"Error processing Desal file: {e}")

        # ===================================================================================
        # D) CHEMICAL DOSES  <-  'Chemicals doses' sheet
        # ===================================================================================
        with bulk_subtabs[3]:
            st.markdown(
                "Source sheet: **Chemicals doses**. Upload the raw tank readings (initial / top-up / final "
                "levels and hours) plus MMC stock movements. The calculator recomputes **LPH**, **Kg/hr** and "
                "**PPM** for both antiscalant (Kem Watreat r 3687) and antifoam (Kem Antifoam 1795) exactly as "
                "the sheet does."
            )
            st.caption(
                "Level drop = Initial + Top-up − Final · LPH = (drop ÷ hrs) × 23 · "
                "AS Kg/hr = LPH × 1.20 · AF Kg/hr = LPH × 0.02 · PPM = Kg/hr × 1000 ÷ seawater feed. "
                "PPM uses the seawater feed already stored for that date from the Operational upload."
            )
            st.download_button(
                "Download Chemical Doses Template", key=unit.key("dl_chem"),
                data=pd.DataFrame(columns=CHEM_BULK_HEADERS).to_csv(index=False).encode('utf-8'),
                file_name=f'{unit.file_prefix}_ChemicalDoses_Template.csv', mime='text/csv'
            )
            st.divider()
            chem_file = st.file_uploader("Upload Chemical Doses CSV", type=["csv"], key=unit.key("chem_up"))

            if chem_file is not None:
                try:
                    d = pd.read_csv(chem_file)
                    first = d.columns[0]
                    d = d[~d[first].astype(str).isin(['Unit', 'UOM', 'Initail', 'Top-up', 'Final'])]
                    d.rename(columns={
                        first: 'Date',
                        'AS Initial': 'AS_Initial', 'AS Top-up': 'AS_Topup', 'AS Final': 'AS_Final', 'AS Nos of Hrs': 'AS_Hours',
                        'AF Initial': 'AF_Initial', 'AF Top-up': 'AF_Topup', 'AF Final': 'AF_Final', 'AF Nos of Hrs': 'AF_Hours',
                        'AS Stock Opening': 'AS_Stock_Open', 'AS Stock Received': 'AS_Stock_Recd',
                        'AS Stock Consumed': 'AS_Stock_Consumed', 'AS Stock Closing': 'AS_Stock_Close',
                        'AF Stock Opening': 'AF_Stock_Open', 'AF Stock Received': 'AF_Stock_Recd',
                        'AF Stock Consumed': 'AF_Stock_Consumed', 'AF Stock Closing': 'AF_Stock_Close',
                    }, inplace=True)

                    chem_num = ['AS_Initial', 'AS_Topup', 'AS_Final', 'AS_Hours',
                                'AF_Initial', 'AF_Topup', 'AF_Final', 'AF_Hours',
                                'AS_Stock_Open', 'AS_Stock_Recd', 'AS_Stock_Consumed', 'AS_Stock_Close',
                                'AF_Stock_Open', 'AF_Stock_Recd', 'AF_Stock_Consumed', 'AF_Stock_Close']
                    d = _clean_num(d, chem_num)
                    d['Date'] = standardize_dates(d['Date']).dt.strftime('%Y-%m-%d')
                    d = d.dropna(subset=['Date'])

                    if len(d) == 0:
                        st.error("No valid dated rows found.")
                    else:
                        # Pull the seawater feed already stored for each date (from Operational upload)
                        # so PPM is computed against the real feed rather than a guess.
                        feed_map = {}
                        logs = st.session_state[unit.logs_key]
                        if logs is not None and not logs.empty and 'Date' in logs.columns:
                            ref = logs.copy()
                            ref['Date'] = standardize_dates(ref['Date']).dt.strftime('%Y-%m-%d')
                            ref = ref.dropna(subset=['Date']).drop_duplicates(subset=['Date'], keep='last').set_index('Date')
                            if 'Sea Water Feed' in ref.columns:
                                feed_map = pd.to_numeric(ref['Sea Water Feed'], errors='coerce').to_dict()
                        feed = d['Date'].map(feed_map)

                        # --- Antiscalant derivations ---
                        d['AS_LevelDrop'] = d['AS_Initial'].fillna(0) + d['AS_Topup'].fillna(0) - d['AS_Final'].fillna(0)
                        d['AS_LPH'] = np.where(d['AS_Hours'] > 0, (d['AS_LevelDrop'] / d['AS_Hours']) * LITRES_PER_LEVEL_UNIT, np.nan)
                        d['AS_KgHr'] = d['AS_LPH'] * AS_DENSITY
                        d['AS_PPM'] = np.where((feed > 0) & d['AS_KgHr'].notna(), d['AS_KgHr'] * 1000 / feed, np.nan)

                        # --- Antifoam derivations ---
                        d['AF_LevelDrop'] = d['AF_Initial'].fillna(0) + d['AF_Topup'].fillna(0) - d['AF_Final'].fillna(0)
                        d['AF_LPH'] = np.where(d['AF_Hours'] > 0, (d['AF_LevelDrop'] / d['AF_Hours']) * LITRES_PER_LEVEL_UNIT, np.nan)
                        d['AF_KgHr'] = d['AF_LPH'] * AF_DENSITY
                        d['AF_PPM'] = np.where((feed > 0) & d['AF_KgHr'].notna(), d['AF_KgHr'] * 1000 / feed, np.nan)

                        # Also feed the legacy KPI-tab fields so the Chemicals tab and SOR chem section populate.
                        d['Anti_PPM'] = d['AS_PPM']
                        d['Foam_PPM'] = d['AF_PPM']
                        d['Antiscalant (kg)'] = d['AS_KgHr']
                        d['Antifoam (kg)'] = d['AF_KgHr']

                        keep = ['Date',
                                'AS_Initial', 'AS_Topup', 'AS_Final', 'AS_LevelDrop', 'AS_Hours', 'AS_LPH', 'AS_KgHr', 'AS_PPM',
                                'AF_Initial', 'AF_Topup', 'AF_Final', 'AF_LevelDrop', 'AF_Hours', 'AF_LPH', 'AF_KgHr', 'AF_PPM',
                                'AS_Stock_Open', 'AS_Stock_Recd', 'AS_Stock_Consumed', 'AS_Stock_Close',
                                'AF_Stock_Open', 'AF_Stock_Recd', 'AF_Stock_Consumed', 'AF_Stock_Close',
                                'Anti_PPM', 'Foam_PPM', 'Antiscalant (kg)', 'Antifoam (kg)']
                        ready = d[keep].copy()
                        ready['Remarks'] = blank_remarks_to_nan(d.get('Remarks', pd.Series(np.nan, index=d.index)))

                        n_nofeed = int(ready['AS_PPM'].isna().sum())
                        st.success(f"Computed chemical dosing for {len(ready)} rows.")
                        if n_nofeed:
                            st.warning(f"PPM left blank for {n_nofeed} row(s) with no seawater feed stored yet - "
                                       f"upload the matching Operational data first, then re-upload this file to fill PPM.")
                        show_cols = ['Date', 'AS_LevelDrop', 'AS_LPH', 'AS_KgHr', 'AS_PPM',
                                     'AF_LevelDrop', 'AF_LPH', 'AF_KgHr', 'AF_PPM', 'AS_Stock_Close', 'AF_Stock_Close']
                        st.dataframe(ready[show_cols].style.format(precision=3), use_container_width=True, hide_index=True)

                        cp, cs = st.columns([2, 2])
                        pw = cp.text_input("Password", type="password", key=unit.key("pw_chem"),
                                           label_visibility="collapsed", placeholder="Master password to sync")
                        if cs.button("Update Database (Chemical Doses)", use_container_width=True, key=unit.key("b_chem")):
                            if pw == "12345678":
                                st.session_state[unit.logs_key] = upsert_daily_logs(st.session_state[unit.logs_key], ready)
                                save_database(db_conn, st.session_state[unit.logs_key], LOCAL_DB_FILE)
                                st.success("Chemical dosing synced. Operational, HTC and Water Quality untouched.")
                                time.sleep(1.2); st.rerun()
                            elif pw != "":
                                st.error("Incorrect password.")
                except Exception as e:
                    st.error(f"Error processing Chemical Doses file: {e}")

    render_chatbot()
