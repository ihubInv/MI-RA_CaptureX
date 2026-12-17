"""Calibration report per profile version (FR-28): PDF plus the JSON document.

Rendered with WeasyPrint from HTML (the Docker image ships its system
libraries); falls back to ReportLab where WeasyPrint cannot load, e.g. a
Windows workstation without GTK.
"""

from __future__ import annotations

import html
import io
from typing import Any, Dict, List, Mapping, Optional


def _f(v: Any, nd: int = 3) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return html.escape(str(v))


def report_html(doc: Mapping[str, Any], extras: Optional[Mapping[str, Any]] = None) -> str:
    q = doc.get("quality", {})
    prov = doc.get("provenance", {})
    rows = []
    for c in doc["cameras"]:
        C = c.get("center_m") or [None, None, None]
        K = c["K"]
        rows.append(
            "<tr>"
            f"<td>{_f(c['camera_id'])}</td><td>{_f(K[0][0], 1)}</td><td>{_f(K[1][1], 1)}</td>"
            f"<td>{_f(K[0][2], 1)}</td><td>{_f(K[1][2], 1)}</td>"
            f"<td>{_f(None if C[0] is None else C[0] * 1000, 1)}</td><td>{_f(None if C[1] is None else C[1] * 1000, 1)}</td>"
            f"<td>{_f(None if C[2] is None else C[2] * 1000, 1)}</td>"
            f"<td>{_f(c.get('rms_px'))}</td><td>{_f(c.get('p95_px'))}</td><td>{_f(c.get('n_obs'))}</td>"
            "</tr>"
        )
    graph = (extras or {}).get("graph") or {}
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>MI-RA CaptureX rig v{_f(doc['rig_version'])}</title>
<style>
 body {{ font-family: "DejaVu Sans", Arial, sans-serif; font-size: 10pt; color: #222; }}
 h1 {{ font-size: 16pt; margin-bottom: 2px; }} h2 {{ font-size: 12pt; margin-top: 18px; }}
 table {{ border-collapse: collapse; width: 100%; }} th, td {{ border: 1px solid #bbb; padding: 3px 5px; text-align: right; }}
 th {{ background: #eee; }} td:first-child, th:first-child {{ text-align: left; }}
 .kv td {{ text-align: left; }} .muted {{ color: #666; }}
</style></head><body>
<h1>MI-RA CaptureX calibration report &mdash; rig v{_f(doc['rig_version'])}</h1>
<div class="muted">Status {_f(doc.get('status'))} &middot; approved by {_f(doc.get('approved_by'))} at {_f(doc.get('approved_at'))}</div>
<h2>Quality</h2>
<table class="kv">
<tr><td>Mean reprojection error</td><td>{_f(q.get('mean_reproj_px'))} px</td></tr>
<tr><td>95th percentile reprojection error</td><td>{_f(q.get('p95_reproj_px'))} px</td></tr>
<tr><td>Scale check error</td><td>{_f(q.get('scale_error_mm'), 2)} mm</td></tr>
<tr><td>Reference camera</td><td>{_f(graph.get('reference'))}</td></tr>
</table>
<h2>World frame</h2>
<p>Right-handed, metres, Z up, origin at the capture volume centre, X toward the rig's front marker.
Board {_f(doc['board'].get('id'))}: {_f(doc['board'].get('square_mm'), 2)} mm squares, {_f(doc['board'].get('dictionary'))}.</p>
<h2>Cameras</h2>
<table><tr><th>Camera</th><th>fx</th><th>fy</th><th>cx</th><th>cy</th><th>X mm</th><th>Y mm</th><th>Z mm</th><th>RMS px</th><th>p95 px</th><th>obs</th></tr>
{''.join(rows)}</table>
<h2>Provenance</h2>
<table class="kv">
<tr><td>Sessions</td><td>{_f(', '.join(prov.get('sessions', [])))}</td></tr>
<tr><td>Software</td><td>{_f(prov.get('software'))}</td></tr>
<tr><td>Git commit</td><td>{_f(prov.get('git_commit'))}</td></tr>
<tr><td>Parameters</td><td>{_f(prov.get('parameters'))}</td></tr>
</table>
</body></html>"""


def render_pdf(doc: Mapping[str, Any], extras: Optional[Mapping[str, Any]] = None) -> bytes:
    page = report_html(doc, extras)
    try:
        from weasyprint import HTML  # type: ignore[import-not-found]

        return HTML(string=page).write_pdf()
    except Exception:  # noqa: BLE001 - WeasyPrint missing or its system libraries absent
        return _reportlab_pdf(doc)


def _reportlab_pdf(doc: Mapping[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    styles = getSampleStyleSheet()
    q = doc.get("quality", {})
    prov = doc.get("provenance", {})
    story: List[Any] = [
        Paragraph(f"MI-RA CaptureX calibration report - rig v{doc['rig_version']}", styles["Title"]),
        Paragraph(f"Status {doc.get('status')} - approved by {doc.get('approved_by') or '-'} at {doc.get('approved_at') or '-'}", styles["Normal"]),
        Spacer(1, 8),
        Paragraph(
            f"Mean reprojection {_f(q.get('mean_reproj_px'))} px; p95 {_f(q.get('p95_reproj_px'))} px; scale error {_f(q.get('scale_error_mm'), 2)} mm",
            styles["Normal"],
        ),
        Spacer(1, 8),
    ]
    data: List[List[Any]] = [["Camera", "fx", "fy", "cx", "cy", "X mm", "Y mm", "Z mm", "RMS px", "p95 px", "obs"]]
    for c in doc["cameras"]:
        C = c.get("center_m") or [0, 0, 0]
        K = c["K"]
        data.append([
            c["camera_id"], f"{K[0][0]:.1f}", f"{K[1][1]:.1f}", f"{K[0][2]:.1f}", f"{K[1][2]:.1f}",
            f"{C[0] * 1000:.1f}", f"{C[1] * 1000:.1f}", f"{C[2] * 1000:.1f}",
            _f(c.get("rms_px")), _f(c.get("p95_px")), _f(c.get("n_obs")),
        ])
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    story += [t, Spacer(1, 10), Paragraph(f"Sessions: {', '.join(prov.get('sessions', []))}; software {prov.get('software')}; commit {prov.get('git_commit')}", styles["Normal"])]
    SimpleDocTemplate(buf, pagesize=landscape(A4), title=f"MI-RA CaptureX rig v{doc['rig_version']}").build(story)
    return buf.getvalue()


def report_json(doc: Mapping[str, Any], extras: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    return {"profile": dict(doc), **dict(extras or {})}
