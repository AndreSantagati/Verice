"""Tests for Epistemic Operators, Read-Only SQL Authorizer Sandbox, and `/api/epistemic/*` routes."""
import base64
import json

from fastapi.testclient import TestClient
import pytest

from verice import epistemic as EP
from verice import motori
from verice.server import crea_app
from test_verice_epistemic_compiler import _make_pdf_bytes, _make_xlsx_bytes


def _test_client(tmp_path, chat_fn=None):
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen3.5:4b"])
    app = crea_app(
        tmp_path / "dati",
        scopri_motori=lambda: [m],
        docker=False,
        rileva_hardware=lambda: {
            "sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0, "ram_libera_gib": 8.0,
            "gpu": [], "memoria_unificata": False, "disco_libero_gib": 100.0,
        },
        info=lambda *_: {},
        rileva_kv=lambda: {"tipo": "f16"},
    )
    if chat_fn is not None:
        from verice import server
        server.chat_stream = chat_fn
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def test_sql_authorizer_blocks_mutations_pragmas_attach_and_timeouts(tmp_path):
    db_path = tmp_path / "sandbox.sqlite"
    csv_bytes = "Control,Hours,Status\nCT-01,4,Active\nCT-02,24,Active\n".encode("utf-8")
    with EP.EpistemicStore(db_path) as store:
        EP.compile_tier0(store, filename="controls.csv", data=csv_bytes)

        ok = EP.query_table_sql(store, "SELECT control, hours, _span_id FROM tbl_t1 ORDER BY hours")
        assert ok["row_count"] == 2 and ok["provenance_spans"] == ["T1:r1", "T1:r2"]

        forbidden = [
            "DROP TABLE tbl_t1",
            "DELETE FROM tbl_t1",
            "INSERT INTO tbl_t1 VALUES (3, 'T1:r3', 'CT-03', 8, 'Active')",
            "UPDATE tbl_t1 SET hours = 999",
            "PRAGMA writable_schema = ON",
            "ATTACH DATABASE ':memory:' AS aux",
            "SELECT * FROM tbl_t1; DROP TABLE tbl_t1",
        ]
        for bad_sql in forbidden:
            with pytest.raises(EP.EpistemicSQLError):
                EP.query_table_sql(store, bad_sql)

        # Recursive CTE infinite cross-join must trip the progress-handler timeout
        runaway = (
            "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r WHERE x < 50000000) "
            "SELECT SUM(x) FROM r"
        )
        with pytest.raises(EP.EpistemicSQLTimeoutError):
            EP.query_table_sql(store, runaway, timeout_ms=60)


def test_bidirectional_waiver_traversal_and_coverage_unknown_gate():
    policy = (
        "# Section 3. Cryptography\n"
        "Control CR-10: All internal services must enforce TLS 1.3.\n\n"
        "# Annex B. Approved Waivers\n"
        "Waiver EX-04 waives CR-10 for legacy telemetry collector SRV-09 until 2027-03-31.\n"
    ).encode("utf-8")
    scanned_pdf = _make_pdf_bytes(["", ""])

    with EP.EpistemicStore(":memory:") as store:
        EP.compile_tier0(store, filename="crypto_policy.md", data=policy, finalize=False)
        EP.compile_tier0(store, filename="scanned_annex.pdf", data=scanned_pdf, finalize=True)

        # Querying CR-10 surfaces Annex B's incoming `waives` edge even though Section 3 never mentions EX-04
        res = EP.lookup_entity(store, "What does CR-10 require?", follow_waivers=True)
        assert any("EX-04" in x["linked_verbatim"] and x["edge_type"] == "waives" for x in res["xrefs"])

        # Asking about an absent topic while scanned_annex.pdf has unread pages -> COVERAGE_UNKNOWN
        cov = EP.verify_absence_against_coverage(store, "quantum HSM key ceremony")
        assert cov["status"] == "COVERAGE_UNKNOWN"
        assert len(cov["open_coverage_gaps"]) == 2


def test_epistemic_api_routes_status_span_table_pdf_page_sql_and_ledger(tmp_path):
    c = _test_client(tmp_path)
    proj = c.post("/api/progetti", json={"nome": "Audit NIS2"}).json()
    pid = proj["id"]

    xlsx = _make_xlsx_bytes({"Controls": (["Control", "Window", "Owner"], [["CT-12", "4 hours", "SOC"]])})
    pdf = _make_pdf_bytes(["Policy Clause 4.2: Control CT-12 requires patching within 240 minutes."])

    r1 = c.post(
        f"/api/progetti/{pid}/file",
        json={"nome": "controls.xlsx", "contenuto_b64": base64.b64encode(xlsx).decode()},
    )
    r2 = c.post(
        f"/api/progetti/{pid}/file",
        json={"nome": "policy.pdf", "contenuto_b64": base64.b64encode(pdf).decode()},
    )
    assert r1.status_code == 200 and r2.status_code == 200

    st = c.get(f"/api/epistemic/{pid}/status").json()
    assert st["summary"]["documents"] == 2 and st["summary"]["tables"] == 1
    pdf_doc = next(d for d in st["documents"] if d["doc_type"] == "pdf")

    # Render PDF page PNG via Inspector endpoint
    page_resp = c.get(f"/api/epistemic/{pid}/page/{pdf_doc['doc_id']}/1")
    assert page_resp.status_code == 200 and page_resp.headers["content-type"] == "image/png"
    assert page_resp.content.startswith(b"\x89PNG")
    assert float(page_resp.headers["x-page-width-pt"]) > 0

    # Inspect spreadsheet row span [T1:r1] and table window
    sp = c.get(f"/api/epistemic/{pid}/span/T1:r1").json()
    assert sp["table_id"] == "T1" and "CT-12" in sp["verbatim_masked"]
    tbl = c.get(f"/api/epistemic/{pid}/table/T1", params={"row": 1}).json()
    assert tbl["loaded_rows"] == 1 and tbl["rows"][0]["control"] == "CT-12"

    # Read-only SQL endpoint works and rejects mutations
    sql_ok = c.post(f"/api/epistemic/{pid}/sql", json={"sql": "SELECT control, window FROM tbl_t1"})
    assert sql_ok.status_code == 200 and sql_ok.json()["rows"][0]["window"] == "4 hours"
    sql_bad = c.post(f"/api/epistemic/{pid}/sql", json={"sql": "DROP TABLE tbl_t1"})
    assert sql_bad.status_code == 400

    # Record Human Ledger decision and run deterministic SSE audit
    led = c.post(
        f"/api/epistemic/{pid}/ledger",
        json={
            "fingerprint": "abcd1234ef56",
            "action": "confirm_conflict",
            "note": "Analyst confirmed SLA breach",
            "claim_preview": "CT-12 window is 48 hours",
            "span_id": "T1:r1",
        },
    )
    assert led.status_code == 200 and led.json()["ok"] is True
    assert len(c.get(f"/api/epistemic/{pid}/ledger").json()["entries"]) == 1

    audit_resp = c.post(
        f"/api/epistemic/{pid}/audit",
        json={
            "draft_text": "- Control CT-12 patching window is 240 minutes.\n- Control CT-12 patching window is 48 hours.",
            "deterministic_only": True,
        },
    )
    assert audit_resp.status_code == 200
    events = [json.loads(line[5:]) for line in audit_resp.text.split("\n\n") if line.startswith("data:")]
    done = events[-1]
    assert done["type"] == "complete"
    assert done["summary"]["verified_claims"] == 1
    assert done["summary"]["confirmed_conflicts"] == 1
