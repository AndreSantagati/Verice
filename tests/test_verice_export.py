"""Tests for Milestone 3A: `.xlsx`, `.docx`, and `.md` Audit & Verification Workpaper Exporter."""
from __future__ import annotations

import ast
import io
from pathlib import Path

import docx
from fastapi.testclient import TestClient
import openpyxl

from verice import export_workpaper as EW
from verice import server

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_python311_syntax_export_workpaper():
    path = REPO_ROOT / "src" / "verice" / "export_workpaper.py"
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))


def test_export_xlsx_docx_and_markdown_bilingual():
    summary = {
        "active_documents": 3,
        "superseded_documents": 1,
        "spans": 42,
        "tables": 2,
        "materialized_rows": 1200,
        "xrefs": 4,
        "human_ledger_entries": 1,
    }
    audit_results = [
        {
            "verdict": "CONFIRMED_CONFLICT",
            "stage": "invariant_judge",
            "claim": "Control IR-01 deadline is 72 hours.",
            "evidence_span_id": "S2",
            "evidence_filename": "nis2_policy.pdf",
            "evidence_verbatim": "Control IR-01: Early warning within 24 hours.",
            "reasoning": "Claimed 72h vs active 24h.",
            "defender_suppressed": False,
        },
        {
            "verdict": "VERIFIED",
            "stage": "human_ledger",
            "claim": "Asset AST-0950 Patch_Window is 240 minutes.",
            "evidence_span_id": "T1:r950",
            "evidence_filename": "cmdb.xlsx",
            "evidence_verbatim": "Asset_ID: AST-0950 | Patch_Window: 4 hours",
            "reasoning": "Equivalent 240m == 4h.",
            "defender_suppressed": True,
        },
        {
            "verdict": "COVERAGE_UNKNOWN",
            "stage": "coverage_gate",
            "claim": "Annex C defines satellite fallback.",
            "evidence_span_id": "",
            "evidence_filename": "",
            "evidence_verbatim": "",
            "reasoning": "1 unread scanned page.",
            "defender_suppressed": False,
        },
    ]
    gaps = [
        {
            "gap_id": 1,
            "filename": "nis2_policy.pdf",
            "page_num": 3,
            "gap_type": "scanned_page_unocred",
            "resolved_by_ocr": 0,
            "detail": "nis2_policy.pdf p.3: scanned page (0 chars).",
        }
    ]

    xlsx_bytes = EW.export_workpaper_xlsx(
        project_name="ACME NIS2 Audit",
        summary=summary,
        audit_results=audit_results,
        coverage_gaps=gaps,
        locale="en",
    )
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["Executive Summary", "Findings & Controls Matrix", "Coverage & Limitations"]
    ws_mat = wb["Findings & Controls Matrix"]
    assert ws_mat["B2"].value == "CONFIRMED_CONFLICT"
    assert ws_mat["E2"].value == "[S2]"
    assert ws_mat["E3"].value == "[T1:r950]"
    ws_cov = wb["Coverage & Limitations"]
    assert ws_cov["D2"].value == "scanned_page_unocred"

    docx_bytes = EW.export_workpaper_docx(
        project_name="Audit NIS2 Italia",
        summary=summary,
        audit_results=audit_results,
        coverage_gaps=gaps,
        locale="it",
    )
    d = docx.Document(io.BytesIO(docx_bytes))
    full_text = "\n".join(p.text for p in d.paragraphs)
    assert "Carta di Lavoro di Verifica Epistemica Verice" in full_text
    assert "nis2_policy.pdf" in full_text
    assert len(d.tables) == 2

    md_text = EW.export_workpaper_markdown(
        project_name="ACME NIS2 Audit",
        summary=summary,
        audit_results=audit_results,
        coverage_gaps=gaps,
        locale="en",
    ).decode("utf-8")
    assert "## Findings & Controls Matrix" in md_text
    assert "`nis2_policy.pdf`" in md_text


def test_epistemic_export_http_endpoint_xlsx_docx_md(tmp_path):
    app = server.crea_app(tmp_path / "dati", scopri_motori=list, docker=False)
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})

    r_proj = client.post("/api/progetti", json={"nome": "Q4 Vendor Review"})
    assert r_proj.status_code == 200
    pid = r_proj.json()["id"]

    r_up = client.post(
        f"/api/progetti/{pid}/file",
        content=b"Control,Threshold,Status\nCT-01,24 hours,Enabled\nCT-02,7 days,Disabled\n",
        headers={"Content-Type": "application/octet-stream", "X-File-Name": "controls.csv"},
    )
    assert r_up.status_code == 200

    draft = "Control CT-01 Threshold is 1 day.\nControl CT-02 Status is Enabled."
    r_xlsx = client.post(
        f"/api/epistemic/{pid}/export",
        json={"format": "xlsx", "draft_text": draft},
    )
    assert r_xlsx.status_code == 200
    assert "spreadsheetml.sheet" in r_xlsx.headers["content-type"]
    assert "q4_vendor_review_workpaper.xlsx" in r_xlsx.headers["content-disposition"]

    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
    ws = wb["Findings & Controls Matrix"]
    verdicts = [ws.cell(row=r, column=2).value for r in range(2, ws.max_row + 1)]
    assert verdicts == ["VERIFIED", "CONFIRMED_CONFLICT"]

    r_docx = client.post(f"/api/epistemic/{pid}/export", json={"format": "docx"})
    assert r_docx.status_code == 200
    assert "wordprocessingml.document" in r_docx.headers["content-type"]

    r_md = client.post(f"/api/epistemic/{pid}/export", json={"format": "md", "draft_text": draft})
    assert r_md.status_code == 200
    assert b"CONFIRMED_CONFLICT" in r_md.content
