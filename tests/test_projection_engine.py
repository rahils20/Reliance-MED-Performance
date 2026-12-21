"""Regression tests for projection_engine.py (v2.0.0 - v2.2.0).

Run from the repository root:  python -m pytest tests/
Reference values marked PHREEQC were produced with PHREEQC 3 (phreeqc.dat) on the same concentrate
compositions, so they check the chemistry independently of this code.
"""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import projection_engine as pe  # noqa: E402

DEF = dict(pe.DEFAULT_IONS)


def concentrate(ions, ph, temp_c, recovery, rejection=99.0):
    ions, _ = pe.balance_ions(ions)
    _perm, conc, cf = pe.stream_concentrations(ions, recovery, rejection)
    cph = ph + math.log10(cf)
    return conc, pe.calculate_scaling_indices(cph, temp_c, conc)


def test_carbonate_constants_25c():
    pK1, pK2, pKs = pe.carbonate_constants(25.0)
    assert pK1 == pytest.approx(6.351, abs=0.002)
    assert pK2 == pytest.approx(10.330, abs=0.002)
    assert pKs == pytest.approx(8.480, abs=0.002)


def test_default_water_is_balanced_and_co2_consistent():
    assert abs(pe.ion_balance(DEF)[2]) < 0.05
    assert pe.co2_from_alkalinity(DEF['HCO3'], 7.5, 25, ions=DEF) == pytest.approx(DEF['CO2'], abs=0.2)


@pytest.mark.parametrize("ions,ph,t,rec,expected", [
    # PHREEQC saturation indices (log10 IAP/Ksp)
    (DEF, 7.5, 25, 75, {"CaSO4": -0.490, "BaSO4": 0.675, "SrSO4": -0.848, "CaF2": -0.096}),
    ({**DEF, 'Ca': 100, 'HCO3': 8, 'SO4': 1500, 'Na': 300, 'Cl': 200, 'Mg': 20}, 6.0, 25, 75,
     {"CaSO4": -0.002, "BaSO4": 1.151, "SrSO4": -0.203, "CaF2": -0.451}),
    ({**DEF, 'Ca': 0, 'Mg': 0.5, 'Ba': 0.15, 'Sr': 3.0, 'HCO3': 200, 'SO4': 400, 'Cl': 400}, 7.5, 25, 75,
     {"BaSO4": 1.460, "SrSO4": -0.068}),
])
def test_saturation_matches_phreeqc(ions, ph, t, rec, expected):  # [M1][M2][M8]
    _conc, idx = concentrate(ions, ph, t, rec)
    for salt, si in expected.items():
        assert idx[f"SIlog_{salt}"] == pytest.approx(si, abs=0.05), salt


def test_silica_matches_phreeqc():  # [M4]
    _conc, idx = concentrate(DEF, 7.5, 25, 75)
    assert math.log10(idx["Ratio_SiOH4"]) == pytest.approx(-0.291, abs=0.03)


def test_silica_solubility_rises_with_ph_and_temperature():  # [M4]
    assert pe.silica_solubility_mgL(25, 9.5) > pe.silica_solubility_mgL(25, 7.0) * 1.3
    assert pe.silica_solubility_mgL(35, 7.0) > pe.silica_solubility_mgL(25, 7.0)


@pytest.mark.parametrize("ions,ph,t,rec,phreeqc_mgL", [
    (DEF, 7.5, 25, 75, 417.0),
    ({**DEF, 'Ca': 200, 'HCO3': 400, 'SO4': 300, 'Ba': 0.1, 'Sr': 2.0, 'SiO2': 30, 'Cl': 400}, 7.3, 30, 80, 1047.0),
])
def test_caco3_precipitable_mass_matches_phreeqc(ions, ph, t, rec, phreeqc_mgL):  # [M13]
    conc, idx = concentrate(ions, ph, t, rec)
    assert pe.precipitable_mass_mgL("CaCO3", conc, idx) == pytest.approx(phreeqc_mgL, rel=0.03)


def test_barite_precipitable_mass_matches_phreeqc():  # [M13]
    ions = {**DEF, 'Ca': 0, 'Mg': 0.5, 'Ba': 0.15, 'Sr': 3.0, 'HCO3': 200, 'SO4': 400, 'Cl': 400}
    conc, idx = concentrate(ions, 7.5, 25, 75)
    assert pe.precipitable_mass_mgL("BaSO4", conc, idx) == pytest.approx(0.977, rel=0.03)


def test_mass_balance_closes():  # [M7]
    perm, conc, _cf = pe.stream_concentrations(DEF, 75, 99.0)
    for k in ('Ca', 'Cl', 'SO4'):
        assert 0.25 * conc[k] + 0.75 * perm[k] == pytest.approx(DEF[k], rel=1e-9)


def test_zero_calcium_still_evaluates_other_salts():  # [M3][B2]
    ions = {**DEF, 'Ca': 0, 'Mg': 0.5, 'Ba': 0.15, 'Sr': 3.0, 'HCO3': 200, 'SO4': 400, 'Cl': 400}
    p = pe.run_projection(ions, 10, 25, 75, 99.0, 7.5, 6.0)
    assert p["idx_conc"]["LSI"] is None
    assert p["idx_conc"]["Ratio_BaSO4"] > 10
    assert p["idx_conc"]["Ionic_Strength"] > 0.05
    assert p["successes"], "softened feed must not report 'no product'"


def test_negative_lsi_is_not_a_failure():  # [B1]
    ions = {**DEF, 'Ca': 100, 'HCO3': 8, 'SO4': 1500, 'Na': 300, 'Cl': 200, 'Mg': 20}
    p = pe.run_projection(ions, 10, 25, 75, 99.0, 6.0, 6.0, auto_acid=False, manual_ph=6.0)
    assert p["idx_conc"]["LSI"] < -0.5
    assert p["successes"]


def test_product_limits_reject_excess_saturation():  # [M11][M12]
    idx = {"LSI": 1.0, "Ratio_CaSO4": 26.0, "Ratio_BaSO4": 1.0, "Ratio_SrSO4": 0.1, "Ratio_CaF2": 0.1, "Ratio_SiOH4": 0.1}
    rows = pe.check_product_limits("Kem Watreat R 824", idx, "LSI")
    assert any(p == "CaSO4" and not ok for p, _v, _l, ok in rows)


def test_invalid_inputs_are_rejected():  # [B7][W4]
    p = pe.run_projection({**DEF, 'Ca': -50}, 0, 150, 75, 99.0, 15, 6.0)
    assert len(p["errors"]) >= 4


def test_caustic_manual_ph_is_not_used():  # [B10]
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5, 6.0, auto_acid=False, manual_ph=8.5)
    assert p["treated_ph"] == 7.5
    assert any("caustic" in w for w in p["warnings"])


def test_hcl_adds_chloride_not_sulfate():  # [M15]
    hard = {**DEF, 'Ca': 200, 'HCO3': 400, 'SO4': 300, 'Cl': 515.4}
    p = pe.run_projection(hard, 10, 30, 80, 99.0, 7.8, 6.0, acid="HCl (33%)")
    assert p["acid_dose_ppm"] > 0
    assert p["treated_ions"]["SO4"] == pytest.approx(300.0)
    assert p["treated_ions"]["Cl"] > 515.4


def test_summary_is_data_driven():  # [B3]
    soft = {**DEF, 'Ca': 10, 'Mg': 3, 'HCO3': 30, 'SO4': 20, 'Cl': 60, 'Na': 40, 'Ba': 0, 'Sr': 0, 'F': 0}
    p = pe.run_projection(soft, 10, 25, 75, 99.0, 7.0, 6.0)
    text = pe.summary_text(p, "Kem Watreat R 4001", 1.0, 75)
    assert "not supersaturated" in text
    assert "imminent" not in text


def test_docx_report_builds():  # [B6]
    pytest.importorskip("docx")
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5, 6.0)
    meta = dict(product=p["successes"][0]["Product"], dose=p["successes"][0]["Required Dose (ppm)"], recovery_pct=75,
                rejection_pct=99.0, feed_flow=10, temp_c=25, membrane_type="BWRO", feed_ph=7.5, entered_ions=DEF)
    data = pe.build_docx_report(p, meta)
    assert data[:2] == b"PK" and len(data) > 10000


# ---------------------------------------------------------------- v2.1.0 (17 Dec 2026)
HARD_B = {**DEF, 'Ca': 200, 'HCO3': 400, 'SO4': 300, 'Cl': 400}
BRACKISH_6K = {**DEF, 'Ca': 300, 'Mg': 150, 'Na': 1500, 'HCO3': 300, 'Cl': 2600, 'SO4': 1200}


@pytest.mark.parametrize("ions,ph,t,phreeqc_mgL", [
    (DEF, 7.5, 25, 10.3), (HARD_B, 7.8, 30, 7.6), (BRACKISH_6K, 7.4, 28, 13.0)])
def test_co2_matches_phreeqc(ions, ph, t, phreeqc_mgL):  # [C1]
    w = pe.balance_ions(ions)[0]
    assert pe.co2_from_alkalinity(w['HCO3'], ph, t, ions=w) == pytest.approx(phreeqc_mgL, rel=0.05)


@pytest.mark.parametrize("ions,ph,t,target,phreeqc_mgL", [
    # PHREEQC 3 (phreeqc.dat): H2SO4 titration of the same water, as 98 % acid
    (DEF, 7.5, 25, 7.0, 22.8), (DEF, 7.5, 25, 6.5, 68.9),
    (HARD_B, 7.8, 30, 7.3, 21.8), (HARD_B, 7.8, 30, 6.8, 67.8),
    (BRACKISH_6K, 7.4, 28, 6.9, 28.8), (BRACKISH_6K, 7.4, 28, 6.4, 85.9)])
def test_acid_dose_matches_phreeqc(ions, ph, t, target, phreeqc_mgL):  # [C1]
    w = pe.balance_ions(ions)[0]
    dose = pe.calculate_acid_chemistry(ph, target, w['HCO3'], t, ions=w)[2]
    assert dose == pytest.approx(phreeqc_mgL, rel=0.03)


@pytest.mark.parametrize("ions,ph,t,rec,phreeqc_ph", [
    (DEF, 7.5, 25, 75, 8.00), (HARD_B, 7.8, 30, 80, 8.37), (BRACKISH_6K, 7.4, 28, 70, 7.85)])
def test_concentrate_ph_matches_phreeqc(ions, ph, t, rec, phreeqc_ph):  # [C1]
    w = pe.balance_ions(ions)[0]
    _p, conc, cf = pe.stream_concentrations(w, rec, 99.0)
    assert pe.concentrate_ph(ph, w, conc, cf, t) == pytest.approx(phreeqc_ph, abs=0.05)


def test_capacity_is_bounded_by_product_limit():  # [C2]
    for name, recipe in pe.FORMULATIONS.items():
        lim = pe.PRODUCT_LIMITS[name]
        caps = [pe.product_capacity(name, recipe, "LSI", d) for d in (1, 2, 4, 6, 8)]
        assert all(b >= a for a, b in zip(caps, caps[1:])), name          # rises with dose
        assert caps[-1] < lim["LSI"], name                                  # never above the limit
    # low dose keeps the k-factor calibration (R 6196 at 2 ppm: unbounded model gives 1.33)
    r = pe.FORMULATIONS["Kem Watreat R 6196"]
    assert pe.product_capacity("Kem Watreat R 6196", r, "LSI", 2) == pytest.approx(1.33, abs=0.03)


def test_polymer_only_products_stay_weak_on_caco3():  # [C3]
    for name in ("Kem Watreat R 824", "Kem Watreat R 246"):
        assert pe.product_capacity(name, pe.FORMULATIONS[name], "LSI", 8) < 1.25


def test_homopolymer_wins_pure_gypsum_low_lsi_water():  # [C3]
    w = pe.balance_ions({**DEF, 'Ca': 300, 'SO4': 900, 'HCO3': 15, 'Cl': 400, 'Na': 300})[0]
    p = pe.run_projection(w, 10, 25, 75, 99.0, 6.8, 6.0)
    top = {r["Product"]: r["Required Dose (ppm)"] for r in p["successes"][:3]}
    assert top.get("Kem Watreat R 824", 99) <= 3.0      # homopolymer stays a front-runner on gypsum water
    # (v2.2.0 [D9]: this water's barite, 11x, now needs 3.0 mg/L of R 824, so R 170 leads at 2.5 mg/L)


def test_calcium_tolerance_order():  # [C3]
    f = {i: pe.calcium_tolerance_factor(i, 1200, 8.0) for i in ("atmp", "hedp", "homopolymer", "pma", "detmpa", "pbtc")}
    assert f["atmp"] < f["hedp"] < f["homopolymer"] < f["pma"] < f["detmpa"] == f["pbtc"] == 1.0
    assert pe.calcium_tolerance_factor("atmp", 1200, 7.0) > f["atmp"]      # more tolerant at lower pH


def test_po4_basis_converted_to_acid():  # [C4]
    r = pe.active_recipe(pe.FORMULATIONS["Kem Watreat R 170"])
    assert r["pbtc"] == pytest.approx(0.0054 * 2.844, rel=1e-3)
    assert r["detmpa"] == pytest.approx(0.135)


def test_acid_optimiser_adds_acid_until_a_product_is_viable():  # [C2]
    w = pe.balance_ions({**DEF, 'Ca': 200, 'HCO3': 400, 'SO4': 300, 'Ba': 0.1, 'Sr': 2.0, 'SiO2': 30, 'Cl': 400})[0]
    p = pe.run_projection(w, 10, 30, 80, 99.0, 7.8, 6.0)
    assert p["successes"], "hard water at 80% must get a product"
    assert any("beyond the index target" in x for x in p["warnings"])


def test_acid_optimiser_does_not_waste_acid_on_silica():  # [C2]
    w = pe.balance_ions({**DEF, 'Ca': 40, 'Mg': 30, 'SiO2': 60, 'HCO3': 180, 'SO4': 100, 'Cl': 250, 'Na': 200})[0]
    p = pe.run_projection(w, 10, 35, 80, 99.0, 8.6, 6.0)
    assert not p["successes"]
    assert p["treated_ph"] >= 8.3          # least acid that meets the LSI target, not driven down for silica


def test_placeholder_label_switch():  # [C5][D8] limits adopted: no "placeholder" wording by default
    assert pe.PRODUCT_LIMITS_ARE_PLACEHOLDERS is False
    assert pe._limit_label() == "Product max"
    pe.PRODUCT_LIMITS_ARE_PLACEHOLDERS = True
    try:
        assert pe._limit_label() == "Product max (placeholder)"
    finally:
        pe.PRODUCT_LIMITS_ARE_PLACEHOLDERS = False


# ----------------------------------------------------------------------------- v2.2.0
HARD = pe.balance_ions({**DEF, 'Ca': 400, 'SO4': 1100})[0]


def test_product_sg_estimated_for_every_product():  # [D8]
    assert set(pe.PRODUCT_SG) == set(pe.FORMULATIONS)
    assert all(1.0 < sg < 1.5 for sg in pe.PRODUCT_SG.values())
    assert pe.PRODUCT_SG["Kem Watreat R 3687"] == 1.20


@pytest.mark.parametrize("target, phreeqc", [(None, 5.86), (7.0, 5.37), (6.0, 4.62)])
def test_permeate_ph_is_calculated(target, phreeqc):  # [D6] PHREEQC: charge balance with C(4) = HCO3 + CO2
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5, 9.9, auto_acid=False, manual_ph=target or 7.5)
    assert p["perm_ph"] == pytest.approx(phreeqc, abs=0.03)
    assert p["idx_perm"]["_pH"] == p["perm_ph"]          # the typed value (9.9) is ignored


def test_co3_only_alkalinity_is_titrated():  # [D4]
    co3 = pe.balance_ions({**DEF, 'HCO3': 0.0, 'CO3': 120.0})[0]
    hco3 = pe.balance_ions({**DEF, 'HCO3': 120.0 * 2 * 61.02 / 60.01, 'CO3': 0.0})[0]
    a = pe.run_projection(co3, 10, 25, 75, 99.0, 10.0, auto_acid=False, manual_ph=7.0)
    b = pe.run_projection(hco3, 10, 25, 75, 99.0, 10.0, auto_acid=False, manual_ph=7.0)
    assert a["acid_dose_ppm"] == pytest.approx(b["acid_dose_ppm"], rel=0.03)
    assert a["treated_ions"]["CO3"] == 0.0 and a["idx_conc"]["LSI"] is not None
    assert a["co2_calc"] > 0


def test_lsi_uses_total_alkalinity():  # [D5]
    w = {**DEF, 'HCO3': 300.0, 'CO3': 60.0}
    as_hco3 = {**w, 'HCO3': 300.0 + 60.0 * 2 * 61.02 / 60.01, 'CO3': 0.0}
    assert pe.calculate_scaling_indices(9.0, 25, w)["LSI"] == pytest.approx(
        pe.calculate_scaling_indices(9.0, 25, as_hco3)["LSI"], abs=0.01)


@pytest.mark.parametrize("auto", [True, False])
def test_gypsum_warning_in_auto_and_manual_mode(auto):  # [D3]
    p = pe.run_projection(HARD, 10, 25, 75, 99.0, 7.6, auto_acid=auto, manual_ph=5.8, target_index=0.5)
    assert p["acid_dose_ppm"] > 0
    assert any("consider HCl" in w for w in p["warnings"])
    q = pe.run_projection(HARD, 10, 25, 75, 99.0, 7.6, auto_acid=auto, manual_ph=5.8, target_index=0.5,
                          acid="HCl (33%)")
    assert not any("consider HCl" in w for w in q["warnings"])


def test_very_salty_concentrate_gives_message_not_crash():  # [D7]
    salty = {k: (v * 6 if k != 'CO2' else v) for k, v in DEF.items()}
    p = pe.run_projection(salty, 10, 25, 95, 99.0, 7.5)
    assert p["errors"] and "range of the model" in p["errors"][0]


def test_summary_only_claims_control_when_verified():  # [D1]
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5)
    best = p["successes"][0]
    name, req = best["Product"], best["Required Dose (ppm)"]
    assert "keeps the concentrate within the product's limits" in pe.summary_text(p, name, req, 75)
    low = pe.summary_text(p, name, req - 1.0, 75)
    assert "keeps the concentrate" not in low and f"below the {req:g} mg/L" in low
    weak = pe.summary_text(p, pe.CUSTOM_BLEND_NAME, 1.0, 75, recipe={"hedp": 0.01})
    assert "keeps the concentrate" not in weak and "does not project full scale control" in weak
    strong = pe.summary_text(p, pe.CUSTOM_BLEND_NAME, 8.0, 75, recipe={"terpolymer": 0.3, "detmpa": 0.15, "hedp": 0.1})
    assert "keeps the concentrate within the product's limits" in strong


def test_treatment_comparison_before_after():  # [D2]
    import json
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5)
    name, req = p["successes"][0]["Product"], p["successes"][0]["Required Dose (ppm)"]
    c = pe.treatment_comparison(p, name, pe.FORMULATIONS[name], req)
    json.dumps(c)                                                     # browser-safe, numbers only
    i = c["keys"].index("LSI")
    assert c["before_pct"][i] == pytest.approx(p["idx_raw_conc"]["LSI"] * 100, abs=0.01)
    assert c["after_pct"][i] <= pe.LSI_SAFE_LIMIT * 100 + 1e-6        # at the required dose: in the safe zone
    assert c["safe_pct"][i] == 50.0 and c["safe_pct"][c["keys"].index("CaSO4")] == pytest.approx(5.0)
    assert c["mass_after"][0] == 0.0 and c["mass_before"][0] > 0      # CaCO3 controlled
    assert c["danger_kg_day"] == pytest.approx(p["conc_flow_m3h"] * 24 / 1000)
    lsi_curve = next(s["values"] for s in c["curve"] if s["label"] == "LSI")
    assert lsi_curve[0] == pytest.approx(p["idx_conc"]["LSI"], abs=1e-3)
    assert all(a >= b - 1e-9 for a, b in zip(lsi_curve, lsi_curve[1:]))   # falls with dose
    under = pe.treatment_comparison(p, name, pe.FORMULATIONS[name], 1.0)
    assert under["after_pct"][i] > 50.0 and under["mass_after"][0] > 0   # under-dosed: not safe, mass shown


def test_acid_before_after_uses_raw_concentrate():  # [D2]
    p = pe.run_projection(HARD, 10, 25, 75, 99.0, 7.6, auto_acid=False, manual_ph=6.5, acid="HCl (33%)")
    c = pe.treatment_comparison(p, "Kem Watreat R 170", pe.FORMULATIONS["Kem Watreat R 170"], 6.0)
    assert c["after_label"].startswith("With HCl + ")
    assert c["table"][0]["before"] == pytest.approx(p["idx_raw_conc"]["LSI"], abs=1e-3)


def test_report_charts_and_word_report():  # [D2]
    pytest.importorskip("matplotlib")
    docx = pytest.importorskip("docx")
    p = pe.run_projection(DEF, 10, 25, 75, 99.0, 7.5)
    name, req = p["successes"][0]["Product"], p["successes"][0]["Required Dose (ppm)"]
    c = pe.treatment_comparison(p, name, pe.FORMULATIONS[name], req)
    for kind in ("baseline", "before_after", "mass", "curve"):
        assert pe._chart_png(kind, p, c)[:4] == b"\x89PNG"
    meta = dict(product=name, dose=req, recovery_pct=75, rejection_pct=99, feed_flow=10, temp_c=25,
                membrane_type="BWRO", feed_ph=7.5)
    from io import BytesIO
    d = docx.Document(BytesIO(pe.build_docx_report(p, meta)))
    text = "\n".join(x.text for x in d.paragraphs)
    for heading in ("Thermodynamic Projection (Before vs After)", "Scaling Potential Comparative Analysis",
                    "Daily Precipitate Mass at Risk (kg/day)", f"Extended Performance Curve Matrix: {name}"):
        assert heading in text
    assert "placeholder" not in text.lower()
    assert len(d.inline_shapes) == 3


def test_barite_celestite_fluorite_have_a_dose_response():  # [D9]
    rec = pe.FORMULATIONS["Kem Watreat R 6863"]
    caps = [pe.product_capacity("Kem Watreat R 6863", rec, "BaSO4", d) for d in (0, 1, 2, 4, 8)]
    assert caps == sorted(caps) and caps[1] < caps[-1]                      # rises with dose ...
    assert 10 ** caps[-1] <= pe.PRODUCT_LIMITS["Kem Watreat R 6863"]["BaSO4"]  # ... up to the product limit
    for name, recipe in pe.FORMULATIONS.items():                             # every product reaches 90 % of its
        lim = math.log10(pe.PRODUCT_LIMITS[name]["BaSO4"])                   # barite limit within the dose range
        assert pe.product_capacity(name, recipe, "BaSO4", pe.MAX_DOSE_PPM) >= 0.9 * lim


def test_barium_rich_softened_water_needs_a_real_dose():  # [D9] was 1 mg/L for every product in v2.1
    w = pe.balance_ions({**DEF, 'Ca': 0, 'Mg': 0.5, 'Ba': 0.15, 'Sr': 3.0, 'HCO3': 200, 'SO4': 400, 'Cl': 400})[0]
    p = pe.run_projection(w, 10, 25, 75, 99.0, 7.5)
    doses = [r["Required Dose (ppm)"] for r in p["successes"]]
    assert min(doses) >= 3.0
    c = pe.treatment_comparison(p, p["successes"][0]["Product"], pe.FORMULATIONS[p["successes"][0]["Product"]], 2.0)
    ba = next(s["values"] for s in c["curve"] if s["label"] == "BaSO4")
    assert ba[0] > ba[2] > ba[4] > 0                 # smooth fall with dose, not a step
    assert c["lsi_safe"] is None                     # no LSI in this water: no LSI safe-zone line


def test_negative_index_is_shown_as_zero():  # [D10]
    soft = pe.balance_ions({**DEF, 'Ca': 10, 'Mg': 3, 'HCO3': 30, 'SO4': 20, 'Cl': 60, 'Na': 40, 'Ba': 0, 'Sr': 0, 'F': 0})[0]
    p = pe.run_projection(soft, 10, 25, 75, 99.0, 7.0, auto_balance=False)
    assert p["idx_conc"]["LSI"] < 0                  # the calculation keeps the sign
    name, dose = p["successes"][0]["Product"], p["successes"][0]["Required Dose (ppm)"]
    c = pe.treatment_comparison(p, name, pe.FORMULATIONS[name], dose)
    assert c["table"][0]["before"] == 0.0 and c["table"][0]["after"] == 0.0
    assert all(v >= 0 for s in c["curve"] for v in s["values"] if v is not None)


@pytest.mark.parametrize("water, args", [
    ({}, (10, 25, 75, 99.0, 7.5)),
    ({'Ca': 200, 'HCO3': 400, 'SO4': 300, 'Ba': 0.1, 'Sr': 2.0, 'SiO2': 30, 'Cl': 400}, (10, 30, 80, 99.0, 7.8)),
    ({'Ca': 300, 'SO4': 900, 'HCO3': 15, 'Cl': 400, 'Na': 300}, (10, 25, 75, 99.0, 6.8)),
])
def test_suppression_curve_diminishing_and_safe_at_required_dose(water, args):  # [D12]
    p = pe.run_projection(pe.balance_ions({**DEF, **water})[0], *args)
    for s in p["successes"]:
        name, req = s["Product"], s["Required Dose (ppm)"]
        c = pe.treatment_comparison(p, name, pe.FORMULATIONS[name], req)
        assert c["curve_doses"][0] == 0 and c["curve_doses"][-1] == pe.MAX_DOSE_PPM
        labels = [x["label"] for x in c["curve"]]
        assert not ({"LSI", "SDSI"} - {p["gov_key"]}) & set(labels)          # governing index only
        for x in c["curve"]:
            v = x["values"]
            assert all(a >= b - 1e-9 for a, b in zip(v, v[1:]))              # falls with dose
            first, last = v[0] - v[2], v[-3] - v[-1]                          # first 1 mg/L vs last 1 mg/L
            assert first >= last - 1e-9                                       # diminishing returns
            safe = pe.LSI_SAFE_LIMIT if x["label"] in ("LSI", "SDSI") else pe.SALT_SAFE_SI
            at_req = v[c["curve_doses"].index(req)]
            assert at_req <= safe + 0.01 or x["label"] == "Si(OH)4"           # silica: small accepted residual
