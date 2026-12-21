from django.urls import path

from projection.views import analysis as view_analysis

urlpatterns = [
    path('', view_analysis.AnalysisList.as_view(), name='projectionList'),
    path('create/', view_analysis.AnalysisCreate.as_view(), name='projectionCreate'),
    path('acid-dose-preview/', view_analysis.acid_dose_preview, name='projectionAcidDosePreview'),
    path('efficiency-grid/', view_analysis.efficiency_grid, name='projectionEfficiencyGrid'),
    path('<uuid:pk>/edit/', view_analysis.AnalysisUpdate.as_view(), name='projectionUpdate'),
    path('<uuid:pk>/results/', view_analysis.AnalysisResults.as_view(), name='projectionResults'),
    path('<uuid:pk>/report/', view_analysis.AnalysisDetail.as_view(), name='projectionDetail'),
    path('<uuid:pk>/report/download/<str:fmt>/', view_analysis.report_download, name='projectionReportDownload'),
]
