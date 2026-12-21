import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from projection.models.analysis import Analysis
from projection.models.product import ProductFormulation
from projection.services import engine
from projection.services import projection as svc

MEDIA_ROOT = tempfile.mkdtemp(prefix='projection-test-media-')


@override_settings(MEDIA_ROOT=MEDIA_ROOT, DEFAULT_FILE_STORAGE='django.core.files.storage.FileSystemStorage')
class ProjectionViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_product_catalog', stdout=open('/dev/null', 'w'))
        # superuser: the site menu (master/templatetags/htmlfilter.py) needs a UserCompanyMaster otherwise
        cls.user = User.objects.create_superuser('engineer', 'engineer@example.com', 'pw')
        cls.analysis = Analysis.objects.create(name='View test', created_by=cls.user)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.client.login(username='engineer', password='pw')

    def test_results_page_does_not_expose_recipes(self):
        response = self.client.get(reverse('projectionResults', kwargs={'pk': self.analysis.pk}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for ingredient in engine.K_FACTORS:
            self.assertNotIn(f'"{ingredient}"', html)
        self.assertIn('Salt Passage:</strong> 1.0%', html)

    def test_efficiency_grid_endpoint(self):
        product = ProductFormulation.objects.get(name='Kem Watreat R 4001')
        response = self.client.get(reverse('projectionEfficiencyGrid'), {'product': product.pk, 'dose': 20})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('hedp', response.content.decode())

    def test_finalize_report_and_download(self):
        results_url = reverse('projectionResults', kwargs={'pk': self.analysis.pk})
        product = self.client.get(results_url).context['proj']['options'][0]
        low, high = svc.dose_range(product['dose'])
        self.assertEqual((product['dose_min'], product['dose_max']), (low, high))
        for outside in (high + 0.5, low - 0.5):  # more than 1 mg/L from the required dose is refused
            if engine.MIN_DOSE_PPM <= outside <= engine.MAX_DOSE_PPM:
                self.client.post(results_url, {'action': 'finalize', 'product': product['product'].pk, 'dose': outside})
                self.analysis.refresh_from_db()
                self.assertEqual(self.analysis.status, Analysis.DRAFT)

        if product['dose'] - 0.5 >= engine.MIN_DOSE_PPM:  # within -1 mg/L: allowed, with a warning
            response = self.client.post(results_url, {'action': 'finalize', 'product': product['product'].pk,
                                                      'dose': product['dose'] - 0.5}, follow=True)
            self.assertIn('below the required', response.content.decode())
            self.analysis.refresh_from_db()
            self.assertEqual(self.analysis.status, Analysis.FINALIZED)
            self.assertEqual(self.analysis.selected_dose, product['dose'] - 0.5)

        response = self.client.post(results_url, {'action': 'finalize', 'product': product['product'].pk,
                                                  'dose': product['dose']})
        self.assertRedirects(response, reverse('projectionDetail', kwargs={'pk': self.analysis.pk}))
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.report.engine_version, engine.ENGINE_VERSION)

        detail = self.client.get(reverse('projectionDetail', kwargs={'pk': self.analysis.pk}))
        html = detail.content.decode()
        self.assertNotIn('imminent', html)
        self.assertNotIn('ROI', html)
        self.assertIn('Annex A', html)
        self.assertNotIn('/media/', html)  # links go through the login-protected view

        for fmt in ('docx', 'pdf'):
            url = reverse('projectionReportDownload', kwargs={'pk': self.analysis.pk, 'fmt': fmt})
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertGreater(len(b''.join(response.streaming_content)), 1000)
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302)  # redirected to login
            self.client.login(username='engineer', password='pw')

    def test_acid_preview_returns_engine_errors(self):
        response = self.client.post(reverse('projectionAcidDosePreview'),
                                    {'feed_flow_m3_hr': 0, 'feed_temp_c': 150, 'feed_ph': 7.5, 'ion_ca': 100})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()['errors'])

    def test_acid_preview_returns_balance_and_adjusted_fields(self):
        data = {'feed_flow_m3_hr': 10, 'feed_temp_c': 25, 'recovery_pct': 75, 'salt_rejection_pct': 99,
                'feed_ph': 7.5, 'auto_optimize_acid': 'on', 'auto_balance_na_cl': 'on',
                'acid_type': 'H2SO4 (98%)', 'target_index': 2.5,
                'ion_ca': 150, 'ion_mg': 50, 'ion_na': 300, 'ion_k': 10, 'ion_hco3': 250, 'ion_cl': 400,
                'ion_so4': 200, 'ion_sio2': 15}
        response = self.client.post(reverse('projectionAcidDosePreview'), data)
        self.assertEqual(response.status_code, 200)
        balance = response.json()['balance']
        _cat, _an, err = engine.ion_balance({'Ca': 150, 'Mg': 50, 'Na': 300, 'K': 10, 'HCO3': 250, 'Cl': 400,
                                             'SO4': 200, 'SiO2': 15})
        self.assertAlmostEqual(balance['error_pct'], round(err, 2))
        self.assertIn('Cl- increased', balance['adjustment'])
        self.assertGreater(balance['adjusted_fields']['ion_cl'], 400)
        self.assertTrue(balance['suggest_balance'])   # > 5 % out: the form ticks Na/Cl balancing for a new analysis
        self.assertEqual(balance['adjusted_fields']['ion_na'], 300)

        # balance is still shown when the inputs are invalid
        response = self.client.post(reverse('projectionAcidDosePreview'), dict(data, feed_flow_m3_hr=0))
        self.assertEqual(response.status_code, 400)
        self.assertIn('balance', response.json())

    def test_form_has_membrane_presets_and_balance_panel(self):
        response = self.client.get(reverse('projectionCreate'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['membrane_presets']['swro'],
                         {'recovery': 40, 'recovery_text': '35% - 45%', 'rejection': 99.7, 'swro': True})
        html = response.content.decode()
        self.assertIn('Water Profile Verification (as entered)', html)
        self.assertIn('apply-adjustments-btn', html)

    def test_product_table_shows_chemical_flow_and_dose_range(self):
        response = self.client.get(reverse('projectionResults', kwargs={'pk': self.analysis.pk}))
        option = response.context['proj']['options'][0]
        sg = engine.PRODUCT_SG.get(option['name'], engine.DEFAULT_PRODUCT_SG)
        self.assertAlmostEqual(option['lph'], option['dose'] * self.analysis.feed_flow_m3_hr / 1000.0 / sg)
        html = response.content.decode()
        self.assertIn('Chemical flow (L/h)', html)
        self.assertIn(f'min="{option["dose_min"]}" max="{option["dose_max"]}"', html)

    def test_custom_blend_is_admin_only(self):
        url = reverse('projectionResults', kwargs={'pk': self.analysis.pk})
        blend = {'action': 'build_custom_blend', 'pct_terpolymer': 20, 'pct_detmpa': 15, 'pct_pma': 10,
                 'pct_hedp': 10, 'dose_ppm': 6}
        User.objects.create_user('operator', 'operator@example.com', 'pw')  # not an Admin
        self.client.login(username='operator', password='pw')
        self.assertEqual(self.client.post(url, blend).status_code, 302)
        self.assertFalse(ProductFormulation.objects.filter(is_custom=True).exists())

        self.client.login(username='engineer', password='pw')  # Admin (superuser)
        response = self.client.post(url, blend)
        self.assertRedirects(response, reverse('projectionDetail', kwargs={'pk': self.analysis.pk}))
        self.assertTrue(ProductFormulation.objects.filter(is_custom=True).exists())
        html = self.client.get(reverse('projectionDetail', kwargs={'pk': self.analysis.pk})).content.decode()
        self.assertIn(engine.CUSTOM_BLEND_NAME, html)      # the customer sees the generic name ...
        self.assertNotIn('Custom Blend - ', html)          # ... not the internal id / timestamp

    def test_report_page_shows_original_before_after_report(self):  # engine v2.2.0 [D2]
        results_url = reverse('projectionResults', kwargs={'pk': self.analysis.pk})
        option = self.client.get(results_url).context['proj']['options'][0]
        self.client.post(results_url, {'action': 'finalize', 'product': option['product'].pk, 'dose': option['dose']})
        response = self.client.get(reverse('projectionDetail', kwargs={'pk': self.analysis.pk}))
        html = response.content.decode()
        for heading in ('Thermodynamic Projection (Before vs After)', 'Scaling Potential Comparative Analysis',
                        'Daily Precipitate Mass at Risk (kg/day)', 'Extended Performance Curve Matrix',
                        'View Comprehensive Kinetic Matrix', 'Dangerous Mass Threshold', 'beforeAfterPanels'):
            self.assertIn(heading, html)
        self.assertIn(engine._limit_label(), html)
        self.assertNotIn('placeholder', html.lower())
        for ingredient in engine.K_FACTORS:
            self.assertNotIn(f'"{ingredient}"', html)
        comparison = response.context['comparison']
        lsi = comparison['keys'].index('LSI')
        self.assertLessEqual(comparison['after_pct'][lsi], 50.0)      # at the required dose: safe zone (LSI 0.5)
        self.assertEqual(comparison['mass_after'][0], 0.0)             # CaCO3 controlled
        self.assertIn("keeps the concentrate within the product's limits", response.context['summary'])

    def test_report_summary_does_not_claim_control_below_required_dose(self):  # [D1]
        results_url = reverse('projectionResults', kwargs={'pk': self.analysis.pk})
        option = self.client.get(results_url).context['proj']['options'][0]
        if option['dose'] - 1.0 < engine.MIN_DOSE_PPM:
            self.skipTest('required dose already at the minimum')
        self.client.post(results_url, {'action': 'finalize', 'product': option['product'].pk,
                                       'dose': option['dose'] - 1.0})
        summary = self.client.get(reverse('projectionDetail', kwargs={'pk': self.analysis.pk})).context['summary']
        self.assertNotIn('keeps the concentrate', summary)
        self.assertIn('below the', summary)

    def test_editing_a_finalised_analysis_returns_it_to_draft(self):
        results_url = reverse('projectionResults', kwargs={'pk': self.analysis.pk})
        option = self.client.get(results_url).context['proj']['options'][0]
        self.client.post(results_url, {'action': 'finalize', 'product': option['product'].pk, 'dose': option['dose']})
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.status, Analysis.FINALIZED)
        edit = self.client.get(reverse('projectionUpdate', kwargs={'pk': self.analysis.pk}))
        data = {k: ('' if v is None else v) for k, v in edit.context['form'].initial.items()
                if k in edit.context['form'].fields}
        data = {k: ('on' if v is True else v) for k, v in data.items() if v is not False}
        data['recovery_pct'] = 80
        self.client.post(reverse('projectionUpdate', kwargs={'pk': self.analysis.pk}), data)
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.recovery_pct, 80)
        self.assertEqual(self.analysis.status, Analysis.DRAFT)
        html = self.client.get(reverse('projectionDetail', kwargs={'pk': self.analysis.pk})).content.decode()
        self.assertIn('Please finalize a product selection', html)

    def test_results_page_shows_baseline_chart_and_calculated_permeate_ph(self):
        response = self.client.get(reverse('projectionResults', kwargs={'pk': self.analysis.pk}))
        html = response.content.decode()
        self.assertIn('Baseline Scaling Potential Before Antiscalant Addition (%)', html)
        self.assertIn('Permeate pH (calculated):</strong> ' + f"{response.context['proj']['perm_ph']:.2f}", html)
        form = self.client.get(reverse('projectionCreate')).content.decode()
        self.assertNotIn('id_permeate_ph', form)
        self.assertIn('var isNewAnalysis = true', form)
