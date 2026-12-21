"""Flux adapter around the Chembond RO projection engine (`projection.services.engine`, v2.2.0).

Everything chemical is delegated to `engine.run_projection()`; this module only
  * turns a saved `Analysis` row (and `ProductFormulation` rows) into engine inputs,
  * maps the engine's product names back to `ProductFormulation` objects, and
  * shapes engine results into the small, recipe-free structures the templates and charts need.
Nothing returned from here contains product ingredient percentages, so it is safe to render.  [W2]
"""
import math

from projection.services import engine

SALT_TABLE_ROWS = [("CaSO4", "Ratio_CaSO4"), ("BaSO4", "Ratio_BaSO4"), ("SrSO4", "Ratio_SrSO4"),
                   ("CaF2", "Ratio_CaF2"), ("Amorphous SiO2", "Ratio_SiOH4")]
GRID_SALTS = ["LSI", "SDSI", "CaSO4", "BaSO4", "SrSO4", "CaF2", "Si(OH)4"]
STREAMS = [("Raw Feed", "feed_ions", "idx_feed"), ("Treated Feed", "treated_ions", "idx_treated"),
           ("Permeate", "perm_ions", "idx_perm"), ("Raw Concentrate", "raw_conc_ions", "idx_raw_conc"),
           ("Treated Concentrate", "conc_ions", "idx_conc")]


# --------------------------------------------------------------------------- inputs

def analysis_calc_ions(analysis):
    """Ions passed to the engine: the entered analysis, optionally scaled to a target TDS (CO2 excluded)."""
    ions = analysis.ions()
    tds = engine.calc_tds(ions)
    if analysis.scale_to_target_tds and analysis.target_tds_override and analysis.target_tds_override > 0 and tds > 0:
        mult = analysis.target_tds_override / tds
        ions = {k: (v if k in engine.GASES else v * mult) for k, v in ions.items()}
    return ions


def formulation_map(formulations):
    """{name: recipe} for the engine. Recipes stay server side."""
    return {f.name: f.as_dose_map() for f in formulations}


def catalog_formulations():
    from projection.models.product import ProductFormulation
    return list(ProductFormulation.objects.filter(is_custom=False, active=True).prefetch_related('ingredients'))


def run_analysis_projection(analysis, formulations=None):
    """Run the engine for a saved analysis. Returns the engine result dict plus Flux keys:
    `entered_ions`, `options` (viable products as ProductFormulation objects, best first)."""
    if formulations is None:
        formulations = catalog_formulations()
    by_name = {f.name: f for f in formulations}
    proj = engine.run_projection(   # permeate pH is calculated by the engine (v2.2.0 [D6])
        analysis_calc_ions(analysis), analysis.feed_flow_m3_hr, analysis.feed_temp_c, analysis.recovery_pct,
        analysis.salt_rejection_pct, analysis.feed_ph,
        auto_acid=analysis.auto_optimize_acid, manual_ph=analysis.treated_ph_manual, acid=analysis.acid_type,
        target_index=analysis.target_index, auto_balance=analysis.auto_balance_na_cl,
        formulations=formulation_map(formulations) if formulations else None,
    )
    proj["entered_ions"] = analysis.ions()
    proj["options"] = []
    if proj["errors"]:
        return proj
    gov = proj["gov_key"]
    for row in proj["successes"]:
        product = by_name.get(row["Product"])
        if product is None:  # engine fell back to its built-in catalog: product not in this database
            continue
        dose = row["Required Dose (ppm)"]
        dose_min, dose_max = dose_range(dose)
        proj["options"].append({
            "product": product, "name": row["Product"], "dose": dose, "dose_min": dose_min, "dose_max": dose_max,
            "capacity": row.get(f"{gov} capacity at dose"), "cost": row.get("Cost (Rs/m3 feed)"),
            "lph": chemical_flow_lph(row["Product"], dose, analysis.feed_flow_m3_hr),
        })
    return proj


def chemical_flow_lph(product_name, dose, feed_flow_m3h):
    """Neat product feed rate in L/h: mg/L on feed flow x m3/h / 1000 / SG (as the engine UI shows it)."""
    return dose * feed_flow_m3h / 1000.0 / engine.PRODUCT_SG.get(product_name, engine.DEFAULT_PRODUCT_SG)


def display_name(formulation):
    """Product name printed for the customer: a custom blend's internal name (with its id and timestamp) is
    replaced by the engine's generic custom-blend name. Its recipe is never shown."""
    return engine.CUSTOM_BLEND_NAME if formulation.is_custom else formulation.name


# The finalised dose may be adjusted this far either side of the required dose (within 1-8 mg/L)
DOSE_ADJUST_PPM = 1.0


def dose_range(required):
    """(min, max) dose a user may finalise for a product whose required dose is `required`."""
    return (round(max(engine.MIN_DOSE_PPM, required - DOSE_ADJUST_PPM), 2),
            round(min(engine.MAX_DOSE_PPM, required + DOSE_ADJUST_PPM), 2))


def required_dose(proj, product):
    """Lowest viable dose the engine found for `product`, or None if it is not a viable catalog product."""
    for option in proj.get("options", []):
        if option["product"].pk == product.pk:
            return option["dose"]
    return None


# --------------------------------------------------------------------------- tables

def ion_rows(proj):
    """Water analysis table: entered value and every stream, one row per ion."""
    rows = []
    for key in engine.ION_PROPS:
        rows.append({
            "label": engine.ION_LABELS[key],
            "entered": proj["entered_ions"].get(key, 0.0),
            "values": [proj[ions_key].get(key, 0.0) for _name, ions_key, _idx in STREAMS],
        })
    return rows


def index_rows(proj):
    def stream_values(fn):
        return [fn(proj[idx_key], proj[ions_key]) for _n, ions_key, idx_key in STREAMS]
    return [
        # negative LSI / S&DSI shown as 0 = no scaling tendency (engine v2.2.0 [D10])
        {"label": "LSI", "values": stream_values(lambda i, _ions: engine.display_index(i["LSI"]))},
        {"label": "S&DSI (approx.)", "values": stream_values(lambda i, _ions: engine.display_index(i["SDSI"]))},
        {"label": "Ionic strength (M)", "values": stream_values(lambda i, _ions: i["Ionic_Strength"])},
        {"label": "TDS excl. CO2 (mg/L)", "values": stream_values(lambda _i, ions: engine.calc_tds(ions))},
    ]


def salt_rows(proj):
    rows = []
    for label, key in SALT_TABLE_ROWS:
        conc = proj["idx_conc"][key]
        rows.append({"label": label, "values": [proj[idx_key][key] for _n, _i, idx_key in STREAMS],
                     "high": conc > 1.0})
    return rows


def iap_rows(proj):
    ic = proj["idx_conc"]
    return [{"salt": s, "mineral": d["name"], "iap": engine.format_sci(ic[f"IAP_{s}"]),
             "ksp": engine.format_sci(ic[f"Ksp_{s}"])} for s, d in engine.MINERALS.items()]


def limit_rows(proj, product_name):
    return [{"parameter": p if p in ("LSI", "SDSI") else f"{p} (ratio)",
             "value": engine.display_index(v) if p in ("LSI", "SDSI") else v, "limit": l, "ok": ok}
            for p, v, l, ok in engine.check_product_limits(product_name, proj["idx_conc"], proj["gov_key"])]


def rejection_rows(proj):
    return [{"name": r["Product"], "reason": r["Reason"]} for r in proj.get("rejections", [])]


# --------------------------------------------------------------------------- charts  (engine v2.2.0 [D2])

def baseline_chart_data(proj):
    """"Baseline Scaling Potential Before Antiscalant Addition (%)" for the results page (numbers only)."""
    return engine.baseline_potential(proj)


def comparison_data(proj, formulation, dose):
    """Original before-vs-after report data (scaling intensity %, precipitate mass at risk, suppression curve)
    from the engine. Numbers and display labels only - the recipe stays on the server  [W2]."""
    return engine.treatment_comparison(proj, display_name(formulation), formulation.as_dose_map(), dose)


def efficiency_grid(recipe, dose):
    """Theoretical single-salt inhibition efficiency (%) for raw SI 0.5..5.0 - computed on the server so
    the browser receives only percentages, never the recipe or K-factors.  [W2]"""
    recipe = engine.active_recipe(recipe)  # sheet % active -> acid basis  [C4]
    kd = {s: sum(dose * pct * engine.K_FACTORS.get(ing, {}).get(s, 0.0) for ing, pct in recipe.items())
          for s in GRID_SALTS}
    rows = []
    for i in range(46):
        raw_si = round(0.5 + i * 0.1, 1)
        rows.append({"raw_si": raw_si,
                     "values": [round((1 - math.exp(-kd[s] / math.sqrt(raw_si))) * 100, 1) for s in GRID_SALTS]})
    return {"salts": GRID_SALTS, "rows": rows}
