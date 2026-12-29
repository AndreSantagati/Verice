"""Headless Chrome end-to-end UI tests for Verice v0.3 Split-Pane Epistemic Workbench."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

import openpyxl
import pymupdf
import pytest

from verice import motori, server
from verice.server import crea_app

CHROME = os.environ.get("VERICE_CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
if not CHROME:
    pytest.skip("VERICE_CHROME non configurato", allow_module_level=True)

websockets = pytest.importorskip("websockets.sync.client", reason="websockets non installato")
from websockets.exceptions import ConnectionClosed  # noqa: E402

OPZIONI = [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-background-networking",
    "--window-size=1360,900",
]
GIB = 2 ** 30
HW_TEST = {
    "sistema": "Linux",
    "cpu": "x",
    "thread": 8,
    "ram_gib": 32.0,
    "ram_libera_gib": 16.0,
    "gpu": [{"nome": "GPU", "vram_gib": 8.0, "fonte": "registro"}],
    "memoria_unificata": False,
    "disco_libero_gib": 100.0,
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _read_devtools_port(port_file: Path, proc, timeout_s: float = 25.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited ({proc.returncode})")
        try:
            lines = port_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        if len(lines) >= 2 and lines[0].strip().isdigit() and lines[1].strip():
            return lines[0].strip()
        time.sleep(0.05)
    raise RuntimeError("DevToolsActivePort timeout")


class _ChromeTab:
    def __init__(self, profile_dir: Path):
        self.ws = None
        self.proc = subprocess.Popen(
            [CHROME, *OPZIONI, f"--user-data-dir={profile_dir}", "--remote-debugging-port=0", "about:blank"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            port = _read_devtools_port(profile_dir / "DevToolsActivePort", self.proc)
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            ws_url = None
            deadline = time.monotonic() + 10.0
            while ws_url is None:
                tabs = json.loads(direct.open(f"http://127.0.0.1:{port}/json/list", timeout=10).read())
                ws_url = next((t["webSocketDebuggerUrl"] for t in tabs if t.get("type") == "page"), None)
                if ws_url is None:
                    if time.monotonic() > deadline:
                        raise RuntimeError("No page tab in Chrome")
                    time.sleep(0.05)
            self.ws = websockets.connect(ws_url, max_size=None, open_timeout=10)
        except BaseException:
            self.close()
            raise
        self.seq = 0

    def send(self, method: str, **params) -> dict:
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv(timeout=30))
            if msg.get("id") == self.seq:
                assert "error" not in msg, msg
                return msg["result"]

    def eval(self, expr: str):
        r = self.send("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in r, r["exceptionDetails"]
        return r["result"].get("value")

    def wait_for(self, js_predicate: str, timeout_s: float = 12.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            val = self.eval(f"Boolean({js_predicate})")
            if val:
                return
            time.sleep(0.05)
        raise AssertionError(f"Timed out waiting for: {js_predicate}")

    def close(self):
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:  # noqa: BLE001
            pass
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(10)


@pytest.fixture
def epistemic_server(tmp_path, monkeypatch):
    import uvicorn

    def fake_stream(motore, nome, messaggi, **kw):
        yield {
            "tipo": "testo",
            "testo": "Early warning notification is 24 hours [S2] and asset SLA is 4 hours [T1:r2], not `[S999]`.",
        }
        yield {"tipo": "fine", "motivo": "stop", "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", fake_stream)

    def discover():
        return [
            motori.Motore(
                "ollama",
                "Ollama",
                "http://127.0.0.1:11434",
                ["gemma4:e4b"],
                {"gemma4:e4b": int(8.9 * GIB)},
            )
        ]

    app = crea_app(
        tmp_path / "dati",
        scopri_motori=discover,
        docker=False,
        rileva_hardware=lambda: HW_TEST,
        rileva_kv=lambda: {"tipo": "f16"},
        in_memoria=lambda m: {"gestibile": True, "raggiungibile": True, "modelli": []},
    )
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 15.0
    while not srv.started:
        if not th.is_alive() or time.monotonic() > deadline:
            pytest.fail("uvicorn failed to start")
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(10)
    if th.is_alive():
        srv.force_exit = True
        th.join(5)


@pytest.fixture
def tab(tmp_path, epistemic_server):
    for attempt in range(3):
        t = None
        try:
            t = _ChromeTab(tmp_path / f"chrome_ep_{attempt}")
            t.send("Page.navigate", url=epistemic_server + "/")
            deadline = time.monotonic() + 15.0
            while True:
                try:
                    if t.eval(
                        "document.readyState === 'complete' && typeof stato !== 'undefined' && "
                        "stato.caricati && window.VericeI18n && window.VericeInspector"
                    ):
                        break
                except AssertionError:
                    pass
                if time.monotonic() > deadline:
                    pytest.fail("Workbench failed to initialize")
                time.sleep(0.05)
            break
        except (ConnectionClosed, RuntimeError, OSError):
            if t is not None:
                t.close()
            if attempt == 2:
                raise
    yield t
    t.close()


def _make_sample_pdf() -> bytes:
    doc = pymupdf.open()
    try:
        p = doc.new_page(width=595, height=842)
        p.insert_textbox(pymupdf.Rect(64, 64, 520, 120), "Section 1. NIS2 Incident Policy", fontsize=12)
        p.insert_textbox(
            pymupdf.Rect(64, 150, 520, 230),
            "Control IR-01: Early warning notification to CSIRT must be sent within 24 hours.",
            fontsize=11,
        )
        return doc.tobytes()
    finally:
        doc.close()


def _make_sample_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CMDB"
    ws.append(["Asset_ID", "SLA", "Status"])
    ws.append(["AST-001", "24 hours", "Enabled"])
    ws.append(["AST-002", "4 hours", "Disabled"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_bilingual_en_default_live_it_switch_and_persistence(tab, epistemic_server):
    # Fresh installation defaults to English ("en")
    tab.wait_for("document.documentElement.lang === 'en' && document.querySelector('#nuova').textContent.includes('New conversation')")
    assert tab.eval("document.querySelector('#invia').textContent") == "Send"
    assert tab.eval("document.querySelector('#chip-locale').textContent") == "Local only"

    # Switch live to Italian ("it") via #lang-switch and confirm server persistence
    tab.eval("document.querySelector('#lang-switch button[data-lang=\"it\"]').click()")
    tab.wait_for("document.documentElement.lang === 'it' && document.querySelector('#nuova').textContent.includes('Nuova conversazione')")
    assert tab.eval("document.querySelector('#invia').textContent") == "Invia"
    assert tab.eval("document.querySelector('#chip-locale').textContent") == "Solo locale"
    tab.wait_for("(async () => (await api('/api/impostazioni')).locale === 'it')()")

    # Reload and verify server persisted Italian locale, then switch back to English
    tab.eval("window.__preReload = true")
    tab.send("Page.reload", ignoreCache=True)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        try:
            if tab.eval("!window.__preReload && document.readyState === 'complete' && window.VericeI18n && window.VericeI18n.isReady()"):
                break
        except AssertionError:
            pass
        time.sleep(0.05)
    assert tab.eval("document.documentElement.lang") == "it"
    assert "Nuova conversazione" in tab.eval("document.querySelector('#nuova').textContent")
    tab.eval("document.querySelector('#lang-switch button[data-lang=\"en\"]').click()")
    tab.wait_for("document.documentElement.lang === 'en' && document.querySelector('#invia').textContent === 'Send'")


def test_split_pane_citation_pills_pdf_bbox_table_focus_and_audit_ledger(tab, epistemic_server):
    # Upload real PDF + XLSX into a new Project over loopback HTTP
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req_proj = urllib.request.Request(
        epistemic_server + "/api/progetti",
        data=json.dumps({"nome": "NIS2 & CMDB Audit"}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Verice": "1"},
        method="POST",
    )
    pid = json.loads(direct.open(req_proj, timeout=10).read())["id"]

    for fname, raw in (("nis2_policy.pdf", _make_sample_pdf()), ("cmdb.xlsx", _make_sample_xlsx())):
        req_up = urllib.request.Request(
            f"{epistemic_server}/api/progetti/{pid}/file",
            data=raw,
            headers={"Content-Type": "application/octet-stream", "X-File-Name": fname, "X-Verice": "1"},
            method="POST",
        )
        assert direct.open(req_up, timeout=10).status == 200

    # Refresh project list in UI, activate project, and send a Verified Ask question
    tab.eval(f"(async () => {{ await caricaElenco(); stato.progettoAttivo = {json.dumps(pid)}; mostra(); }})()")
    tab.wait_for(f"stato.progettoAttivo === {json.dumps(pid)}")
    tab.eval("""
      const t = document.querySelector('#testo');
      t.value = 'What are the IR-01 and AST-002 deadlines?';
      t.dispatchEvent(new Event('input'));
      document.querySelector('#invia').click();
    """)
    tab.wait_for("!stato.inCorso && document.querySelectorAll('#messaggi .msg.assistente button.cit-pill').length === 2")

    # Inline backtick `[S999]` must remain plain <code>, NOT a .cit-pill button!
    pills = tab.eval("[...document.querySelectorAll('#messaggi .msg.assistente button.cit-pill')].map(b => b.dataset.span)")
    assert pills == ["S2", "T1:r2"]
    assert tab.eval("Boolean(document.querySelector('#messaggi .coverage-receipt'))") is True

    # Click [S2] -> opens #inspector-pane, loads PDF page image, and renders SVG bbox highlight!
    tab.eval("document.querySelector('#messaggi button.cit-pill[data-span=\"S2\"]').click()")
    tab.wait_for("!document.querySelector('#inspector-pane').hidden && Boolean(document.querySelector('#inspector-pane .pdf-bbox-highlight'))")
    bbox_width = tab.eval("parseFloat(document.querySelector('#inspector-pane .pdf-bbox-highlight').getAttribute('width'))")
    assert bbox_width > 50
    assert "Control IR-01" in tab.eval("document.querySelector('#inspector-pane .estratto-verbatim').textContent")

    # Verify zero horizontal overflow with split-pane open
    assert tab.eval("document.documentElement.scrollWidth <= window.innerWidth") is True

    # Click [T1:r2] -> renders materialized SQLite table with row 2 highlighted + working Read-Only SQL Explorer!
    tab.eval("document.querySelector('#messaggi button.cit-pill[data-span=\"T1:r2\"]').click()")
    tab.wait_for("Boolean(document.querySelector('#inspector-pane tr.riga-evidenziata[data-row-num=\"2\"]'))")
    assert "AST-002" in tab.eval("document.querySelector('#inspector-pane tr.riga-evidenziata').textContent")
    tab.eval("document.querySelector('#inspector-pane .isp-sql-run').click()")
    tab.wait_for("document.querySelector('#inspector-pane .isp-sql-out').textContent.includes('AST-002')")

    # Switch to Falsification Audit & Cross-Check tab, paste draft, run deterministic audit, and dismiss conflict to Ledger!
    tab.eval("document.querySelector('#audit-btn').click()")
    tab.wait_for("Boolean(document.querySelector('#audit-draft-input'))")
    tab.eval("""
      const inp = document.querySelector('#audit-draft-input');
      inp.value = 'Control IR-01: Early warning notification to CSIRT must be sent within 1 day.\\n'
        + 'Control IR-01: Early warning notification to CSIRT must be sent within 72 hours.\\nThe weather was nice today.';
      inp.dispatchEvent(new Event('input'));
      const det = document.querySelector('#audit-det-only');
      det.checked = true;
      det.dispatchEvent(new Event('change'));
      document.querySelector('#audit-run-btn').click();
    """)
    tab.wait_for("document.querySelectorAll('#audit-cards .audit-card').length === 2 && !document.querySelector('#audit-run-btn').textContent.includes('Stop')")
    assert tab.eval("document.querySelectorAll('#audit-cards .audit-card.conflict').length") == 1
    assert tab.eval("document.querySelectorAll('#audit-cards .audit-card.verified').length") == 1
    assert tab.eval("document.querySelectorAll('[data-export-fmt]').length") == 3
    # The sentence with nothing to check is counted, not silently dropped
    tab.wait_for("(document.querySelector('#audit-limits') || {textContent: ''}).textContent.trim().startsWith('1 ')")

    # Click "Dismiss false alarm" on the conflict card -> updates live to VERIFIED and persists in human_ledger!
    tab.eval("document.querySelector('#audit-cards .audit-card.conflict [data-ledger-act=\"dismiss_false_positive\"]').click()")
    tab.wait_for("document.querySelectorAll('#audit-cards .audit-card.conflict').length === 0 && document.querySelectorAll('#audit-cards .audit-card.verified').length === 2")

    req_ledger = urllib.request.Request(
        f"{epistemic_server}/api/epistemic/{pid}/ledger",
        headers={"X-Verice": "1"},
    )
    ledger_entries = json.loads(direct.open(req_ledger, timeout=10).read())["entries"]
    assert len(ledger_entries) == 1
    assert ledger_entries[0]["action"] == "dismiss_false_positive"


def test_dismissing_one_source_shows_the_conflict_with_the_other_one(tab, epistemic_server):
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(path, data, **headers):
        req = urllib.request.Request(epistemic_server + path, data=data, method="POST", headers={"X-Verice": "1", **headers})
        return json.loads(direct.open(req, timeout=10).read())

    pid = post("/api/progetti", json.dumps({"nome": "Two sources"}).encode(), **{"Content-Type": "application/json"})["id"]
    for name, days in (("a.md", 30), ("b.md", 60)):
        post(f"/api/progetti/{pid}/file", f"Control CT-01: logs must be retained for {days} days.".encode(),
             **{"Content-Type": "application/octet-stream", "X-File-Name": name})
    tab.eval(f"(async () => {{ await caricaElenco(); stato.progettoAttivo = {json.dumps(pid)}; mostra(); }})()")
    tab.wait_for(f"stato.progettoAttivo === {json.dumps(pid)}")
    tab.eval("if (document.querySelector('#inspector-pane').hidden || !document.querySelector('#audit-draft-input')) document.querySelector('#audit-btn').click()")
    tab.wait_for("Boolean(document.querySelector('#audit-draft-input'))")
    tab.eval("""
      const inp = document.querySelector('#audit-draft-input');
      inp.value = 'Control CT-01: logs must be retained for 90 days.';
      inp.dispatchEvent(new Event('input'));
      const det = document.querySelector('#audit-det-only');
      det.checked = true;
      det.dispatchEvent(new Event('change'));
      document.querySelector('#audit-run-btn').click();
    """)
    quote = "document.querySelector('#audit-cards .audit-card.conflict .estratto-verbatim').textContent"
    dismiss = "document.querySelector('#audit-cards .audit-card.conflict [data-ledger-act=\"dismiss_false_positive\"]').click()"
    tab.wait_for("Boolean(document.querySelector('#audit-cards .audit-card.conflict')) && Boolean(document.querySelector('[data-export-fmt]'))")
    first = tab.eval(quote)
    tab.eval(dismiss)
    tab.wait_for(f"Boolean(document.querySelector('#audit-cards .audit-card.conflict')) && {quote} !== {json.dumps(first)}")
    tab.eval(dismiss)
    tab.wait_for("document.querySelectorAll('#audit-cards .audit-card.verified').length === 1 && !document.querySelector('#audit-cards .audit-card.conflict')")
