"""TDD Passo C (Tappa 3) — Chat asciutta: documenti ricchi e zero tagli silenziosi.

Verifica in modo 100% offline che:
1. Un allegato `.xlsx` con data seriale (`46082`) e tabella arrivi al modello in Chat
   con data ISO (`2026-03-01`) e tabella Markdown integra;
2. Un allegato `.csv` con > 500 righe in Chat propaghi l'avviso trasparente di copertura
   (es. «lette 500 righe su 620») nella risposta Chat (SSE `fine` e archivio);
3. Un allegato `.docx` con celle unite (`w:gridSpan`) e immagine incorporata (> 2 KB)
   in Chat mantenga le colonne allineate e segnali le immagini/figure non lette;
4. Un Progetto 2.1 con tabella lunga (caricata o da cartella locale) propaghi gli avvisi
   di copertura nella risposta Chat senza tagli silenziosi;
5. La Chat resti 100% libera (nessun `schema_json` forzato);
6. I selettori allegati Chat (`#allega-input`) e Progetti (`#pd-file-input`) accettino `.csv` e `.xlsx`;
7. Tutti i file toccati siano compatibili con Python 3.11+ (`ast.parse(..., feature_version=(3, 11))`).
"""
import ast
import base64
import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from verice import server
from verice.motori import Motore

RADICE = Path(__file__).resolve().parents[1]
MOTORE = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])


def _b64(dati: bytes) -> str:
    return base64.b64encode(dati).decode("ascii")


def _hw():
    return {
        "sistema": "Linux", "cpu": "x", "thread": 8,
        "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
        "memoria_unificata": False, "disco_libero_gib": 100.0,
    }


def _app(tmp_path):
    app = server.crea_app(
        tmp_path / "dati",
        scopri_motori=lambda: [MOTORE],
        docker=False,
        rileva_hardware=_hw,
        info=lambda m, n: {},
        rileva_kv=lambda: {"tipo": "f16"},
        cartella_vestiti=RADICE / "src" / "verice" / "vestiti",
    )
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(resp) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return [
        json.loads(riga[6:])
        for riga in resp.text.splitlines()
        if riga.startswith("data: ")
    ]


def _crea_xlsx_con_data_seriale(seriale: int = 46082) -> bytes:
    """Costruisce un `.xlsx` minimo reale con `xl/styles.xml` (stile data numFmtId=14)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Scadenze" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
            '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
            "</cellXfs>"
            "</styleSheet>",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="5" uniqueCount="5">'
            "<si><t>Codice</t></si>"
            "<si><t>Scadenza</t></si>"
            "<si><t>Stato</t></si>"
            "<si><t>CTL-19</t></si>"
            "<si><t>Attivo</t></si>"
            "</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            '<row r="1">'
            '<c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="s"><v>1</v></c>'
            '<c r="C1" t="s"><v>2</v></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2" t="s"><v>3</v></c>'
            f'<c r="B2" s="1"><v>{seriale}</v></c>'
            '<c r="C2" t="s"><v>4</v></c>'
            "</row>"
            "</sheetData>"
            "</worksheet>",
        )
    return buf.getvalue()


def _crea_docx_con_gridspan_e_immagine() -> bytes:
    """Costruisce un `.docx` reale con tabella `w:gridSpan="2"` e un PNG > 2 KB in `word/media/`."""
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:r><w:t>Architettura di rete del sistema.</w:t></w:r></w:p>"
        "<w:tbl>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>Componente</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Zona</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Porta</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "<w:tr>"
        '<w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Cluster DMZ Unificato</w:t></w:r></w:p></w:tc>'
        "<w:tc><w:p><w:r><w:t>443/tcp</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "</w:tbl>"
        "</w:body>"
        "</w:document>"
    )
    png_finto = b"\x89PNG\r\n\x1a\n" + (b"\x00\x01\x02\x03" * 800)  # > 2 KB
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
        zf.writestr("word/media/diagramma1.png", png_finto)
    return buf.getvalue()


def _crea_csv_lungo(n_righe: int = 620) -> bytes:
    righe = ["ID,Servizio,Soglia"]
    for i in range(1, n_righe + 1):
        righe.append(f"CTL-{i:04d},Servizio-{i},{i} giorni")
    return ("\n".join(righe) + "\n").encode("utf-8")


# ---------- 1. Allegato .xlsx con date seriali -> ISO + tabella Markdown integra in Chat ----------

def test_chat_allegato_xlsx_data_seriale_iso_e_tabella_integra_senza_gabbia_json(tmp_path, monkeypatch):
    catturate = []

    def finto_stream(motore, modello, messaggi, **kw):
        catturate.append({"messaggi": messaggi, "kw": kw})
        yield {"tipo": "testo", "testo": "La scadenza di CTL-19 è 2026-03-01."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    c = _app(tmp_path)

    raw_xlsx = _crea_xlsx_con_data_seriale(46082)
    r_leggi = c.post("/api/allegati/leggi", json={"nome": "scadenze.xlsx", "contenuto_b64": _b64(raw_xlsx)})
    assert r_leggi.status_code == 200, r_leggi.text
    estr = r_leggi.json()
    assert "2026-03-01" in estr["testo"]
    assert "46082" not in estr["testo"]
    assert "| CTL-19 | 2026-03-01 | Attivo |" in estr["testo"]

    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={
        "conversazione": cid,
        "testo": "Quando scade CTL-19?",
        "allegati": [{
            "nome": estr["nome"],
            "testo": estr["testo"],
            "troncato": estr["troncato"],
            "avvisi_copertura": estr.get("avvisi_copertura", []),
        }],
    }))
    assert ev[-1]["tipo"] == "fine"
    assert len(catturate) == 1
    prompt_utente = catturate[0]["messaggi"][-1]["content"]
    assert "| CTL-19 | 2026-03-01 | Attivo |" in prompt_utente
    assert "46082" not in prompt_utente
    # Chat resta 100% libera: nessun schema_json / schema forzato
    assert catturate[0]["kw"].get("schema") is None
    assert catturate[0]["kw"].get("schema_json") is None


# ---------- 2. Allegato .csv > 500 righe -> avviso trasparente copertura in Chat ----------

def test_chat_allegato_csv_lungo_propaga_avviso_copertura_in_sse_e_archivio(tmp_path, monkeypatch):
    def finto_stream(motore, modello, messaggi, **kw):
        yield {"tipo": "testo", "testo": "Ho letto il CSV."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    c = _app(tmp_path)

    r_leggi = c.post("/api/allegati/leggi", json={"nome": "matrice.csv", "contenuto_b64": _b64(_crea_csv_lungo(620))})
    assert r_leggi.status_code == 200, r_leggi.text
    estr = r_leggi.json()
    avvisi_cop = estr.get("avvisi_copertura") or []
    assert any("lette 500 righe su 620" in a for a in avvisi_cop), estr

    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={
        "conversazione": cid,
        "testo": "Quante righe ci sono?",
        "allegati": [{
            "nome": estr["nome"],
            "testo": estr["testo"],
            "troncato": estr["troncato"],
            "avvisi_copertura": avvisi_cop,
        }],
    }))
    fine = ev[-1]
    assert fine["tipo"] == "fine"
    assert any("lette 500 righe su 620" in a for a in fine["avvisi"]), fine["avvisi"]

    conv = c.get(f"/api/conversazioni/{cid}").json()
    msg_ass = conv["messaggi"][-1]
    assert any("lette 500 righe su 620" in a for a in msg_ass["avvisi"]), msg_ass["avvisi"]


# ---------- 3. Allegato .docx con gridSpan e immagine > 2 KB -> colonne allineate + avviso figure ----------

def test_chat_allegato_docx_gridspan_allineato_e_avviso_figure_non_lette(tmp_path, monkeypatch):
    catturate = []

    def finto_stream(motore, modello, messaggi, **kw):
        catturate.append(messaggi)
        yield {"tipo": "testo", "testo": "Porta 443/tcp su Cluster DMZ Unificato."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    c = _app(tmp_path)

    raw_docx = _crea_docx_con_gridspan_e_immagine()
    r_leggi = c.post("/api/allegati/leggi", json={"nome": "rete.docx", "contenuto_b64": _b64(raw_docx)})
    assert r_leggi.status_code == 200, r_leggi.text
    estr = r_leggi.json()
    # Colonne allineate: Porta (3ª colonna) resta nella 3ª cella grazie a w:gridSpan="2"
    riga_cluster = next(r for r in estr["testo"].splitlines() if "Cluster DMZ Unificato" in r)
    celle = [x.strip() for x in riga_cluster.strip("|").split("|")]
    assert len(celle) == 3 and celle[2] == "443/tcp", riga_cluster
    # Avviso figure non lette rilevato deterministicamente (zero Vision)
    avvisi_cop = estr.get("avvisi_copertura") or []
    assert any("immagin" in a.lower() or "figur" in a.lower() for a in avvisi_cop), estr

    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={
        "conversazione": cid,
        "testo": "Quale porta usa il cluster?",
        "allegati": [{
            "nome": estr["nome"],
            "testo": estr["testo"],
            "troncato": estr["troncato"],
            "avvisi_copertura": avvisi_cop,
        }],
    }))
    assert any("immagin" in a.lower() or "figur" in a.lower() for a in ev[-1]["avvisi"]), ev[-1]["avvisi"]
    assert "443/tcp" in catturate[0][-1]["content"]


# ---------- 4. Progetto 2.1 con tabella lunga / figure -> copertura propagata in Chat ----------

def test_progetto_con_csv_troncato_e_docx_con_immagine_propaga_avvisi_in_chat(tmp_path, monkeypatch):
    catturate = []

    def finto_stream(motore, modello, messaggi, **kw):
        catturate.append({"messaggi": messaggi, "kw": kw})
        yield {"tipo": "testo", "testo": "Risposta dal progetto."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    c = _app(tmp_path)

    pid = c.post("/api/progetti", json={"nome": "Audit Rete", "istruzioni": "Rispondi in sintesi."}).json()["id"]
    r_csv = c.post(f"/api/progetti/{pid}/file", json={
        "nome": "inventario.csv",
        "contenuto_b64": _b64(_crea_csv_lungo(650)),
    })
    assert r_csv.status_code == 200, r_csv.text
    r_docx = c.post(f"/api/progetti/{pid}/file", json={
        "nome": "schema.docx",
        "contenuto_b64": _b64(_crea_docx_con_gridspan_e_immagine()),
    })
    assert r_docx.status_code == 200, r_docx.text

    cid = c.post("/api/conversazioni", json={"progetto_id": pid}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "Riassumi la rete e l'inventario."}))
    avvisi = ev[-1]["avvisi"]
    assert any("lette 500 righe su 650" in a for a in avvisi), avvisi
    assert any("immagin" in a.lower() or "figur" in a.lower() for a in avvisi), avvisi
    # Chat resta libera
    assert catturate[0]["kw"].get("schema") is None


def test_progetto_cartella_locale_propaga_avvisi_copertura_e_figure_in_chat(tmp_path, monkeypatch):
    def finto_stream(motore, modello, messaggi, **kw):
        yield {"tipo": "testo", "testo": "Letto dalla cartella."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    cartella_doc = tmp_path / "documenti_reali"
    cartella_doc.mkdir()
    (cartella_doc / "estratto.csv").write_bytes(_crea_csv_lungo(610))
    (cartella_doc / "schema.docx").write_bytes(_crea_docx_con_gridspan_e_immagine())

    c = _app(tmp_path)
    pid = c.post("/api/progetti", json={"nome": "Cartella Doc", "cartella_locale": str(cartella_doc)}).json()["id"]
    cid = c.post("/api/conversazioni", json={"progetto_id": pid}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "Controlla i file nella cartella."}))
    avvisi = ev[-1]["avvisi"]
    assert any("lette 500 righe su 610" in a for a in avvisi), avvisi
    assert any("immagin" in a.lower() or "figur" in a.lower() for a in avvisi), avvisi


# ---------- 5. Selettori UI accept .csv e .xlsx + guardia AST Python 3.11+ ----------

def test_ui_selettori_chat_e_progetti_accettano_csv_e_xlsx_senza_riferimenti_vestiti():
    html = (RADICE / "src/verice/static/index.html").read_text(encoding="utf-8")
    js = (RADICE / "src/verice/static/verice.js").read_text(encoding="utf-8")
    riga_allega = next(r for r in html.splitlines() if 'id="allega-input"' in r)
    assert ".csv" in riga_allega and ".xlsx" in riga_allega
    riga_pd = next(r for r in js.splitlines() if 'id="pd-file-input"' in r)
    assert ".csv" in riga_pd and ".xlsx" in riga_pd


def test_compatibilita_python_3_11_moduli_passo_c():
    file_target = [
        RADICE / "src/verice/allegati.py",
        RADICE / "src/verice/progetti.py",
        RADICE / "src/verice/indice_progetto.py",
        RADICE / "src/verice/rotte/_schemi.py",
        RADICE / "src/verice/rotte/conversazioni.py",
        RADICE / "src/verice/rotte/chat.py",
        Path(__file__).resolve(),
    ]
    for p in file_target:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))
