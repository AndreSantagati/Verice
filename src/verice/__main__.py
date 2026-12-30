"""
Avvio: `python -m verice` dalla cartella src/ (i lanciatori avvia_verice.* lo fanno da soli).

Opzioni: --porta N (default 7870); --browser (apre una scheda del browser predefinito invece della
finestra dedicata); --non-aprire o --no-browser (non apre nulla, stampa solo l'indirizzo); --resta-aperto
(Verice resta acceso anche dopo la chiusura della finestra dedicata).

Finestra dedicata: se sul sistema c'è un browser Chromium (Chrome, Edge, Brave, Chromium) Verice si
apre in «modalità app» (`--app=`), senza barre né schede, con un profilo suo in
<cartella dati>/finestra_app: niente estensioni, schede o dati del browser personale. Senza Chromium,
o se il lancio fallisce, si ripiega sul browser predefinito; l'avvio non fallisce mai per questo.

Chiudere la finestra dedicata chiude Verice (`sessione.py`): Verice sorveglia il processo del browser che ha
avviato (Cmd+Q su macOS, × o Alt+F4 su Windows e Linux) e la pagina segnala la propria chiusura (il pallino
rosso su macOS, dove il browser resta vuoto nel Dock); dopo una grazia di 3 secondi senza pagine aperte
chiude quel browser e ferma uvicorn con ordine. Mai con --browser, --non-aprire/--no-browser o --resta-aperto,
né quando la finestra non è sua (ripiego sul browser, passaggio a una finestra già aperta).

Alla chiusura (Ctrl+C, SIGTERM, uscita normale) Verice chiude la finestra dedicata che ha aperto lui (se
l'auto-chiusura è attiva) e toglie dalla memoria i modelli che ha usato su Ollama, con un tetto di pochi
secondi: l'uscita resta immediata anche con Ollama spento. Ctrl+C esce senza traceback, con codice 0.
"""
import argparse
import atexit
import logging
import ntpath
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .locale import cartella_dati, e_locale
from .server import crea_app

HOST = "127.0.0.1"   # solo loopback: l'app non è raggiungibile da altre macchine


def porta_libera(preferita: int) -> int:
    # bind e non connect: su Windows connect verso una porta chiusa attende 1-2 s, e le
    # porte riservate (Hyper-V/WSL) sembrerebbero libere (rilievo di Gemini del 4/12).
    for porta in range(preferita, preferita + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((HOST, porta))
            except OSError:
                continue
            return porta
    raise SystemExit(f"Nessuna porta libera fra {preferita} e {preferita + 19}.")


def apri_browser(url: str, sistema: str | None = None, env=None, popen=subprocess.Popen) -> bool:
    """Apre il browser senza mai bloccare l'avvio. macOS: `open`; Linux: `xdg-open` solo se c'è
    una sessione grafica (DISPLAY o WAYLAND_DISPLAY), altrimenti (server, SSH) stampa l'indirizzo;
    Windows: webbrowser. Restituisce True se un browser è stato chiesto al sistema."""
    sistema = sistema or platform.system()
    env = os.environ if env is None else env
    try:
        if sistema == "Darwin":
            popen(["open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL)
            return True
        if sistema == "Linux":
            if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
                print(f"Nessuno schermo grafico rilevato: apri {url} in un browser.")
                if env.get("SSH_CONNECTION"):
                    porta = url.rsplit(":", 1)[-1]
                    print(f"Da un altro computer via SSH: ssh -L {porta}:127.0.0.1:{porta} "
                          f"utente@questo-computer, poi apri {url} lì.")
                return False
            if shutil.which("xdg-open"):
                # sessione nuova e output scartato: i messaggi del browser non sporcano il terminale
                popen(["xdg-open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, start_new_session=True)
                return True
        if webbrowser.open(url):
            return True
    except OSError:
        pass
    print(f"Non riesco ad aprire il browser da solo: apri {url}")
    return False


# ---------- finestra dedicata («modalità app» di un browser Chromium già installato) ----------

# Ordine di preferenza per sistema. macOS: app in /Applications o in ~/Applications.
_APP_MACOS = (("Google Chrome.app", "Google Chrome"), ("Brave Browser.app", "Brave Browser"),
              ("Microsoft Edge.app", "Microsoft Edge"), ("Chromium.app", "Chromium"))
# Windows: Edge c'è di serie su Windows 10 e 11 e si installa sotto Program Files (x86).
_APP_WINDOWS = ((r"Microsoft\Edge\Application", "msedge.exe"), (r"Google\Chrome\Application", "chrome.exe"),
                (r"BraveSoftware\Brave-Browser\Application", "brave.exe"))
_BASI_WINDOWS = ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
_NOMI_PATH_WINDOWS = ("msedge", "chrome", "brave")
_NOMI_LINUX = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
               "microsoft-edge-stable", "brave-browser")
DIMENSIONE_FINESTRA = "1280,860"
# Windows: il browser non deve legarsi alla console di Verice (chiudere il terminale non lo chiude).
STACCATO_WINDOWS = 0x00000200 | 0x00000008          # CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
# Segni che Chromium lascia nel profilo mentre è aperto. macOS e Linux: tre collegamenti simbolici, il primo
# punta a «<nome del computer>-<pid>»; Windows: «lockfile», tenuto aperto in esclusiva dal browser.
_SINGLETON = ("SingletonLock", "SingletonCookie", "SingletonSocket")
_LOCKFILE_WINDOWS = "lockfile"
ATTESA_AVVIO = 1.5      # secondi per accorgersi di un browser che esce subito con un errore


def _pid_vivo_windows(pid: int) -> bool:
    """Su Windows il segnale 0 è CTRL_C_EVENT: `os.kill(pid, 0)` manderebbe un vero Ctrl+C. Si chiede al sistema."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    processo = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not processo:
        return ctypes.get_last_error() != 87              # ERROR_INVALID_PARAMETER: non c'è; altro: prudenza
    try:
        codice = wintypes.DWORD()
        return not k.GetExitCodeProcess(processo, ctypes.byref(codice)) or codice.value == 259      # STILL_ACTIVE
    finally:
        k.CloseHandle(processo)


def _pid_vivo(pid: int) -> bool:
    """Il processo `pid` esiste su questo computer (segnale 0: non lo tocca). Nel dubbio: vivo."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _pid_vivo_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:          # PermissionError: esiste ma è di un altro utente; altro: prudenza
        return True
    return True


def stato_profilo(profilo: Path, sistema: str, vivo=_pid_vivo, rimuovi=os.unlink) -> str:
    """Il profilo della finestra è «libero», «aperto» (un browser lo sta usando: il lancio passerà l'indirizzo
    a quella finestra) o «ripulito» (c'era il lock di un browser chiuso male, ed è stato tolto).

    Un lock stantio non va preso per una finestra aperta: Chromium lo riprende da solo e apre la finestra, ma
    Verice non registrerebbe il processo e l'auto-chiusura resterebbe spenta (prova dal vivo del 14/12, profilo
    copiato da una cartella dati vecchia). Si toglie solo ciò che è sicuramente stantio: su macOS e Linux i
    collegamenti simbolici di un PID che non esiste più (il profilo vive sul disco locale: il nome del computer
    nel lock può cambiare con la rete e non conta); su Windows il lockfile, che si cancella solo se nessun
    browser lo tiene aperto. Tutto il resto (file veri, formati sconosciuti) resta com'è e vale «aperto»."""
    if sistema == "Windows":
        lock = profilo / _LOCKFILE_WINDOWS
        if not os.path.lexists(lock):
            return "libero"
        try:
            rimuovi(lock)
        except OSError:
            return "aperto"
        return "ripulito"
    lock = profilo / _SINGLETON[0]
    if not os.path.lexists(lock):
        return "libero"
    if not os.path.islink(lock):
        return "aperto"
    try:
        destinazione = os.readlink(lock)
    except OSError:
        return "aperto"
    _, trattino, pid = destinazione.rpartition("-")
    if not trattino or not pid.isdigit() or vivo(int(pid)):
        return "aperto"
    try:
        for nome in _SINGLETON:
            if os.path.islink(profilo / nome):      # solo collegamenti: mai file veri né cartelle
                rimuovi(profilo / nome)
    except OSError:
        logging.getLogger(__name__).warning("lock stantio del profilo non rimovibile: %s", lock, exc_info=True)
        return "aperto"
    return "ripulito"


def _da_snap(percorso: str, reale) -> bool:
    """Il Chromium di snap è confinato e non può scrivere il profilo in una cartella nascosta della home
    (~/.local/share): mostrerebbe un errore invece della finestra."""
    vero = reale(percorso)
    return percorso.startswith("/snap/") or vero.startswith("/snap/") or os.path.basename(vero) == "snap"


def trova_chromium(sistema: str, env, esiste=os.path.isfile, which=shutil.which, casa: Path | None = None,
                   reale=os.path.realpath) -> str | None:
    """L'eseguibile del primo browser Chromium installato, o None. Solo percorsi noti e PATH: nessun
    registro, nessuna rete. `esiste`, `which`, `casa` e `reale` si sostituiscono nei test."""
    if sistema == "Darwin":
        basi = (Path("/Applications"), (casa or Path.home()) / "Applications")
        for app, binario in _APP_MACOS:
            for base in basi:
                p = str(base / app / "Contents" / "MacOS" / binario)
                if esiste(p):
                    return p
        return None
    if sistema == "Windows":
        for sotto, exe in _APP_WINDOWS:
            for var in _BASI_WINDOWS:
                if env.get(var):
                    p = ntpath.join(env[var], sotto, exe)
                    if esiste(p):
                        return p
        return next((p for p in map(which, _NOMI_PATH_WINDOWS) if p), None)
    for nome in _NOMI_LINUX:
        p = which(nome)
        if p and not _da_snap(p, reale):
            return p
    return None


def comando_finestra_app(eseguibile: str, url: str, profilo: Path, sistema: str) -> list[str]:
    """Riga di comando della finestra dedicata: una sola finestra su `url`, profilo isolato, nessuna
    procedura di primo avvio, nessun traffico di fondo del browser (aggiornamenti dei componenti,
    sincronizzazione) per una pagina che vive sul loopback."""
    cmd = [eseguibile, f"--app={url}", f"--window-size={DIMENSIONE_FINESTRA}", f"--user-data-dir={profilo}",
           "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-sync"]
    if sistema == "Linux":
        cmd.append("--class=Verice")       # WM_CLASS: icona e gruppo propri nella barra delle applicazioni
    return cmd


def _sorveglia(processo, al_termine) -> None:
    """Nel suo thread: aspetta che il browser della finestra esca, poi lo dice (Cmd+Q, ×, Alt+F4)."""
    try:
        processo.wait()
    except Exception:  # noqa: BLE001 — senza sorveglianza resta il segnale della pagina
        logging.getLogger(__name__).warning("sorveglianza della finestra interrotta", exc_info=True)
        return
    al_termine()


def _lancia_finestra_app(url: str, sistema: str, env, popen, cartella, trova, attesa: float,
                         al_avvio=None, al_termine=None) -> bool:
    eseguibile = (trova or trova_chromium)(sistema, env)
    if not eseguibile:
        return False
    profilo = Path(cartella if cartella is not None else cartella_dati()) / "finestra_app"
    try:
        profilo.mkdir(parents=True, exist_ok=True)
    except OSError:
        logging.getLogger(__name__).warning("profilo della finestra non creabile: %s", profilo, exc_info=True)
        return False
    stato = stato_profilo(profilo, sistema)
    if stato == "ripulito":
        print("Nel profilo della finestra c'era un blocco rimasto da una chiusura brusca del browser: l'ho tolto.")
    gia_aperta = stato == "aperto"
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sistema == "Windows":
        kw["creationflags"] = STACCATO_WINDOWS
    else:
        kw["start_new_session"] = True          # Ctrl+C nel terminale ferma Verice, non la finestra
    try:
        processo = popen(comando_finestra_app(eseguibile, url, profilo, sistema), **kw)
    except OSError:
        logging.getLogger(__name__).warning("finestra dedicata non avviata con %s", eseguibile, exc_info=True)
        return False
    if gia_aperta or processo is None:
        # Con la finestra già aperta Chromium consegna l'indirizzo all'istanza che usa il profilo ed
        # esce subito, con un codice che non è documentato: non è un errore.
        return True
    try:
        codice = processo.wait(timeout=attesa)
    except subprocess.TimeoutExpired:
        # Vivo: la finestra c'è, ed è di questo Verice (non un passaggio a un'istanza già aperta).
        if al_avvio is not None:
            al_avvio(processo)
        if al_termine is not None:
            threading.Thread(target=_sorveglia, args=(processo, al_termine), daemon=True,
                             name="sorveglia-finestra").start()
        return True
    return codice == 0


def apri_finestra(url: str, sistema: str | None = None, env=None, popen=subprocess.Popen, cartella=None,
                  trova=None, attesa: float = ATTESA_AVVIO, al_avvio=None, al_termine=None) -> bool:
    """Apre Verice in una finestra dedicata di un browser Chromium già installato; se non c'è, se il
    lancio fallisce o se il browser esce subito con un errore, ripiega su apri_browser (scheda del
    browser predefinito). Mai un'eccezione: l'avvio di Verice non dipende dalla finestra. Solo per
    indirizzi locali; su Linux solo con una sessione grafica (altrimenti apri_browser stampa l'indirizzo).
    Con la finestra davvero aperta da qui: `al_avvio(processo)` e, quando il browser esce, `al_termine()`."""
    sistema = sistema or platform.system()
    env = os.environ if env is None else env
    grafico = sistema != "Linux" or env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
    if e_locale(url) and grafico:
        try:
            if _lancia_finestra_app(url, sistema, env, popen, cartella, trova, attesa, al_avvio, al_termine):
                return True
        except Exception:  # noqa: BLE001 — qualunque problema della finestra porta al ripiego, mai a un crash
            logging.getLogger(__name__).warning("finestra dedicata non disponibile", exc_info=True)
    return apri_browser(url, sistema, env, popen)


def libera_alla_chiusura(memoria, timeout: float = 2.5, stampa=print) -> list[dict]:
    """Scarica i modelli usati in questa sessione (MemoriaSessione.scarica_usati: una volta sola,
    quindi sicura da chiamare sia dopo uvicorn sia da atexit)."""
    try:
        esiti = memoria.scarica_usati(timeout=timeout)
    except KeyboardInterrupt:
        # Un secondo Ctrl+C mentre si aspetta Ollama: si esce subito, senza traccia d'errore.
        # I thread dello scarico sono daemon (motori.scarica_tutti) e non trattengono il processo.
        return []
    except Exception:  # noqa: BLE001 — alla chiusura nessun errore deve bloccare l'uscita
        logging.getLogger(__name__).warning("memoria dei modelli non liberata alla chiusura", exc_info=True)
        return []
    liberati = [e["modello"] for e in esiti if e.get("ok")]
    if liberati:
        stampa(f"Memoria liberata: {', '.join(liberati)}.")
    return esiti


def chiudi_alla_fine(stato) -> None:
    """Dopo uvicorn, comunque sia finito (Ctrl+C compreso): chiude la Finestra App che Verice ha aperto, se è
    ancora aperta (con --resta-aperto non è registrata e resta), poi scarica i modelli usati da Ollama.
    Un secondo Ctrl+C durante la chiusura della finestra non salta lo scarico."""
    sessione = getattr(stato, "sessione", None)
    if getattr(stato, "sottofondo", None) is not None:
        stato.sottofondo.chiudi()               # prima dello scarico: non deve ricaricare un modello
    try:
        if sessione is not None:
            sessione.chiudi_finestra()
    except KeyboardInterrupt:
        pass
    libera_alla_chiusura(stato.memoria)


def auto_chiusura(args) -> bool:
    """Lo spegnimento alla chiusura della finestra vale solo per la finestra dedicata e senza --resta-aperto."""
    return not (args.browser or args.non_aprire or args.resta_aperto)


def ferma_server(server, motivo: str, stampa=print) -> None:
    """Chiusura ordinata di uvicorn da un altro thread: come Ctrl+C, poi lo scarico dei modelli."""
    stampa(f"Verice si ferma: {motivo}.")
    server.should_exit = True


NOMI_PACCHETTI = {"security": "sicurezza"}          # English names accepted by --packs


def pacchetti_da_opzione(testo: str) -> set[str]:
    """«security», «all» or «none», also comma-separated: the ids of the optional packs to switch on."""
    from .vestiti import PACCHETTI_OPZIONALI

    voci = {NOMI_PACCHETTI.get(v, v) for v in (x.strip().lower() for x in testo.split(",")) if v}
    if voci == {"all"}:
        return set(PACCHETTI_OPZIONALI)
    if voci == {"none"}:
        return set()
    if not voci or voci - set(PACCHETTI_OPZIONALI):
        raise argparse.ArgumentTypeError(f"choose all, none or: {', '.join(NOMI_PACCHETTI)}")
    return voci


def main(argv=None):
    from . import mcp_server

    a = argparse.ArgumentParser(prog="verice", description="Verice, local epistemic verification workbench")
    a.add_argument("--porta", type=int, default=7870)
    a.add_argument("--mcp", action="store_true",
                   help="run local Model Context Protocol (MCP) server over stdio and exit")
    apertura = a.add_mutually_exclusive_group()
    apertura.add_argument("--browser", action="store_true",
                          help="apri in una scheda del browser predefinito invece che in una finestra dedicata")
    apertura.add_argument("--non-aprire", "--no-browser", dest="non_aprire", action="store_true",
                          help="non aprire nulla: stampa solo l'indirizzo")
    a.add_argument("--resta-aperto", action="store_true",
                   help="resta acceso anche dopo la chiusura della finestra dedicata (Ctrl+C per fermare)")
    a.add_argument("--packs", type=pacchetti_da_opzione, metavar="LIST",
                   help="choose the optional packs and remember them: security, all or none")
    mcp_server.add_allow_folder_option(a)
    args = a.parse_args(argv)
    if args.allow_folder and not args.mcp:
        a.error("--allow-folder needs --mcp")
    if args.packs is not None and args.mcp:
        a.error("--packs cannot be used with --mcp")
    if args.mcp:
        return mcp_server.run_stdio_server(allowed_folders=args.allow_folder)
    porta = porta_libera(args.porta)
    url = f"http://{HOST}:{porta}"
    print(f"Verice su {url}  (Ctrl+C per fermare)")
    app = crea_app()
    if args.packs is not None:
        from .vestiti import PACCHETTI_OPZIONALI
        app.state.impostazioni.scegli_pacchetti(args.packs, PACCHETTI_OPZIONALI)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=porta, log_level="warning"))
    if not args.non_aprire:
        kw = {}
        if not args.browser and auto_chiusura(args):
            sessione = app.state.sessione
            sessione.abilita(lambda motivo: ferma_server(server, motivo))

            def al_avvio(processo):
                sessione.registra_processo(processo)
                print("Chiudendo la finestra si chiude anche Verice (--resta-aperto per tenerlo acceso).")
            kw = {"al_avvio": al_avvio, "al_termine": sessione.processo_terminato}
        apri = threading.Timer(1.2, apri_browser if args.browser else apri_finestra, args=(url,), kwargs=kw)
        apri.daemon = True      # se uvicorn fallisce subito, niente browser su una porta morta
        apri.start()
    # uvicorn gestisce Ctrl+C e SIGTERM con una chiusura ordinata e poi torna qui; atexit copre
    # le altre uscite dell'interprete. Chiudere la finestra del terminale su Windows termina il
    # processo senza nessuno dei due: lì vale il tempo di inattività (keep_alive).
    atexit.register(libera_alla_chiusura, app.state.memoria)
    try:
        server.run()
    except KeyboardInterrupt:
        # Ctrl+C: uvicorn ha già chiuso il server con ordine, poi rilancia il segnale e asyncio.Runner (anche
        # con uvloop, Python 3.13) lo trasforma in KeyboardInterrupt. Non è un errore: uscita pulita, codice 0.
        print("Verice si ferma: Ctrl+C.")
    finally:
        chiudi_alla_fine(app.state)


if __name__ == "__main__":
    main()
