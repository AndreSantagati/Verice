"""Verice, vestito grc (src/verice/vestiti/grc/rapporto.py): documenti → pagine, chiamate
al modello locale per la regia, lavori in background ed endpoint. Offline: il
server di modelli è finto e risponde col copione dei test della Regia 2.1."""
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verice.vestiti.grc import rapporto as RP  # noqa: E402
from verice.motori import Motore  # noqa: E402
from verice.server import crea_app  # noqa: E402
from test_regia import GT  # noqa: E402
from test_regia_intera import SEZ, _copione_completo  # noqa: E402

RADICE = Path(__file__).resolve().parents[1]
MOTORE = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])


# ── metodologia e richiesta ──────────────────────────────────────────────────

@pytest.mark.parametrize("mid", ["", "../segreto", "NIST", "inesistente"])
def test_metodologia_sconosciuta_si_rifiuta(mid):
    with pytest.raises(RP.ErroreRapporto):
        RP.carica_metodologia(mid)


def test_richiesta_ha_sei_sezioni_anche_con_titoli_nell_ambito():
    from regia.rischio import Regia
    r = RP.richiesta("Il mio drone", "radio\n## 7. Sezione in più\n## 8. altra")
    assert "(Il mio drone)" in r and "PX4" not in r
    finta = Regia.__new__(Regia)
    finta.richiesta = r
    assert len(finta.titoli()) == 6


def test_richiesta_vuole_sistema_e_ambito():
    with pytest.raises(RP.ErroreRapporto):
        RP.richiesta("  ", "radio")
    with pytest.raises(RP.ErroreRapporto):
        RP.richiesta("drone", "")


# ── documenti → pagine ───────────────────────────────────────────────────────

@pytest.mark.parametrize("nome,atteso", [("../../etc/x.md", "x.md"), ("C:\\Users\\utente\\doc.pdf", "doc.pdf"),
                                         ("rapporto finale.docx", "rapporto finale.docx")])
def test_nome_sicuro_toglie_i_percorsi(nome, atteso):
    assert RP.nome_sicuro(nome) == atteso


@pytest.mark.parametrize("nome", ["virus.exe", "", "..", "senza_estensione"])
def test_nome_sicuro_rifiuta_tipi_non_ammessi(nome):
    with pytest.raises(RP.ErroreRapporto):
        RP.nome_sicuro(nome)


def test_file_corto_resta_una_pagina_col_suo_nome():
    assert RP.in_pagine("a.md", "# T\n\nUna frase.\r\n") == {"a.md": "# T\n\nUna frase."}
    assert RP.in_pagine("vuoto.md", "  \n") == {}


def test_file_lungo_si_taglia_ai_titoli_sotto_il_tetto():
    sezioni = [f"## Sezione {i}\n\n" + ("Questa è una frase della sezione. " * 40) + "\n\n" for i in range(12)]
    testo = "".join(sezioni)
    pagine = RP.in_pagine("manuale.md", testo, massimo=3000)
    assert len(pagine) > 1 and all(len(p) <= 3000 for p in pagine.values())
    assert list(pagine)[0] == f"manuale.md (parte 1 di {len(pagine)})"
    assert all(p.startswith("## Sezione") for p in pagine.values())       # i tagli cadono sui titoli
    assert "".join(pagine.values()).count("## Sezione") == 12


def test_titolo_dentro_un_blocco_di_codice_non_taglia():
    testo = "## A\n\ntesto\n\n```\n# commento\n```\n\n## B\n\naltro\n"
    assert RP._sezioni(testo) == ["## A\n\ntesto\n\n```\n# commento\n```\n\n", "## B\n\naltro\n"]


def test_sezione_enorme_si_spezza_comunque():
    pagine = RP.in_pagine("x.txt", "a" * 10_000, massimo=3000)
    assert len(pagine) == 4 and all(len(p) <= 3000 for p in pagine.values())


def test_righe_di_un_pdf_si_uniscono_nel_paragrafo():
    assert RP._unisci_righe("The failsafe is trig-\ngered when the\nlink is lost.\n\nNew para.") == \
        "The failsafe is triggered when the link is lost.\n\nNew para."


@pytest.mark.parametrize("fase,attesa", [("ambito", "ambito ed esclusioni"),
                                          ("riga:Jamming della radio", "valutazione di Jamming della radio"),
                                          ("da_fornire", "informazioni da fornire"), ("altro", "altro")])
def test_fasi_leggibili(fase, attesa):
    assert RP.fase_leggibile(fase) == attesa


def test_testo_in_cp1252_si_legge():
    assert RP._testo_semplice("perché".encode("cp1252")) == "perché"


# ── chiamate al modello ──────────────────────────────────────────────────────

def _stream_da(risposte, registro=None, fine_extra=None):
    """Un server di modelli finto con la firma di motori.chat_stream."""
    risposte = list(risposte)

    def stream(motore, modello, messaggi, **kw):
        if registro is not None:
            registro.append(kw)
        r = risposte.pop(0)
        testo = r if isinstance(r, str) else json.dumps(r)
        yield {"tipo": "testo", "testo": testo[: len(testo) // 2]}
        yield {"tipo": "testo", "testo": testo[len(testo) // 2:]}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": 0, "token_generati": 10, "avvisi": []} | (fine_extra or {})
    return stream


def test_chiamante_passa_schema_e_finestra_fissa():
    registro = []
    chiama = RP.chiamante(MOTORE, "m", threading.Event(), stream=_stream_da([{"a": 1}], registro))
    r = chiama("sis", "utente", schema={"type": "object"})
    assert json.loads(r["testo"]) == {"a": 1} and r["fine"] == "stop" and r["schema_imposto"]
    assert registro[0]["schema"] == {"type": "object"} and registro[0]["finestra"] == RP.FINESTRA


def test_chiamante_rende_rumoroso_lo_sforamento_della_finestra():
    chiama = RP.chiamante(MOTORE, "m", threading.Event(), finestra=1000,
                          stream=_stream_da(["{}"], fine_extra={"token_letti": 995, "token_generati": 5}))
    with pytest.raises(RuntimeError, match="num_ctx"):
        chiama("s", "u")


def test_chiamante_prompt_troncato_e_un_guasto():
    chiama = RP.chiamante(MOTORE, "m", threading.Event(),
                          stream=_stream_da(["{}"], fine_extra={"token_letti": 3}))
    with pytest.raises(RuntimeError, match="troncato"):
        chiama("s", "u" * 5000)


def test_chiamante_soglia_del_troncamento_resta_a_10_caratteri_per_token():
    """Nel modo rapporto il troncamento è un errore bloccante: si tiene 10,0 car/token, non il 5,5
    degli avvisi di motori.py. Tabelle e separatori (fino a 8,2 car/token misurati con gemma4) non
    devono far fallire un rapporto; sotto 1 token ogni 10 caratteri il prompt è troncato davvero."""
    assert RP.MAX_CARATTERI_PER_TOKEN_GRC == 10.0
    utente = "|---|---|---|\n" * 1000                    # 14 000 caratteri + «s»
    for letti in (1500, 2546):                          # 8,2 e 5,5 car/token: letti tutti
        chiama = RP.chiamante(MOTORE, "m", threading.Event(),
                              stream=_stream_da(["{}"], fine_extra={"token_letti": letti}))
        assert chiama("s", utente)["token_in"] == letti
    chiama = RP.chiamante(MOTORE, "m", threading.Event(), stream=_stream_da(["{}"], fine_extra={"token_letti": 1399}))
    with pytest.raises(RuntimeError, match="troncato.*minimo possibile è 1400"):
        chiama("s", utente)


def test_chiamante_flusso_interrotto_e_un_guasto():
    chiama = RP.chiamante(MOTORE, "m", threading.Event(), stream=_stream_da(["{}"], fine_extra={"motivo": "interrotta"}))
    with pytest.raises(RuntimeError):
        chiama("s", "u")


def test_chiamante_errore_http_diventa_runtimeerror():
    import httpx

    def stream(*a, **k):
        raise httpx.ConnectError("rifiutata")
        yield  # pragma: no cover
    with pytest.raises(RuntimeError, match="server del modello"):
        RP.chiamante(MOTORE, "m", threading.Event(), stream=stream)("s", "u")


def test_annullato_attraversa_i_passi_prudenti():
    annulla = threading.Event()
    annulla.set()
    chiama = RP.chiamante(MOTORE, "m", annulla, stream=_stream_da(["{}"]))
    with pytest.raises(RP.Annullato):
        chiama("s", "u")
    assert not issubclass(RP.Annullato, Exception)


# ── lavori ed endpoint ───────────────────────────────────────────────────────

def _app(tmp_path, stream):
    finto = [MOTORE]
    return TestClient(crea_app(tmp_path, scopri_motori=lambda: finto, docker=False,
                               opzioni_vestiti={"grc": {"stream": stream}}),
                      base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _aspetta(c, lid, secondi=20):
    fine = time.monotonic() + secondi
    while time.monotonic() < fine:
        s = c.get(f"/api/vestiti/grc/lavori/{lid}").json()
        if s["stato"] in ("completato", "fallito", "annullato"):
            return s
        time.sleep(0.05)
    raise AssertionError(f"rapporto ancora {s['stato']}")


def _nuovo(c, sistema="Drone di prova", **extra):
    # «rapporto» è il modo di prima dei vestiti: l'alias del manifest lo porta a «grc».
    conv = c.post("/api/conversazioni", json={"modo": "rapporto"}).json()["id"]
    corpo = {"conversazione": conv, "campi": {"sistema": sistema}, "testo": "collegamenti radio",
             "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "gemma4:12b"} | extra
    r = c.post("/api/vestiti/grc/lavori", json=corpo)
    return conv, r


def test_rapporto_completo_dai_documenti_alla_conversazione(tmp_path):
    copione = _copione_completo([{"testo": SEZ}] * 4)
    c = _app(tmp_path, _stream_da(copione))
    conv, r = _nuovo(c)
    assert r.status_code == 200, r.text
    lid = r.json()["id"]
    for nome, testo in GT.items():
        assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode()).status_code == 200
    assert c.post(f"/api/vestiti/grc/lavori/{lid}/avvia").json()["stato"] in ("conversione", "in_corso", "completato")
    s = _aspetta(c, lid)
    assert s["stato"] == "completato", s
    assert s["esito"] == "verificato" and s["chiamate"] == 14 and s["pagine"] == 2
    messaggi = c.get(f"/api/conversazioni/{conv}").json()["messaggi"]
    assert [m["ruolo"] for m in messaggi] == ["utente", "assistente"]
    risposta = messaggi[1]
    assert risposta["modo"] == "rapporto" and risposta["dettagli"]["rapporto"] == lid
    assert "**Rapporto completo**" in risposta["testo"] and risposta["testo"].count("| TE-0") == 2
    # Le citazioni sono frasi letterali dei documenti caricati.
    assert '[fonte: a.md "The data link loss failsafe is triggered if the telemetry link is lost."]' in risposta["testo"]
    scarica = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica")
    assert scarica.status_code == 200 and scarica.text == risposta["testo"]
    assert "attachment" in scarica.headers["content-disposition"]
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert diario["stato"] == "completato" and len(diario["tracce"]) == 14


def test_verice_alza_solo_il_tetto_di_tempo_della_regia(tmp_path):
    """Su CPU (T1) il tetto di 5400 s della regia tagliava le sezioni (misura del 5/12/2026)."""
    from regia.intera import BUDGET, RegiaIntera
    visti = []

    class Spia(RegiaIntera):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            visti.append(self.budget)
    c = TestClient(crea_app(tmp_path, scopri_motori=lambda: [MOTORE], docker=False,
                            opzioni_vestiti={"grc": {"stream": _stream_da(_copione_completo([{"testo": SEZ}] * 4)),
                                                     "regia": Spia}}),
                   base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    conv, r = _nuovo(c)
    lid = r.json()["id"]
    for nome, testo in GT.items():
        c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    assert _aspetta(c, lid)["stato"] == "completato"
    assert visti == [{**BUDGET, "secondi": RP.SECONDI_REGIA}] and RP.SECONDI_REGIA > BUDGET["secondi"]


def test_backend_che_muore_subito_fallisce_dichiarato(tmp_path):
    def stream(*a, **k):
        raise OSError("connessione rifiutata")
        yield  # pragma: no cover
    c = _app(tmp_path, stream)
    conv, r = _nuovo(c)
    lid = r.json()["id"]
    c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "a.md"}, content=GT["a.md"].encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    s = _aspetta(c, lid)
    assert s["stato"] == "fallito" and "ErroreRegia" in s["errore"]
    m = c.get(f"/api/conversazioni/{conv}").json()["messaggi"][-1]
    assert m["ruolo"] == "assistente" and m["errore"] and c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").status_code == 409


def test_annullare_ferma_la_regia(tmp_path):
    entrato, via = threading.Event(), threading.Event()

    def stream(*a, **k):
        entrato.set()
        via.wait(5)
        yield {"tipo": "testo", "testo": "{"}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": 0, "token_generati": 1}
    c = _app(tmp_path, stream)
    conv, r = _nuovo(c)
    lid = r.json()["id"]
    c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "a.md"}, content=GT["a.md"].encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    assert entrato.wait(5)
    c.post(f"/api/vestiti/grc/lavori/{lid}/annulla")
    via.set()
    s = _aspetta(c, lid)
    assert s["stato"] == "annullato"
    assert "annullato" in c.get(f"/api/conversazioni/{conv}").json()["messaggi"][-1]["testo"]


def test_un_rapporto_alla_volta_e_niente_documenti_dopo_l_avvio(tmp_path):
    via = threading.Event()

    def stream(*a, **k):
        via.wait(5)
        raise OSError("fine prova")
        yield  # pragma: no cover
    c = _app(tmp_path, stream)
    _, r1 = _nuovo(c)
    _, r2 = _nuovo(c)
    a, b = r1.json()["id"], r2.json()["id"]
    for lid in (a, b):
        c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "a.md"}, content=GT["a.md"].encode())
    assert c.post(f"/api/vestiti/grc/lavori/{a}/avvia").status_code == 200
    assert c.post(f"/api/vestiti/grc/lavori/{b}/avvia").status_code == 409
    assert c.put(f"/api/vestiti/grc/lavori/{a}/file", params={"nome": "b.md"}, content=b"x").status_code == 400
    via.set()
    _aspetta(c, a)


def test_endpoint_rifiutano_input_non_validi(tmp_path):
    c = _app(tmp_path, _stream_da([]))
    _, r = _nuovo(c, motore_url="http://192.168.1.5:11434")
    assert r.status_code == 400
    _, r = _nuovo(c, sistema="")
    assert r.status_code == 400
    r = c.post("/api/vestiti/grc/lavori", json={"conversazione": "0" * 32, "campi": {"sistema": "x"}, "testo": "y",
                                                "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434",
                                                "modello": "m"})
    assert r.status_code == 404
    assert c.post("/api/vestiti/inesistente/lavori", json={"conversazione": "0" * 32}).status_code == 404
    _, r = _nuovo(c)
    lid = r.json()["id"]
    assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "x.exe"}, content=b"MZ").status_code == 400
    assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "x.md"}, content=b"").status_code == 400
    assert c.post(f"/api/vestiti/grc/lavori/{lid}/avvia").status_code == 409          # nessun documento
    assert c.get("/api/vestiti/grc/lavori/../../etc/scarica").status_code == 404
    assert c.get("/api/vestiti/grc/lavori/" + "z" * 32 + "/scarica").status_code == 404
    for modo in ("rapporto", "grc"):          # un vestito «lavoro» non passa dalla chat
        assert c.post("/api/chat", json={"conversazione": "0" * 32, "testo": "x", "modo": modo, "motore_tipo": "ollama",
                                         "motore_url": "http://127.0.0.1:11434", "modello": "m"}).status_code == 400


def test_opzioni_del_vestito_elencano_le_metodologie(tmp_path):
    c = _app(tmp_path, _stream_da([]))
    # 13/12: le quattro integrate, NIST per prima e con il nome di prima (l'id di prima resta un alias).
    scelte = c.get("/api/vestiti/grc/opzioni").json()["scelte"]["metodologia"]
    assert [(s["id"], s["gruppo"]) for s in scelte] == [("nist_800_30", "Integrate"), ("iso_27005", "Integrate"),
                                                         ("owasp_risk", "Integrate"), ("do326a_356a_355a", "Integrate")]
    assert scelte[0]["nome"] == "NIST SP 800-30 Rev. 1 — rischi avversari (Table I-5)"
    assert "metodologie" not in c.get("/api/stato").json()          # niente GRC nello scheletro


def test_lavoro_espone_avanzamento_generico(tmp_path):
    c = _app(tmp_path, _stream_da([]))
    _, r = _nuovo(c)
    s = r.json()
    assert s["finito"] is False and s["testo_progresso"] == "Carico i documenti…" and s["progresso"] == 0


def test_documento_senza_frasi_citabili_fallisce_con_motivo(tmp_path):
    c = _app(tmp_path, _stream_da([]))
    conv, r = _nuovo(c)
    lid = r.json()["id"]
    c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "t.md"}, content=b"| a | b |\n|---|---|\n| 1 | 2 |\n")
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    s = _aspetta(c, lid)
    assert s["stato"] == "fallito" and "frasi citabili" in s["errore"]


# ── rilievi della revisione di Gemini (4/12), verificati prima di correggere ──────

def test_nome_lungo_tiene_l_estensione_e_pdf_exe_si_rifiuta():
    assert RP.nome_sicuro("a" * 130 + ".pdf") == "a" * 120 + ".pdf"
    with pytest.raises(RP.ErroreRapporto):
        RP.nome_sicuro("a" * 116 + ".pdf.exe")


def test_pagina_fatta_di_soli_a_capo_non_esiste():
    pagine = RP.in_pagine("doc.pdf", "a" * 2998 + "\n\n\n\n" + "b" * 4000, massimo=3000)
    assert all(p.strip() for p in pagine.values())


def test_recinti_alla_commonmark():
    # «```codice```» su una riga non apre un blocco: il titolo dopo taglia ancora.
    assert len(RP._sezioni("## A\n\n```codice```\n\n## B\n\nx\n")) == 2
    # Dentro un blocco ~~~~ un ``` non lo chiude, e il commento # non è un titolo.
    assert len(RP._sezioni("## A\n\n~~~~\n```\n# commento\n~~~~\n\n## B\n")) == 2


def test_paragrafo_enorme_si_taglia_a_fine_frase():
    frase = "Il failsafe scatta quando il collegamento si perde. "
    pezzi = RP._spezza(frase * 100, 1000)
    assert all(p.rstrip().endswith(".") for p in pezzi[:-1])


def test_due_file_con_lo_stesso_nome_sicuro_non_si_sovrascrivono(tmp_path):
    c = _app(tmp_path, _stream_da([]))
    _, r = _nuovo(c)
    lid = r.json()["id"]
    c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "arch (v1).md"}, content=b"uno")
    s = c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "arch [v1].md"}, content=b"due").json()
    assert [f["nome"] for f in s["file"]] == ["arch _v1_.md", "arch _v1__2.md"]


def test_conversione_annullabile_ferma_il_processo():
    annulla = threading.Event()
    threading.Timer(0.3, annulla.set).start()
    inizio = time.monotonic()
    with pytest.raises(RP.Annullato):
        RP._esegui_annullabile([sys.executable, "-c", "import time; time.sleep(30)"], None, annulla, 60, "prova")
    assert time.monotonic() - inizio < 5


def test_conversione_oltre_il_timeout_e_un_errore():
    with pytest.raises(RP.ErroreRapporto, match="oltre"):
        RP._esegui_annullabile([sys.executable, "-c", "import time; time.sleep(30)"], None, None, 0.5, "prova")


def test_errore_di_connessione_dopo_l_annullamento_e_un_annullamento():
    annulla = threading.Event()

    def stream(*a, **k):
        annulla.set()               # come se annulla() avesse chiuso il client
        raise RuntimeError("socket chiuso")
        yield  # pragma: no cover
    chiusure = []
    with pytest.raises(RP.Annullato):
        RP.chiamante(MOTORE, "m", annulla, stream=stream, registra=chiusure.append)("s", "u")
    assert callable(chiusure[0]) and chiusure[-1] is None


def test_annulla_chiude_la_chiamata_in_corso(tmp_path):
    chiuso = []
    rp = RP.Rapporti(tmp_path, None)
    l = RP.Lavoro(tmp_path, "s", "a", MOTORE, "m", "c", "nist-sp800-30r1")
    rp.lavori[l.id] = l
    l.stato, l.chiudi = "in_corso", lambda: chiuso.append(True)
    assert rp.annulla(l.id)["stato"] == "in_corso" and chiuso == [True] and l.annulla.is_set()


def test_rapporto_non_scritto_su_disco_non_e_completato(tmp_path, monkeypatch):
    vero = RP._scrivi_atomico

    def guasto(percorso, testo):
        if percorso.name == "rapporto.md":
            raise OSError("disco pieno")
        vero(percorso, testo)
    monkeypatch.setattr(RP, "_scrivi_atomico", guasto)
    c = _app(tmp_path, _stream_da(_copione_completo([{"testo": SEZ}] * 4)))
    conv, r = _nuovo(c)
    lid = r.json()["id"]
    for nome, testo in GT.items():
        c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    s = _aspetta(c, lid)
    assert s["stato"] == "fallito" and "disco pieno" in s["errore"]
    assert c.get(f"/api/conversazioni/{conv}").json()["messaggi"][-1]["errore"]


def test_stato_finale_solo_dopo_il_salvataggio(tmp_path, monkeypatch):
    visti = []
    vero = RP.Rapporti._salva

    def salva(self, l, stato, testo, info):
        visti.append(l.stato)         # durante il salvataggio lo stato non è ancora finale
        return vero(self, l, stato, testo, info)
    monkeypatch.setattr(RP.Rapporti, "_salva", salva)
    c = _app(tmp_path, _stream_da(_copione_completo([{"testo": SEZ}] * 4)))
    _, r = _nuovo(c)
    lid = r.json()["id"]
    for nome, testo in GT.items():
        c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode())
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    assert _aspetta(c, lid)["stato"] == "completato" and visti == ["in_corso"]


def test_upload_oltre_il_tetto_si_ferma(tmp_path, monkeypatch):
    monkeypatch.setattr(RP, "MAX_BYTE_FILE", 10)
    c = _app(tmp_path, _stream_da([]))
    _, r = _nuovo(c)
    lid = r.json()["id"]

    def corpo():
        yield b"x" * 8
        yield b"x" * 8
    assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "a.md"}, content=corpo()).status_code == 413


def test_annullare_sblocca_un_server_che_non_risponde():
    """Il caso della lettura del prompt: connessione aperta, nessun byte per minuti.
    Il 4/12 client.close() da un altro thread non sbloccava la lettura (misurato);
    shutdown() sul socket sì."""
    import socket as S
    server = S.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    porta = server.getsockname()[1]
    accettate = []
    threading.Thread(target=lambda: accettate.append(server.accept()), daemon=True).start()
    annulla, chiudi = threading.Event(), {}
    chiama = RP.chiamante(Motore("ollama", "finto", f"http://127.0.0.1:{porta}"), "m", annulla, timeout=60,
                          registra=lambda f: chiudi.__setitem__("f", f))

    def dopo():
        time.sleep(0.5)
        annulla.set()
        chiudi["f"]()
    threading.Thread(target=dopo, daemon=True).start()
    inizio = time.monotonic()
    with pytest.raises(RP.Annullato):
        chiama("s", "u")
    assert time.monotonic() - inizio < 5
    server.close()
