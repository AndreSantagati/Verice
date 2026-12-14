"""
Avvio di Verice in una finestra dedicata («modalità app» di un browser Chromium già installato),
con ripiego sul browser predefinito, e identità visiva locale (icona SVG e manifest).

Tutto simulato: nessuna finestra vera, nessun browser cercato sul disco reale. Le funzioni di
__main__ ricevono sistema, variabili d'ambiente, `esiste`/`which` e `popen` come argomenti.
"""
import json
import os
import re
import socket
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from verice import __main__ as avvio
from verice import motori
from verice.server import crea_app
from verice.sessione import Sessione

URL = "http://127.0.0.1:7870"

MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
MAC_BRAVE = "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
MAC_EDGE = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
MAC_CHROMIUM = "/Applications/Chromium.app/Contents/MacOS/Chromium"

ENV_WIN = {"ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": r"C:\Program Files (x86)",
           "LOCALAPPDATA": r"C:\Users\utente\AppData\Local"}
WIN_EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
WIN_CHROME_UTENTE = r"C:\Users\utente\AppData\Local\Google\Chrome\Application\chrome.exe"


def _esiste(*percorsi):
    insieme = set(percorsi)
    return lambda p: p in insieme


def _which(**nomi):
    return lambda n: nomi.get(n)


class _Processo:
    """Processo finto: `codice` None = ancora vivo allo scadere dell'attesa."""

    def __init__(self, codice=None):
        self.codice = codice

    def wait(self, timeout=None):
        if self.codice is None:
            raise subprocess.TimeoutExpired("browser", timeout)
        return self.codice


class _Popen:
    def __init__(self, processo=None, rompi=()):
        self.chiamate, self.processo, self.rompi = [], processo or _Processo(), rompi

    def __call__(self, argomenti, **kw):
        self.chiamate.append((argomenti, kw))
        if any(r in argomenti[0] for r in self.rompi):
            raise FileNotFoundError(argomenti[0])
        return self.processo


# ---------- ricerca del motore Chromium ----------

def test_macos_preferisce_chrome_poi_brave_edge_chromium():
    tutti = (MAC_CHROME, MAC_BRAVE, MAC_EDGE, MAC_CHROMIUM)
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(*tutti), which=_which()) == MAC_CHROME
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(*tutti[1:]), which=_which()) == MAC_BRAVE
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(MAC_EDGE, MAC_CHROMIUM), which=_which()) == MAC_EDGE
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(MAC_CHROMIUM), which=_which()) == MAC_CHROMIUM
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(), which=_which()) is None


def test_macos_trova_anche_le_app_installate_nella_cartella_utente():
    casa = Path("/Users/utente")
    personale = str(casa / "Applications" / "Brave Browser.app" / "Contents" / "MacOS" / "Brave Browser")
    assert avvio.trova_chromium("Darwin", {}, esiste=_esiste(personale), which=_which(), casa=casa) == personale


def test_windows_preferisce_edge_di_serie_e_usa_le_variabili_d_ambiente():
    assert avvio.trova_chromium("Windows", ENV_WIN, esiste=_esiste(WIN_EDGE, WIN_CHROME_UTENTE),
                                which=_which()) == WIN_EDGE
    assert avvio.trova_chromium("Windows", ENV_WIN, esiste=_esiste(WIN_CHROME_UTENTE), which=_which()) \
        == WIN_CHROME_UTENTE
    # Senza le variabili nessun percorso inventato; resta il PATH.
    assert avvio.trova_chromium("Windows", {}, esiste=_esiste(WIN_EDGE), which=_which()) is None
    assert avvio.trova_chromium("Windows", {}, esiste=_esiste(), which=_which(msedge=r"D:\edge\msedge.exe")) \
        == r"D:\edge\msedge.exe"


def test_linux_cerca_nel_path_in_ordine_e_salta_gli_snap():
    assert avvio.trova_chromium("Linux", {}, esiste=_esiste(), which=_which(
        chromium="/usr/bin/chromium", **{"google-chrome": "/usr/bin/google-chrome"})) == "/usr/bin/google-chrome"
    assert avvio.trova_chromium("Linux", {}, esiste=_esiste(), which=_which(
        **{"brave-browser": "/usr/bin/brave-browser"})) == "/usr/bin/brave-browser"
    # Il Chromium di snap non può scrivere il profilo in ~/.local/share: si passa al successivo.
    assert avvio.trova_chromium("Linux", {}, esiste=_esiste(), which=_which(
        chromium="/snap/bin/chromium", **{"microsoft-edge": "/usr/bin/microsoft-edge"}),
        reale=lambda p: p) == "/usr/bin/microsoft-edge"
    assert avvio.trova_chromium("Linux", {}, esiste=_esiste(), which=_which(chromium="/snap/bin/chromium"),
                                reale=lambda p: p) is None


# ---------- comando ----------

def test_comando_finestra_app(tmp_path):
    profilo = tmp_path / "finestra_app"
    cmd = avvio.comando_finestra_app(MAC_CHROME, URL, profilo, "Darwin")
    assert cmd[0] == MAC_CHROME
    assert f"--app={URL}" in cmd and "--window-size=1280,860" in cmd
    assert f"--user-data-dir={profilo}" in cmd
    assert {"--no-first-run", "--no-default-browser-check"} <= set(cmd)
    # Un solo indirizzo, quello di --app: nessuna scheda in più.
    assert [a for a in cmd[1:] if not a.startswith("--")] == []
    assert not any(a.startswith("--class") for a in cmd)
    assert "--class=Verice" in avvio.comando_finestra_app("/usr/bin/chromium", URL, profilo, "Linux")


# ---------- apertura: finestra app e ripieghi ----------

def test_apre_la_finestra_app_con_profilo_isolato(tmp_path):
    p = _Popen()
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert len(p.chiamate) == 1
    argomenti, kw = p.chiamate[0]
    assert argomenti[0] == MAC_EDGE and f"--app={URL}" in argomenti
    assert (tmp_path / "finestra_app").is_dir()
    assert f"--user-data-dir={tmp_path / 'finestra_app'}" in argomenti
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL


def test_senza_chromium_ripiega_sul_browser_predefinito(tmp_path):
    p = _Popen()
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=tmp_path, trova=lambda s, e: None)
    assert [c[0] for c in p.chiamate] == [["open", URL]]
    assert not (tmp_path / "finestra_app").exists()


def test_lancio_che_fallisce_ripiega_sul_browser_predefinito(tmp_path):
    p = _Popen(rompi=("Edge",))
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert [c[0][0] for c in p.chiamate] == [MAC_EDGE, "open"]


def test_browser_che_esce_subito_con_errore_ripiega(tmp_path):
    p = _Popen(processo=_Processo(codice=1))
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert [c[0][0] for c in p.chiamate] == [MAC_EDGE, "open"]


def test_browser_che_passa_la_finestra_a_un_istanza_aperta_non_ripiega(tmp_path):
    # Secondo avvio di Verice con la finestra già aperta: Chromium consegna l'indirizzo all'istanza
    # che usa lo stesso profilo ed esce con 0. Non è un errore: niente scheda in più.
    p = _Popen(processo=_Processo(codice=0))
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert [c[0][0] for c in p.chiamate] == [MAC_EDGE]


@pytest.mark.parametrize("sistema", ["Darwin", "Windows"])
def test_finestra_gia_aperta_uscita_rapida_con_qualsiasi_codice_non_ripiega(tmp_path, sistema):
    # Il codice d'uscita della consegna a un'istanza aperta non è documentato: conta il lock del profilo,
    # presente prima del lancio e di un browser vivo (SingletonLock → «<computer>-<pid vivo>» su macOS e
    # Linux; su Windows un lockfile che non si può cancellare: qui una cartella con quel nome).
    profilo = tmp_path / "finestra_app"
    profilo.mkdir()
    if sistema == "Windows":
        (profilo / "lockfile").mkdir()
    else:
        os.symlink(f"{socket.gethostname()}-{os.getpid()}", profilo / "SingletonLock")
    p = _Popen(processo=_Processo(codice=21))
    assert avvio.apri_finestra(URL, sistema=sistema, env={"ProgramFiles": "C:\\P"}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert [c[0][0] for c in p.chiamate] == [MAC_EDGE]


def test_profilo_non_creabile_ripiega(tmp_path):
    bloccato = tmp_path / "file"
    bloccato.write_text("non una cartella")
    p = _Popen()
    assert avvio.apri_finestra(URL, sistema="Darwin", env={}, popen=p, cartella=bloccato,
                               trova=lambda s, e: MAC_EDGE, attesa=0.01)
    assert [c[0][0] for c in p.chiamate] == ["open"]


def test_windows_processo_staccato_dalla_console(tmp_path):
    p = _Popen()
    assert avvio.apri_finestra(URL, sistema="Windows", env=ENV_WIN, popen=p, cartella=tmp_path,
                               trova=lambda s, e: WIN_EDGE, attesa=0.01)
    argomenti, kw = p.chiamate[0]
    assert argomenti[0] == WIN_EDGE and "start_new_session" not in kw
    assert kw["creationflags"] == avvio.STACCATO_WINDOWS


def test_linux_senza_schermo_non_cerca_finestre_e_stampa_l_indirizzo(tmp_path, capsys):
    p = _Popen()
    assert not avvio.apri_finestra(URL, sistema="Linux", env={}, popen=p, cartella=tmp_path,
                                   trova=lambda s, e: pytest.fail("niente finestra senza schermo"))
    assert p.chiamate == [] and URL in capsys.readouterr().out


def test_linux_grafico_apre_la_finestra_in_una_sessione_nuova(tmp_path):
    p = _Popen()
    assert avvio.apri_finestra(URL, sistema="Linux", env={"DISPLAY": ":0"}, popen=p, cartella=tmp_path,
                               trova=lambda s, e: "/usr/bin/chromium", attesa=0.01)
    argomenti, kw = p.chiamate[0]
    assert argomenti[0] == "/usr/bin/chromium" and kw["start_new_session"] is True


def test_indirizzo_non_locale_mai_in_finestra_app(tmp_path):
    p = _Popen()
    avvio.apri_finestra("http://evil.example:7870", sistema="Darwin", env={}, popen=p, cartella=tmp_path,
                        trova=lambda s, e: pytest.fail("solo indirizzi locali in finestra app"))
    assert [c[0][0] for c in p.chiamate] == ["open"]


# ---------- opzioni da riga di comando ----------

@pytest.fixture
def avvio_finto(monkeypatch):
    """main() senza server vero: registra quale apertura parte (il timer chiama subito)."""
    aperture = []

    class Timer:
        def __init__(self, ritardo, funzione, args=(), kwargs=None):
            self.funzione, self.args, self.kwargs, self.daemon = funzione, args, kwargs or {}, False

        def start(self):
            aperture.append((self.funzione.__name__, self.args))
            aperture_kw.append(self.kwargs)

    class App:
        class state:
            memoria = None
            sessione = Sessione()

    class Server:
        def __init__(self, config):
            self.config, self.should_exit = config, False
            server.append(self)

        def run(self):
            pass

    aperture_kw, server = [], []
    monkeypatch.setattr(avvio.threading, "Timer", Timer)
    monkeypatch.setattr(avvio, "crea_app", lambda: App)
    monkeypatch.setattr(avvio.uvicorn, "Server", Server)
    monkeypatch.setattr(avvio.uvicorn, "run", lambda *a, **kw: pytest.fail("uvicorn.Server, non uvicorn.run"))
    monkeypatch.setattr(avvio, "libera_alla_chiusura", lambda *a, **kw: [])
    monkeypatch.setattr(avvio.atexit, "register", lambda *a, **kw: None)
    monkeypatch.setattr(avvio, "porta_libera", lambda p: p)
    return aperture


def test_di_default_apre_la_finestra_app(avvio_finto):
    avvio.main([])
    assert avvio_finto == [("apri_finestra", (URL,))]


def test_flag_browser_apre_una_scheda_normale(avvio_finto):
    avvio.main(["--browser"])
    assert avvio_finto == [("apri_browser", (URL,))]


@pytest.mark.parametrize("flag", ["--non-aprire", "--no-browser"])
def test_flag_per_non_aprire_nulla(avvio_finto, flag):
    avvio.main([flag, "--porta", "7871"])
    assert avvio_finto == []


def test_browser_e_non_aprire_insieme_sono_un_errore(avvio_finto, capsys):
    with pytest.raises(SystemExit):
        avvio.main(["--browser", "--non-aprire"])
    assert avvio_finto == []


# ---------- icona e manifest, solo locali ----------

def _client(tmp_path):
    finto = [motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])]
    return TestClient(crea_app(tmp_path, scopri_motori=lambda: finto, docker=False), base_url=URL)


def test_icona_svg_locale_senza_script_ne_riferimenti_esterni(tmp_path):
    r = _client(tmp_path).get("/static/icona.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert r.headers["x-content-type-options"] == "nosniff"
    svg = r.text
    assert svg.lstrip().startswith("<svg") and "</svg>" in svg
    # Unico URL ammesso: lo spazio dei nomi SVG, che non si scarica.
    assert re.findall(r"https?://[^\s\"']+", svg) == ["http://www.w3.org/2000/svg"]
    assert not re.search(r"<script|\bon\w+\s*=|href|<foreignObject|<image|url\(", svg, re.I)


def test_manifest_locale_standalone(tmp_path):
    r = _client(tmp_path).get("/static/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = json.loads(r.text)
    assert m["name"] == "Verice" and m["display"] == "standalone"
    assert m["start_url"] == "/" and m["scope"] == "/"
    assert re.fullmatch(r"#[0-9a-f]{6}", m["theme_color"]) and re.fullmatch(r"#[0-9a-f]{6}", m["background_color"])
    assert m["icons"] == [{"src": "/static/icona.svg", "sizes": "any", "type": "image/svg+xml"}]
    assert "http" not in r.text and "//" not in r.text


def test_pagina_collega_icona_manifest_e_colore(tmp_path):
    c = _client(tmp_path)
    html = c.get("/").text
    assert '<link rel="icon" href="/static/icona.svg" type="image/svg+xml">' in html
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in html
    tema = json.loads(c.get("/static/manifest.webmanifest").text)["theme_color"]
    assert f'<meta name="theme-color" content="{tema}">' in html
