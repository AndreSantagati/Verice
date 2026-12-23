"""
Server HTTP di Verice (FastAPI): punto d'ingresso leggero dello scheletro.

Le rotte sono suddivise in moduli coesi dentro `verice/rotte/` (`sistema`, `modelli`,
`conversazioni`, `progetti`, `lavori`, `grc`, `chat`), condividendo stato e servizi tramite
`ContestoApp` (`verice/rotte/_contesto.py`). Nessun modulo del nucleo importa un vestito.

Sicurezza locale:
- ascolta solo su 127.0.0.1 (vedi `__main__`);
- rifiuta `Host` non locale (anti DNS rebinding), `Origin` non locale e `Sec-Fetch-Site: cross-site`;
- richiede l'header `X-Verice: 1` su tutte le chiamate `/api/` (eccetto il beacon di chiusura);
- serve file statici solo dalla lista chiusa `FILE_STATICI`.
"""
import json
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import VERSIONE, calibrazione, catalogo_remoto, hardware, strumenti, titoli
from . import motori as _motori
from . import vestiti as V
from .artefatti import Artefatti
from .conversazioni import Archivio
from .impostazioni import Impostazioni
from .locale import cartella_dati, e_locale
from .motori import (GRADINI_FINESTRA, Scaricamento, chat_stream, info_modello,
                     modelli_in_memoria, scarica_modello, scarica_ollama, scopri,
                     stima_token_prudente)
from .progetti import Progetti
from .registratore_llm import RegistratoreLLM
from .rotte import registra_rotte
from .rotte._contesto import (  # noqa: F401 — re-esportati per compatibilità con i test
    AllegatoChat, ContestoApp, ImmagineChat, MemoriaSessione, RichiestaCalibrazione,
    RichiestaChat, RichiestaConversazione, RichiestaLavoro, RichiestaMemoria,
    RichiestaProgetto, RichiestaRevisioneAmbigui, RichiestaScarica, SceltaModello,
    crea_motore as _motore, nome_motore as _nome_motore,
)
from .sessione import Sessione

_log = logging.getLogger(__name__)
STATICI = Path(__file__).parent / "static"
# Gli unici file serviti da /static/: la pagina li carica da qui, nessuna risorsa esterna.
FILE_STATICI = {
    "verice.css": "text/css; charset=utf-8",
    "verice.js": "text/javascript; charset=utf-8",
    "verice_markdown.js": "text/javascript; charset=utf-8",
    "verice_grafo_sicurezza.js": "text/javascript; charset=utf-8",
    "verice_audit_llm.js": "text/javascript; charset=utf-8",
    "icona.svg": "image/svg+xml",
    "manifest.webmanifest": "application/manifest+json; charset=utf-8",
}
HEADER_APP = "x-verice"
SENZA_HEADER = frozenset({"/api/sessione/chiusura"})
MAX_CORPO_SESSIONE = 512
_HOST_VALIDO = re.compile(r"^(localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d{1,5})?$", re.I)
MAX_MESSAGGI_STORIA = 40
MAX_BYTE_FILE_DEFAULT = 50 * 1024 * 1024
MAX_BYTE_FILE_ASSOLUTO = 200 * 1024 * 1024
MAX_CORPO_ALLEGATO = 15 * 1024 * 1024
MAX_CORPO_METODOLOGIA = 64 * 1024
MAX_CORPO_GENERA = 15 * 1024 * 1024
MAX_CORPO_CHAT = 48 * 1024 * 1024
AVVISO_CORPO_CHAT = ("Il messaggio è troppo grande per essere inviato (oltre 48 MB in tutto): togli qualche "
                     "immagine o allegato e riprova.")
SECONDI_CACHE_DOCKER = 60
CODA_DOWNLOAD = 64
ATTESA_AVVIO_DOWNLOAD_S = 15.0
GRAZIA_DOWNLOAD_S = 30.0
ATTESA_CHIUSURA_CHAT_S = 10.0
ATTESA_SALVATAGGIO_PARZIALE_S = 15.0
TETTO_STORIA_CHAT = GRADINI_FINESTRA[-1]
AVVISO_INTERROTTA = ("Risposta interrotta prima della fine (fermata dall'utente o pagina chiusa): "
                     "è incompleta.")
TITOLO_DAL_MODELLO = True
MAX_TESTO_LAVORO_PROGETTO = 4000
AVVISO_PROGETTO_ESCLUSO = ("Questo strumento non usa le istruzioni e i file del progetto: le sue prove restano "
                           "isolate e ripetibili.")

PROMPT_CHAT = (
    "Sei Verice, un assistente che gira interamente sul computer dell'utente: nessun dato esce "
    "dalla macchina. Rispondi nella lingua dell'utente, in modo preciso e conciso. Se non sai "
    "qualcosa o non sei sicuro, dillo chiaramente invece di inventare. Usa Markdown quando aiuta."
)
CHAT = {"id": "chat", "nome": "Chat", "descrizione": "Conversazione libera con il modello locale",
        "tipo_input": "chat", "compito_hardware": "chat", "nota": "Chat libera con il modello locale.",
        "segnaposto": "", "selezione": False, "origine": "scheletro", "stato": "pronto", "motivo": "",
        "categoria": V.CATEGORIA_CHAT, "opzioni_messaggio": [], "contesto_progetto": True,
        "guida": {
            "cosa_fa": "Parli con l'assistente come in una normale chat. Tutto resta sul tuo computer: nessun "
                       "messaggio esce dalla macchina.",
            "quando_usarlo": "Per domande, spiegazioni, riassunti, bozze di testo, idee e domande sui tuoi documenti "
                             "o cartelle locali (usando i Progetti). Per scrivere programmi, preparare rapporti di "
                             "rischio o fare controlli di sicurezza ci sono gli strumenti dedicati.",
            "opzioni": [
                {"nome": "Allega", "spiegazione": "Aggiungi fino a 3 file (testo, codice, PDF o Word): l'assistente li "
                                                  "legge insieme al messaggio."},
                {"nome": "Progetti", "spiegazione": "Raccogli le chat dello stesso lavoro in un progetto: collega una "
                                                    "cartella locale o aggiungi file e istruzioni che valgono per "
                                                    "tutte le sue chat."},
            ],
            "esempi": [
                {"etichetta": "Riassunto", "testo": "Riassumi in cinque punti il testo che allego."},
                {"etichetta": "Spiegazione", "testo": "Spiegami con parole semplici come funziona una VPN."},
                {"etichetta": "Bozza", "testo": "Scrivi una mail cortese per spostare la riunione di domani "
                                                "alle 15."},
            ],
        }}


def stato_docker() -> tuple[bool, str]:
    """Il demone Docker risponde? Solo questo: le immagini le controlla il vestito che le usa."""
    docker = hardware.trova_docker()          # PATH e percorsi standard di macOS e Linux
    if not docker:
        return False, "Docker non è installato"
    try:
        p = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return False, "Docker non risponde"
    if p.returncode != 0 or not p.stdout.strip():
        return False, "Docker non è avviato"
    return True, ""


def crea_app(cartella: Path | None = None, scopri_motori=scopri, docker=None, opzioni_vestiti=None,
             rileva_hardware=hardware.rileva, info=info_modello, cartella_vestiti: Path | None = V.CARTELLA_INTERNI,
             vestiti_esterni: bool | None = None, rileva_kv=hardware.kv_rilevata,
             scarica=scarica_ollama, in_memoria=None, scarica_memoria=None,
             transport_remoto=None, calibra=calibrazione.calibra, rileva_ram_libera=None) -> FastAPI:
    """Costruisce l'applicazione FastAPI locale, inizializza archivi/vestiti e monta le rotte."""
    app = FastAPI(title="Verice", version=VERSIONE, docs_url=None, redoc_url=None, openapi_url=None)
    archivio = Archivio(cartella or cartella_dati())
    dati = archivio.cartella.parent
    artefatti = Artefatti(dati)
    progetti = Progetti(dati)
    impostazioni = Impostazioni(dati)
    registratore_llm = RegistratoreLLM(dati)
    remoto = catalogo_remoto.Remoto(transport_remoto)
    opzioni_vestiti = opzioni_vestiti or {}
    in_memoria = in_memoria or globals()["modelli_in_memoria"]
    scarica_memoria = scarica_memoria or globals()["scarica_modello"]
    if rileva_ram_libera is None and rileva_hardware is hardware.rileva:
        rileva_ram_libera = hardware.ram_libera
    if docker is None:
        hardware.assicura_docker_nel_path()
        strumenti.assicura_nel_path()
    _motori.CARTELLA_TELEMETRIA = dati
    _motori.REGISTRATORE_LLM = registratore_llm

    registro = V.carica(cartella_vestiti, dati / "vestiti", consenti_esterni=vestiti_esterni,
                        ambiente_app=lambda vid: V.AmbienteApp(dati, archivio, dict(opzioni_vestiti.get(vid, {}))))
    alias = registro.alias()
    categorie = V.raggruppa([{"id": "chat", "categoria": V.CATEGORIA_CHAT}] +
                            [{"id": v.id, "categoria": v.manifest.get("categoria")} for v in registro.vestiti.values()])
    sessione = Sessione()
    memoria = MemoriaSessione()

    @app.middleware("http")
    async def solo_host_locale(request: Request, call_next):
        h = request.headers
        if not _HOST_VALIDO.match(h.get("host", "")):
            return JSONResponse({"errore": "host non locale"}, status_code=403)
        origine = h.get("origin")
        if origine and origine != "null" and not e_locale(origine):
            return JSONResponse({"errore": "origine non locale"}, status_code=403)
        if h.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"errore": "richiesta da un altro sito"}, status_code=403)
        if request.url.path.startswith("/api/") and h.get(HEADER_APP) != "1" and request.url.path not in SENZA_HEADER:
            return JSONResponse({"errore": "manca l'header dell'app"}, status_code=403)
        return await call_next(request)

    ctx = ContestoApp(
        srv=sys.modules[__name__], dati=dati, archivio=archivio, artefatti=artefatti,
        progetti=progetti, impostazioni=impostazioni, remoto=remoto, registro=registro,
        alias=alias, categorie=categorie, registratore_llm=registratore_llm,
        sessione=sessione, memoria=memoria, scopri_motori=scopri_motori, docker=docker,
        rileva_hardware=rileva_hardware, info=info, rileva_kv=rileva_kv, scarica=scarica,
        in_memoria=in_memoria, scarica_memoria=scarica_memoria, calibra=calibra,
        rileva_ram_libera=rileva_ram_libera,
    )
    registra_rotte(app, ctx)
    _motori.ATTIVITA.al_primo_piano = ctx.sottofondo.cedi
    ctx.riprendi_prove()

    app.state.sessione = sessione
    app.state.registro = registro
    app.state.memoria = memoria
    app.state.sottofondo = ctx.sottofondo
    app.state.download = ctx.download
    app.state.artefatti = artefatti
    app.state.registratore_llm = registratore_llm
    return app


def _chat_completa_server(motore, modello, messaggi, **kw) -> tuple[str, dict]:
    """Usa `server.chat_stream` così i test che lo sostituiscono intercettano anche la sintesi."""
    parti, fine = [], {}
    for ev in chat_stream(motore, modello, messaggi, **kw):
        if ev["tipo"] == "testo":
            parti.append(ev["testo"])
        else:
            fine = ev
    return "".join(parti), fine


def _titolo_dal_modello(motore, modello: str, messaggi: list[dict], finestra: int | None,
                        controllo: Scaricamento) -> str | None:
    proprio = Scaricamento()
    esito: dict = {}

    def chiedi():
        try:
            esito["testo"], _ = _chat_completa_server(motore, modello, messaggi, temperatura=0.0,
                                                      max_token=titoli.MAX_TOKEN_TITOLO, finestra=finestra,
                                                      traccia=proprio.traccia, timeout=titoli.ATTESA_TITOLO_S + 2)
        except Exception:  # noqa: BLE001
            _log.debug("titolo dal modello non riuscito", exc_info=True)

    t = threading.Thread(target=chiedi, daemon=True, name="titolo")
    t.start()
    scadenza = time.monotonic() + titoli.ATTESA_TITOLO_S
    while t.is_alive() and time.monotonic() < scadenza and not controllo.annullato.is_set():
        t.join(0.05)
    if t.is_alive():
        proprio.annulla()
        return None
    return titoli.pulisci_generato(esito.get("testo", ""))


def _sse(evento: dict) -> str:
    return f"data: {json.dumps(evento, ensure_ascii=False)}\n\n"


_FINITO = object()


def _prossimo(gen):
    try:
        return next(gen)
    except StopIteration:
        return _FINITO


def nota_immagini(m: dict) -> str:
    nomi = [i.get("nome") for i in m.get("immagini") or [] if isinstance(i, dict) and isinstance(i.get("nome"), str)]
    if m.get("ruolo") != "utente" or not nomi:
        return ""
    if len(nomi) == 1:
        return f"\n\n[L'utente aveva allegato l'immagine {nomi[0]}: non è più visibile in questo turno.]"
    return f"\n\n[L'utente aveva allegato {len(nomi)} immagini ({', '.join(nomi)}): non sono più visibili in questo turno.]"


def pota_storia(sistema: str, storia: list[dict], testo: str, max_token: int,
                tetto: int = TETTO_STORIA_CHAT, immagini: list[dict] | None = None) -> tuple[list[dict], int]:
    fissi = [{"role": "system", "content": sistema}, {"role": "user", "content": testo, "immagini": immagini or []}]
    tenuti = list(storia)
    serve = stima_token_prudente(fissi + tenuti) + max_token
    while tenuti and serve > tetto:
        serve -= stima_token_prudente([tenuti.pop(0)])
    if len(tenuti) < len(storia):
        while tenuti and tenuti[0]["role"] != "user":
            tenuti.pop(0)
    return tenuti, len(storia) - len(tenuti)


def avviso_storia_potata(omessi: int) -> str:
    quanti = "il messaggio più vecchio" if omessi == 1 else f"i {omessi} messaggi più vecchi"
    return (f"Conversazione lunga: per stare nella memoria di lavoro del modello ho tralasciato {quanti}. "
            "La risposta non ne tiene conto: per un argomento nuovo apri una nuova conversazione.")


def _esaurisci_generatore(gen, attesa: float) -> None:
    scadenza = time.monotonic() + attesa
    while time.monotonic() < scadenza:
        try:
            if _prossimo(gen) is _FINITO:
                return
        except ValueError:
            time.sleep(0.02)
        except Exception:  # noqa: BLE001
            return


def _chiudi_generatore(gen, attesa: float) -> None:
    scadenza = time.monotonic() + attesa
    while True:
        try:
            gen.close()
            return
        except ValueError:
            if time.monotonic() >= scadenza:
                return
            time.sleep(0.02)
