"""Regressioni della revisione di v0.3: caricamenti, OCR, lacune di copertura, revisioni, limiti, giudizi, export."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import sqlite3

from fastapi.testclient import TestClient
import httpx
import openpyxl
import pytest

from verice import epistemic as EP
from verice import mcp_server, motori, server
from verice.epistemic import compiler as C


def _client(tmp_path):
    app = server.crea_app(tmp_path / "dati", scopri_motori=list, docker=False)
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})


def _progetto(client, **file):
    pid = client.post("/api/progetti", json={"nome": "Prova"}).json()["id"]
    for nome, dati in file.items():
        r = client.post(f"/api/progetti/{pid}/file", content=dati,
                        headers={"Content-Type": "application/octet-stream", "X-File-Name": nome.replace("__", ".")})
        assert r.status_code == 200, r.text
    return pid


def _xlsx():
    wb = openpyxl.Workbook()
    wb.active.append(["Control", "Window"])
    wb.active.append(["CT-01", "24 hours"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- Caricamenti e OCR ----------

def test_il_file_caricato_resta_identico_byte_per_byte(tmp_path):
    dati = bytes(range(256)) * 20 + b"\n\r\n\n\r"
    dest = EP.save_project_raw_file(tmp_path, "abcdef0123456789", "fedcba9876543210", "a.bin", dati)
    assert dest.read_bytes() == dati
    EP.save_project_raw_file(tmp_path, "abcdef0123456789", "fedcba9876543210", "a.bin", b"\n")
    assert dest.read_bytes() == b"\n"


def test_xlsx_caricato_dalla_pagina_si_legge(tmp_path):
    client = _client(tmp_path)
    pid = _progetto(client, controlli__xlsx=_xlsx())
    r = client.get(f"/api/epistemic/{pid}/status")
    assert r.status_code == 200 and r.json()["summary"]["materialized_rows"] == 1


def test_l_ocr_manda_davvero_l_immagine_al_modello(monkeypatch):
    visto = {}

    def risposta(req):
        visto.update(json.loads(req.content))
        return httpx.Response(200, text='{"message":{"content":"testo"},"done":true}\n')

    originale = motori.chat_completa
    finto = httpx.Client(transport=httpx.MockTransport(risposta))
    monkeypatch.setattr(motori, "chat_completa", lambda *a, **k: originale(*a, client=finto, **k))
    ocr = EP.make_ollama_vision_ocr_fn(motori.Motore("ollama", "O", "http://127.0.0.1:1"), "qwen3.5:4b")
    assert ocr(b"PNG", 1) == "testo"
    assert visto["messages"][-1]["images"] == ["UE5H"]


# ---------- File non letti ----------

def _lacune(store):
    return [(r["filename"], r["gap_type"]) for r in store.db.execute(
        "SELECT d.filename, g.gap_type FROM coverage_gaps g JOIN documents d ON d.doc_id = g.doc_id").fetchall()]


def test_un_file_rotto_nella_cartella_e_una_lacuna_e_non_ferma_gli_altri(tmp_path):
    (tmp_path / "rotto.xlsx").write_bytes(b"PK\x03\x04 non e' un foglio")
    (tmp_path / "policy.md").write_text("Control CT-01: logs must be retained for 90 days.", encoding="utf-8")
    with EP.EpistemicStore(":memory:") as s:
        r = EP.compile_folder_tier0(s, tmp_path)
        assert (r["compiled"], r["unreadable"]) == (1, 1)
        assert _lacune(s) == [("rotto.xlsx", "unreadable_file")]
        assente = EP.verify_absence_against_coverage(s, "satellite fallback")
        assert assente["status"] == "COVERAGE_UNKNOWN"
        # corretto il file, la lacuna sparisce
        (tmp_path / "rotto.xlsx").write_bytes(_xlsx())
        assert EP.compile_folder_tier0(s, tmp_path)["unreadable"] == 0 and _lacune(s) == []


def test_un_file_che_non_si_apre_si_riprova_e_non_lascia_il_contenuto_vecchio(tmp_path, monkeypatch):
    f = tmp_path / "policy.md"
    f.write_text("Control CT-01: logs must be retained for 90 days.", encoding="utf-8")
    vero = type(f).read_bytes

    def bloccato(self):
        if self.name == "policy.md":
            raise PermissionError("in uso")
        return vero(self)

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_folder_tier0(s, tmp_path)
        f.write_text("Control CT-01: logs must be retained for 30 days, new version.", encoding="utf-8")
        with monkeypatch.context() as m:
            m.setattr(type(f), "read_bytes", bloccato)
            assert EP.compile_folder_tier0(s, tmp_path)["unreadable"] == 1
        assert s.db.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 0
        assert EP.compile_folder_tier0(s, tmp_path)["compiled"] == 1 and _lacune(s) == []
        assert "30 days" in s.db.execute("SELECT verbatim_masked FROM spans").fetchone()[0]


def test_un_file_svuotato_non_resta_tra_le_fonti(tmp_path):
    f = tmp_path / "policy.md"
    f.write_text("Control CT-01: logs must be retained for 90 days.", encoding="utf-8")
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_folder_tier0(s, tmp_path)
        f.write_bytes(b"")
        EP.compile_folder_tier0(s, tmp_path)
        assert s.summary()["documents"] == 0


def test_cartella_letta_solo_in_parte_e_una_lacuna(tmp_path, monkeypatch):
    (tmp_path / "policy.md").write_text("Control CT-01: logs must be retained for 90 days.", encoding="utf-8")
    vera = C.indice_progetto.scansiona_cartella_locale
    with EP.EpistemicStore(":memory:") as s:
        with monkeypatch.context() as m:
            m.setattr(C.indice_progetto, "scansiona_cartella_locale", lambda r: {**vera(r), "troncata": True})
            EP.compile_folder_tier0(s, tmp_path)
        assert _lacune(s) == [("(linked folder)", "unreadable_file")]
        EP.compile_folder_tier0(s, tmp_path)
        assert _lacune(s) == []


def test_un_caricamento_rotto_non_blocca_il_progetto(tmp_path, monkeypatch):
    client = _client(tmp_path)
    vera = C.compile_tier0

    def difettosa(store, *, filename, **k):
        if filename == "rotto.csv":
            raise ValueError("illeggibile")
        return vera(store, filename=filename, **k)

    monkeypatch.setattr(C, "compile_tier0", difettosa)
    pid = _progetto(client, rotto__csv=b"a,b\n1,2\n", buono__csv=b"Control,Window\nCT-01,24 hours\n")
    r = client.get(f"/api/epistemic/{pid}/status")
    assert r.status_code == 200
    assert [g["gap_type"] for g in r.json()["coverage_gaps"]] == ["unreadable_file"]


# ---------- Quale revisione è in vigore ----------

def _attivi(*nomi):
    with EP.EpistemicStore(":memory:") as s:
        for i, n in enumerate(nomi):
            EP.compile_tier0(s, filename=n, data=f"Control CT-0{i}: text number {i}.".encode(), finalize=False)
        EP.finalize_compilation(s)
        return {r["filename"] for r in s.db.execute("SELECT filename FROM documents WHERE is_superseded = 0").fetchall()}


@pytest.mark.parametrize("nomi,attivi", [
    (["p_v2_2025-12-01.md", "p_v2_2026-01-15.md"], {"p_v2_2026-01-15.md"}),
    (["p_v1_2026-02-01.md", "p_v2_2025-01-01.md"], {"p_v2_2025-01-01.md"}),
    (["p_v1.100.md", "p_v2.0.md"], {"p_v2.0.md"}),
    (["p_Rev2.md", "p_Rev3_draft.md"], {"p_Rev2.md"}),
    (["p_Rev2.md", "p_Rev3.md"], {"p_Rev3.md"}),
    (["p_v2.md", "p_2026-01-15.md"], {"p_v2.md", "p_2026-01-15.md"}),      # non ordinabili: restano entrambi
])
def test_la_revisione_piu_recente(nomi, attivi):
    assert _attivi(*nomi) == attivi and _attivi(*reversed(nomi)) == attivi


def test_un_archivio_v1_si_ricompila_e_conserva_i_giudizi(tmp_path):
    percorso = tmp_path / "epistemic.sqlite"
    with EP.EpistemicStore(percorso) as s:
        EP.compile_tier0(s, filename="t.csv", data=b"Control,Window\nCT-01,24 hours\n")
        s.record_human_judgment(fingerprint="ab" * 8, action="confirm_conflict", note="n", claim_preview="c", span_id="T1:r1")
    db = sqlite3.connect(percorso)
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    with EP.EpistemicStore(percorso) as s:
        assert s.summary()["documents"] == 0 and len(s.list_human_ledger()) == 1
        EP.compile_tier0(s, filename="t.csv", data=b"Control,Window\nCT-01,24 hours\n")
        assert s.summary()["materialized_rows"] == 1
        C.record_unreadable_file(s, filename="x.pdf", reason="ValueError", doc_id="doc_x")
    with EP.EpistemicStore(percorso) as s:      # la migrazione avviene una volta sola
        assert s.summary()["documents"] == 2


# ---------- Affermazioni non controllate ----------

BOZZA = "\n".join(f"- Control CT-{i:02d} window is {i} hours." for i in range(1, 8)) + "\n- The weather was nice today."


def test_l_audit_dice_quante_affermazioni_restano_fuori():
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="t.csv", data=b"Control,Window\nCT-01,1 hours\n")
        fine = list(EP.audit_draft_stream(s, BOZZA, max_claims=3))[-1]["summary"]
        assert (fine["claims_found"], fine["total_claims"], fine["claims_unchecked"]) == (7, 3, 4)
        assert fine["sentences_not_checkable"] == 1
        tutto = list(EP.audit_draft_stream(s, BOZZA))[-1]["summary"]
        assert tutto["claims_unchecked"] == 0


def test_mcp_dice_quante_affermazioni_restano_fuori_e_non_scrive_giudizi(tmp_path, monkeypatch):
    client = _client(tmp_path)
    pid = _progetto(client, t__csv=b"Control,Window\nCT-01,24 hours\n")
    monkeypatch.setattr(mcp_server, "MAX_CLAIMS_PER_CALL", 2)

    def chiama(nome, **arg):
        return client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": nome, "arguments": {"project_id": pid, **arg}}}).json()

    r = chiama("verice_verify_claims", claims=["CT-01 window is 1 day.", "CT-01 window is 2 days.", "CT-01 window is 3 days."])
    r = r["result"]["structuredContent"]
    assert len(r["results"]) == 2 and r["summary"]["claims_unchecked"] == 1
    no = chiama("verice_record_judgment", action="dismiss_false_positive", fingerprint=r["results"][1]["fingerprint"])
    assert "error" in no or no["result"]["isError"]
    assert client.get(f"/api/epistemic/{pid}/ledger").json()["entries"] == []


# ---------- Export ----------

def _esporta(client, pid, formato="xlsx", **corpo):
    r = client.post(f"/api/epistemic/{pid}/export", json={"format": formato, **corpo})
    assert r.status_code == 200
    return r.content


def test_senza_audit_l_export_non_dice_mai_verificato(tmp_path):
    client = _client(tmp_path)
    pid = _progetto(client, t__csv=b"Control,Window\nCT-01,24 hours\n")
    client.post(f"/api/epistemic/{pid}/ledger", json={
        "fingerprint": "ab" * 8, "action": "dismiss_false_positive", "claim_preview": "c", "span_id": "T1:r1"})
    wb = openpyxl.load_workbook(io.BytesIO(_esporta(client, pid)))
    riepilogo = {r[0].value: r[1].value for r in wb.worksheets[0].iter_rows(min_row=2)}
    esiti = [r[1].value for r in wb.worksheets[1].iter_rows(min_row=2)]
    assert esiti[0] == "ANALYST_DECISION" and set(esiti[1:]) == {"NOT_AUDITED"}
    assert riepilogo["Verified Claims"] == 0 and riepilogo["Audit"].startswith("NO AUDIT WAS RUN")
    md = _esporta(client, pid, "md").decode("utf-8")
    assert "| VERIFIED |" not in md and "NO AUDIT WAS RUN" in md


def test_l_export_riporta_le_affermazioni_non_controllate(tmp_path):
    client = _client(tmp_path)
    pid = _progetto(client, t__csv=b"Control,Window\nCT-01,24 hours\n")
    voce = {"verdict": "VERIFIED", "stage": "invariant_judge", "claim": "CT-01 window is 1 day."}
    md = _esporta(client, pid, "md", audit_results=[voce], claims_unchecked=4, sentences_not_checkable=2).decode("utf-8")
    assert "| Claims Left Unchecked | 4 |" in md and "NO AUDIT" not in md
    lunga = "\n".join(f"- Control CT-{i:02d} window is {i} hours." for i in range(1, 46))
    assert "| Claims Left Unchecked | 5 |" in _esporta(client, pid, "md", draft_text=lunga).decode("utf-8")


# ---------- Richieste contemporanee e compilazioni interrotte ----------

def test_richieste_contemporanee_su_un_progetto_nuovo_non_si_scontrano(tmp_path):
    client = _client(tmp_path)
    for giro in range(4):
        pid = _progetto(client, a__csv=b"Control,Window\nCT-01,24 hours\n", b__csv=b"Control,Window\nCT-02,4 hours\n",
                        c__md=b"Control CT-03: logs must be retained for 90 days.\n")
        with ThreadPoolExecutor(6) as ex:
            risposte = list(ex.map(lambda _: client.get(f"/api/epistemic/{pid}/status"), range(6)))
        assert [r.status_code for r in risposte] == [200] * 6
        for r in risposte:
            assert r.json()["coverage_gaps"] == [] and r.json()["summary"]["documents"] == 3
            assert r.json()["summary"]["materialized_rows"] == 2


def test_una_compilazione_interrotta_si_rifa(monkeypatch):
    dati = b"Control CT-01: logs must be retained for 90 days.\n\nControl CT-02: keys must rotate every 30 days."
    with EP.EpistemicStore(":memory:") as s:
        with monkeypatch.context() as m:
            vera, viste = s.insert_span, []

            def si_ferma(**k):
                if viste:
                    raise KeyboardInterrupt
                viste.append(1)
                return vera(**k)

            m.setattr(s, "insert_span", si_ferma)
            with pytest.raises(KeyboardInterrupt):
                EP.compile_tier0(s, filename="p.md", data=dati, doc_id="d1")
        EP.compile_tier0(s, filename="p.md", data=dati, doc_id="d1")
        assert "CT-02" in " ".join(r[0] for r in s.db.execute("SELECT verbatim_masked FROM spans").fetchall())


def test_un_file_della_cartella_interrotto_si_rifa_anche_se_la_data_non_cambia(tmp_path):
    (tmp_path / "p.md").write_text("Control CT-01: logs must be retained for 90 days.", encoding="utf-8")
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_folder_tier0(s, tmp_path)
        assert EP.compile_folder_tier0(s, tmp_path)["skipped"] == 1
        s.db.execute("UPDATE documents SET sha256 = ''")      # come lascia un'interruzione
        assert EP.compile_folder_tier0(s, tmp_path)["compiled"] == 1
