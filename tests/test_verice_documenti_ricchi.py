"""TDD Tappa 2A: motore documentale ricco (tabelle strutturate, figure/vision opt-in,
chunking atomico con 1-salto, recupero ibrido RRF opzionale, verifica provenienza).

100% offline: nessuna chiamata di rete, nessun LLM reale, zero nuove dipendenze.
"""
import ast
import io
import json
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import pytest

from verice import allegati as AL
from verice import documenti_mirati as DM
from verice import figure_doc as FD
from verice import indice_progetto as IP
from verice import tabelle_doc as TD


# ---------- Fixture sintetiche in memoria (stdlib pura) ----------

def _crea_docx_bytes(
    *,
    includi_immagini: list[tuple[str, bytes]] | None = None,
) -> bytes:
    """Genera un vero archivio .docx OOXML con ordine paragrafo -> tabella -> paragrafo."""
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:t>Sez. 1 Soglie operative</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Paragrafo introduttivo prima della tabella.</w:t></w:r></w:p>'
        '<w:tbl>'
        '<w:tr>'
        '<w:tc><w:p><w:r><w:t>Parametro</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Soglia</w:t></w:r></w:p></w:tc>'
        '</w:tr>'
        '<w:tr>'
        '<w:tc><w:p><w:r><w:t>Rotazione chiavi</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>90 giorni</w:t></w:r></w:p></w:tc>'
        '</w:tr>'
        '<w:tr>'
        '<w:tc><w:p><w:r><w:t>Lockout | tentativi</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>5 fallimenti</w:t></w:r></w:p></w:tc>'
        '</w:tr>'
        '</w:tbl>'
        '<w:p><w:r><w:t>Paragrafo conclusivo dopo la tabella.</w:t></w:r></w:p>'
        '</w:body>'
        '</w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
        for nome_img, raw in (includi_immagini or []):
            zf.writestr(f"word/media/{nome_img}", raw)
    return buf.getvalue()


def _crea_xlsx_bytes() -> bytes:
    """Genera un vero archivio .xlsx OOXML in memoria con 2 fogli e sharedStrings."""
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        '<sheet name="Controlli" sheetId="1" r:id="rId1"/>'
        '<sheet name="Soglie" sheetId="2" r:id="rId2"/>'
        '</sheets>'
        '</workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/>'
        '</Relationships>'
    )
    shared_strings = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<si><t>ID</t></si>'
        '<si><t>Controllo</t></si>'
        '<si><t>CTL-01</t></si>'
        '<si><t>Autenticazione MFA</t></si>'
        '<si><t>Metrica</t></si>'
        '<si><t>Giorni</t></si>'
        '<si><t>Retention log</t></si>'
        '</sst>'
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
        '</sheetData>'
        '</worksheet>'
    )
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1"><c r="A1" t="s"><v>4</v></c><c r="B1" t="s"><v>5</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>6</v></c><c r="B2"><v>365</v></c></row>'
        '</sheetData>'
        '</worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared_strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)
    return buf.getvalue()


def _png_finto(byte_totali: int = 3000, seme: bytes = b"A") -> bytes:
    intestazione = b"\x89PNG\r\n\x1a\n"
    return intestazione + (seme * max(1, byte_totali - len(intestazione)))


# ---------- 1. Estrazione Tabelle (DOCX, CSV, XLSX, PDF) ----------

def test_tabelle_docx_preserva_ordine_paragrafo_tabella_paragrafo():
    raw = _crea_docx_bytes()
    testo, tabelle = TD.estrai_docx_strutturato("policy.docx", raw)

    assert len(tabelle) == 1
    tab = tabelle[0]
    assert tab["id"] == "T1"
    assert tab["file"] == "policy.docx"
    assert tab["sorgente"] == "docx"
    assert tab["intestazioni"] == ["Parametro", "Soglia"]
    assert tab["righe"][0] == ["Rotazione chiavi", "90 giorni"]
    # Pipe escapato in cella
    assert r"Lockout \| tentativi" in tab["markdown"]

    # Ordine reale nel documento: paragrafo prima -> tabella -> paragrafo dopo
    pos_prima = testo.index("Paragrafo introduttivo prima della tabella.")
    pos_tab = testo.index("[Tabella T1")
    pos_dopo = testo.index("Paragrafo conclusivo dopo la tabella.")
    assert pos_prima < pos_tab < pos_dopo

    # Integrazione retrocompatibile in allegati.estrai_allegato(..., includi_struttura=True)
    estr = AL.estrai_allegato("policy.docx", raw, includi_struttura=True)
    assert estr["tabelle"] and estr["tabelle"][0]["id"] == "T1"
    assert "[Tabella T1" in estr["testo"]


def test_tabelle_csv_virgola_e_punto_e_virgola():
    csv_virg = "Codice,Descrizione,Giorni\nCTL-01,MFA,90\nCTL-02,Backup,30\n"
    testo1, tabs1 = TD.estrai_csv_strutturato("controlli.csv", csv_virg)
    assert len(tabs1) == 1
    assert tabs1[0]["sorgente"] == "csv"
    assert tabs1[0]["intestazioni"] == ["Codice", "Descrizione", "Giorni"]
    assert tabs1[0]["righe"] == [["CTL-01", "MFA", "90"], ["CTL-02", "Backup", "30"]]
    assert "[Tabella T1]" in testo1

    csv_pv = "Voce;Valore;Note\nRTO;4 ore;Critico\nRPO;1 ora;Database\n"
    _, tabs2 = TD.estrai_csv_strutturato("sla.csv", csv_pv)
    assert tabs2[0]["intestazioni"] == ["Voce", "Valore", "Note"]
    assert tabs2[0]["righe"][0] == ["RTO", "4 ore", "Critico"]

    # Default includi_struttura=False non altera il contratto storico degli allegati CSV
    storico = AL.estrai_allegato("controlli.csv", csv_virg.encode("utf-8"))
    assert "tabelle" not in storico
    assert storico["testo"] == csv_virg

    strutturato = AL.estrai_allegato("controlli.csv", csv_virg.encode("utf-8"), includi_struttura=True)
    assert len(strutturato["tabelle"]) == 1
    assert "[Tabella T1]" in strutturato["testo"]


def test_tabelle_xlsx_e_guardrail_sicurezza_zip_xxe_traversal():
    raw = _crea_xlsx_bytes()
    testo, tabelle = TD.estrai_xlsx_strutturato("matrice.xlsx", raw)
    assert len(tabelle) == 2
    assert tabelle[0]["id"] == "T1"
    assert tabelle[0]["sezione"] == "Controlli"
    assert tabelle[0]["sorgente"] == "xlsx"
    assert tabelle[0]["intestazioni"] == ["ID", "Controllo"]
    assert tabelle[0]["righe"] == [["CTL-01", "Autenticazione MFA"]]
    assert tabelle[1]["id"] == "T2"
    assert tabelle[1]["sezione"] == "Soglie"
    assert tabelle[1]["righe"] == [["Retention log", "365"]]
    assert "[Tabella T1 · Foglio Controlli]" in testo
    assert "[Tabella T2 · Foglio Soglie]" in testo

    # allegati.estrai_allegato supporta .xlsx
    estr = AL.estrai_allegato("matrice.xlsx", raw, includi_struttura=True)
    assert estr["estensione"] == ".xlsx"
    assert len(estr["tabelle"]) == 2

    # 1. Blocco path traversal nello zip
    buf_trav = io.BytesIO()
    with zipfile.ZipFile(buf_trav, "w") as zf:
        zf.writestr("../evil.xml", "<x/>")
    with pytest.raises(AL.ErroreAllegato):
        AL.estrai_allegato("evil.xlsx", buf_trav.getvalue())

    # 2. Blocco XXE / DOCTYPE
    buf_xxe = io.BytesIO()
    with zipfile.ZipFile(buf_xxe, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><workbook/>',
        )
    with pytest.raises(AL.ErroreAllegato):
        AL.estrai_allegato("xxe.xlsx", buf_xxe.getvalue())

    # 3. Blocco zip-bomb (supera MAX_BYTE_DECOMPRESSI_ZIP)
    buf_bomb = io.BytesIO()
    with zipfile.ZipFile(buf_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", b"A" * (TD.MAX_BYTE_DECOMPRESSI_ZIP + 2048))
    with pytest.raises(AL.ErroreAllegato):
        AL.estrai_allegato("bomb.xlsx", buf_bomb.getvalue())


def test_tabelle_pdf_layout_e_upgrade_pdfplumber(monkeypatch):
    class _PagLayout:
        def __init__(self, testo_layout: str):
            self._t = testo_layout

        def extract_text(self, extraction_mode: str = "plain"):
            return self._t

    pagina_testo = (
        "Introduzione alla politica di backup.\n\n"
        "Sistema          RTO        RPO\n"
        "Database         2 ore      15 min\n"
        "Portale Web      4 ore      1 ora\n\n"
        "Nota finale sulla verifica mensile."
    )
    finto_pypdf = types.ModuleType("pypdf")
    finto_pypdf.PdfReader = lambda bio: types.SimpleNamespace(
        is_encrypted=False,
        pages=[_PagLayout(pagina_testo)],
    )
    monkeypatch.setitem(sys.modules, "pypdf", finto_pypdf)
    # Forza assenza di pdfplumber per testare il parser layout deterministico
    monkeypatch.setattr(TD, "_importa_pdfplumber", lambda: None)

    testo, tabelle = TD.estrai_pdf_strutturato("bcp.pdf", b"%PDF-1.4 finto", numera_pagine=True)
    assert len(tabelle) == 1
    assert tabelle[0]["pagina"] == 1
    assert tabelle[0]["sorgente"] == "pdf_layout"
    assert tabelle[0]["intestazioni"] == ["Sistema", "RTO", "RPO"]
    assert tabelle[0]["righe"][0] == ["Database", "2 ore", "15 min"]
    assert "[Pagina 1]" in testo
    assert "[Tabella T1 · Pagina 1]" in testo
    assert "Introduzione alla politica di backup." in testo
    assert "Nota finale sulla verifica mensile." in testo

    # Upgrade opzionale pdfplumber quando presente
    class _PlumberPage:
        def extract_text(self):
            return "Testo pagina uno."

        def extract_tables(self):
            return [[["Area", "Stato"], ["Accessi", "Conforme"]]]

    class _PlumberDoc:
        pages = [_PlumberPage()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    finto_plumber = types.SimpleNamespace(open=lambda bio: _PlumberDoc())
    monkeypatch.setattr(TD, "_importa_pdfplumber", lambda: finto_plumber)
    testo2, tabs2 = TD.estrai_pdf_strutturato("audit.pdf", b"%PDF-1.4 finto", numera_pagine=True)
    assert len(tabs2) == 1
    assert tabs2[0]["sorgente"] == "pdf_pdfplumber"
    assert tabs2[0]["righe"] == [["Accessi", "Conforme"]]
    assert "[Tabella T1 · Pagina 1]" in testo2


# ---------- 2. Figure / Immagini & Analisi Vision opt-in ----------

def test_figure_docx_filtro_micro_icone_e_dedup_sha256():
    micro_icona = _png_finto(400, b"X")         # < 2 KB -> filtrata
    diagramma = _png_finto(4096, b"D")          # valida
    diagramma_dup = _png_finto(4096, b"D")      # identica -> deduplicata
    architettura = _png_finto(5000, b"R")       # distinta -> tenuta
    raw = _crea_docx_bytes(includi_immagini=[
        ("icona.png", micro_icona),
        ("schema1.png", diagramma),
        ("schema1_copia.png", diagramma_dup),
        ("rete.png", architettura),
    ])

    ris = FD.rileva_figure_docx("arch.docx", raw)
    assert ris["figure_rilevate"] == 2
    assert ris["figure_analizzate"] == 0
    assert [f["id"] for f in ris["figure"]] == ["IMG1", "IMG2"]
    assert all(f["origine"] == "estratto_visivo" and f["da_verificare"] is True for f in ris["figure"])
    assert any("non analizzate" in a for a in ris["avvisi"])


def test_figure_pdf_raster_e_pagine_scansionate(monkeypatch):
    img_valida = types.SimpleNamespace(name="img1.png", data=_png_finto(4500, b"P"))
    img_piccola = types.SimpleNamespace(name="bullet.png", data=_png_finto(200, b"B"))

    class _Pag:
        def __init__(self, testo: str, images: list):
            self._t = testo
            self.images = images

        def extract_text(self):
            return self._t

    finto_pypdf = types.ModuleType("pypdf")
    finto_pypdf.PdfReader = lambda bio: types.SimpleNamespace(
        is_encrypted=False,
        pages=[
            _Pag("Pagina ricca di testo narrativo sulla continuità operativa e gestione crisi.", [img_piccola]),
            _Pag("Testo con grafico allegato abbastanza lungo da non sembrare una scansione pura.", [img_valida]),
            _Pag("   ", []),  # scansione pura
        ],
    )
    monkeypatch.setitem(sys.modules, "pypdf", finto_pypdf)
    ris = FD.rileva_figure_pdf("piano.pdf", b"%PDF-1.4")
    assert ris["figure_rilevate"] == 1
    assert ris["figure"][0]["pagina"] == 2
    assert ris["pagine_scansionate"] == [3]
    assert any("pag." in a.lower() for a in ris["avvisi"])


def test_renderer_pdf_guardrail_allowlist_e_degradazione_pulita(monkeypatch):
    # Rifiuta binari fuori allowlist
    with pytest.raises(ValueError, match="non ammesso"):
        FD.renderizza_pagine_pdf(b"%PDF-1.4", [1], renderer="/usr/bin/sh")

    # Degradazione pulita se pdftoppm e mutool non esistono
    monkeypatch.setattr(FD.shutil, "which", lambda nome: None)
    assente = FD.renderizza_pagine_pdf(b"%PDF-1.4", [1])
    assert assente["renderer_disponibile"] is False
    assert assente["immagini"] == []

    # Verifica shell=False e argv chiuso quando pdftoppm è disponibile
    chiamate = []

    def _finto_run(argv, **kw):
        chiamate.append((argv, kw))
        # Scrive un finto PNG nella directory temporanea richiesta da pdftoppm
        prefisso = Path(argv[-1])
        prefisso.parent.mkdir(parents=True, exist_ok=True)
        Path(f"{prefisso}-1.png").write_bytes(_png_finto(3200, b"Z"))
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(FD.shutil, "which", lambda nome: "/usr/local/bin/pdftoppm" if nome == "pdftoppm" else None)
    monkeypatch.setattr(subprocess, "run", _finto_run)

    esito = FD.renderizza_pagine_pdf(b"%PDF-1.4", [1], renderer="pdftoppm")
    assert esito["renderer_disponibile"] is True
    assert len(esito["immagini"]) == 1
    assert chiamate and chiamate[0][1].get("shell") is False
    assert Path(chiamate[0][0][0]).name == "pdftoppm"


def test_analisi_vision_opt_in_cache_badge_e_mascheramento_segreti(tmp_path):
    figura = {
        "id": "IMG1",
        "file": "rete.pdf",
        "pagina": 4,
        "mime": "image/png",
        "byte": 4096,
        "sha256": "a" * 64,
        "dati": _png_finto(4096, b"V"),
        "origine": "estratto_visivo",
        "da_verificare": True,
    }
    segreto_finto = "VERICE_" + "CANARY_" + "778899"
    chiamate = {"n": 0}

    def _finto_vision(fig: dict) -> str:
        chiamate["n"] += 1
        return f"Diagramma firewall DMZ con chiave {segreto_finto} e porta 5432."

    cache_dir = tmp_path / "cache_vision"
    r1 = FD.analizza_figure_con_vision(
        [figura], _finto_vision, cache_dir, modello_vision="qwen3-vl:4b", segreti=[segreto_finto]
    )
    assert chiamate["n"] == 1
    assert r1["figure_analizzate"] == 1
    assert r1["da_cache"] == 0
    voce = r1["risultati"][0]
    assert voce["id"] == "IMG1"
    assert voce["origine"] == "estratto_visivo"
    assert voce["da_verificare"] is True
    assert "[Figura IMG1 · Pagina 4 — estratto visivo da verificare]" in voce["blocco_testo"]
    assert segreto_finto not in voce["descrizione"]
    assert "[SEGRETO]" in voce["descrizione"]

    # Anche il file di cache su disco NON contiene il segreto
    file_cache = list(cache_dir.glob("*.json"))
    assert len(file_cache) == 1
    assert segreto_finto not in file_cache[0].read_text(encoding="utf-8")

    # 2° giro: 100% cache hit, zero nuove chiamate al modello vision
    r2 = FD.analizza_figure_con_vision(
        [figura], _finto_vision, cache_dir, modello_vision="qwen3-vl:4b", segreti=[segreto_finto]
    )
    assert chiamate["n"] == 1
    assert r2["da_cache"] == 1
    assert r2["nuove"] == 0


# ---------- 3. Indice atomico per Tabelle/Figure + 1-salto ----------

def test_indice_blocchi_atomici_tabella_figura_e_rimando_un_salto(tmp_path):
    # Tabella grande (> TARGET_CARATTERI_NODO) che NON deve mai essere spezzata a metà
    righe_lunghe = "\n".join(
        f"| CTL-{i:02d} | Requisito sicurezza dettagliato numero {i} | {i * 10} giorni |"
        for i in range(1, 55)
    )
    doc_md = (
        "# Manuale Controlli\n\n"
        "## Sez. 1 Accessi privilegiati\n"
        "Gli accessi amministrativi richiedono approvazione formale. "
        "Per i parametri completi vedi Tabella 1 e Figura 1.\n\n"
        "[Tabella T1 · Pagina 2]\n"
        "| Codice | Requisito | Soglia |\n"
        "| --- | --- | --- |\n"
        f"{righe_lunghe}\n\n"
        "[Figura IMG1 · Pagina 3 — estratto visivo da verificare]\n"
        "Architettura di segmentazione VLAN: zona DMZ separata da rete interna tramite bastion host.\n"
    )
    sorg = tmp_path / "docs"
    sorg.mkdir()
    (sorg / "manuale.md").write_text(doc_md, encoding="utf-8")

    ind = DM.aggiorna_indice_documenti(sorg, tmp_path / "cache")
    nodi = ind["nodi"]

    nodi_tab = [n for n in nodi if n.get("tipo_blocco") == "tabella"]
    nodi_fig = [n for n in nodi if n.get("tipo_blocco") == "figura"]
    nodi_txt = [n for n in nodi if n.get("tipo_blocco") == "testo"]

    assert len(nodi_tab) == 1
    assert nodi_tab[0]["id_provenienza"] == "T1"
    assert nodi_tab[0]["colonne"] == ["Codice", "Requisito", "Soglia"]
    assert nodi_tab[0]["n_righe"] == 54
    assert nodi_tab[0]["da_verificare"] is False
    # Tabella integra in un unico nodo: prima e ultima riga insieme
    assert "CTL-01" in nodi_tab[0]["testo"] and "CTL-54" in nodi_tab[0]["testo"]

    assert len(nodi_fig) == 1
    assert nodi_fig[0]["id_provenienza"] == "IMG1"
    assert nodi_fig[0]["da_verificare"] is True

    # La prosa resta naturale e intatta
    assert any("approvazione formale" in n["testo"] for n in nodi_txt)

    # Recupero mirato su Sez. 1 deve tirare dentro Tabella 1 e Figura 1 al 1° salto
    res = DM.recupera_mirato(
        ind,
        "Cosa prevede Sez. 1 sugli accessi privilegiati?",
        budget_caratteri=9000,
        espandi_un_salto=True,
    )
    assert res["modalita_recupero"] == "bm25_1salto"
    id_prov = {b.get("id_provenienza") for b in res["blocchi"]}
    assert "T1" in id_prov
    assert "IMG1" in id_prov
    assert res["rimandi_aggiunti"]


# ---------- 4. Recupero Ibrido RRF opzionale & Fallback ----------

def test_recupero_ibrido_rrf_sinonimi_cache_e_fallback(tmp_path):
    sorg = tmp_path / "policy_mfa"
    sorg.mkdir()
    (sorg / "policy_corp.md").write_text(
        "# Politica Identità\n\n"
        "## Sez. 1 Standard aziendale\n"
        "L'accesso ai portali aziendali impone autenticazione a due fattori obbligatoria.\n\n"
        "## Sez. 2 Pulizie uffici\n"
        "Gli uffici della sede vengono sanificati ogni mercoledì sera.\n",
        encoding="utf-8",
    )
    (sorg / "manuale_legacy.md").write_text(
        "# Applicativo Legacy\n\n"
        "## Sez. 1 Login applicativo\n"
        "Il modulo contabilità legacy consente l'ingresso con solo utente e password statica.\n",
        encoding="utf-8",
    )

    ind = DM.aggiorna_indice_documenti(sorg, tmp_path / "cache")

    # Embedding mockato: proietta sia "autenticazione a due fattori" sia "solo utente e password"
    # sullo stesso asse semantico [1.0, 0.0], mentre "pulizie uffici" sta su [0.0, 1.0].
    chiamate_embed = {"n": 0}

    def _finto_embed(testi: list[str]) -> list[list[float]]:
        chiamate_embed["n"] += 1
        out = []
        for t in testi:
            tl = t.lower()
            if any(k in tl for k in ("due fattori", "utente e password", "autenticazione", "login", "credenziali")):
                out.append([0.98, 0.02])
            else:
                out.append([0.02, 0.98])
        return out

    cache_emb = tmp_path / "cache_embed"
    # Domanda che non contiene "utente" né "password", ma cerca le eccezioni sull'autenticazione a due fattori
    res = DM.recupera_mirato(
        ind,
        "autenticazione a due fattori",
        budget_caratteri=3000,
        max_blocchi=2,
        espandi_un_salto=False,
        funzione_embedding=_finto_embed,
        cache_embedding=cache_emb,
        modello_embed="nomic-embed-text",
    )
    assert res["modalita_recupero"] == "ibrido_rrf"
    testi_scelti = "\n".join(b["testo"] for b in res["blocchi"])
    assert "autenticazione a due fattori" in testi_scelti
    assert "solo utente e password" in testi_scelti

    # 2° giro: i vettori dei blocchi sono in cache -> ricalcola solo la query (1 testo)
    testi_inviati = []

    def _embed_spia(testi: list[str]) -> list[list[float]]:
        testi_inviati.extend(testi)
        return _finto_embed(testi)

    res2 = DM.recupera_mirato(
        ind,
        "autenticazione a due fattori",
        budget_caratteri=3000,
        max_blocchi=2,
        espandi_un_salto=False,
        funzione_embedding=_embed_spia,
        cache_embedding=cache_emb,
        modello_embed="nomic-embed-text",
    )
    assert res2["modalita_recupero"] == "ibrido_rrf"
    assert len(testi_inviati) == 1  # solo la domanda, blocchi tutti da cache

    # Fallback pulito se funzione_embedding solleva eccezione
    def _embed_rotto(testi: list[str]):
        raise RuntimeError("Ollama offline")

    res_err = DM.recupera_mirato(
        ind,
        "autenticazione a due fattori",
        budget_caratteri=3000,
        funzione_embedding=_embed_rotto,
    )
    assert res_err["modalita_recupero"] == "bm25_1salto"
    assert res_err["blocchi"]

    # Fallback pulito in indice_progetto.seleziona_contesto quando funzione_embedding è None
    ctx = IP.seleziona_contesto(ind, "Test", "autenticazione a due fattori", 300)
    assert ctx["modalita_recupero"] == "bm25_1salto"


# ---------- 5. Verifica deterministica provenienza strutturata ----------

def test_verifica_riferimenti_strutturati_tabelle_figure_e_allucinazioni():
    blocchi = [
        {
            "bid": "B1",
            "id_provenienza": "B1",
            "tipo_blocco": "testo",
            "da_verificare": False,
            "file": "policy.md",
            "sezione": "Sez. 1",
            "pagina": "pag. 1",
            "testo": "La rotazione delle chiavi segue la tabella allegata.",
        },
        {
            "bid": "B2",
            "id_provenienza": "T1",
            "tipo_blocco": "tabella",
            "da_verificare": False,
            "file": "policy.md",
            "sezione": "Tabella T1",
            "pagina": "pag. 2",
            "testo": "[Tabella T1 · Pagina 2]\n| Parametro | Valore |\n| --- | --- |\n| Rotazione | 90 giorni |",
        },
        {
            "bid": "B3",
            "id_provenienza": "IMG1",
            "tipo_blocco": "figura",
            "da_verificare": True,
            "file": "policy.md",
            "sezione": "Figura IMG1",
            "pagina": "pag. 3",
            "testo": "[Figura IMG1 · Pagina 3 — estratto visivo da verificare]\nFirewall DMZ davanti al database.",
        },
    ]

    output_modello = (
        "Come indicato in [B1] e [T1], la rotazione è fissata a 90 giorni. "
        "L'architettura mostra un firewall DMZ [IMG1]. "
        "Inoltre [T99] impone 730 giorni e [IMG9] mostra un bilanciatore."
    )
    ver = DM.verifica_riferimenti_strutturati(output_modello, blocchi)
    assert "[B1]" in ver["citazioni_certe"]
    assert "[T1]" in ver["citazioni_certe"]
    assert "[IMG1]" in ver["citazioni_da_estratto_visivo"]
    assert "[T99]" in ver["citazioni_inesistenti"]
    assert "[IMG9]" in ver["citazioni_inesistenti"]
    assert ver["ok"] is False

    post = DM.postcontrollo_output(output_modello, blocchi)
    assert post["ok"] is False
    assert "[T99]" in post["citazioni_non_riscontrate"]
    assert "[IMG9]" in post["citazioni_non_riscontrate"]
    assert "[IMG1]" in post["citazioni_da_estratto_visivo"]
    assert "[T99] [NON RISCONTRATO NEGLI ESTRATTI]" in post["testo"]
    # [IMG1] esiste come estratto visivo, quindi NON va marcato come inesistente
    assert "[IMG1] [NON RISCONTRATO NEGLI ESTRATTI]" not in post["testo"]

    # Verifica deterministica sui valori numerici attribuiti a una tabella [T1]
    ver_ok_num = DM.verifica_riferimenti_strutturati("In [T1] la rotazione chiavi è 90 giorni.", blocchi)
    assert ver_ok_num["ok"] is True
    assert ver_ok_num["valori_tabella_non_riscontrati"] == []

    ver_falso_num = DM.verifica_riferimenti_strutturati("In [T1] la rotazione chiavi è 999 giorni.", blocchi)
    assert ver_falso_num["ok"] is False
    assert ver_falso_num["valori_tabella_non_riscontrati"] == [{"tabella": "[T1]", "valore": "999 giorni"}]


def test_integrazione_end_to_end_cartella_locale_xlsx_docx_sola_lettura(tmp_path):
    sorg = tmp_path / "cartella_utente"
    sorg.mkdir()
    (sorg / "policy.docx").write_bytes(_crea_docx_bytes())
    (sorg / "matrice.xlsx").write_bytes(_crea_xlsx_bytes())
    prima = {p.name: p.read_bytes() for p in sorg.iterdir()}

    ind = DM.aggiorna_indice_documenti(sorg, tmp_path / "cache_e2e")
    # Sola lettura rigorosa sulla cartella utente
    assert {p.name: p.read_bytes() for p in sorg.iterdir()} == prima

    nodi_tab = [n for n in ind["nodi"] if n.get("tipo_blocco") == "tabella"]
    assert len(nodi_tab) == 3  # 1 da policy.docx + 2 fogli da matrice.xlsx
    assert any(n["file"] == "matrice.xlsx" and "Retention log" in n["testo"] for n in nodi_tab)
    assert any(n["file"] == "policy.docx" and "Rotazione chiavi" in n["testo"] for n in nodi_tab)


# ---------- 6. Guardia compatibilità stretta Python 3.11+ ----------

def test_compatibilita_python_3_11_moduli_documentali():
    radice = Path(__file__).resolve().parent.parent / "src" / "verice"
    file_target = [
        radice / "tabelle_doc.py",
        radice / "figure_doc.py",
        radice / "allegati.py",
        radice / "indice_progetto.py",
        radice / "documenti_mirati.py",
        Path(__file__).resolve(),
    ]
    for p in file_target:
        sorgente = p.read_text(encoding="utf-8")
        ast.parse(sorgente, filename=str(p), feature_version=(3, 11))
