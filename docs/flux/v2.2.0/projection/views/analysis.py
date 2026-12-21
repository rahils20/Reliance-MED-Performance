from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import CreateView, DetailView, UpdateView
from django_filters.views import FilterView
from django_tables2 import SingleTableView

from projection.filter.filter import AnalysisFilter
from projection.forms.analysis import AnalysisInputForm, CustomBlendForm, FinalizeForm, ION_FIELDS, \
    custom_blend_enabled
from projection.models.analysis import Analysis
from projection.models.product import ProductFormulation, FormulationIngredient
from projection.models.report import AnalysisReport
from projection.services import engine
from projection.services import projection as svc
from projection.services import reporting
from projection.services.constants import MEMBRANE_RECOVERY_DEFAULTS, MEMBRANE_REJECTION_DEFAULTS, MEMBRANE_SWRO
from projection.tables.analysis import AnalysisTable

CUSTOM_BLEND_INGREDIENT_FIELDS = {
    'pct_terpolymer': 'terpolymer', 'pct_detmpa': 'detmpa', 'pct_pma': 'pma', 'pct_hedp': 'hedp',
}

TRUTHY_STRINGS = ('true', 'True', 'on', '1')


@login_required
@require_POST
def acid_dose_preview(request):
    """Live JSON preview of the acid dose / treated feed pH for the Pre-Treatment wizard step, computed by
    the engine from the in-progress (not yet saved) form values. Invalid inputs return the engine's errors."""
    data = request.POST

    def get_float(name, default):
        try:
            return float(data.get(name, default))
        except (TypeError, ValueError):
            return default

    feed_ph = get_float('feed_ph', 7.5)
    entered = {ion: get_float(field, 0.0) for field, ion in ION_FIELDS.items()}
    ions = dict(entered)
    if data.get('scale_to_target_tds') in TRUTHY_STRINGS:
        target, tds = get_float('target_tds_override', 0.0), engine.calc_tds(ions)
        if target > 0 and tds > 0:
            ions = {k: (v if k in engine.GASES else v * target / tds) for k, v in ions.items()}
    auto_acid = data.get('auto_optimize_acid') in TRUTHY_STRINGS
    auto_balance = data.get('auto_balance_na_cl') in TRUTHY_STRINGS
    acid = data.get('acid_type') if data.get('acid_type') in engine.ACIDS else next(iter(engine.ACIDS))

    # "Water Profile Verification (as entered)" and "Apply adjustments to input fields", as in the engine UI
    cat, an, err = engine.ion_balance(entered)
    if not auto_balance:
        adjusted, adjustment = ions, 'not applied'
    elif abs(engine.ion_balance(ions)[2]) > 0.01:  # same threshold as engine.run_projection
        adjusted, adjustment = engine.balance_ions(ions)
    else:
        adjusted, adjustment = ions, 'no adjustment needed'
    balance = {
        'cations_meq': round(cat, 3), 'anions_meq': round(an, 3), 'error_pct': round(err, 2),
        # as in the engine UI: Na/Cl balancing is proposed when the entered analysis is more than 5 % out
        'suggest_balance': abs(err) > 5.0,
        'tds': round(engine.calc_tds(entered), 2), 'adjustment': adjustment,
        'adjusted_fields': {field: round(adjusted[ion], 4) for field, ion in ION_FIELDS.items()},
    }

    proj = engine.run_projection(   # permeate pH is calculated by the engine (v2.2.0 [D6])
        ions, get_float('feed_flow_m3_hr', 0.0), get_float('feed_temp_c', 25.0), get_float('recovery_pct', 75.0),
        get_float('salt_rejection_pct', 99.0), feed_ph,
        auto_acid=auto_acid, manual_ph=get_float('treated_ph_manual', feed_ph), acid=acid,
        target_index=get_float('target_index', 2.5), auto_balance=auto_balance,
    )
    if proj['errors']:
        return JsonResponse({'errors': proj['errors'], 'balance': balance}, status=400)
    return JsonResponse({
        'acid': proj['acid'],
        'acid_dose_ppm': round(proj['acid_dose_ppm'], 2),
        'treated_ph': round(proj['treated_ph'], 2),
        'warnings': proj['warnings'],
        'balance': balance,
    })


def membrane_form_context():
    """Membrane presets for the input form: recommended recovery text plus the recovery and rejection
    values set when the membrane type is changed, and which type triggers the SWRO warning."""
    return {'membrane_presets': {
        key: {'recovery': recovery, 'recovery_text': text, 'rejection': MEMBRANE_REJECTION_DEFAULTS[key],
              'swro': key == MEMBRANE_SWRO}
        for key, (recovery, text) in MEMBRANE_RECOVERY_DEFAULTS.items()
    }}


class AnalysisCreate(LoginRequiredMixin, CreateView):
    model = Analysis
    form_class = AnalysisInputForm
    template_name = 'projection/analysis_form.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(membrane_form_context())
        context['is_new'] = True   # Na/Cl balance is ticked automatically when the analysis is > 5 % out
        return context

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('projectionResults', kwargs={'pk': self.object.pk})


class AnalysisUpdate(LoginRequiredMixin, UpdateView):
    model = Analysis
    form_class = AnalysisInputForm
    template_name = 'projection/analysis_form.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(membrane_form_context())
        return context

    def form_valid(self, form):
        form.instance.modified_by = self.request.user
        # Changed inputs invalidate a finalised selection and its report: back to Draft, so the report page and
        # the saved PDF can never show different numbers.
        if form.instance.status == Analysis.FINALIZED and form.has_changed():
            form.instance.status = Analysis.DRAFT
            messages.info(self.request, 'Inputs changed: the analysis is back to Draft. Finalise a product again to '
                                        'generate an updated report.')
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('projectionResults', kwargs={'pk': self.object.pk})


class AnalysisList(LoginRequiredMixin, FilterView, SingleTableView):
    model = Analysis
    table_class = AnalysisTable
    template_name = 'projection/analysis_list.html'
    filterset_class = AnalysisFilter

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.is_superuser:
            return queryset
        return queryset.filter(created_by=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        f = context['filter']
        context['has_filter'] = any(field in self.request.GET for field in set(f.get_fields()))
        return context


class AnalysisResults(LoginRequiredMixin, DetailView):
    model = Analysis
    template_name = 'projection/analysis_results.html'
    context_object_name = 'analysis'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        catalog = svc.catalog_formulations()
        proj = svc.run_analysis_projection(self.object, catalog)
        context['proj'] = proj
        context['custom_blend_enabled'] = custom_blend_enabled(self.request.user)
        context.setdefault('custom_blend_form', CustomBlendForm())
        context['min_dose'], context['max_dose'] = engine.MIN_DOSE_PPM, engine.MAX_DOSE_PPM
        context['dose_adjust'] = svc.DOSE_ADJUST_PPM
        context['limits_are_placeholders'] = engine.PRODUCT_LIMITS_ARE_PLACEHOLDERS  # [C5]
        if proj['errors']:
            return context
        cat, an, err = proj['balance_entered']['cations_meq'], proj['balance_entered']['anions_meq'], \
            proj['balance_entered']['error_pct']
        context.update({
            'balance': {'cat_meq': cat, 'an_meq': an, 'error_pct': err, 'abs_error_pct': abs(err),
                        'tds': engine.calc_tds(proj['entered_ions'])},
            'salt_passage_pct': 100.0 - self.object.salt_rejection_pct,
            'stream_names': [name for name, _i, _x in svc.STREAMS],
            'ion_rows': svc.ion_rows(proj),
            'index_rows': svc.index_rows(proj),
            'salt_rows': svc.salt_rows(proj),
            'iap_rows': svc.iap_rows(proj),
            'rejection_rows': svc.rejection_rows(proj),
            'baseline_chart': svc.baseline_chart_data(proj),
            # Only ids and names go to the browser; the grid is computed server side  [W2]
            'grid_products': [{'id': str(f.pk), 'name': f.name} for f in catalog],
            'grid_salts': svc.GRID_SALTS,
            'any_priced': any(o['cost'] is not None for o in proj['options']),
        })
        return context

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        analysis = self.object
        action = request.POST.get('action')

        if action == 'finalize':
            form = FinalizeForm(request.POST)
            if not form.is_valid():
                messages.error(request, f'Please choose a valid product and a dose between {engine.MIN_DOSE_PPM:g} '
                                        f'and {engine.MAX_DOSE_PPM:g} mg/L.')
                return redirect('projectionResults', pk=analysis.pk)
            product, dose = form.cleaned_data['product'], form.cleaned_data['dose']
            proj = svc.run_analysis_projection(analysis)
            if proj['errors']:
                messages.error(request, 'Correct the input errors before finalizing.')
                return redirect('projectionResults', pk=analysis.pk)
            if not product.is_custom:
                needed = svc.required_dose(proj, product)
                if needed is None:
                    messages.error(request, f'{product.name} is not a viable product for this water.')
                    return redirect('projectionResults', pk=analysis.pk)
                low, high = svc.dose_range(needed)
                if not (low - 1e-9 <= dose <= high + 1e-9):
                    messages.error(request, f'The dose for {product.name} must be within '
                                            f'\u00b1{svc.DOSE_ADJUST_PPM:g} mg/L of the required {needed:g} mg/L '
                                            f'({low:g}\u2013{high:g} mg/L).')
                    return redirect('projectionResults', pk=analysis.pk)
                if dose < needed - 1e-9:
                    messages.warning(request, f'{product.name} was finalised at {dose:g} mg/L, below the required '
                                              f'{needed:g} mg/L: the model does not project full scale control '
                                              f'at this dose.')
            return self._finalize(request, analysis, proj, product, dose)

        if action == 'build_custom_blend':
            if not custom_blend_enabled(request.user):
                messages.error(request, 'Custom formulations can only be created by an Admin.')
                return redirect('projectionResults', pk=analysis.pk)
            form = CustomBlendForm(request.POST)
            if not form.is_valid():
                return self.render_to_response(self.get_context_data(custom_blend_form=form))
            proj = svc.run_analysis_projection(analysis)
            if proj['errors']:
                messages.error(request, 'Correct the input errors before finalizing.')
                return redirect('projectionResults', pk=analysis.pk)

            formulation = ProductFormulation.objects.create(
                name=f"Custom Blend - {str(analysis.id)[:8]} - {timezone.now().strftime('%Y%m%d%H%M%S')}",
                is_custom=True, created_by=request.user)
            for field, ingredient in CUSTOM_BLEND_INGREDIENT_FIELDS.items():
                pct = form.cleaned_data.get(field, 0)
                if pct and pct > 0:
                    FormulationIngredient.objects.create(formulation=formulation, ingredient=ingredient,
                                                         active_fraction=pct / 100.0)
            return self._finalize(request, analysis, proj, formulation, form.cleaned_data['dose_ppm'])

        return redirect('projectionResults', pk=analysis.pk)

    def _finalize(self, request, analysis, proj, product, dose):
        docx_bytes, pdf_bytes, generated_at = reporting.generate_reports(analysis, proj, product, dose)

        analysis.selected_product = product
        analysis.selected_dose = dose
        analysis.status = Analysis.FINALIZED
        analysis.modified_by = request.user
        analysis.save()

        report, _ = AnalysisReport.objects.get_or_create(analysis=analysis)
        for field in (report.docx_file, report.pdf_file):
            if field:
                field.delete(save=False)
        report.docx_file.save(f'{analysis.id}.docx', ContentFile(docx_bytes), save=False)
        report.pdf_file.save(f'{analysis.id}.pdf', ContentFile(pdf_bytes), save=False)
        report.generated_at = generated_at
        report.engine_version = engine.ENGINE_VERSION
        report.save()

        messages.success(request, f"Finalized {product.name} at {dose:g} mg/L. Report generated.")
        return redirect('projectionDetail', pk=analysis.pk)


class AnalysisDetail(LoginRequiredMixin, DetailView):
    model = Analysis
    template_name = 'projection/analysis_detail.html'
    context_object_name = 'analysis'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        analysis = self.object
        if analysis.status != Analysis.FINALIZED or not analysis.selected_product_id:
            return context
        report = getattr(analysis, 'report', None)
        context['report'] = report
        context['report_outdated'] = report is None or report.engine_version != engine.ENGINE_VERSION
        proj = svc.run_analysis_projection(analysis)
        context['proj'] = proj
        if proj['errors']:
            return context
        product, dose = analysis.selected_product, analysis.selected_dose
        generated_at = report.generated_at if report else timezone.now()
        context.update(reporting.report_context(analysis, proj, product, dose, generated_at))
        return context


@login_required
@require_GET
def efficiency_grid(request):
    """Server-side "Project X" efficiency grid: returns percentages only, never the recipe  [W2]."""
    product = get_object_or_404(ProductFormulation, pk=request.GET.get('product'), is_custom=False, active=True)
    try:
        dose = float(request.GET.get('dose', 5.0))
    except ValueError:
        dose = 5.0
    dose = min(max(dose, engine.MIN_DOSE_PPM), engine.MAX_DOSE_PPM)
    return JsonResponse(svc.efficiency_grid(product.as_dose_map(), dose))


REPORT_FORMATS = {
    'docx': ('docx_file', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    'pdf': ('pdf_file', 'application/pdf'),
}


@login_required
@require_GET
def report_download(request, pk, fmt):
    """Report files are streamed through this login-protected view instead of long-lived public
    storage URLs (the S3 links were valid for 7 days without login)  [W6]."""
    if fmt not in REPORT_FORMATS:
        raise Http404
    analysis = get_object_or_404(Analysis, pk=pk)
    report = getattr(analysis, 'report', None)
    field_name, content_type = REPORT_FORMATS[fmt]
    file_field = getattr(report, field_name, None) if report else None
    if not file_field:
        raise Http404
    label = (analysis.name or str(analysis.id)[:8]).replace(' ', '_')
    stamp = timezone.localtime(report.generated_at).strftime('%Y%m%d_%H%M')
    response = FileResponse(file_field.open('rb'), content_type=content_type, as_attachment=(fmt == 'docx'),
                            filename=f'Kem_Watreat_Projection_{label}_{stamp}.{fmt}')
    response['Cache-Control'] = 'private, no-store'
    return response
