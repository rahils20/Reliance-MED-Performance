import django_tables2 as tables

from projection.models.analysis import Analysis


class AnalysisTable(tables.Table):
    title = 'RO Projection Analyses'
    name = tables.LinkColumn('projectionResults', args=[tables.A('pk')], verbose_name='Analysis')

    class Meta:
        model = Analysis
        fields = ('name', 'site', 'membrane_type', 'status', 'selected_product', 'selected_dose', 'created_by',
                  'created_at')
        attrs = {"class": "table table-sm font-size-sm table-bordered", "thead": {"class": "thead-light"}}
        template_name = 'mixins/bootstrap4.html'
        order_by = '-created_at'

    @staticmethod
    def render_name(record: Analysis):
        return record.name or f"Analysis {str(record.id)[:8]}"
