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
        if "esito" in schema["properties"]:
            out = {
                "motivazione": "La bozza richiama il requisito senza contraddire la tabella.",
                "span_a": "REQ-01 Rotazione chiavi.",
                "span_b": "Rotazione chiavi",
                "esito": "coerenti",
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
        cartella_grc / "confronto_passi.py",
        cartella_grc / "plugin.py",
        Path(__file__).resolve(),
    ):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))


# ---------- 7. Giro 2B-2: Confronto Passi Affiancati + .csv/.xlsx in UI GRC ----------

def test_confronto_seleziona_coppie_candidate_numeriche_tematiche_tetto_e_no_identici():
    from verice.vestiti.grc import confronto_passi as CP

    blocchi_a = [
        {"id": "a1", "id_breve": "BZ1", "file": "bozza.md", "sezione": "Accessi",
         "testo": "Il modulo contabilità legacy permette accesso con sola password statica."},
        {"id": "a2", "id_breve": "BZ2", "file": "bozza.md", "sezione": "Soglie",
         "testo": "La rotazione delle chiavi crittografiche avviene ogni 365 giorni."},
        {"id": "a3", "id_breve": "BZ3", "file": "bozza.md", "sezione": "Mensa",
         "testo": "Il menu della mensa aziendale cambia ogni venerdì."},
        {"id": "a4", "id_breve": "BZ4", "file": "policy.md", "sezione": "Duplicato stesso file",
         "testo": "La politica impone autenticazione a due fattori (MFA) obbligatoria."},
    ]
    blocchi_b = [
        {"id": "b1", "id_breve": "B1", "file": "policy.md", "sezione": "Autenticazione",
         "testo": "La politica impone autenticazione a due fattori (MFA) obbligatoria su tutti i portali."},
        {"id": "b2", "id_breve": "T1", "file": "soglie.docx", "sezione": "Tabella T1", "tipo_blocco": "tabella",
         "testo": "[Tabella T1]\n| Parametro | Soglia |\n| --- | --- |\n| Rotazione chiavi | 90 giorni |"},
        {"id": "b3", "id_breve": "B2", "file": "bozza.md", "sezione": "Accessi",
         "testo": "Il modulo contabilità legacy permette accesso con sola password statica."},
    ]

    coppie = CP.seleziona_coppie_candidate(blocchi_a, blocchi_b, max_coppie=6)
    id_coppie = [(c["passo_a"]["id_breve"], c["passo_b"]["id_breve"]) for c in coppie]
    # Trova la coppia implicita MFA vs sola password e la coppia numerica 365 giorni vs 90 giorni
    assert ("BZ1", "B1") in id_coppie
    assert ("BZ2", "T1") in id_coppie
    # Non accoppia blocchi dello stesso file o identici
    assert all(c["passo_a"]["file"] != c["passo_b"]["file"] for c in coppie)
    assert ("BZ4", "B1") not in id_coppie
    assert ("BZ1", "B2") not in id_coppie

    # Tetto rigoroso max_coppie
    coppie_cap = CP.seleziona_coppie_candidate(blocchi_a, blocchi_b, max_coppie=1)
    assert len(coppie_cap) == 1

    # Deduplica coppie simmetriche quando i due insiemi coincidono
    simm = CP.seleziona_coppie_candidate(blocchi_a + blocchi_b, blocchi_a + blocchi_b, max_coppie=10)
    chiavi = [
        tuple(sorted(((c["passo_a"]["file"], c["passo_a"]["id_breve"]),
                      (c["passo_b"]["file"], c["passo_b"]["id_breve"]))))
        for c in simm
    ]
    assert len(chiavi) == len(set(chiavi))


def test_confronto_contraddizione_implicita_passi_integri_e_schema_motivazione_prima_di_esito():
    from verice.vestiti.grc import confronto_passi as CP

    passo_a = {
        "id": "p1", "id_breve": "B1", "file": "policy_corp.md", "sezione": "Sez. 1",
        "testo": "L'accesso ai portali aziendali impone autenticazione a due fattori (MFA) obbligatoria.",
    }
    passo_b = {
        "id": "p2", "id_breve": "B2", "file": "manuale_legacy.md", "sezione": "Login",
        "testo": "Il modulo legacy consente l'accesso con sola password statica senza secondo fattore.",
    }
    chiamate = []

    def finto_modello(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate.append({"sistema": sistema, "utente": utente, "schema_json": schema_json, "logprobs": logprobs})
        return {
            "testo": json.dumps({
                "motivazione": "La policy impone MFA obbligatoria mentre il manuale legacy ammette sola password.",
                "span_a": "autenticazione a due fattori (MFA) obbligatoria",
                "span_b": "accesso con sola password statica",
                "esito": "contraddizione",
            }, ensure_ascii=False),
            "schema_imposto": True,
            "schema_fallback": False,
        }

    ris = CP.verifica_coppia_affiancata(passo_a, passo_b, finto_modello, doppia_direzione=False)
    assert len(chiamate) == 1
    assert chiamate[0]["logprobs"] is True
    # I due passi originali integri compaiono nel prompt (nessuna riduzione a tuple)
    assert passo_a["testo"] in chiamate[0]["utente"]
    assert passo_b["testo"] in chiamate[0]["utente"]
    # Ordine schema obbligatorio: motivazione PRIMA di esito
    chiavi_schema = list(chiamate[0]["schema_json"]["properties"].keys())
    assert chiavi_schema.index("motivazione") < chiavi_schema.index("esito")
    assert chiamate[0]["schema_json"]["properties"]["esito"]["enum"] == [
        "coerenti", "contraddizione", "non_confrontabili"
    ]
    assert ris["stato"] == "confermata"
    assert ris["esito"] == "contraddizione_confermata"
    assert ris["span_a_verificato"] is True and ris["span_b_verificato"] is True
    assert ris["da_verificare_visivo"] is False


def test_confronto_span_inventato_degrada_a_da_verificare_e_propaga_visivo():
    from verice.vestiti.grc import confronto_passi as CP

    passo_a = {
        "id": "p1", "id_breve": "BZ1", "file": "bozza.md", "sezione": "Rete",
        "testo": "Il database interno è esposto direttamente su Internet senza firewall.",
    }
    passo_b = {
        "id": "p2", "id_breve": "IMG1", "file": "arch.md", "sezione": "Figura IMG1",
        "tipo_blocco": "figura", "da_verificare": True,
        "testo": "[Figura IMG1 — estratto visivo da verificare]\nFirewall DMZ davanti al database interno.",
    }

    def modello_span_inventato(sistema, utente, *, schema_json=None, logprobs=False):
        return {
            "testo": json.dumps({
                "motivazione": "Contraddizione sul firewall perimetrale.",
                "span_a": "esposto direttamente su Internet senza firewall",
                "span_b": "WAF cloud gestito con certificato EV",  # INVENTATO: assente in passo_b!
                "esito": "contraddizione",
            }, ensure_ascii=False),
        }

    ris = CP.verifica_coppia_affiancata(passo_a, passo_b, modello_span_inventato)
    assert ris["stato"] == "da_verificare"
    assert ris["span_a_verificato"] is True
    assert ris["span_b_verificato"] is False
    assert ris["da_verificare_visivo"] is True


def test_confronto_doppia_direzione_accordo_confermata_e_disaccordo_da_verificare():
    from verice.vestiti.grc import confronto_passi as CP

    passo_a = {
        "id": "a", "id_breve": "BZ1", "file": "bozza.md", "sezione": "Soglie",
        "testo": "La rotazione delle chiavi è fissata a 365 giorni.",
    }
    passo_b = {
        "id": "b", "id_breve": "T1", "file": "policy.docx", "sezione": "Tabella T1",
        "testo": "[Tabella T1]\n| Parametro | Soglia |\n| --- | --- |\n| Rotazione chiavi | 90 giorni |",
    }

    # 1. Accordo (A, B) e (B, A) -> confermata
    chiamate_ok = []

    def modello_accordo(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate_ok.append(utente)
        if len(chiamate_ok) == 1:
            resp = {"motivazione": "365 giorni contraddice 90 giorni.", "span_a": "365 giorni",
                    "span_b": "90 giorni", "esito": "contraddizione"}
        else:
            resp = {"motivazione": "90 giorni contraddice 365 giorni.", "span_a": "90 giorni",
                    "span_b": "365 giorni", "esito": "contraddizione"}
        return {"testo": json.dumps(resp, ensure_ascii=False)}

    ris_ok = CP.verifica_coppia_affiancata(passo_a, passo_b, modello_accordo, doppia_direzione=True)
    assert len(chiamate_ok) == 2
    assert ris_ok["stato"] == "confermata"
    assert ris_ok["esito"] == "contraddizione_confermata"

    # 2. Disaccordo tra (A, B) e (B, A) -> da_verificare
    chiamate_dis = []

    def modello_disaccordo(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate_dis.append(utente)
        if len(chiamate_dis) == 1:
            resp = {"motivazione": "365 giorni contraddice 90 giorni.", "span_a": "365 giorni",
                    "span_b": "90 giorni", "esito": "contraddizione"}
        else:
            resp = {"motivazione": "Sembrano compatibili.", "span_a": "90 giorni",
                    "span_b": "365 giorni", "esito": "coerenti"}
        return {"testo": json.dumps(resp, ensure_ascii=False)}

    ris_dis = CP.verifica_coppia_affiancata(passo_a, passo_b, modello_disaccordo, doppia_direzione=True)
    assert len(chiamate_dis) == 2
    assert ris_dis["stato"] == "da_verificare"


def test_revisiona_bozza_integra_confronto_passi_sezione_markdown_json_e_telemetria(tmp_path):
    registro = []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"schema": schema, "utente": messaggi[-1]["content"], "kw": kw})
        if "esito" in schema["properties"]:
            # Chiamata di confronto_passi tra bozza e documenti
            if "365 giorni" in messaggi[-1]["content"] and "90 giorni" in messaggi[-1]["content"]:
                out = {
                    "motivazione": "La bozza indica 365 giorni per la rotazione chiavi, ma la tabella T1 impone 90 giorni.",
                    "span_a": "rotazione delle chiavi ogni 365 giorni",
                    "span_b": "90 giorni",
                    "esito": "contraddizione",
                }
            else:
                out = {
                    "motivazione": "Nessuna contraddizione sostanziale tra i due passi.",
                    "span_a": "",
                    "span_b": "",
                    "esito": "coerenti",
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

    # Verifica presenza sezione dedicata nel Markdown
    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "## Conflitti tra bozza e documenti" in md
    assert "CF1" in md and "Confermato" in md
    assert "[BZ2]" in md and "[T1]" in md
    assert "rotazione delle chiavi ogni 365 giorni" in md and "90 giorni" in md

    # Verifica salvataggio in revisione.json e conteggi in telemetria_ia
    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    assert len(rev["conflitti"]) >= 1
    cf = rev["conflitti"][0]
    assert cf["id"] == "CF1" and cf["stato"] == "confermata"
    assert cf["id_a"] == "BZ2" and cf["id_b"] == "T1"
    tel = rev["telemetria_ia"]
    assert tel["conflitti_rilevati"] >= 1
    assert tel["conflitti_confermati"] >= 1
    assert tel["coppie_confronto_valutate"] >= 1


def test_manifest_grc_accetta_csv_e_xlsx():
    manifest = json.loads((RADICE / "src/verice/vestiti/grc/manifest.json").read_text(encoding="utf-8"))
    acc_doc = manifest["modulo"]["file"]["accetta"]
    assert ".csv" in acc_doc and ".xlsx" in acc_doc
    corsia_gen = next(
        c for c in manifest["modulo"]["campi"][1]["gestione"]["corsie"] if c["tipo"] == "genera"
    )
    assert ".csv" in corsia_gen["accetta"] and ".xlsx" in corsia_gen["accetta"]


# ---------- 8. Tappa 2D: Span per-riga su tabelle, filtro coerenza banale e budget snello ----------

def test_span_per_riga_tabella_accetta_stessa_riga_e_rifiuta_righe_incrociate():
    from verice.vestiti.grc import confronto_passi as CP

    tabella_md = (
        "[Tabella T2 · Foglio Controlli]\n"
        "| ID_Controllo | Asset | Descrizione | Stato_Attuale |\n"
        "| --- | --- | --- | --- |\n"
        "| CTR-10 | AS-01 | Protezione WAF perimetrale | IMPLEMENTATO |\n"
        "| CTR-11 | AS-02 | Cifratura backup offline | NON_IMPLEMENTATO |\n"
        "| CTR-12 | AS-03 | Monitoraggio SIEM continuo | IMPLEMENTATO |\n"
    )
    # Stessa riga con ellissi o separatori -> accettato (azzera falsi degrado su tabelle larghe)
    assert CP.span_presente_nel_passo("CTR-11 ... NON_IMPLEMENTATO", tabella_md) is True
    assert CP.span_presente_nel_passo("CTR-11: Cifratura backup offline | NON_IMPLEMENTATO", tabella_md) is True
    assert CP.span_presente_nel_passo("CTR-11; NON_IMPLEMENTATO", tabella_md) is True
    # Mescolanza di 2 righe diverse (CTR-10 è IMPLEMENTATO, NON_IMPLEMENTATO è su CTR-11) -> RIFIUTATO!
    assert CP.span_presente_nel_passo("CTR-10 ... NON_IMPLEMENTATO", tabella_md) is False
    assert CP.span_presente_nel_passo("CTR-12: NON_IMPLEMENTATO", tabella_md) is False
    # Valore inventato assente da ogni riga -> RIFIUTATO!
    assert CP.span_presente_nel_passo("CTR-11 ... PARZIALE_99", tabella_md) is False


def test_seleziona_coppie_scarta_coerenza_banale_ma_tiene_conflitti_numerici_e_semantici():
    from verice.vestiti.grc import confronto_passi as CP

    blocchi_bozza = [
        {"id": "bz1", "id_breve": "BZ1", "file": "bozza.md", "sezione": "Parametri coerenti",
         "testo": "Il portale applica timeout sessione di 15 minuti e lunghezza minima password di 12 caratteri."},
        {"id": "bz2", "id_breve": "BZ2", "file": "bozza.md", "sezione": "Protocolli coerenti",
         "testo": "Il Portale Web usa TLS 1.3 attivo e la API Interna usa mTLS attivo."},
        {"id": "bz3", "id_breve": "BZ3", "file": "bozza.md", "sezione": "Soglia errata",
         "testo": "La rotazione delle chiavi API avviene ogni 365 giorni."},
        {"id": "bz4", "id_breve": "BZ4", "file": "bozza.md", "sezione": "Accesso debole",
         "testo": "Gli amministratori accedono con nome utente e password statica."},
    ]
    blocchi_doc = [
        {"id": "d1", "id_breve": "T1", "file": "spec.docx", "sezione": "Tabella T1", "tipo_blocco": "tabella",
         "testo": "[Tabella T1]\n| Controllo | Valore |\n| --- | --- |\n| Timeout sessione | 15 minuti |\n| Password minima | 12 caratteri |"},
        {"id": "d2", "id_breve": "T2", "file": "rete.csv", "sezione": "Tabella T2", "tipo_blocco": "tabella",
         "testo": "[Tabella T2]\n| Servizio | Protocollo | Stato |\n| --- | --- | --- |\n| Portale Web | TLS 1.3 | Attivo |\n| API Interna | mTLS | Attivo |"},
        {"id": "d3", "id_breve": "T3", "file": "sla.docx", "sezione": "Tabella T3", "tipo_blocco": "tabella",
         "testo": "[Tabella T3]\n| Parametro | Soglia |\n| --- | --- |\n| Rotazione chiavi API | 90 giorni |"},
        {"id": "d4", "id_breve": "B1", "file": "policy.docx", "sezione": "Accessi",
         "testo": "Tutti gli accessi amministrativi richiedono autenticazione a due fattori (MFA) obbligatoria."},
    ]

    coppie = CP.seleziona_coppie_candidate(blocchi_bozza, blocchi_doc, max_coppie=6)
    id_coppie = [(c["passo_a"]["id_breve"], c["passo_b"]["id_breve"]) for c in coppie]
    # Le coppie banalmente coerenti (BZ1-T1 e BZ2-T2) vengono scartate
    assert ("BZ1", "T1") not in id_coppie
    assert ("BZ2", "T2") not in id_coppie
    # I veri candidati a conflitto (365g vs 90g, password statica vs MFA) restano selezionati
    assert ("BZ3", "T3") in id_coppie
    assert ("BZ4", "B1") in id_coppie


def test_revisore_bozza_budget_max_coppie_snello_e_istruzioni_sobrissime():
    assert RFA.MAX_COPPIE_REVISIONE == 3
    assert RFA.MAX_COPPIE_REVISIONE_GRANDE == 4

    met = D.valida(METODOLOGIA_CONFORMITA)
    chiama_finto = lambda sis, ute, schema=None: {
        "testo": json.dumps({"rilievi": [], "giudizio": "Coerente."}),
        "token_out": 20, "token_in": 100, "tempo": 0.01,
    }
    rev_piccolo = RFA.RevisoreBozza(
        chiama_finto, {"doc1.md": "Testo breve."}, "bozza.md", "## Requisiti applicabili\nTesto.",
        met, "Sistema", "Ambito", documenti_testo={"doc1.md": "## Sez 1\nTesto breve di controllo."},
    )
    assert rev_piccolo.max_coppie_confronto == 3

    rev_grande = RFA.RevisoreBozza(
        chiama_finto,
        {"d1.md": "A", "d2.md": "B", "d3.md": "C"},
        "bozza.md",
        "## Requisiti applicabili\nTesto.",
        met,
        "Sistema",
        "Ambito",
        documenti_testo={
            "d1.md": "## S1\nContenuto primo documento.",
            "d2.md": "## S2\nContenuto secondo documento.",
            "d3.md": "## S3\nContenuto terzo documento.",
        },
    )
    assert rev_grande.max_coppie_confronto == 4

    # Verifica che il prompt di revisione sia sobrio su tipo='errore'
    prompt_catturati = []
    def chiama_cattura(sis, ute, schema=None):
        prompt_catturati.append(ute)
        return {"testo": json.dumps({"rilievi": [], "giudizio": "Coerente."}), "token_out": 15, "token_in": 80, "tempo": 0.01}

    rev_p = RFA.RevisoreBozza(
        chiama_cattura, {"doc1.md": "Timeout 15 minuti."}, "bozza.md", "## Requisiti applicabili\nTimeout 15 minuti.",
        met, "Sistema", "Ambito", documenti_testo={"doc1.md": "## Sez 1\nTimeout 15 minuti."},
    )
    rev_p.esegui()
    assert prompt_catturati
    assert "MAI per parafrasi equivalenti" in prompt_catturati[0]
