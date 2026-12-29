"""Tests for Milestone 4A: Built-in Local MCP Server (`python -m verice --mcp` and `POST /api/mcp`)."""
from __future__ import annotations

import ast
import io
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import openpyxl

from verice import VERSIONE, mcp_server, server

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


def test_python311_syntax_mcp_server():
    path = SRC_DIR / "verice" / "mcp_server.py"
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))


def test_mcp_stdio_subprocess_end_to_end_all_tools(tmp_path):
    # Note: indice_progetto forbids /tmp directly unless subfolder is inside a non-/tmp parent OR
    # wait — valida_cartella_locale forbids /tmp itself, NOT subdirectories like tmp_path / "corpus"!
    corpus_dir = tmp_path / "audit_corpus"
    corpus_dir.mkdir()
    data_dir = tmp_path / "verice_data"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Controls"
    ws.append(["Control_ID", "Window", "Status"])
    ws.append(["CT-01", "24 hours", "Enabled"])
    ws.append(["CT-02", "7 days", "Disabled"])
    buf = io.BytesIO()
    wb.save(buf)
    (corpus_dir / "controls.xlsx").write_bytes(buf.getvalue())
    (corpus_dir / "policy.md").write_text(
        "# Incident Policy\n\nControl IR-05: Breach containment report must be filed within 48 hours.\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["VERICE_DATI"] = str(data_dir)

    proc = subprocess.Popen(
        [sys.executable, "-m", "verice", "--mcp", "--allow-folder", str(corpus_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin and proc.stdout

    def rpc(req_id: int, method: str, params: dict | None = None) -> dict:
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}) + "\n"
        proc.stdin.write(line.encode("utf-8"))
        proc.stdin.flush()
        resp_line = proc.stdout.readline()
        assert resp_line, proc.stderr.read().decode("utf-8", errors="ignore")
        return json.loads(resp_line.decode("utf-8"))

    try:
        # 1. initialize + notifications/initialized + ping + tools/list
        init_res = rpc(1, "initialize", {"protocolVersion": "2024-11-05"})
        assert init_res["result"]["protocolVersion"] == "2024-11-05"
        assert init_res["result"]["serverInfo"] == {"name": "verice-epistemic-mcp", "version": VERSIONE}

        # Notification produces no stdout reply
        proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8"))
        proc.stdin.flush()

        assert rpc(2, "ping")["result"] == {}
        tools = rpc(3, "tools/list")["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        assert tool_names == [
            "verice_list_workspaces",
            "verice_compile_folder",
            "verice_query_sql",
            "verice_lookup_evidence",
            "verice_verify_claims",
        ]

        # 2. verice_compile_folder
        comp = rpc(
            4,
            "tools/call",
            {
                "name": "verice_compile_folder",
                "arguments": {"folder_path": str(corpus_dir), "workspace_name": "MCP Test Corpus"},
            },
        )["result"]
        assert comp["isError"] is False
        pid = comp["structuredContent"]["project_id"]
        assert comp["structuredContent"]["summary"]["documents"] == 2
        assert comp["structuredContent"]["summary"]["materialized_rows"] == 2

        # 3. verice_list_workspaces
        listed = rpc(5, "tools/call", {"name": "verice_list_workspaces", "arguments": {}})["result"]
        assert any(w["project_id"] == pid and w["compiled"] is True for w in listed["structuredContent"]["workspaces"])

        # 4. verice_query_sql (valid SELECT + blocked DROP TABLE)
        sql_ok = rpc(
            6,
            "tools/call",
            {
                "name": "verice_query_sql",
                "arguments": {"project_id": pid, "sql": 'SELECT * FROM "tbl_t1" ORDER BY _row_index'},
            },
        )["result"]
        assert sql_ok["isError"] is False
        assert len(sql_ok["structuredContent"]["rows"]) == 2

        sql_bad = rpc(
            7,
            "tools/call",
            {
                "name": "verice_query_sql",
                "arguments": {"project_id": pid, "sql": "DROP TABLE spans"},
            },
        )["result"]
        assert sql_bad["isError"] is True
        assert "EpistemicSQLError" in sql_bad["structuredContent"]["error"]

        # 5. verice_lookup_evidence
        looked = rpc(
            8,
            "tools/call",
            {
                "name": "verice_lookup_evidence",
                "arguments": {"project_id": pid, "query": "IR-05"},
            },
        )["result"]
        assert looked["isError"] is False
        assert any("48 hours" in sp["verbatim_masked"] for sp in looked["structuredContent"]["spans"])

        # 6. verice_verify_claims; an AI client cannot record a human judgment, so the conflict stays
        ver = rpc(
            9,
            "tools/call",
            {
                "name": "verice_verify_claims",
                "arguments": {
                    "project_id": pid,
                    "claims": [
                        "Control CT-01 Window is 1 day.",
                        "Control CT-02 Status is Enabled.",
                    ],
                },
            },
        )["result"]["structuredContent"]
        assert [r["verdict"] for r in ver["results"]] == ["VERIFIED", "CONFIRMED_CONFLICT"]
        conflict_item = ver["results"][1]

        rec = rpc(
            10,
            "tools/call",
            {
                "name": "verice_record_judgment",
                "arguments": {
                    "project_id": pid,
                    "action": "dismiss_false_positive",
                    "fingerprint": conflict_item["fingerprint"],
                    "claim": conflict_item["claim"],
                    "span_id": conflict_item["evidence_span_id"],
                    "note": "Waived during maintenance window",
                },
            },
        )
        assert "Unknown tool" in rec["error"]["message"]

        ver_after = rpc(
            11,
            "tools/call",
            {
                "name": "verice_verify_claims",
                "arguments": {"project_id": pid, "claims": ["Control CT-02 Status is Enabled."]},
            },
        )["result"]["structuredContent"]["results"][0]
        assert ver_after["verdict"] == "CONFIRMED_CONFLICT"
        assert ver_after["stage"] == "invariant_judge"
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0


def test_mcp_content_length_framing_and_http_loopback_security(tmp_path):
    # Test Content-Length stdio framing directly in-memory
    req_bytes = json.dumps({"jsonrpc": "2.0", "id": 42, "method": "ping"}).encode("utf-8")
    in_buf = io.BytesIO(f"Content-Length: {len(req_bytes)}\r\n\r\n".encode("ascii") + req_bytes)
    out_buf = io.BytesIO()
    assert mcp_server.run_stdio_server(data_dir=tmp_path / "d1", stdin=in_buf, stdout=out_buf) == 0
    raw_reply = out_buf.getvalue()
    assert raw_reply.startswith(b"Content-Length:")
    _, body = raw_reply.split(b"\r\n\r\n", 1)
    assert json.loads(body.decode("utf-8")) == {"jsonrpc": "2.0", "id": 42, "result": {}}

    # Test loopback HTTP POST /api/mcp + X-Verice protection
    app = server.crea_app(tmp_path / "d2", scopri_motori=list, docker=False)
    unauth = TestClient(app, base_url="http://127.0.0.1")
    assert unauth.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 403

    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})
    r_init = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r_init.status_code == 200
    assert len(r_init.json()["result"]["tools"]) == 5

    r_notif = client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r_notif.status_code == 202
