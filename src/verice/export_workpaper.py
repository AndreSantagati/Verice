"""Audit & Verification Workpaper Exporter (`.xlsx`, `.docx`, `.md`).

Generates auditor-grade deliverables from a project's compiled `epistemic.sqlite` summary,
tri-state falsification results (`CONFIRMED_CONFLICT`, `COVERAGE_UNKNOWN`, `VERIFIED`),
Human Epistemic Ledger judgments, and Coverage & Limitations ledger.

Pure Python 3.11+ core module (`openpyxl` + `python-docx`). Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import io
import re
from typing import Any

import docx
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import epistemic as EP
from . import i18n

# Rows that are not the outcome of an audit; they are never counted among the verified claims.
NOT_AUDITED = "NOT_AUDITED"
ANALYST_DECISION = "ANALYST_DECISION"

_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "report_title": "Verice Epistemic Verification Workpaper",
        "sheet_summary": "Executive Summary",
        "sheet_matrix": "Findings & Controls Matrix",
        "sheet_coverage": "Coverage & Limitations",
        "project": "Project Workspace",
        "generated_utc": "Generated (UTC)",
        "metric": "Metric",
        "value": "Value",
        "docs_active": "Active Documents",
        "docs_superseded": "Superseded Revisions",
        "spans_total": "Compiled Evidence Spans",
        "tables_rows": "Materialized Tables / Rows",
        "xrefs_total": "Resolved Waivers & Cross-References",
        "ledger_total": "Human Ledger Judgments",
        "conflicts": "Confirmed Conflicts",
        "unknowns": "Coverage Unknowns",
        "verified": "Verified Claims",
        "suppressed": "False Alarms Suppressed (Defender / Ledger)",
        "audit_status": "Audit",
        "audit_none": "NO AUDIT WAS RUN: the rows below come from the documents and the ledger, nothing was verified.",
        "unchecked": "Claims Left Unchecked",
        "not_checkable": "Sentences Not Checkable (no value, code or obligation)",
        "col_idx": "#",
        "col_verdict": "Verdict",
        "col_stage": "Verification Stage",
        "col_claim": "Claim / Control Requirement",
        "col_span": "Citation ID",
        "col_doc": "Source Document",
        "col_quote": "Verbatim Evidence (Secret-Masked)",
        "col_reason": "Audit Reasoning",
        "cov_id": "Gap ID",
        "cov_doc": "Document",
        "cov_page": "Page",
        "cov_type": "Gap Type",
        "cov_status": "Status",
        "cov_detail": "Disclosure Detail",
        "cov_open": "Open (Unresolved)",
        "cov_resolved": "Resolved via Local OCR",
        "no_gaps": "No unreadable files, unread scanned pages or locked files were detected.",
    },
    "it": {
        "report_title": "Carta di Lavoro di Verifica Epistemica Verice",
        "sheet_summary": "Riepilogo Esecutivo",
        "sheet_matrix": "Matrice Rilievi e Controlli",
        "sheet_coverage": "Copertura e Limitazioni",
        "project": "Progetto",
        "generated_utc": "Generato (UTC)",
        "metric": "Indicatore",
        "value": "Valore",
        "docs_active": "Documenti in Vigore",
        "docs_superseded": "Revisioni Superate",
        "spans_total": "Span di Evidenza Compilati",
        "tables_rows": "Tabelle Materializzate / Righe",
        "xrefs_total": "Deroghe e Riferimenti Incrociati",
        "ledger_total": "Decisioni nel Registro Umano",
        "conflicts": "Conflitti Confermati",
        "unknowns": "Copertura Ignota",
        "verified": "Affermazioni Verificate",
        "suppressed": "Falsi Allarmi Soppressi (Defender / Registro)",
        "audit_status": "Audit",
        "audit_none": "NESSUN AUDIT ESEGUITO: le righe sotto vengono dai documenti e dal registro, nulla è stato verificato.",
        "unchecked": "Affermazioni Non Controllate",
        "not_checkable": "Frasi Non Controllabili (senza valori, codici o obblighi)",
        "col_idx": "#",
        "col_verdict": "Esito",
        "col_stage": "Stadio di Verifica",
        "col_claim": "Affermazione / Requisito",
        "col_span": "ID Citazione",
        "col_doc": "Documento Fonte",
        "col_quote": "Estratto Verbatim (Segreti Mascherati)",
        "col_reason": "Motivazione di Verifica",
        "cov_id": "ID Lacuna",
        "cov_doc": "Documento",
        "cov_page": "Pagina",
        "cov_type": "Tipo Lacuna",
        "cov_status": "Stato",
        "cov_detail": "Dettaglio Limitazione",
        "cov_open": "Aperta (Non risolta)",
        "cov_resolved": "Risolta tramite OCR Locale",
        "no_gaps": "Nessun file illeggibile, pagina scansionata non letta o file protetto rilevato.",
    },
}


def safe_filename_slug(name: str) -> str:
    folded = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "verice").strip()).strip("_.")
    return (folded[:48] or "verice_project").lower()


def _counts(audit_results: list[dict]) -> dict[str, int]:
    return {
        "conflicts": sum(1 for r in audit_results if r.get("verdict") == EP.VERDICT_CONFLICT),
        "unknowns": sum(1 for r in audit_results if r.get("verdict") == EP.VERDICT_UNKNOWN),
        "verified": sum(1 for r in audit_results if r.get("verdict") == EP.VERDICT_VERIFIED),
        "suppressed": sum(1 for r in audit_results if r.get("defender_suppressed")),
    }


def _summary_rows(
    project_name: str,
    ts_utc: str,
    summary: dict[str, Any],
    audit_results: list[dict],
    L: dict[str, str],
    scope: dict[str, Any] | None = None,
) -> list[tuple[str, Any]]:
    cnt = _counts(audit_results)
    scope = scope or {}
    limits = [] if scope.get("audited", True) else [(L["audit_status"], L["audit_none"])]
    limits += [
        (L[label], int(scope[key]))
        for label, key in (("unchecked", "claims_unchecked"), ("not_checkable", "sentences_not_checkable"))
        if scope.get(key) is not None
    ]
    return [
        (L["project"], project_name),
        (L["generated_utc"], ts_utc),
        *limits,
        (L["docs_active"], int(summary.get("active_documents", 0))),
        (L["docs_superseded"], int(summary.get("superseded_documents", 0))),
        (L["spans_total"], int(summary.get("spans", 0))),
        (
            L["tables_rows"],
            f"{int(summary.get('tables', 0))} / {int(summary.get('materialized_rows', 0))}",
        ),
        (L["xrefs_total"], int(summary.get("xrefs", 0))),
        (L["ledger_total"], int(summary.get("human_ledger_entries", 0))),
        (L["conflicts"], cnt["conflicts"]),
        (L["unknowns"], cnt["unknowns"]),
        (L["verified"], cnt["verified"]),
        (L["suppressed"], cnt["suppressed"]),
    ]


def export_workpaper_xlsx(
    *,
    project_name: str,
    summary: dict[str, Any],
    audit_results: list[dict],
    coverage_gaps: list[dict],
    locale: str = "en",
    scope: dict[str, Any] | None = None,
) -> bytes:
    """Build a multi-sheet `.xlsx` audit workpaper using `openpyxl`."""
    loc = i18n.normalize_locale(locale)
    L = _LABELS[loc]
    ts_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    wb = openpyxl.Workbook()
    header_fill = PatternFill(fill_type="solid", fgColor="2F5D50")
    header_font = Font(bold=True, color="FFFFFF")
    wrap_top = Alignment(vertical="top", wrap_text=True)

    verdict_fills = {
        EP.VERDICT_CONFLICT: PatternFill(fill_type="solid", fgColor="FBE8E6"),
        EP.VERDICT_UNKNOWN: PatternFill(fill_type="solid", fgColor="FBEFD2"),
        EP.VERDICT_VERIFIED: PatternFill(fill_type="solid", fgColor="E1ECE7"),
    }

    # Sheet 1: Executive Summary
    ws1 = wb.active
    ws1.title = L["sheet_summary"][:31]
    ws1.append([L["metric"], L["value"]])
    for cell in ws1[1]:
        cell.fill = header_fill
        cell.font = header_font
    for k, v in _summary_rows(project_name, ts_utc, summary, audit_results, L, scope):
        ws1.append([k, v])
    ws1.freeze_panes = "A2"
    ws1.column_dimensions["A"].width = 42
    ws1.column_dimensions["B"].width = 36

    # Sheet 2: Findings & Controls Matrix
    ws2 = wb.create_sheet(title=L["sheet_matrix"][:31])
    matrix_headers = [
        L["col_idx"],
        L["col_verdict"],
        L["col_stage"],
        L["col_claim"],
        L["col_span"],
        L["col_doc"],
        L["col_quote"],
        L["col_reason"],
    ]
    ws2.append(matrix_headers)
    for cell in ws2[1]:
        cell.fill = header_fill
        cell.font = header_font

    for idx, item in enumerate(audit_results, start=1):
        verdict = str(item.get("verdict") or EP.VERDICT_UNKNOWN)
        sid = str(item.get("evidence_span_id") or "")
        ws2.append([
            idx,
            verdict,
            str(item.get("stage") or ""),
            str(item.get("claim") or ""),
            f"[{sid}]" if sid and not sid.startswith("[") else sid,
            str(item.get("evidence_filename") or ""),
            str(item.get("evidence_verbatim") or ""),
            str(item.get("reasoning") or ""),
        ])
        row_idx = ws2.max_row
        vfill = verdict_fills.get(verdict)
        if vfill is not None:
            ws2.cell(row=row_idx, column=2).fill = vfill
        for col_i in range(1, len(matrix_headers) + 1):
            ws2.cell(row=row_idx, column=col_i).alignment = wrap_top

    ws2.freeze_panes = "A2"
    for col_i, width in enumerate((6, 22, 18, 46, 14, 26, 52, 44), start=1):
        ws2.column_dimensions[get_column_letter(col_i)].width = width

    # Sheet 3: Coverage & Limitations
    ws3 = wb.create_sheet(title=L["sheet_coverage"][:31])
    cov_headers = [
        L["cov_id"],
        L["cov_doc"],
        L["cov_page"],
        L["cov_type"],
        L["cov_status"],
        L["cov_detail"],
    ]
    ws3.append(cov_headers)
    for cell in ws3[1]:
        cell.fill = header_fill
        cell.font = header_font

    if not coverage_gaps:
        ws3.append(["—", "—", "—", "complete", "OK", L["no_gaps"]])
    else:
        for g in coverage_gaps:
            resolved = bool(g.get("resolved_by_ocr"))
            ws3.append([
                g.get("gap_id", ""),
                str(g.get("filename") or g.get("doc_id") or ""),
                g.get("page_num") if g.get("page_num") is not None else "",
                str(g.get("gap_type") or ""),
                L["cov_resolved"] if resolved else L["cov_open"],
                str(g.get("detail") or ""),
            ])
    ws3.freeze_panes = "A2"
    for col_i, width in enumerate((10, 28, 10, 24, 24, 56), start=1):
        ws3.column_dimensions[get_column_letter(col_i)].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_workpaper_docx(
    *,
    project_name: str,
    summary: dict[str, Any],
    audit_results: list[dict],
    coverage_gaps: list[dict],
    locale: str = "en",
    scope: dict[str, Any] | None = None,
) -> bytes:
    """Build a structured `.docx` verification report using `python-docx`."""
    loc = i18n.normalize_locale(locale)
    L = _LABELS[loc]
    ts_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    doc = docx.Document()
    doc.add_heading(f"{L['report_title']} — {project_name}", level=1)

    doc.add_heading(L["sheet_summary"], level=2)
    s_rows = _summary_rows(project_name, ts_utc, summary, audit_results, L, scope)
    s_tbl = doc.add_table(rows=len(s_rows) + 1, cols=2)
    s_tbl.cell(0, 0).text = L["metric"]
    s_tbl.cell(0, 1).text = L["value"]
    for i, (k, v) in enumerate(s_rows, start=1):
        s_tbl.cell(i, 0).text = str(k)
        s_tbl.cell(i, 1).text = str(v)

    doc.add_heading(L["sheet_matrix"], level=2)
    if audit_results:
        m_tbl = doc.add_table(rows=len(audit_results) + 1, cols=5)
        for c_i, h in enumerate(
            (L["col_idx"], L["col_verdict"], L["col_claim"], L["col_span"], L["col_reason"])
        ):
            m_tbl.cell(0, c_i).text = h
        for idx, item in enumerate(audit_results, start=1):
            sid = str(item.get("evidence_span_id") or "")
            cite = f"[{sid}]" if sid and not sid.startswith("[") else sid
            doc_fn = str(item.get("evidence_filename") or "")
            m_tbl.cell(idx, 0).text = str(idx)
            m_tbl.cell(idx, 1).text = str(item.get("verdict") or "")
            m_tbl.cell(idx, 2).text = str(item.get("claim") or "")
            m_tbl.cell(idx, 3).text = f"{cite} {doc_fn}".strip()
            m_tbl.cell(idx, 4).text = str(item.get("reasoning") or "")

        for idx, item in enumerate(audit_results, start=1):
            quote = str(item.get("evidence_verbatim") or "").strip()
            if quote:
                sid = str(item.get("evidence_span_id") or "")
                p = doc.add_paragraph()
                p.add_run(f"#{idx} [{sid}] ({item.get('evidence_filename') or ''}): ").bold = True
                p.add_run(quote[:600])

    doc.add_heading(L["sheet_coverage"], level=2)
    if not coverage_gaps:
        doc.add_paragraph(L["no_gaps"])
    else:
        for g in coverage_gaps:
            status = L["cov_resolved"] if g.get("resolved_by_ocr") else L["cov_open"]
            doc.add_paragraph(
                f"[{g.get('gap_type')}] {g.get('filename') or g.get('doc_id')} "
                f"(p.{g.get('page_num') or '—'}) — {status}: {g.get('detail') or ''}"
            )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_workpaper_markdown(
    *,
    project_name: str,
    summary: dict[str, Any],
    audit_results: list[dict],
    coverage_gaps: list[dict],
    locale: str = "en",
    scope: dict[str, Any] | None = None,
) -> bytes:
    """Build a GFM `.md` verification workpaper."""
    loc = i18n.normalize_locale(locale)
    L = _LABELS[loc]
    ts_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    lines = [
        f"# {L['report_title']} — {project_name}",
        "",
        f"## {L['sheet_summary']}",
        "",
        f"| {L['metric']} | {L['value']} |",
        "| --- | --- |",
    ]
    for k, v in _summary_rows(project_name, ts_utc, summary, audit_results, L, scope):
        lines.append(f"| {k} | {v} |")

    lines.extend(["", f"## {L['sheet_matrix']}", ""])
    lines.append(
        f"| {L['col_idx']} | {L['col_verdict']} | {L['col_claim']} | {L['col_span']} | {L['col_doc']} | {L['col_reason']} |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for idx, item in enumerate(audit_results, start=1):
        sid = str(item.get("evidence_span_id") or "")
        cite = f"[{sid}]" if sid and not sid.startswith("[") else (sid or "—")
        esc = lambda s: str(s or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {idx} | {esc(item.get('verdict'))} | {esc(item.get('claim'))} | {esc(cite)} | "
            f"{esc(item.get('evidence_filename'))} | {esc(item.get('reasoning'))} |"
        )

    lines.extend(["", f"## {L['sheet_coverage']}", ""])
    if not coverage_gaps:
        lines.append(f"- {L['no_gaps']}")
    else:
        for g in coverage_gaps:
            status = L["cov_resolved"] if g.get("resolved_by_ocr") else L["cov_open"]
            lines.append(
                f"- **{g.get('gap_type')}** (`{g.get('filename') or g.get('doc_id')}`, "
                f"p.{g.get('page_num') or '—'}) — *{status}*: {g.get('detail') or ''}"
            )
    return ("\n".join(lines) + "\n").encode("utf-8")
