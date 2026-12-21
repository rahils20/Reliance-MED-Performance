from uuid import uuid4

from django.contrib.auth.models import User
from django.db import models

from mixins.models import SystemMixin
from projection.services.constants import INGREDIENT_CHOICES


class ProductFormulation(SystemMixin, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    name = models.CharField(max_length=256, unique=True)
    is_custom = models.BooleanField(default=False, help_text='True for one-off blends built from the AI '
                                                              'formulation engine rather than the fixed catalog.')
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def as_dose_map(self):
        """{ingredient_key: active_fraction} — the shape the chemistry engine consumes."""
        return {i.ingredient: i.active_fraction for i in self.ingredients.all()}

    def is_pure_polymer(self):
        """Same rule as engine.calculate_effective_scaling: only polymers (SMBS ignored)."""
        from projection.services.engine import POLYMERS
        ingredients = set(self.as_dose_map().keys())
        return bool(ingredients) and ingredients.issubset(set(POLYMERS) | {'smbs'})

    def has_polymer(self):
        """Same rule as engine.run_expert_simulation (SMBS is not a polymer)."""
        from projection.services.engine import POLYMERS
        return any(i in POLYMERS for i in self.as_dose_map().keys())


class FormulationIngredient(models.Model):
    formulation = models.ForeignKey(ProductFormulation, on_delete=models.CASCADE, related_name='ingredients')
    ingredient = models.CharField(max_length=20, choices=INGREDIENT_CHOICES)
    active_fraction = models.FloatField(help_text='Fraction of the neat product that is this active ingredient, '
                                                   'e.g. 0.40 for 40%.')

    class Meta:
        unique_together = ('formulation', 'ingredient')
        ordering = ['ingredient']

    def __str__(self):
        return f"{self.formulation.name} - {self.get_ingredient_display()} ({self.active_fraction})"
