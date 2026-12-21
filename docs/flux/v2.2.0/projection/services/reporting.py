"""Word (.docx) and PDF report generation for a finalized Analysis.

Both formats follow the engine v2.2.0 report (`engine.build_docx_report`)  [W5][D2]: summary generated from the
results (product claim only where the model verified it, [D1]), treatment specification, the original
"Thermodynamic Projection (Before vs After)" table and charts (scaling intensity, precipitate mass at risk,
scaling suppression curve), concentrate vs product limits, water analysis, assumptions and disclaimer.

One timestamp, taken once in the report time zone, is printed in both files  [W7].
Charts are the engine's in-memory matplotlib charts, reused as PNGs in the PDF.
"""
import base64
import io

from django.template.loader import render_to_string
from django.utils import timezone
from weasyprint import HTML

from projection.services import engine
from projection.services import projection as svc


def report_meta(analysis, proj, formulation, dose, generated_at):
    return {
        "product": svc.display_name(formulation), "recipe": formulation.as_dose_map(), "dose": dose,
        "recovery_pct": analysis.recovery_pct, "rejection_pct": analysis.salt_rejection_pct,
        "feed_flow": analysis.feed_flow_m3_hr, "temp_c": analysis.feed_temp_c,
        "membrane_type": analysis.get_membrane_type_display(), "feed_ph": analysis.feed_ph,
        "entered_ions": proj["entered_ions"], "generated_at": generated_at,
        "site": " / ".join(x for x in [analysis.site.name if analysis.site else "", analysis.name] if x) or None,
    }


def report_context(analysis, proj, formulation, dose, generated_at):
    """Values shared by the PDF template and the on-screen report page. Contains no recipe."""
    meta = report_meta(analysis, proj, formulation, dose, generated_at)
    recipe = meta.pop("recipe")
    name = meta["product"]
    sg = engine.PRODUCT_SG.get(name, engine.DEFAULT_PRODUCT_SG)
    acid = engine.ACIDS[proj["acid"]]
    comparison = engine.treatment_comparison(proj, name, recipe, dose)
    return {
        "meta": meta,
        "summary": engine.summary_text(proj, name, dose, analysis.recovery_pct, recipe),
        "warnings": proj["warnings"],
        "feal_advisory": proj["feal_advisory"],
        "generated_at_text": generated_at.astimezone(engine.REPORT_TZ).strftime('%Y-%m-%d %H:%M')
                             + " " + engine.REPORT_TZ_LABEL,
        "engine_version": engine.ENGINE_VERSION,
        "product_sg": sg,
        "product_lph": dose * analysis.feed_flow_m3_hr / 1000.0 / sg,
        "acid_lph": proj["acid_dose_ppm"] * analysis.feed_flow_m3_hr / 1000.0 / acid["sg"],
        "comparison": comparison,
        "mass_rows": [{"salt": s, "before": b, "after": a} for s, b, a in
                      zip(comparison["mass_salts"], comparison["mass_before"], comparison["mass_after"])],
        "curve_labels": [c["label"] for c in comparison["curve"]],
        "curve_rows": [{"dose": d, "values": [c["values"][i] for c in comparison["curve"]]}
                       for i, d in enumerate(comparison["curve_doses"])],   # "Comprehensive Kinetic Matrix"
        "lsi_safe_limit": engine.LSI_SAFE_LIMIT,
        "limit_rows": svc.limit_rows(proj, name),
        "limit_label": engine._limit_label(),                          # [C5]
        "limits_are_placeholders": engine.PRODUCT_LIMITS_ARE_PLACEHOLDERS,
        "ion_rows": svc.ion_rows(proj),
        "assumptions": engine.ASSUMPTIONS,
        "disclaimer": engine.DISCLAIMER,
    }


def _b64(png):
    return base64.b64encode(png).decode() if png else None


def build_pdf(analysis, proj, formulation, dose, generated_at):
    context = report_context(analysis, proj, formulation, dose, generated_at)
    comparison = context["comparison"]
    context.update({
        "analysis": analysis, "proj": proj, "dose": dose, "product_name": context["meta"]["product"],
        "before_after_chart_b64": _b64(engine._chart_png("before_after", proj, comparison)),
        "mass_chart_b64": _b64(engine._chart_png("mass", proj, comparison)),
        "curve_chart_b64": _b64(engine._chart_png("curve", proj, comparison)),
    })
    html_string = render_to_string('projection/report_pdf.html', context)
    pdf_stream = io.BytesIO()
    HTML(string=html_string).write_pdf(pdf_stream, presentational_hints=True)
    return pdf_stream.getvalue()


def generate_reports(analysis, proj, formulation, dose):
    """Builds and returns (docx_bytes, pdf_bytes, generated_at) for a finalized analysis."""
    generated_at = timezone.now().astimezone(engine.REPORT_TZ)
    docx_bytes = engine.build_docx_report(proj, report_meta(analysis, proj, formulation, dose, generated_at))
    pdf_bytes = build_pdf(analysis, proj, formulation, dose, generated_at)
    return docx_bytes, pdf_bytes, generated_at
