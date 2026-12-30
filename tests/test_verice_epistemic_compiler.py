"""Tests for Verice v0.3 Two-Tier Epistemic SQLite Compiler (`verice.epistemic.compiler` & `store`)."""
import io
import json
import os

import docx
import openpyxl
import pymupdf

from verice import epistemic as EP


def _make_xlsx_bytes(sheets: dict[str, tuple[list[str], list[list]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, (headers, rows) in sheets.items():
        if first:
            ws = wb.active
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(title=name)
        ws.append(headers)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_docx_bytes(headings_and_paras: list[tuple[str, str]], tables: list[list[list[str]]] = ()) -> bytes:
    d = docx.Document()
    for kind, text in headings_and_paras:
        if kind.startswith("h"):
            d.add_heading(text, level=int(kind[1:]))
        else:
            d.add_paragraph(text)
    for tbl in tables:
        t = d.add_table(rows=len(tbl), cols=len(tbl[0]))
        for r_i, row in enumerate(tbl):
            for c_i, val in enumerate(row):
                t.cell(r_i, c_i).text = val
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(pages_text: list[str]) -> bytes:
    pdf = pymupdf.open()
    for txt in pages_text:
        page = pdf.new_page(width=595, height=842)
        if txt:
            page.insert_text((72, 100), txt, fontsize=11)
    data = pdf.tobytes()
    pdf.close()
    return data


def test_tier0_xlsx_lifts_500_row_ceiling_and_sets_0600_permissions(tmp_path):
    db_file = tmp_path / "epistemic.sqlite"
    rows = [[f"SRV-{i:04d}", "prod", 99.9 if i % 2 == 0 else 95.5, "active"] for i in range(1, 5601)]
    xlsx_data = _make_xlsx_bytes({"Inventory": (["Asset ID", "Environment", "SLA_Pct", "Status"], rows)})

    with EP.EpistemicStore(db_file) as store:
        info = EP.compile_tier0(store, filename="asset_inventory.xlsx", data=xlsx_data)
        assert info["doc_type"] == "xlsx" and info["tables"] == 1
        summary = store.summary()
        assert summary["materialized_rows"] == 5600
        assert summary["coverage_gaps_unresolved"] == 0

        res = EP.query_table_sql(
            store,
            "SELECT asset_id, sla_pct, _span_id FROM tbl_t1 WHERE asset_id = 'SRV-5542'",
        )
        assert res["row_count"] == 1
        assert res["rows"][0]["sla_pct"] == 99.9
        assert res["provenance_spans"] == ["T1:r5542"]

    if os.name != "nt":
        assert (db_file.stat().st_mode & 0o777) == 0o600


def _pdf_with_table() -> bytes:
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((60, 60), "Table of the backup windows agreed for every service of the company.")
    for i in range(4):
        page.draw_line((60, 100 + 25 * i), (360, 100 + 25 * i))
    for i in range(3):
        page.draw_line((60 + 150 * i, 100), (60 + 150 * i, 175))
    for r, row in enumerate((("Service", "Window"), ("Mail", "4 hours"), ("Web", "8 hours"))):
        for c, cell in enumerate(row):
            page.insert_text((70 + 150 * c, 118 + 25 * r), cell)
    return pdf.tobytes()


def test_the_tables_of_an_uploaded_pdf_are_read_once_and_compile_to_the_same_content(monkeypatch):
    from verice import tabelle_doc as TD
    from verice.epistemic import compiler as C
    data = _pdf_with_table()

    def content():
        with EP.EpistemicStore(":memory:") as s:
            info = EP.compile_tier0(s, filename="w.pdf", data=data)
            return info["tables"], [tuple(r) for r in s.db.execute("SELECT span_id, verbatim_masked FROM spans ORDER BY 1")]

    read_now = content()
    assert read_now[0] == 1 and TD.prendi_tabelle_pdf(data) is None
    TD.estrai_pdf_strutturato("w.pdf", data)

    def read_again(*a, **k):
        raise AssertionError("the PDF was read twice")
    with monkeypatch.context() as m:
        m.setattr(C.pdfplumber, "open", read_again)
        assert content() == read_now
    assert TD.prendi_tabelle_pdf(data) is None and content() == read_now


def test_only_a_few_read_pdfs_are_kept():
    from verice import tabelle_doc as TD
    for i in range(6):
        TD._ricorda_tabelle_pdf(b"%d" % i, [[i]])
    assert [TD.prendi_tabelle_pdf(b"%d" % i) for i in range(6)] == [None, None, [[2]], [[3]], [[4]], [[5]]]


def test_many_writes_go_back_to_the_safe_setting_even_after_an_error(tmp_path):
    with EP.EpistemicStore(tmp_path / "x.sqlite") as s:
        level = lambda: s.db.execute("PRAGMA synchronous").fetchone()[0]
        before = level()
        try:
            with s.many_writes():
                assert level() == 1
                raise ValueError
        except ValueError:
            pass
        assert level() == before == 2


def test_span_ids_continue_after_the_highest_and_ignore_other_kinds():
    with EP.EpistemicStore(":memory:") as s:
        assert s.next_prose_span_id() == "S1"
        s.upsert_document(doc_id="d", filename="d.txt", sha256="", doc_type="txt")
        for sid in ("S9", "S10", "S11:x", "F40", "Sx99"):
            s.db.execute("INSERT INTO spans (span_id, doc_id, span_kind, verbatim_masked, sha256_masked) VALUES (?, 'd', 'prose', 'x', 'x')", (sid,))
        assert (s.next_prose_span_id(), s.next_finding_span_id()) == ("S12", "F41")


def test_tier0_pdf_bounding_boxes_scanned_page_detection_png_render_and_local_ocr():
    pdf_bytes = _make_pdf_bytes([
        "Section 1. Access Policy\nControl AC-01 requires MFA within 24 hours for all administrators.",
        "",  # Page 2 has no text layer -> scanned/blank page gap
    ])
    with EP.EpistemicStore(":memory:") as store:
        info = EP.compile_tier0(store, filename="access_policy.pdf", data=pdf_bytes)
        assert info["doc_type"] == "pdf" and info["spans"] >= 1
        summary = store.summary()
        assert summary["coverage_gaps_unresolved"] == 1

        sp = EP.inspect_span(store, "S1")
        assert sp is not None and sp["page_num"] == 1
        assert isinstance(sp["bbox"], list) and len(sp["bbox"]) == 4

        rendered = EP.render_pdf_page_png(pdf_bytes, 1, dpi=100)
        assert rendered["png_bytes"].startswith(b"\x89PNG\r\n\x1a\n")
        assert rendered["page_count"] == 2 and rendered["width_pt"] == 595.0

        # Opt-in Local OCR resolves page 2 gap and masks any secret discovered on the scanned page
        fake_token = "sk-proj-FAKEFAKEFAKEFAKEFAKE9999"
        ocr_res = EP.run_local_ocr(
            store,
            doc_id=info["doc_id"],
            pdf_bytes=pdf_bytes,
            vision_fn=lambda _png, pnum: f"Scanned Annex p.{pnum}: Waiver EX-77 waives AC-01. Key={fake_token}",
        )
        assert ocr_res["pages_ocred"] == 1 and ocr_res["engine"] == "vision_llm"
        assert store.summary()["coverage_gaps_unresolved"] == 0

        waiver_lookup = EP.lookup_entity(store, "AC-01", follow_waivers=True)
        assert any(x["edge_type"] == "waives" for x in waiver_lookup["xrefs"])
        all_text = " ".join(r[0] for r in store.db.execute("SELECT verbatim_masked FROM spans"))
        assert fake_token not in all_text


def test_tier0_docx_revision_supersession_and_secret_masking(tmp_path):
    rev1 = _make_docx_bytes(
        [("h1", "Backup Policy Rev 1"), ("p", "Control BK-02: backups run every 7 days.")],
        [[["Control", "RPO", "Status"], ["BK-02", "7 days", "Active"]]],
    )
    rev2 = _make_docx_bytes(
        [
            ("h1", "Backup Policy Rev 2"),
            ("p", "Control BK-02: backups run every 4 hours. Authorization: Bearer FAKE_SECRET_TOKEN_123456"),
        ],
        [[["Control", "RPO", "Status"], ["BK-02", "4 hours", "Active"]]],
    )
    db_path = tmp_path / "rev.sqlite"
    with EP.EpistemicStore(db_path) as store:
        d1 = EP.compile_tier0(store, filename="backup_policy_rev1.docx", data=rev1, finalize=False)
        d2 = EP.compile_tier0(store, filename="backup_policy_rev2.docx", data=rev2, finalize=True)

        c1 = EP.check_revision_currency(store, d1["doc_id"])
        c2 = EP.check_revision_currency(store, d2["doc_id"])
        assert c1["is_superseded"] is True and c1["superseded_by"]["doc_id"] == d2["doc_id"]
        assert c2["is_superseded"] is False

        active_lookup = EP.lookup_entity(store, "BK-02", include_superseded=False)
        assert all(not sp["is_superseded"] for sp in active_lookup["spans"])
        assert any("4 hours" in sp["verbatim_masked"] for sp in active_lookup["spans"])

    raw_sqlite_bytes = db_path.read_bytes()
    assert b"FAKE_SECRET_TOKEN_123456" not in raw_sqlite_bytes


def test_tier0_security_trivy_and_nmap_multihop_join():
    nmap_out = (
        "Starting Nmap 7.94\n"
        "Nmap scan report for gw-01 (10.10.0.5)\n"
        "PORT     STATE SERVICE VERSION\n"
        "443/tcp  open  https   nginx 1.24.0\n"
        "6379/tcp open  redis   Redis key-value store 7.0.5\n"
    ).encode("utf-8")
    trivy_json = json.dumps({
        "SchemaVersion": 2,
        "Results": [{
            "Target": "rootfs",
            "Vulnerabilities": [{
                "VulnerabilityID": "CVE-2026-1111",
                "PkgName": "redis",
                "InstalledVersion": "7.0.5",
                "FixedVersion": "7.0.15",
                "Severity": "CRITICAL",
                "Title": "Redis buffer overflow",
            }],
        }],
    }).encode("utf-8")
    assets_csv = "Asset,Criticality,Owner\ngw-01,critical,secops@example.com\n".encode("utf-8")

    with EP.EpistemicStore(":memory:") as store:
        EP.compile_tier0(store, filename="perimeter.nmap", data=nmap_out, finalize=False)
        EP.compile_tier0(store, filename="trivy_rootfs.json", data=trivy_json, finalize=False)
        EP.compile_tier0(store, filename="assets.csv", data=assets_csv, finalize=True)

        joined = EP.lookup_entity(store, "gw-01", follow_waivers=True)
        edge_types = {x["edge_type"] for x in joined["xrefs"]}
        assert "exposes_service" in edge_types
        assert "amplifies_risk" in edge_types


def test_tier1_slm_atomic_compiler_commit_gate_rejects_hallucinations():
    md = (
        "# Incident Response\n\n"
        "Article 9: Critical incidents under NIS2 must be notified within 24 hours to CSIRT.\n"
    ).encode("utf-8")

    def fake_slm(_messages, _schema):
        return json.dumps({
            "claims": [
                {
                    "entity_key": "NIS2-ART9",
                    "attribute": "notification_deadline",
                    "value_raw": "24 hours",
                    "polarity": "affirmative",
                    "scope_filter": "critical incidents",
                    "verbatim_anchor": "notified within 24 hours",
                },
                {
                    # Hallucinated number (72 hours not in span) -> MUST be rejected by commit gate!
                    "entity_key": "NIS2-ART9",
                    "attribute": "final_report",
                    "value_raw": "72 hours",
                    "polarity": "affirmative",
                    "scope_filter": "",
                    "verbatim_anchor": "notified within 24 hours",
                },
                {
                    # Fabricated verbatim anchor -> MUST be rejected by commit gate!
                    "entity_key": "NIS2-ART9",
                    "attribute": "fine",
                    "value_raw": "10%",
                    "polarity": "affirmative",
                    "scope_filter": "",
                    "verbatim_anchor": "anchor that is nowhere in the text",
                },
            ]
        })

    with EP.EpistemicStore(":memory:") as store:
        EP.compile_tier0(store, filename="ir_policy.md", data=md)
        res = EP.compile_tier1_slice(store, llm_call=fake_slm, max_spans=5)
        assert res["spans_processed"] == 1
        assert res["claims_accepted"] == 1
        assert res["claims_rejected_by_gate"] == 2
        assert store.summary()["tier1_pending_documents"] == 0
