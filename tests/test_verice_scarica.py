"""Blocco 2 della spina dorsale: avvio senza preparazione e download guidato del modello
consigliato con Ollama (/api/pull). Offline: Ollama simulato, nessun download vero."""
import asyncio
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import hardware, motori
from verice import vestiti as V
from verice.locale import URLNonLocaleError
from verice.server import crea_app

GIB = 2 ** 30
OLLAMA_URL = "http://127.0.0.1:11434"


def _hw(ram=16.0, vram=None, unificata=False):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": unificata, "disco_libero_gib": 100.0}


def _ndjson(*righe):
    return "\n".join(json.dumps(r) for r in righe).encode() + b"\n"


def _ollama(modelli=()):
    return motori.Motore("ollama", "Ollama", OLLAMA_URL, list(modelli))


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── modello da scaricare per fascia ───────────────────────────────────────────

@pytest.mark.parametrize("hw,fascia,modello", [
    (_hw(12), "T0", "gemma4:e4b"),
    (_hw(16), "T1", "gemma4:e4b"),
    (_hw(16, 8), "T2", "gemma4:e4b"),                    # il 12b (7,2 GiB a 8k) non sta in 6,5 GiB utili
    (_hw(32, 12), "T2", "gemma4:12b"),                   # in 10,5 GiB utili sì
    (_hw(64, 16), "T3", "gemma4:26b-a4b-it-qat"),        # misto, ammesso per il MoE (decisione del 7/12)
    (_hw(24, unificata=True), "T3", "gemma4:26b-a4b-it-qat"),
])
def test_modello_da_scaricare_per_fascia(hw, fascia, modello):
    d = hardware.modello_da_scaricare(hw, [])
    assert (d["fascia"], d["modello"], d["da_scaricare"]) == (fascia, modello, True)
    assert d["byte"] == hardware.CATALOGO_DOWNLOAD[modello]["byte"] and d["motivo"]
    for gergo in ("GiB", "VRAM", "GGUF", "quantizz", "Q4"):
        assert gergo not in d["motivo"]


def test_t3_senza_memoria_per_il_26b_ripiega_sul_12b():
    # Il 26B a 8k ≈ 15,2 GiB: con 12,5 GiB di VRAM utile e 16 di RAM utile gira misto.
    d = hardware.modello_da_scaricare(_hw(20, 14), [])
    assert d["fascia"] == "T3" and d["modello"] == "gemma4:26b-a4b-it-qat" and d["dove"] == "mista"
    d = hardware.modello_da_scaricare(_hw(6, 14), [])           # T3, ma 2 GiB di RAM utile: il 26B non entra
    assert d["modello"] == "gemma4:12b" and d["dove"] == "gpu"


def test_t0_dichiara_che_potrebbe_non_entrare():
    # 5 GB (1 GiB utile): non entra niente; si ripiega sul più leggero del catalogo, e lo si dice.
    d = hardware.modello_da_scaricare(_hw(5), [])
    assert d["fascia"] == "T0" and d["modello"] == "qwen3.5:2b" and d["dove"] == "non_entra"
    assert "memoria sufficiente" in d["motivo"]
    d = hardware.modello_da_scaricare(_hw(8), [])                # 4 GiB utili: dal 15/12 c'è chi ci sta
    assert d["modello"] == "granite4.2:3b" and d["dove"] == "cpu"
    d = hardware.modello_da_scaricare(_hw(10), [])               # 6 GiB utili: e4b no, qwen3.5:4b sì
    assert d["modello"] == "qwen3.5:4b" and d["dove"] == "cpu"


def test_un_consigliato_gia_installato_basta():
    assert hardware.modello_da_scaricare(_hw(64, 16), ["gemma4:12b"])["da_scaricare"] is False
    d = hardware.modello_da_scaricare(_hw(16), ["gemma4:e4b-t1", "llama3:8b"])
    assert d["installato"] == "gemma4:e4b-t1" and d["da_scaricare"] is False
    assert hardware.modello_da_scaricare(_hw(16), ["gemma4:12b"])["da_scaricare"] is True     # non per T1


# ── nome del modello ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("nome", ["gemma4:e4b", "gemma4:26b-a4b-it-qat", "llama3.1:8b-instruct-q4_K_M",
                                  "utente/modello:tag", "qwen3.5",
                                  # GGUF di Hugging Face come li scarica Ollama (Blocco 2): maiuscole del repo ammesse
                                  "hf.co/x/y", "hf.co/unsloth/Qwen4-14B-GGUF:Q4_K_M", "hf.co/a/b:UD-Q4_K_XL"])
def test_nomi_validi(nome):
    assert motori.nome_modello_valido(nome)


@pytest.mark.parametrize("nome", ["", "a b", "gemma4:e4b;rm -rf", "../etc/passwd", "a..b", "hf.co/x/../y",
                                  "hf.co/a/b/c", "HF.co/a/b", "hf.co/-a/b", "huggingface.co/a/b", "x/y/z",
                                  "https://evil/x", "gemma4:e4b\n", "-x", ":tag", "Gemma4", None, 3, "x" * 200])
def test_nomi_malformati_rifiutati(nome):
    assert not motori.nome_modello_valido(nome)


# ── /api/pull di Ollama, simulato ─────────────────────────────────────────────

PULL_OK = [
    {"status": "pulling manifest"},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 1000, "completed": 0},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 1000, "completed": 500},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 1000, "completed": 1000},
    {"status": "pulling bbb", "digest": "sha256:bbb", "total": 100, "completed": 100},
    {"status": "verifying sha256 digest"},
    {"status": "writing manifest"},
    {"status": "success"},
]


def _client(gestore):
    return httpx.Client(transport=httpx.MockTransport(gestore))


def _pull(righe, **kw):
    corpi = []

    def g(req):
        assert req.url.path == "/api/pull" and req.url.host == "127.0.0.1"
        corpi.append(json.loads(req.content))
        return httpx.Response(200, content=_ndjson(*righe))
    ev = list(motori.scarica_ollama(_ollama(), "gemma4:e4b", client=_client(g), **kw))
    return ev, corpi


def test_pull_avanzamento_e_fine():
    ev, corpi = _pull(PULL_OK)
    assert corpi == [{"model": "gemma4:e4b", "stream": True}]
    progressi = [e for e in ev if e["tipo"] == "progresso"]
    assert progressi[0]["percentuale"] is None and progressi[0]["stato"] == "Preparo il download…"
    assert [p["percentuale"] for p in progressi[1:5]] == [0.0, 50.0, 100.0, 100.0]
    assert (progressi[4]["scaricati"], progressi[4]["totale"]) == (1100, 1100)
    assert progressi[5]["stato"] == "Controllo che il file sia integro…"
    assert ev[-1] == {"tipo": "fine", "modello": "gemma4:e4b"}


def test_percentuale_aggregata_sui_layer_e_mai_indietro():
    ev, _ = _pull([
        {"status": "pulling aaa", "digest": "sha256:aaa", "total": 900, "completed": 900},     # 100%
        {"status": "pulling bbb", "digest": "sha256:bbb", "total": 100, "completed": 0},       # 900/1000 = 90%
        {"status": "pulling bbb", "digest": "sha256:bbb", "total": 100, "completed": 50},      # 95%
        {"status": "success"}])
    assert [e["percentuale"] for e in ev if e["tipo"] == "progresso"] == [100.0, 100.0, 100.0]
    assert [e["scaricati"] for e in ev if e["tipo"] == "progresso"] == [900, 900, 950]


def test_errore_di_ollama_nel_flusso():
    ev, _ = _pull([{"status": "pulling manifest"}, {"error": "pull model manifest: file does not exist"}])
    assert ev[-1]["tipo"] == "errore" and "file does not exist" in ev[-1]["testo"]


def test_errore_http_di_ollama():
    def g(req):
        return httpx.Response(500, json={"error": "dial tcp: lookup registry.ollama.ai: no such host"})
    ev = list(motori.scarica_ollama(_ollama(), "gemma4:e4b", client=_client(g)))
    assert ev == [{"tipo": "errore", "testo": "Ollama ha rifiutato il download (HTTP 500): "
                                              "dial tcp: lookup registry.ollama.ai: no such host"}]


def test_flusso_chiuso_senza_success_e_un_errore():
    ev, _ = _pull(PULL_OK[:3])
    assert ev[-1]["tipo"] == "errore" and "interrotto" in ev[-1]["testo"]


def test_ollama_spento():
    def g(req):
        raise httpx.ConnectError("rifiutata")
    ev = list(motori.scarica_ollama(_ollama(), "gemma4:e4b", client=_client(g)))
    assert ev == [{"tipo": "errore", "testo": "Ollama non risponde: è ancora aperto?"}]


def test_annullamento_ferma_il_flusso():
    controllo = motori.Scaricamento()
    letti = []

    def corpo():
        for i, riga in enumerate(PULL_OK):
            if i == 3:
                controllo.annulla()          # l'utente preme «Annulla» a metà
            letti.append(i)
            yield json.dumps(riga).encode() + b"\n"

    def g(req):
        return httpx.Response(200, content=corpo())
    ev = list(motori.scarica_ollama(_ollama(), "gemma4:e4b", client=_client(g), controllo=controllo))
    assert ev[-1] == {"tipo": "annullato"} and not any(e["tipo"] == "fine" for e in ev)
    assert len(letti) < len(PULL_OK)


def test_annullamento_chiude_il_socket():
    class Presa:
        chiusa = spenta = False

        def shutdown(self, _):
            self.spenta = True

        def close(self):
            self.chiusa = True

    class Flusso:
        def __init__(self, s):
            self.s = s

        def get_extra_info(self, nome):
            return self.s if nome == "socket" else None
    p, c = Presa(), motori.Scaricamento()
    c.traccia("connection.connect_tcp.complete", {"return_value": Flusso(p)})
    c.annulla()
    assert p.spenta and p.chiusa and c.annullato.is_set()


def test_solo_ollama_e_solo_url_locali():
    with pytest.raises(ValueError, match="solo Ollama"):
        list(motori.scarica_ollama(motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234"), "gemma4:e4b"))
    with pytest.raises(ValueError, match="nome di modello"):
        list(motori.scarica_ollama(_ollama(), "a b"))
    with pytest.raises(URLNonLocaleError):
        motori.Motore("ollama", "remoto", "http://192.168.1.10:11434")


# ── server ────────────────────────────────────────────────────────────────────

def _app(tmp_path, motori_trovati=(), hw=None, scarica=None):
    chiamate = []

    def finto(motore, modello, *, controllo):
        chiamate.append((motore.url, modello))
        yield {"tipo": "progresso", "stato": "Scarico il modello…", "stato_ollama": "pulling x",
               "scaricati": 50, "totale": 100, "percentuale": 50.0}
        yield {"tipo": "fine", "modello": modello}
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_trovati), docker=False,
                   rileva_hardware=lambda: hw or _hw(16), info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=V.CARTELLA_INTERNI, scarica=scarica or finto)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"}), app, chiamate


@pytest.mark.parametrize("trovati,caso,scaricabile", [
    ((), "nessun_motore", False),
    ((_ollama(),), "nessun_modello", True),
    ((motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234"),), "nessun_modello", False),
    ((_ollama(["llama3:8b"]),), "nessun_consigliato", True),
    ((_ollama(["gemma4:e4b"]),), "pronto", True),
    ((motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen"]),), "pronto", False),   # niente avviso senza Ollama
])
def test_stato_di_avvio(tmp_path, trovati, caso, scaricabile):
    c, _, chiamate = _app(tmp_path, trovati, hw={**_hw(16), "ram_libera_gib": 12.0})
    a = c.get("/api/stato").json()["avvio"]
    assert (a["caso"], a["scaricabile"]) == (caso, scaricabile)
    assert a["suggerito"]["modello"] == "gemma4:e4b"            # T1
    assert chiamate == []                                       # nessun download parte da solo


def test_avvio_della_pagina_non_scarica_nulla(tmp_path):
    c, _, chiamate = _app(tmp_path, (_ollama(),))
    for percorso in ("/", "/api/stato", "/api/vestiti", "/api/hardware"):
        assert c.get(percorso).status_code == 200
    assert chiamate == []


def test_scarica_inoltra_gli_eventi_in_sse(tmp_path):
    c, app, chiamate = _app(tmp_path, (_ollama(),))
    r = c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert [e["tipo"] for e in _eventi(r)] == ["progresso", "fine"]
    assert chiamate == [(OLLAMA_URL, "gemma4:e4b")]
    assert not app.state.download["lock"].locked()


def test_scarica_rifiuta_richieste_non_valide(tmp_path):
    c, _, chiamate = _app(tmp_path, (_ollama(),))
    assert c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b; rm -rf /"}).status_code == 400
    assert c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b", "motore_tipo": "openai",
                                                "motore_url": "http://127.0.0.1:1234"}).status_code == 400
    r = c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b", "motore_url": "http://10.0.0.5:11434"})
    assert r.status_code == 400 and "non locale" in r.json()["detail"]
    assert c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"},
                  headers={"X-Verice": ""}).status_code == 403
    assert chiamate == []


def test_scarica_senza_ollama(tmp_path):
    c, _, _ = _app(tmp_path, (motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234"),))
    r = c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"})
    assert r.status_code == 409 and "LM Studio" in r.json()["detail"]


def test_un_solo_download_alla_volta(tmp_path):
    c, app, chiamate = _app(tmp_path, (_ollama(),))
    # Il lock protegge solo le transizioni: un download in corso è «corrente» impostato.
    app.state.download.update(corrente=motori.Scaricamento(), modello="gemma4:12b")
    try:
        r = c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"})
        assert r.status_code == 409 and "già un download in corso (gemma4:12b)" in r.json()["detail"]
    finally:
        app.state.download.update(corrente=None, modello=None)
    assert chiamate == []
    assert c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"}).status_code == 200


def test_lock_liberato_anche_se_il_download_si_rompe(tmp_path):
    def rotto(motore, modello, *, controllo):
        yield {"tipo": "progresso", "stato": "x", "stato_ollama": "x", "scaricati": None, "totale": None,
               "percentuale": None}
        raise RuntimeError("disco pieno")
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=rotto)
    ev = _eventi(c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"}))
    assert ev[-1] == {"tipo": "errore", "testo": "RuntimeError: disco pieno"}
    assert not app.state.download["lock"].locked() and app.state.download["corrente"] is None


def test_annulla_ferma_il_download_e_libera_il_lock(tmp_path):
    partito = threading.Event()

    def lento(motore, modello, *, controllo):
        partito.set()
        yield {"tipo": "progresso", "stato": "x", "stato_ollama": "x", "scaricati": 1, "totale": 100,
               "percentuale": 1.0}
        if controllo.annullato.wait(10):
            yield {"tipo": "annullato"}
        else:
            yield {"tipo": "fine", "modello": modello}
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=lento)
    altro = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    esiti = []

    def annulla():
        partito.wait(5)
        esiti.append(altro.post("/api/modelli/scarica/annulla").json())
    t = threading.Thread(target=annulla)
    t.start()
    ev = _eventi(c.post("/api/modelli/scarica", json={"modello": "gemma4:e4b"}))
    t.join(10)
    assert esiti == [{"annullato": True}] and ev[-1] == {"tipo": "annullato"}
    assert not app.state.download["lock"].locked()
    assert c.post("/api/modelli/scarica/annulla").json() == {"annullato": False}


# ── RAM libera adesso, opzioni di primo avvio (15/12) ─────────────────────────

def test_stato_propone_un_modello_che_sta_nella_ram_libera_di_adesso(tmp_path):
    """Il computer si rileva una volta sola; la RAM libera si rilegge a ogni richiesta."""
    libera, rilevamenti = [6.32], []

    def rileva():
        rilevamenti.append(1)
        return {**_hw(15.69), "ram_libera_gib": 12.0}              # com'era quando Verice è partito
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [_ollama()], docker=False, rileva_hardware=rileva,
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"}, rileva_ram_libera=lambda: libera[0])
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    s = c.get("/api/stato").json()["avvio"]["suggerito"]
    assert s["modello"] != "gemma4:e4b" and s["memoria_gib"] <= 6.32 * 0.9 and s["avviso"] == ""
    assert 1 <= len(s["consigliati"]) <= 3 and s["consigliati"][0]["modello"] == s["modello"]
    libera[0] = 12.5
    assert c.get("/api/stato").json()["avvio"]["suggerito"]["modello"] == "gemma4:e4b"
    libera[0] = 0.5
    s = c.get("/api/stato").json()["avvio"]["suggerito"]
    assert "Chiudi qualche applicazione" in s["avviso"]
    libera[0] = None                                                # sonda muta: vale l'ultima nota
    assert c.get("/api/stato").json()["avvio"]["suggerito"]["modello"] == "gemma4:e4b"
    assert len(rilevamenti) == 1


def test_hardware_espone_vetrina_e_ricerche_rapide(tmp_path):
    c, _, _ = _app(tmp_path, (_ollama(["granite4.2:3b"]),), hw={**_hw(15.69), "ram_libera_gib": 6.32})
    d = c.get("/api/hardware").json()
    per_tag = {v["tag"]: v for v in d["vetrina"]}
    assert per_tag["granite4.2:3b"]["installato"] == "granite4.2:3b" and d["vetrina"][0]["consigliato"] is True
    assert per_tag["gemma4:e4b"]["compatibilita"] == "poca_ram"
    assert d["ricerche_rapide"] == ["qwen3.5 2b", "granite 4.2", "nemotron 4b", "gemma 4"]
    c, _, _ = _app(tmp_path / "b", (_ollama(),), hw=_hw(64, 16))
    assert c.get("/api/hardware").json()["ricerche_rapide"] == ["qwen3.5", "gemma 4", "devstral"]


# ── stato del download e riaggancio dopo un reload (15/12) ────────────────────

class _Lento:
    """Un download finto che avanza quando lo dice il test."""

    def __init__(self):
        self.partito, self.finisci, self.controllo = threading.Event(), threading.Event(), None

    def __call__(self, motore, modello, *, controllo):
        self.controllo = controllo
        yield {"tipo": "progresso", "stato": "Scarico il modello…", "stato_ollama": "pulling x",
               "scaricati": 42, "totale": 100, "percentuale": 42.0}
        self.partito.set()
        while not self.finisci.wait(0.01):
            if controllo.annullato.is_set():
                yield {"tipo": "annullato"}
                return
        yield {"tipo": "fine", "modello": modello}


def _aspetta(condizione, secondi=5.0):
    fine = time.monotonic() + secondi
    while time.monotonic() < fine:
        if condizione():
            return True
        time.sleep(0.01)
    return False


async def _apri_e_lascia(app, percorso, corpo=None, metodo="POST", finche=lambda: False):
    """Una richiesta ASGI in streaming che il «browser» chiude quando `finche()` diventa vero."""
    inviato, pezzi = [False], []

    async def ricevi():
        if not inviato[0]:
            inviato[0] = True
            return {"type": "http.request", "body": json.dumps(corpo or {}).encode(), "more_body": False}
        while not finche():
            await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    async def manda(m):
        if m["type"] == "http.response.body":
            pezzi.append(m.get("body", b""))
    ambito = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": metodo, "path": percorso,
              "raw_path": percorso.encode(), "query_string": b"", "scheme": "http", "root_path": "",
              "headers": [(b"host", b"127.0.0.1:7870"), (b"x-verice", b"1"), (b"content-type", b"application/json")],
              "client": ("127.0.0.1", 5), "server": ("127.0.0.1", 7870)}
    await app(ambito, ricevi, manda)
    return b"".join(pezzi).decode()


def _scarica_e_ricarica(app, lento):
    """La pagina avvia il download e si ricarica appena è partito."""
    return asyncio.run(asyncio.wait_for(_apri_e_lascia(
        app, "/api/modelli/scarica", {"modello": "gemma4:e4b"}, finche=lento.partito.is_set), 10))


def test_stato_espone_modello_e_avanzamento_e_il_reload_non_interrompe(tmp_path):
    lento = _Lento()
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=lento)
    a = c.get("/api/stato").json()["avvio"]
    assert (a["download_in_corso"], a["download_modello"], a["download_stato"]) == (False, None, None)
    _scarica_e_ricarica(app, lento)
    a = c.get("/api/stato").json()["avvio"]
    assert a["download_in_corso"] is True and a["download_modello"] == "gemma4:e4b"
    assert a["download_stato"] == {"fase": "Scarico il modello…", "percentuale": 42.0, "scaricati": 42, "totale": 100}
    assert not lento.controllo.annullato.is_set()
    # La pagina nuova si riaggancia: riceve subito lo stato corrente e poi la fine.
    threading.Timer(0.2, lento.finisci.set).start()
    ev = _eventi(c.get("/api/modelli/scarica/segui"))
    assert ev[0]["tipo"] == "progresso" and ev[0]["percentuale"] == 42.0 and ev[0]["modello"] == "gemma4:e4b"
    assert ev[-1] == {"tipo": "fine", "modello": "gemma4:e4b"}
    a = c.get("/api/stato").json()["avvio"]
    assert (a["download_in_corso"], a["download_modello"], a["download_stato"]) == (False, None, None)


def test_pagina_chiusa_davvero_il_download_si_ferma_dopo_la_grazia(tmp_path, monkeypatch):
    monkeypatch.setattr("verice.server.GRAZIA_DOWNLOAD_S", 0.15)
    lento = _Lento()
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=lento)
    _scarica_e_ricarica(app, lento)
    assert not lento.controllo.annullato.is_set()                   # non subito: potrebbe essere un reload
    assert _aspetta(lento.controllo.annullato.is_set)
    assert _aspetta(lambda: app.state.download["corrente"] is None)


def test_chi_segue_tiene_vivo_il_download_oltre_la_grazia(tmp_path, monkeypatch):
    monkeypatch.setattr("verice.server.GRAZIA_DOWNLOAD_S", 0.15)
    lento = _Lento()
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=lento)
    _scarica_e_ricarica(app, lento)
    inizio = time.monotonic()
    asyncio.run(_apri_e_lascia(app, "/api/modelli/scarica/segui", metodo="GET",
                               finche=lambda: time.monotonic() - inizio > 0.6))
    assert not lento.controllo.annullato.is_set()
    assert _aspetta(lento.controllo.annullato.is_set)               # e poi, andata via anche lei, si ferma


def test_segui_senza_download(tmp_path):
    c, _, _ = _app(tmp_path, (_ollama(),))
    assert c.get("/api/modelli/scarica/segui").status_code == 409


def test_segui_riceve_errore_e_annullamento(tmp_path):
    lento = _Lento()
    c, app, _ = _app(tmp_path, (_ollama(),), scarica=lento)
    _scarica_e_ricarica(app, lento)
    altro = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    threading.Timer(0.2, lambda: altro.post("/api/modelli/scarica/annulla")).start()
    assert _eventi(c.get("/api/modelli/scarica/segui"))[-1] == {"tipo": "annullato"}
