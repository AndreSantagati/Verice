"""
Regressioni dell'audit di sicurezza e affidabilità su src/verice (giro A, 8/12): chiusura non
bloccante, interruzione pulita della chat, concorrenza nel server, loopback più stretto, limiti
di lettura del Vulnerability Scanner, artefatti senza collegamenti simbolici.

Tutto offline: Ollama è una funzione finta o un httpx.MockTransport; la disconnessione della
pagina si simula chiamando l'app ASGI direttamente.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from verice import __main__ as avvio
from verice import motori, server
from verice import vestiti as V
from verice.artefatti import Artefatti
from verice.locale import URLNonLocaleError, e_locale, verifica_locale
from verice.server import RichiestaScarica, crea_app
from verice.vestiti.vuln_scanner import motore_scan as MS

URL = "http://127.0.0.1:11434"
SRC = str(Path(__file__).resolve().parents[1] / "src")


def _ollama(*modelli):
    return motori.Motore("ollama", "Ollama", URL, list(modelli))


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path, **kw):
    opzioni = dict(scopri_motori=lambda: [_ollama("gemma4:e4b")], docker=False, rileva_hardware=_hw,
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"}, cartella_vestiti=V.CARTELLA_INTERNI)
    opzioni.update(kw)
    return crea_app(tmp_path / "dati", **opzioni)


def _client(app):
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── 1. chiusura: scarica_tutti con thread daemon e scadenza unica ────────────

def test_scarica_tutti_con_piu_lavori_dei_thread_non_solleva_cancellederror():
    """Prima: ThreadPoolExecutor da 8 + shutdown(cancel_futures=True) → i futuri oltre l'ottavo
    erano cancellati e f.exception() sollevava CancelledError."""
    sblocca = threading.Event()

    def lenta(motore, nome, timeout):
        sblocca.wait(5)
        return {"ok": True, "modello": nome}

    lavori = [(URL, f"m{i}:1b") for i in range(12)]
    inizio = time.monotonic()
    try:
        esiti = motori.scarica_tutti([_ollama()], lavori, timeout=0.3, scarica=lenta)
        trascorsi = time.monotonic() - inizio
        appesi = [t for t in threading.enumerate() if t.name.startswith("verice-scarica-memoria")]
    finally:
        sblocca.set()
    assert trascorsi < 1.0
    assert [e["modello"] for e in esiti] == [n for _, n in lavori]
    assert all(e["ok"] is False and "tempo" in e["motivo"] for e in esiti)
    assert appesi and all(t.daemon for t in appesi)          # non trattengono l'uscita dell'interprete


def test_scarica_tutti_passa_il_tempo_rimasto_e_non_solleva_mai():
    visti = []

    def scarica(motore, nome, timeout):
        visti.append(timeout)
        if nome == "rotto:1b":
            raise RuntimeError("Ollama esploso")
        return {"ok": True, "modello": nome}

    esiti = motori.scarica_tutti([_ollama()], [(URL, "a:1b"), (URL, "rotto:1b")], timeout=2.0, scarica=scarica)
    assert esiti[0] == {"ok": True, "modello": "a:1b"}
    assert esiti[1]["ok"] is False and "RuntimeError" in esiti[1]["motivo"]
    assert all(0 < t <= 2.0 for t in visti)


def test_scarica_tutti_senza_elenco_la_domanda_a_ollama_sta_nella_scadenza(monkeypatch):
    sblocca = threading.Event()

    def ps_lento(motore, client=None):
        sblocca.wait(5)
        return {"gestibile": True, "raggiungibile": True, "modelli": [{"nome": "a:1b"}]}

    monkeypatch.setattr(motori, "modelli_in_memoria", ps_lento)
    chiamate = []
    inizio = time.monotonic()
    try:
        esiti = motori.scarica_tutti([_ollama()], None, timeout=0.3,
                                     scarica=lambda m, n, timeout: chiamate.append(n) or {"ok": True, "modello": n})
    finally:
        sblocca.set()
    assert time.monotonic() - inizio < 1.0 and esiti == [] and chiamate == []


def test_uscita_dell_interprete_non_aspetta_ollama_lento():
    """Il guasto vero: all'uscita concurrent.futures faceva join() dei suoi thread senza tetto."""
    codice = ("import time\nfrom verice import motori\n"
              "m = motori.Motore('ollama', 'Ollama', 'http://127.0.0.1:11434')\n"
              "e = motori.scarica_tutti([m], [(m.url, 'a:1b')], timeout=0.3,\n"
              "                         scarica=lambda mo, n, timeout: time.sleep(30))\n"
              "print(e[0]['ok'])\n")
    inizio = time.monotonic()
    p = subprocess.run([sys.executable, "-c", codice], capture_output=True, text=True, timeout=25,
                       env={**os.environ, "PYTHONPATH": SRC})
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "False" and time.monotonic() - inizio < 10


def test_secondo_ctrl_c_alla_chiusura_non_solleva():
    class Interrotta:
        def scarica_usati(self, timeout):
            raise KeyboardInterrupt

    assert avvio.libera_alla_chiusura(Interrotta(), stampa=lambda *_: None) == []


# ── 2. /api/chat: «Ferma» o pagina chiusa ────────────────────────────────────

def _chat_e_disconnetti(app, corpo: dict, dopo: bytes) -> list:
    """POST /api/chat sull'app ASGI; la pagina se ne va appena riceve un pezzo che contiene `dopo`
    (come l'AbortController di «Ferma»). spec_version 2.3 come uvicorn."""
    dati = json.dumps(corpo).encode()

    async def principale():
        inviati, visto, stato = [], anyio.Event(), {"letto": False}

        async def receive():
            if not stato["letto"]:
                stato["letto"] = True
                return {"type": "http.request", "body": dati, "more_body": False}
            await visto.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            inviati.append(msg)
            if msg["type"] == "http.response.body" and dopo in msg.get("body", b""):
                visto.set()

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


class _PresaFinta:
    """Il socket verso Ollama come lo vede Scaricamento.traccia."""

    def __init__(self):
        self.chiusa = threading.Event()

    def get_extra_info(self, chiave):
        return self

    def shutdown(self, come):
        self.chiusa.set()

    def close(self):
        self.chiusa.set()


def test_ferma_chiude_il_socket_e_la_sorgente_e_salva_la_parte_con_avviso(tmp_path, monkeypatch):
    presa, generatori, chiusi = _PresaFinta(), [], []

    def stream(traccia):
        traccia("connection.connect_tcp.complete", {"return_value": presa})
        try:
            yield {"tipo": "testo", "testo": "mezza risposta"}
            # Ollama sta ancora generando: solo la chiusura del socket sblocca la lettura.
            if not presa.chiusa.wait(5):
                raise AssertionError("socket verso Ollama mai chiuso")
            raise httpx.ReadError("connessione chiusa")
        finally:
            chiusi.append(True)

    def finto(motore, modello, messaggi, *, traccia=None, **kw):
        assert traccia is not None                  # il meccanismo di annullamento arriva a chat_stream
        g = stream(traccia)
        generatori.append(g)                        # riferimento tenuto: niente chiusura dal garbage collector
        return g

    monkeypatch.setattr(server, "chat_stream", finto)
    app = _app(tmp_path)
    cid = _client(app).post("/api/conversazioni", json={}).json()["id"]
    _chat_e_disconnetti(app, {"conversazione": cid, "testo": "ciao", "motore_tipo": "ollama",
                              "motore_url": URL, "modello": "gemma4:e4b"}, dopo=b"mezza risposta")
    assert presa.chiusa.is_set() and chiusi == [True]
    for _ in range(100):                             # il salvataggio avviene nel thread che chiude eventi()
        messaggi = _client(app).get(f"/api/conversazioni/{cid}").json()["messaggi"]
        if len(messaggi) == 2:
            break
        time.sleep(0.02)
    ultimo = messaggi[-1]
    assert ultimo["ruolo"] == "assistente" and ultimo["testo"] == "mezza risposta"
    assert server.AVVISO_INTERROTTA in ultimo["avvisi"] and not ultimo.get("errore")


def test_risposta_completa_non_porta_l_avviso_di_interruzione(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "chat_stream", lambda *a, **kw: iter([{"tipo": "testo", "testo": "ok"},
                                                                     {"tipo": "fine", "avvisi": []}]))
    c = _client(_app(tmp_path))
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    assert [e["tipo"] for e in _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x"}))][-1] == "fine"
    ultimo = c.get(f"/api/conversazioni/{cid}").json()["messaggi"][-1]
    assert ultimo["testo"] == "ok" and ultimo["avvisi"] == []


# ── 3. concorrenza nel server ────────────────────────────────────────────────

def test_hardware_rilevato_una_volta_anche_con_richieste_in_parallelo(tmp_path):
    chiamate = []

    def rileva():
        chiamate.append(1)
        time.sleep(0.2)
        return _hw()

    app = _app(tmp_path, rileva_hardware=rileva)
    risposte = []
    thread = [threading.Thread(target=lambda: risposte.append(_client(app).get("/api/hardware").status_code))
              for _ in range(4)]
    for t in thread:
        t.start()
    for t in thread:
        t.join(10)
    assert risposte == [200] * 4 and len(chiamate) == 1


def test_docker_lento_non_blocca_le_altre_rotte(tmp_path, monkeypatch):
    sblocca, dentro = threading.Event(), threading.Event()
    vestiti_docker = tmp_path / "vestiti_docker"
    (vestiti_docker / "sandbox_test").mkdir(parents=True)
    (vestiti_docker / "sandbox_test" / "manifest.json").write_text(json.dumps({
        "id": "sandbox_test", "nome": "Sandbox", "descrizione": "d", "versione": "0.1.0",
        "fascia_minima": "T1", "richiede_docker": True, "pacchetto": "documenti",
        "tipo_input": "chat", "compito_hardware": "chat",
    }), encoding="utf-8")
    (vestiti_docker / "sandbox_test" / "plugin.py").write_text(
        "def esegui(c):\n    yield {'tipo': 'fine', 'avvisi': []}\n", encoding="utf-8",
    )

    def docker_lento():
        dentro.set()
        sblocca.wait(5)
        return True, ""

    monkeypatch.setattr(server, "stato_docker", docker_lento)
    app = _app(tmp_path, docker=None, cartella_vestiti=vestiti_docker)
    t = threading.Thread(target=lambda: _client(app).get("/api/stato"))
    t.start()
    try:
        assert dentro.wait(5)
        inizio = time.monotonic()
        assert _client(app).get("/api/hardware").status_code == 200     # usa la cache, non docker
        assert time.monotonic() - inizio < 2.0
    finally:
        sblocca.set()
        t.join(10)


def _endpoint(app, percorso):
    return next(r.endpoint for r in app.routes if getattr(r, "path", None) == percorso)


def test_download_mai_letto_dalla_pagina_non_parte_e_libera_lo_stato(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ATTESA_AVVIO_DOWNLOAD_S", 0.1)
    chiamate = []

    def scarica(motore, modello, *, controllo):
        chiamate.append(modello)
        yield {"tipo": "fine", "modello": modello}

    app = _app(tmp_path, scarica=scarica)
    risposta = anyio.run(_endpoint(app, "/api/modelli/scarica"), RichiestaScarica(modello="gemma4:e4b"))
    assert app.state.download["modello"] == "gemma4:e4b"          # riservato, ma il thread non è partito
    for _ in range(100):
        if app.state.download["corrente"] is None:
            break
        time.sleep(0.02)
    assert app.state.download["corrente"] is None and app.state.download["modello"] is None
    assert chiamate == []

    async def leggi():
        return [p async for p in risposta.body_iterator]
    assert "non è partito in tempo" in "".join(anyio.run(leggi))     # pagina arrivata tardi: lo si dice
    assert chiamate == []


def test_download_con_coda_piena_perde_solo_l_avanzamento(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CODA_DOWNLOAD", 4)

    def scarica(motore, modello, *, controllo):
        for i in range(500):
            yield {"tipo": "progresso", "stato": "x", "stato_ollama": "x", "scaricati": i, "totale": 500,
                   "percentuale": i / 5}
        yield {"tipo": "fine", "modello": modello}

    app = _app(tmp_path, scarica=scarica)
    ev = _eventi(_client(app).post("/api/modelli/scarica", json={"modello": "gemma4:e4b"}))
    assert ev[-1] == {"tipo": "fine", "modello": "gemma4:e4b"}
    assert all(e["tipo"] == "progresso" for e in ev[:-1])
    assert app.state.download["corrente"] is None and not app.state.download["lock"].locked()


# ── 4. loopback ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:6379/qualunque#",             # «/api/chat» finirebbe nel frammento
    "http://127.0.0.1:11434#/frammento",
    "http://127.0.0.1:11434?a=1",
    "http://127.0.0.1:11434?",
    "http://127.0.0.1:11434\r\nX-Iniettato: 1",
    "http://127.0.0.1:11434\n",
    "http://127.0.0.1:11434\t",
    "http://127.0.0.1:11434/ x",
    "http://127.0.0.1:11434\\@evil.com",
    "http://127.0.0.1:99999",
])
def test_url_con_query_frammento_o_controllo_rifiutati(url):
    assert not e_locale(url)
    with pytest.raises(URLNonLocaleError):
        verifica_locale(url)
    with pytest.raises(URLNonLocaleError):
        motori.Motore("ollama", "Ollama", url)


def test_barre_finali_normalizzate():
    assert verifica_locale("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert motori.Motore("ollama", "Ollama", "http://localhost:11434//").url == "http://localhost:11434"


def test_info_modello_verifica_l_url(monkeypatch):
    m = _ollama()
    visti = []
    originale = motori.verifica_locale
    monkeypatch.setattr(motori, "verifica_locale", lambda u: visti.append(u) or originale(u))
    cliente = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"model_info": {"a": 1}})))
    assert motori.info_modello(m, "x", client=cliente) == {"a": 1} and visti == [URL]
    m.url = "http://10.0.0.5:11434"                    # cambiato dopo la costruzione
    with pytest.raises(URLNonLocaleError):
        motori.info_modello(m, "x", client=cliente)


def test_il_client_non_segue_i_reindirizzamenti():
    with motori._client_locale(1) as c:
        assert c.follow_redirects is False and c.trust_env is False


def _reindirizza(r):
    return httpx.Response(302, headers={"location": "http://127.0.0.1:6379/"})


def test_stream_rifiutano_i_reindirizzamenti():
    c = httpx.Client(transport=httpx.MockTransport(_reindirizza))
    with pytest.raises(RuntimeError, match="reindirizzamento"):
        list(motori.chat_stream(_ollama(), "x", [{"role": "user", "content": "x"}], client=c))
    lm = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234")
    with pytest.raises(RuntimeError, match="reindirizzamento"):
        list(motori.chat_stream(lm, "x", [{"role": "user", "content": "x"}], client=c))
    ev = list(motori.scarica_ollama(_ollama(), "gemma4:e4b", client=c))
    assert ev[-1]["tipo"] == "errore" and "reindirizzamento" in ev[-1]["testo"]


# ── 5. Vulnerability Scanner: limiti di lettura ──────────────────────────────

@pytest.fixture(scope="module")
def libreria():
    return MS.Libreria(MS.carica_regole())


def _spia_letture(monkeypatch):
    letti = []
    originale = MS._leggi_limitato

    def spia(percorso, massimo):
        letti.append(Path(percorso).name)
        return originale(percorso, massimo)
    monkeypatch.setattr(MS, "_leggi_limitato", spia)
    return letti


def test_cartella_enorme_si_ferma_alle_voci_massime(tmp_path, libreria, monkeypatch):
    monkeypatch.setattr(MS, "MAX_VOCI_VISITATE", 30)
    monkeypatch.setattr(MS, "MAX_FILE", 1000)            # qui conta solo il tetto delle voci
    for i in range(200):
        (tmp_path / f"f{i:03}.py").write_text("x = 1\n", encoding="utf-8")
    letti = _spia_letture(monkeypatch)
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert len(s.analizzati) == 30 and len(letti) == 30
    assert any("prime 30 voci" in a for a in s.avvisi)


def test_oltre_max_file_nessun_file_si_apre(tmp_path, libreria, monkeypatch):
    for i in range(MS.MAX_FILE + 25):
        (tmp_path / f"f{i:03}.py").write_text("x = 1\n", encoding="utf-8")
    letti = _spia_letture(monkeypatch)
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert len(s.analizzati) == MS.MAX_FILE and len(letti) == MS.MAX_FILE
    assert sum(x["motivo"].startswith("oltre il limite") for x in s.saltati) == 25
    assert any(f"analizzati {MS.MAX_FILE} file su {MS.MAX_FILE + 25} trovati" in a for a in s.avvisi)


def test_esclusi_elencati_con_un_tetto(tmp_path, libreria, monkeypatch):
    monkeypatch.setattr(MS, "MAX_SALTATI_ELENCATI", 10)
    for i in range(40):
        (tmp_path / f"img{i:02}.png").write_bytes(b"\x89PNG\x00")
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert len(s.saltati) == 11 and "altri 30 esclusi" in s.saltati[-1]["motivo"]


def test_file_oltre_max_byte_non_si_legge(tmp_path, libreria, monkeypatch):
    (tmp_path / "grande.py").write_text("eval(x)\n" + "#" * (MS.MAX_BYTE_FILE + 10), encoding="utf-8")
    (tmp_path / "piccolo.py").write_text("eval(x)\n", encoding="utf-8")
    letti = _spia_letture(monkeypatch)
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert letti == ["piccolo.py"] and {a["nome"] for a in s.analizzati} == {"piccolo.py"}
    assert any(x["nome"] == "grande.py" and "KB" in x["motivo"] for x in s.saltati)


def test_lettura_limitata_anche_se_il_file_cresce(tmp_path, monkeypatch):
    """La dimensione dichiarata da fstat è piccola ma il file è grande (è cresciuto dopo il
    controllo): si leggono al massimo `massimo` + 1 byte e il file si scarta."""
    f = tmp_path / "cresce.py"
    f.write_bytes(b"a" * 100_000)
    vero_fstat, vero_read, richiesti = os.fstat, os.read, []

    class Piccolo:
        def __init__(self, st):
            self.st_mode, self.st_size = st.st_mode, 10

    with monkeypatch.context() as m:
        m.setattr(MS.os, "fstat", lambda fd: Piccolo(vero_fstat(fd)))
        m.setattr(MS.os, "read", lambda fd, n: richiesti.append(n) or vero_read(fd, n))
        assert MS._leggi_limitato(f, 1000) is None
    assert sum(richiesti) <= 1001
    assert MS._leggi_limitato(f, 200_000) == b"a" * 100_000


def test_il_controllo_binario_usa_i_byte_gia_letti(tmp_path, libreria):
    (tmp_path / "dati.py").write_bytes(b"x = 1\n\x00\x01")
    (tmp_path / "ok.py").write_bytes(b"import os\r\nos.system(cmd)\r\n")
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert {a["nome"] for a in s.analizzati} == {"ok.py"}
    assert any(x["nome"] == "dati.py" and x["motivo"] == "file binario" for x in s.saltati)
    assert any(f["regola"] == "py_os_system" and f["riga"] == 2 for f in s.finding)   # \r\n come prima


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO solo su POSIX")
def test_fifo_non_blocca_la_scansione(tmp_path, libreria):
    os.mkfifo(tmp_path / "tubo.py")
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert {a["nome"] for a in s.analizzati} == {"ok.py"}
    assert any(x["nome"] == "tubo.py" and "file normale" in x["motivo"] for x in s.saltati)
    with pytest.raises(MS.ErroreInput, match="file normale"):
        MS.scansiona(f"PATH: {tmp_path / 'tubo.py'}", "auto", libreria)


def test_collegamento_singolo_fuori_dalla_sua_cartella_non_si_segue(tmp_path, libreria):
    fuori = tmp_path / "fuori"
    fuori.mkdir()
    (fuori / "segreto.py").write_text("eval(x)\n", encoding="utf-8")
    base = tmp_path / "radice"
    base.mkdir()
    (base / "vero.py").write_text("eval(x)\n", encoding="utf-8")
    try:
        os.symlink(fuori / "segreto.py", base / "link.py")
        os.symlink(base / "vero.py", base / "interno.py")
    except (OSError, NotImplementedError):
        pytest.skip("questo sistema non permette di creare collegamenti simbolici")
    with pytest.raises(MS.ErroreInput, match="fuori dalla sua cartella"):
        MS.scansiona(f"PATH: {base / 'link.py'}", "auto", libreria)
    s = MS.scansiona(f"PATH: {base / 'interno.py'}", "auto", libreria)    # dentro la cartella: si segue
    assert s.radice == str(base.resolve()) and s.finding


# ── artefatti ────────────────────────────────────────────────────────────────

def test_trova_ignora_i_collegamenti_simbolici(tmp_path):
    a = Artefatti(tmp_path)
    cid = "a" * 32
    (rif,), _ = a.salva(cid, [{"nome": "x.txt", "contenuto": "vero"}])
    assert a.trova(cid, rif["id"])[1] == "x.txt"
    # Il collegamento porta a un file DENTRO la cartella degli artefatti: il controllo sul
    # percorso risolto lo lascerebbe passare, quello sul collegamento no.
    (altro_rif,), _ = a.salva(cid, [{"nome": "y.txt", "contenuto": "altro"}])
    altro = a.cartella / cid / altro_rif["id"] / "y.txt"
    file = a.cartella / cid / rif["id"] / "x.txt"
    file.unlink()
    try:
        os.symlink(altro, file)
    except (OSError, NotImplementedError):
        pytest.skip("questo sistema non permette di creare collegamenti simbolici")
    with pytest.raises(KeyError):
        a.trova(cid, rif["id"])
