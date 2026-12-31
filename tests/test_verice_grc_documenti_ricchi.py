"""TDD Giro 2B-1 — Documenti Ricchi + Provenienza Valid-Set e logprobs in GRC.

Copre:
1. Ingestione strutturata (.docx, .xlsx, .csv, .md) con tabelle integre [Tabella T#] e figure (figure_doc) +
   nota trasparente su figure non analizzate + da_verificare_visivo=True su estratti visivi [IMG#];
2. Schema JSON con fonti_id Valid-Set (enum solo sugli ID presenti, lista vuota ammessa) e motivazione/problema
   PRIMA di stato/probabilita/impatto/tipo, con supporto dato_assente/null e calcolo matrice 100% deterministico;
3. Scarto/segnalazione [T99] e numeri errati su tabella (verifica_riferimenti_strutturati + postcontrollo_output);
4. logprobs / confidenza_bassa / schema_fallback / modalita_recupero (ibrido_rrf opzionale) in telemetria_ia,
   chiamata a motori.chat_completa(..., schema_json=..., logprobs=True) e generatore.py con includi_struttura=True;
5. NIST Regia 2.1 (nist_800_30 / nist-sp800-30r1) intoccata;
6. Compatibilità stretta Python 3.11+ (ast.parse(..., feature_version=(3, 11))).

100% offline: nessuna chiamata di rete, nessun LLM reale, zero nuove dipendenze.
"""
import ast
import base64
import copy
import inspect
import io
import json
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verice import motori as M  # noqa: E402
from verice.motori import Motore  # noqa: E402
from verice.server import crea_app  # noqa: E402
from verice.vestiti.grc import definizioni as D  # noqa: E402
from verice.vestiti.grc import generatore as G  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402
from verice.vestiti.grc import regia_fasi as RFA  # noqa: E402
from verice.vestiti.grc import riferimento as RF  # noqa: E402

RADICE = Path(__file__).resolve().parents[1]
MOTORE_OLLAMA = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])
MOTORE_OPENAI = Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["gemma4-12b"])
MODELLO_HTTP = {"motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "gemma4:12b"}

METODOLOGIA_CONFORMITA = {
    "id": "verifica_ricca_fittizia",
    "nome": "Verifica Documenti Ricchi (fittizia)",
    "tipo_valutazione": "conformita",
    "descrizione": "Verifica di conformità su documentazione strutturata con tabelle e figure.",
    "istruzioni_dominio": "Cita sempre gli ID dei blocchi pertinenti.",
    "fasi": [
        {
            "id": "requisiti",
            "titolo": "Requisiti applicabili",
            "tipo": "elenco",
            "prefisso": "REQ",
            "consegna": "Elenca i requisiti di sicurezza tratti dai documenti.",
        },
        {
            "id": "verifica",
            "titolo": "Verifica dei requisiti",
            "tipo": "verifica",
            "prefisso": "V",
            "stati": ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"],
            "consegna": "Verifica ciascun requisito rispetto alle soglie tabellari e all'architettura.",
        },
    ],
}


def _png_finto(byte_totali: int = 3500, seme: bytes = b"P") -> bytes:
    testa = b"\x89PNG\r\n\x1a\n"
    return testa + (seme * max(1, byte_totali - len(testa)))


def _docx_con_tabella_e_figura(*, con_figura: bool = True) -> bytes:
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:t>Sez. 1 Soglie sicurezza</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Il sistema applica la politica di rotazione chiavi descritta nella tabella seguente.</w:t></w:r></w:p>'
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
        '<w:tc><w:p><w:r><w:t>Timeout sessione</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>15 minuti</w:t></w:r></w:p></w:tc>'
        '</w:tr>'
        '</w:tbl>'
        '<w:p><w:r><w:t>Le verifiche sulle soglie sono eseguite con cadenza trimestrale.</w:t></w:r></w:p>'
        '</w:body>'
        '</w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
        if con_figura:
            zf.writestr("word/media/schema_rete.png", _png_finto(4096, b"A"))
    return buf.getvalue()


def _xlsx_controlli() -> bytes:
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
    shared = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<si><t>ID</t></si>'
        '<si><t>Controllo</t></si>'
        '<si><t>CTL-01</t></si>'
        '<si><t>Autenticazione a due fattori obbligatoria</t></si>'
        '<si><t>Metrica</t></si>'
        '<si><t>Valore</t></si>'
        '<si><t>Retention log</t></si>'
        '<si><t>365 giorni</t></si>'
        '</sst>'
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
        '</sheetData></worksheet>'
    )
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1"><c r="A1" t="s"><v>4</v></c><c r="B1" t="s"><v>5</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>6</v></c><c r="B2" t="s"><v>7</v></c></row>'
        '</sheetData></worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)
    return buf.getvalue()


def _app(tmp_path, stream, *, motore=MOTORE_OLLAMA, **opzioni_grc):
    return TestClient(
        crea_app(
            tmp_path,
            scopri_motori=lambda: [motore],
            docker=False,
            opzioni_vestiti={"grc": {"stream": stream} | opzioni_grc},
        ),
        base_url="http://127.0.0.1:7870",
        headers={"X-Verice": "1"},
    )


def _aspetta(c, lid, secondi=20):
    fine = time.monotonic() + secondi
    while time.monotonic() < fine:
        s = c.get(f"/api/vestiti/grc/lavori/{lid}").json()
        if s["stato"] in ("completato", "fallito", "annullato"):
            return s
        time.sleep(0.05)
    raise AssertionError(f"lavoro non completato: {s}")


def _esegui_bytes(c, metodologia, file_bytes: dict[str, bytes], campi=None, *, motore_http=MODELLO_HTTP):
    conv = c.post("/api/conversazioni", json={"modo": "grc"}).json()["id"]
    r = c.post(
        "/api/vestiti/grc/lavori",
        json={
            "conversazione": conv,
            "campi": {"sistema": "Sistema Ricco Demo (fittizio)", "metodologia": metodologia} | (campi or {}),
            "testo": "verifica soglie rotazione chiavi, autenticazione e segmentazione rete",
        } | motore_http,
    )
    assert r.status_code == 200, r.text
    lid = r.json()["id"]
    for nome, dati in file_bytes.items():
        up = c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=dati)
        assert up.status_code == 200, (nome, up.text)
    av = c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    assert av.status_code == 200, av.text
    return lid, conv, _aspetta(c, lid)


# ---------- 1. Tabelle (.docx/.xlsx), Figure (figure_doc) & da_verificare_visivo ----------

def test_grc_documenti_ricchi_docx_xlsx_figure_e_da_verificare_visivo(tmp_path):
    registro = []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"messaggi": messaggi, "schema": schema, "kw": kw})
        p = schema["properties"]
        voce = p["voci"]["items"]["properties"]
        id_validi = voce["fonti_id"]["items"]["enum"]
        t_id = next((x for x in id_validi if x.startswith("T")), id_validi[0])
        img_id = next((x for x in id_validi if x.startswith("IMG")), None)
        if "descrizione" in voce:
            out = {
                "voci": [{
                    "nome": "Rotazione chiavi e segmentazione",
                    "descrizione": (
                        f"La rotazione chiavi è fissata a 90 giorni [{t_id}]"
                        + (f" con firewall DMZ [{img_id}]." if img_id else ".")
                    ),
                    "fonti_id": [x for x in (t_id, img_id) if x],
                    "collegati": [],
                }]
            }
        else:
            out = {
                "voci": [{
                    "nome": "Verifica rotazione chiavi",
                    "collegati": ["REQ-01"],
                    "motivazione": (
                        f"La tabella [{t_id}] impone 90 giorni per la rotazione chiavi"
                        + (f" e l'estratto visivo [{img_id}] mostra il firewall DMZ." if img_id else ".")
                    ),
                    "fonti_id": [x for x in (t_id, img_id) if x],
                    "stato": "Conforme",
                }]
            }
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 40,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200

    doc_visivo_md = (
        "# Architettura rete\n\n"
        "[Figura IMG1 · Pagina 2 — estratto visivo da verificare]\n"
        "Schema della zona DMZ con firewall perimetrale davanti al database interno.\n"
    ).encode("utf-8")

    lid, conv, s = _esegui_bytes(
        c,
        METODOLOGIA_CONFORMITA["id"],
        {
            "policy.docx": _docx_con_tabella_e_figura(con_figura=True),
            "controlli.xlsx": _xlsx_controlli(),
            "architettura.md": doc_visivo_md,
        },
    )
    assert s["stato"] == "completato" and s["esito"] == "verificato", s

    # I prompt ricevono tabelle integre [Tabella T#] e blocchi con ID brevi [B#], [T#], [IMG#]
    prompt_tutti = "\n".join(x["messaggi"][1]["content"] for x in registro)
    assert "[Tabella T1" in prompt_tutti
    assert "Rotazione chiavi" in prompt_tutti and "90 giorni" in prompt_tutti
    assert "Retention log" in prompt_tutti and "365 giorni" in prompt_tutti
    assert "[IMG1]" in prompt_tutti

    # Nota trasparente per figura non analizzata del .docx nel rapporto e negli avvisi
    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "non analizzat" in md.lower()
    messaggi = c.get(f"/api/conversazioni/{conv}").json()["messaggi"]
    assert any("non analizzat" in a.lower() for a in (messaggi[-1].get("avvisi") or []))

    # telemetria_ia nel diario JSON (e rapporto.json) con da_verificare_visivo=True e figure_rilevate >= 1
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    tel = diario["regia"]["telemetria_ia"]
    assert tel["figure_rilevate"] >= 1
    assert tel["da_verificare_visivo"] is True
    assert tel["schema_vincolato"] is True
    assert tel["schema_fallback"] is False
    assert tel["modalita_recupero"] == "bm25_1salto"
    assert tel["citazioni_non_riscontrate"] == []


def test_grc_xlsx_solo_tabelle_funziona_senza_errore_frasi_citabili(tmp_path):
    """Un file .xlsx puro (solo tabelle, nessuna frase narrativa) deve funzionare in RegiaFasi."""
    def stream(motore, modello, messaggi, schema=None, **kw):
        voce = schema["properties"]["voci"]["items"]["properties"]
        id_validi = voce["fonti_id"]["items"]["enum"]
        t_id = next(x for x in id_validi if x.startswith("T"))
        if "descrizione" in voce:
            out = {"voci": [{"nome": "Controllo MFA", "descrizione": f"Previsto in [{t_id}].",
                             "fonti_id": [t_id], "collegati": []}]}
        else:
            out = {"voci": [{"nome": "Verifica MFA", "collegati": ["REQ-01"],
                             "motivazione": f"La tabella [{t_id}] prevede CTL-01.", "fonti_id": [t_id],
                             "stato": "Conforme"}]}
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 20,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200
    lid, _, s = _esegui_bytes(c, METODOLOGIA_CONFORMITA["id"], {"matrice.xlsx": _xlsx_controlli()})
    assert s["stato"] == "completato" and s["esito"] == "verificato", s


# ---------- 2. Schema Valid-Set + motivazione PRIMA del verdetto + dato_assente/null ----------

def test_schema_valid_set_ordine_motivazione_prima_del_verdetto_e_dato_assente(tmp_path):
    registro = []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"schema": schema, "kw": kw, "utente": messaggi[-1]["content"]})
        p = schema["properties"]
        if "testo" in p:
            id_validi = p["fonti_id"]["items"]["enum"]
            out = {
                "testo": (
                    f"Il trattamento dei rischi prioritari si basa sui controlli documentati in [{id_validi[0]}] "
                    "e propone misure concrete di mitigazione, verifica periodica e segregazione degli accessi "
                    "per ridurre l'esposizione residua del sistema nel perimetro analizzato."
                ),
                "fonti_id": [id_validi[0]],
            }
        else:
            voce = p["voci"]["items"]["properties"]
            id_validi = voce["fonti_id"]["items"]["enum"]
            if "descrizione" in voce:
                out = {"voci": [{"nome": "Chiavi crittografiche", "descrizione": f"Gestione chiavi [{id_validi[0]}].",
                                 "fonti_id": [id_validi[0]], "collegati": []}]}
            else:
                # Due voci: una con scale reali (calcolate dalla matrice) e una con dato_assente/null e fonti_id=[]
                out = {
                    "voci": [
                        {
                            "nome": "Scadenza chiavi",
                            "collegati": ["S-01"],
                            "motivazione": f"La tabella [{id_validi[0]}] fissa la rotazione a 90 giorni.",
                            "fonti_id": [id_validi[0]],
                            "probabilita": "Alta",
                            "impatto": "Alto",
                        },
                        {
                            "nome": "Sicurezza fisica sede",
                            "collegati": ["S-01"],
                            "motivazione": "I documenti esaminati non riportano informazioni sulla sicurezza fisica.",
                            "fonti_id": [],
                            "probabilita": None,
                            "impatto": "dato_assente",
                        },
                    ]
                }
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 50,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    d = D.valida(copy.deepcopy(D.ESEMPIO))
    assert c.post("/api/grc/metodologie", json=d).status_code == 200
    lid, _, s = _esegui_bytes(c, d["id"], {"policy.docx": _docx_con_tabella_e_figura(con_figura=False)})
    assert s["stato"] == "completato" and s["esito"] == "verificato", s

    # Fase 3 (valutazione): controlla ordine proprietà e Valid-Set enum
    schema_val = registro[2]["schema"]
    voce_props = schema_val["properties"]["voci"]["items"]["properties"]
    chiavi = list(voce_props.keys())
    assert chiavi.index("motivazione") < chiavi.index("probabilita")
    assert chiavi.index("motivazione") < chiavi.index("impatto")
    assert voce_props["fonti_id"]["minItems"] == 0
    enum_fonti = voce_props["fonti_id"]["items"]["enum"]
    assert enum_fonti and all(x.startswith(("B", "T", "IMG")) for x in enum_fonti)
    assert "T99" not in enum_fonti
    # Scale chiuse + dato_assente/None ammessi; livello MAI nello schema
    assert "livello" not in voce_props
    assert None in voce_props["probabilita"]["enum"] and "dato_assente" in voce_props["probabilita"]["enum"]
    assert registro[2]["kw"].get("logprobs") is True
    assert registro[2]["kw"].get("schema_json") == schema_val

    # Calcolo matrice 100% deterministico per la prima voce (Alta x Alto = Alto), dato_assente per la seconda
    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "| R-01 | Scadenza chiavi | S-01 | Alta | Alto | Alto |" in md
    assert "| R-02 | Sicurezza fisica sede | S-01 | dato_assente | dato_assente | dato_assente |" in md


def test_revisore_bozza_schema_problema_prima_di_tipo_e_valid_set_fonti_id(tmp_path):
    registro = []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"schema": schema, "kw": kw})
        if "b_id_evidenza" in schema["properties"]:
            ev = next((x for x in schema["properties"]["b_id_evidenza"]["enum"] if isinstance(x, str)), None)
            out = {
                "motivazione": "La bozza richiama il requisito senza contraddire la tabella.",
                "id_evidenza": ev,
                "valore_fonte": "Rotazione chiavi",
                "valore_affermato": "REQ-01 Rotazione chiavi.",
                "esito": "supportata",
            }
            yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
            yield {
                "tipo": "fine",
                "motivo": "stop",
                "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
                "token_generati": 30,
                "avvisi": [],
            }
            return
        ril_props = schema["properties"]["rilievi"]["items"]["properties"]
        id_validi = ril_props["fonti_id"]["items"]["enum"]
        t_id = next((x for x in id_validi if x.startswith("T")), id_validi[0])
        out = {
            "rilievi": [{
                "problema": f"La bozza omette la soglia di 90 giorni indicata in [{t_id}].",
                "correzione": f"Inserire la soglia di rotazione chiavi a 90 giorni [{t_id}].",
                "fonti_id": [t_id],
                "tipo": "lacuna",
            }],
            "giudizio": f"Sezione da integrare con i dati di [{t_id}].",
        }
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 40,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200
    bozza = b"# Bozza\n\n## 1. Requisiti applicabili\n- REQ-01 Rotazione chiavi.\n"
    lid, _, s = _esegui_bytes(
        c,
        METODOLOGIA_CONFORMITA["id"],
        {"bozza-verifica.md": bozza, "policy.docx": _docx_con_tabella_e_figura(con_figura=True)},
        {"modalita": "revisiona"},
    )
    assert s["stato"] == "completato" and s["esito"] == "verificato", s

    ril_props = registro[0]["schema"]["properties"]["rilievi"]["items"]["properties"]
    chiavi = list(ril_props.keys())
    assert chiavi.index("problema") < chiavi.index("tipo")
    assert chiavi.index("fonti_id") < chiavi.index("tipo")
    assert registro[0]["kw"].get("logprobs") is True

    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    assert "telemetria_ia" in rev
    assert rev["telemetria_ia"]["figure_rilevate"] == 1
    assert rev["telemetria_ia"]["schema_vincolato"] is True


# ---------- 3. Scarto/segnalazione [T99] e numeri errati su tabella ----------

def test_scarto_t99_e_segnalazione_numeri_errati_su_tabella(tmp_path):
    def stream(motore, modello, messaggi, schema=None, **kw):
        voce = schema["properties"]["voci"]["items"]["properties"]
        id_validi = voce["fonti_id"]["items"]["enum"]
        t_id = next(x for x in id_validi if x.startswith("T"))
        if "descrizione" in voce:
            out = {
                "voci": [{
                    "nome": "Rotazione chiavi",
                    "descrizione": f"In [{t_id}] la rotazione chiavi è 999 giorni e [{t_id}] richiama anche [T99].",
                    "fonti_id": [t_id, "T99"],
                    "collegati": [],
                }]
            }
        else:
            out = {
                "voci": [{
                    "nome": "Verifica rotazione",
                    "collegati": ["REQ-01"],
                    "motivazione": f"Secondo [{t_id}] la rotazione chiavi è 90 giorni, mentre [T99] non esiste.",
                    "fonti_id": [t_id, "T99"],
                    "stato": "Conforme",
                }]
            }
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 40,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200
    lid, _, s = _esegui_bytes(
        c,
        METODOLOGIA_CONFORMITA["id"],
        {"policy.docx": _docx_con_tabella_e_figura(con_figura=False)},
    )
    assert s["stato"] == "completato", s

    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "[T99] [NON RISCONTRATO NEGLI ESTRATTI]" in md
    assert "999 giorni" in md and "NON RISCONTRATO" in md

    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    tel = diario["regia"]["telemetria_ia"]
    assert "[T99]" in tel["citazioni_non_riscontrate"]
    assert {"tabella": "[T1]", "valore": "999 giorni"} in tel["valori_tabella_non_riscontrati"]
    # T99 è stato scartato da fonti_id validate della voce
    voci_req = diario["regia"]["fasi"][0]["voci"]
    assert "T99" not in voci_req[0]["fonti_id"]
    assert "T1" in voci_req[0]["fonti_id"]


# ---------- 4. logprobs / confidenza_bassa / schema_fallback / RRF / generatore ----------

def test_logprobs_confidenza_bassa_schema_fallback_e_ibrido_rrf_in_telemetria(tmp_path):
    def finto_embed(testi: list[str]) -> list[list[float]]:
        return [[0.9, 0.1] if "chiav" in t.lower() or "rotaz" in t.lower() else [0.1, 0.9] for t in testi]

    def stream(motore, modello, messaggi, schema=None, **kw):
        assert kw.get("logprobs") is True
        assert kw.get("schema_json") == schema
        voce = schema["properties"]["voci"]["items"]["properties"]
        id_validi = voce["fonti_id"]["items"]["enum"]
        b_id = id_validi[0]
        if "descrizione" in voce:
            out = {"voci": [{"nome": "Rotazione", "descrizione": f"Politica [{b_id}].",
                             "fonti_id": [b_id], "collegati": []}]}
        else:
            out = {"voci": [{"nome": "Verifica", "collegati": ["REQ-01"],
                             "motivazione": f"Politica verificata [{b_id}].",
                             "fonti_id": [b_id], "stato": "Conforme"}]}
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 20,
            "avvisi": [],
            "schema_fallback": True,
            "confidenza": {
                "disponibile": True,
                "media": 0.41,
                "minima": 0.09,
                "token_incerti": 6,
                "token_totali": 20,
            },
        }

    c = _app(tmp_path, stream, motore=MOTORE_OPENAI, funzione_embedding=finto_embed)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200
    motore_http = {"motore_tipo": "openai", "motore_url": "http://127.0.0.1:8080", "modello": "gemma4-12b"}
    lid, _, s = _esegui_bytes(
        c,
        METODOLOGIA_CONFORMITA["id"],
        {"policy.docx": _docx_con_tabella_e_figura(con_figura=False)},
        motore_http=motore_http,
    )
    assert s["stato"] == "completato", s

    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    tel = diario["regia"]["telemetria_ia"]
    assert tel["schema_fallback"] is True
    assert tel["schema_vincolato"] is False
    assert tel["modalita_recupero"] == "ibrido_rrf"
    assert tel["confidenza"]["disponibile"] is True
    assert tel["confidenza"]["confidenza_bassa"] is True
    assert tel["confidenza"]["media"] == pytest.approx(0.41, abs=1e-3)

    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "confidenza" in md.lower()


def test_chiamante_chiama_motori_chat_completa_con_schema_json_e_logprobs(monkeypatch):
    chiamate = []

    def finta_chat_completa(motore, modello, messaggi, **kw):
        chiamate.append((motore, modello, messaggi, kw))
        return (
            '{"ok": true}',
            {
                "tipo": "fine",
                "motivo": "stop",
                "token_letti": 50,
                "token_generati": 5,
                "schema_fallback": False,
                "confidenza": {"disponibile": True, "media": 0.88, "minima": 0.70,
                               "token_incerti": 0, "token_totali": 5},
            },
        )

    monkeypatch.setattr(M, "chat_completa", finta_chat_completa)
    import threading
    chiama = RP.chiamante(MOTORE_OPENAI, "gemma4-12b", threading.Event(), logprobs=True, usa_schema_json=True)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    r = chiama("sistema", "utente", schema=schema)
    assert len(chiamate) == 1
    assert chiamate[0][3]["schema_json"] == schema
    assert chiamate[0][3]["logprobs"] is True
    assert r["schema_vincolato"] is True
    assert r["schema_fallback"] is False
    assert r["confidenza"]["media"] == 0.88


def test_generatore_legge_tabelle_strutturate_e_propaga_schema_json_logprobs(tmp_path):
    registro = []
    bozza_ok = {
        "nome": "Metodologia Tabellare Fittizia",
        "descrizione": "Metodologia estratta da documento Word con tabella scale.",
        "standard": "Norma Fittizia T-1",
        "tipo_valutazione": "conformita",
        "fasi": [
            {"titolo": "Soglie operative", "consegna": "Verifica soglie.", "tipo": "verifica",
             "prefisso": "S", "stati": ["Conforme", "Non conforme"]},
        ],
        "istruzioni_dominio": "Usa la tabella delle soglie.",
        "esempio_guida": "Sistema fittizio Demo-T.",
        "note": "",
    }

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"messaggi": messaggi, "schema": schema, "kw": kw})
        yield {"tipo": "testo", "testo": json.dumps(bozza_ok, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 50,
            "avvisi": [],
            "confidenza": {"disponibile": True, "media": 0.82, "minima": 0.55,
                           "token_incerti": 0, "token_totali": 50},
        }

    c = _app(tmp_path, stream)
    docx_bytes = _docx_con_tabella_e_figura(con_figura=True)
    r = c.post(
        "/api/grc/metodologie/genera",
        json={
            "descrizione": "",
            "file": {"nome": "norma.docx", "contenuto_b64": base64.b64encode(docx_bytes).decode()},
        } | MODELLO_HTTP,
    )
    assert r.status_code == 200, r.text
    gid = r.json()["id"]
    fine = time.monotonic() + 20
    while not (s := c.get(f"/api/grc/metodologie/genera/{gid}").json())["finito"]:
        assert time.monotonic() < fine, s
        time.sleep(0.02)
    assert s["stato"] == "completato", s
    prompt = registro[0]["messaggi"][1]["content"]
    assert "[Tabella T1" in prompt and "90 giorni" in prompt
    assert registro[0]["schema"] == G.SCHEMA
    assert registro[0]["kw"].get("schema_json") == G.SCHEMA
    assert registro[0]["kw"].get("logprobs") is True
    assert s["telemetria_ia"]["figure_rilevate"] == 1
    assert s["telemetria_ia"]["confidenza"]["disponibile"] is True


def test_riferimento_passaggi_propaga_funzione_embedding_opzionale():
    testo = (
        "# Norma Fittizia\n\n"
        "## 1. Accessi\n"
        "L'accesso ai portali richiede autenticazione a due fattori.\n\n"
        "## 2. Pulizie\n"
        "Gli uffici sono puliti ogni mercoledì." + (" Dettaglio neutro." * 180) + "\n\n"
        "## 3. Legacy\n"
        "Il modulo legacy usa solo utente e password statica.\n"
    )
    ind = RF.indicizza("norma.md", testo)

    def embed(testi: list[str]) -> list[list[float]]:
        return [[0.95, 0.05] if any(k in t.lower() for k in ("due fattori", "password")) else [0.05, 0.95]
                for t in testi]

    det = RF.passaggi_dettagliati(ind, "autenticazione a due fattori", budget=650, funzione_embedding=embed)
    assert det["modalita_recupero"] == "ibrido_rrf"
    assert "password statica" in det["testo"]
    # Retrocompatibilità: passaggi() restituisce ancora str
    assert isinstance(RF.passaggi(ind, "autenticazione a due fattori", budget=650, funzione_embedding=embed), str)


# ---------- 5. NIST Regia 2.1 intoccata ----------

@pytest.mark.parametrize("scelta", ["nist_800_30", "nist-sp800-30r1"])
def test_nist_800_30_invariata_temperatura_soglia_e_zero_logprobs(tmp_path, scelta):
    from test_regia import GT
    from test_regia_intera import SEZ, _copione_completo

    copione = list(_copione_completo([{"testo": SEZ}] * 4))
    chiamate = []

    def stream(motore, modello, messaggi, **kw):
        chiamate.append(kw)
        r = copione.pop(0)
        testo = r if isinstance(r, str) else json.dumps(r)
        yield {"tipo": "testo", "testo": testo}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": 0, "token_generati": 10, "avvisi": []}

    c = _app(tmp_path, stream)
    conv = c.post("/api/conversazioni", json={"modo": "grc"}).json()["id"]
    r = c.post(
        "/api/vestiti/grc/lavori",
        json={
            "conversazione": conv,
            "campi": {"sistema": "Drone Test", "metodologia": scelta, "modalita": "crea"},
            "testo": "collegamenti radio",
        } | MODELLO_HTTP,
    )
    lid = r.json()["id"]
    for nome, testo in GT.items():
        c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    s = _aspetta(c, lid)
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    assert RP.MAX_CARATTERI_PER_TOKEN_GRC == 10.0
    assert inspect.signature(RP.chiamante).parameters["temperatura"].default == 0.2
    assert all(k["temperatura"] == 0.2 for k in chiamate)
    assert all(not k.get("logprobs") for k in chiamate)
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert diario["regia"]["braccio"] == "regia2"


# ---------- 6. Compatibilità stretta Python 3.11+ ----------

def test_compatibilita_python_3_11_moduli_grc():
    cartella_grc = RADICE / "src" / "verice" / "vestiti" / "grc"
    for p in (
        cartella_grc / "riferimento.py",
        cartella_grc / "rapporto.py",
        cartella_grc / "regia_fasi.py",
        cartella_grc / "generatore.py",
        cartella_grc / "verifica_affermazioni.py",
        cartella_grc / "plugin.py",
        Path(__file__).resolve(),
    ):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))


# ---------- 7. Verifica per affermazione (sostituisce confronto_passi) + .csv/.xlsx in UI GRC ----------

def test_revisiona_bozza_integra_verifica_affermazioni_markdown_json_e_telemetria(tmp_path):
    registro = []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"schema": schema, "utente": messaggi[-1]["content"], "kw": kw})
        if "b_id_evidenza" in schema["properties"]:
            ev = next((x for x in schema["properties"]["b_id_evidenza"]["enum"] if isinstance(x, str)), None)
            if "365 giorni" in messaggi[-1]["content"] and "90 giorni" in messaggi[-1]["content"]:
                out = {
                    "motivazione": "La bozza indica 365 giorni per la rotazione chiavi, ma la tabella T1 impone 90 giorni.",
                    "id_evidenza": ev,
                    "valore_fonte": "90 giorni",
                    "valore_affermato": "365 giorni",
                    "esito": "contraddetta",
                }
            else:
                out = {
                    "motivazione": "Nessuna contraddizione rilevata.",
                    "id_evidenza": ev,
                    "valore_fonte": "Rotazione chiavi",
                    "valore_affermato": "Rotazione chiavi",
                    "esito": "supportata",
                }
        else:
            ril_props = schema["properties"]["rilievi"]["items"]["properties"]
            id_validi = ril_props["fonti_id"]["items"]["enum"]
            t_id = next((x for x in id_validi if x.startswith("T")), id_validi[0])
            out = {
                "rilievi": [{
                    "problema": f"La bozza riporta una soglia errata rispetto a [{t_id}].",
                    "correzione": f"Allineare la rotazione chiavi a 90 giorni [{t_id}].",
                    "fonti_id": [t_id],
                    "tipo": "errore",
                }],
                "giudizio": f"Presente incongruenza numerica rispetto a [{t_id}].",
            }
        yield {"tipo": "testo", "testo": json.dumps(out, ensure_ascii=False)}
        yield {
            "tipo": "fine",
            "motivo": "stop",
            "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
            "token_generati": 40,
            "avvisi": [],
        }

    c = _app(tmp_path, stream)
    assert c.post("/api/grc/metodologie", json=METODOLOGIA_CONFORMITA).status_code == 200
    bozza = (
        "# Bozza Verifica\n\n"
        "## 1. Requisiti applicabili\n"
        "Il sistema esegue la rotazione delle chiavi ogni 365 giorni secondo la bozza interna.\n\n"
        "## 2. Verifica dei requisiti\n"
        "| ID | Requisito | Stato |\n|---|---|---|\n| V-01 | Rotazione chiavi | Conforme |\n"
    ).encode("utf-8")

    lid, _, s = _esegui_bytes(
        c,
        METODOLOGIA_CONFORMITA["id"],
        {"bozza-soglie.md": bozza, "policy.docx": _docx_con_tabella_e_figura(con_figura=False)},
        {"modalita": "revisiona"},
    )
    assert s["stato"] == "completato" and s["esito"] == "verificato", s

    # Verifica presenza sezione dedicata e copertura nel Markdown
    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "## Conflitti e verifiche per affermazione" in md
    assert "Copertura" in md
    assert "CF1" in md and "Contraddetta" in md
    assert "[BZ2]" in md and "[T1]" in md
    assert "365 giorni" in md and "90 giorni" in md

    # Verifica salvataggio in revisione.json e conteggi in telemetria_ia
    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    assert len(rev["conflitti"]) >= 1
    assert len(rev["affermazioni"]) >= 2
    cf = rev["conflitti"][0]
    assert cf["id"] == "CF1" and cf["esito"] == "contraddetta"
    assert cf["id_a"] == "BZ2" and cf["id_b"] == "T1"
    tel = rev["telemetria_ia"]
    assert tel["conflitti_rilevati"] >= 1
    assert tel["conflitti_confermati"] >= 1
    assert tel["affermazioni_verificabili"] >= 2


def test_manifest_grc_accetta_csv_e_xlsx():
    manifest = json.loads((RADICE / "src/verice/vestiti/grc/manifest.json").read_text(encoding="utf-8"))
    acc_doc = manifest["modulo"]["file"]["accetta"]
    assert ".csv" in acc_doc and ".xlsx" in acc_doc
    corsia_gen = next(
        c for c in manifest["modulo"]["campi"][1]["gestione"]["corsie"] if c["tipo"] == "genera"
    )
    assert ".csv" in corsia_gen["accetta"] and ".xlsx" in corsia_gen["accetta"]


def test_revisore_bozza_budget_verifica_e_istruzioni_sobrissime():
    assert RFA.MAX_CHIAMATE_VERIFICA_REVISIONE == 20

    met = D.valida(METODOLOGIA_CONFORMITA)
    prompt_catturati = []

    def chiama_cattura(sis, ute, schema=None):
        prompt_catturati.append(ute)
        if "b_id_evidenza" in schema["properties"]:
            ev = next((x for x in schema["properties"]["b_id_evidenza"]["enum"] if isinstance(x, str)), None)
            return {
                "testo": json.dumps({
                    "motivazione": "Coerente.",
                    "id_evidenza": ev,
                    "valore_fonte": "15 minuti",
                    "valore_affermato": "15 minuti",
                    "esito": "supportata",
                }),
                "token_out": 15, "token_in": 80, "tempo": 0.01,
            }
        return {"testo": json.dumps({"rilievi": [], "giudizio": "Coerente."}), "token_out": 15, "token_in": 80, "tempo": 0.01}

    rev_p = RFA.RevisoreBozza(
        chiama_cattura, {"doc1.md": "Timeout 15 minuti."}, "bozza.md", "## Requisiti applicabili\nTimeout 15 minuti.",
        met, "Sistema", "Ambito", documenti_testo={"doc1.md": "## Sez 1\nTimeout 15 minuti."},
    )
    assert rev_p.max_chiamate_verifica == 20
    rev_p.esegui()
    assert prompt_catturati
    assert "MAI per parafrasi equivalenti" in prompt_catturati[0]


# ---------- Fase 7c: controllo deterministico sulle assenze dichiarate ----------

_RIGA_116 = "| CT-116 | Rotazione dei certificati dei servizi esposti su Internet | 180 giorni | Annuale | Team PKI |"


def _md_catalogo() -> str:
    dati = [_RIGA_116 if i == 116 else
            f"| CT-{i:03d} | Verifica periodica del presidio numero {i} della rete aziendale interna | {i} giorni | "
            f"Mensile | Team {i % 7} |" for i in range(1, 121)]
    return ("## Sez. 2 Catalogo dei controlli\n\nIl catalogo dei controlli in vigore è nella tabella seguente.\n\n"
            "[Tabella T1 · Sez. 2 Catalogo dei controlli]\n| ID | Controllo | Soglia | Frequenza | Responsabile |\n"
            "| --- | --- | --- | --- | --- |\n" + "\n".join(dati) + "\n")


def _revisore_catalogo(chiama=None) -> RFA.RevisoreBozza:
    md = _md_catalogo()
    return RFA.RevisoreBozza(chiama or (lambda *a, **k: None), {"policy.docx": md}, "bozza.md",
                             "## Requisiti applicabili\nCT-116 ha una soglia di 30 giorni.",
                             D.valida(METODOLOGIA_CONFORMITA), "Sistema", "Ambito",
                             documenti_testo={"policy.docx": md}, max_chiamate_verifica=0)


def _risposta(problema: str, giudizio: str = "Sezione da correggere.") -> dict:
    return {"rilievi": [{"tipo": "errore", "problema": problema,
                         "correzione": "Allineare la frase della bozza alla riga del catalogo.", "fonti_id": ["T1"]}],
            "giudizio": giudizio}


def _valida(rev, o, stato=None):
    return rev.valida(o, set(), [], ["T1"], stato)


def test_assenza_smentita_con_la_riga_vera():
    rev = _revisore_catalogo()
    with pytest.raises(ValueError) as e:
        _valida(rev, _risposta("CT-116 non esiste nel catalogo T1, che si ferma a CT-095."))
    msg = str(e.value)
    assert "rilievo 1, problema" in msg and _RIGA_116 in msg and "CT-120" in msg
    assert rev.telemetria_ia()["assenze_smentite"] == 2  # CT-116 assente e catalogo fermo a CT-095
    with pytest.raises(ValueError, match="CT-116"):  # la parte nominata è quella che contiene la riga
        _valida(rev, _risposta("CT-116 non compare nella Sez. 2 della policy."))


def test_nome_fra_virgolette_presente_nei_documenti_rifiutato():
    rev = _revisore_catalogo()
    with pytest.raises(ValueError, match="Rotazione dei certificati"):
        _valida(rev, _risposta("Nel catalogo T1 non esiste un controllo denominato «rotazione dei certificati dei "
                               "servizi esposti…»."))


def test_assenze_vere_e_frasi_sulla_bozza_accettate():
    rev = _revisore_catalogo()
    for problema in (
        "Il controllo «telecamere del parcheggio aziendale» non esiste nella policy.",  # A1: assente davvero
        "La bozza non contiene CT-050 del catalogo T1.",  # soggetto: la bozza
        "La soglia di 30 giorni di CT-116 non è riportata nel catalogo T1, che indica 180 giorni.",  # un valore
        "Non esiste una deroga per CT-116 nella policy.",  # una deroga, non il controllo
        "CT-116 non risulta conforme al catalogo T1.",  # «non risulta» non di assenza
        "CT-116 non compare nello storico dell'Appendice A.",  # parte nominata che non contiene CT-116
    ):
        assert _valida(rev, _risposta(problema))["rilievi"][0]["problema"]
    assert rev.telemetria_ia()["assenze_smentite"] == 0


def test_giudizio_con_un_assenza_falsa_rifiutato():
    rev = _revisore_catalogo()
    with pytest.raises(ValueError, match="giudizio"):
        _valida(rev, _risposta("La bozza attribuisce a CT-116 una soglia diversa dal catalogo T1.",
                               "La sezione è coerente, salvo CT-116 che non compare nella tabella T1."))


def test_interruttore_spento_accetta(monkeypatch):
    monkeypatch.setattr(RFA.RevisoreBozza, "CONTROLLO_ASSENZE", False)
    rev = _revisore_catalogo()
    assert _valida(rev, _risposta("CT-116 non esiste nel catalogo T1."))
    assert rev.telemetria_ia()["assenze_smentite"] == 0


def test_dopo_il_primo_rifiuto_della_sezione_si_annota_invece_di_far_fallire():
    rev = _revisore_catalogo()
    stato: dict = {}
    o = _risposta("CT-116 non esiste nel catalogo T1.")
    with pytest.raises(ValueError):
        _valida(rev, o, stato)
    out = _valida(rev, o, stato)
    assert "[ASSENZA NON CONFERMATA: CT-116 compare in policy.docx, T1]" in out["rilievi"][0]["problema"]
    tel = rev.telemetria_ia()
    assert tel["assenze_smentite"] == 2 and tel["assenze_annotate"] == 1


def test_la_sezione_rifiutata_riceve_la_riga_e_si_corregge():
    """Il rifiuto passa per `_passo`: la seconda richiesta contiene la riga vera e la risposta corretta vale."""
    prompt: list[str] = []
    risposte = [_risposta("CT-116 non esiste nel catalogo T1."),
                _risposta("La bozza indica 30 giorni per CT-116, mentre il catalogo T1 indica 180 giorni.")]

    def chiama(sistema, utente, schema=None):
        prompt.append(utente)
        return {"testo": json.dumps(risposte[len(prompt) - 1], ensure_ascii=False), "token_in": 100,
                "token_out": 20, "tempo": 0.01}

    rev = _revisore_catalogo(chiama)
    esito = rev.sezione(1, "Requisiti applicabili", {"titolo": "Requisiti applicabili",
                                                       "testo": "CT-116 ha una soglia di 30 giorni."}, [])
    assert len(prompt) == 2
    assert "La tua risposta precedente non è valida" in prompt[1] and _RIGA_116 in prompt[1]
    assert "180 giorni" in esito["rilievi"][0]["problema"]
    assert "ASSENZA NON CONFERMATA" not in esito["rilievi"][0]["problema"]
