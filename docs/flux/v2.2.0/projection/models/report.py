from uuid import uuid4

from django.db import models

from projection.models.analysis import Analysis


def report_docx_upload_to(instance, filename):
    return f'projection/reports/{instance.analysis_id}/{filename}'


def report_pdf_upload_to(instance, filename):
    return f'projection/reports/{instance.analysis_id}/{filename}'


class AnalysisReport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    analysis = models.OneToOneField(Analysis, on_delete=models.CASCADE, related_name='report')
    docx_file = models.FileField(upload_to=report_docx_upload_to, blank=True, null=True)
    pdf_file = models.FileField(upload_to=report_pdf_upload_to, blank=True, null=True)
    generated_at = models.DateTimeField(auto_now_add=True)
    engine_version = models.CharField(max_length=32, blank=True)

    def __str__(self):
        return f"Report for {self.analysis}"
