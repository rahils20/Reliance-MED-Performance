import django_filters
from django.forms import TextInput

from master.models.site import Site
from projection.models.analysis import Analysis
from projection.models.product import ProductFormulation


class AnalysisFilter(django_filters.FilterSet):
    name = django_filters.CharFilter(lookup_expr='icontains', label='Name', widget=TextInput(
        attrs={'class': 'form-control', 'placeholder': 'Search By Name'}))
    site = django_filters.ModelChoiceFilter(queryset=Site.objects.filter(active=True), label='Site',
                                            empty_label='All sites')
    status = django_filters.ChoiceFilter(choices=Analysis.STATUS_CHOICES, label='Status', empty_label='All statuses')
    selected_product = django_filters.ModelChoiceFilter(queryset=ProductFormulation.objects.all(),
                                                        label='Selected product', empty_label='All products')

    class Meta:
        model = Analysis
        fields = ['name', 'site', 'status', 'selected_product']

    def __init__(self, data=None, queryset=None, *, request=None, prefix=None):
        super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
        for field_name in ['site', 'status', 'selected_product']:
            self.filters[field_name].field.widget.attrs.update({'class': 'form-control'})
