# RO Projection – Flux update to engine v2.2.0

Built on the `projection` app Flux sent on 21 Dec 2026. The ±1 mg/L dose band and admin-only custom
blends are kept as they are.

## What to do

1. Replace the `projection` app folder with the `projection` folder in this package (13 files change;
   the full list is below and in `flux_changes_v2.1.0_to_v2.2.0.diff`).
2. Run the tests: `python manage.py test projection`. All 45 should pass.
3. Deploy. No database migration and no new packages are needed.
4. Reports finalised before the update show the "older calculation engine" banner. Click
   **Regenerate report** before sending one to a customer.

## What changes

| # | Change | Files |
|---|--------|-------|
| 1 | Engine v2.2.0: copied from Chembond's `projection_engine.py`, with sections 1–3 unchanged | `services/engine.py`, `projection_engine.py` |
| 2 | Original before-vs-after report is back on screen and in the PDF: Thermodynamic Projection table, Scaling Intensity Before vs After (%), Daily Precipitate Mass at Risk with the Dangerous Mass Threshold, the Scaling Suppression curve with the Comprehensive Kinetic Matrix | `templates/projection/analysis_detail.html`, `templates/projection/report_pdf.html`, `services/reporting.py`, `services/projection.py`, `views/analysis.py` |
| 3 | Results page: original "Baseline Scaling Potential Before Antiscalant Addition (%)" chart, plus the calculated permeate pH | `templates/projection/analysis_results.html`, `views/analysis.py` |
| 4 | Charts readable for every water: calcium carbonate and the other salts in two panels with their own scale, the safe zone as a shaded green band (LSI / S&DSI 0.5 = 50 %, salts 5 %), a bar more than 3x the rest cut with its value printed, bar colours by risk (green inside the safe zone) | engine, `templates/projection/analysis_detail.html`, `templates/projection/analysis_results.html` |
| 5 | Executive summary says "keeps the concentrate within the product's limits" only when the finalised dose is at or above the required dose. Below it (±1 band), or for a custom blend the model cannot verify, it says so | engine, `services/reporting.py` |
| 6 | Editing a finalised analysis puts it back to Draft, so the report page and the saved PDF never disagree | `views/analysis.py` |
| 7 | Custom blends appear as "Kem Watreat Custom Blend" in reports, not "Custom Blend – 1a2b3c4d – 2026…" (the recipe is never shown) | `services/projection.py`, `services/reporting.py` |
| 8 | "Calculate Na/Cl to Balance" is ticked automatically on a new analysis that is more than 5 % out of balance (as in the Streamlit app) | `views/analysis.py`, `templates/projection/analysis_form.html` |
| 9 | Permeate pH input removed: the engine calculates it. The database column is left in place, so no migration is needed | `forms/analysis.py`, `templates/projection/analysis_form.html`, `models/analysis.py` (comment only) |
| 10 | Engine: H2SO4 gypsum warning in manual mode too; carbonate-only alkalinity handled; LSI includes CO3; very salty water gives a message instead of a server error; "placeholder" wording removed; product SG per product | engine |
| 11 | Barite, celestite and fluorite now have a dose response (smooth curve; checked in product selection). This changes the recommendations of change-guide waters E and N only (Part D updated in the tests) | engine, `tests/test_engine.py` |
| 12 | Negative LSI / S&DSI shown as 0 (= no scaling tendency) on all screens and reports | engine, `services/projection.py` |
| 13 | Scaling Suppression curve: diminishing-returns shape (the original k-factor decay, capped at the product limit), reaching the safe line at the required dose; dose axis 0–8 mg/L; governing index and only the salts that need controlling | engine, `templates/projection/analysis_detail.html` |
| 14 | Tests: `tests/test_engine.py` in the zip had a merge error (a syntax error, so its tests never ran). It is rewritten, keeping every check, with tests added for the changes above | `tests/test_engine.py`, `tests/test_views.py` |

## How it was checked

* The Flux test suite (45 tests, including the change guide Part D values; only the recommendations for E and N change) was run on
  Django 3.2 / Python 3.11 with stand-ins for `master.Site`, `mixins.SystemMixin` and the base template.
* The report, results and form pages were opened in Chromium with Chart.js 2.9.4: all charts draw, with no
  script errors.
* The PDF was generated with WeasyPrint and checked page by page.
* `makemigrations --check`: no changes.
