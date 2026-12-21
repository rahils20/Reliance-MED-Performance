from django import forms

from master.models.site import Site
from projection.models.analysis import Analysis
from projection.models.product import ProductFormulation
from projection.services import engine
from projection.services.constants import (
    MIN_TEMP_C, MAX_TEMP_C, MIN_PH, MAX_PH, MIN_RECOVERY_PCT, MAX_RECOVERY_PCT, MIN_REJECTION_PCT, MAX_REJECTION_PCT,
)

ION_FIELDS = {
    'ion_ca': 'Ca', 'ion_mg': 'Mg', 'ion_na': 'Na', 'ion_k': 'K', 'ion_nh4': 'NH4',
    'ion_ba': 'Ba', 'ion_sr': 'Sr', 'ion_fe': 'Fe', 'ion_al': 'Al',
    'ion_hco3': 'HCO3', 'ion_cl': 'Cl', 'ion_so4': 'SO4', 'ion_f': 'F',
    'ion_no3': 'NO3', 'ion_po4': 'PO4', 'ion_co3': 'CO3', 'ion_sio2': 'SiO2', 'ion_co2': 'CO2',
}

# field -> (min, max, message); None = open-ended. Mirrors engine.validate_inputs  [W3][B7]
RANGE_RULES = {
    'feed_temp_c': (MIN_TEMP_C, MAX_TEMP_C, f'Feed temperature must be between {MIN_TEMP_C:g} and {MAX_TEMP_C:g} °C.'),
    'feed_ph': (MIN_PH, MAX_PH, f'Raw feed pH must be between {MIN_PH:g} and {MAX_PH:g}.'),
    'treated_ph_manual': (MIN_PH, MAX_PH, f'Adjusted feed pH must be between {MIN_PH:g} and {MAX_PH:g}.'),
    'recovery_pct': (MIN_RECOVERY_PCT, MAX_RECOVERY_PCT,
                     f'System recovery must be between {MIN_RECOVERY_PCT:g}% and {MAX_RECOVERY_PCT:g}%.'),
    'salt_rejection_pct': (MIN_REJECTION_PCT, MAX_REJECTION_PCT,
                           f'Salt rejection must be between {MIN_REJECTION_PCT:g}% and {MAX_REJECTION_PCT:g}%.'),
    'target_index': (0.0, 2.8, 'Target LSI / S&DSI must be between 0 and 2.8.'),
}


def _number_attrs(minimum=None, maximum=None, step='any'):
    attrs = {'step': step}
    if minimum is not None:
        attrs['min'] = minimum
    if maximum is not None:
        attrs['max'] = maximum
    return attrs


class AnalysisInputForm(forms.ModelForm):
    site = forms.ModelChoiceField(queryset=Site.objects.filter(active=True), required=False)

    class Meta:
        model = Analysis
        fields = [
            'site', 'name',
            'feed_flow_m3_hr', 'feed_temp_c', 'membrane_type', 'recovery_pct', 'salt_rejection_pct',
            'feed_ph', 'acid_type', 'auto_optimize_acid', 'target_index', 'treated_ph_manual',
            'auto_balance_na_cl', 'scale_to_target_tds', 'target_tds_override',
            'ion_ca', 'ion_mg', 'ion_na', 'ion_k', 'ion_nh4', 'ion_ba', 'ion_sr', 'ion_fe', 'ion_al',
            'ion_hco3', 'ion_cl', 'ion_so4', 'ion_f', 'ion_no3', 'ion_po4', 'ion_co3', 'ion_sio2', 'ion_co2',
        ]
        widgets = {
            'feed_flow_m3_hr': forms.NumberInput(attrs={'min': 0.1, 'step': 'any'}),
            'feed_temp_c': forms.NumberInput(attrs=_number_attrs(MIN_TEMP_C, MAX_TEMP_C)),
            'recovery_pct': forms.NumberInput(attrs=_number_attrs(MIN_RECOVERY_PCT, MAX_RECOVERY_PCT, 1)),
            'salt_rejection_pct': forms.NumberInput(attrs=_number_attrs(MIN_REJECTION_PCT, MAX_REJECTION_PCT, 0.1)),
            'feed_ph': forms.NumberInput(attrs=_number_attrs(MIN_PH, MAX_PH)),
            'treated_ph_manual': forms.NumberInput(attrs=_number_attrs(MIN_PH, MAX_PH)),
            'target_index': forms.NumberInput(attrs=_number_attrs(0, 2.8, 0.1)),
            'target_tds_override': forms.NumberInput(attrs=_number_attrs(0)),
            **{f: forms.NumberInput(attrs=_number_attrs(0)) for f in ION_FIELDS},
        }

    def clean(self):
        cleaned_data = super().clean()

        for field in ION_FIELDS:
            value = cleaned_data.get(field)
            if value is not None and value < 0:
                self.add_error(field, 'Concentration cannot be negative.')

        feed_flow = cleaned_data.get('feed_flow_m3_hr')
        if feed_flow is not None and feed_flow <= 0:
            self.add_error('feed_flow_m3_hr', 'Feed flow must be greater than zero.')

        for field, (low, high, message) in RANGE_RULES.items():
            value = cleaned_data.get(field)
            if value is not None and not (low <= value <= high):
                self.add_error(field, message)

        # A manual "adjusted pH" above the raw pH would mean caustic dosing, which is not modelled  [B10]
        feed_ph, manual_ph = cleaned_data.get('feed_ph'), cleaned_data.get('treated_ph_manual')
        if not cleaned_data.get('auto_optimize_acid') and feed_ph is not None and manual_ph is not None \
                and manual_ph > feed_ph:
            self.add_error('treated_ph_manual', 'Adjusted feed pH cannot be above the raw feed pH '
                                                '(only acid dosing is modelled).')

        if cleaned_data.get('scale_to_target_tds') and not (cleaned_data.get('target_tds_override') or 0) > 0:
            self.add_error('target_tds_override', 'Enter a target TDS greater than zero to scale the analysis.')

        ions = {ion: cleaned_data.get(field) or 0.0 for field, ion in ION_FIELDS.items()}
        if not self.errors and engine.calc_tds(ions) <= 0:
            raise forms.ValidationError('The water analysis is empty - enter at least one ion concentration.')
        return cleaned_data


def custom_blend_enabled(user):
    """Custom formulations are admin-only through the user's role (Flux Admin = superuser), per the engine
    v2.1.0 change guide (Part C); the Streamlit app's shared admin code does not apply to Flux."""
    return bool(user and user.is_authenticated and user.is_superuser)


class CustomBlendForm(forms.Form):
    pct_terpolymer = forms.FloatField(label='% Terpolymer', min_value=0, max_value=100, initial=0)
    pct_detmpa = forms.FloatField(label='% DETMPA', min_value=0, max_value=100, initial=0)
    pct_pma = forms.FloatField(label='% PMA', min_value=0, max_value=100, initial=0)
    pct_hedp = forms.FloatField(label='% HEDP', min_value=0, max_value=100, initial=10)
    dose_ppm = forms.FloatField(label='Dose (mg/L on feed flow)', min_value=engine.MIN_DOSE_PPM,
                                max_value=engine.MAX_DOSE_PPM, initial=6.0)

    PCT_FIELDS = ['pct_terpolymer', 'pct_detmpa', 'pct_pma', 'pct_hedp']

    def clean(self):
        cleaned_data = super().clean()
        total = sum(cleaned_data.get(f, 0) or 0 for f in self.PCT_FIELDS)
        if total <= 0 or total > 100:  # [B8]
            raise forms.ValidationError(
                f'Active percentages must add up to more than 0% and no more than 100% (currently {total:g}%).')
        return cleaned_data


class FinalizeForm(forms.Form):
    product = forms.ModelChoiceField(queryset=ProductFormulation.objects.filter(active=True))
    dose = forms.FloatField(min_value=engine.MIN_DOSE_PPM, max_value=engine.MAX_DOSE_PPM)
