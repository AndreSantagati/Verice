"""Verice: chiudere la Finestra App chiude Verice (sessione.py, __main__, rotte /api/sessione/*).

Tutto simulato: nessuna finestra vera, nessun browser lanciato, nessun server vero da fermare. Il timer della
grazia è finto (scade a comando) e il processo del browser è un oggetto che registra terminate()/wait()."""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from verice import __main__ as avvio
from verice import motori
from verice.server import crea_app
from verice.sessione import Sessione

URL = "http://127.0.0.1:7870"
MAC_EDGE = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
P1, P2 = "pagina-uno-0001", "pagina-due-0002"


class Timer:
    """Timer finto: parte solo quando il test lo fa scadere."""
    creati: list = []

    def __init__(self, secondi, funzione):
        self.secondi, self.funzione, self.annullato, self.daemon = secondi, funzione, False, False
        Timer.creati.append(self)

    def start(self):
        pass

    def cancel(self):
        self.annullato = True

    def scadi(self):
        if not self.annullato:
            self.funzione()


class Browser:
    """Il processo del browser della finestra: vivo finché non lo si chiude (terminate o `esci`)."""

    def __init__(self):
        self.codice, self.terminato = None, 0
        self.uscito = threading.Event()

    def poll(self):
        return self.codice

    def terminate(self):
        self.terminato += 1
        self.esci(0)

    def esci(self, codice=0):
        self.codice = codice
        self.uscito.set()

    def wait(self, timeout=None):
        if self.codice is None and not self.uscito.wait(timeout):
            import subprocess
            raise subprocess.TimeoutExpired("browser", timeout)
        return self.codice


@pytest.fixture(autouse=True)
def _timer_puliti():
    Timer.creati.clear()


def _sessione(abilitata=True, processo=True):
    spenti = []
    s = Sessione(grazia=3.0, timer=Timer, attesa_figlio=0.1)
    if abilitata:
        s.abilita(spenti.append)
    b = Browser()
    if processo:
        s.registra_processo(b)
    return s, b, spenti


# ── la sessione: grazia, ricaricamento, seconda vista ──────────────────────────

def test_chiusura_dell_ultima_pagina_dopo_la_grazia_chiude_il_browser_e_ferma_studio():
    s, b, spenti = _sessione()
    assert s.apri(P1) is True and s.stato() == {"auto_chiusura": True, "pagine": 1, "in_grazia": False}
    assert s.chiudi(P1) is True
    assert [t.secondi for t in Timer.creati] == [3.0] and s.stato()["in_grazia"] is True and spenti == []
    Timer.creati[-1].scadi()
    assert spenti == ["finestra chiusa"] and b.terminato == 1 and s.spenta
    s.spegni("di nuovo")
    s.processo_terminato()
    assert spenti == ["finestra chiusa"] and b.terminato == 1          # una volta sola


def test_ricaricamento_o_seconda_vista_annullano_la_grazia():
    s, b, spenti = _sessione()
    s.apri(P1)
    s.chiudi(P1)                       # Cmd+R / F5: pagehide della vecchia pagina…
    s.apri(P2)                         # …e la nuova si registra entro la grazia
    assert Timer.creati[-1].annullato and not s.stato()["in_grazia"]
    Timer.creati[-1].scadi()
    assert spenti == [] and b.terminato == 0
    s.apri(P1)                         # due viste aperte: chiuderne una non fa partire nulla
    s.chiudi(P2)
    assert len(Timer.creati) == 1 and spenti == []


def test_registrazione_arrivata_dopo_la_scadenza_del_timer_non_spegne():
    s, _, spenti = _sessione()
    s.apri(P1)
    s.chiudi(P1)
    timer = Timer.creati[-1]
    s.pagine.add(P2)                   # una pagina registrata mentre il timer stava per scadere
    timer.scadi()
    assert spenti == []


def test_pagina_sconosciuta_ignorata():
    s, _, spenti = _sessione()
    s.apri(P1)
    assert s.chiudi(P2) is False and Timer.creati == [] and spenti == []


@pytest.mark.parametrize("abilitata,processo", [(False, True), (True, False), (False, False)])
def test_spenta_senza_abilitazione_o_senza_finestra_propria(abilitata, processo):
    s, b, spenti = _sessione(abilitata, processo)
    assert s.apri(P1) is False and s.chiudi(P1) is True
    assert Timer.creati == []
    s.processo_terminato()
    assert spenti == [] and b.terminato == 0 and not s.spenta


def test_processo_del_browser_terminato_spegne_senza_grazia():
    s, b, spenti = _sessione()
    s.apri(P1)
    b.esci(0)                           # Cmd+Q, × o Alt+F4: il browser esce da solo
    s.processo_terminato()
    assert spenti == ["finestra chiusa"] and b.terminato == 0 and Timer.creati == []


def test_browser_che_non_si_chiude_non_tiene_acceso_studio():
    s, b, spenti = _sessione()
    b.terminate = lambda: None          # ignora la richiesta: wait scade
    s.apri(P1)
    s.chiudi(P1)
    Timer.creati[-1].scadi()
    assert spenti == ["finestra chiusa"]


# ── apri_finestra: chi riceve il processo e quando ─────────────────────────────

class _Popen:
    def __init__(self, processo):
        self.processo = processo

    def __call__(self, argomenti, **kw):
        return self.processo


def test_finestra_propria_registrata_e_sorvegliata(tmp_path):
    b, avviati, finiti = Browser(), [], threading.Event()
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=_Popen(b), cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01, al_avvio=avviati.append,
                               al_termine=finiti.set)
    assert avviati == [b] and not finiti.is_set()
    b.esci(0)                           # il browser esce: il thread di sorveglianza lo dice
    assert finiti.wait(2)


def test_passaggio_a_una_finestra_gia_aperta_non_si_sorveglia(tmp_path):
    _lock(tmp_path / "finestra_app", os.getpid())       # un browser vivo usa il profilo
    b = Browser()
    b.esci(0)
    avviati, finiti = [], []
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=_Popen(b), cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01, al_avvio=avviati.append,
                               al_termine=lambda: finiti.append(1))
    time.sleep(0.05)
    assert avviati == [] and finiti == []


@pytest.mark.parametrize("codice", [0, 1])
def test_uscita_immediata_non_si_sorveglia(tmp_path, codice):
    b = Browser()
    b.esci(codice)
    avviati, finiti = [], []
    avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=_Popen(b), cartella=tmp_path,
                        trova=lambda s, e: MAC_EDGE, attesa=0.01, al_avvio=avviati.append,
                        al_termine=lambda: finiti.append(1))
    time.sleep(0.05)
    assert avviati == [] and finiti == []


# ── lock del profilo rimasti da una chiusura brusca del browser ───────────────
# Prova dal vivo del 14/12: il profilo copiato dalla cartella dati vecchia portava un SingletonLock di un
# browser morto da ore. Verice lo prendeva per «finestra già aperta» e non registrava il processo: la finestra
# si apriva (Chromium riprende da solo un lock stantio dello stesso computer) ma l'auto-chiusura restava spenta.

def _lock(profilo: Path, pid: int, host: str | None = None, collegamenti=True) -> None:
    """I tre segni che Chromium lascia nel profilo su macOS e Linux, come collegamenti simbolici."""
    profilo.mkdir(parents=True, exist_ok=True)
    os.symlink(f"{host or socket.gethostname()}-{pid}", profilo / "SingletonLock")
    if collegamenti:
        os.symlink("10095652428954571517", profilo / "SingletonCookie")
        os.symlink(str(profilo.parent / "chromium-tmp" / "SingletonSocket"), profilo / "SingletonSocket")


def _pid_morto() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _apri(tmp_path, b, sistema="Darwin", avviati=None, finiti=None):
    avviati = [] if avviati is None else avviati
    return avvio.apri_finestra(URL, sistema=sistema, env={}, popen=_Popen(b), cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01, al_avvio=avviati.append,
                               al_termine=(finiti.set if finiti is not None else None))


@pytest.mark.parametrize("host", [None, "altro-computer"])
def test_lock_stantio_si_toglie_e_la_finestra_si_sorveglia(tmp_path, capsys, host):
    """PID morto: il lock è di un browser chiuso male (anche con il nome del computer cambiato, come
    succede su macOS cambiando rete): si tolgono i tre collegamenti e la finestra è di questo Verice."""
    profilo = tmp_path / "finestra_app"
    _lock(profilo, _pid_morto(), host)
    b, avviati, finiti = Browser(), [], threading.Event()
    assert _apri(tmp_path, b, avviati=avviati, finiti=finiti)
    assert avviati == [b]
    assert not any(os.path.lexists(profilo / n) for n in ("SingletonLock", "SingletonCookie", "SingletonSocket"))
    assert "blocco rimasto" in capsys.readouterr().out
    b.esci(0)
    assert finiti.wait(2)


def test_lock_di_un_browser_vivo_non_si_tocca(tmp_path):
    profilo = tmp_path / "finestra_app"
    _lock(profilo, os.getpid())
    assert avvio.stato_profilo(profilo, "Darwin") == "aperto"
    assert os.readlink(profilo / "SingletonLock").endswith(f"-{os.getpid()}")
    assert os.path.islink(profilo / "SingletonCookie") and os.path.islink(profilo / "SingletonSocket")


@pytest.mark.parametrize("contenuto", ["", "senza-numero", "host-12x"])
def test_lock_che_non_si_capisce_resta_dov_e(tmp_path, contenuto):
    """Prudenza: un SingletonLock che non è un collegamento «host-pid» non si tocca mai."""
    profilo = tmp_path / "finestra_app"
    profilo.mkdir()
    if contenuto:
        os.symlink(contenuto, profilo / "SingletonLock")
    else:
        (profilo / "SingletonLock").write_text("")
    assert avvio.stato_profilo(profilo, "Linux") == "aperto"
    assert os.path.lexists(profilo / "SingletonLock")


def test_lock_stantio_toglie_solo_collegamenti(tmp_path):
    profilo = tmp_path / "finestra_app"
    _lock(profilo, _pid_morto(), collegamenti=False)
    (profilo / "SingletonCookie").write_text("file vero: non è un segno di Chromium")
    assert avvio.stato_profilo(profilo, "Darwin") == "ripulito"
    assert not os.path.lexists(profilo / "SingletonLock") and (profilo / "SingletonCookie").is_file()


def test_profilo_libero_senza_lock(tmp_path):
    (tmp_path / "finestra_app").mkdir()
    assert avvio.stato_profilo(tmp_path / "finestra_app", "Darwin") == "libero"
    assert avvio.stato_profilo(tmp_path / "finestra_app", "Windows") == "libero"


def test_windows_lockfile_stantio_si_toglie_quello_in_uso_no(tmp_path):
    """Su Windows Chromium tiene «lockfile» aperto in esclusiva: se si cancella era rimasto da una chiusura
    brusca; se la cancellazione fallisce un browser lo sta usando."""
    profilo = tmp_path / "finestra_app"
    profilo.mkdir()
    (profilo / "lockfile").write_text("")
    assert avvio.stato_profilo(profilo, "Windows") == "ripulito" and not (profilo / "lockfile").exists()
    (profilo / "lockfile").write_text("")

    def in_uso(p):
        raise PermissionError(32, "file in uso")
    assert avvio.stato_profilo(profilo, "Windows", rimuovi=in_uso) == "aperto"
    assert (profilo / "lockfile").exists()


def test_windows_lockfile_stantio_la_finestra_si_sorveglia(tmp_path):
    profilo = tmp_path / "finestra_app"
    profilo.mkdir()
    (profilo / "lockfile").write_text("")
    b, avviati = Browser(), []
    assert _apri(tmp_path, b, sistema="Windows", avviati=avviati)
    assert avviati == [b]


def test_senza_chromium_nessuna_finestra_da_sorvegliare(tmp_path):
    avviati = []
    avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=lambda *a, **k: None, cartella=tmp_path,
                        trova=lambda s, e: None, al_avvio=avviati.append)
    assert avviati == []


# ── main(): quando l'auto-chiusura è accesa ────────────────────────────────────

@pytest.fixture
def main_finto(monkeypatch):
    esito = {"aperture": [], "server": []}
    sessione = Sessione(timer=Timer)

    class Timer_:
        def __init__(self, ritardo, funzione, args=(), kwargs=None):
            self.funzione, self.args, self.kwargs, self.daemon = funzione, args, kwargs or {}, False

        def start(self):
            esito["aperture"].append((self.funzione.__name__, self.kwargs))

    class App:
        class state:
            memoria = None

    App.state.sessione = sessione

    class Server:
        def __init__(self, config):
            self.config, self.should_exit = config, False
            esito["server"].append(self)

        def run(self):
            pass

    monkeypatch.setattr(avvio.threading, "Timer", Timer_)
    monkeypatch.setattr(avvio, "crea_app", lambda: App)
    monkeypatch.setattr(avvio.uvicorn, "Server", Server)
    monkeypatch.setattr(avvio, "libera_alla_chiusura", lambda *a, **kw: [])
    monkeypatch.setattr(avvio.atexit, "register", lambda *a, **kw: None)
    monkeypatch.setattr(avvio, "porta_libera", lambda p: p)
    esito["sessione"] = sessione
    return esito


def test_finestra_app_di_default_con_auto_chiusura(main_finto, capsys):
    avvio.main([])
    [(nome, kw)] = main_finto["aperture"]
    assert nome == "apri_finestra" and set(kw) == {"al_avvio", "al_termine"}
    s, server = main_finto["sessione"], main_finto["server"][0]
    b = Browser()
    kw["al_avvio"](b)                   # la finestra si apre davvero
    assert s.processo is b and s.attiva and "Chiudendo la finestra si chiude anche" in capsys.readouterr().out
    kw["al_termine"]()                  # e poi si chiude: uvicorn si ferma con ordine
    assert server.should_exit is True and "Verice si ferma: finestra chiusa." in capsys.readouterr().out


@pytest.mark.parametrize("argomenti,apertura", [
    (["--resta-aperto"], "apri_finestra"), (["--browser"], "apri_browser"),
    (["--browser", "--resta-aperto"], "apri_browser"), (["--no-browser"], None), (["--non-aprire"], None),
    (["--non-aprire", "--resta-aperto"], None)])
def test_auto_chiusura_spenta_con_resta_aperto_browser_o_senza_apertura(main_finto, argomenti, apertura):
    avvio.main(argomenti)
    assert [a[0] for a in main_finto["aperture"]] == ([apertura] if apertura else [])
    assert all(kw == {} for _, kw in main_finto["aperture"])
    s = main_finto["sessione"]
    s.registra_processo(Browser())
    s.apri(P1)
    s.chiudi(P1)
    assert not s.attiva and Timer.creati == [] and main_finto["server"][0].should_exit is False


def test_ctrl_c_esce_pulito_chiude_la_finestra_propria_e_scarica_i_modelli(main_finto, monkeypatch, capsys):
    """uvicorn + uvloop su Python 3.13: dopo la chiusura ordinata server.run() rilancia KeyboardInterrupt
    (CancelledError di asyncio.Runner). main() lo assorbe: niente traceback, codice 0, e la pulizia c'è."""
    liberati = []
    monkeypatch.setattr(avvio, "libera_alla_chiusura", lambda memoria, **kw: liberati.append(memoria) or [])

    def run_interrotto(self):
        b = Browser()
        main_finto["aperture"][0][1]["al_avvio"](b)       # la finestra era davvero aperta
        main_finto["browser"] = b
        raise KeyboardInterrupt
    monkeypatch.setattr(type(main_finto["sessione"]), "spegni", Sessione.spegni)
    server_cls = avvio.uvicorn.Server
    monkeypatch.setattr(server_cls, "run", run_interrotto)
    assert avvio.main([]) is None                      # nessuna eccezione esce da main()
    assert main_finto["browser"].terminato == 1        # la Finestra App aperta da Verice si chiude
    assert liberati == [None]                          # e i modelli si scaricano comunque
    assert "Verice si ferma: Ctrl+C." in capsys.readouterr().out


def test_ctrl_c_con_resta_aperto_lascia_la_finestra(main_finto, monkeypatch):
    liberati = []
    monkeypatch.setattr(avvio, "libera_alla_chiusura", lambda memoria, **kw: liberati.append(memoria) or [])

    def run_interrotto(self):
        raise KeyboardInterrupt
    monkeypatch.setattr(avvio.uvicorn.Server, "run", run_interrotto)
    b = Browser()
    main_finto["sessione"].registra_processo(b)        # senza abilita(): non è registrata
    avvio.main(["--resta-aperto"])
    assert b.terminato == 0 and liberati == [None]


def test_secondo_ctrl_c_durante_la_chiusura_della_finestra_non_blocca(main_finto, monkeypatch):
    liberati = []
    monkeypatch.setattr(avvio, "libera_alla_chiusura", lambda memoria, **kw: liberati.append(memoria) or [])

    def run_interrotto(self):
        main_finto["aperture"][0][1]["al_avvio"](Browser())
        raise KeyboardInterrupt
    monkeypatch.setattr(avvio.uvicorn.Server, "run", run_interrotto)

    def secondo_ctrl_c(self):
        raise KeyboardInterrupt
    monkeypatch.setattr(Sessione, "chiudi_finestra", secondo_ctrl_c)
    avvio.main([])
    assert liberati == [None]


def test_ctrl_c_vero_su_un_processo_verice_esce_con_codice_zero_senza_traceback(tmp_path):
    """Prova reale: `python -m verice --non-aprire` con l'uvicorn (e l'uvloop, se c'è) installati, SIGINT come
    Ctrl+C nel terminale. Riproduce il traceback di __main__.py visto dal vivo il 14/12."""
    import urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    radice = Path(__file__).resolve().parents[1]
    env = {**os.environ, "VERICE_DATI": str(tmp_path / "dati"), "PYTHONUNBUFFERED": "1"}
    p = subprocess.Popen([sys.executable, "-m", "verice", "--non-aprire", "--porta", str(porta)],
                         cwd=radice / "src", env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(150):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{porta}/", timeout=0.5)
                break
            except OSError:
                time.sleep(0.1)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
    assert "Traceback" not in err and "KeyboardInterrupt" not in err, err
    assert p.returncode == 0 and "Verice si ferma: Ctrl+C." in out


def test_ferma_server_come_ctrl_c():
    class S:
        should_exit = False
    righe = []
    avvio.ferma_server(S, "finestra chiusa", stampa=righe.append)
    assert S.should_exit is True and righe == ["Verice si ferma: finestra chiusa."]


# ── rotte: registrazione con l'header, beacon senza ───────────────────────────

def _client(tmp_path):
    finto = [motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])]
    app = crea_app(tmp_path, scopri_motori=lambda: finto, docker=False)
    return app, TestClient(app, base_url=URL)


def _beacon(c, pid, origine=URL, **extra):
    h = {"content-type": "text/plain;charset=UTF-8"} | ({"origin": origine} if origine else {}) | extra
    return c.post("/api/sessione/chiusura", content=f'{{"id": "{pid}"}}', headers=h)


def test_rotte_della_sessione_e_flusso_completo(tmp_path):
    app, c = _client(tmp_path)
    s = app.state.sessione
    s.grazia, s._timer_di, s.attesa_figlio = 3.0, Timer, 0.1
    spenti, b = [], Browser()
    # La registrazione è una normale /api/: vuole l'header dell'app.
    assert c.post("/api/sessione/attiva", json={"id": P1}).status_code == 403
    r = c.post("/api/sessione/attiva", json={"id": P1}, headers={"X-Verice": "1"})
    assert r.status_code == 200 and r.json() == {"auto_chiusura": False}            # nessuna finestra propria
    assert c.post("/api/sessione/attiva", json={"id": "x"}, headers={"X-Verice": "1"}).status_code == 400
    # Senza auto-chiusura il beacon si accetta ma non spegne nulla.
    assert _beacon(c, P1).status_code == 204 and Timer.creati == []
    s.abilita(spenti.append)
    s.registra_processo(b)
    assert c.post("/api/sessione/attiva", json={"id": P1}, headers={"X-Verice": "1"}).json() == {"auto_chiusura": True}
    # Ricaricamento: chiusura della vecchia pagina, registrazione della nuova entro la grazia.
    assert _beacon(c, P1).status_code == 204 and s.stato()["in_grazia"]
    c.post("/api/sessione/attiva", json={"id": P2}, headers={"X-Verice": "1"})
    Timer.creati[-1].scadi()
    assert spenti == [] and b.terminato == 0
    # Chiusura vera: dopo la grazia il browser avviato da Verice si chiude e il server si ferma.
    assert _beacon(c, P2).status_code == 204
    Timer.creati[-1].scadi()
    assert spenti == ["finestra chiusa"] and b.terminato == 1


@pytest.mark.parametrize("origine,extra,stato", [
    (None, {}, 403),                                            # niente Origin: non è un beacon della pagina
    ("http://127.0.0.1:9999", {}, 403),                         # un'altra porta locale
    ("https://evil.example", {}, 403),                          # un altro sito
    (URL, {"sec-fetch-site": "cross-site"}, 403),
    (URL, {}, 404),                                             # identificativo mai registrato
])
def test_beacon_rifiutato_se_non_viene_dalla_pagina_di_studio(tmp_path, origine, extra, stato):
    app, c = _client(tmp_path)
    s = app.state.sessione
    s._timer_di = Timer
    s.abilita(lambda m: pytest.fail("non deve spegnere"))
    s.registra_processo(Browser())
    assert _beacon(c, P1, origine, **extra).status_code == stato
    assert Timer.creati == []


def test_beacon_troppo_grande_o_malformato(tmp_path):
    _, c = _client(tmp_path)
    h = {"origin": URL, "content-type": "text/plain"}
    assert c.post("/api/sessione/chiusura", content="x" * 2000, headers=h).status_code == 413
    assert c.post("/api/sessione/chiusura", content="non json", headers=h).status_code == 400


def test_la_pagina_si_registra_e_manda_il_beacon_su_pagehide():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "src/verice/static/verice.js").read_text(encoding="utf-8")
    assert 'window.addEventListener("pagehide"' in js and 'navigator.sendBeacon("/api/sessione/chiusura"' in js
    assert 'api("/api/sessione/attiva"' in js and "e.persisted" in js
