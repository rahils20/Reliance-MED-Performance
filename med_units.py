"""Per-unit profiles for the MED suite.

The suite's screens, formulas and reports are shared by every MED unit. Anything that DIFFERS between
units (instrument tags, design figures, SOR baseline, where the data is stored, file names) lives in
a MedUnit profile, so adding a unit means adding a profile rather than copying the suite.

MED-4's profile is built in med_suite.py from the constants already defined there.
"""
from dataclasses import dataclass, field


class PendingRef(dict):
    """A reference table that has not been supplied yet: every lookup returns None.

    The suite shows None as "Pending" / "-" and switches the related comparison off. This is what
    stops one unit from being graded against another unit's baseline.
    """
    def __missing__(self, key):
        return None


@dataclass(frozen=True)
class MedUnit:
    name: str                 # "MED-3"
    number: int               # 3
    file_prefix: str          # prefix of every downloaded file, "MED3"
    ns: str                   # prefix for widget/session keys; "" keeps MED-4's original keys
    logs_key: str             # session_state key holding this unit's registry
    coef_key: str             # session_state key holding this unit's calibration
    db_file: str
    config_file: str
    model_file: str
    sor_ref: dict
    sor_period: str
    sor_htc_1st: float        # None until a post-cleaning baseline exists
    design_ref: dict
    mra_design: dict
    tags: dict                # suite variable -> instrument tag
    antifoam_target: float = None
    # Design text shown in the SOR tables, keyed by SOR_REF key, where it differs from MED-4's.
    design_text: dict = field(default_factory=dict)
    # True: show no prediction, residual or fouling alert until the unit has its own calibration.
    require_calibration: bool = False
    # Operational bulk sheet: this unit's column headers and any columns MED-4's sheet does not have.
    op_headers: tuple = None
    op_extra_columns: dict = field(default_factory=dict)   # sheet header -> registry column

    def key(self, name):
        """Widget/session key private to this unit."""
        return f"{self.ns}{name}"

    def tag_help(self, var):
        tag = self.tags.get(var)
        return f"Tag {tag}." if tag else None


# =====================================================================================
# MED-3
# Source: "MED#3 Daily progress report.xlsx" (tag details received 23 Dec 2026).
# =====================================================================================

# TAG rows of the 'Operational data' and '1st effect-HTC' sheets.
MED3_TAGS = {
    'sw_upper': 'Z711FIT329A',
    'sw_lower': 'Z711FIT329B',
    'sw_total': 'Z711FIT329A + Z711FIT329B',
    'brine_ret': 'Z711FIT342',
    'desal': 'Z711FIT328',
    'steam': 'Z711FI014',
    'cond_flow': 'Z711FIT326',
    'cond_temp': 'Z711TIT315',
    'mra_t1': 'Z711TIT314',
    'mra_bt1': 'Z711TIT301',
    'mra_press': 'Z711PIT305',
    'steam_in_t': 'Z711TIT312',
    'brine_out_t': 'Z711TIT321',
    'sw_in_t': 'Z711TIT320',
    'sw_out_t': 'Z711TIT317 / Z711TIT316',
    'cw_supply': 'Z711TIT319',
    'cw_return': 'Z711TIT318',
    'brine_11': 'Z711TIT311',
    'stm_press': 'Z711PIT301',
    'cw_flow': 'Z711FIT330',
    'htc1_feed_flow': 'Z711FIT312A / Z711FIT312B',
    'mid_effects_temp': 'average of Z711TIT304, Z711TIT305, Z711TIT306 and Z711TIT307',
}

# Design row of the 'Operational data' sheet. The workbook's sheets disagree on 1st effect brine
# temperature (68.5 / 69 / 70 / 73); 69 was confirmed for the tool.
MED3_DESIGN_REF = {
    'Gross_Prod': 1000.0,
    'Desal_Prod': 1000.0,
    'GOR': 10.5,
    'Steam_TPH': 94.5,
    'SW_Feed': 2400.0,
    'Brine_Return': 1400.0,
    'Cond_Return': 139.5,
    'Vapour_Temp_1st': 74.0,
    'Brine_Temp_1st': 69.0,
    'Press_1st': 248.0,
    'Recovery': 41.6,
    'Steam_Inlet_Temp': None,     # no design figure on the sheet
    'Brine_11th_Temp': 44.0,
    'Feed_1st_Flow': 580.0,       # '1st effect-HTC' design row
}

MED3_OP_EXTRA_COLUMNS = {
    # Spelled exactly as they are on the MED-3 sheet.
    'Sea Water Inlet Presser': 'Sea Water Pressure',
    'Brine Outfall Presser': 'Brine Discharge Pressure',
    'LP steam Presser': 'LP Steam Pressure',
    'Cooling water flow to FCC': 'CW Flow',
}

MED3_OP_HEADERS = (
    'Parameter', 'Sea water Upper', 'Sea water Lower', 'Sea water feed', 'Brine return',
    ' Desal Production', 'LP Steam Consumption', 'Condensate return', 'Condensate Temp',
    "1'st effect vapour Temp", '1st Effect Brine Temp', '1st Effect Vapour pres',
    'Motiv Steam Temp', 'Brine DischargeTemp',
    'Sea water cond (FFC) I/L temp', 'Sea water cond (FFC) o/L temp',
    'CW (FCC) supply', 'CW (FCC) return', 'Gross desal water production', '11 effect brine Temp',
    'Sea Water Inlet Presser', 'Brine Outfall Presser', 'LP steam Presser', 'Cooling water flow to FCC',
    # Not on MED-3's operational sheet (it keeps them on a separate one), but the daily report has a
    # weekly residual table, so the template offers the same columns MED-4's does.
    'Antiscalant residual (Cold group)', 'Antiscalant residual (Hot group)', 'Antiscalant residual (Brine)',
    'Remarks',
)

MED3 = MedUnit(
    name="MED-3", number=3, file_prefix="MED3", ns="med3_",
    logs_key="med3_daily_logs", coef_key="med3_mra_coef",
    db_file="MED3_Master_Database.csv",
    config_file="med3_mra_config.json",
    model_file="med3_mra_ai_model.pkl",
    # --- SOR baseline: PENDING -------------------------------------------------------------------
    # The workbook leaves MED-3's SOR blank on its HTC sheets. The "18th Sep to 20th Sep" SOR columns
    # on its Temp / Weekly flow sheets are MED-4's figures, so they are deliberately NOT used here.
    # To set the baseline: replace PendingRef() with a dict using the same keys as SOR_REF in
    # med_suite.py, give the period, and set sor_htc_1st to the 1st effect HTC for that period.
    sor_ref=PendingRef(), sor_period="pending", sor_htc_1st=None,
    design_ref=MED3_DESIGN_REF,
    mra_design={
        'LP_Steam': MED3_DESIGN_REF['Steam_TPH'],
        'Steam_Inlet_Temp': MED3_DESIGN_REF['Steam_Inlet_Temp'],
        'SW_Feed_Total': MED3_DESIGN_REF['SW_Feed'],
        'Press_1st': MED3_DESIGN_REF['Press_1st'],
        'Temp_1st': MED3_DESIGN_REF['Vapour_Temp_1st'],
        'Brine_Temp_1st': MED3_DESIGN_REF['Brine_Temp_1st'],
        'Cond_Flow': MED3_DESIGN_REF['Cond_Return'],
        'Brine_11th_Temp': MED3_DESIGN_REF['Brine_11th_Temp'],
        'Feed_1st_Flow': MED3_DESIGN_REF['Feed_1st_Flow'],
    },
    tags=MED3_TAGS,
    design_text={
        'Steam_TPH': '92-94.5', 'Steam_Inlet_Temp': '-', 'Vapour_Temp_1st': '74', 'Cond_Flow': '139.5',
    },
    require_calibration=True,
    op_headers=MED3_OP_HEADERS,
    op_extra_columns=MED3_OP_EXTRA_COLUMNS,
)
