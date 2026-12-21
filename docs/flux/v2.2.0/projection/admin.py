from django.contrib import admin

from projection.models.analysis import Analysis
from projection.models.product import ProductFormulation, FormulationIngredient
from projection.models.report import AnalysisReport


class FormulationIngredientInline(admin.TabularInline):
    model = FormulationIngredient
    extra = 1


@admin.register(ProductFormulation)
class ProductFormulationAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_custom', 'active', 'created_by', 'created_at')
    list_filter = ('is_custom', 'active')
    search_fields = ('name',)
    inlines = [FormulationIngredientInline]


@admin.register(Analysis)
class AnalysisAdmin(admin.ModelAdmin):
    list_display = ('name', 'site', 'status', 'selected_product', 'selected_dose', 'created_by', 'created_at')
    list_filter = ('status', 'membrane_type')
    search_fields = ('name',)


@admin.register(AnalysisReport)
class AnalysisReportAdmin(admin.ModelAdmin):
    list_display = ('analysis', 'generated_at')
