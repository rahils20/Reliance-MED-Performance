from uuid import uuid4

from django.db import models

from master.models.site import Site
from mixins.models import SystemMixin
from projection.models.product import ProductFormulation
from projection.services.constants import DEFAULT_IONS, MEMBRANE_TYPE_CHOICES, MEMBRANE_BWRO, ACID_CHOICES, \
    ACID_H2SO4


class Analysis(SystemMixin, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)

    DRAFT = 'draft'
    FINALIZED = 'finalized'
    STATUS_CHOICES = (
        (DRAFT, 'Draft'),
        (FINALIZED, 'Finalized'),
    )

    site = models.ForeignKey(Site, on_delete=models.SET_NULL, null=True, blank=True)
    name = models.CharField(max_length=256, blank=True, help_text='Optional label, e.g. the plant/train name.')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=DRAFT)

    # Operational parameters
    feed_flow_m3_hr = models.FloatField(default=10.0, verbose_name='Feed Flow Rate (m3/hr)')
    feed_temp_c = models.FloatField(default=25.0, verbose_name='Feed Temperature (C)')
    membrane_type = models.CharField(max_length=10, choices=MEMBRANE_TYPE_CHOICES, default=MEMBRANE_BWRO)
    recovery_pct = models.FloatField(default=75.0, verbose_name='System Recovery (%)')
    salt_rejection_pct = models.FloatField(default=99.0, verbose_name='Membrane Salt Rejection (%)')

    # Chemical pre-treatment (pH & acid)
    feed_ph = models.FloatField(default=7.5, verbose_name='Raw Feed pH')
    acid_type = models.CharField(max_length=20, choices=ACID_CHOICES, default=ACID_H2SO4, verbose_name='Acid')
    auto_optimize_acid = models.BooleanField(default=True, verbose_name='Auto-Optimize Acid Dose')
    target_index = models.FloatField(default=2.5, verbose_name='Target Concentrate LSI / S&DSI (before antiscalant)',
                                     help_text='Used by auto-optimize. Set at or below the limit of the antiscalant '
                                               'you intend to use.')
    treated_ph_manual = models.FloatField(default=7.5, verbose_name='Adjusted Feed pH (Manual Acid Dosing)')
    # No longer used: engine v2.2.0 calculates the permeate pH [D6]. Kept so no migration is needed.
    permeate_ph = models.FloatField(default=6.0, verbose_name='Permeate pH (RO Water)')

    # Ion balance adjustments
    auto_balance_na_cl = models.BooleanField(default=False, verbose_name='Calculate Na/Cl to Balance')
    scale_to_target_tds = models.BooleanField(default=False, verbose_name='Scale all ions proportionally to match '
                                                                          'Target TDS')
    target_tds_override = models.FloatField(null=True, blank=True, verbose_name='Override Target TDS (mg/L)')

    # Ion concentrations (mg/L)
    ion_ca = models.FloatField(default=DEFAULT_IONS['Ca'], verbose_name='Calcium (Ca++)')
    ion_mg = models.FloatField(default=DEFAULT_IONS['Mg'], verbose_name='Magnesium (Mg++)')
    ion_na = models.FloatField(default=DEFAULT_IONS['Na'], verbose_name='Sodium (Na+)')
    ion_k = models.FloatField(default=DEFAULT_IONS['K'], verbose_name='Potassium (K+)')
    ion_nh4 = models.FloatField(default=DEFAULT_IONS['NH4'], verbose_name='Ammonium (NH4+)')
    ion_ba = models.FloatField(default=DEFAULT_IONS['Ba'], verbose_name='Barium (Ba++)')
    ion_sr = models.FloatField(default=DEFAULT_IONS['Sr'], verbose_name='Strontium (Sr++)')
    ion_fe = models.FloatField(default=DEFAULT_IONS['Fe'], verbose_name='Iron (as Fe2+)')
    ion_al = models.FloatField(default=DEFAULT_IONS['Al'], verbose_name='Aluminium (Al+++)')
    ion_hco3 = models.FloatField(default=DEFAULT_IONS['HCO3'], verbose_name='Bicarbonate (HCO3-)')
    ion_cl = models.FloatField(default=DEFAULT_IONS['Cl'], verbose_name='Chloride (Cl-)')
    ion_so4 = models.FloatField(default=DEFAULT_IONS['SO4'], verbose_name='Sulfate (SO4--)')
    ion_f = models.FloatField(default=DEFAULT_IONS['F'], verbose_name='Fluoride (F-)')
    ion_no3 = models.FloatField(default=DEFAULT_IONS['NO3'], verbose_name='Nitrate (NO3-)')
    ion_po4 = models.FloatField(default=DEFAULT_IONS['PO4'], verbose_name='Phosphate (PO4---)')
    ion_co3 = models.FloatField(default=DEFAULT_IONS['CO3'], verbose_name='Carbonate (CO3--)')
    ion_sio2 = models.FloatField(default=DEFAULT_IONS['SiO2'], verbose_name='Silica (SiO2)')
    ion_co2 = models.FloatField(default=DEFAULT_IONS['CO2'], verbose_name='Carbon Dioxide (CO2)')

    # Final engineering selection
    selected_product = models.ForeignKey(ProductFormulation, on_delete=models.SET_NULL, null=True, blank=True)
    selected_dose = models.FloatField(null=True, blank=True, verbose_name='Finalized Dose (ppm)')

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'Analyses'

    def __str__(self):
        return self.name or f"RO Analysis {self.id}"

    def ions(self):
        """Raw feed ion concentrations as the dict shape the chemistry engine expects."""
        return {
            'Ca': self.ion_ca, 'Mg': self.ion_mg, 'Na': self.ion_na, 'K': self.ion_k, 'NH4': self.ion_nh4,
            'Ba': self.ion_ba, 'Sr': self.ion_sr, 'Fe': self.ion_fe, 'Al': self.ion_al,
            'HCO3': self.ion_hco3, 'Cl': self.ion_cl, 'SO4': self.ion_so4, 'F': self.ion_f,
            'NO3': self.ion_no3, 'PO4': self.ion_po4, 'CO3': self.ion_co3, 'SiO2': self.ion_sio2,
            'CO2': self.ion_co2,
        }
