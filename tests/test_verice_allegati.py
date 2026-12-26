"""Allegati rapidi in Verice (src/verice/allegati.py, /api/allegati/leggi, POST /api/chat):
estrazione testuale e documentale stateless, validazione sicura, limiti, compatibilità coi vestiti.

Tutto offline: i server di modelli sono simulati.
"""
import base64
import builtins
import io
import json
import sys
import types

import pytest
from fastapi.testclient import TestClient

from verice import allegati as AL
from verice import motori, server
from verice import vestiti as V
from verice.conversazioni import Archivio
from verice.server import crea_app

URL = "http://127.0.0.1:11434"
OLLAMA = motori.Motore("ollama", "Ollama", URL, ["gemma4:e4b"])


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [OLLAMA], docker=False,
                   rileva_hardware=_hw, info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=V.CARTELLA_INTERNI)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


def _b64(dati: bytes) -> str:
    return base64.b64encode(dati).decode("ascii")


# ── 1. estrazione testo, BOM UTF-8 e fallback cp1252 ───────────────────────────

def test_estrazione_file_testuali_e_bom():
    for nome, dati, atteso in (
        ("note.txt", b"\xef\xbb\xbfprima riga\r\nseconda riga\r", "prima riga\nseconda riga\n"),
        ("app.py", b"\xef\xbb\xbfimport os\r\nprint(1)\n", "import os\nprint(1)\n"),
        ("dati.json", b'{"a": 1}\n', '{"a": 1}\n'),
        ("tabella.csv", b"col1,col2\r\n1,2\r\n", "col1,col2\n1,2\n"),
        ("app.log", "INFO: citt\xe0 ok\n".encode("cp1252"), "INFO: città ok\n"),
    ):
        r = AL.estrai_allegato(nome, dati)
        assert r["nome"] == nome
        assert r["testo"] == atteso
        assert r["caratteri"] == len(atteso)
        assert r["troncato"] is False
        assert r["avviso"] == ""


# ── 2. sanitizzazione nome, estensioni vietate e binari mascherati ────────────

def test_sanitizzazione_nome_e_rifiuto_estensioni_e_binari():
    assert AL.nome_sicuro("../../cartella/mio script.py") == "mio_script.py"
    assert AL.nome_sicuro(r"C:\tmp\CON.txt") == "_CON.txt"
    assert AL.nome_sicuro("..nascosto.log") == "nascosto.log"

    for cattivo in ("malware.exe", "foto.png", "archivio.zip", "senza_estensione", ""):
        with pytest.raises(AL.ErroreAllegato):
            AL.nome_sicuro(cattivo)

    with pytest.raises(AL.ErroreAllegato, match="binario"):
        AL.estrai_allegato("finto.txt", b"ciao\x00mondo")

    with pytest.raises(AL.ErroreAllegato, match="binario"):
        AL.estrai_allegato("controllo.log", bytes(range(1, 25)) * 40)


# ── 3. limiti di dimensione, numero, caratteri e troncamento ──────────────────

def test_limiti_dimensione_numero_caratteri_e_troncamento():
    with pytest.raises(AL.ErroreAllegato) as e_txt:
        AL.estrai_allegato("enorme.txt", b"a" * (AL.MAX_BYTE_TESTO + 1))
    assert e_txt.value.stato_http == 413

    with pytest.raises(AL.ErroreAllegato) as e_pdf:
        AL.estrai_allegato("enorme.pdf", b"%PDF-" + b"0" * AL.MAX_BYTE_DOCUMENTO)
    assert e_pdf.value.stato_http == 413

    lungo = ("riga " * 15_000).encode("utf-8")      # 75.000 caratteri > 60.000
    r = AL.estrai_allegato("lungo.log", lungo)
    assert r["troncato"] is True
    assert r["caratteri"] == AL.MAX_CARATTERI_ALLEGATO
    assert len(r["testo"]) == AL.MAX_CARATTERI_ALLEGATO
    assert "tagliato" in r["avviso"]

    troppi = [{"nome": f"f{i}.txt", "testo": "ok"} for i in range(AL.MAX_ALLEGATI + 1)]
    with pytest.raises(AL.ErroreAllegato, match=str(AL.MAX_ALLEGATI)):
        AL.prepara_allegati(troppi)

    due_grandi = [
        {"nome": "a.txt", "testo": "x" * AL.MAX_CARATTERI_ALLEGATO, "troncato": False},
        {"nome": "b.txt", "testo": "y" * AL.MAX_CARATTERI_ALLEGATO, "troncato": False},
    ]
    composto, meta, avvisi = AL.prepara_allegati(due_grandi, "domanda")
    assert sum(m["caratteri"] for m in meta) <= AL.MAX_CARATTERI_TOTALI
    assert meta[1]["troncato"] is True
    assert any("tagliato" in a for a in avvisi) and "domanda" in composto


# ── 4. PDF e DOCX (libreria presente/simulata, fallback assenza, scansioni) ──

def test_estrazione_pdf_e_docx_e_fallback_librerie(monkeypatch):
    # PDF con pypdf reale o finto
    finto_pypdf = types.ModuleType("pypdf")
    finto_pypdf.PdfReader = lambda buf: types.SimpleNamespace(
        pages=[types.SimpleNamespace(extract_text=lambda: "Prima pagina PDF."),
               types.SimpleNamespace(extract_text=lambda: "Seconda pagina.")]
    )
    monkeypatch.setitem(sys.modules, "pypdf", finto_pypdf)
    r_pdf = AL.estrai_allegato("relazione.pdf", b"%PDF-1.4 finto")
    assert "Prima pagina PDF." in r_pdf["testo"] and "Seconda pagina." in r_pdf["testo"]

    # PDF senza testo estraibile (scansione)
    finto_pypdf.PdfReader = lambda buf: types.SimpleNamespace(
        pages=[types.SimpleNamespace(extract_text=lambda: "   ")]
    )
    with pytest.raises(AL.ErroreAllegato, match="scansione"):
        AL.estrai_allegato("scansione.pdf", b"%PDF-1.4 finto")

    # DOCX con python-docx (se presente in .venv, costruisce un vero .docx in memoria)
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("Paragrafo di prova.")
    tab = doc.add_table(rows=1, cols=2)
    tab.cell(0, 0).text = "Chiave"
    tab.cell(0, 1).text = "Valore"
    buf = io.BytesIO()
    doc.save(buf)
    r_docx = AL.estrai_allegato("specifica.docx", buf.getvalue())
    assert "Paragrafo di prova." in r_docx["testo"] and "Chiave | Valore" in r_docx["testo"]

    # Fallback se mancano le librerie PDF o DOCX
    import_orig = builtins.__import__

    def importa_senza(nome, *a, **kw):
        if nome in ("pypdf", "PyPDF2", "fitz", "docx"):
            raise ImportError(f"manca {nome}")
        return import_orig(nome, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", importa_senza)
    for mod in ("pypdf", "PyPDF2", "fitz", "docx"):
        monkeypatch.delitem(sys.modules, mod, raising=False)

    with pytest.raises(AL.ErroreAllegato, match="PDF"):
        AL.estrai_allegato("a.pdf", b"%PDF-1.4")
    with pytest.raises(AL.ErroreAllegato, match="Word"):
        AL.estrai_allegato("a.docx", b"PK\x03\x04")


# ── 5. endpoint POST /api/allegati/leggi ──────────────────────────────────────

def test_endpoint_allegati_leggi_e_protezione_header(tmp_path):
    c = _app(tmp_path)
    senza_header = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert senza_header.post("/api/allegati/leggi", json={"nome": "a.txt", "contenuto_b64": _b64(b"hi")}).status_code == 403

    r = c.post("/api/allegati/leggi", json={"nome": "script.py", "contenuto_b64": _b64(b"\xef\xbb\xbfx = 1\n")})
    assert r.status_code == 200
    assert r.json() == {
        "nome": "script.py", "estensione": ".py", "testo": "x = 1\n",
        "caratteri": 6, "troncato": False, "avviso": "",
    }

    assert c.post("/api/allegati/leggi", json={"nome": "a.txt", "contenuto_b64": "%%%non_b64%%%"}).status_code == 400
    assert c.post("/api/allegati/leggi", json={"nome": "a.exe", "contenuto_b64": _b64(b"MZ")}).status_code == 400
    assert c.post("/api/allegati/leggi", json={
        "nome": "grande.txt", "contenuto_b64": _b64(b"x" * (AL.MAX_BYTE_TESTO + 1))
    }).status_code == 413


# ── 6. integrazione POST /api/chat (testo vuoto, finestra, rollback 4xx) ─────

def test_chat_con_allegati_testo_vuoto_finestra_e_avviso_troncamento(tmp_path, monkeypatch):
    viste = []

    def finto(motore, modello, messaggi, **kw):
        viste.append({"messaggi": messaggi, **kw})
        yield {"tipo": "testo", "testo": "Analisi completata."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]

    # Allegato ~30k caratteri con testo vuoto → finestra scala a 16384, avviso di troncamento propagato.
    ev = _eventi(c.post("/api/chat", json={
        "conversazione": cid,
        "testo": "",
        "allegati": [{"nome": "log_lungo.log", "testo": "riga " * 6000, "troncato": True}],
    }))
    assert len(viste) == 1
    assert viste[0]["finestra"] == 16384
    assert "File allegato: log_lungo.log" in viste[0]["messaggi"][-1]["content"]
    assert any("tagliato" in a for a in ev[-1]["avvisi"])

    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["titolo"] == "log_lungo.log"
    msg_utente = conv["messaggi"][0]
    assert msg_utente["testo_utente"] == ""
    assert msg_utente["allegati"] == [{"nome": "log_lungo.log", "estensione": ".log",
                                       "caratteri": 30000, "troncato": True}]

    # Senza testo né allegati → 400; oltre il limite → 400 senza sporcare l'archivio.
    cid2 = c.post("/api/conversazioni", json={}).json()["id"]
    assert c.post("/api/chat", json={"conversazione": cid2, "testo": "   ", "allegati": []}).status_code == 400
    assert c.post("/api/chat", json={
        "conversazione": cid2, "testo": "ciao",
        "allegati": [{"nome": f"f{i}.txt", "testo": "ok"} for i in range(4)],
    }).status_code == 400
    assert Archivio(tmp_path / "dati").leggi(cid2)["messaggi"] == []


# ── 7. compatibilità con i vestiti chat (vuln_scanner) ────────────────────────

@pytest.mark.usefixtures("pacchetti_attivi")
def test_allegati_compatibili_con_vestiti_chat(tmp_path):
    c = _app(tmp_path)
    cid1 = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()["id"]
    ev1 = _eventi(c.post("/api/chat", json={
        "conversazione": cid1,
        "testo": "",
        "modo": "vuln_scanner",
        "opzioni": {"ambito": "auto", "analisi": "solo_regole"},
        "allegati": [{"nome": "app.py", "testo": "import os\nos.system(cmd)\n"}],
    }))
    art1 = ev1[-1]["artefatti"][1]
    ris1 = c.get(f"/api/artefatti/{cid1}/{art1['id']}").json()
    assert any(f["regola"] == "py_os_system" for f in ris1["finding"])

    cid2 = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()["id"]
    ev2 = _eventi(c.post("/api/chat", json={
        "conversazione": cid2,
        "testo": "",
        "modo": "vuln_scanner",
        "opzioni": {"ambito": "auto", "analisi": "solo_regole"},
        "allegati": [{"nome": "scansione.nmap", "testo": "22/tcp open ssh\n6379/tcp open redis\n"}],
    }))
    art2 = ev2[-1]["artefatti"][1]
    ris2 = c.get(f"/api/artefatti/{cid2}/{art2['id']}").json()
    assert ris2["input"]["strumenti"] == ["nmap"] and any("6379" in f.get("dove", "") for f in ris2["finding"])
