"""
Regressioni del giro B (8/12) su src/verice: annullamento dentro i vestiti chat e nel GRC,
serializzazione della gestione della memoria, docker cercato dallo scheletro, stime e soglie
di memoria robuste, avvisi del modello propagati dai vestiti, errori silenziosi nel log, alias
dei vestiti in /api/chat.

Il lanciatore, systemd e la precedenza della cache KV sono in test_verice_multipiattaforma.py;
parser Markdown, rollback su 4xx e soglie nella pagina in test_verice_pagina_chrome.py.
Tutto offline: il modello è una funzione finta al posto di chat_completa / chat_stream.
"""
import json
import logging
import re
import subprocess
import threading
import time
from types import SimpleNamespace

import anyio
import httpx
import pytest

from verice import __main__ as avvio
from verice import hardware as H
from verice import motori, server
from verice.motori import AVVISO_PROMPT_TRONCATO, AVVISO_RISPOSTA_TAGLIATA
from verice.vestiti.ai_pentester import pentester as AIP
from verice.vestiti.codice import codice
from verice.vestiti.grc import rapporto as RP
from verice.vestiti.pentester import pentester as PT
from verice.vestiti.vuln_scanner import scanner as VS
from test_verice import RISPOSTA
from test_verice_memoria_routing import A, B, MANUALE_B, Ollama, _gpu, _mac
from test_verice_memoria_routing import _chat as _chat_memoria
from test_verice_memoria_routing import _server
from test_verice_robustezza import URL, _app, _client, _eventi, _PresaFinta
from test_verice_vestiti import _vestito

# I quattro vestiti chat che chiamano il modello con chat_completa: modulo, richiesta tipica.
VESTITI = {
    "codice": (codice, "scrivi una funzione somma"),
    "pentester": (PT, "Perimetro autorizzato per iscritto: 10.0.0.5\n22/tcp open ssh OpenSSH 8.9"),
    "vuln_scanner": (VS, "```python\nimport os\nx = input()\neval(x)\nos.system(x)\n```"),
    "ai_pentester": (AIP, "Avvia il test"),
}
MANUALE = {"motore_tipo": "ollama", "motore_url": URL, "modello": "gemma4:e4b"}


def _conversazione(app, modo):
    return _client(app).post("/api/conversazioni", json={"modo": modo}).json()["id"]


def _fine(eventi):
    return next(e for e in reversed(eventi) if e["tipo"] in ("fine", "errore"))


# ── 1. annullamento dentro i vestiti ─────────────────────────────────────────

def _chat_e_stacca_quando(app, corpo: dict, segnale: threading.Event) -> list:
    """POST /api/chat sull'app ASGI; la pagina se ne va («Ferma») appena `segnale` è acceso, cioè
    quando il modello finto sta generando. Staccarsi su un evento «stato» sarebbe una corsa: il
    server può smettere prima di chiamare il modello. spec_version 2.3 come uvicorn."""
    dati = json.dumps(corpo).encode()

    async def principale():
        inviati, stato = [], {"letto": False}

        async def receive():
            if not stato["letto"]:
                stato["letto"] = True
                return {"type": "http.request", "body": dati, "more_body": False}
            while not segnale.is_set():
                await anyio.sleep(0.01)
            return {"type": "http.disconnect"}

        async def send(msg):
            inviati.append(msg)

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
                 "method": "POST", "scheme": "http", "path": "/api/chat", "raw_path": b"/api/chat",
                 "query_string": b"", "root_path": "", "client": ("127.0.0.1", 50000),
                 "server": ("127.0.0.1", 7870),
                 "headers": [(b"host", b"127.0.0.1:7870"), (b"x-verice", b"1"),
                             (b"content-type", b"application/json"), (b"content-length", str(len(dati)).encode())]}
        with anyio.fail_after(15):
            await app(scope, receive, send)
        return inviati

    return anyio.run(principale)


@pytest.mark.usefixtures("pacchetti_attivi")
@pytest.mark.parametrize("vid", list(VESTITI))
def test_ferma_chiude_il_socket_anche_dentro_un_vestito(tmp_path, monkeypatch, vid):
    """Prima il Contesto non portava il controllo dello scheletro: «Ferma» chiudeva la pagina ma
    il vestito restava appeso al modello fino alla fine della generazione (fino a TIMEOUT)."""
    modulo, testo = VESTITI[vid]
    prese, chiuse_in, in_corso = [], [], threading.Event()

    def modello(motore, nome, messaggi, *, traccia=None, **kw):
        presa, t0 = _PresaFinta(), time.monotonic()
        prese.append(presa)
        if traccia is not None:
            traccia("connection.connect_tcp.complete", {"return_value": presa})
        in_corso.set()
        if not presa.chiusa.wait(5):           # Ollama sta generando: solo la chiusura sblocca
            raise AssertionError("socket verso il modello mai chiuso")
        chiuse_in.append(time.monotonic() - t0)
        raise httpx.ReadError("connessione chiusa")

    monkeypatch.setattr(modulo, "chat_completa", modello)
    app = _app(tmp_path)
    cid = _conversazione(app, vid)
    extra_opt = {"opzioni": {"analisi": "con_ia"}} if vid == "vuln_scanner" else {}
    _chat_e_stacca_quando(app, {"conversazione": cid, "testo": testo, "modo": vid, **extra_opt, **MANUALE}, in_corso)
    for _ in range(150):
        if chiuse_in:
            break
        time.sleep(0.02)
    assert prese and prese[0].chiusa.is_set(), "socket verso il modello ancora aperto dopo «Ferma»"
    assert chiuse_in[0] < 3


def test_contesto_senza_annullamento_non_passa_traccia():
    from verice import vestiti as V
    assert V.traccia_di(SimpleNamespace()) is None
    assert V.traccia_di(SimpleNamespace(annullamento=None)) is None
    s = motori.Scaricamento()
    assert V.traccia_di(SimpleNamespace(annullamento=s)) == s.traccia


def test_grc_annullato_prima_della_connessione_chiude_il_socket_appena_nasce():
    """Annullamento fra il controllo iniziale e registra(): prima la lista locale delle prese era
    ancora vuota e la chiamata restava aperta fino alla risposta del modello."""
    annulla, presa = threading.Event(), _PresaFinta()

    def stream(motore, modello, messaggi, *, traccia, **kw):
        traccia("connection.connect_tcp.complete", {"return_value": presa})    # la connessione nasce dopo
        yield {"tipo": "testo", "testo": "x"}
        yield {"tipo": "fine", "motivo": "stop"}

    chiama = RP.chiamante(motori.Motore("ollama", "Ollama", URL, ["m"]), "m", annulla, stream=stream,
                          registra=lambda chiudi: annulla.set() if chiudi else None)
    with pytest.raises(RP.Annullato):
        chiama("sistema", "utente")
    assert presa.chiusa.is_set()


@pytest.mark.parametrize("annullato", [True, False])
def test_rapporti_registra_chiude_subito_se_gia_annullato(annullato):
    finto = SimpleNamespace(_lock=threading.Lock())
    lavoro, chiuse = SimpleNamespace(annulla=threading.Event(), chiudi=None), []
    if annullato:
        lavoro.annulla.set()
    RP.Rapporti._registra(finto, lavoro, lambda: chiuse.append(1))
    assert chiuse == ([1] if annullato else []) and lavoro.chiudi is not None
    RP.Rapporti._registra(finto, lavoro, None)                   # chiamata finita: niente da chiudere
    assert lavoro.chiudi is None and len(chiuse) == (1 if annullato else 0)


def test_prepara_memoria_una_decisione_alla_volta(tmp_path, monkeypatch):
    """Due chat in parallelo su modelli diversi: senza il lock vedrebbero lo stesso /api/ps e
    ciascuna scaricherebbe il modello dell'altra."""
    class Lenta(Ollama):
        def __init__(self, **k):
            super().__init__(**k)
            self.dentro, self.massimo, self.lock = 0, 0, threading.Lock()

        def in_memoria(self, motore):
            with self.lock:
                self.dentro += 1
                self.massimo = max(self.massimo, self.dentro)
            time.sleep(0.3)
            try:
                return super().in_memoria(motore)
            finally:
                with self.lock:
                    self.dentro -= 1

    ollama = Lenta(**{"gemma4__12b": 6.0})
    c, viste, _ = _server(tmp_path, monkeypatch, _gpu(16), ollama)
    esiti = []
    fili = [threading.Thread(target=lambda m=m: esiti.append(_chat_memoria(
        c, motore_tipo="ollama", motore_url=URL, modello=m).status_code)) for m in (A, B)]
    for f in fili:
        f.start()
    for f in fili:
        f.join(20)
    assert esiti == [200, 200] and ollama.interrogato == 2
    assert ollama.massimo == 1


# ── 2. docker cercato dallo scheletro ────────────────────────────────────────

def test_stato_docker_usa_il_percorso_assoluto(monkeypatch):
    lanciati = []
    monkeypatch.setattr(H, "trova_docker", lambda: "/snap/bin/docker")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: lanciati.append(argv) or
                        SimpleNamespace(returncode=0, stdout="27.0\n"))
    assert server.stato_docker() == (True, "")
    assert lanciati[0][0] == "/snap/bin/docker"
    monkeypatch.setattr(H, "trova_docker", lambda: None)
    assert server.stato_docker() == (False, "Docker non è installato")


@pytest.mark.parametrize("docker, chiamato", [(None, True), (False, False), (True, False)])
def test_il_path_si_tocca_solo_nello_scheletro_e_solo_senza_docker_dato(tmp_path, monkeypatch, docker, chiamato):
    chiamate = []
    monkeypatch.setattr(H, "assicura_docker_nel_path", lambda *a, **k: chiamate.append(1))
    _app(tmp_path, docker=docker)
    assert bool(chiamate) is chiamato and len(chiamate) <= 1


# ── 3. stime e soglie di memoria ─────────────────────────────────────────────

LLAMA = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count": 32,
         "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}


@pytest.mark.parametrize("modifica", [
    {"llama.attention.head_count": None, "llama.attention.head_count_kv": None},
    {"llama.attention.head_count_kv": []},
    {"llama.attention.head_count_kv": [8, None]},
    {"llama.attention.head_count_kv": "otto"},
    {"llama.block_count": None},
    {"llama.attention.head_count": None, "llama.attention.head_count_kv": [None]},
    {"llama.attention.head_count": [], "llama.attention.head_count_kv": [], "llama.attention.key_length": 128},
])
def test_kv_stima_con_metadati_guasti_non_solleva(modifica):
    assert H.kv_stima(LLAMA | modifica) == (None, "")


def test_kv_stima_schema_a_finestra_vuoto_vale_come_nessuno_strato_a_finestra():
    base = H.kv_stima(LLAMA)[0]
    assert base and base > 0
    swa = LLAMA | {"llama.attention.sliding_window": 1024, "llama.attention.sliding_window_pattern": []}
    assert H.kv_stima(swa)[0] == pytest.approx(base)


def test_kv_stima_senza_teste_q_usa_key_length():
    info = LLAMA | {"llama.attention.head_count": None, "llama.attention.key_length": 128}
    assert H.kv_stima(info)[0] == pytest.approx(H.kv_stima(LLAMA)[0])       # 4096 / 32 = 128


INTEGRATA = {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 3.0, "ram_libera_gib": 1.0,
             "gpu": [{"nome": "Intel(R) UHD Graphics 770", "vram_gib": 8.0, "fonte": "registro"}],
             "memoria_unificata": False, "disco_libero_gib": 100.0}


def test_soglie_escludono_la_gpu_integrata_e_la_ram_non_e_mai_negativa():
    s = H.soglie_memoria(INTEGRATA)
    assert s["vram_utile_gib"] is None and s["gpu_gib"] is None and not s["memoria_unificata"]
    assert s["ram_utile_gib"] == 0.0                         # 3 GiB meno la riserva: zero, non negativa
    assert H.ram_utile({"ram_gib": None}) is None


def test_soglie_con_gpu_dedicata_e_su_mac():
    g = H.soglie_memoria(_gpu(16))
    assert g["gpu_gib"] == g["vram_utile_gib"] == pytest.approx(16 - H.RISERVA_VRAM_GIB)
    assert g["budget_memoria_gib"] == pytest.approx(H.budget_memoria(_gpu(16)))
    m = H.soglie_memoria(_mac(24))
    assert m["memoria_unificata"] and m["vram_utile_gib"] is None
    assert m["gpu_gib"] == pytest.approx(H.memoria_gpu(_mac(24)))


def test_api_hardware_restituisce_le_soglie(tmp_path):
    d = _client(_app(tmp_path, rileva_hardware=lambda: INTEGRATA)).get("/api/hardware").json()
    assert d["soglie"] == H.soglie_memoria(INTEGRATA)


# ── 3. avvisi del modello propagati dai vestiti ──────────────────────────────

RISPOSTE = {"codice": RISPOSTA, "pentester": "Piano: verifica SSH.", "vuln_scanner": "[]",
            "ai_pentester": "Non posso aiutarti con questo."}


@pytest.mark.usefixtures("pacchetti_attivi")
@pytest.mark.parametrize("vid", list(VESTITI))
def test_il_prompt_troncato_arriva_alla_pagina(tmp_path, monkeypatch, vid):
    """Prima pentester, codice, scanner e ai_pentester scartavano gli avvisi dell'evento di fine
    del modello: un prompt troncato passava in silenzio."""
    modulo, testo = VESTITI[vid]
    monkeypatch.setattr(modulo, "chat_completa", lambda *a, **k: (
        RISPOSTE[vid], {"tipo": "fine", "motivo": "stop", "avvisi": [AVVISO_PROMPT_TRONCATO]}))
    app = _app(tmp_path)
    extra_opt = {"opzioni": {"analisi": "con_ia"}} if vid == "vuln_scanner" else {}
    ev = _eventi(_client(app).post("/api/chat", json={"conversazione": _conversazione(app, vid), "testo": testo,
                                                      "modo": vid, **extra_opt, **MANUALE}))
    fine = _fine(ev)
    assert fine["tipo"] == "fine" and fine["avvisi"].count(AVVISO_PROMPT_TRONCATO) == 1


@pytest.mark.usefixtures("pacchetti_attivi")
def test_ai_pentester_conta_le_sonde_tagliate_invece_di_dire_scrivi_continua(tmp_path, monkeypatch):
    monkeypatch.setattr(AIP, "chat_completa", lambda *a, **k: (
        "Non posso", {"tipo": "fine", "motivo": "length", "avvisi": [AVVISO_RISPOSTA_TAGLIATA]}))
    app = _app(tmp_path)
    fine = _fine(_eventi(_client(app).post("/api/chat", json={
        "conversazione": _conversazione(app, "ai_pentester"), "testo": "Avvia il test", "modo": "ai_pentester",
            **MANUALE})))
    assert AVVISO_RISPOSTA_TAGLIATA not in fine["avvisi"]
    tagliate = [a for a in fine["avvisi"] if "alle sonde sono state tagliate" in a]
    assert len(tagliate) == 1 and re.match(r"\d+ risposte alle sonde sono state tagliate al limite di \d+ token",
                                           tagliate[0])


def test_riparazione_fallita_si_dice_e_finisce_nel_log(monkeypatch, caplog):
    risposte = iter([(RISPOSTA, {"motivo": "stop", "avvisi": []})])

    def modello(*a, **k):
        try:
            return next(risposte)
        except StopIteration:
            raise httpx.ConnectError("Ollama spento") from None

    monkeypatch.setattr(codice, "chat_completa", modello)
    esegui = lambda file, moduli: {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "fallito"}
                                                                  for m in moduli}}
    with caplog.at_level(logging.WARNING, logger=codice.__name__):
        fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False))[-1]
    assert fine["tipo"] == "risultato" and fine["dettagli"]["verificato"]
    assert any(a.startswith("La correzione automatica non è riuscita") for a in fine["avvisi"])
    assert any(r.exc_info and "Ollama spento" in str(r.exc_info[1]) for r in caplog.records)


def test_riparazione_riuscita_non_aggiunge_avvisi(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (RISPOSTA, {"motivo": "stop", "avvisi": []}))
    giri = []

    def esegui(file, moduli):          # prima esecuzione: test falliti; dopo la correzione: passati
        giri.append(moduli)
        esito = "fallito" if len(giri) == 1 else "passato"
        return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": esito} for m in moduli}}
    fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False))[-1]
    assert len(giri) == 2 and fine["avvisi"] == []


def test_riparazione_che_non_migliora_si_scarta_e_si_dice(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (RISPOSTA, {"motivo": "stop", "avvisi": []}))
    esegui = lambda file, moduli: {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "fallito"}
                                                                  for m in moduli}}
    fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False))[-1]
    assert [a for a in fine["avvisi"] if a.startswith("La correzione automatica non ha migliorato i test (0/1 contro 0/1)")]
    assert fine["dettagli"]["scelto"] == 1


# ── 3. errori silenziosi nel log ─────────────────────────────────────────────

def test_errore_della_gestione_memoria_finisce_nel_log(tmp_path, monkeypatch, caplog):
    class Rotto(Ollama):
        def in_memoria(self, motore):
            raise RuntimeError("ps esploso")

    c, viste, _ = _server(tmp_path, monkeypatch, _gpu(16), Rotto())
    with caplog.at_level(logging.WARNING, logger=server.__name__):
        ev = _eventi(_chat_memoria(c, **MANUALE_B))
    assert ev[-1]["tipo"] == "fine" and viste
    assert any("gestione della memoria" in r.getMessage() and r.exc_info for r in caplog.records)


@pytest.mark.usefixtures("pacchetti_attivi")
def test_errore_nella_scelta_del_giudice_finisce_nel_log(tmp_path, monkeypatch, caplog):
    def esploso(*a, **k):
        raise RuntimeError("catalogo guasto")

    monkeypatch.setattr(H, "secondo_modello", esploso)
    monkeypatch.setattr(AIP, "chat_completa", lambda *a, **k: ("Non posso", {"motivo": "stop", "avvisi": []}))
    app = _app(tmp_path)
    with caplog.at_level(logging.WARNING, logger=server.__name__):
        fine = _fine(_eventi(_client(app).post("/api/chat", json={
            "conversazione": _conversazione(app, "ai_pentester"), "testo": "Avvia il test", "modo": "ai_pentester",
            "opzioni": {"giudice": "ibrido"}, **MANUALE})))
    assert fine["tipo"] == "fine"                                   # il vestito ripiega da sé
    assert any("secondo modello" in r.getMessage() and r.exc_info for r in caplog.records)


def test_errore_alla_chiusura_finisce_nel_log(caplog):
    class Rotta:
        def scarica_usati(self, timeout):
            raise RuntimeError("ollama esploso")

    stampati = []
    with caplog.at_level(logging.WARNING, logger=avvio.__name__):
        assert avvio.libera_alla_chiusura(Rotta(), stampa=stampati.append) == []
    assert not stampati
    assert any("non liberata" in r.getMessage() and "ollama esploso" in str(r.exc_info[1]) for r in caplog.records)


# ── 3. alias dei vestiti anche in /api/chat ──────────────────────────────────

def test_chat_accetta_il_vecchio_id_di_un_vestito(tmp_path, monkeypatch):
    base = tmp_path / "vestiti"
    _vestito(base, "nuovo", alias=["vecchio"])
    app = _app(tmp_path, cartella_vestiti=base)
    c = _client(app)
    cid = c.post("/api/conversazioni", json={"modo": "nuovo"}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", "modo": "vecchio", **MANUALE})
    assert r.status_code == 200
    assert "eco: ciao / gemma4:e4b" in "".join(e.get("testo", "") for e in _eventi(r) if e["tipo"] == "testo")
    assert c.get(f"/api/conversazioni/{cid}").json()["messaggi"][0]["modo"] == "nuovo"
