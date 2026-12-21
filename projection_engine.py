"""
RO Projection Engine - antiscalant and acid dosing projection for reverse osmosis systems.

ENGINE VERSION 2.2.0 (21 Dec 2026)

v2.2.0 changes (go-live review of 21 Dec 2026):
  [D1] Executive summary states "keeps the concentrate within the product's limits" only when the finalised
       dose is at or above the dose the model requires; a lower (field-judgement) dose or a product/custom
       blend the model cannot verify is stated as such.
  [D2] Original before-vs-after report restored: "Scaling Intensity Before vs After Treatment (%)",
       "Worst-Case Precipitate Mass at Risk (kg/day)" with the Dangerous Mass Threshold, the "Scaling
       Suppression Projection" dose curve and the baseline "Scaling Potential Before Antiscalant Addition"
       chart. One data function (treatment_comparison) feeds the app, the Word/PDF report and Flux.
       Safe zone drawn where product selection accepts it: LSI/S&DSI 0.5 (50 %), salts 0.
  [D3] H2SO4 gypsum warning ("consider HCl") given in auto and manual acid mode whenever sulfuric acid
       raises an already supersaturated CaSO4 concentrate.
  [D4] Alkalinity entered only as CO3 (HCO3 = 0) is titrated by the acid and gives a CO2 value.
  [D5] LSI / S&DSI and the CaCO3 precipitable mass use total alkalinity (HCO3 + CO3), as in ASTM D3739/D4582.
  [D6] Permeate pH is calculated from the permeate alkalinity and the CO2 that passes the membrane
       (the typed permeate pH input is retired; the argument is accepted and ignored).
  [D7] Concentrates above 120,000 mg/L TDS are rejected with a message instead of a calculation error.
  [D8] Product limits and calcium tolerances adopted as the design values (published ranges for each
       chemistry class); product SG estimated from Chembond's formulation sheet; "placeholder" removed.
  [D9] BaSO4 / SrSO4 / CaF2 get a dose response like LSI, CaSO4 and silica: inhibition factors refitted per raw
       material (the v1 values were 2-24x too weak for the product limits) and the product's capacity at the dose
       is checked in product selection and drawn on the curve (smooth, no step at 1 mg/L).
  [D10] Negative LSI / S&DSI (water below saturation) is shown as 0 = no scaling tendency in reports, tables and
       charts; the LSI safe-zone line is drawn only when the water has an LSI.
  [D11] Bar charts readable for every water: calcium carbonate and the other salts in two panels with their own
       tidy scale, the safe zone as a green band, a dominant bar cut with its value printed, risk colours.
  [D12] Scaling suppression curve: the original k-factor decay (diminishing returns), bounded by the product limit
       and reaching the safe level at the required dose; 0-8 mg/L; governing index and supersaturated salts only.

v2.1.0 changes (review of 17 Dec 2026, verified against PHREEQC before release):
  [C1] Carbonate chemistry uses activity coefficients and ion pairing: dissolved CO2, acid dose and
       concentrate pH now match PHREEQC (v2.0.0 over-dosed acid by 6-13 % and read CO2 24 % high).
  [C2] Antiscalant dose response is bounded: a product's capacity rises with dose but levels off at the
       product's maximum limit (v2.0.0 let capacity grow without limit, e.g. LSI 4.4 at 8 ppm).
  [C3] Homopolymer gypsum factor restored to its literature level (1.5 -> 3.0); the unexplained 0.25
       "mixed-salt" penalty (which never changed a result) replaced by an explicit calcium-tolerance
       check for ATMP, HEDP, homopolymer, PMA and DETMPA (PLACEHOLDER thresholds).
  [C4] Formulation "% active" values are taken exactly as in Chembond's sheet (HEDP, ATMP, PBTC as PO4;
       DETMPA as acid; polymers as % solids) and converted to the acid basis of the k-factors.
  [C5] PRODUCT_LIMITS_ARE_PLACEHOLDERS switch: set False once Chembond confirms the limits and the
       word "placeholder" disappears from screens and reports.

Earlier (v2.0.0) changes:

This version implements the corrections listed in "RO_Projection_Engine_Review.pdf" (docs/review/).
Review finding IDs are quoted in comments as [M1], [B3], ... so every change can be traced back.

Layout of this file
  1. Constants and editable data tables (formulations, k-factors, PRODUCT LIMITS, SG, prices)
  2. Pure chemistry functions (no Streamlit needed - Flux can call these from its backend)
  3. Report builder (Word .docx, pure function)
  4. Streamlit UI (UtilityProjectionEngine.render_engine), used by streamlit_app.py

Summary of changes from v1 (see the review PDF for detail)
  [M1]  Solubility products are corrected with the same Davies activity coefficients as the LSI
        (the v1 charge factor was wrong and overstated sulfate/fluoride saturation ~3x).
  [M2]  Ion pairing (CaSO4, MgSO4, NaSO4-, KSO4-, SrSO4, BaSO4, CaHCO3+, MgHCO3+, MgF+).
  [M3]  Ca = 0 or HCO3 = 0 now only disables LSI/S&DSI - every other salt is still evaluated.
  [M4]  Amorphous silica solubility corrected for temperature (Fournier & Rowe) and pH.
  [M5]  Unvalidated metal-silicate indices removed; replaced by a qualitative high-pH advisory.
  [M6]  CO2 calculated from pH and alkalinity, acid-generated CO2 carried; entered CO2 cross-checked.
  [M7]  Exact concentrate/permeate mass balance with salt passage, from the TREATED feed.
  [M8]  Temperature-dependent log K (van 't Hoff) with sources (phreeqc.dat) cited in one table.
  [M9]  Governing CaCO3 index chosen by concentrate TDS (LSI <= 10,000 mg/L, S&DSI above).
  [M10] TDS excludes dissolved CO2; Fe/Al shown as a feed pre-treatment advisory, not as an "SI";
        balanced default water.
  [M11] Product maximum-limit table (PRODUCT_LIMITS) - PLACEHOLDER values to be replaced by
        Chembond lab/field data. A product is rejected when the concentrate exceeds its limits.
  [M12] BaSO4 / SrSO4 / CaF2 judged on saturation against the product limit (no mass escape).
  [M13] Precipitable mass solved from the equilibrium condition (no arbitrary 0.05 factor,
        no double counting for silica); one shared implementation.
  [M14] Viable products ranked by required dose, or by cost/m3 once prices are entered.
  [M15] Acid optimiser: H2SO4 or HCl, adjustable LSI target, warns when the target is unreachable
        and when H2SO4 pushes CaSO4 over saturation.
  [M16] Dose labelled as product dose on feed flow.
  [B1]  Undersaturated CaCO3 (negative LSI) is no longer treated as a failure.
  [B2]  Softened / dealkalised feeds can be simulated (follows from M3 + B1).
  [B3]  Executive summary generated from the results; measured wording; disclaimer added.
  [B4]  Hard-coded CIP / ROI block removed.
  [B5]  Report table shows the real concentrate values against product limits (no 1.000 rows).
  [B6]  Report includes the full inputs, assumptions, engine version; charts via matplotlib in
        memory (no kaleido, no temp files).
  [B7]  Inputs validated explicitly; errors shown instead of being swallowed.
  [B8]  Custom blend total validated (<= 100 %), message survives the rerun, blend can be cleared.
  [B9]  Dose limits aligned (1-8 ppm everywhere); set_page_config only when run standalone;
        print CSS no longer relies on auto-generated class names.
  [B10] NEW: a manual "adjusted pH" above the raw pH (caustic) was used for the concentrate pH
        although no caustic was dosed - now rejected with a warning.
  [S1]  Admin override code removed from source; read from st.secrets["projection_admin_code"].
"""

import hmac
import math
from datetime import datetime, timedelta, timezone
from io import BytesIO

try:  # UI dependencies are optional so the chemistry can be imported/tested without them.
    import streamlit as st
except ImportError:  # pragma: no cover
    st = None
try:
    import pandas as pd
except ImportError:  # pragma: no cover
    pd = None
try:
    import plotly.express as px
except ImportError:  # pragma: no cover
    px = None

ENGINE_VERSION = "2.2.0 (2026-12-21)"

# =====================================================================================
# 1. CONSTANTS AND EDITABLE DATA TABLES
# =====================================================================================

# Dose search window, used everywhere (search, finalise input, slider, messages)  [B9]
MIN_DOSE_PPM = 1.0
MAX_DOSE_PPM = 8.0
DOSE_STEP_PPM = 0.5

# Report timestamps are printed in one labelled time zone  [W7]
REPORT_TZ = timezone(timedelta(hours=5, minutes=30))
REPORT_TZ_LABEL = "IST (UTC+05:30)"

# Lowest treated pH the acid optimiser will go to (below ~5 the alkalinity is gone)  [M15]
ACID_PH_FLOOR = 5.0

# Concentrate TDS above which S&DSI (not LSI) governs CaCO3 scaling  [M9]
SDSI_TDS_THRESHOLD = 10000.0
# Davies activity model is not reliable above this ionic strength (mol/L)
DAVIES_MAX_I = 0.5
# Concentrate TDS (mg/L) above which no projection is made: the activity model breaks down  [D7]
MAX_CONC_TDS = 120000.0

# Acceptance used by product selection (product_capacity) and drawn as the "Safe Zone" on charts  [D2]
LSI_SAFE_LIMIT = 0.5      # concentrate LSI / S&DSI left after antiscalant
SALT_SAFE_SI = 0.021      # log10 saturation ratio left after antiscalant (CaSO4, silica, ...)

ION_PROPS = {
    'Ca': {'mw': 40.08, 'z': 2}, 'Mg': {'mw': 24.31, 'z': 2},
    'Na': {'mw': 22.99, 'z': 1}, 'K': {'mw': 39.10, 'z': 1},
    'NH4': {'mw': 18.04, 'z': 1}, 'Ba': {'mw': 137.33, 'z': 2},
    'Sr': {'mw': 87.62, 'z': 2}, 'Fe': {'mw': 55.84, 'z': 2},
    'Al': {'mw': 26.98, 'z': 3}, 'HCO3': {'mw': 61.02, 'z': -1},
    'Cl': {'mw': 35.45, 'z': -1}, 'SO4': {'mw': 96.06, 'z': -2},
    'F': {'mw': 19.00, 'z': -1}, 'NO3': {'mw': 62.00, 'z': -1},
    'PO4': {'mw': 94.97, 'z': -3}, 'CO3': {'mw': 60.01, 'z': -2},
    'SiO2': {'mw': 60.08, 'z': 0}, 'CO2': {'mw': 44.01, 'z': 0},
}
CATIONS = ['Ca', 'Mg', 'Na', 'K', 'NH4', 'Ba', 'Sr', 'Fe', 'Al']
ANIONS = ['HCO3', 'Cl', 'SO4', 'F', 'NO3', 'PO4', 'CO3']
GASES = ['CO2']  # pass the membrane unchanged

# Equivalent weights (mg/meq). Iron is taken as Fe2+  [M10]
EQ_WT = {ion: ION_PROPS[ion]['mw'] / abs(ION_PROPS[ion]['z']) for ion in CATIONS + ANIONS}

# Default water - ion-balanced (Cl 587.3 mg/L) and CO2 consistent with pH 7.5 (10.5 mg/L, v2.1 chemistry)  [M10][C1]
DEFAULT_IONS = {
    'Ca': 150.0, 'Mg': 50.0, 'Na': 300.0, 'K': 10.0, 'NH4': 0.0,
    'Ba': 0.05, 'Sr': 1.2, 'Fe': 0.02, 'Al': 0.01,
    'HCO3': 250.0, 'Cl': 587.3, 'SO4': 200.0, 'F': 0.5,
    'NO3': 5.0, 'PO4': 0.0, 'CO3': 0.0, 'SiO2': 15.0, 'CO2': 10.5,
}

ION_LABELS = {
    'Ca': 'Ca++', 'Mg': 'Mg++', 'Na': 'Na+', 'K': 'K+', 'NH4': 'NH4+', 'Ba': 'Ba++', 'Sr': 'Sr++',
    'Fe': 'Fe (as Fe2+)', 'Al': 'Al+++', 'HCO3': 'HCO3-', 'Cl': 'Cl-', 'SO4': 'SO4--', 'F': 'F-',
    'NO3': 'NO3-', 'PO4': 'PO4---', 'CO3': 'CO3--', 'SiO2': 'SiO2', 'CO2': 'CO2',
}

# Thermodynamic data at 25 C: log K and dissolution/association enthalpy (kcal/mol), taken from
# the PHREEQC database phreeqc.dat (Parkhurst & Appelo). Extrapolated with van 't Hoff.  [M8]
MINERALS = {
    #          log Ksp,  dH (kcal), cation, anion, anion stoichiometry, formula weight
    # "analytic" = phreeqc.dat analytical expression A1 + A2*T + A3/T + A4*log10(T) (T in K); used
    # in preference to log K/dH exactly as PHREEQC does.
    "CaSO4": {"logk": -4.58, "dh": -0.109, "analytic": (68.2401, 0.0, -3221.51, -25.0627),
              "cat": "Ca", "an": "SO4", "n": 1, "fw": 136.14, "name": "Gypsum"},
    "BaSO4": {"logk": -9.97, "dh": 6.35, "analytic": (-282.43, -8.972e-2, 5822.0, 113.08),
              "cat": "Ba", "an": "SO4", "n": 1, "fw": 233.39, "name": "Barite"},
    "SrSO4": {"logk": -6.63, "dh": -4.037, "analytic": None,
              "cat": "Sr", "an": "SO4", "n": 1, "fw": 183.68, "name": "Celestite"},
    "CaF2": {"logk": -10.60, "dh": 4.69, "analytic": (66.348, 0.0, -4298.2, -25.271),
             "cat": "Ca", "an": "F", "n": 2, "fw": 78.08, "name": "Fluorite"},
}
ION_PAIRS = [
    # cation, anion, log K (association), dH (kcal/mol), charge of the pair     [M2]
    ("Ca", "SO4", 2.25, 1.325, 0), ("Mg", "SO4", 2.37, 4.55, 0),
    ("Na", "SO4", 0.70, 1.12, -1), ("K", "SO4", 0.85, 2.25, -1),
    ("Sr", "SO4", 2.29, 2.08, 0), ("Ba", "SO4", 2.70, 0.0, 0),
    ("Ca", "HCO3", 1.106, 2.69, 1), ("Mg", "HCO3", 1.07, 0.79, 1),
    ("Mg", "F", 1.82, 3.20, 1),  # CaF+ omitted: commented out in current phreeqc.dat
]

# ---- Product data ------------------------------------------------------------------
FORMULATIONS = {
    "Kem Watreat R 824": {"homopolymer": 0.40},
    "Kem Watreat R 246": {"terpolymer": 0.30},
    "Kem Watreat R 428 I": {"homopolymer": 0.10, "hedp": 0.077},
    "Kem Watreat R 4001": {"atmp": 0.0375, "hedp": 0.066},
    "Kem Watreat R 170": {"pbtc": 0.0054, "detmpa": 0.135, "homopolymer": 0.06},
    "Kem Watreat R 6863": {"atmp": 0.1125, "hedp": 0.0275, "copolymer": 0.02},
    "Kem Watreat R 6196": {"atmp": 0.1875, "smbs": 0.03, "homopolymer": 0.04},
    "Kem Watreat R 428 ID": {"hedp": 0.04565, "homopolymer": 0.048},
    "Kem Watreat R 4002": {"hedp": 0.066, "atmp": 0.0175},
    "Kem Watreat R 3687": {"hedp": 0.1375, "pma": 0.0326},
}
CUSTOM_BLEND_NAME = "Kem Watreat Custom Blend"

# Catalogue order, used as the tie-breaker after dose/cost  [M14]
CATALOG_ORDER = [
    "Kem Watreat R 4001", "Kem Watreat R 4002", "Kem Watreat R 428 ID",
    "Kem Watreat R 428 I", "Kem Watreat R 6196", "Kem Watreat R 824",
    "Kem Watreat R 246", "Kem Watreat R 6863", "Kem Watreat R 170", "Kem Watreat R 3687",
]

# Inhibition factors per mg/L of active acid. LSI / CaSO4 / silica: heuristic v1 values (CaSO4 homopolymer 3.0  [C3]).
# BaSO4 / SrSO4 / CaF2  [D9]: the v1 values were 2-24x too weak for the product limits (R 4001 could not hold barite
# at its 40x limit even at 8 mg/L). Refitted per raw material so each catalogue product reaches 90 % of its
# rated limit at about 4 mg/L (3-5 mg/L; the low-active R 428 ID and R 4002 at 6-8 mg/L).
_KF_SALTS = ["LSI", "SDSI", "CaCO3", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4", "SiO2"]
def _kf(lsi, caso4, ba, sr, caf2, si):
    return dict(zip(_KF_SALTS, [lsi, lsi, lsi, caso4, ba, sr, caf2, si, si]))
K_FACTORS = {               # LSI   CaSO4  BaSO4  SrSO4  CaF2  silica
    "pbtc":        _kf(3.50, 1.50, 3.0, 3.0, 3.0, 0.0),
    "detmpa":      _kf(2.20, 3.00, 11.2, 7.3, 9.9, 0.0),
    "hedp":        _kf(2.65, 2.20, 12.1, 8.7, 14.1, 0.0),
    "atmp":        _kf(2.80, 1.80, 7.6, 4.9, 7.3, 0.0),
    "homopolymer": _kf(1.00, 3.00, 3.8, 2.4, 3.4, 0.20),   # gypsum 1.5 -> 3.0 (literature)  [C3]
    "copolymer":   _kf(1.40, 2.80, 18.8, 15.0, 11.7, 1.50),
    "terpolymer":  _kf(1.88, 2.50, 5.2, 3.4, 5.0, 3.50),
    "pma":         _kf(2.50, 3.50, 4.9, 0.4, 3.0, 0.0),
    "smbs":        _kf(0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
}
POLYMERS = ["homopolymer", "copolymer", "terpolymer", "pma"]

# ---------------------------------------------------------------------------------------
# PRODUCT MAXIMUM LIMITS  [M11][M12][D8]
# Design limits adopted for go-live: the published operating ranges for each chemistry class (antiscalant
# supplier literature and RO projection practice: LSI 1.8-2.8, gypsum 2-3x, barite 30-80x, celestite 6-12x,
# fluorite 20-50x, silica 1-2x solubility with a silica dispersant). Polymer-only products sit at the low end
# for CaCO3, phosphonate/DETMPA blends at the high end. Refine with Chembond jar-test / field data if available.
# LSI = max concentrate LSI (or S&DSI); salts = max saturation ratio IAP/Ksp; SiO2 = max ratio of
# concentrate silica to the temperature/pH-corrected amorphous silica solubility.
# ---------------------------------------------------------------------------------------
PRODUCT_LIMITS = {
    "Kem Watreat R 824":    {"LSI": 1.8, "CaSO4": 2.0, "BaSO4": 30, "SrSO4": 6,  "CaF2": 20, "SiO2": 1.0},
    "Kem Watreat R 246":    {"LSI": 2.0, "CaSO4": 2.5, "BaSO4": 40, "SrSO4": 8,  "CaF2": 30, "SiO2": 2.0},
    "Kem Watreat R 428 I":  {"LSI": 2.5, "CaSO4": 2.5, "BaSO4": 40, "SrSO4": 8,  "CaF2": 50, "SiO2": 1.0},
    "Kem Watreat R 428 ID": {"LSI": 2.5, "CaSO4": 2.5, "BaSO4": 40, "SrSO4": 8,  "CaF2": 50, "SiO2": 1.0},
    "Kem Watreat R 4001":   {"LSI": 2.5, "CaSO4": 2.0, "BaSO4": 40, "SrSO4": 8,  "CaF2": 50, "SiO2": 1.0},
    "Kem Watreat R 4002":   {"LSI": 2.5, "CaSO4": 2.0, "BaSO4": 40, "SrSO4": 8,  "CaF2": 50, "SiO2": 1.0},
    "Kem Watreat R 170":    {"LSI": 2.8, "CaSO4": 3.0, "BaSO4": 80, "SrSO4": 12, "CaF2": 50, "SiO2": 1.0},
    "Kem Watreat R 6863":   {"LSI": 2.5, "CaSO4": 2.5, "BaSO4": 60, "SrSO4": 10, "CaF2": 50, "SiO2": 1.5},
    "Kem Watreat R 6196":   {"LSI": 2.5, "CaSO4": 2.0, "BaSO4": 40, "SrSO4": 8,  "CaF2": 30, "SiO2": 1.0},
    "Kem Watreat R 3687":   {"LSI": 2.5, "CaSO4": 3.0, "BaSO4": 50, "SrSO4": 8,  "CaF2": 50, "SiO2": 1.0},
}
DEFAULT_PRODUCT_LIMITS = {"LSI": 2.0, "CaSO4": 2.0, "BaSO4": 30, "SrSO4": 6, "CaF2": 20, "SiO2": 1.0}
LIMIT_KEYS = [("LSI", None), ("CaSO4", "Ratio_CaSO4"), ("BaSO4", "Ratio_BaSO4"),
              ("SrSO4", "Ratio_SrSO4"), ("CaF2", "Ratio_CaF2"), ("SiO2", "Ratio_SiOH4")]

# ---------------------------------------------------------------------------------------
# RAW-MATERIAL BASIS  [C4]
# FORMULATIONS hold the "% active" column of Chembond's product sheet exactly as written. On that
# sheet HEDP, ATMP and PBTC are expressed AS PO4, DETMPA as the acid, polymers as % solids. The
# k-factors are per mg/L of active ACID, so phosphonates are converted: acid = PO4 x factor.
# ---------------------------------------------------------------------------------------
ACTIVE_BASIS = {"hedp": "PO4", "atmp": "PO4", "pbtc": "PO4", "detmpa": "acid", "homopolymer": "solids",
                "copolymer": "solids", "terpolymer": "solids", "pma": "solids", "smbs": "as is"}
PO4_TO_ACID = {"hedp": 206.03 / (2 * 94.97),    # 1.085 (HEDP, 2 P per molecule)
               "atmp": 299.05 / (3 * 94.97),    # 1.050 (ATMP, 3 P per molecule)
               "pbtc": 270.13 / 94.97}          # 2.844 (PBTC, 1 P per molecule)

# ---------------------------------------------------------------------------------------
# CALCIUM TOLERANCE  [C3][D8]
# Literature calcium-tolerance thresholds (calcium phosphonate / polyacrylate turbidity tests).
# Concentrate calcium (mg/L as Ca, at concentrate pH 8.0) above which the raw material starts to
# lose effectiveness (calcium phosphonate / calcium polyacrylate precipitation). Literature order:
# ATMP least tolerant < HEDP < homopolymer (PAA) < PMA < DETMPA; PBTC and the sulfonated co- and
# terpolymers are treated as calcium tolerant (not limited). The threshold doubles for each pH unit
# below 8 and halves for each unit above. Above it, effectiveness falls as threshold / Ca.
# ---------------------------------------------------------------------------------------
CALCIUM_TOLERANCE_MGL = {"atmp": 500.0, "hedp": 600.0, "homopolymer": 700.0, "pma": 900.0, "detmpa": 1200.0}

# False: PRODUCT_LIMITS and CALCIUM_TOLERANCE_MGL are the adopted design values (no "placeholder" wording)  [C5][D8]
PRODUCT_LIMITS_ARE_PLACEHOLDERS = False

# How sharply a product's capacity levels off at its maximum limit  [C2]. Higher = closer to the
# k-factor model until right at the limit. 4: capacity is ~84 % of the limit where the k-factor model
# alone would reach the limit, and ~98 % at twice that.
CAPACITY_SHARPNESS = 4

# Product specific gravity for the L/h conversion  [D8]. Estimated from Chembond's formulation sheet (% of each
# raw material) with typical densities of the commercial raw materials (HEDP 60 % 1.45, ATMP 50 % 1.33,
# PBTC 50 % 1.27, DETMPA 50 % 1.40, polyacrylates 40 % 1.16-1.20, HPMA 50 % 1.20, NaOH 48 % 1.50; water
# balance), about +/-0.05. R 3687: 1.20 as given in Chembond's MED module. Replace with measured SG if known.
PRODUCT_SG = {
    "Kem Watreat R 824": 1.16, "Kem Watreat R 246": 1.13, "Kem Watreat R 428 I": 1.14,
    "Kem Watreat R 4001": 1.15, "Kem Watreat R 170": 1.12, "Kem Watreat R 6863": 1.27,
    "Kem Watreat R 6196": 1.46, "Kem Watreat R 428 ID": 1.08, "Kem Watreat R 4002": 1.06,
    "Kem Watreat R 3687": 1.20,
}
DEFAULT_PRODUCT_SG = 1.15   # custom blends
# Product price (Rs/kg) - enter values to rank viable products by cost/m3  [M14]
PRODUCT_PRICE_PER_KG = {name: None for name in FORMULATIONS}

ACIDS = {
    "H2SO4 (98%)": {"mw": 98.08, "eq_per_mol": 2, "strength": 0.98, "sg": 1.84, "anion": "SO4", "anion_mw": 96.06},
    "HCl (33%)": {"mw": 36.46, "eq_per_mol": 1, "strength": 0.33, "sg": 1.16, "anion": "Cl", "anion_mw": 35.45},
}

# =====================================================================================
# 2. PURE CHEMISTRY FUNCTIONS
# =====================================================================================

def davies_A(temp_c):
    """Debye-Hueckel A (log10 basis), linear fit 0-50 C."""
    return 0.4918 + 0.0007 * temp_c


def davies_log_gamma(z, ionic_strength, temp_c):
    if z == 0 or ionic_strength <= 0:
        return 0.0
    s = math.sqrt(ionic_strength)
    return -davies_A(temp_c) * z * z * (s / (1.0 + s) - 0.3 * ionic_strength)


def vant_hoff(logk25, dh_kcal, temp_c):
    """log K at temp_c from log K(25 C) and dH (kcal/mol)."""
    T = temp_c + 273.15
    return logk25 - (dh_kcal * 4184.0) / (2.302585 * 8.314462) * (1.0 / T - 1.0 / 298.15)


def mineral_logk(salt, temp_c):
    """log Ksp at temp_c: phreeqc.dat analytical expression when available, else van 't Hoff  [M8]."""
    d = MINERALS[salt]
    if d.get("analytic"):
        a1, a2, a3, a4 = d["analytic"]
        T = temp_c + 273.15
        return a1 + a2 * T + a3 / T + a4 * math.log10(T)
    return vant_hoff(d["logk"], d["dh"], temp_c)


def carbonate_constants(temp_c):
    """pK1 (Harned & Davis), pK2 (Harned & Scholes), pKs calcite (Plummer & Busenberg)."""
    T = temp_c + 273.15
    pK1 = (3404.71 / T) + 0.032786 * T - 14.8435
    pK2 = (2902.39 / T) - 6.498 + (0.02379 * T)
    pKs = 171.9065 + (0.077993 * T) - (2839.319 / T) - (71.595 * math.log10(T))
    return pK1, pK2, pKs


# Carbonate ion pairs used by the acid / CO2 / concentrate-pH calculation (phreeqc.dat)  [C1]
CARBONATE_PAIRS = [("Ca", 3.224, 3.545), ("Mg", 2.98, 2.713)]   # M2+ + CO3-2 = MCO3 : log K, dH kcal


def carbonate_factors(ions, temp_c):
    """(a1, a2) = log10(free fraction x activity coefficient) of HCO3- and CO3-2 in this water  [C1].
    (0, 0) without an analysis (ideal solution, as in v2.0.0)."""
    if not ions:
        return 0.0, 0.0
    sp = speciate(ions, temp_c)
    lg = sp["log_gamma"]
    tot = sp["total"].get('HCO3', 0.0)
    a1 = (math.log10(sp["free"]['HCO3'] / tot) if tot > 0 else 0.0) + lg(1)
    s = 1.0
    for cat, logk, dh in CARBONATE_PAIRS:
        m = sp["free"].get(cat, 0.0)
        if m > 0:
            s += 10 ** (vant_hoff(logk, dh, temp_c) + 2 * lg(2)) * m
    return a1, lg(2) - math.log10(s)


def carbonate_split(alk_meq, pH, temp_c, factors=(0.0, 0.0)):
    """Split carbonate alkalinity (meq/L) at pH into (CO2, HCO3-total, CO3-total) in mmol/L  [C1].
    HCO3/CO3 totals include their Ca/Mg ion pairs; activities via carbonate_factors()."""
    if alk_meq <= 0:
        return 0.0, 0.0, 0.0
    pK1, pK2, _pKs = carbonate_constants(temp_c)
    a1, a2 = factors
    r1 = 10 ** (pK1 + a1 - pH)            # CO2 / HCO3-total
    r2 = 10 ** (pH - pK2 + a1 - a2)       # CO3-total / HCO3-total
    hco3 = alk_meq / (1.0 + 2.0 * r2)
    return r1 * hco3, hco3, r2 * hco3


def alkalinity_meq(ions):
    """Carbonate alkalinity (meq/L) from the analysis: HCO3 entered as alkalinity plus 2 x CO3."""
    return ions.get('HCO3', 0.0) / 61.02 + 2.0 * ions.get('CO3', 0.0) / 60.01


def co2_from_alkalinity(hco3_mgL, pH, temp_c, ions=None):
    """Dissolved CO2 (mg/L) in equilibrium with the alkalinity at pH  [M6].
    With the water analysis (ions): activity coefficients, ion pairs and carbonate included  [C1];
    alkalinity entered only as CO3 (HCO3 = 0) is included too  [D4]."""
    if not ions:
        if hco3_mgL <= 0:
            return 0.0
        pK1 = carbonate_constants(temp_c)[0]
        return hco3_mgL / 61.02 * 10 ** (pK1 - pH) * 44.01
    alk = max(0.0, hco3_mgL) / 61.02 + 2.0 * ions.get('CO3', 0.0) / 60.01
    if alk <= 0:
        return 0.0
    return carbonate_split(alk, pH, temp_c, carbonate_factors(ions, temp_c))[0] * 44.01


def concentrate_ph(feed_ph, feed_ions, conc_ions, cf, temp_c):
    """Concentrate pH  [C1]: CO2 passes the membrane, so the concentrate carries the feed's dissolved CO2
    with the concentrated alkalinity; pH is solved from the carbonate equilibrium with activity
    corrections (ASTM D4582 approach). Falls back to feed pH + log10(CF) without alkalinity."""
    alk_f, alk_c = alkalinity_meq(feed_ions), alkalinity_meq(conc_ions)
    if alk_f <= 0 or alk_c <= 0:
        return feed_ph + math.log10(cf)
    co2_f = carbonate_split(alk_f, feed_ph, temp_c, carbonate_factors(feed_ions, temp_c))[0]
    fac_c = carbonate_factors(conc_ions, temp_c)
    lo, hi = feed_ph - 1.0, feed_ph + 3.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if carbonate_split(alk_c, mid, temp_c, fac_c)[0] > co2_f:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def permeate_ph(perm_ions, temp_c):
    """Permeate pH  [D6]: dissolved CO2 passes the membrane unchanged while almost all alkalinity is rejected, so
    the permeate pH follows from its own alkalinity and the feed (treated) CO2. Same carbonate equilibrium as
    concentrate_ph(). The permeate is so weakly buffered that H+ and OH- are included in the charge balance:
    HCO3 + 2 CO3 + OH - H = alkalinity. Without CO2 or alkalinity: 7.0."""
    alk = alkalinity_meq(perm_ions)                  # meq/L
    co2 = perm_ions.get('CO2', 0.0) / 44.01          # mmol/L
    if co2 <= 0 and alk <= 0:
        return 7.0
    T = temp_c + 273.15
    pkw = 4470.99 / T - 6.0875 + 0.01706 * T         # Harned & Owen
    pK1, pK2, _pKs = carbonate_constants(temp_c)
    a1, a2 = carbonate_factors(perm_ions, temp_c)
    g1 = davies_log_gamma(1, speciate(perm_ions, temp_c)["I"], temp_c)

    def excess(ph):                                  # charge from carbonate + water minus alkalinity, meq/L
        hco3 = co2 * 10 ** (ph - pK1 - a1)
        co3 = hco3 * 10 ** (ph - pK2 + a1 - a2)
        h = 10 ** (-ph - g1) * 1000.0
        oh = 10 ** (ph - pkw - g1) * 1000.0
        return hco3 + 2.0 * co3 + oh - h - alk
    lo, hi = 2.0, 12.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if excess(mid) < 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def silica_solubility_mgL(temp_c, pH):
    """Amorphous silica solubility, mg/L SiO2  [M4].
    Neutral-pH solubility: Fournier & Rowe (1977), log C = 4.52 - 731/T(K)  (~117 mg/L at 25 C).
    pH correction for silicic-acid ionisation: x (1 + 10^(pH - pKa)), pKa = 9.84."""
    T = temp_c + 273.15
    s0 = 10 ** (4.52 - 731.0 / T)
    return s0 * (1.0 + 10 ** (pH - 9.84))


def ion_balance(ions):
    cat = sum(ions.get(k, 0.0) / EQ_WT[k] for k in CATIONS)
    an = sum(ions.get(k, 0.0) / EQ_WT[k] for k in ANIONS)
    err = (cat - an) / (cat + an) * 100.0 if (cat + an) > 0 else 0.0
    return cat, an, err


def calc_tds(ions):
    """TDS (mg/L) as the sum of ions, excluding dissolved CO2 (a gas)  [M10]."""
    return sum(v for k, v in ions.items() if k not in GASES)


def balance_ions(ions):
    """Add Na or Cl to close the ion balance. Returns (new_ions, description)."""
    cat, an, _ = ion_balance(ions)
    out = dict(ions)
    if cat > an:
        add = (cat - an) * EQ_WT['Cl']
        out['Cl'] = out.get('Cl', 0.0) + add
        return out, f"Cl- increased by {add:.1f} mg/L"
    if an > cat:
        add = (an - cat) * EQ_WT['Na']
        out['Na'] = out.get('Na', 0.0) + add
        return out, f"Na+ increased by {add:.1f} mg/L"
    return out, "no adjustment needed"


def validate_inputs(ions, feed_flow, temp_c, recovery_pct, rejection_pct, feed_ph, treated_ph=None):
    """Explicit input validation  [B7][W4]. Returns a list of error strings (empty = OK)."""
    errors = []
    for k, v in ions.items():
        if v is None or v < 0:
            errors.append(f"{k} must be zero or positive (got {v}).")
    if feed_flow is None or feed_flow <= 0:
        errors.append("Feed flow must be greater than zero.")
    if not (5.0 <= temp_c <= 45.0):
        errors.append("Feed temperature must be between 5 and 45 C.")
    if not (10.0 <= recovery_pct <= 95.0):
        errors.append("Recovery must be between 10 and 95 %.")
    if not (90.0 <= rejection_pct < 100.0):
        errors.append("Salt rejection must be between 90 and 99.9 %.")
    if not (3.0 <= feed_ph <= 11.0):
        errors.append("Raw feed pH must be between 3 and 11.")
    if treated_ph is not None and not (3.0 <= treated_ph <= 11.0):
        errors.append("Adjusted feed pH must be between 3 and 11.")
    if calc_tds(ions) <= 0:
        errors.append("Water analysis is empty.")
    return errors


def calculate_acid_chemistry(raw_ph, target_ph, raw_hco3, temp_c, acid="H2SO4 (98%)", ions=None):
    """Acid needed to move from raw_ph to target_ph.
    With the water analysis (ions)  [C1]: total inorganic carbon is conserved and the alkalinity
    (HCO3 + 2 CO3, with activity coefficients and Ca/Mg ion pairs) is titrated to the target pH.
    Returns (target alkalinity as HCO3 mg/L, anion_added_mgL, acid_dose_ppm_commercial)."""
    alk_in = raw_hco3 / 61.02 + (2.0 * ions.get('CO3', 0.0) / 60.01 if ions else 0.0)   # incl. CO3-only waters  [D4]
    if target_ph >= raw_ph or alk_in <= 0:
        return raw_hco3, 0.0, 0.0
    if ions:
        fac = carbonate_factors(ions, temp_c)
        alk_raw = alk_in
        ct = sum(carbonate_split(alk_raw, raw_ph, temp_c, fac))
        pK1, pK2, _pKs = carbonate_constants(temp_c)
        r1 = 10 ** (pK1 + fac[0] - target_ph)
        r2 = 10 ** (target_ph - pK2 + fac[0] - fac[1])
        alk_t = ct / (1.0 + r1 + r2) * (1.0 + 2.0 * r2)
        target_hco3 = alk_t * 61.02
        eq_destroyed = max(0.0, alk_raw - alk_t)
    else:  # v2.0.0 ideal-solution formula, kept for callers without an analysis
        pK1 = carbonate_constants(temp_c)[0]
        total_co2 = raw_hco3 * (1.0 + 10 ** (pK1 - raw_ph))  # as mg/L HCO3 equivalent
        target_hco3 = total_co2 / (1.0 + 10 ** (pK1 - target_ph))
        eq_destroyed = max(0.0, raw_hco3 - target_hco3) / 61.02  # meq/L
    a = ACIDS[acid]
    acid_dose = eq_destroyed / a["eq_per_mol"] * a["mw"] / a["strength"]
    anion_added = eq_destroyed / a["eq_per_mol"] * a["anion_mw"] if a["anion"] == "SO4" else eq_destroyed * a["anion_mw"]
    return target_hco3, anion_added, acid_dose


def apply_acid(feed_ions, feed_ph, target_ph, temp_c, acid):
    """Treated-feed analysis after acid. CO2 recalculated at the treated pH (includes acid CO2)."""
    adj_hco3, anion_add, dose = calculate_acid_chemistry(feed_ph, target_ph, feed_ions.get('HCO3', 0.0), temp_c, acid,
                                                         ions=feed_ions)
    out = dict(feed_ions)
    out['HCO3'] = adj_hco3
    if dose > 0:
        out['CO3'] = 0.0          # carbonate alkalinity is folded into HCO3 (as alkalinity) after acid  [C1]
    an = ACIDS[acid]["anion"]
    out[an] = out.get(an, 0.0) + anion_add
    ph = min(target_ph, feed_ph)
    out['CO2'] = co2_from_alkalinity(adj_hco3, ph, temp_c, ions=out)
    return out, dose


def stream_concentrations(feed_ions, recovery_pct, rejection_pct):
    """Exact mass balance with salt passage  [M7].
    Permeate = SP x average feed-side concentration (log-mean CF); concentrate by mass balance.
    Dissolved CO2 passes the membrane (permeate = concentrate = feed)."""
    Y = recovery_pct / 100.0
    sp = 1.0 - rejection_pct / 100.0
    cf_avg = math.log(1.0 / (1.0 - Y)) / Y
    perm, conc = {}, {}
    for k, v in feed_ions.items():
        if k in GASES:
            perm[k] = conc[k] = v
            continue
        perm[k] = sp * v * cf_avg
        conc[k] = (v - Y * perm[k]) / (1.0 - Y)
    cf = (1.0 - Y * sp * cf_avg) / (1.0 - Y)
    return perm, conc, cf


def speciate(ions, temp_c, max_iter=200):
    """Free-ion molarities with ion pairing and Davies activity coefficients  [M2].
    Returns dict(free, total, pairs, I, log_gamma(z))."""
    total = {}
    for ion, val in ions.items():
        p = ION_PROPS.get(ion)
        if p and p['z'] != 0 and val > 0:
            total[ion] = val / 1000.0 / p['mw']
    pairs = []
    for c, a, logk, dh, zp in ION_PAIRS:
        if c in total and a in total:
            pairs.append((c, a, 10 ** vant_hoff(logk, dh, temp_c), zp))
    free = dict(total)
    I = 0.5 * sum(m * ION_PROPS[i]['z'] ** 2 for i, m in total.items())
    pair_conc = {}
    for _ in range(max_iter):
        lg = {z: davies_log_gamma(z, I, temp_c) for z in (0, 1, 2, 3)}
        kc = [(c, a, K * 10 ** (lg[abs(ION_PROPS[c]['z'])] + lg[abs(ION_PROPS[a]['z'])] - lg[abs(zp)]), zp)
              for c, a, K, zp in pairs]
        new_free = {}
        for ion, tot in total.items():
            s = 1.0
            for c, a, k, _zp in kc:
                if ion == c:
                    s += k * free[a]
                elif ion == a:
                    s += k * free[c]
            new_free[ion] = tot / s
        delta = max((abs(new_free[i] - free[i]) / total[i] for i in total), default=0.0)
        free = {i: 0.5 * free[i] + 0.5 * new_free[i] for i in total}
        pair_conc = {(c, a): k * free[c] * free[a] for c, a, k, _zp in kc}
        zmap = {(c, a): zp for c, a, _k, zp in kc}
        I_new = 0.5 * (sum(m * ION_PROPS[i]['z'] ** 2 for i, m in free.items())
                       + sum(m * zmap[p] ** 2 for p, m in pair_conc.items()))
        if abs(I_new - I) < 1e-12 and delta < 1e-9:
            I = I_new
            break
        I = I_new
    return {"free": free, "total": total, "pairs": pair_conc, "I": I,
            "log_gamma": lambda z: davies_log_gamma(z, I, temp_c)}


def calculate_scaling_indices(pH, temp_c, ions):
    """Scaling indices for one stream.
    Keys kept from v1 where possible: LSI, SDSI, CaCO3, CaSO4, BaSO4, SrSO4, CaF2, Si(OH)4, SiO2
    (positive SI, 0 when undersaturated - used by the heuristic dose model), Ratio_* (IAP/Ksp),
    IAP_*, Ksp_*, Ionic_Strength. LSI/SDSI/CaCO3 are None when Ca or HCO3 is zero  [M3]."""
    sp = speciate(ions, temp_c)
    I = sp["I"]
    lg = sp["log_gamma"]
    tot, free = sp["total"], sp["free"]
    res = {"Ionic_Strength": round(I, 4), "Ionic_Strength_raw": I}

    # --- CaCO3: classic Langelier with total Ca and total alkalinity (HCO3 + 2 CO3, eq/L)  [D5] ----
    pK1, pK2, pKs = carbonate_constants(temp_c)
    m_ca, m_hco3 = tot.get('Ca', 0.0), tot.get('HCO3', 0.0) + 2.0 * tot.get('CO3', 0.0)
    if m_ca > 0 and m_hco3 > 0:
        pHs = pK2 - pKs - math.log10(m_ca) - math.log10(m_hco3) - lg(2) - lg(1)
        lsi = pH - pHs
        sqI = math.sqrt(I)
        k_sd = pK2 - pKs + (2.5 * sqI / (1 + 1.5 * sqI))
        sdsi = pH - (-math.log10(m_ca) - math.log10(m_hco3) + k_sd)
        res.update({"LSI": round(lsi, 3), "SDSI": round(sdsi, 3), "CaCO3": round(lsi, 3)})
    else:
        res.update({"LSI": None, "SDSI": None, "CaCO3": None})

    # --- Sparingly soluble salts on free-ion activities  [M1][M2][M8] -----------------------
    for salt, d in MINERALS.items():
        ksp = 10 ** mineral_logk(salt, temp_c)
        mc, ma = free.get(d["cat"], 0.0), free.get(d["an"], 0.0)
        if mc > 0 and ma > 0:
            zc, za = abs(ION_PROPS[d["cat"]]['z']), abs(ION_PROPS[d["an"]]['z'])
            iap = (10 ** lg(zc) * mc) * (10 ** lg(za) * ma) ** d["n"]
        else:
            iap = 0.0
        ratio = iap / ksp
        res[f"IAP_{salt}"] = iap
        res[f"Ksp_{salt}"] = ksp
        res[f"Ratio_{salt}"] = ratio
        res[f"SIlog_{salt}"] = math.log10(ratio) if ratio > 0 else None
        res[salt] = round(math.log10(ratio), 3) if ratio > 1.0 else 0.0

    # --- Amorphous silica  [M4] ------------------------------------------------------------
    limit = silica_solubility_mgL(temp_c, pH)
    sio2 = ions.get('SiO2', 0.0)
    r_si = sio2 / limit if limit > 0 else 0.0
    res.update({"SiO2_limit_mgL": limit, "Ratio_SiOH4": r_si,
                "Si(OH)4": round(math.log10(r_si), 3) if r_si > 1.0 else 0.0})
    res["SiO2"] = res["Si(OH)4"]
    res["CO2_calc_mgL"] = co2_from_alkalinity(ions.get('HCO3', 0.0), pH, temp_c, ions=ions)  # [C1]
    res["_speciation"] = sp
    res["_pH"] = pH
    res["_temp"] = temp_c
    return res


def governing_index(conc_tds):
    """LSI for brackish concentrates, S&DSI above 10,000 mg/L  [M9]."""
    return "SDSI" if conc_tds > SDSI_TDS_THRESHOLD else "LSI"


def precipitable_mass_mgL(salt, ions, indices):
    """Worst-case mass (mg/L) that would precipitate to reach equilibrium  [M13].
    Sulfates/CaF2: solved on free ions with constant free fractions and activity coefficients.
    CaCO3: closed-system Langelier equilibrium (alkalinity consumed, CO2 released, pH falls).
    Silica: concentration above the corrected solubility."""
    sp = indices["_speciation"]
    lg = sp["log_gamma"]
    temp_c = indices["_temp"]
    if salt == "Si(OH)4":
        return max(0.0, ions.get('SiO2', 0.0) - indices["SiO2_limit_mgL"])
    if salt == "CaCO3":
        # Closed system: Ca2+ + 2 HCO3- -> CaCO3 + CO2 + H2O. Precipitation consumes alkalinity and
        # releases CO2, so the pH falls as it proceeds; solve for the amount x that brings LSI to 0.
        if indices.get("LSI") is None or indices["LSI"] <= 0:
            return 0.0
        pK1, pK2, pKs = carbonate_constants(temp_c)
        ca = sp["total"]['Ca']
        t_hco3 = sp["total"].get('HCO3', 0.0)
        hco3 = t_hco3 + 2.0 * sp["total"].get('CO3', 0.0)          # total alkalinity, eq/L  [D5]
        g1, g2 = lg(1), lg(2)
        adj = (math.log10(sp["free"]['HCO3'] / t_hco3) if t_hco3 > 0 else 0.0) + g1   # bicarbonate activity  [C1]
        co2 = hco3 * 10 ** (adj + pK1 - indices["_pH"])          # CO2 consistent with the stream pH

        def lsi(x):
            c, h, d = ca - x, hco3 - 2 * x, co2 + x
            if c <= 0 or h <= 0:
                return -99.0
            ph = pK1 + math.log10(h) + adj - math.log10(d)
            return ph - (pK2 - pKs - math.log10(c) - math.log10(h) - g2 - g1)
        lo, hi = 0.0, min(ca, hco3 / 2.0)
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if lsi(mid) > 0:
                lo = mid
            else:
                hi = mid
        return lo * 100.09 * 1000.0
    d = MINERALS[salt]
    if indices.get(f"Ratio_{salt}", 0.0) <= 1.0:
        return 0.0
    tc, ta = sp["total"].get(d["cat"], 0.0), sp["total"].get(d["an"], 0.0)
    fc, fa = sp["free"][d["cat"]] / tc, sp["free"][d["an"]] / ta
    zc, za = abs(ION_PROPS[d["cat"]]['z']), abs(ION_PROPS[d["an"]]['z'])
    ksp = indices[f"Ksp_{salt}"]
    gc, ga = 10 ** lg(zc), 10 ** lg(za)
    n = d["n"]

    def f(x):  # IAP(x) - Ksp, monotone decreasing in x
        return gc * fc * (tc - x) * (ga * fa * (ta - n * x)) ** n - ksp
    lo, hi = 0.0, min(tc, ta / n)
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return lo * d["fw"] * 1000.0


def precipitable_mass_table(conc_ions, indices, conc_flow_m3h):
    rows = []
    for salt in ["CaCO3", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4"]:
        mgL = precipitable_mass_mgL(salt, conc_ions, indices)
        rows.append({"Salt": salt, "mg/L": mgL, "kg/day": mgL * conc_flow_m3h * 24.0 / 1000.0})
    return rows


def active_recipe(recipe):
    """Sheet '% active' (phosphonates as PO4) -> fraction of active ACID per mg/L of product  [C4]."""
    return {ing: pct * PO4_TO_ACID.get(ing, 1.0) for ing, pct in recipe.items()}


def calcium_tolerance_factor(ingredient, ca_conc_mgL, conc_ph):
    """Effectiveness multiplier (0-1) for calcium-sensitive raw materials  [C3]. PLACEHOLDER thresholds."""
    t = CALCIUM_TOLERANCE_MGL.get(ingredient)
    if t is None or ca_conc_mgL <= 0:
        return 1.0
    t_ph = t * 2.0 ** (8.0 - conc_ph)
    return min(1.0, t_ph / ca_conc_mgL)


def _tolerance(recipe, ca_conc_mgL, conc_ph):
    return {ing: calcium_tolerance_factor(ing, ca_conc_mgL, conc_ph) for ing in recipe}


_LSI_KEYS = ("LSI", "SDSI", "CaCO3")


def _dose_constant(recipe_acid, salt, dose_ppm, tol):
    return dose_ppm * sum(pct * K_FACTORS.get(ing, {}).get(salt, 0.0) * tol.get(ing, 1.0)
                          for ing, pct in recipe_acid.items())


def _is_pure_polymer(recipe):
    return all(p in POLYMERS + ["smbs"] for p in recipe)


def calculate_effective_scaling(raw_data, recipe, dose_ppm, ca_conc_mgL=0.0, conc_ph=8.0):
    """Heuristic 'effective SI' after antiscalant - the k-factor model WITHOUT the product ceiling.
    Used for the Project X grid; product selection uses product_capacity()  [C2].
    v2.1: acid basis [C4], calcium tolerance [C3], 0.25 mixed-salt penalty removed [C3]."""
    effective = dict(raw_data)
    if not recipe:
        return effective
    rec = active_recipe(recipe)
    tol = _tolerance(recipe, ca_conc_mgL, conc_ph)
    pure_polymer = _is_pure_polymer(recipe)
    for salt in _KF_SALTS:
        raw_si = effective.get(salt)
        if raw_si is None or raw_si <= 0:
            continue
        decay = math.exp(-_dose_constant(rec, salt, dose_ppm, tol) / (raw_si ** 0.5))
        if pure_polymer and salt in _LSI_KEYS:
            decay = max(decay, 0.40)  # polymer-only products: LSI ceiling ~1.25
        effective[salt] = round(raw_si * decay, 3)
    return effective


def product_capacity(product, recipe, salt, dose_ppm, ca_conc_mgL=0.0, conc_ph=8.0, limits_table=None):
    """Highest concentrate index the product can control at this dose  [C2].
    salt: "LSI"/"SDSI" (index), "CaSO4", "BaSO4", "SrSO4", "CaF2" or "Si(OH)4" (log10 saturation ratio).
    1) k-factor model: largest raw SI whose effective SI stays at or below the acceptance threshold
       (0.5 for LSI/S&DSI, 0.021 for salts);
    2) bounded by the product maximum limit with a smooth ceiling (soft minimum):
       capacity / (1 + (capacity / cap)^n)^(1/n), n = CAPACITY_SHARPNESS.
       Well below the limit this equals the k-factor result; near the limit it levels off at the limit."""
    lim = (limits_table or PRODUCT_LIMITS).get(product, DEFAULT_PRODUCT_LIMITS)
    if salt in _LSI_KEYS:
        cap, thr, kf_salt = lim["LSI"], LSI_SAFE_LIMIT, salt if salt in K_FACTORS["hedp"] else "LSI"
    elif salt in ("CaSO4", "BaSO4", "SrSO4", "CaF2"):        # [D9]
        cap, thr, kf_salt = math.log10(lim[salt]), SALT_SAFE_SI, salt
    else:
        cap, thr, kf_salt = math.log10(lim["SiO2"]), SALT_SAFE_SI, "Si(OH)4"
    rec = active_recipe(recipe)
    K = _dose_constant(rec, kf_salt, dose_ppm, _tolerance(recipe, ca_conc_mgL, conc_ph))
    floor = _is_pure_polymer(recipe) and salt in _LSI_KEYS

    def eff(si):
        d = math.exp(-K / math.sqrt(si))
        return si * (max(d, 0.40) if floor else d)
    lo, hi = 0.0, 50.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if eff(mid) <= thr:
            lo = mid
        else:
            hi = mid
    if cap <= 0:
        return 0.0
    n = CAPACITY_SHARPNESS
    return lo / (1.0 + (lo / cap) ** n) ** (1.0 / n)


def check_product_limits(product, conc_indices, gov_key, limits_table=None):
    """Compare concentrate values with the product maximum limits  [M11][M12].
    Returns list of (parameter, value, limit, ok)."""
    lim = (limits_table or PRODUCT_LIMITS).get(product, DEFAULT_PRODUCT_LIMITS)
    rows = []
    for key, ratio_key in LIMIT_KEYS:
        if key == "LSI":
            val = conc_indices.get(gov_key)
            if val is None:
                continue
            rows.append((gov_key, val, lim["LSI"], val <= lim["LSI"]))
        else:
            val = conc_indices.get(ratio_key, 0.0)
            rows.append((key, val, lim[key], val <= lim[key]))
    return rows


_CAPACITY_SALTS = ("BaSO4", "SrSO4", "CaF2")


def run_expert_simulation(conc_indices, conc_ions, formulations, gov_key="LSI", prices=None, sg=None):
    """Find the lowest viable dose for each product.
    Returns (successes, rejections). successes are sorted by cost/m3 when every price is known,
    otherwise by required dose, then catalogue order  [M14]."""
    prices = prices or PRODUCT_PRICE_PER_KG
    successes, rejections = [], []
    gov_val = conc_indices.get(gov_key)
    names = [p for p in CATALOG_ORDER if p in formulations] + [p for p in formulations if p not in CATALOG_ORDER]
    caso4_mass = precipitable_mass_mgL("CaSO4", conc_ions, conc_indices)
    sio2_mass = precipitable_mass_mgL("Si(OH)4", conc_ions, conc_indices)
    doses = [MIN_DOSE_PPM + i * DOSE_STEP_PPM for i in range(int((MAX_DOSE_PPM - MIN_DOSE_PPM) / DOSE_STEP_PPM) + 1)]
    ca_conc = conc_ions.get('Ca', 0.0)
    conc_ph = conc_indices.get("_pH", 8.0)
    for prod in names:
        recipe = formulations[prod]
        over = [(p, v, l) for p, v, l, ok in check_product_limits(prod, conc_indices, gov_key) if not ok]
        if over:
            rejections.append({"Product": prod, "Blocking": [p for p, _v, _l in over],
                               "Reason": "Exceeds product limits: " + "; ".join(f"{p} {v:.2f} > max {l:g}" for p, v, l in over)})
            continue
        has_polymer = any(p in recipe for p in POLYMERS)
        if not has_polymer and gov_val is not None and gov_val > 2.5:
            rejections.append({"Product": prod, "Blocking": [gov_key],
                               "Reason": "Phosphonate-only product at index > 2.5 (calcium phosphonate risk)"})
            continue
        found = None
        for dose in doses:
            # Bounded product capacity at this dose  [C2]; upper limits only  [B1]
            if gov_val is not None and gov_val > product_capacity(prod, recipe, gov_key, dose, ca_conc, conc_ph):
                continue
            ok = True
            for salt, raw_mass in (("CaSO4", caso4_mass), ("Si(OH)4", sio2_mass)):
                raw_si = conc_indices.get(salt, 0)
                if raw_si <= 0:
                    continue
                cap_si = product_capacity(prod, recipe, salt, dose, ca_conc, conc_ph)
                if raw_si > cap_si:
                    residual = raw_mass * (raw_si - cap_si) / raw_si   # uncontrolled share of the excess
                    if residual > 0.5:
                        ok = False
                        break
            if ok:   # BaSO4 / SrSO4 / CaF2 judged on saturation against the capacity at this dose  [M12][D9]
                for salt in _CAPACITY_SALTS:
                    r = conc_indices[f"Ratio_{salt}"]
                    if r > 1.0 and math.log10(r) > product_capacity(prod, recipe, salt, dose, ca_conc, conc_ph):
                        ok = False
                        break
            if ok:
                found = dose
                break
        if found is None:
            blocking, detail = [], []
            if gov_val is not None:
                c = product_capacity(prod, recipe, gov_key, MAX_DOSE_PPM, ca_conc, conc_ph)
                if gov_val > c:
                    blocking.append(gov_key)
                    detail.append(f"{gov_key} {gov_val:.2f} > capacity {c:.2f}")
            for salt, raw_mass in (("CaSO4", caso4_mass), ("Si(OH)4", sio2_mass)):
                raw_si = conc_indices.get(salt, 0)
                if raw_si > 0:
                    c = product_capacity(prod, recipe, salt, MAX_DOSE_PPM, ca_conc, conc_ph)
                    if raw_si > c and raw_mass * (raw_si - c) / raw_si > 0.5:
                        blocking.append(salt)
                        detail.append(f"{salt} ratio {10 ** raw_si:.2f} > capacity {10 ** c:.2f}")
            for salt in _CAPACITY_SALTS:
                r = conc_indices[f"Ratio_{salt}"]
                if r > 1.0:
                    c = product_capacity(prod, recipe, salt, MAX_DOSE_PPM, ca_conc, conc_ph)
                    if math.log10(r) > c:
                        blocking.append(salt)
                        detail.append(f"{salt} ratio {r:.2f} > capacity {10 ** c:.2f}")
            rejections.append({"Product": prod, "Blocking": blocking,
                               "Reason": f"Needs more than {MAX_DOSE_PPM:g} ppm: at {MAX_DOSE_PPM:g} ppm " + "; ".join(detail)})
            continue
        dose = found
        row = {"Product": prod, "Required Dose (ppm)": dose,
               f"{gov_key} capacity at dose": (round(product_capacity(prod, recipe, gov_key, dose, ca_conc, conc_ph), 2)
                                               if gov_val is not None else None),
               "Cost (Rs/m3 feed)": None}
        price = prices.get(prod)
        if price:
            row["Cost (Rs/m3 feed)"] = round(dose / 1000.0 * price, 3)  # mg/L = g/m3
        successes.append(row)
    all_priced = successes and all(r["Cost (Rs/m3 feed)"] is not None for r in successes)
    order = {p: i for i, p in enumerate(names)}
    if all_priced:
        successes.sort(key=lambda r: (r["Cost (Rs/m3 feed)"], order[r["Product"]]))
    else:
        successes.sort(key=lambda r: (r["Required Dose (ppm)"], order[r["Product"]]))
    return successes, rejections


def optimise_acid(feed_ions, feed_ph, temp_c, recovery_pct, rejection_pct, acid, target_index, formulations=None):
    """Lowest acid dose that brings the governing concentrate index to <= target  [M15], and - when no
    antiscalant can control the concentrate at that point only because of the CaCO3 index - continues
    lowering the pH until one can  [C2]. Acid is not added for silica, BaSO4 etc., which it cannot fix.
    Returns dict(treated_ph, dose, reachable, caso4_warning, beyond_target)."""
    formulations = formulations or FORMULATIONS

    def selection_state(idx, conc, gov):
        # (any viable product, could more acid help = some product blocked only by the CaCO3 index)
        succ, rej = run_expert_simulation(idx, conc, formulations, gov)
        return bool(succ), any(r.get("Blocking") and set(r["Blocking"]) <= {gov} for r in rej)
    def evaluate(ph):
        treated, dose = apply_acid(feed_ions, feed_ph, ph, temp_c, acid)
        _p, conc, cf = stream_concentrations(treated, recovery_pct, rejection_pct)
        idx = calculate_scaling_indices(concentrate_ph(ph, treated, conc, cf, temp_c), temp_c, conc)
        return treated, dose, idx, conc
    _t, _d, idx0, conc0 = evaluate(feed_ph)
    gov = governing_index(calc_tds(conc0))
    base_caso4 = idx0["Ratio_CaSO4"]
    if idx0.get(gov) is None:
        return {"treated_ph": feed_ph, "dose": 0.0, "reachable": True, "caso4_warning": False, "beyond_target": False}
    def result(ph, dose, idx, beyond):
        c = idx["Ratio_CaSO4"]
        warn = ACIDS[acid]["anion"] == "SO4" and c > 1.0 and c > 1.1 * base_caso4
        return {"treated_ph": ph, "dose": dose, "reachable": True, "caso4_warning": warn, "beyond_target": beyond}

    ph, dose, idx, conc = feed_ph, 0.0, idx0, conc0
    first = None                       # least acid that meets the index target
    while True:
        if idx.get(gov) is not None and idx[gov] <= target_index:
            if first is None:
                first = (ph, dose, idx)
            viable, acid_can_help = selection_state(idx, conc, gov)
            if viable:
                return result(ph, dose, idx, beyond=ph < first[0])
            if not acid_can_help:      # silica / BaSO4 / limits that acid cannot fix: use the least acid
                return result(*first, beyond=False)
        if ph <= ACID_PH_FLOOR + 1e-9:
            break
        ph = round(ph - 0.05, 2)
        _t, dose, idx, conc = evaluate(ph)
    if first is not None:              # no product even at the pH floor: use the least acid meeting the target
        return result(*first, beyond=False)
    return {"treated_ph": feed_ph, "dose": 0.0, "reachable": False, "caso4_warning": False, "beyond_target": False}


def run_projection(raw_ions, feed_flow, temp_c, recovery_pct, rejection_pct, feed_ph, perm_ph=None,
                   auto_acid=True, manual_ph=None, acid="H2SO4 (98%)", target_index=2.5,
                   auto_balance=True, formulations=None):
    """Complete projection without any UI. Returns a dict with every intermediate result.
    This is the function a web backend (e.g. Chembond Flux) should call.
    perm_ph is accepted for backward compatibility and ignored: the permeate pH is calculated  [D6]."""
    formulations = formulations or FORMULATIONS
    errors = validate_inputs(raw_ions, feed_flow, temp_c, recovery_pct, rejection_pct, feed_ph,
                             None if auto_acid else manual_ph)
    out = {"errors": errors, "warnings": [], "engine_version": ENGINE_VERSION}
    if errors:
        return out
    est_conc_tds = calc_tds(raw_ions) / (1.0 - recovery_pct / 100.0)          # [D7]
    if est_conc_tds > MAX_CONC_TDS:
        errors.append(f"The concentrate would be about {est_conc_tds:,.0f} mg/L TDS, above the {MAX_CONC_TDS:,.0f} mg/L "
                      "range of the model. Check the analysis units, or lower the recovery.")
        return out
    try:
        return _projection(out, raw_ions, feed_flow, temp_c, recovery_pct, rejection_pct, feed_ph, auto_acid,
                           manual_ph, acid, target_index, auto_balance, formulations)
    except (OverflowError, ZeroDivisionError, ValueError):   # numerical safety net  [D7]
        return {"errors": ["This water is outside the range of the model (the calculation did not converge). "
                           "Check the analysis units, or lower the recovery."],
                "warnings": [], "engine_version": ENGINE_VERSION}


def _projection(out, raw_ions, feed_flow, temp_c, recovery_pct, rejection_pct, feed_ph, auto_acid, manual_ph, acid,
                target_index, auto_balance, formulations):
    cat, an, err = ion_balance(raw_ions)
    out["balance_entered"] = {"cations_meq": cat, "anions_meq": an, "error_pct": err}
    ions = dict(raw_ions)
    out["balance_adjustment"] = "not applied"
    if auto_balance and abs(err) > 0.01:
        ions, out["balance_adjustment"] = balance_ions(ions)
    if abs(err) > 10.0:
        out["warnings"].append(f"Entered analysis is {err:.1f}% out of ion balance - check the lab analysis before relying on results.")
    co2_calc = co2_from_alkalinity(ions.get('HCO3', 0.0), feed_ph, temp_c, ions=ions)
    out["co2_entered"], out["co2_calc"] = ions.get('CO2', 0.0), co2_calc
    if abs(co2_calc - ions.get('CO2', 0.0)) > max(2.0, 0.5 * co2_calc):
        out["warnings"].append(f"Entered CO2 ({ions.get('CO2', 0.0):.1f} mg/L) is inconsistent with pH and alkalinity "
                               f"(calculated {co2_calc:.1f} mg/L); the calculated value is used.")
    ions['CO2'] = co2_calc
    out["feed_ions"] = ions

    if auto_acid:
        opt = optimise_acid(ions, feed_ph, temp_c, recovery_pct, rejection_pct, acid, target_index, formulations)
        treated_ph = opt["treated_ph"]
        if not opt["reachable"]:
            out["warnings"].append(f"Auto-acid could not reach the index target of {target_index} above pH {ACID_PH_FLOOR} - no acid applied. "
                                   "Consider lower recovery, softening, or manual pH.")
        if opt.get("beyond_target"):
            out["warnings"].append(f"Acid was increased beyond the index target of {target_index} (treated pH "
                                   f"{opt['treated_ph']:.2f}) because no antiscalant could control the concentrate's CaCO3 "
                                   "index at the target.")
    else:
        treated_ph = manual_ph
        if manual_ph > feed_ph:  # [B10]
            out["warnings"].append("Adjusted pH is above the raw pH; caustic dosing is not modelled - raw pH used.")
            treated_ph = feed_ph
    treated, acid_dose = apply_acid(ions, feed_ph, treated_ph, temp_c, acid)
    out.update({"treated_ph": treated_ph, "acid_dose_ppm": acid_dose, "acid": acid, "treated_ions": treated})

    raw_perm, raw_conc, cf = stream_concentrations(ions, recovery_pct, rejection_pct)
    perm, conc, _cf = stream_concentrations(treated, recovery_pct, rejection_pct)
    raw_conc_ph = concentrate_ph(feed_ph, ions, raw_conc, cf, temp_c)          # [C1]
    conc_ph = concentrate_ph(treated_ph, treated, conc, cf, temp_c)
    out.update({"cf": cf, "perm_ions": perm, "raw_conc_ions": raw_conc, "conc_ions": conc,
                "raw_conc_ph": raw_conc_ph, "conc_ph": conc_ph,
                "conc_flow_m3h": feed_flow * (1 - recovery_pct / 100.0)})
    out["idx_feed"] = calculate_scaling_indices(feed_ph, temp_c, ions)
    out["idx_treated"] = calculate_scaling_indices(treated_ph, temp_c, treated)
    out["perm_ph"] = perm_ph = permeate_ph(perm, temp_c)                        # calculated  [D6]
    out["idx_perm"] = calculate_scaling_indices(perm_ph, temp_c, perm)
    out["idx_raw_conc"] = idx_raw = calculate_scaling_indices(raw_conc_ph, temp_c, raw_conc)
    out["idx_conc"] = idx = calculate_scaling_indices(conc_ph, temp_c, conc)
    out["gov_key"] = gov = governing_index(calc_tds(conc))
    if ACIDS[acid]["anion"] == "SO4" and acid_dose > 0:                          # auto and manual  [D3]
        g0, g1 = idx_raw["Ratio_CaSO4"], idx["Ratio_CaSO4"]
        if g1 > 1.0 and g1 > g0 + 0.005:
            out["warnings"].append(f"H2SO4 dosing raises the concentrate CaSO4 (gypsum) saturation from {g0:.2f} to "
                                   f"{g1:.2f} times saturation - consider HCl, which does not add sulfate.")
    if idx["Ionic_Strength_raw"] > DAVIES_MAX_I:
        out["warnings"].append(f"Concentrate ionic strength {idx['Ionic_Strength_raw']:.2f} M exceeds the Davies model range "
                               f"({DAVIES_MAX_I} M); results are indicative only (use a Pitzer model for SWRO).")
    if conc_ph > 8.5 and conc.get('SiO2', 0) > 20 and (conc.get('Mg', 0) > 0 or conc.get('Fe', 0) > 0):  # [M5]
        out["warnings"].append("Concentrate pH > 8.5 with silica present: magnesium/iron silicate fouling is possible. "
                               "This is not quantified by the model.")
    out["feal_advisory"] = ions.get('Fe', 0) > 0.05 or ions.get('Al', 0) > 0.05  # feed basis  [M10]
    out["precip"] = precipitable_mass_table(conc, idx, out["conc_flow_m3h"])
    out["precip_raw"] = precipitable_mass_table(raw_conc, idx_raw, out["conc_flow_m3h"])   # before treatment  [D2]
    out["successes"], out["rejections"] = run_expert_simulation(idx, conc, formulations, gov)
    return out


def _join(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def required_dose_for(proj, product, recipe=None):
    """Lowest dose (mg/L) at which the model projects full control of this concentrate by `product`, or None when
    it cannot within MIN_DOSE_PPM-MAX_DOSE_PPM  [D1]. Products already ranked by run_projection() are read from
    its result; any other product (e.g. a custom blend) is evaluated from its recipe."""
    for row in proj.get("successes", []):
        if row["Product"] == product:
            return row["Required Dose (ppm)"]
    if not recipe or any(r["Product"] == product for r in proj.get("rejections", [])):
        return None
    succ, _rej = run_expert_simulation(proj["idx_conc"], proj["conc_ions"], {product: recipe}, proj["gov_key"])
    return succ[0]["Required Dose (ppm)"] if succ else None


def summary_text(proj, product, dose, recovery_pct, recipe=None):
    """Executive summary generated from the results  [B3]. The product sentence follows what the model
    actually verified at the specified dose  [D1]."""
    idx = proj["idx_conc"]
    gov = proj["gov_key"]
    risks = []
    if idx.get(gov) is not None and idx[gov] > 0:
        risks.append(f"calcium carbonate ({gov} {idx[gov]:.2f})")
    for salt in ["CaSO4", "BaSO4", "SrSO4", "CaF2"]:
        r = idx[f"Ratio_{salt}"]
        if r > 1.0:
            risks.append(f"{salt} ({r:.2f}x saturation)")
    if idx["Ratio_SiOH4"] > 1.0:
        risks.append(f"amorphous silica ({idx['Ratio_SiOH4']:.2f}x solubility)")
    acid_txt = (f" after {proj['acid']} dosing of {proj['acid_dose_ppm']:.1f} mg/L (treated pH {proj['treated_ph']:.2f})"
                if proj["acid_dose_ppm"] > 0 else "")
    if risks:
        risk_txt = ("Based on the supplied water analysis, the projected concentrate at "
                    f"{recovery_pct:.0f}% recovery{acid_txt} is supersaturated with respect to " + _join(risks) + ".")
    else:
        risk_txt = ("Based on the supplied water analysis, the projected concentrate at "
                    f"{recovery_pct:.0f}% recovery{acid_txt} is not supersaturated with respect to the salts evaluated; "
                    "scaling potential is low and antiscalant is recommended as a precaution.")
    required = required_dose_for(proj, product, recipe)
    if required is not None and dose >= required - 1e-9:
        dose_txt = (f" The model projects that {product} at {dose:g} mg/L (product, on feed flow) keeps the "
                    "concentrate within the product's limits.")
    elif required is not None:
        dose_txt = (f" {product} is specified at {dose:g} mg/L (product, on feed flow), below the {required:g} mg/L at "
                    "which the model projects full scale control; the specified dose is based on Chembond's "
                    "site-specific assessment.")
    else:
        dose_txt = (f" {product} is specified at {dose:g} mg/L (product, on feed flow). The model does not project full "
                    f"scale control by this product for this water within {MIN_DOSE_PPM:g}-{MAX_DOSE_PPM:g} mg/L; the "
                    "specification is based on Chembond's site-specific assessment.")
    return (risk_txt + dose_txt + " This is a projection based on the stated assumptions and should be confirmed by "
            "site monitoring (normalised permeate flow, differential pressure and salt passage).")


# ---- Before vs after treatment (original report charts)  [D2] -------------------------------------
COMPARISON_KEYS = ["LSI", "SDSI", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4"]
_RATIO_KEYS = {"CaSO4": "Ratio_CaSO4", "BaSO4": "Ratio_BaSO4", "SrSO4": "Ratio_SrSO4", "CaF2": "Ratio_CaF2",
               "Si(OH)4": "Ratio_SiOH4"}
MASS_SALTS = ["CaCO3", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4"]
CURVE_DOSES = [i * DOSE_STEP_PPM for i in range(int(round(MAX_DOSE_PPM / DOSE_STEP_PPM)) + 1)]   # 0-8 mg/L  [D12]
MASS_CAPTION = ("This graph evaluates the stoichiometry of the limiting reactants and the feed flow rate to determine the "
                "physical worst-case mass (kg/day) that could deposit in the membrane array. Values mapped to 0.0 "
                "indicate the antiscalant extended the induction time beyond the operational residence time of the vessel.")
SALT_SAFE_PCT = round((10 ** SALT_SAFE_SI - 1.0) * 100.0, 1)   # 5 %: saturation ratio 1.05


def _curve_value(key, v):
    """Curve values: below saturation is drawn at 0 = no scaling tendency (no negative saturation)  [D10]."""
    return None if v is None else max(0.0, v)


def display_index(v):
    """LSI / S&DSI as shown in reports and tables: a negative value (water below saturation) is shown as 0,
    meaning no scaling tendency  [D10]. The calculation itself keeps the signed value."""
    return None if v is None else max(0.0, v)


def _round_or_none(v, nd):
    return None if v is None else round(v, nd)


def _index_si(idx, key):
    """LSI / S&DSI, or log10 saturation ratio of a salt; None when not applicable."""
    if key in ("LSI", "SDSI"):
        return idx.get(key)
    r = idx[_RATIO_KEYS[key]]
    return math.log10(r) if r > 0 else None


def scaling_pct(key, si):
    """Original "Scaling Potential (%)": LSI / S&DSI x 100; salts (saturation ratio - 1) x 100; 0 if undersaturated."""
    if si is None:
        return 0.0
    return max(0.0, si * 100.0) if key in ("LSI", "SDSI") else max(0.0, (10 ** si - 1.0) * 100.0)


def safe_zone_pct(key):
    """Where product selection accepts the concentrate, on the % scale: LSI / S&DSI 0.5 -> 50 %, salts ratio 1.05 -> 5 %."""
    return LSI_SAFE_LIMIT * 100.0 if key in ("LSI", "SDSI") else SALT_SAFE_PCT


def effective_index(proj, product, recipe, key, dose):
    """Concentrate index left after `dose` mg/L of the product (the original "Effective Saturation Index")  [D12].
    The original k-factor decay, SI x exp(-K / sqrt(SI)), with K the decay constant that gives the product's bounded
    capacity at this dose (product_capacity). Diminishing returns: the first mg/L does the most, and the curve levels
    off as the product approaches its maximum limit. It reaches the safe level (LSI / S&DSI 0.5, salts 0.021)
    exactly where the product's capacity equals this water's index, i.e. at the dose product selection requires.
    Undersaturated values are returned as is."""
    ic = proj["idx_conc"]
    v = _index_si(ic, key)
    if v is None or v <= 0:
        return v
    ca, ph = proj["conc_ions"].get('Ca', 0.0), ic["_pH"]
    thr = LSI_SAFE_LIMIT if key in ("LSI", "SDSI") else SALT_SAFE_SI
    cap = product_capacity(product, recipe, key, dose, ca, ph)
    k = math.sqrt(cap) * math.log(cap / thr) if cap > thr else 0.0
    return v * math.exp(-k / math.sqrt(v))


PANEL_TITLES = {"index": "Calcium carbonate (LSI / S&DSI x 100)", "salts": "Other salts (% above saturation)"}
SAFE_LEGEND = (f"Safe zone (LSI / S&DSI {LSI_SAFE_LIMIT:g} or below; salts {SALT_SAFE_PCT:g} % or less above saturation)")


def safe_legend(panels):
    """Safe-zone legend text for the panels actually drawn."""
    parts = {"index": f"LSI / S&DSI {LSI_SAFE_LIMIT:g} or below", "salts": f"salts {SALT_SAFE_PCT:g} % or less above saturation"}
    return "Safe zone (" + "; ".join(parts[p["group"]] for p in panels) + ")"


def risk_colour(v, safe, top):
    """Bar colour by risk  [D11]: green inside the safe zone, then yellow -> red the further above it."""
    if v <= safe:
        return "#2ecc71"
    t = min(1.0, (v - safe) / max(top - safe, 1e-9))
    a, b = (241, 196, 15), (231, 76, 60)
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def axis_top(values, floor):
    """Top of a bar-chart axis  [D11]. When one bar is more than 3x the next, the axis is capped so the other bars
    and the safe zone stay readable; that bar is drawn cut, with its real value printed above it."""
    v = sorted((x for x in values if x is not None), reverse=True)
    second = max(v[1] if len(v) > 1 else 0.0, floor)
    if v and v[0] > 3.0 * second:
        return _nice_ceil(second * 1.6)
    return _nice_ceil(max(v[0] if v else 0.0, floor) * 1.18)


def _nice_ceil(x):
    """Round an axis top up to a tidy value (1, 1.2, 1.5, 2, 2.5, 3, 3.5, 4, 5, 6, 8 x 10^n)."""
    if x <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(x))
    return round(next(m * e for m in (1, 1.2, 1.5, 2, 2.5, 3, 3.5, 4, 5, 6, 8, 10) if m * e >= x - 1e-12), 6)


def split_panels(keys, series):
    """Two panels with their own scale  [D11]: calcium carbonate (LSI / S&DSI x 100, safe zone 50 %) and the other
    salts (% above saturation, safe zone 5 %). series: {name: values aligned with keys}."""
    panels = []
    for group, safe, floor in (("index", LSI_SAFE_LIMIT * 100.0, 60.0), ("salts", SALT_SAFE_PCT, 20.0)):
        ks = [k for k in keys if (k in ("LSI", "SDSI")) == (group == "index")]
        if not ks:
            continue
        vals = {name: [v[keys.index(k)] for k in ks] for name, v in series.items()}
        top = axis_top([x for vs in vals.values() for x in vs] + [safe], floor)
        panels.append({"group": group, "title": PANEL_TITLES[group], "keys": ks, "series": vals, "safe": safe,
                       "ymax": top})
    return panels


def baseline_potential(proj):
    """"Baseline Scaling Potential Before Antiscalant Addition (%)" - treated concentrate, before antiscalant."""
    ic = proj["idx_conc"]
    keys = [k for k in COMPARISON_KEYS if _index_si(ic, k) is not None]
    pct = [round(scaling_pct(k, _index_si(ic, k)), 2) for k in keys]
    panels = split_panels(keys, {"pct": pct})
    for p in panels:   # risk colours computed once, used by the report, the app and Flux
        p["colours"] = [risk_colour(v, p["safe"], p["ymax"]) for v in p["series"]["pct"]]
    return {"keys": keys, "pct": pct, "safe_pct": [safe_zone_pct(k) for k in keys], "safe_label": safe_legend(panels),
            "panels": panels}


def treatment_comparison(proj, product, recipe, dose):
    """Data for the original before-vs-after report  [D2]. "Before Treatment" = concentrate without acid or
    antiscalant; after = with the acid dosed and `product` at `dose` mg/L. Returns plain numbers only (no recipe),
    safe to send to a browser."""
    ic, raw = proj["idx_conc"], proj["idx_raw_conc"]
    keys = [k for k in COMPARISON_KEYS if _index_si(ic, k) is not None or _index_si(raw, k) is not None]
    before = {k: _index_si(raw, k) for k in keys}
    after = {k: effective_index(proj, product, recipe, k, dose) for k in keys}
    acid = proj["acid"].split()[0]
    after_label = (f"With {acid} + {product} ({dose:g} ppm)" if proj["acid_dose_ppm"] > 0
                   else f"With {product} ({dose:g} ppm)")

    def shown(k, v):  # table: index for LSI / S&DSI (0 = no scaling tendency), saturation ratio for salts
        if v is None:
            return None
        return round(display_index(v), 3) if k in ("LSI", "SDSI") else round(10 ** v, 3)

    gov = proj["gov_key"]
    m_before = {r["Salt"]: r["kg/day"] for r in proj["precip_raw"]}
    m_treated = {r["Salt"]: r["kg/day"] for r in proj["precip"]}
    m_after = []
    for s in MASS_SALTS:
        key, safe = (gov, LSI_SAFE_LIMIT) if s == "CaCO3" else (s, SALT_SAFE_SI)
        t_si = _index_si(ic, key)
        if t_si is None or t_si <= 0 or m_treated[s] <= 0:
            m_after.append(0.0)
            continue
        a = after.get(key) if key in after else effective_index(proj, product, recipe, key, dose)
        m_after.append(m_treated[s] * max(0.0, (a or 0.0) - safe) / t_si)   # uncontrolled share above the accepted level
    # curve: the governing CaCO3 index and the salts that are supersaturated (nothing to suppress otherwise)  [D12]
    curve_keys = [k for k in keys if (k == gov or k not in ("LSI", "SDSI")) and (_index_si(ic, k) or 0) > 0]
    before_pct = [round(scaling_pct(k, before[k]), 2) for k in keys]
    after_pct = [round(scaling_pct(k, after[k]), 2) for k in keys]
    panels = split_panels(keys, {"before": before_pct, "after": after_pct})
    return {
        "product": product, "dose": dose, "keys": keys,
        "before_label": "Before Treatment", "after_label": after_label,
        "before_pct": before_pct, "after_pct": after_pct,
        "panels": panels,                                                              # [D11]
        "safe_pct": [safe_zone_pct(k) for k in keys], "safe_label": safe_legend(panels),
        "table": [{"parameter": k, "before": shown(k, before[k]), "after": shown(k, after[k])} for k in keys],
        "mass_salts": MASS_SALTS,
        "mass_before": [round(m_before[s], 4) for s in MASS_SALTS],
        "mass_after": [round(v, 4) for v in m_after],
        "danger_kg_day": round(1.0 * proj["conc_flow_m3h"] * 24.0 / 1000.0, 4),   # 1 mg/L in the concentrate
        "mass_caption": MASS_CAPTION,
        "mass_ymax": axis_top([m_before[s] for s in MASS_SALTS] + m_after,
                              3.0 * proj["conc_flow_m3h"] * 24.0 / 1000.0),          # [D11]
        "curve_doses": CURVE_DOSES,
        "curve": [{"label": k, "values": [_round_or_none(_curve_value(k, effective_index(proj, product, recipe, k, d)), 3)
                                          for d in CURVE_DOSES]} for k in curve_keys],
        "lsi_safe": LSI_SAFE_LIMIT if any(k in ("LSI", "SDSI") for k in curve_keys) else None,   # [D10]
        "salt_safe": SALT_SAFE_SI,
    }


ASSUMPTIONS = [
    "Activity coefficients: Davies equation; ion pairing for the major sulfate, bicarbonate and fluoride complexes.",
    "Equilibrium constants: phreeqc.dat (25 C) with van 't Hoff temperature correction; carbonate constants per Harned/Plummer.",
    "Concentrate pH from the bicarbonate/CO2 equilibrium with activity corrections, assuming full CO2 passage (ASTM D4582 approach); "
    "LSI / S&DSI on total alkalinity (HCO3 + CO3).",
    "Mass balance includes salt passage; permeate from the log-mean feed-side concentration; permeate pH calculated from its "
    "alkalinity and the CO2 that passes the membrane.",
    "Amorphous silica solubility: Fournier & Rowe (1977) with pH correction (pKa 9.84).",
    "Antiscalant dose response: raw-material k-factor model (actives on acid basis), bounded by each product's maximum limit, "
    "with a calcium-tolerance correction for ATMP, HEDP, homopolymer, PMA and DETMPA.",
    "Before Treatment = concentrate without acid or antiscalant. Safe zone = the level product selection accepts after "
    "antiscalant: LSI / S&DSI 0.5; other salts saturation ratio 1.05. A negative LSI / S&DSI (water below saturation) is "
    "shown as 0 = no scaling tendency.",
    "Scaling suppression curve: effective saturation index = SI x exp(-K / sqrt(SI)) (k-factor model), with K set by the "
    "product's capacity at each dose; it reaches the safe level at the dose product selection requires.",
    "Precipitable mass is a worst-case equilibrium estimate; inhibition keeps salts in solution rather than removing them.",
    "Not valid for concentrate ionic strength above 0.5 M (seawater) without a Pitzer model.",
]
DISCLAIMER = ("This projection is based on the water analysis and operating data supplied and on the model assumptions "
              "listed. It is not a performance guarantee. Actual performance depends on feed variability, pre-treatment, "
              "operation and maintenance.")


def format_sci(val):
    """Scientific notation with a Unicode superscript exponent (display helper)."""
    if val == 0:
        return "0.00"
    base, exp = f"{val:.2e}".split('e')
    sup = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
    return f"{base} × 10{str(int(exp)).translate(sup)}"


# =====================================================================================
# 3. REPORT BUILDER (pure function)
# =====================================================================================

def _limit_label():
    """Column heading for product limits  [C5]."""
    return "Product max (placeholder)" if PRODUCT_LIMITS_ARE_PLACEHOLDERS else "Product max"


def _recipe_for(product, recipe=None):
    return recipe if recipe else FORMULATIONS.get(product)


_BEFORE, _AFTER, _SAFE = "#e74c3c", "#3498db", "#2ecc71"


def _style(ax):
    ax.grid(axis="y", color="#e6e6e6")
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)


def _draw_bars(ax, keys, series, top, fmt):
    """Grouped bars; a bar above the axis top is cut (white break mark) with its real value above it  [D11].
    series: list of (values, colour or list of colours)."""
    n = len(series)
    w = 0.8 / n
    for j, (vals, col) in enumerate(series):
        for i, v in enumerate(vals):
            x = i - 0.4 + w * (j + 0.5)
            shown = min(v, top * 0.97)
            ax.bar(x, shown, w * 0.92, color=col[i] if isinstance(col, list) else col, zorder=2)
            if v > top * 0.97:
                ax.plot([x - w * 0.46, x + w * 0.46], [top * 0.86, top * 0.89], color="white", lw=3, zorder=3)
                ax.text(x, top * 0.99, fmt(v), ha="center", va="bottom", fontsize=8, color="#333", fontweight="bold",
                        zorder=4, clip_on=False)
            else:
                ax.text(x, shown + top * 0.012, fmt(v), ha="center", fontsize=7.5, color="#333", zorder=4)
    ax.set_ylim(0, top)
    ax.set_xticks(range(len(keys)))
    ax.set_xticklabels(keys)
    _style(ax)


def _pct(v):
    return f"{v:.0f}%" if (v >= 1 or v == 0) else f"{v:.1f}%"


def _chart_png(kind, proj, comparison=None):
    """Report charts in memory with matplotlib, original titles and colours  [B6][D2]. Returns PNG bytes or None.
    kind: "baseline" (proj only) or "before_after", "mass", "curve" (need treatment_comparison()).
    Bar charts: calcium carbonate and the other salts in two panels with their own scale, the safe zone as a green
    band behind the bars, and a dominant bar cut with its value printed  [D11]."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
    except Exception:
        return None
    if kind != "baseline" and not comparison:
        return None
    if kind in ("baseline", "before_after"):
        data = baseline_potential(proj) if kind == "baseline" else comparison
        panels = data["panels"]
        fig, axes = plt.subplots(1, len(panels), figsize=(7.5, 3.6), dpi=150, squeeze=False,
                                 gridspec_kw={"width_ratios": [max(len(p["keys"]), 2) for p in panels]})
        for ax, p in zip(axes[0], panels):
            ax.axhspan(0, p["safe"], color=_SAFE, alpha=0.22, zorder=0)
            ax.axhline(p["safe"], color=_SAFE, lw=1.6, zorder=1)
            if kind == "baseline":
                series = [(p["series"]["pct"], p["colours"])]
            else:
                series = [(p["series"]["before"], _BEFORE), (p["series"]["after"], _AFTER)]
            _draw_bars(ax, p["keys"], series, p["ymax"], _pct)
            ax.set_title(p["title"], fontsize=8.5, pad=12)
        axes[0][0].set_ylabel("Scaling Potential (%)")
        safe_patch = Patch(facecolor=_SAFE, alpha=0.35, edgecolor=_SAFE)
        if kind == "baseline":
            fig.suptitle("Baseline Scaling Potential Before Antiscalant Addition (%)", fontsize=10.5)
            fig.legend(handles=[safe_patch], labels=[data["safe_label"]], loc="lower center", fontsize=7, frameon=False)
        else:
            fig.suptitle("Scaling Intensity Before vs After Treatment (%)", fontsize=10.5)
            fig.legend(handles=[Patch(color=_BEFORE), Patch(color=_AFTER), safe_patch],
                       labels=[data["before_label"], data["after_label"], data["safe_label"]], loc="lower center",
                       ncol=2, fontsize=7, frameon=False)
        fig.tight_layout(rect=(0, 0.13 if kind == "before_after" else 0.07, 1, 0.94))
    elif kind == "mass":
        c = comparison
        fig, ax = plt.subplots(figsize=(7.5, 3.4), dpi=150)
        _draw_bars(ax, c["mass_salts"], [(c["mass_before"], "#e67e22"), (c["mass_after"], "#27ae60")], c["mass_ymax"],
                   lambda v: f"{v:.2f}" if v < 10 else f"{v:.1f}")
        ax.axhline(c["danger_kg_day"], color="red", ls="--", lw=1.4, zorder=3)
        ax.legend(handles=[Patch(color="#e67e22"), Patch(color="#27ae60"), Line2D([0], [0], color="red", ls="--")],
                  labels=[c["before_label"], c["after_label"],
                          f"Dangerous Mass Threshold ({c['danger_kg_day']:.3f} kg/day = 1 mg/L)"],
                  fontsize=7, frameon=False, loc="upper right")
        ax.set_title("Worst-Case Precipitate Mass at Risk (kg/day)", fontsize=10.5, pad=14)
        ax.set_ylabel("Mass (kg/day)")
        fig.tight_layout()
    else:  # curve
        c = comparison
        fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=150)
        colors = {"LSI": "#e74c3c", "SDSI": "#3498db", "CaSO4": "#f1c40f", "BaSO4": "#9b59b6",
                  "SrSO4": "#1abc9c", "CaF2": "#e67e22", "Si(OH)4": "#34495e"}
        for s in c["curve"]:
            ax.plot(c["curve_doses"], [v if v is not None else float("nan") for v in s["values"]],
                    color=colors.get(s["label"], "#555"), lw=2.0, marker="o", ms=2.5, label=s["label"])
        handles, labels = ax.get_legend_handles_labels()
        if c["lsi_safe"] is not None:
            ax.axhline(c["lsi_safe"], color="green", ls="--", lw=1.3)
            handles.append(Line2D([0], [0], color="green", ls="--"))
            labels.append(f"Safe Zone - {proj['gov_key']} ({c['lsi_safe']:g})")
        ax.axhline(c["salt_safe"], color="green", ls=":", lw=1.3)
        ax.axvline(c["dose"], color="red", ls="--", lw=1.3)
        handles += [Line2D([0], [0], color="green", ls=":"), Line2D([0], [0], color="red", ls="--")]
        labels += [f"Safe Zone - salts ({c['salt_safe']:.2f})", f"Selected Dose ({c['dose']:g} ppm)"]
        ax.legend(handles, labels, title="Mineral Species", fontsize=7, title_fontsize=7.5, frameon=False,
                  loc="upper left", bbox_to_anchor=(1.01, 1.0))
        ax.set_title(f"Scaling Suppression Projection: {c['product']}", fontsize=11)
        ax.set_xlim(0, c["curve_doses"][-1] + 0.4)          # room for a selected-dose line at the maximum
        ax.set_ylim(bottom=0)
        ax.set_xlabel("Product Dose (ppm)")
        ax.set_ylabel("Effective Saturation Index (SI)")
        _style(ax)
        fig.tight_layout()
    try:
        buf = BytesIO()
        fig.savefig(buf, format="png", facecolor="white")
        return buf.getvalue()
    finally:
        plt.close(fig)


def build_docx_report(proj, meta):
    """Word report  [B3][B5][B6][D1][D2]. meta: product, dose, recovery_pct, rejection_pct, feed_flow, temp_c,
    membrane_type, feed_ph, site (optional), entered_ions (optional), recipe (optional - needed for a product that is
    not in FORMULATIONS, e.g. a custom blend), generated_at (optional, timezone-aware). Returns bytes."""
    from docx import Document
    from docx.shared import Inches, Pt

    product, dose = meta["product"], meta["dose"]
    recipe = _recipe_for(product, meta.get("recipe"))
    generated_at = meta.get("generated_at") or datetime.now(REPORT_TZ)
    comp = treatment_comparison(proj, product, recipe, dose) if recipe else None
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    h = doc.add_heading('CHEMBOND WATER TECHNOLOGIES', 0)
    h.alignment = 1
    doc.add_heading('RO SYSTEM PROJECTION & TREATMENT PROPOSAL', level=1).alignment = 1

    doc.add_heading('Executive Summary', level=2)
    doc.add_paragraph(summary_text(proj, product, dose, meta["recovery_pct"], recipe))
    for w in proj["warnings"]:
        doc.add_paragraph("Note: " + w)
    if proj["feal_advisory"]:
        doc.add_paragraph("Pre-treatment advisory: feed iron or aluminium above 0.05 mg/L. Antiscalant and acid do not "
                          "dissolve oxidised metals; improve pre-treatment (filtration / coagulation).")

    doc.add_heading('Treatment Specification', level=2)
    sg = PRODUCT_SG.get(product, DEFAULT_PRODUCT_SG)
    prod_lph = dose * meta["feed_flow"] / 1000.0 / sg
    acid = ACIDS[proj["acid"]]
    acid_lph = proj["acid_dose_ppm"] * meta["feed_flow"] / 1000.0 / acid["sg"]
    spec = [
        ("Date generated", generated_at.astimezone(REPORT_TZ).strftime('%Y-%m-%d %H:%M') + " " + REPORT_TZ_LABEL),
        ("Engine version", ENGINE_VERSION),
        ("Site / analysis", meta.get("site") or "-"),
        ("Membrane type", meta["membrane_type"]),
        ("Feed flow / temperature", f"{meta['feed_flow']:g} m3/h / {meta['temp_c']:g} C"),
        ("Recovery / salt rejection", f"{meta['recovery_pct']:g} % / {meta['rejection_pct']:g} %"),
        ("Concentration factor", f"{proj['cf']:.2f}"),
        ("Raw / treated feed pH", f"{meta['feed_ph']:.2f} / {proj['treated_ph']:.2f}"),
        ("Acid", f"{proj['acid']}: {proj['acid_dose_ppm']:.2f} mg/L ({acid_lph:.3f} L/h)" if proj['acid_dose_ppm'] > 0 else "None"),
        ("Antiscalant", f"{product} at {dose:g} mg/L product on feed flow ({prod_lph:.3f} L/h at SG {sg})"),
        ("Governing CaCO3 index", proj["gov_key"]),
    ]
    t = doc.add_table(rows=0, cols=2)
    t.style = 'Table Grid'
    for k, v in spec:
        r = t.add_row().cells
        r[0].text, r[1].text = k, str(v)

    if comp:
        doc.add_heading('Thermodynamic Projection (Before vs After)', level=2)
        t = doc.add_table(rows=1, cols=3)
        t.style = 'Table Grid'
        for i, hd in enumerate(["Parameter", comp["before_label"], comp["after_label"]]):
            t.rows[0].cells[i].text = hd
        for row in comp["table"]:
            r = t.add_row().cells
            r[0].text = row["parameter"]
            r[1].text = "n/a" if row["before"] is None else f"{row['before']:.3f}"
            r[2].text = "n/a" if row["after"] is None else f"{row['after']:.3f}"
        doc.add_paragraph("Note: Values for Salts (CaSO4, BaSO4, etc.) represent the Ratio of IAP to Solubility Limit. A ratio "
                          "greater than 1.0 indicates a scaling risk without intervention. LSI / S&DSI are indices (0 = no "
                          f"scaling tendency); the safe zone after antiscalant is LSI / S&DSI {LSI_SAFE_LIMIT:g} or below.")
        doc.add_heading('Scaling Potential Comparative Analysis', level=2)
        img = _chart_png("before_after", proj, comp)
        if img:
            doc.add_picture(BytesIO(img), width=Inches(6.3))

        doc.add_heading('Daily Precipitate Mass at Risk (kg/day)', level=2)
        doc.add_paragraph(MASS_CAPTION)
        t = doc.add_table(rows=1, cols=3)
        t.style = 'Table Grid'
        for i, hd in enumerate(["Salt", comp["before_label"] + " (kg/day)", comp["after_label"] + " (kg/day)"]):
            t.rows[0].cells[i].text = hd
        for s, b, a in zip(comp["mass_salts"], comp["mass_before"], comp["mass_after"]):
            r = t.add_row().cells
            r[0].text, r[1].text, r[2].text = s, f"{b:.3f}", f"{a:.3f}"
        img = _chart_png("mass", proj, comp)
        if img:
            doc.add_picture(BytesIO(img), width=Inches(6.3))

        doc.add_heading(f'Extended Performance Curve Matrix: {product}', level=2)
        img = _chart_png("curve", proj, comp)
        if img:
            doc.add_picture(BytesIO(img), width=Inches(6.5))

    doc.add_heading('Concentrate Saturation vs Product Limits', level=2)
    t = doc.add_table(rows=1, cols=4)
    t.style = 'Table Grid'
    for i, hd in enumerate(["Parameter", "Concentrate value", _limit_label(), "Status"]):
        t.rows[0].cells[i].text = hd
    for p, v, l, ok in check_product_limits(product, proj["idx_conc"], proj["gov_key"]):
        r = t.add_row().cells
        r[0].text = p if p in ("LSI", "SDSI") else (p + " (ratio)")
        shown = display_index(v) if p in ("LSI", "SDSI") else v
        r[1].text, r[2].text, r[3].text = f"{shown:.3f}", f"{l:g}", "Within limit" if ok else "EXCEEDS"
    doc.add_paragraph("Salt values are saturation ratios (ion activity product / solubility product); above 1.0 the "
                      "concentrate is supersaturated and relies on antiscalant inhibition."
                      + (" Product limits are placeholders pending Chembond test data." if PRODUCT_LIMITS_ARE_PLACEHOLDERS else ""))

    doc.add_heading('Annex A - Water Analysis (mg/L)', level=2)
    doc.add_paragraph(f"Entered ion balance error: {proj['balance_entered']['error_pct']:.2f}%. "
                      f"Adjustment applied: {proj['balance_adjustment']}. CO2 entered {proj['co2_entered']:.1f} mg/L, "
                      f"calculated {proj['co2_calc']:.1f} mg/L (calculated value used). "
                      f"Concentrate pH {proj['conc_ph']:.2f}; permeate pH (calculated) {proj['perm_ph']:.2f}.")
    cols = ["Ion", "Entered", "Feed used", "Treated feed", "Permeate", "Concentrate"]
    t = doc.add_table(rows=1, cols=len(cols))
    t.style = 'Table Grid'
    for i, hd in enumerate(cols):
        t.rows[0].cells[i].text = hd
    entered = meta.get("entered_ions", {})
    for k in ION_PROPS:
        r = t.add_row().cells
        vals = [ION_LABELS[k], entered.get(k, proj["feed_ions"].get(k, 0)), proj["feed_ions"].get(k, 0),
                proj["treated_ions"].get(k, 0), proj["perm_ions"].get(k, 0), proj["conc_ions"].get(k, 0)]
        r[0].text = vals[0]
        for i, v in enumerate(vals[1:], start=1):
            r[i].text = f"{v:.2f}"

    doc.add_heading('Annex B - Assumptions', level=2)
    for a in ASSUMPTIONS:
        doc.add_paragraph(a, style='List Bullet')
    doc.add_heading('Disclaimer', level=2)
    doc.add_paragraph(DISCLAIMER)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


# =====================================================================================
# 4. STREAMLIT UI
# =====================================================================================

def _fmt(v, nd=3):
    return "n/a" if v is None else f"{v:.{nd}f}"


def _fig_panels(title, panels, series_spec, legend_safe):
    """Two-panel bar chart (calcium carbonate | other salts) with a shaded safe zone and cut bars  [D11].
    series_spec: list of (series name in panel, legend label, colour or "risk" for the panel's risk colours)."""
    from plotly.subplots import make_subplots
    fig = make_subplots(rows=1, cols=len(panels), subplot_titles=[p["title"] for p in panels],
                        column_widths=[max(len(p["keys"]), 2) for p in panels], horizontal_spacing=0.08)
    for col, p in enumerate(panels, start=1):
        top = p["ymax"]
        fig.add_hrect(y0=0, y1=p["safe"], fillcolor="#2ecc71", opacity=0.22, line_width=0, row=1, col=col)
        fig.add_hline(y=p["safe"], line_color="#2ecc71", line_width=2, row=1, col=col)
        for name, label, colour in series_spec:
            vals = p["series"][name]
            colours = p["colours"] if colour == "risk" else colour
            fig.add_bar(x=p["keys"], y=[min(v, top * 0.97) for v in vals], name=label, marker_color=colours,
                        text=["" if v > top * 0.97 else f"{v:.0f}%" for v in vals], textposition="outside",
                        legendgroup=name, showlegend=(col == 1), row=1, col=col, cliponaxis=False)
        fig.update_yaxes(range=[0, top], row=1, col=col)
    # cut bars: real value printed above the axis
    for col, p in enumerate(panels, start=1):
        n = len(series_spec)
        for j, (name, _label, _c) in enumerate(series_spec):
            for i, v in enumerate(p["series"][name]):
                if v > p["ymax"] * 0.97:
                    fig.add_annotation(x=i - 0.4 + 0.8 / n * (j + 0.5), y=p["ymax"], text=f"<b>{v:.0f}%</b> (cut)",
                                       showarrow=False, yanchor="bottom", xref=f"x{col if col > 1 else ''}",
                                       yref=f"y{col if col > 1 else ''}")
    fig.add_scatter(x=[None], y=[None], mode="markers", name=legend_safe,
                    marker=dict(symbol="square", size=14, color="rgba(46,204,113,0.35)"), row=1, col=1)
    fig.update_layout(title=title, barmode="group", plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      font=dict(family="Arial, sans-serif", size=13, color="#333"), title_font=dict(size=20, color="#111"),
                      legend=dict(orientation="h", y=-0.15), margin=dict(l=40, r=20, t=80, b=40))
    fig.update_yaxes(showgrid=True, gridcolor="#e0e0e0", title_text="Scaling Potential (%)", row=1, col=1)
    return fig


def _fig_baseline(proj):
    d = baseline_potential(proj)
    return _fig_panels("Baseline Scaling Potential Before Antiscalant Addition (%)", d["panels"],
                       [("pct", "Scaling Potential (%)", "risk")], d["safe_label"])


def _fig_before_after(c):
    return _fig_panels("Scaling Intensity Before vs After Treatment (%)", c["panels"],
                       [("before", c["before_label"], "#e74c3c"), ("after", c["after_label"], "#3498db")],
                       c["safe_label"])


def _fig_mass(c):
    import plotly.graph_objects as go
    top = c["mass_ymax"]
    fig = go.Figure()
    for vals, label, colour, off in ((c["mass_before"], c["before_label"], "#e67e22", -0.2),
                                     (c["mass_after"], c["after_label"], "#27ae60", 0.2)):
        fig.add_bar(x=c["mass_salts"], y=[min(v, top * 0.97) for v in vals], name=label, marker_color=colour,
                    text=["" if v > top * 0.97 else f"{v:.2f}" for v in vals], textposition="outside", cliponaxis=False)
        for i, v in enumerate(vals):
            if v > top * 0.97:
                fig.add_annotation(x=i + off, y=top, text=f"<b>{v:.1f}</b> (cut)", showarrow=False, yanchor="bottom")
    fig.add_hline(y=c["danger_kg_day"], line_dash="dash", line_color="red",
                  annotation_text=f"Dangerous Mass Threshold ({c['danger_kg_day']:.3f} kg/day)", annotation_position="top left")
    fig.update_yaxes(range=[0, top], showgrid=True, gridcolor="#e0e0e0")
    fig.update_layout(title="Worst-Case Precipitate Mass at Risk (kg/day)", barmode="group", yaxis_title="Mass (kg/day)",
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", title_font=dict(size=20, color="#111"),
                      font=dict(family="Arial, sans-serif", size=13, color="#333"), margin=dict(l=40, r=20, t=80, b=40))
    return fig


def _fig_curve(c):
    import plotly.graph_objects as go
    fig = go.Figure([go.Scatter(x=c["curve_doses"], y=s["values"], mode="lines+markers", name=s["label"])
                     for s in c["curve"]])
    if c["lsi_safe"] is not None:
        fig.add_hline(y=c["lsi_safe"], line_dash="dash", line_color="green",
                      annotation_text=f"Safe Zone - {c['curve'][0]['label']} ({c['lsi_safe']:g})")
    fig.update_xaxes(range=[0, c["curve_doses"][-1] + 0.4])
    fig.update_yaxes(rangemode="tozero")
    fig.add_hline(y=c["salt_safe"], line_dash="dot", line_color="green", annotation_text=f"Safe Zone - salts ({c['salt_safe']:.2f})",
                  annotation_position="bottom right")
    fig.add_vline(x=c["dose"], line_dash="dash", line_color="red", annotation_text=f"Selected Dose ({c['dose']:g} ppm)")
    fig.update_layout(title=f"Scaling Suppression Projection: {c['product']}", hovermode="x unified",
                      xaxis_title="Product Dose (ppm)", yaxis_title="Effective Saturation Index (SI)",
                      legend_title_text="Mineral Species", height=600, margin=dict(l=20, r=20, t=50, b=20))
    return fig


class UtilityProjectionEngine:
    """Streamlit front end. Interface unchanged from v1: UtilityProjectionEngine().render_engine()."""

    def __init__(self):
        ss = st.session_state
        if 'ui_ions' not in ss:
            ss.ui_ions = dict(DEFAULT_IONS)
        # Widgets use stable keys so edits are not reset when other inputs change
        for k in ION_PROPS:
            ss.setdefault(f"ion_{k}", float(ss.ui_ions.get(k, 0.0)))
        if 'auto_balance' not in ss:
            ss.auto_balance = abs(ion_balance(ss.ui_ions)[2]) > 5.0
        ss.setdefault('final_product', None)
        ss.setdefault('final_dose', 0.0)
        self.formulations = dict(FORMULATIONS)
        if ss.get('custom_recipe'):
            self.formulations[CUSTOM_BLEND_NAME] = ss.custom_recipe

    # Kept for backward compatibility with v1 callers
    def calculate_scaling_indices(self, pH, temp_c, ions):
        return calculate_scaling_indices(pH, temp_c, ions)

    def calculate_acid_chemistry(self, raw_ph, target_ph, raw_hco3, temp_c, acid="H2SO4 (98%)"):
        return calculate_acid_chemistry(raw_ph, target_ph, raw_hco3, temp_c, acid)

    def calculate_effective_scaling(self, raw_data, product_name, dose_ppm):
        return calculate_effective_scaling(raw_data, self.formulations.get(product_name, {}), dose_ppm)

    @staticmethod
    def format_sci(val):
        return format_sci(val)

    # ---------------------------------------------------------------- inputs
    def _inputs(self):
        ss = st.session_state
        st.subheader("System & Water Parameters")
        c1, c2, c3 = st.columns([1.2, 1, 1])
        with c1:
            st.write("**Operational Parameters**")
            feed_flow = st.number_input("Feed Flow Rate (m³/h)", min_value=0.1, value=10.0, step=1.0)
            temp_c = st.number_input("Feed Temperature (°C)", min_value=5.0, max_value=45.0, value=25.0)
            membrane = st.selectbox("Membrane Type Selection",
                                    ["Standard Brackish Water (BWRO)", "Fouling Resistant (FRRO)", "Seawater (SWRO)"])
            swro = "SWRO" in membrane
            rec_default, rec_text = (40, "35% - 45%") if swro else (75, "70% - 80%" if "FRRO" in membrane else "75% - 85%")
            st.caption(f"Recommended system recovery for {membrane}: **{rec_text}**")
            recovery = st.slider("System Recovery (%)", min_value=10, max_value=95, value=rec_default)
            rejection = st.slider("Membrane Salt Rejection (%)", min_value=90.0, max_value=99.9,
                                  value=99.7 if swro else 99.0, step=0.1)
            if swro:
                st.warning("Seawater concentrates exceed the Davies activity model range; S&DSI governs and results are indicative.")
            st.write("**Chemical Pre-Treatment (pH & Acid)**")
            feed_ph = st.number_input("Raw Feed pH", min_value=3.0, max_value=11.0, value=7.5)
            acid = st.selectbox("Acid", list(ACIDS.keys()))
            auto_acid = st.checkbox("Auto-optimise acid dose", value=True)
            target_index = 2.5
            manual_ph = None
            if auto_acid:
                target_index = st.number_input("Target concentrate LSI / S&DSI (before antiscalant)", min_value=0.0,
                                               max_value=2.8, value=2.5, step=0.1,
                                               help="Set at or below the limit of the antiscalant you intend to use.")
            else:
                manual_ph = st.number_input("Adjusted Feed pH (manual acid dosing)", min_value=3.0, max_value=11.0, value=feed_ph)
        with c2:
            st.write("**Cations (mg/L)**")
            for k, lbl in [('Ca', "Calcium (Ca++)"), ('Mg', "Magnesium (Mg++)"), ('Na', "Sodium (Na+)"),
                           ('K', "Potassium (K+)"), ('NH4', "Ammonium (NH4+)"), ('Ba', "Barium (Ba++)"),
                           ('Sr', "Strontium (Sr++)"), ('Fe', "Iron (as Fe2+)"), ('Al', "Aluminium (Al+++)")]:
                fmt = "%.4f" if k in ('Ba', 'Sr', 'Fe', 'Al') else "%.2f"
                ss.ui_ions[k] = st.number_input(lbl, min_value=0.0, format=fmt, key=f"ion_{k}")
        with c3:
            st.write("**Anions & Neutrals (mg/L)**")
            for k, lbl in [('HCO3', "Bicarbonate (HCO3-)"), ('Cl', "Chloride (Cl-)"), ('SO4', "Sulfate (SO4--)"),
                           ('F', "Fluoride (F-)"), ('NO3', "Nitrate (NO3-)"), ('PO4', "Phosphate (PO4---)"),
                           ('CO3', "Carbonate (CO3--)"), ('SiO2', "Silica (SiO2)"), ('CO2', "Carbon Dioxide (CO2)")]:
                fmt = "%.4f" if k == 'F' else "%.2f"
                ss.ui_ions[k] = st.number_input(lbl, min_value=0.0, format=fmt, key=f"ion_{k}")

        entered = dict(ss.ui_ions)
        cat, an, err = ion_balance(entered)
        st.write("---")
        st.subheader("Water Profile Verification (as entered)")
        v1, v2, v3, v4 = st.columns(4)
        v1.metric("Cations (meq/L)", round(cat, 3))
        v2.metric("Anions (meq/L)", round(an, 3))
        if abs(err) <= 5.0:
            v3.success(f"Entered balance error: {err:.2f}% (OK)")
        elif abs(err) <= 10.0:
            v3.warning(f"Entered balance error: {err:.2f}%")
        else:
            v3.error(f"Entered balance error: {err:.2f}% - check the lab analysis")
        v4.metric("TDS excl. CO2 (mg/L)", round(calc_tds(entered), 2))
        b1, b2 = st.columns(2)
        with b1:
            auto_balance = st.checkbox("Calculate Na/Cl to balance (used in the calculation)", key="auto_balance")
        with b2:
            target_tds = st.number_input("Override target TDS (mg/L)", min_value=0.0, value=float(round(calc_tds(entered), 2)))
            scale_tds = st.checkbox("Scale all ions proportionally to match target TDS", value=False)
        calc_ions = dict(entered)
        if scale_tds and target_tds > 0 and calc_tds(calc_ions) > 0:
            mult = target_tds / calc_tds(calc_ions)
            calc_ions = {k: (v if k in GASES else v * mult) for k, v in calc_ions.items()}
        def _apply(adj=calc_ions, bal=auto_balance):
            if bal:
                adj, _d = balance_ions(adj)
            ss.ui_ions = dict(adj)
            for key, val in adj.items():
                ss[f"ion_{key}"] = float(round(val, 4))
        st.button("Apply adjustments to input fields", on_click=_apply)
        return dict(feed_flow=feed_flow, temp_c=temp_c, membrane_type=membrane, recovery_pct=float(recovery),
                    rejection_pct=float(rejection), feed_ph=feed_ph, acid=acid, auto_acid=auto_acid,
                    target_index=target_index, manual_ph=manual_ph, auto_balance=auto_balance,
                    entered_ions=entered, calc_ions=calc_ions)

    # ---------------------------------------------------------------- main
    def render_engine(self):
        st.title("RO Projection Engine")
        st.caption(f"Engine version {ENGINE_VERSION}")
        tab_in, tab_thermo, tab_form, tab_rep = st.tabs([
            "1. System Configuration", "2. Thermodynamic Profiling", "3. Formulation Engine", "4. Engineering Projection Report"])
        with tab_in:
            inp = self._inputs()
        proj = run_projection(inp["calc_ions"], inp["feed_flow"], inp["temp_c"], inp["recovery_pct"], inp["rejection_pct"],
                              inp["feed_ph"], auto_acid=inp["auto_acid"], manual_ph=inp["manual_ph"],
                              acid=inp["acid"], target_index=inp["target_index"], auto_balance=inp["auto_balance"],
                              formulations=self.formulations)
        with tab_in:
            st.write("---")
            if proj["errors"]:
                for e in proj["errors"]:
                    st.error(e)
            else:
                if inp["auto_balance"]:
                    st.info(f"Ion balance adjustment used in the calculation: {proj['balance_adjustment']}.")
                if proj["acid_dose_ppm"] > 0:
                    st.success(f"Required acid dose ({inp['acid']}): {proj['acid_dose_ppm']:.2f} mg/L - treated feed pH {proj['treated_ph']:.2f}")
                for w in proj["warnings"]:
                    st.warning(w)
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Concentration Factor (CF)", f"{proj['cf']:.2f}x")
                m2.metric("Salt passage", f"{100 - inp['rejection_pct']:.1f}%")
                m3.metric("Governing CaCO3 index", proj["gov_key"])
                m4.metric("Permeate pH (calculated)", f"{proj['perm_ph']:.2f}")
        if proj["errors"]:
            for t in (tab_thermo, tab_form, tab_rep):
                with t:
                    st.error("Correct the input errors in tab 1 to see results.")
            return
        with tab_thermo:
            self._thermo_tab(proj)
        with tab_form:
            self._formulation_tab(proj, inp)
        with tab_rep:
            self._report_tab(proj, inp)

    def _thermo_tab(self, proj):
        if proj["feal_advisory"]:
            st.warning("Pre-treatment advisory: feed iron or aluminium above 0.05 mg/L. Antiscalant and acid do not dissolve "
                       "oxidised metals; consider greensand/Birm or coagulation-assisted multimedia filtration upstream.")
        streams = [("Raw Feed", proj["feed_ions"], proj["idx_feed"]), ("Treated Feed", proj["treated_ions"], proj["idx_treated"]),
                   ("Permeate", proj["perm_ions"], proj["idx_perm"]), ("Raw Concentrate", proj["raw_conc_ions"], proj["idx_raw_conc"]),
                   ("Treated Concentrate", proj["conc_ions"], proj["idx_conc"])]
        st.write("**Ion concentrations (mg/L)** - Raw Feed is the analysis used in the calculation (after any balance adjustment)")
        st.dataframe(pd.DataFrame({"Ion": [ION_LABELS[k] for k in ION_PROPS],
                                   **{n: [f"{ions.get(k, 0):.2f}" for k in ION_PROPS] for n, ions, _i in streams}}),
                     use_container_width=True, hide_index=True)
        st.write("**Indices and ionic strength**")
        st.dataframe(pd.DataFrame({"Parameter": ["LSI", "S&DSI (approx.)", "Ionic strength (M)", "TDS excl. CO2 (mg/L)"],
                                   **{n: [_fmt(display_index(i["LSI"])), _fmt(display_index(i["SDSI"])),
                                          f"{i['Ionic_Strength']:.4f}", f"{calc_tds(ions):.1f}"]
                                      for n, ions, i in streams}}),
                     use_container_width=True, hide_index=True)
        if proj["idx_conc"]["LSI"] is None:
            st.info("LSI / S&DSI are not applicable because calcium or bicarbonate is zero; all other salts are still evaluated.")
        st.write("**Saturation ratios (IAP / Ksp; silica: concentration / solubility)** - above 1.0 = supersaturated")
        keys = [("CaSO4", "Ratio_CaSO4"), ("BaSO4", "Ratio_BaSO4"), ("SrSO4", "Ratio_SrSO4"), ("CaF2", "Ratio_CaF2"),
                ("Amorphous SiO2", "Ratio_SiOH4")]
        df = pd.DataFrame({"Salt": [k for k, _ in keys],
                           **{n: [f"{i[r]:.3f}" for _k, r in keys] for n, _ions, i in streams}})
        df["Status (treated conc.)"] = ["High" if proj["idx_conc"][r] > 1.0 else "Okay" for _k, r in keys]
        st.dataframe(df, use_container_width=True, hide_index=True)
        ic = proj["idx_conc"]
        st.caption(f"Treated concentrate: pH {proj['conc_ph']:.2f}, silica solubility {ic['SiO2_limit_mgL']:.0f} mg/L "
                   f"at {ic['_temp']:g} °C. Ksp values are thermodynamic (activity basis) at the feed temperature.")
        st.write("**Ion activity products vs Ksp - treated concentrate**")
        st.dataframe(pd.DataFrame({"Salt": list(MINERALS),
                                   "Mineral": [d["name"] for d in MINERALS.values()],
                                   "IAP": [self.format_sci(ic[f"IAP_{s}"]) for s in MINERALS],
                                   "Ksp (T)": [self.format_sci(ic[f"Ksp_{s}"]) for s in MINERALS]}),
                     use_container_width=True, hide_index=True)
        # Original chart: "Baseline Scaling Potential Before Antiscalant Addition (%)"  [D2]
        st.plotly_chart(_fig_baseline(proj), use_container_width=True)

    def _formulation_tab(self, proj, inp):
        ss = st.session_state
        st.subheader("Project X: formulation efficiency grid (heuristic)")
        st.info("Theoretical inhibition efficiency of a single product against one salt at a time, from the heuristic "
                "k-factor model. Product limits and multi-salt effects are applied in the automated selection below.")
        a, b = st.columns(2)
        with a:
            px_product = st.selectbox("Select Kem Watreat formulation", list(self.formulations), key="px_prod")
        with b:
            px_dose = st.slider("Product dose (mg/L on feed flow)", MIN_DOSE_PPM, MAX_DOSE_PPM, 5.0, DOSE_STEP_PPM, key="px_dose")
        recipe = active_recipe(self.formulations[px_product])  # acid basis  [C4]
        salts = ["LSI", "SDSI", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4"]
        kd = {s: sum(px_dose * p * K_FACTORS.get(i, {}).get(s, 0.0) for i, p in recipe.items()) for s in salts}
        grid = [{"Raw SI": f"{0.5 + i * 0.1:.1f}", **{s: (1 - math.exp(-kd[s] / math.sqrt(0.5 + i * 0.1))) * 100 for s in salts}}
                for i in range(46)]
        dfg = pd.DataFrame(grid).set_index("Raw SI")
        st.dataframe(dfg.style.format("{:.1f}%"), use_container_width=True, height=400)

        st.markdown("---")
        st.subheader("Automated product selection")
        st.caption("Products are rejected when the concentrate exceeds the product's maximum limits"
                   + (" (PLACEHOLDER values pending Chembond data)" if PRODUCT_LIMITS_ARE_PLACEHOLDERS else "")
                   + ". The required dose is the lowest dose whose product capacity covers the concentrate.")
        succ, rej = proj["successes"], proj["rejections"]
        if succ:
            st.success(f"{len(succ)} viable product(s), ranked by required dose (or cost when prices are set).")
            st.dataframe(pd.DataFrame(succ), use_container_width=True, hide_index=True)
            c1, c2 = st.columns(2)
            with c1:
                sel = st.selectbox("Select commercial product", [r["Product"] for r in succ])
            with c2:
                d0 = next(r["Required Dose (ppm)"] for r in succ if r["Product"] == sel)
                dose = st.number_input("Finalise dose (mg/L on feed flow)", min_value=d0, max_value=MAX_DOSE_PPM,
                                       value=float(d0), step=0.1, help="Cannot be set below the required dose.")
            if st.button("Finalise and generate projection report"):
                ss.final_product, ss.final_dose = sel, dose
                st.success("Selection saved - open tab 4 for the report.")
        else:
            st.error(f"No catalogue product is viable for this water up to {MAX_DOSE_PPM:g} mg/L "
                     "(see reasons below). Options: lower recovery, more acid, softening, or a custom formulation.")
        if rej:
            with st.expander(f"Rejected products and reasons ({len(rej)})", expanded=not succ):
                st.dataframe(pd.DataFrame(rej)[["Product", "Reason"]], use_container_width=True, hide_index=True)
        if not succ:
            self._custom_blend()
        if ss.final_product and ss.final_dose > 0:
            sg = PRODUCT_SG.get(ss.final_product, DEFAULT_PRODUCT_SG)
            lph = ss.final_dose * inp["feed_flow"] / 1000.0 / sg
            st.info(f"**Required chemical flow:** {lph:.3f} L/h of {ss.final_product} (SG {sg})")

    def _custom_blend(self):
        """Custom synthesis, protected by a code stored in st.secrets  [S1][B8]."""
        ss = st.session_state
        st.write("### Custom formulation")
        try:
            secret = st.secrets.get("projection_admin_code")
        except Exception:
            secret = None
        if not secret:
            st.info("Custom synthesis is disabled: set `projection_admin_code` in .streamlit/secrets.toml to enable it.")
            return
        code = st.text_input("Admin code for custom synthesis", type="password")
        if not (code and hmac.compare_digest(code.encode(), str(secret).encode())):
            if code:
                st.error("Incorrect code.")
            return
        c1, c2, c3, c4 = st.columns(4)
        pct = {"terpolymer": c1.number_input("% Terpolymer", 0.0, 100.0, 20.0),
               "detmpa": c2.number_input("% DETMPA", 0.0, 100.0, 15.0),
               "pma": c3.number_input("% PMA", 0.0, 100.0, 10.0),
               "hedp": c4.number_input("% HEDP", 0.0, 100.0, 10.0)}
        dose = st.number_input("Custom blend dose (mg/L on feed flow)", MIN_DOSE_PPM, MAX_DOSE_PPM, 6.0, 0.5)
        total = sum(pct.values())
        st.caption(f"Total actives: {total:.1f}% (must be between 0 and 100%). Enter % active as on the product sheet "
                   "(HEDP as PO4, DETMPA as acid, polymers as % solids). Custom blends use the default limits.")
        b1, b2 = st.columns(2)
        if b1.button("Use custom blend"):
            if total <= 0 or total > 100:
                st.error("Active percentages must add up to more than 0% and no more than 100%.")
            else:
                ss.custom_recipe = {k: v / 100.0 for k, v in pct.items() if v > 0}
                ss.final_product, ss.final_dose = CUSTOM_BLEND_NAME, dose
                ss.flash = "Custom blend saved - open tab 4 for the report."
                st.rerun()
        if b2.button("Clear custom blend"):
            ss.pop("custom_recipe", None)
            if ss.final_product == CUSTOM_BLEND_NAME:
                ss.final_product, ss.final_dose = None, 0.0
            st.rerun()
        if ss.get("flash"):
            st.success(ss.pop("flash"))

    def _report_tab(self, proj, inp):
        ss = st.session_state
        st.markdown("<style>@media print { header, [data-testid='stHeader'], [data-baseweb='tab-list'] "
                    "{ display: none !important; } }</style>", unsafe_allow_html=True)
        st.subheader("Final Projection Report")
        prod, dose = ss.final_product, ss.final_dose
        if not prod or prod not in self.formulations:
            st.warning("Finalise a product selection in tab 3 to view the projection report.")
            return
        recipe = self.formulations[prod]
        st.success(f"Report for: **{prod}** at **{dose:g} mg/L** (product, on feed flow)")
        st.write(summary_text(proj, prod, dose, inp["recovery_pct"], recipe))
        meta = dict(product=prod, dose=dose, recovery_pct=inp["recovery_pct"], rejection_pct=inp["rejection_pct"],
                    feed_flow=inp["feed_flow"], temp_c=inp["temp_c"], membrane_type=inp["membrane_type"],
                    feed_ph=inp["feed_ph"], entered_ions=inp["entered_ions"], recipe=recipe)
        try:
            st.download_button("Download Professional Word Report", data=build_docx_report(proj, meta),
                               file_name=f"Kem_Watreat_Projection_{datetime.now(REPORT_TZ):%Y%m%d_%H%M}.docx",
                               mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        except ImportError:
            st.error("python-docx is not installed - add it to requirements.txt to enable the Word report.")
        comp = treatment_comparison(proj, prod, recipe, dose)

        st.markdown("---")
        st.write("### Thermodynamic Projection (Before vs After)")
        st.dataframe(pd.DataFrame([{"Parameter": r["parameter"], comp["before_label"]: _fmt(r["before"]),
                                    comp["after_label"]: _fmt(r["after"])} for r in comp["table"]]),
                     use_container_width=True, hide_index=True)
        st.caption("Values for salts are the ratio of IAP to the solubility limit (above 1.0 = scaling risk without "
                   f"intervention). LSI / S&DSI are indices (0 = no scaling tendency); safe zone after antiscalant: "
                   f"{LSI_SAFE_LIMIT:g} or below.")

        st.markdown("---")
        st.write("### Scaling Potential Comparative Analysis")
        st.plotly_chart(_fig_before_after(comp), use_container_width=True)

        st.markdown("---")
        st.write("### Daily Precipitate Mass at Risk (kg/day)")
        st.info(MASS_CAPTION)
        st.plotly_chart(_fig_mass(comp), use_container_width=True)

        st.markdown("---")
        st.write(f"### Extended Performance Curve Matrix: {prod}")
        st.plotly_chart(_fig_curve(comp), use_container_width=True)
        with st.expander("View Comprehensive Kinetic Matrix"):
            st.dataframe(pd.DataFrame({"Dose (ppm)": comp["curve_doses"],
                                       **{c["label"]: c["values"] for c in comp["curve"]}}),
                         use_container_width=True, hide_index=True)

        st.markdown("---")
        st.write("### Concentrate Saturation vs Product Limits")
        rows = check_product_limits(prod, proj["idx_conc"], proj["gov_key"])
        st.dataframe(pd.DataFrame([{"Parameter": p, "Concentrate value": round(display_index(v) if p in ("LSI", "SDSI") else v, 3), _limit_label(): l,
                                    "Status": "Within limit" if ok else "EXCEEDS"} for p, v, l, ok in rows]),
                     use_container_width=True, hide_index=True)
        with st.expander("Assumptions and disclaimer"):
            for a in ASSUMPTIONS:
                st.write("- " + a)
            st.caption(DISCLAIMER)

if __name__ == "__main__":
    if st is not None:
        st.set_page_config(layout="wide", page_title="RO Projection Engine")  # standalone only  [B9]
        UtilityProjectionEngine().render_engine()
