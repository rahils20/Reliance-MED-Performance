import io
from datetime import datetime, timezone

from django.test import SimpleTestCase

from projection.forms.analysis import AnalysisInputForm, CustomBlendForm, custom_blend_enabled
from projection.models.analysis import Analysis
from projection.services import engine
from projection.services import projection as svc
from projection.services import reporting


class FakeFormulation:
    """Duck-typed stand-in for `ProductFormulation` so the adapter can be tested without a database."""

    def __init__(self, name, recipe, pk=None, is_custom=False):
        self.name = name
        self.pk = pk or name
        self.is_custom = is_custom
        self._recipe = recipe

    def as_dose_map(self):
        return self._recipe


CATALOG = [FakeFormulation(name, recipe) for name, recipe in engine.FORMULATIONS.items()]


def run(ions=None, **kw):
    args = dict(feed_flow=10.0, temp_c=25.0, recovery_pct=75.0, rejection_pct=99.0, feed_ph=7.5)
    args.update(kw)
    return engine.run_projection(dict(ions or engine.DEFAULT_IONS), args.pop('feed_flow'), args.pop('temp_c'),
                                 args.pop('recovery_pct'), args.pop('rejection_pct'), args.pop('feed_ph'), **args)


def form_data(**overrides):
    data = {
        'name': 'test', 'feed_flow_m3_hr': 10, 'feed_temp_c': 25, 'membrane_type': 'bwro', 'recovery_pct': 75,
        'salt_rejection_pct': 99, 'feed_ph': 7.5, 'acid_type': 'H2SO4 (98%)', 'auto_optimize_acid': 'on', 'target_index': 2.5,
        'treated_ph_manual': 7.5, 'target_tds_override': '',
    }
    for field, ion in [('ion_ca', 'Ca'), ('ion_mg', 'Mg'), ('ion_na', 'Na'), ('ion_k', 'K'), ('ion_nh4', 'NH4'),
                       ('ion_ba', 'Ba'), ('ion_sr', 'Sr'), ('ion_fe', 'Fe'), ('ion_al', 'Al'), ('ion_hco3', 'HCO3'),
                       ('ion_cl', 'Cl'), ('ion_so4', 'SO4'), ('ion_f', 'F'), ('ion_no3', 'NO3'), ('ion_po4', 'PO4'),
                       ('ion_co3', 'CO3'), ('ion_sio2', 'SiO2'), ('ion_co2', 'CO2')]:
        data[field] = engine.DEFAULT_IONS[ion]
    data.update(overrides)
    return data


class EngineIntegrationTests(SimpleTestCase):
    def test_default_water_runs_and_finds_products(self):
        proj = run()
        self.assertEqual(proj['errors'], [])
        self.assertEqual(proj['gov_key'], 'LSI')
        self.assertTrue(proj['successes'])
        for row in proj['successes']:
            self.assertGreaterEqual(row['Required Dose (ppm)'], engine.MIN_DOSE_PPM)
            self.assertLessEqual(row['Required Dose (ppm)'], engine.MAX_DOSE_PPM)

    def test_invalid_inputs_seen_on_staging_are_rejected(self):
        """Negative calcium, zero flow, 150 C and pH 15 were all saved by Flux before  [W3]."""
        proj = run(dict(engine.DEFAULT_IONS, Ca=-5.0), feed_flow=0.0, temp_c=150.0, feed_ph=15.0)
        self.assertEqual(len(proj['errors']), 4)
        self.assertNotIn('idx_conc', proj)

    def test_softened_water_still_gets_recommendations(self):
        proj = run(dict(engine.DEFAULT_IONS, Ca=0.0, Mg=0.0, Na=engine.DEFAULT_IONS['Na'] + 400))
        self.assertIsNone(proj['idx_conc']['LSI'])
        self.assertTrue(proj['successes'])

    def test_non_scaling_water_gets_precautionary_summary(self):
        dilute = {k: v / 20 for k, v in engine.DEFAULT_IONS.items()}
        proj = run(dilute, recovery_pct=50.0)
        self.assertTrue(proj['successes'])
        text = engine.summary_text(proj, proj['successes'][0]['Product'], proj['successes'][0]['Required Dose (ppm)'], 50)
        self.assertIn('not supersaturated', text)

    def test_ion_balance_reported_as_entered_with_warning(self):
        proj = run(dict(engine.DEFAULT_IONS, Cl=100.0), auto_balance=True)
        self.assertGreater(abs(proj['balance_entered']['error_pct']), 10)
        self.assertIn('Cl- increased', proj['balance_adjustment'])
        self.assertTrue(any('out of ion balance' in w for w in proj['warnings']))

    def test_manual_ph_above_raw_ph_is_not_used(self):
        proj = run(auto_acid=False, manual_ph=8.5)
        self.assertEqual(proj['treated_ph'], 7.5)
        self.assertEqual(proj['acid_dose_ppm'], 0.0)

    def test_hcl_adds_chloride_not_sulfate(self):
        proj = run(auto_acid=False, manual_ph=6.5, acid='HCl (33%)')
        self.assertGreater(proj['acid_dose_ppm'], 0)
        self.assertAlmostEqual(proj['treated_ions']['SO4'], proj['feed_ions']['SO4'])
        self.assertGreater(proj['treated_ions']['Cl'], proj['feed_ions']['Cl'])

    def test_product_limits_reject_products(self):
        proj = run(dict(engine.DEFAULT_IONS, Ba=2.0))
        self.assertTrue(any('BaSO4' in r['Reason'] for r in proj['rejections']))


class EngineV22Tests(SimpleTestCase):
    """Engine v2.2.0 changes [D1]-[D8] as Flux sees them."""

    def test_permeate_ph_is_calculated(self):  # [D6] PHREEQC reference values
        self.assertAlmostEqual(run()['perm_ph'], 5.86, delta=0.03)
        self.assertAlmostEqual(run(auto_acid=False, manual_ph=6.0)['perm_ph'], 4.62, delta=0.03)

    def test_gypsum_warning_in_manual_acid_mode(self):  # [D3]
        hard = engine.balance_ions(dict(engine.DEFAULT_IONS, Ca=400, SO4=1100))[0]
        proj = run(hard, feed_ph=7.6, auto_acid=False, manual_ph=5.8)
        self.assertTrue(any('consider HCl' in w for w in proj['warnings']))

    def test_carbonate_only_alkalinity_gets_acid(self):  # [D4]
        w = engine.balance_ions(dict(engine.DEFAULT_IONS, HCO3=0.0, CO3=120.0))[0]
        proj = run(w, feed_ph=10.0, auto_acid=False, manual_ph=7.0)
        self.assertGreater(proj['acid_dose_ppm'], 90)
        self.assertIsNotNone(proj['idx_conc']['LSI'])

    def test_very_salty_water_gives_message_not_server_error(self):  # [D7]
        salty = {k: (v * 6 if k != 'CO2' else v) for k, v in engine.DEFAULT_IONS.items()}
        proj = run(salty, recovery_pct=95.0)
        self.assertTrue(proj['errors'])

    def test_no_placeholder_wording(self):  # [D8]
        self.assertFalse(engine.PRODUCT_LIMITS_ARE_PLACEHOLDERS)
        self.assertEqual(engine._limit_label(), 'Product max')


# Part D of "Flux_v2.1.0_Change_Guide" (engine v2.1.0, 17 Dec 2026). v2.2.0 [D9] changes only the recommendations of
# E (barite 29.5x now needs 3.5-7 mg/L instead of 1 mg/L) and N (R 824 needs 3.0 mg/L for barite). Inputs as entered on the
# New Analysis form: feed flow 10 m3/h, rejection 99 %, BWRO, auto-acid on with target 2.5, H2SO4 unless stated;
# ions not listed are the form defaults (engine.DEFAULT_IONS).
BENCHMARK_COMMON_INPUTS = dict(feed_flow_m3_hr=10, feed_temp_c=25, recovery_pct=75, salt_rejection_pct=99,
                               feed_ph=7.5, auto_optimize_acid=True, treated_ph_manual=7.5,
                               target_index=2.5, acid_type='H2SO4 (98%)', auto_balance_na_cl=True,
                               membrane_type='bwro')
_HARD = dict(Ca=200, HCO3=400, SO4=300, Ba=0.1, Sr=2.0, SiO2=30, Cl=400)
BENCHMARK_CASES = {  # case: (ion changes, input changes)
    'A': ({}, {}),
    'B': (_HARD, dict(feed_ph=7.8, feed_temp_c=30, recovery_pct=80)),
    'B2': (_HARD, dict(feed_ph=7.8, feed_temp_c=30, recovery_pct=80, acid_type='HCl (33%)')),
    'C': (dict(Ca=10, Mg=3, HCO3=30, SO4=20, Cl=60, Na=40, Ba=0, Sr=0, F=0, CO2=5),
          dict(feed_ph=7.0, auto_balance_na_cl=False)),
    'E': (dict(Ca=0, Mg=0.5, Ba=0.15, Sr=3.0, HCO3=200, SO4=400, Cl=400), {}),
    'H': (dict(Ca=40, Mg=30, SiO2=60, HCO3=180, SO4=100, Cl=250, Na=200),
          dict(feed_ph=8.6, feed_temp_c=35, recovery_pct=80)),
    'N': (dict(Ca=300, SO4=900, HCO3=15, Cl=400, Na=300), dict(feed_ph=6.8)),
    'P': (dict(Ca=400, Mg=80, HCO3=150, SO4=300, Cl=700, Na=200), dict(feed_ph=7.6)),
    # Invalid inputs saved by Flux before the review (case F of RO_Projection_Engine_Review.pdf)
    'F': (dict(Ca=-50, HCO3=-10, SO4=-5), dict(feed_flow_m3_hr=0, feed_temp_c=150, feed_ph=15)),
}

# case: treated pH, acid mg/L, conc. pH, index (None = n/a), I (M), CaSO4 / BaSO4 / SiO2 ratio,
#       first viable products as (name, mg/L), total number of viable products
PART_D = {
    'A': (7.50, 0.0, 8.01, 1.975, 0.1159, (0.316, 5.00, 0.498),
          [('R 6196', 4.5), ('R 3687', 5), ('R 170', 5.5), ('R 6863', 6)], 6),
    'B': (7.00, 44.7, 7.60, 2.050, 0.1554, (0.798, 16.11, 1.143), [('R 6863', 8)], 1),
    'B2': (7.00, 98.7, 7.60, 2.048, 0.1561, (0.706, 14.66, 1.143), [('R 6863', 8)], 1),
    'C': (7.00, 0.0, 7.57, -0.249, 0.0126, (0.010, 0.00, 0.503),
          [('R 4001', 1), ('R 4002', 1), ('R 428 ID', 1), ('R 428 I', 1)], 10),
    'E': (7.50, 0.0, 8.05, None, 0.1025, (0.000, 29.49, 0.498),
          [('R 170', 3.5), ('R 3687', 3.5), ('R 6196', 4), ('R 6863', 4)], 9),
    'H': (8.35, 4.2, 8.85, 2.481, 0.0752, (0.094, 4.61, 1.907), [], 0),
    'N': (6.80, 0.0, 7.32, 0.335, 0.1497, (1.963, 11.20, 0.504),
          [('R 170', 2.5), ('R 824', 3), ('R 246', 3), ('R 428 I', 4)], 8),
    'P': (7.55, 0.8, 8.01, 2.122, 0.1787, (0.847, 4.90, 0.498), [('R 170', 8)], 1),
}


def benchmark_analysis(case):
    ions, inputs = BENCHMARK_CASES[case]
    kw = dict(BENCHMARK_COMMON_INPUTS, **inputs)
    kw.update({f'ion_{k.lower()}': v for k, v in dict(engine.DEFAULT_IONS, **ions).items()})
    return Analysis(name=f'Benchmark {case}', **kw)


class ChangeGuidePartDTests(SimpleTestCase):
    """Engine check values (change guide Part D), run through the Flux adapter as the form saves them.
    Values must match to the last digit the guide shows."""

    def test_part_d_cases(self):
        for case, (treated_ph, acid, conc_ph, index, ionic, ratios, first, count) in PART_D.items():
            with self.subTest(case=case):
                proj = svc.run_analysis_projection(benchmark_analysis(case), CATALOG)
                self.assertEqual(proj['errors'], [])
                ic = proj['idx_conc']
                self.assertEqual(round(proj['treated_ph'], 2), treated_ph)
                self.assertEqual(round(proj['acid_dose_ppm'], 1), acid)
                self.assertEqual(round(proj['conc_ph'], 2), conc_ph)
                gov = ic[proj['gov_key']]
                self.assertEqual(None if gov is None else round(gov, 3), index)
                self.assertEqual(round(ic['Ionic_Strength_raw'], 4), ionic)
                self.assertEqual((round(ic['Ratio_CaSO4'], 3), round(ic['Ratio_BaSO4'], 2), round(ic['Ratio_SiOH4'], 3)),
                                 ratios)
                recs = [(o['name'].replace('Kem Watreat ', ''), o['dose']) for o in proj['options']]
                self.assertEqual(recs[:len(first)], first)
                self.assertEqual(len(recs), count)

    def test_rejections_hide_blocking_field_and_explain_capacity(self):
        proj = svc.run_analysis_projection(benchmark_analysis('A'), CATALOG)
        rows = svc.rejection_rows(proj)
        self.assertTrue(rows)
        self.assertTrue(all(set(r) == {'name', 'reason'} for r in rows))  # 'Blocking' is internal
        self.assertTrue(any('capacity' in r['reason'] or 'limits' in r['reason'] for r in rows))

    def test_case_f_invalid_inputs_rejected(self):
        proj = svc.run_analysis_projection(benchmark_analysis('F'), CATALOG)
        self.assertEqual(len(proj['errors']), 6)
        self.assertEqual(proj['options'], [])
        # the form blocks it before it can be saved
        ions, inputs = BENCHMARK_CASES['F']
        data = form_data(**inputs, **{f'ion_{k.lower()}': v for k, v in ions.items()})
        form = AnalysisInputForm(data=data)
        self.assertFalse(form.is_valid())
        for field in ('ion_ca', 'ion_hco3', 'ion_so4', 'feed_flow_m3_hr', 'feed_temp_c', 'feed_ph'):
            self.assertIn(field, form.errors)


class AdapterTests(SimpleTestCase):
    def analysis(self, **kw):
        return Analysis(name='Unit test', **kw)

    def test_options_map_back_to_formulation_objects(self):
        proj = svc.run_analysis_projection(self.analysis(), CATALOG)
        self.assertTrue(proj['options'])
        self.assertIsInstance(proj['options'][0]['product'], FakeFormulation)
        self.assertEqual(svc.required_dose(proj, proj['options'][0]['product']), proj['options'][0]['dose'])

    def test_dose_can_be_adjusted_by_one_ppm_within_limits(self):
        self.assertEqual(svc.dose_range(4.0), (3.0, 5.0))
        self.assertEqual(svc.dose_range(1.0), (1.0, 2.0))   # never below 1 mg/L
        self.assertEqual(svc.dose_range(7.5), (6.5, 8.0))   # never above 8 mg/L
        proj = svc.run_analysis_projection(self.analysis(), CATALOG)
        option = proj['options'][0]
        self.assertEqual((option['dose_min'], option['dose_max']), svc.dose_range(option['dose']))

    def test_saved_invalid_analysis_returns_errors_instead_of_crashing(self):
        proj = svc.run_analysis_projection(self.analysis(ion_ca=-1.0, feed_flow_m3_hr=0.0), CATALOG)
        self.assertTrue(proj['errors'])
        self.assertEqual(proj['options'], [])

    def test_baseline_chart_has_no_iron_and_safe_zone(self):  # [D2]
        proj = svc.run_analysis_projection(self.analysis(), CATALOG)
        data = svc.baseline_chart_data(proj)
        self.assertNotIn('Fe', data['keys'])
        self.assertEqual(len(data['keys']), len(data['pct']))
        self.assertEqual(data['safe_pct'][data['keys'].index('LSI')], 50.0)
        self.assertAlmostEqual(data['pct'][data['keys'].index('LSI')], proj['idx_conc']['LSI'] * 100, places=1)

    def test_comparison_data_is_recipe_free_and_custom_blend_is_renamed(self):  # [D2]
        proj = svc.run_analysis_projection(self.analysis(), CATALOG)
        option = proj['options'][0]
        data = svc.comparison_data(proj, option['product'], option['dose'])
        flat = repr(data)
        for ingredient in engine.K_FACTORS:
            self.assertNotIn(f"'{ingredient}'", flat)
        lsi = data['keys'].index('LSI')
        self.assertLessEqual(data['after_pct'][lsi], 50.0)        # required dose: inside the safe zone
        self.assertGreater(data['before_pct'][lsi], 50.0)
        custom = FakeFormulation('Custom Blend - 1a2b3c4d - 20261221101500', {'terpolymer': 0.2, 'hedp': 0.1},
                                 is_custom=True)
        self.assertEqual(svc.display_name(custom), engine.CUSTOM_BLEND_NAME)
        self.assertEqual(svc.comparison_data(proj, custom, 6.0)['product'], engine.CUSTOM_BLEND_NAME)

    def test_charts_have_two_panels_safe_bands_and_capped_axes(self):  # [D11]
        proj = svc.run_analysis_projection(benchmark_analysis('B'), CATALOG)
        option = proj['options'][0]
        data = svc.comparison_data(proj, option['product'], option['dose'])
        index, salts = data['panels']
        self.assertEqual((index['keys'], index['safe']), (['LSI', 'SDSI'], 50.0))
        self.assertEqual(salts['safe'], 5.0)
        self.assertLess(salts['ymax'], max(salts['series']['before']))   # barite 1372 % is cut ...
        self.assertGreater(salts['ymax'], 3 * salts['safe'])             # ... so the 5 % band stays visible
        self.assertGreater(data['mass_ymax'], data['danger_kg_day'])
        softened = svc.run_analysis_projection(benchmark_analysis('E'), CATALOG)
        base = svc.baseline_chart_data(softened)
        self.assertEqual([p['group'] for p in base['panels']], ['salts'])  # no LSI: one panel, no LSI wording
        self.assertNotIn('LSI', base['safe_label'])
        self.assertEqual(len(base['panels'][0]['colours']), len(base['panels'][0]['keys']))

    def test_efficiency_grid_contains_no_recipe(self):
        grid = svc.efficiency_grid(engine.FORMULATIONS['Kem Watreat R 4001'], 5.0)
        flat = repr(grid)
        for ingredient in engine.K_FACTORS:
            self.assertNotIn(ingredient, flat)
        self.assertEqual(len(grid['rows']), 46)


class ReportTests(SimpleTestCase):
    def setUp(self):
        self.analysis = Analysis(name='Unit test')
        self.proj = svc.run_analysis_projection(self.analysis, CATALOG)
        self.option = self.proj['options'][0]
        self.generated_at = datetime(2026, 11, 20, 4, 30, tzinfo=timezone.utc)

    def docx_text(self, formulation, dose):
        from docx import Document
        doc = Document(io.BytesIO(engine.build_docx_report(
            self.proj, reporting.report_meta(self.analysis, self.proj, formulation, dose, self.generated_at))))
        text = '\n'.join(p.text for p in doc.paragraphs)
        table_text = '\n'.join(c.text for t in doc.tables for r in t.rows for c in r.cells)
        return text, table_text, doc

    def test_word_and_pdf_share_one_timestamp_and_drop_roi_text(self):
        text, table_text, _doc = self.docx_text(self.option['product'], self.option['dose'])
        self.assertNotIn('imminent', text)
        self.assertNotIn('CIP', text)
        self.assertIn('2026-11-20 10:00 IST', table_text)
        context = reporting.report_context(self.analysis, self.proj, self.option['product'], self.option['dose'],
                                           self.generated_at)
        self.assertTrue(context['generated_at_text'].startswith('2026-11-20 10:00 IST'))

    def test_original_before_after_report_is_back(self):  # [D2]
        text, table_text, doc = self.docx_text(self.option['product'], self.option['dose'])
        for heading in ('Thermodynamic Projection (Before vs After)', 'Scaling Potential Comparative Analysis',
                        'Daily Precipitate Mass at Risk (kg/day)', 'Extended Performance Curve Matrix'):
            self.assertIn(heading, text)
        self.assertIn('Before Treatment', table_text)
        self.assertEqual(len(doc.inline_shapes), 3)
        self.assertNotIn('placeholder', (text + table_text).lower())

    def test_summary_follows_what_the_model_verified(self):  # [D1]
        product, dose = self.option['product'], self.option['dose']
        full, _t, _d = self.docx_text(product, dose)
        self.assertIn("keeps the concentrate within the product's limits", full)
        if dose - 1.0 >= engine.MIN_DOSE_PPM:
            low, _t, _d = self.docx_text(product, dose - 1.0)
            self.assertNotIn('keeps the concentrate', low)
            self.assertIn('below the', low)
        weak = FakeFormulation('Custom Blend - 1a2b3c4d - 20261221101500', {'hedp': 0.01}, is_custom=True)
        text, table_text, _d = self.docx_text(weak, 1.0)
        self.assertIn('does not project full scale control', text)
        self.assertIn(engine.CUSTOM_BLEND_NAME, text + table_text)
        self.assertNotIn('1a2b3c4d', text + table_text)

    def test_pdf_builds_with_three_charts(self):
        pdf = reporting.build_pdf(self.analysis, self.proj, self.option['product'], self.option['dose'],
                                  self.generated_at)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 20000)


class FormTests(SimpleTestCase):
    def test_valid_default_analysis(self):
        form = AnalysisInputForm(data=form_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_permeate_ph_is_no_longer_asked(self):  # [D6]
        self.assertNotIn('permeate_ph', AnalysisInputForm().fields)

    def test_rejects_bad_inputs(self):
        form = AnalysisInputForm(data=form_data(ion_ca=-5, feed_flow_m3_hr=0, feed_temp_c=150, feed_ph=15))
        self.assertFalse(form.is_valid())
        for field in ('ion_ca', 'feed_flow_m3_hr', 'feed_temp_c', 'feed_ph'):
            self.assertIn(field, form.errors)

    def test_rejects_manual_ph_above_raw_ph(self):
        data = form_data(treated_ph_manual=8.5)
        data.pop('auto_optimize_acid')
        form = AnalysisInputForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn('treated_ph_manual', form.errors)

    def test_custom_blend_rules(self):
        base = {'pct_terpolymer': 20, 'pct_detmpa': 15, 'pct_pma': 10, 'pct_hedp': 10, 'dose_ppm': 6}
        self.assertTrue(CustomBlendForm(data=base).is_valid())
        self.assertFalse(CustomBlendForm(data=dict(base, pct_terpolymer=90)).is_valid())  # 125 % total
        self.assertFalse(CustomBlendForm(data=dict(base, dose_ppm=9)).is_valid())  # above 8 ppm
        self.assertNotIn('admin_code', CustomBlendForm().fields)  # access is by Admin role, not a shared code

    def test_custom_blend_is_admin_only(self):
        from django.contrib.auth.models import AnonymousUser, User
        self.assertTrue(custom_blend_enabled(User(username='admin', is_superuser=True)))
        self.assertFalse(custom_blend_enabled(User(username='engineer', is_superuser=False)))
        self.assertFalse(custom_blend_enabled(AnonymousUser()))
