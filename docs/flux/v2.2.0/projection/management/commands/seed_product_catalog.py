from django.core.management import BaseCommand
from django.db import transaction

from projection.models.product import ProductFormulation, FormulationIngredient
from projection.services.constants import PRODUCT_CATALOG


class Command(BaseCommand):
    help = 'Seeds the fixed "Kem Watreat" antiscalant product catalog used by the RO Projection Engine.'

    @transaction.atomic
    def handle(self, *args, **options):
        for name, recipe in PRODUCT_CATALOG.items():
            formulation, created = ProductFormulation.objects.get_or_create(name=name, defaults={'is_custom': False})
            if created:
                self.stdout.write(self.style.SUCCESS(f"Created formulation: {name}"))
            else:
                self.stdout.write(f"Formulation already exists: {name}")

            for ingredient, active_fraction in recipe.items():
                FormulationIngredient.objects.update_or_create(
                    formulation=formulation, ingredient=ingredient,
                    defaults={'active_fraction': active_fraction},
                )

        self.stdout.write(self.style.SUCCESS(
            f"Product catalog seeded: {ProductFormulation.objects.filter(is_custom=False).count()} formulations."))
