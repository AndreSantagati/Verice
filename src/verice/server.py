"""
Server HTTP di Verice (FastAPI): lo scheletro. La pagina, l'archivio delle
conversazioni, la chat in streaming (Server-Sent Events), la scelta del modello e i
vestiti (`verice.vestiti`): le capacità oltre la chat sono plugin, e qui non c'è
logica di nessun vestito.

Sicurezza locale:
- ascolta solo su 127.0.0.1 (vedi __main__);
- accetta solo richieste con Host locale: blocca il DNS rebinding, con cui una
  pagina web aperta nel browser potrebbe parlare con l'app;
- ogni chiamata /api/ deve portare l'header `X-Verice`: un'altra origine
  non può aggiungerlo senza un preflight CORS, che fallisce perché l'app non
  risponde con header CORS. Senza questo una pagina web poteva creare
  conversazioni con una POST vuota o interrogare le API di Verice con una GET
  (rilievo di Gemini del 4/12, verificato);
- un `Origin` non locale o `Sec-Fetch-Site: cross-site` vengono rifiutati;
- gli URL dei modelli passano tutti da `Motore`, che rifiuta quelli non locali,
  anche quando il modello lo sceglie il server (Modalità standard).

Modalità standard: la pagina non manda il modello; il server sceglie quello
installato che `hardware.consiglia` indica per il `compito_hardware` del vestito su
questa macchina. Modalità avanzata: la pagina manda motore e modello scelti a mano.

Finestra di contesto (num_ctx, solo Ollama): la chat sale a gradini (8k, 16k, 32k) secondo
la lunghezza della conversazione; un vestito parte almeno dal `num_ctx` del suo manifest.
Quella usata si salva sul messaggio e, dentro la conversazione, non si scende mai: ogni
cambio fa ricaricare il modello e perdere la cache del prefisso.

Artefatti: un vestito chat può mettere `artefatti` ([{"nome", "contenuto"}]) nell'evento di
fine; lo scheletro li salva (`artefatti.py`), li lascia sul messaggio come riferimenti e li
serve da `GET /api/artefatti/{conversazione}/{artefatto}`. Si cancellano con la conversazione.

Avvio senza preparazione: `/api/stato` dice se manca un server di modelli, se Ollama non
ha modelli o se nessuno è fra quelli consigliati per la fascia, e quale scaricare.
`POST /api/modelli/scarica` lo scarica con Ollama SOLO quando l'utente lo chiede con un
clic: nulla parte da solo all'avvio. Un download alla volta; annullarlo chiude subito la
connessione con Ollama. Ricaricare la pagina non lo interrompe: `/api/stato` dice quale modello e a
che punto è, e la pagina si riaggancia con `GET /api/modelli/scarica/segui`. Se nessuna pagina lo
segue per GRAZIA_DOWNLOAD_S secondi (finestra chiusa davvero) si ferma da solo.

Memoria dei modelli (solo Ollama, 8/12): `keep_alive` di ogni richiesta = la scelta dell'utente
(2, 5, 10 minuti o mai) o il default per la macchina (`hardware.keep_alive_predefinito`). Prima
di chiamare un modello B, se un altro modello A già caricato e B insieme superano
`hardware.budget_memoria`, A si scarica e la pagina riceve un evento «stato» che lo dice. Lo
scheletro ricorda i modelli usati e `__main__` li scarica alla chiusura. `GET
/api/modelli/in_memoria` (campi `size_gib`, `size_vram_gib`) e `POST /api/modelli/scarica_memoria`
per il controllo a mano. Secondo modello di un vestito (giudice di AI Pentester, 10/12): se non
sta in memoria insieme al primo ma entra da solo, su Ollama il vestito riceve `prepara_secondario`,
che libera la memoria come al cambio di modello, e la chiama solo quando lo usa davvero.

Spazio di lavoro 2.0 (Blocco 1, 11/12):
- pagina in tre file (index.html, verice.css, verice.js), più icona.svg e manifest.webmanifest, serviti
  solo da /static/ con una lista chiusa;
- progetti (`progetti.py`): CRUD in /api/progetti, file di progetto (JSON base64 come gli allegati),
  PATCH /api/conversazioni/{id} per titolo e progetto. Le istruzioni e i file del progetto arrivano
  alla Chat e ai vestiti con «contesto_progetto» nel manifest, entro un budget di caratteri
  proporzionale alla finestra; ciò che non entra si dice in un avviso. AI Pentester e Vulnerability
  Scanner non li ricevono (le loro prove devono restare isolate e ripetibili);
- titoli (`titoli.py`): provvisorio ripulito, deterministico per i vestiti strutturati e, per la
  Chat, proposto dal modello già caricato dopo la prima risposta (evento SSE «titolo»);
- «guida» nei manifest: la pagina la mostra con il bottone «? Guida».

Rifiniture di Chat per v0.1 (13/12):
- «ragionamento» (solo Chat, spento di default): `think` acceso sul modello, eventi SSE «pensiero»
  in tempo reale, campo facoltativo `pensiero` sulla risposta salvata; non torna mai nella storia
  inviata al modello né nella sintesi di memoria_chat. Sui vestiti si ignora;
- «immagini» (solo Chat, al più 4 da 8 MB, PNG/JPEG/WEBP verificati dai magic bytes): vanno al modello
  solo nel turno in cui sono allegate; l'archivio tiene nome, tipo e byte, e nei turni dopo il modello
  legge solo una nota che c'erano. Un modello che dichiara di non vedere le immagini (capabilities di
  Ollama) riceve un rifiuto chiaro; in Modalità standard si ripiega su un modello installato che le vede.

Micro-calibrazione locale (15/12, `calibrazione.py`): su richiesta dell'utente (mai da solo) Verice prova
i modelli installati con tre micro-prove brevi e deterministiche (JSON a schema fisso, una piccola funzione
Python, fedeltà a un testo con una domanda trappola), valutate al 100% in Python: nessun giudice LLM, nessuna
chiamata fuori dalla macchina. `GET /api/modelli/calibrazione` dice chi è calibrato, chi è «stantio» (stesso
tag, digest diverso: pesi nuovi) e chi non lo è; `POST /api/modelli/calibra` calibra un modello o tutti i non
calibrati in SSE, una calibrazione alla volta, e chiudere la connessione la ferma subito. I tok/s sono misurati
passivamente su ogni risposta di Ollama (`motori.CARTELLA_TELEMETRIA`, impostata qui). `hardware.consiglia`
riceve la calibrazione e riordina i modelli SOLO dentro lo stesso livello di memoria: catalogo_utente.json
resta Priorità 1 e i modelli non calibrati si comportano esattamente come prima. Tutto vive nella Modalità
avanzata, sotto «Il tuo computer»: la Modalità standard non ne vede traccia. Dal ciclo 2 (15/12) le
micro-prove sono versionate (`calibrazione.VERSIONE_PROVE`): una voce presa con prove di un'altra versione
vale «stantia» come un digest cambiato, quindi si ricalibra e non instrada.

Azioni a un clic sotto una risposta (15/12): un vestito può mettere nei «dettagli» dell'evento di fine
un campo che la pagina trasforma in un pulsante, senza che lo scheletro conosca il vestito.
- `rilancio_consigliato` (Programmatore · Rapida finita con meno di metà dei test superati): la pagina
  offre «Riprova in Approfondita». Solo lo scheletro sa se il modello l'ha scelto l'utente a mano: qui
  si aggiunge `modello_consigliato`, lo specialista del compito, e la pagina offre anche «Riprova con
  Automatico».
- `rivedi_ambigui` (AI Pentester con almeno una prova rimasta «da rivedere»): la pagina offre «Rivedi
  solo gli ambigui (N)», che chiama `POST /api/ai_pentester/rivedi_ambigui` (stesso controllo CSRF
  locale delle altre /api/, flusso SSE come la chat). L'endpoint verifica che l'artefatto esista,
  appartenga a QUELLA conversazione e sia il file JSON dei risultati, poi lo passa al vestito, che
  rigiudica SOLO gli AMBIGUO leggendo le risposte già salvate: nessuna sonda viene rieseguita sul
  bersaglio. Il giudice è il solito secondo modello (indipendente, co-residente o in sequenza con lo
  scarico pulito), altrimenti lo stesso modello con una nota esplicita. A fine corsa il messaggio
  aggiornato e i due file rigenerati si salvano nella conversazione; senza AMBIGUO risponde 400 senza
  chiamare nessun modello.

Finestra App (14/12, `sessione.py`): ogni pagina si registra al caricamento (`POST /api/sessione/attiva`, con
l'header dell'app) e su `pagehide` manda `navigator.sendBeacon` a `POST /api/sessione/chiusura`. Un beacon non
può portare header propri: è l'unica rotta /api/ senza `X-Verice`, e in cambio vuole un `Origin` identico
all'indirizzo di Verice e l'identificativo casuale di una pagina già registrata con l'header. Senza Finestra App
aperta da `__main__` i segnali non spengono nulla.
"""
import asyncio
import base64
import binascii
import json
import logging
import queue
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import anyio
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from . import VERSIONE, allegati, calibrazione, hardware, memoria_chat, titoli
from . import catalogo_remoto
from . import motori as _motori
from . import vestiti as V
from .artefatti import Artefatti
from .impostazioni import Impostazioni
from .conversazioni import Archivio
from .locale import URLNonLocaleError, cartella_dati, e_locale
from .progetti import MAX_BYTE_FILE_PROGETTO, ErroreProgetto, Progetti, budget_caratteri
from .sessione import Sessione, id_valido
from .motori import (GRADINI_FINESTRA, KEEP_ALIVE_AMMESSI, MARGINE_RISPOSTA_CHAT, SERVER_NOTI,
                     ImmaginiNonSupportate, Motore, Scaricamento, chat_stream, finestra_a_gradini, info_modello, keep_alive_ollama,
                     modelli_in_memoria, nome_modello_valido, scarica_modello, scarica_ollama, scarica_tutti,
                     scopri, stima_token, stima_token_prudente, TOKEN_PER_IMMAGINE)

_log = logging.getLogger(__name__)
STATICI = Path(__file__).parent / "static"
# Gli unici file serviti da /static/: la pagina li carica da qui, nessuna risorsa esterna.
FILE_STATICI = {"verice.css": "text/css; charset=utf-8", "verice.js": "text/javascript; charset=utf-8",
                "verice_grafo_sicurezza.js": "text/javascript; charset=utf-8",
                # Identità della finestra dedicata (python -m verice): icona e manifest, anch'essi solo locali.
                "icona.svg": "image/svg+xml", "manifest.webmanifest": "application/manifest+json; charset=utf-8"}
HEADER_APP = "x-verice"
# Rotte /api/ senza l'header: solo il beacon di chiusura della pagina (controlli propri nella rotta).
SENZA_HEADER = frozenset({"/api/sessione/chiusura"})
MAX_CORPO_SESSIONE = 512
_HOST_VALIDO = re.compile(r"^(localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d{1,5})?$", re.I)
MAX_MESSAGGI_STORIA = 40
MAX_BYTE_FILE_DEFAULT = 50 * 1024 * 1024        # per un vestito «lavoro» senza max_byte_file()
MAX_BYTE_FILE_ASSOLUTO = 200 * 1024 * 1024      # nessun vestito può chiedere di più
MAX_CORPO_ALLEGATO = 15 * 1024 * 1024           # JSON base64 per /api/allegati/leggi (~10 MiB grezzi)
# Tetto di trasporto di /api/grc/metodologie: il vestito applica il suo (50 KB sulla definizione salvata).
MAX_CORPO_METODOLOGIA = 64 * 1024
# Bozza di metodologia con il modello: descrizione + documento in base64 (~10 MiB grezzi, come gli allegati).
MAX_CORPO_GENERA = 15 * 1024 * 1024
# Corpo di POST /api/chat, letto a blocchi con questo tetto prima di decodificarlo. Conto (calcolato, non
# misurato): 4 immagini da 8 MiB in base64 = 4 × 11.184.812 byte ≈ 42,7 MiB; 3 allegati di testo da 60.000
# caratteri, anche tutti in escape \uXXXX (6 byte), ≈ 1 MiB; resta ~4 MiB per testo e campi.
MAX_CORPO_CHAT = 48 * 1024 * 1024
AVVISO_CORPO_CHAT = ("Il messaggio è troppo grande per essere inviato (oltre 48 MB in tutto): togli qualche "
                     "immagine o allegato e riprova.")
SECONDI_CACHE_DOCKER = 60
CODA_DOWNLOAD = 64                 # eventi di avanzamento in attesa che la pagina li legga
ATTESA_AVVIO_DOWNLOAD_S = 15.0     # se la pagina non comincia a leggere entro questo tempo, niente download
GRAZIA_DOWNLOAD_S = 30.0           # un reload torna in un paio di secondi; oltre, la pagina è chiusa davvero
ATTESA_CHIUSURA_CHAT_S = 10.0      # dopo «Ferma», tempo massimo per chiudere il generatore della risposta
# Dopo «Ferma», un vestito che dichiara «salvataggio_parziale» finisce da sé (senza altre chiamate al
# modello) e consegna risultati e file parziali: lo scheletro lo aspetta al più questi secondi.
ATTESA_SALVATAGGIO_PARZIALE_S = 15.0
# Chat: storia + messaggio + risposta oltre la finestra più grande → si tralasciano i messaggi più vecchi.
TETTO_STORIA_CHAT = GRADINI_FINESTRA[-1]
AVVISO_INTERROTTA = ("Risposta interrotta prima della fine (fermata dall'utente o pagina chiusa): "
                     "è incompleta.")
# Titolo proposto dal modello dopo la prima risposta di Chat. I test lo spengono
# (conftest): molti contano le chiamate a chat_stream.
TITOLO_DAL_MODELLO = True
# Un «lavoro» (Rapporto di rischio) accetta una descrizione di al più 4.000 caratteri su una riga: oltre,
# le istruzioni di progetto aggiunte si tagliano, e la pagina lo dice.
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


class SceltaModello(BaseModel):
    # Tutti e tre o nessuno: nessuno = Modalità standard, sceglie il server.
    motore_tipo: str | None = None
    motore_url: str | None = None
    modello: str | None = None
    # Inattività dopo cui Ollama libera la memoria: «2m», «5m», «10m», «-1» (mai); None = default.
    keep_alive: str | None = None


class AllegatoChat(BaseModel):
    nome: str
    testo: str
    troncato: bool = False


class ImmagineChat(BaseModel):
    nome: str
    mime: str | None = None
    contenuto_b64: str


class RichiestaChat(SceltaModello):
    conversazione: str
    testo: str = ""
    modo: str = "chat"
    selezione: list[str] | None = None
    max_token: int = 4096
    # Scelte per messaggio del vestito (es. {"modalita": "approfondita"}): passano al plugin
    # solo le chiavi e i valori dichiarati nel suo manifest (vestiti.opzioni_messaggio).
    opzioni: dict = {}
    allegati: list[AllegatoChat] = []
    # Solo Chat: immagini per i modelli vision (allegati.prepara_immagini) e ragionamento del modello.
    immagini: list[ImmagineChat] = []
    ragionamento: bool = False


class RichiestaScarica(BaseModel):
    modello: str
    motore_tipo: str | None = None      # se c'è, dev'essere «ollama»
    motore_url: str | None = None       # None = il primo Ollama trovato sulla macchina


class RichiestaMemoria(BaseModel):
    modello: str | None = None          # None = tutti quelli caricati
    motore_url: str | None = None       # None = ogni Ollama trovato sulla macchina


class RichiestaCalibrazione(BaseModel):
    modello: str | None = None          # None = tutti quelli non ancora calibrati (e gli stantii)
    motore_url: str | None = None       # None = il primo Ollama trovato sulla macchina


class MemoriaSessione:
    """I modelli che Verice ha usato su Ollama in questa sessione, per scaricarli alla chiusura."""

    def __init__(self, scarica_tutti_=scarica_tutti):
        self._usati: dict[tuple[str, str], None] = {}
        self._lock = threading.Lock()
        self._scarica_tutti = scarica_tutti_

    def registra(self, motore: Motore, modello: str) -> None:
        if motore.tipo == "ollama" and modello:
            with self._lock:
                self._usati[(motore.url, modello)] = None

    def usati(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._usati)

    def scarica_usati(self, timeout: float = 2.5) -> list[dict]:
        """Scarica i modelli usati (una volta sola: le chiamate dopo non fanno nulla)."""
        with self._lock:
            usati, self._usati = list(self._usati), {}
        if not usati:
            return []
        motori = [Motore("ollama", "Ollama", u) for u in dict.fromkeys(u for u, _ in usati)]
        return self._scarica_tutti(motori, usati, timeout=timeout)


class RichiestaProgetto(BaseModel):
    nome: str | None = None
    istruzioni: str | None = None
    cartella_locale: str | None = None


class RichiestaConversazione(BaseModel):
    # Campi assenti = invariati; «progetto_id»: null = Chat libere.
    model_config = {"extra": "forbid"}
    titolo: str | None = None
    progetto_id: str | None = None


class RichiestaLavoro(SceltaModello):
    conversazione: str
    testo: str = ""
    campi: dict[str, str] = {}


class RichiestaRevisioneAmbigui(SceltaModello):
    """Revisione mirata delle sole risposte AMBIGUO di una prova di AI Pentester già fatta:
    l'artefatto dei risultati salvati e la conversazione a cui appartiene."""
    conversazione: str
    artefatto: str


_NOMI_PORTA = {urlparse(u).port: nome for _, nome, u in SERVER_NOTI}


def _nome_motore(tipo: str, url: str) -> str:
    if tipo == "ollama":
        return "Ollama"
    return _NOMI_PORTA.get(urlparse(url).port, "Server OpenAI locale")


def _motore(tipo: str, url: str) -> Motore:
    if tipo not in ("ollama", "openai"):
        raise HTTPException(400, "tipo di motore sconosciuto")
    try:
        m = Motore(tipo, "", url)
    except URLNonLocaleError as e:
        raise HTTPException(400, str(e))
    m.nome = _nome_motore(tipo, m.url)
    return m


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
    """`opzioni_vestiti` = {id: dict} passato a `inizializza()` di ciascun vestito (i test
    ci mettono server di modelli finti). `vestiti_esterni` None = decide la variabile
    d'ambiente VERICE_VESTITI_ESTERNI. `transport_remoto`: il transport httpx di
    catalogo_remoto (i test ne passano uno finto che conta le chiamate). `rileva_ram_libera`: la
    RAM libera di adesso, in GiB; None = la sonda vera, ma solo insieme al rilevamento vero
    dell'hardware (a un computer finto non si mischia la RAM di quello che esegue i test)."""
    app = FastAPI(title="Verice", version=VERSIONE, docs_url=None, redoc_url=None, openapi_url=None)
    archivio = Archivio(cartella or cartella_dati())
    dati = archivio.cartella.parent
    artefatti = Artefatti(dati)
    progetti = Progetti(dati)
    impostazioni = Impostazioni(dati)
    # L'unico client verso Internet: lo usano solo /api/catalogo/aggiorna e /api/catalogo/cerca,
    # e solo con il consenso acceso (impostazioni.catalogo_online). Crearlo non apre connessioni.
    remoto = catalogo_remoto.Remoto(transport_remoto)
    opzioni_vestiti = opzioni_vestiti or {}
    # Risolti qui, non nella firma: i test possono sostituire le sonde del modulo (vedi conftest).
    # globals(): dentro crea_app «scarica_modello» è anche il nome dell'endpoint di download.
    in_memoria = in_memoria or globals()["modelli_in_memoria"]
    scarica_memoria = scarica_memoria or globals()["scarica_modello"]
    if rileva_ram_libera is None and rileva_hardware is hardware.rileva:
        rileva_ram_libera = hardware.ram_libera
    if docker is None:
        # L'unico punto in cui si tocca il PATH del processo, e una volta sola: la sandbox del banco
        # B lancia «docker» per nome (vedi hardware.assicura_docker_nel_path). I vestiti no.
        hardware.assicura_docker_nel_path()
    # Telemetria passiva dei tok/s: da qui in poi `motori` sa dove registrarli (vedi
    # calibrazione.registra_velocita). È lo scheletro a decidere la cartella, non la libreria.
    _motori.CARTELLA_TELEMETRIA = dati

    # Un ambiente per vestito: ciascuno riceve solo le sue opzioni.
    registro = V.carica(cartella_vestiti, dati / "vestiti", consenti_esterni=vestiti_esterni,
                        ambiente_app=lambda vid: V.AmbienteApp(dati, archivio, dict(opzioni_vestiti.get(vid, {}))))
    alias = registro.alias()
    # Le categorie non cambiano mentre l'app è aperta: dai manifest, senza lo stato dei vestiti.
    categorie = V.raggruppa([{"id": "chat", "categoria": V.CATEGORIA_CHAT}] +
                            [{"id": v.id, "categoria": v.manifest.get("categoria")} for v in registro.vestiti.values()])
    cache = {"docker": (0.0, None), "info": {}, "modelli": {}, "catalogo": (None, None)}
    # All'apertura della pagina /api/stato, /api/vestiti e /api/modelli/in_memoria arrivano insieme,
    # ciascuna in un thread. lock_cache protegge solo letture e scritture del dizionario: mai tenuto
    # durante una chiamata lenta (rete, sottoprocessi). Le rilevazioni una tantum (hardware, cache
    # KV) hanno un lock loro, così non partono due volte; `docker info` (fino a 8 s) pure.
    lock_cache = threading.Lock()
    lock_rilevazioni = threading.RLock()
    lock_docker = threading.Lock()
    # Una decisione sulla memoria alla volta: due richieste insieme si scaricherebbero a vicenda i modelli.
    lock_memoria = threading.Lock()
    memoria = MemoriaSessione()

    def docker_stato() -> tuple[bool, str]:
        if docker is not None:
            return docker, "" if docker else "Docker non disponibile"

        def fresco():
            with lock_cache:
                quando, valore = cache["docker"]
            return valore if valore is not None and time.monotonic() - quando <= SECONDI_CACHE_DOCKER else None

        valore = fresco()
        if valore is not None:
            return valore
        with lock_docker:                  # chi arriva mentre `docker info` gira aspetta qui, non su lock_cache
            valore = fresco()
            if valore is None:
                valore = stato_docker()
                with lock_cache:
                    cache["docker"] = (time.monotonic(), valore)
            return valore

    def una_volta(chiave: str, rileva):
        with lock_cache:
            if chiave in cache:
                return cache[chiave]
        with lock_rilevazioni:
            with lock_cache:
                if chiave in cache:
                    return cache[chiave]
            valore = rileva()
            with lock_cache:
                cache[chiave] = valore
            return valore

    def hw() -> dict:
        # Il computer non cambia mentre l'app è aperta: si rileva una volta. I modelli sì.
        return una_volta("hardware", rileva_hardware)

    def hw_adesso(in_uso_gib: float = 0.0) -> dict:
        """hw() con la RAM libera di questo momento, l'unica cosa che cambia. `in_uso_gib`: quella
        che tengono i modelli già caricati, che Verice libera prima di usarne un altro."""
        libera = rileva_ram_libera() if rileva_ram_libera else None
        libera = hw().get("ram_libera_gib") if libera is None else libera
        return {**hw(), "ram_libera_gib": None if libera is None else libera + in_uso_gib}

    def catalogo_attivo() -> dict:
        """Il catalogo effettivo (incluso, aggiornato, personalizzato: hardware.catalogo_effettivo),
        riletto solo se uno dei file è cambiato. Solo file locali: niente rete."""
        def firma(p: Path):
            try:
                st = p.stat()
                return st.st_mtime_ns, st.st_size
            except OSError:
                return None
        chiave = tuple(firma(p) for p in (dati / hardware.NOME_CATALOGO_CACHE, dati / hardware.NOME_CATALOGO_UTENTE,
                                          hardware.PERCORSO_CATALOGO))
        with lock_cache:
            vecchia, valore = cache["catalogo"]
        if vecchia == chiave and valore is not None:
            return valore
        prima = (valore or {}).get("avvisi", [])
        valore = hardware.catalogo_effettivo(dati)
        for avviso in valore["avvisi"]:
            if avviso not in prima:                 # una volta per avviso, non a ogni richiesta
                _log.warning("catalogo dei modelli: %s", avviso)
        with lock_cache:
            cache["catalogo"] = (chiave, valore)
        return valore

    def stato_catalogo() -> dict:
        c = catalogo_attivo()
        return {k: v for k, v in c.items() if k != "cat"} | {
            "online_attivo": impostazioni.catalogo_online(), "url_aggiornamento": catalogo_remoto.url_catalogo(),
            "modelli": len(c["cat"]["modelli"]), "catalogo_del": c["cat"].get("aggiornato_il")}

    def consiglio() -> tuple[list[Motore], dict]:
        motori = scopri_motori()
        modelli = []
        for m in motori:
            digests = getattr(m, "digests", {}) or {}
            for n in m.modelli:
                chiave = (m.url, n, m.dimensioni.get(n))     # un modello riscaricato cambia dimensione
                with lock_cache:
                    dettagli = cache["info"].get(chiave)
                if dettagli is None:
                    dettagli = info(m, n)                     # /api/show: fuori dal lock
                    with lock_cache:
                        dettagli = cache["info"].setdefault(chiave, dettagli)
                # Il digest viene da /api/tags, non da /api/show: entra nei metadati accanto alle
                # capabilities, così `hardware` sa se la calibrazione di quel modello è ancora valida.
                if digests.get(n):
                    dettagli = {**dettagli, "verice.digest": digests[n]}
                modelli.append({"nome": n, "dimensione": m.dimensioni.get(n), "info": dettagli})
                with lock_cache:
                    cache["modelli"][(m.url, n)] = modelli[-1]
        return motori, hardware.consiglia(hw(), modelli, kv()["tipo"], catalogo_attivo()["cat"],
                                          calibrazione=calibrazione.leggi(dati)["modelli"])

    def kv() -> dict:
        return una_volta("kv", rileva_kv)

    def ambiente_richiesta(fascia: str | None = None) -> dict:
        if fascia is None:
            fascia = hardware.fascia(hw())["codice"]
        return {"docker": docker_stato()[0], "fascia": fascia}

    def stato_di(v: V.Vestito, amb: dict | None = None) -> dict:
        return V.stato_vestito(v, amb or ambiente_richiesta())

    def keep_alive_di(r: SceltaModello) -> str:
        if r.keep_alive is not None and r.keep_alive not in KEEP_ALIVE_AMMESSI:
            raise HTTPException(400, f"keep_alive fra {', '.join(KEEP_ALIVE_AMMESSI)}")
        return r.keep_alive or hardware.keep_alive_predefinito(hw())

    def scelta_modello(r: SceltaModello, compito: str) -> tuple[Motore, str, dict | None]:
        """(motore, modello, scelta automatica o None se l'ha scelto l'utente). Il motore porta il
        keep_alive della richiesta, e il modello entra fra quelli da scaricare alla chiusura."""
        ka = keep_alive_di(r)
        if r.modello:
            if not (r.motore_tipo and r.motore_url):
                raise HTTPException(400, "con il modello servono anche motore_tipo e motore_url")
            motore, modello, auto = _motore(r.motore_tipo, r.motore_url), r.modello, None
        else:
            motori, c = consiglio()
            scelta = hardware.modello_per_compito(c, compito)
            if scelta is None:
                raise HTTPException(409, "Nessun modello locale utilizzabile su questo computer: avvia Ollama, LM "
                                         "Studio o llama.cpp con almeno un modello installato.")
            trovato = next(m for m in motori if scelta["nome"] in m.modelli)
            motore, modello, auto = Motore(trovato.tipo, trovato.nome, trovato.url), scelta["nome"], scelta
        if motore.tipo == "ollama":
            motore.keep_alive = keep_alive_ollama(ka)
        memoria.registra(motore, modello)
        return motore, modello, auto

    def stima_memoria(url: str, nome: str, finestra: int) -> float | None:
        """GiB stimati di un modello installato alla finestra data (come in hardware.consiglia)."""
        with lock_cache:
            voce = cache["modelli"].get((url, nome))
        if voce is None:
            consiglio()
            with lock_cache:
                voce = cache["modelli"].get((url, nome))
        if voce is None:
            return None
        return hardware.memoria_modello(nome, voce["dimensione"], voce["info"], finestra, kv()["tipo"])[0]

    def stesso_modello(a: str, b: str) -> bool:
        return a == b or a == b + ":latest" or b == a + ":latest"

    def prepara_memoria(motore: Motore, modello: str, compito: str, finestra: int | None = None) -> list[dict]:
        """Prima di chiamare `modello` su Ollama: se gli altri modelli caricati e questo insieme
        superano il budget della macchina, scarica gli altri, dal più grande, finché entrano.
        `finestra` è il num_ctx con cui lo si chiamerà: se `modello` è già caricato con una finestra
        più piccola (8k → 16k → 32k), Ollama lo ricarica con una cache più grande, e il conto si rifà.
        Restituisce un evento «stato» per ogni modello scaricato. Mai un'eccezione: nel dubbio
        (Ollama non risponde, budget o dimensione sconosciuti) non scarica nulla. Una decisione
        alla volta (lock_memoria): due richieste insieme vedrebbero lo stesso /api/ps e
        scaricherebbero ciascuna il modello dell'altra."""
        if motore.tipo != "ollama":
            return []
        with lock_memoria:
            return _prepara_memoria(motore, modello, compito, finestra)

    def _prepara_memoria(motore: Motore, modello: str, compito: str, finestra: int | None) -> list[dict]:
        try:
            # Prima le stime, senza rete: con budget o dimensione sconosciuti non si interroga Ollama.
            budget = hardware.budget_memoria(hw())
            serve = stima_memoria(motore.url, modello, finestra or hardware.CONTESTO_COMPITO.get(compito, 8192))
            if not budget or serve is None:
                return []
            caricati = in_memoria(motore)
            altri = [v for v in caricati["modelli"] if not stesso_modello(v["nome"], modello)]
            questo = [v for v in caricati["modelli"] if stesso_modello(v["nome"], modello)]
            if not altri:
                return []                       # niente da liberare
            if questo:
                # Già caricato: Ollama lo riusa, a meno che la finestra salga (allora lo ricarica, e
                # la sua vecchia copia si libera da sé). Finestra caricata ignota: nel dubbio nulla.
                gia = max((v.get("finestra") or 0) for v in questo)
                if not finestra or not gia or gia >= finestra:
                    return []
            occupata = sum(v["size_gib"] or 0.0 for v in altri)
            eventi = []
            for v in sorted(altri, key=lambda x: -(x["size_gib"] or 0.0)):
                if occupata + serve <= budget:
                    break
                esito = scarica_memoria(motore, v["nome"])
                if esito.get("ok"):
                    occupata -= v["size_gib"] or 0.0
                    eventi.append({"tipo": "stato", "testo": f"Libero la memoria da {v['nome']} prima di caricare "
                                                            f"{modello}…",
                                   "memoria": {"scaricato": v["nome"], "caricato": modello}})
            return eventi
        except Exception:  # noqa: BLE001 — la gestione della memoria non deve mai fermare una risposta
            _log.warning("gestione della memoria prima di %s non riuscita: nessun modello scaricato", modello,
                         exc_info=True)
            return []

    def modello_secondario(vestito: V.Vestito, motore: Motore, modello: str, finestra: int | None = None,
                           opzioni: dict | None = None) -> dict:
        """Per i vestiti che dichiarano «modello_secondario»: i campi del Contesto per un secondo
        modello sullo stesso server, con pesi diversi (hardware.secondo_modello).
        - Uno che sta in memoria insieme a `modello`, se c'è (su ogni server).
        - Solo su Ollama, altrimenti, uno che entra da solo: «secondario_sequenziale» e la funzione
          «prepara_secondario», che il vestito chiama solo quando gli serve davvero. LM Studio e
          llama-server non permettono a Verice di scaricare un modello: lì niente sequenza.
        {} se non ce n'è uno: il vestito ripiega. `prepara_secondario(finestra=…)` accetta la finestra
        con cui il vestito chiamerà davvero il secondo modello, se è salita oltre `finestra`."""
        opzioni = opzioni or {}
        compito = vestito.manifest.get("modello_secondario")
        if not compito:
            return {}
        # «modello_secondario_se»: il secondo modello serve solo con certe scelte (AI Pentester: con la
        # valutazione «Ibrido» oppure con la suite «Multi-turno»). Una lista vale come «oppure».
        # Altrimenti nessuna stima e nessun modello in più da scaricare.
        condizione = vestito.manifest.get("modello_secondario_se") or {}
        alternative = condizione if isinstance(condizione, list) else [condizione]
        if not any(all(opzioni.get(k) == v for k, v in c.items()) for c in alternative):
            return {}
        finestra = finestra or vestito.manifest.get("num_ctx") or hardware.CONTESTO_COMPITO.get(compito, 8192)
        try:
            motori, c = consiglio()
            installati = next((m.modelli for m in motori if m.url == motore.url), [])
            stime = {n: stima_memoria(motore.url, n, finestra) for n in set(installati) | {modello}}
            scelto = hardware.secondo_modello(c, compito, modello, installati, hw(), stime,
                                              sequenziale=motore.tipo == "ollama", cat=catalogo_attivo()["cat"])
        except Exception:  # noqa: BLE001 — senza secondo modello il vestito ripiega da sé
            _log.warning("scelta del secondo modello (%s) non riuscita: il vestito ripiega", compito, exc_info=True)
            return {}
        if not scelto:
            return {}
        nome = scelto["nome"]
        memoria.registra(motore, nome)
        if scelto["insieme"]:
            return {"modello_secondario": nome}
        return {"modello_secondario": nome, "secondario_sequenziale": True,
                "prepara_secondario": lambda finestra_vestito=None: prepara_memoria(
                    motore, nome, compito, max(finestra_vestito or 0, finestra))}

    def specialista_compito(compito: str, modello: str) -> str | None:
        """Il modello che Verice sceglierebbe da sé per `compito`, se è diverso da quello che
        l'utente ha scelto a mano. None se coincide o se la scelta automatica non si può calcolare:
        serve solo a offrire «torna all'automatico» quando ha davvero senso."""
        try:
            _, c = consiglio()
            scelta = hardware.modello_per_compito(c, compito)
        except Exception:  # noqa: BLE001 — un consiglio che non si calcola non deve rompere la risposta
            _log.warning("specialista di %s non calcolato", compito, exc_info=True)
            return None
        if not scelta or not scelta.get("nome") or stesso_modello(scelta["nome"], modello):
            return None
        return scelta["nome"]

    def capacita_modello(motore: Motore, modello: str) -> list[str] | None:
        """Le «capabilities» dichiarate dal server per il modello (solo Ollama), None se non le dice."""
        with lock_cache:
            voce = cache["modelli"].get((motore.url, modello))
        dettagli = voce["info"] if voce else None
        if dettagli is None:
            try:
                dettagli = info(motore, modello)
            except Exception:  # noqa: BLE001 — senza metadati si prova comunque
                dettagli = {}
        capacita = (dettagli or {}).get("verice.capabilities")
        return capacita if isinstance(capacita, list) else None

    def modello_che_vede(escluso: str) -> tuple[Motore, str, str] | None:
        """Modalità standard con immagini: il primo modello installato che dichiara «vision» e non è
        stimato troppo grande, nell'ordine di consiglia() (dove gira, poi il più capiente): (motore, nome,
        dove). None se non c'è."""
        motori, c = consiglio()
        for v in c.get("modelli", []):
            if v["nome"] == escluso or v.get("escluso_dal_routing") or v.get("dove") == "non_entra":
                continue
            trovato = next((m for m in motori if v["nome"] in m.modelli), None)
            if trovato and "vision" in (capacita_modello(trovato, v["nome"]) or []):
                return Motore(trovato.tipo, trovato.nome, trovato.url), v["nome"], v.get("dove")
        return None

    def vestito_ammesso(modo: str, tipo: str, automatico: bool) -> V.Vestito:
        v = registro.vestiti.get(modo)
        if v is None or v.tipo_input != tipo:
            raise HTTPException(400 if tipo == "chat" else 404, f"modo sconosciuto per la {tipo}: {modo}")
        s = stato_di(v)
        if s["stato"] == "bloccato":
            raise HTTPException(409, s["motivo"])
        if s["stato"] == "sotto_fascia" and automatico:
            raise HTTPException(409, s["motivo"] + " Puoi provarlo comunque dalla Modalità avanzata, scegliendo il "
                                                   "modello a mano.")
        return v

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

    @app.get("/")
    def pagina():
        return FileResponse(STATICI / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/static/{nome}", include_in_schema=False)
    def statico(nome: str):
        # Solo i file della lista, per nome esatto: nessun percorso arriva al disco (niente «../»).
        tipo = FILE_STATICI.get(nome)
        if tipo is None:
            raise HTTPException(404, "file inesistente")
        return FileResponse(STATICI / nome, media_type=tipo,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        # Nessuna icona: 204 invece di 404, così la console del browser resta pulita.
        return Response(status_code=204)

    @app.get("/api/stato")
    def stato():
        pronto, motivo = docker_stato()
        motori = scopri_motori()
        return {"versione": VERSIONE, "motori": [m.a_dict() for m in motori],
                "docker": pronto, "motivo_docker": motivo, "cartella_dati": str(dati), "avvio": avvio(motori),
                "categorie": categorie}

    def avvio(motori: list[Motore]) -> dict:
        """Che cosa manca per cominciare. «caso»:
        nessun_motore      nessun server di modelli acceso (bloccante);
        nessun_modello     server acceso ma nessun modello (bloccante; con Ollama si scarica da qui);
        nessun_consigliato Ollama ha modelli, ma nessuno fra i consigliati per la fascia (avviso);
        pronto."""
        ollama = next((m for m in motori if m.tipo == "ollama"), None)
        installati = [n for m in motori for n in m.modelli]
        suggerito = hardware.suggerisci_primo_modello(hw_adesso(), installati, kv()["tipo"], catalogo_attivo()["cat"])
        if not motori:
            caso = "nessun_motore"
        elif not installati:
            caso = "nessun_modello"
        elif ollama and suggerito["da_scaricare"]:
            caso = "nessun_consigliato"
        else:
            caso = "pronto"
        # Spazio libero nella cartella dell'utente: Ollama di solito tiene i modelli lì
        # (~/.ollama), ma OLLAMA_MODELS può spostarli su un altro disco. None = non si sa.
        libero = hw().get("disco_libero_gib")
        spazio = None if libero is None else libero * hardware.GIB >= suggerito["byte"] * 1.05
        return {"caso": caso, "suggerito": suggerito, "scaricabile": ollama is not None, "spazio_sufficiente": spazio,
                "ollama_url": ollama.url if ollama else None, **stato_download()}

    # ---------- download di un modello con Ollama: solo su richiesta, uno alla volta ----------

    # «lock» protegge solo le transizioni di stato: «corrente» (lo Scaricamento in corso, None =
    # libero) e «modello» cambiano sempre insieme e sotto il lock, mai tenuto durante il download.
    # «progresso» è l'ultimo evento di avanzamento, «esito» l'ultimo evento di tutti (fine, errore,
    # annullato) del download «esito_di»; «pagine» le connessioni che lo stanno seguendo.
    download = {"lock": threading.Lock(), "corrente": None, "modello": None, "progresso": None,
                "esito": None, "esito_di": None, "pagine": set()}

    def libera_download(controllo: Scaricamento) -> None:
        with download["lock"]:
            if download["corrente"] is controllo:
                download.update(corrente=None, modello=None, progresso=None, pagine=set())

    def stato_download() -> dict:
        with download["lock"]:
            in_corso, modello, p = download["corrente"] is not None, download["modello"], download["progresso"]
        return {"download_in_corso": in_corso, "download_modello": modello if in_corso else None,
                "download_stato": None if not in_corso or not p else
                {"fase": p.get("stato"), **{k: p.get(k) for k in ("percentuale", "scaricati", "totale")}}}

    def arriva_pagina(controllo: Scaricamento) -> object:
        gettone = object()
        with download["lock"]:
            if download["corrente"] is controllo:
                download["pagine"].add(gettone)
        return gettone

    def lascia_pagina(controllo: Scaricamento, gettone: object) -> None:
        """Una pagina ha smesso di seguire il download. Un reload torna entro pochi secondi; se entro
        la grazia non lo segue più nessuno, la connessione con Ollama si chiude."""
        def nessuno() -> bool:
            with download["lock"]:
                return download["corrente"] is controllo and not download["pagine"]

        with download["lock"]:
            download["pagine"].discard(gettone)
        if not nessuno():
            return
        attesa = threading.Timer(GRAZIA_DOWNLOAD_S, lambda: controllo.annulla() if nessuno() else None)
        attesa.daemon = True
        try:
            attesa.start()
        except RuntimeError:
            controllo.annulla()

    @app.post("/api/modelli/scarica")
    async def scarica_modello(r: RichiestaScarica):
        if not nome_modello_valido(r.modello):
            raise HTTPException(400, "nome di modello non valido")
        if r.motore_tipo is not None and r.motore_tipo != "ollama":
            raise HTTPException(400, "Da Verice si scarica solo con Ollama: con LM Studio o llama.cpp scarica il "
                                     "modello dal loro programma.")
        if r.motore_url:
            motore = _motore("ollama", r.motore_url)       # rifiuta gli URL non locali
        else:
            trovati = await run_in_threadpool(scopri_motori)
            motore = next((m for m in trovati if m.tipo == "ollama"), None)
            if motore is None:
                raise HTTPException(409, "Ollama non è acceso: aprilo e riprova. Con LM Studio o llama.cpp il modello "
                                         "si scarica dal loro programma." if trovati else
                                         "Ollama non è acceso: aprilo e riprova.")
            motore = Motore("ollama", motore.nome, motore.url)
        controllo = Scaricamento()
        with download["lock"]:
            in_corso = download["modello"] if download["corrente"] is not None else None
            if in_corso is None:
                download.update(corrente=controllo, modello=r.modello, progresso=None, pagine=set())
        if in_corso is not None:
            raise HTTPException(409, f"C'è già un download in corso ({in_corso}): aspetta che finisca o annullalo.")
        coda: queue.Queue = queue.Queue(maxsize=CODA_DOWNLOAD)

        def metti(ev) -> None:
            # Coda piena (la pagina legge più piano di quanto Ollama scriva, o non legge più): si
            # perde l'avanzamento più vecchio, mai la fine. Le voci essenziali (fine, errore,
            # annullato, None) arrivano solo in coda al flusso, quindi la più vecchia è un progresso.
            while True:
                try:
                    coda.put_nowait(ev)
                    return
                except queue.Full:
                    try:
                        coda.get_nowait()
                    except queue.Empty:
                        pass

        def lavora():
            def annota(ev) -> None:              # per /api/stato e per chi si riaggancia
                with download["lock"]:
                    if ev.get("tipo") == "progresso":
                        download["progresso"] = ev
                    else:
                        download.update(esito=ev, esito_di=controllo)
                metti(ev)

            try:
                for ev in scarica(motore, r.modello, controllo=controllo):
                    annota(ev)
            except Exception as e:  # noqa: BLE001 — l'errore va mostrato, non perso nel log
                annota({"tipo": "errore", "testo": f"{type(e).__name__}: {e}"})
            finally:
                libera_download(controllo)
                metti(None)

        # Il thread parte dentro eventi(), cioè solo se la pagina comincia a leggere: una connessione
        # chiusa subito non lascia un download orfano. Se eventi() non parte mai (Starlette non apre
        # un generatore quando il client se n'è già andato, e un generatore mai aperto non esegue il
        # suo finally) la guardia libera lo stato dopo ATTESA_AVVIO_DOWNLOAD_S.
        avvio = {"stato": "attesa"}                   # attesa → avviato | scaduto, sotto download["lock"]

        def scaduto():
            with download["lock"]:
                if avvio["stato"] != "attesa":
                    return
                avvio["stato"] = "scaduto"
            controllo.annulla()
            libera_download(controllo)

        guardia = threading.Timer(ATTESA_AVVIO_DOWNLOAD_S, scaduto)
        guardia.daemon = True
        try:
            guardia.start()
        except RuntimeError:
            libera_download(controllo)
            raise HTTPException(503, "Non riesco ad avviare il download adesso: riprova fra poco.")

        async def eventi():
            with download["lock"]:
                if avvio["stato"] == "attesa":
                    avvio["stato"] = "avviato"
                avviato = avvio["stato"] == "avviato"
            guardia.cancel()
            if not avviato:
                yield _sse({"tipo": "errore", "testo": "Il download non è partito in tempo: riprova."})
                return
            gettone = arriva_pagina(controllo)
            try:
                try:
                    threading.Thread(target=lavora, name="verice-scarica", daemon=True).start()
                except RuntimeError as e:
                    libera_download(controllo)
                    yield _sse({"tipo": "errore", "testo": f"Non riesco ad avviare il download: {e}"})
                    return
                while True:
                    try:
                        ev = coda.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.05)
                        continue
                    if ev is None:
                        return
                    yield _sse(ev)
            finally:
                # Pagina chiusa, ricaricata o connessione persa. Finito il download non fa nulla.
                lascia_pagina(controllo, gettone)

        return StreamingResponse(eventi(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/api/modelli/scarica/segui")
    async def segui_download():
        """Gli eventi del download in corso, per la pagina che lo trova già partito (reload, seconda
        finestra): subito l'ultimo avanzamento, poi i successivi e la fine. 409 se non ce n'è uno."""
        with download["lock"]:
            controllo, modello = download["corrente"], download["modello"]
        if controllo is None:
            raise HTTPException(409, "Nessun download in corso.")

        async def eventi():
            gettone, ultimo = arriva_pagina(controllo), None
            try:
                while True:
                    with download["lock"]:
                        in_corso, progresso = download["corrente"] is controllo, download["progresso"]
                        esito = download["esito"] if download["esito_di"] is controllo else None
                    if not in_corso:         # solo a stato liberato: la pagina rilegge subito /api/stato
                        yield _sse(esito or {"tipo": "errore",
                                             "testo": "Il download si è interrotto prima della fine: riprova."})
                        return
                    if progresso is not None and progresso is not ultimo:
                        ultimo = progresso
                        yield _sse({**progresso, "modello": modello})
                    await asyncio.sleep(0.1)
            finally:
                lascia_pagina(controllo, gettone)

        return StreamingResponse(eventi(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/modelli/scarica/annulla")
    def annulla_download():
        with download["lock"]:
            corrente = download["corrente"]
        if corrente is None:
            return {"annullato": False}
        corrente.annulla()
        return {"annullato": True}

    # ---------- memoria: modelli caricati, scarico a mano (solo Ollama) ----------

    @app.get("/api/modelli/in_memoria")
    def modelli_caricati():
        motori = scopri_motori()
        voci, piatti = [], []
        for m in motori:
            stato_m = in_memoria(m)
            voci.append({"nome": m.nome, "tipo": m.tipo, "url": m.url, **stato_m})
            piatti += [{**v, "motore_url": m.url, "motore_nome": m.nome} for v in stato_m["modelli"]]
        return {"motori": voci, "modelli": piatti, "gestibile": any(v["gestibile"] for v in voci if v["tipo"] == "ollama"),
                "keep_alive_predefinito": hardware.keep_alive_predefinito(hw()),
                "keep_alive_ammessi": list(KEEP_ALIVE_AMMESSI)}

    @app.post("/api/modelli/scarica_memoria")
    def libera_memoria(r: RichiestaMemoria):
        if r.motore_url:
            ollama = [_motore("ollama", r.motore_url)]         # rifiuta gli URL non locali
        else:
            ollama = [Motore("ollama", m.nome, m.url) for m in scopri_motori() if m.tipo == "ollama"]
        if not ollama:
            raise HTTPException(409, "Ollama non è acceso: non c'è memoria da liberare da qui. Con LM Studio o "
                                     "llama.cpp si libera dal loro programma.")
        esiti = []
        for m in ollama:
            caricati = [v["nome"] for v in in_memoria(m)["modelli"]]
            bersagli = [n for n in caricati if not r.modello or stesso_modello(n, r.modello)]
            esiti += [scarica_memoria(m, n) for n in bersagli]
        return {"scaricati": [e["modello"] for e in esiti if e.get("ok")],
                "errori": [{"modello": e["modello"], "motivo": e.get("motivo", "")} for e in esiti if not e.get("ok")]}

    # ---------- micro-calibrazione locale dei modelli (solo Modalità avanzata) ----------
    # Una calibrazione alla volta, come per il download: due insieme si contenderebbero la
    # memoria del computer e darebbero misure di velocità false.
    calibrazione_stato = {"lock": threading.Lock(), "corrente": None, "modelli": None}

    def _ollama_per_calibrare(url: str | None) -> tuple[Motore, dict]:
        """(motore, digest dei modelli installati). Preferisce Ollama; con LM Studio o llama.cpp si
        calibra lo stesso, ma senza digest e senza poter liberare la memoria fra un modello e l'altro."""
        trovati = scopri_motori()
        if url:
            scelto = next((m for m in trovati if m.url == _motore("ollama", url).url), None)
        else:
            scelto = next((m for m in trovati if m.tipo == "ollama"), None) or next(iter(trovati), None)
        if scelto is None:
            raise HTTPException(409, "Nessun server di modelli acceso: apri Ollama (o LM Studio, o llama.cpp) "
                                     "e riprova.")
        return (Motore(scelto.tipo, scelto.nome, scelto.url, list(scelto.modelli), dict(scelto.dimensioni),
                       digests=dict(getattr(scelto, "digests", {}) or {})),
                dict(getattr(scelto, "digests", {}) or {}))

    def _voci_calibrazione() -> tuple[list[dict], bool]:
        voci, gestibile = [], False
        for m in scopri_motori():
            digests = getattr(m, "digests", {}) or {}
            gestibile = True
            for v in calibrazione.stato_modelli(dati, [(n, digests.get(n, "")) for n in m.modelli]):
                voci.append({**v, "motore_url": m.url, "motore_nome": m.nome, "motore_tipo": m.tipo})
        return voci, gestibile

    @app.get("/api/modelli/calibrazione")
    def stato_calibrazione():
        """Stato di calibrazione e tok/s reali dei modelli installati: «calibrato», «stantio»
        (stesso tag, pesi diversi: il digest è cambiato) o «non_calibrato»."""
        voci, gestibile = _voci_calibrazione()
        with calibrazione_stato["lock"]:
            in_corso = list(calibrazione_stato["modelli"] or ()) if calibrazione_stato["corrente"] else None
        return {"modelli": voci, "gestibile": gestibile, "in_corso": in_corso,
                "soglia_lento": calibrazione.VELOCITA_LENTA, "velocita_piena": calibrazione.VELOCITA_PIENA,
                "prove": list(calibrazione.PROVE)}

    @app.post("/api/modelli/calibra")
    def avvia_calibrazione(r: RichiestaCalibrazione):
        """Calibra un singolo modello («modello») o tutti quelli non ancora calibrati (e quelli
        stantii). Flusso SSE: «progresso», «risultato», «fine», «errore». Chiudere la connessione
        (il bottone «Ferma» della pagina) annulla subito: la prova in corso non viene salvata."""
        motore, digests = _ollama_per_calibrare(r.motore_url)
        if r.modello is not None:
            if not nome_modello_valido(r.modello):
                raise HTTPException(400, "nome di modello non valido")
            if r.modello not in motore.modelli:
                raise HTTPException(404, f"{r.modello} non è installato su {motore.nome}")
            da_fare = [r.modello]
        else:
            voci = {v["nome"]: v for v in calibrazione.stato_modelli(
                dati, [(n, digests.get(n, "")) for n in motore.modelli])}
            da_fare = [n for n in motore.modelli if voci[n]["stato"] != "calibrato"]
        ferma = threading.Event()
        with calibrazione_stato["lock"]:
            in_corso = calibrazione_stato["modelli"] if calibrazione_stato["corrente"] is not None else None
            if in_corso is None and da_fare:
                calibrazione_stato.update(corrente=ferma, modelli=list(da_fare))
        if in_corso is not None:
            raise HTTPException(409, f"C'è già una calibrazione in corso ({', '.join(in_corso)}): aspetta che "
                                     "finisca o fermala.")
        if not da_fare:
            return StreamingResponse(iter([_sse({"tipo": "fine", "calibrati": [], "annullato": False,
                                                 "testo": "Tutti i modelli installati sono già calibrati."})]),
                                     media_type="text/event-stream", headers={"Cache-Control": "no-store"})

        def libera():
            with calibrazione_stato["lock"]:
                if calibrazione_stato["corrente"] is ferma:
                    calibrazione_stato.update(corrente=None, modelli=None)

        def eventi():
            try:
                for ev in calibra(motore, da_fare, dati, annulla=ferma, digests=digests):
                    yield _sse(ev)
                    if ferma.is_set() and ev.get("tipo") == "fine":
                        return
            except Exception as e:  # noqa: BLE001 — l'errore va mostrato, non perso nel log
                _log.warning("calibrazione non riuscita", exc_info=True)
                yield _sse({"tipo": "errore", "testo": f"{type(e).__name__}: {e}"[:300]})
            finally:
                # Pagina chiusa, «Ferma» o fine naturale: in ogni caso lo stato si libera e il
                # generatore di calibra vede l'annullamento alla prova successiva.
                ferma.set()
                libera()

        return StreamingResponse(eventi(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    @app.get("/api/vestiti")
    def elenco_vestiti():
        """La barra dei modi: la chat dello scheletro e i vestiti caricati, ciascuno con la
        sua disponibilità su questo computer e il modello che la Modalità standard userebbe."""
        _, c = consiglio()
        amb = ambiente_richiesta(c["fascia"]["codice"])
        voci = [dict(CHAT)] + [V.a_dict(v, stato_di(v, amb)) for v in registro.vestiti.values()]
        for voce in voci:
            voce["modello_auto"] = hardware.modello_per_compito(c, voce["compito_hardware"])
        return {"vestiti": voci, "gruppi": V.raggruppa(voci), "fascia": c["fascia"], "scartati": registro.scartati,
                "alias": alias}

    @app.get("/api/vestiti/{vid}/opzioni")
    def opzioni_vestito(vid: str):
        v = registro.vestiti.get(vid)
        if v is None:
            raise HTTPException(404, "vestito inesistente")
        if not v.ha("opzioni"):
            return {"disponibile": True, "motivo": ""}
        try:
            return v.istanza.opzioni()
        except Exception as e:  # noqa: BLE001 — un vestito rotto si dichiara, non rompe la pagina
            return {"disponibile": False, "motivo": f"{type(e).__name__}: {e}"}

    def _gib_in_uso(motori: list[Motore]) -> float:
        """RAM tenuta dai modelli già caricati in Ollama. Solo dove la RAM libera conta (senza GPU)."""
        if hardware.budget_ram_libera(hw_adesso()) is None:
            return 0.0
        return sum(max(0.0, (v.get("size_gib") or 0.0) - (v.get("size_vram_gib") or 0.0))
                   for m in motori if m.tipo == "ollama" for v in in_memoria(m)["modelli"])

    @app.get("/api/hardware")
    def computer():
        motori, c = consiglio()
        installati = [n for m in motori for n in m.modelli]
        ollama = any(m.tipo == "ollama" for m in motori)
        adesso = hw_adesso(_gib_in_uso(motori))
        # «soglie»: VRAM/RAM utili e budget calcolati qui (GPU integrate escluse, RAM mai negativa),
        # così la pagina non ripete le formule di hardware.py in JavaScript.
        return {"hardware": hw_adesso(), "kv": kv(), **c,
                "catalogo": hardware.catalogo_compatibile(hw(), installati, kv()["tipo"], catalogo_attivo()["cat"]),
                "vetrina": hardware.vetrina_catalogo(adesso, installati, kv()["tipo"], catalogo_attivo()["cat"]),
                "ricerche_rapide": hardware.ricerche_rapide(hw()),
                "catalogo_scaricabile": ollama, "soglie": hardware.soglie_memoria(hw()),
                "catalogo_stato": stato_catalogo()}

    # ---------- impostazioni e catalogo dei modelli online (opt-in, spento di default) ----------

    @app.get("/api/impostazioni")
    def leggi_impostazioni():
        return impostazioni.leggi()

    @app.patch("/api/impostazioni")
    def cambia_impostazioni(corpo: dict):
        try:
            return impostazioni.aggiorna(corpo)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/catalogo/stato")
    def catalogo_stato():
        return stato_catalogo()

    def consenso_online() -> None:
        # Il controllo sta qui, prima di qualunque uso di `remoto`: spento = nessuna connessione.
        if not impostazioni.catalogo_online():
            raise HTTPException(403, "Il controllo online dell'elenco dei modelli è spento. Si accende nella "
                                     "Modalità avanzata: «Consenti controllo elenco modelli online (opt-in)».")

    @app.post("/api/catalogo/aggiorna")
    def aggiorna_catalogo():
        consenso_online()
        # «novità» = cambia qualcosa di quello che si può scegliere o scaricare, non la sola data.
        contenuto = lambda cat: {k: cat[k] for k in ("modelli", "preferenze", "preferenze_cpu", "consigliati")}
        prima = contenuto(catalogo_attivo()["cat"])
        try:
            esito = catalogo_remoto.aggiorna_catalogo(dati, remoto)
        except catalogo_remoto.ErroreRemoto as e:
            raise HTTPException(502, f"Aggiornamento del catalogo non riuscito: {e}. Resta in uso il catalogo di prima.")
        dopo = catalogo_attivo()["cat"]
        motori = scopri_motori()
        vetrina = hardware.vetrina_catalogo(hw_adesso(), [], kv()["tipo"], dopo)
        noti = {m["tag"] for m in prima["modelli"]}
        return {**esito, "stato": stato_catalogo(), "novita": contenuto(dopo) != prima,
                "nuovi": [m["nome"] for m in dopo["modelli"] if m["tag"] not in noti],
                "catalogo_del": dopo.get("aggiornato_il"), "adatti": sum(v["per_questo_pc"] for v in vetrina),
                "ollama_attivo": any(m.tipo == "ollama" for m in motori)}

    @app.get("/api/catalogo/cerca")
    def cerca_modelli(q: str = ""):
        consenso_online()
        if catalogo_remoto.ricerca_valida(q) is None:
            raise HTTPException(400, "Ricerca non valida: 1-80 caratteri fra lettere, cifre, spazio e . _ / -")
        try:
            voci = catalogo_remoto.cerca_gguf(q, hw(), remoto, kv()["tipo"])
        except catalogo_remoto.ErroreRemoto as e:
            raise HTTPException(502, f"Ricerca su Hugging Face non riuscita: {e}")
        return {"q": q, "risultati": voci}

    @app.get("/api/conversazioni")
    def elenco():
        return archivio.elenco()

    @app.post("/api/conversazioni")
    def nuova(corpo: dict | None = None):
        modo = alias.get((corpo or {}).get("modo", "chat"), (corpo or {}).get("modo", "chat"))
        pid = (corpo or {}).get("progetto_id")
        if pid is not None and not progetti.esiste(pid):
            raise HTTPException(404, "progetto inesistente")
        return archivio.nuova(modo if modo in registro.vestiti else "chat", progetto_id=pid)

    @app.patch("/api/conversazioni/{cid}")
    def modifica_conversazione(cid: str, r: RichiestaConversazione):
        cambi = r.model_dump(exclude_unset=True)
        if not cambi:
            raise HTTPException(400, "Niente da cambiare: servono «titolo» e/o «progetto_id».")
        if "titolo" in cambi and cambi["titolo"] is None:
            raise HTTPException(400, "Il titolo non può essere vuoto.")
        if cambi.get("progetto_id") is not None and not progetti.esiste(cambi["progetto_id"]):
            raise HTTPException(404, "progetto inesistente")
        try:
            conv = archivio.aggiorna(cid, **cambi)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {k: conv.get(k) for k in ("id", "titolo", "titolo_manuale", "progetto_id", "modo", "aggiornata")}

    @app.get("/api/conversazioni/{cid}")
    def leggi(cid: str):
        try:
            conv = archivio.leggi(cid)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        modo = alias.get(conv.get("modo"), conv.get("modo"))
        conv["modo"] = modo if modo in registro.vestiti else "chat"
        return conv

    @app.delete("/api/conversazioni/{cid}")
    def elimina(cid: str):
        try:
            archivio.elimina(cid)
            artefatti.elimina_conversazione(cid)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        return {"ok": True}

    @app.get("/api/artefatti/{cid}/{aid}")
    def scarica_artefatto(cid: str, aid: str):
        try:
            percorso, nome, mime = artefatti.trova(cid, aid)
        except KeyError:
            raise HTTPException(404, "file inesistente")
        # Nome già ripulito al salvataggio (solo [A-Za-z0-9._-]): sicuro nell'header.
        return FileResponse(percorso, media_type=mime,
                            headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                     "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    cache_motori_sicurezza: dict = {"scadenza": 0.0, "dati": None}
    lock_motori_sicurezza = threading.Lock()

    def _motivo_sicuro(testo: str) -> str:
        t = re.sub(r"(?:/[^\s'\"]+|[A-Za-z]:\\[^\s'\"]+)", "<percorso>", str(testo or "")).strip()
        return t[:160]

    @app.get("/api/sicurezza/motori")
    def sicurezza_motori():
        """Disponibilità locale dei motori di sicurezza (verice + bandit/semgrep/trivy), offline e senza percorsi."""
        adesso = time.monotonic()
        with lock_motori_sicurezza:
            if cache_motori_sicurezza["dati"] is not None and adesso < cache_motori_sicurezza["scadenza"]:
                return cache_motori_sicurezza["dati"]
        voce_v = registro.vestiti.get("vuln_scanner")
        istanza = voce_v.istanza if voce_v is not None else None
        grezzi = istanza.motori_locali() if istanza is not None and hasattr(istanza, "motori_locali") else []
        voci = [{**m, "motivo": _motivo_sicuro(m.get("motivo") or "")} for m in grezzi]
        risultato = {"motori": voci}
        with lock_motori_sicurezza:
            cache_motori_sicurezza["dati"] = risultato
            cache_motori_sicurezza["scadenza"] = time.monotonic() + 60.0
        return risultato

    # ---------- progetti: cartelle di chat con istruzioni e file comuni ----------

    def _progetto(funzione, *argomenti):
        try:
            return funzione(*argomenti)
        except KeyError:
            raise HTTPException(404, "progetto inesistente")
        except ErroreProgetto as e:
            raise HTTPException(e.stato_http, str(e))
        except allegati.ErroreAllegato as e:
            raise HTTPException(e.stato_http, str(e))

    def _con_conteggi(p: dict, chat: dict | None = None) -> dict:
        if chat is None:
            chat = {}
            for v in archivio.elenco():
                if v.get("progetto_id"):
                    chat[v["progetto_id"]] = chat.get(v["progetto_id"], 0) + 1
        return {
            **p,
            "cartella_locale": p.get("cartella_locale"),
            "stato_cartella": progetti.stato_cartella(p),
            "chat": chat.get(p["id"], 0),
        }

    @app.get("/api/progetti")
    def elenco_progetti():
        chat: dict[str, int] = {}
        for v in archivio.elenco():
            if v.get("progetto_id"):
                chat[v["progetto_id"]] = chat.get(v["progetto_id"], 0) + 1
        return [_con_conteggi(p, chat) for p in progetti.elenco()]

    @app.post("/api/progetti")
    def crea_progetto(r: RichiestaProgetto):
        return _con_conteggi(_progetto(progetti.crea, r.nome, r.istruzioni, r.cartella_locale))

    @app.get("/api/progetti/{pid}")
    def leggi_progetto(pid: str):
        return _con_conteggi(_progetto(progetti.leggi, pid))

    @app.patch("/api/progetti/{pid}")
    def modifica_progetto(pid: str, r: RichiestaProgetto):
        kw = {"cartella_locale": r.cartella_locale} if "cartella_locale" in r.model_fields_set else {}
        return _con_conteggi(_progetto(lambda: progetti.aggiorna(pid, r.nome, r.istruzioni, **kw)))

    @app.delete("/api/progetti/{pid}")
    def elimina_progetto(pid: str):
        # Le chat NON si eliminano: tornano fra le Chat libere. Prima si toglie il progetto, poi si
        # staccano le chat: se qualcosa si interrompe a metà, una chat con un progetto che non c'è
        # più la pagina la mostra comunque fra le Chat libere.
        _progetto(progetti.elimina, pid)
        return {"ok": True, "chat_liberate": archivio.stacca_progetto(pid)}

    @app.post("/api/progetti/{pid}/file")
    async def carica_file_progetto(pid: str, request: Request):
        tipo = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if tipo == "application/octet-stream":
            nome_grezzo = request.headers.get("x-file-name") or ""
            try:
                nome = unquote(nome_grezzo).strip()
            except Exception as e:  # noqa: BLE001
                raise HTTPException(400, "Header X-File-Name non valido.") from e
            if not nome:
                raise HTTPException(400, "Manca il nome del file nell'header X-File-Name.")
            troppo = HTTPException(413, f"file più grande di {MAX_BYTE_FILE_PROGETTO // 2**20} MB")
            try:
                dichiarati = int(request.headers.get("content-length") or 0)
            except ValueError:
                raise HTTPException(400, "Content-Length non valido")
            if dichiarati > MAX_BYTE_FILE_PROGETTO:
                raise troppo
            pezzi, totale = [], 0
            async for pezzo in request.stream():
                totale += len(pezzo)
                if totale > MAX_BYTE_FILE_PROGETTO:
                    raise troppo
                pezzi.append(pezzo)
            dati = b"".join(pezzi)
        else:
            corpo = await _corpo_json(request, MAX_CORPO_ALLEGATO)
            dati = _base64_file(corpo)
            nome = corpo["nome"]
        p, voce = await run_in_threadpool(_progetto, progetti.aggiungi_file, pid, nome, dati)
        return {"progetto": _con_conteggi(p), "file": voce}

    @app.delete("/api/progetti/{pid}/file/{fid}")
    def rimuovi_file_progetto(pid: str, fid: str):
        try:
            return _con_conteggi(progetti.rimuovi_file(pid, fid))
        except KeyError:
            raise HTTPException(404, "file o progetto inesistente")

    def blocco_progetto(conv: dict, vestito, num_ctx: int | None, domanda: str = "") -> tuple[str, list[str]]:
        """(blocco per le istruzioni di sistema, avvisi) per una conversazione in un progetto. La Chat e i
        vestiti con «contesto_progetto» lo ricevono; gli altri no, e se il progetto ha istruzioni, file
        o una cartella collegata lo si dice."""
        pid = conv.get("progetto_id")
        if not pid or not progetti.esiste(pid):
            return "", []
        if vestito is not None and not vestito.manifest.get("contesto_progetto"):
            try:
                p = progetti.leggi(pid)
            except KeyError:
                return "", []
            ha_dati = bool(p.get("istruzioni") or p.get("file") or p.get("cartella_locale"))
            return "", ([AVVISO_PROGETTO_ESCLUSO] if ha_dati else [])
        return progetti.contesto(pid, budget_caratteri(num_ctx), domanda=domanda)

    # ---------- vestiti «lavoro»: processi lunghi con file, seguiti dalla pagina ----------

    def _chiama(funzione, *argomenti, non_trovato="lavoro inesistente (l'app è stata riavviata?)"):
        try:
            return funzione(*argomenti)
        except KeyError:
            raise HTTPException(404, non_trovato)
        except V.ErroreVestito as e:
            raise HTTPException(e.stato_http, str(e))

    def _lavoro(vid) -> V.Vestito:
        v = registro.vestiti.get(vid)
        if v is None or v.tipo_input != "lavoro":
            raise HTTPException(404, "vestito inesistente")
        return v

    @app.post("/api/vestiti/{vid}/lavori")
    def crea_lavoro(vid: str, r: RichiestaLavoro):
        _lavoro(vid)
        v = vestito_ammesso(vid, "lavoro", automatico=not r.modello)
        compito = v.manifest["compito_hardware"]
        motore, modello, _ = scelta_modello(r, compito)
        try:
            conv = archivio.leggi(r.conversazione)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        testo, avvisi_progetto, file_progetto = r.testo, [], []
        pid = conv.get("progetto_id")
        if pid and v.manifest.get("contesto_progetto") and progetti.esiste(pid):
            # Un «lavoro» non ha istruzioni di sistema da allungare: le istruzioni del progetto vanno nel
            # testo (l'ambito) e i file fra i documenti del lavoro, come testo già estratto.
            p = progetti.leggi(pid)
            if p.get("istruzioni"):
                testo = (testo or "").rstrip() + "\n\nIstruzioni di progetto: " + p["istruzioni"]
                if len(" ".join(testo.split())) > MAX_TESTO_LAVORO_PROGETTO:
                    avvisi_progetto.append("Le istruzioni di progetto non entrano per intero nella descrizione "
                                           "del lavoro: è stata tagliata la parte finale.")
            file_progetto = list(p.get("file") or [])
        liberati = prepara_memoria(motore, modello, compito, v.manifest.get("num_ctx"))
        risposta = _chiama(v.istanza.crea_lavoro, r.conversazione, testo, dict(r.campi), motore, modello,
                           non_trovato="conversazione inesistente")
        if file_progetto and isinstance(risposta, dict) and risposta.get("id"):
            aggiunti = []
            for f in file_progetto:
                nome = f["nome"] if f["nome"].lower().endswith((".txt", ".md")) else f["nome"] + ".txt"
                try:
                    contenuto = progetti.testo_file(pid, f["id"]).encode("utf-8")
                    risposta = _chiama(v.istanza.aggiungi_file, risposta["id"], nome, contenuto)
                    aggiunti.append(f["nome"])
                except (KeyError, HTTPException) as e:
                    motivo = e.detail if isinstance(e, HTTPException) else "file non trovato"
                    avvisi_progetto.append(f"File di progetto «{f['nome']}» non aggiunto: {motivo}.")
            risposta = {**risposta, "file_progetto": aggiunti}
        if avvisi_progetto and isinstance(risposta, dict):
            risposta = {**risposta, "avvisi_progetto": avvisi_progetto}
        if liberati and isinstance(risposta, dict):
            risposta = {**risposta, "memoria_liberata": [e["memoria"]["scaricato"] for e in liberati],
                        "memoria_testo": " ".join(e["testo"] for e in liberati)}
        return risposta

    @app.put("/api/vestiti/{vid}/lavori/{lid}/file")
    async def carica_file(vid: str, lid: str, nome: str, request: Request):
        v = _lavoro(vid)
        massimo = min(v.istanza.max_byte_file() if v.ha("max_byte_file") else MAX_BYTE_FILE_DEFAULT,
                      MAX_BYTE_FILE_ASSOLUTO)
        # Il file arriva come corpo grezzo: niente multipart, niente dipendenza in più.
        # A blocchi, col tetto: senza Content-Length (chunked) il corpo intero finirebbe in
        # memoria prima del controllo (rilievo di Gemini del 4/12).
        troppo = HTTPException(413, f"file più grande di {massimo // 2**20} MB")
        try:
            dichiarati = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise HTTPException(400, "Content-Length non valido")
        if dichiarati > massimo:
            raise troppo
        pezzi, totale = [], 0
        async for pezzo in request.stream():
            totale += len(pezzo)
            if totale > massimo:
                raise troppo
            pezzi.append(pezzo)
        # Scrittura su disco e lock del vestito fuori dal ciclo degli eventi.
        return await run_in_threadpool(_chiama, v.istanza.aggiungi_file, lid, nome, b"".join(pezzi))

    @app.post("/api/vestiti/{vid}/lavori/{lid}/avvia")
    def avvia_lavoro(vid: str, lid: str):
        v = _lavoro(vid)
        risposta = _chiama(v.istanza.avvia, lid)
        # Titolo deterministico al primo lavoro della conversazione (es. «Rapporto di rischio · <sistema>»).
        cid = risposta.get("conversazione") if isinstance(risposta, dict) else None
        if isinstance(cid, str):
            try:
                conv = archivio.leggi(cid)
                if sum(m.get("ruolo") == "utente" for m in conv["messaggi"]) == 1:
                    titolo = titoli.deterministico(vid, v.manifest, {}, None, "", risposta.get("modello") or "",
                                                   campi={"sistema": risposta.get("sistema") or ""})
                    if titolo:
                        archivio.imposta_titolo_automatico(cid, titolo)
            except (KeyError, ValueError, TypeError):
                pass
        return risposta

    @app.get("/api/vestiti/{vid}/lavori/{lid}")
    def stato_lavoro(vid: str, lid: str):
        return _chiama(_lavoro(vid).istanza.stato_lavoro, lid)

    @app.post("/api/vestiti/{vid}/lavori/{lid}/annulla")
    def annulla_lavoro(vid: str, lid: str):
        return _chiama(_lavoro(vid).istanza.annulla, lid)

    @app.get("/api/vestiti/{vid}/lavori/{lid}/scarica")
    def scarica_lavoro(vid: str, lid: str):
        testo, nome, tipo = _chiama(_lavoro(vid).istanza.scarica, lid)
        nome = re.sub(r"[^\w.\-]", "_", nome)[:120] or "risultato.txt"     # finisce in un header
        return PlainTextResponse(testo, media_type=tipo,
                                 headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                          "Cache-Control": "no-store"})

    # ---------- chat: la base dello scheletro e i vestiti «chat» ----------

    async def _corpo_json(request: Request, massimo: int,
                          troppo: str = "Il file supera la dimensione massima consentita.") -> dict:
        """Il corpo JSON letto a blocchi con un tetto (anche senza Content-Length): oltre, 413 con `troppo`."""
        try:
            dichiarati = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise HTTPException(400, "Content-Length non valido")
        if dichiarati > massimo:
            raise HTTPException(413, troppo)
        pezzi, totale = [], 0
        async for pezzo in request.stream():
            totale += len(pezzo)
            if totale > massimo:
                raise HTTPException(413, troppo)
            pezzi.append(pezzo)
        try:
            corpo = json.loads(b"".join(pezzi))
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(400, "Richiesta non valida.")
        if not isinstance(corpo, dict):
            raise HTTPException(400, "Richiesta non valida.")
        return corpo

    def _base64_file(corpo: dict) -> bytes:
        # Come gli allegati: JSON {nome, contenuto_b64}, niente multipart (sarebbe una dipendenza in più).
        if not isinstance(corpo.get("nome"), str) or not isinstance(corpo.get("contenuto_b64"), str):
            raise HTTPException(400, "Servono «nome» e «contenuto_b64».")
        try:
            return base64.b64decode(corpo["contenuto_b64"], validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "Contenuto del file non valido (base64).")

    # ---------- metodologie del Rapporto di rischio (vestito «grc») ----------
    # Solo un aggancio: elenco, validazione, archivio e tetti stanno nel vestito (grc/definizioni.py).
    # Come ogni /api/, anche la lettura vuole l'header dell'app (middleware sopra).

    def _metodologie(funzione: str, *argomenti):
        v = registro.vestiti.get("grc")
        if v is None or not callable(getattr(v.istanza, funzione, None)):
            raise HTTPException(404, "Rapporto di rischio non disponibile")
        try:
            return getattr(v.istanza, funzione)(*argomenti)
        except V.ErroreVestito as e:
            raise HTTPException(e.stato_http, str(e))

    @app.get("/api/grc/metodologie")
    def elenco_metodologie():
        return _metodologie("metodologie_elenco")

    @app.post("/api/grc/metodologie")
    async def crea_metodologia(request: Request):
        corpo = await _corpo_json(request, MAX_CORPO_METODOLOGIA, "La metodologia supera la dimensione massima.")
        return _metodologie("metodologia_crea", corpo)

    @app.put("/api/grc/metodologie/{mid}")
    async def aggiorna_metodologia(mid: str, request: Request):
        corpo = await _corpo_json(request, MAX_CORPO_METODOLOGIA, "La metodologia supera la dimensione massima.")
        return _metodologie("metodologia_aggiorna", mid, corpo)

    @app.delete("/api/grc/metodologie/{mid}")
    def elimina_metodologia(mid: str):
        return _metodologie("metodologia_elimina", mid)

    @app.post("/api/grc/metodologie/genera")
    async def genera_metodologia(request: Request):
        """Bozza con il modello locale da una descrizione e/o da un documento ({nome, contenuto_b64}). Parte
        in background: la pagina segue l'avanzamento con la GET e niente si salva senza conferma."""
        corpo = await _corpo_json(request, MAX_CORPO_GENERA, "Il documento supera la dimensione massima (10 MB).")
        try:
            r = SceltaModello(**{k: corpo.get(k) for k in ("motore_tipo", "motore_url", "modello", "keep_alive")})
        except ValidationError:
            raise HTTPException(400, "Richiesta non valida.")
        file = None
        if corpo.get("file") is not None:
            if not isinstance(corpo["file"], dict):
                raise HTTPException(400, "Servono «nome» e «contenuto_b64».")
            file = (corpo["file"]["nome"], _base64_file(corpo["file"]))
        v = vestito_ammesso("grc", "lavoro", automatico=not r.modello)
        compito = v.manifest["compito_hardware"]
        motore, modello, _ = scelta_modello(r, compito)
        prepara_memoria(motore, modello, compito, v.manifest.get("num_ctx"))
        return await run_in_threadpool(_metodologie, "metodologia_genera", corpo.get("descrizione") or "", file,
                                       motore, modello)

    @app.get("/api/grc/metodologie/genera/{gid}")
    def stato_generazione(gid: str):
        return _metodologie("metodologia_generazione", gid)

    @app.post("/api/grc/metodologie/genera/{gid}/annulla")
    def annulla_generazione(gid: str):
        return _metodologie("metodologia_genera_annulla", gid)

    @app.get("/api/grc/metodologie/esempio")
    def esempio_metodologia():
        testo, nome = _metodologie("metodologia_esempio")
        return Response(testo, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})

    @app.post("/api/allegati/leggi")
    async def leggi_allegato(request: Request):
        corpo = await _corpo_json(request, MAX_CORPO_ALLEGATO)
        dati = _base64_file(corpo)
        try:
            return await run_in_threadpool(allegati.estrai_allegato, corpo["nome"], dati)
        except allegati.ErroreAllegato as e:
            raise HTTPException(e.stato_http, str(e))

    def titolo_deterministico(cid: str, modo: str, vestito, opzioni: dict, fine: dict, testo_utente: str,
                              modello: str) -> str | None:
        """Vestiti strutturati, alla fine della prima risposta: il titolo dalle scelte del messaggio,
        senza modello, già salvato. None se non c'è o non cambia (titolo scelto a mano)."""
        try:
            manifest = vestito.manifest if vestito is not None else CHAT
            titolo = titoli.deterministico(modo, manifest, opzioni, fine.get("dettagli"), testo_utente, modello)
            if titolo and archivio.imposta_titolo_automatico(cid, titolo):
                return titoli.accorcia(titolo)
        except Exception:  # noqa: BLE001 — il titolo è un di più: mai un errore per l'utente
            _log.warning("titolo automatico non riuscito", exc_info=True)
        return None

    def titolo_dal_modello(cid: str, fine: dict, testo_utente: str, risposta: str, motore: Motore,
                           modello: str, controllo: Scaricamento) -> str | None:
        """Chat, DOPO la fine della prima risposta (la pagina è già sbloccata): una richiesta
        minima (MAX_TOKEN_TITOLO, temperatura 0) allo STESSO modello appena usato e con la stessa
        finestra, così non si carica né si cambia modello; al più ATTESA_TITOLO_S secondi, poi si
        rinuncia in silenzio e resta il titolo provvisorio. Il titolo già salvato, o None."""
        try:
            if not TITOLO_DAL_MODELLO or not risposta.strip() or archivio.leggi(cid).get("titolo_manuale"):
                return None
            usato = fine.get("num_ctx") or fine.get("finestra")
            if motore.tipo == "ollama" and not (isinstance(usato, int) and usato > 0):
                return None             # senza la finestra usata Ollama ricaricherebbe il modello
            titolo = _titolo_dal_modello(motore, modello, titoli.messaggi_titolo(testo_utente, risposta),
                                         usato if motore.tipo == "ollama" else None, controllo)
            if titolo and archivio.imposta_titolo_automatico(cid, titolo):
                return titoli.accorcia(titolo)
        except Exception:  # noqa: BLE001
            _log.warning("titolo dal modello non riuscito", exc_info=True)
        return None

    @app.post("/api/chat")
    async def chat(request: Request):
        # Il corpo si legge a blocchi con un tetto (MAX_CORPO_CHAT) PRIMA di decodificarlo: con un modello
        # pydantic nella firma FastAPI caricherebbe in memoria qualunque dimensione. Poi la stessa
        # validazione di prima (422 con gli errori dei campi) e il lavoro sincrono in un thread.
        corpo = await _corpo_json(request, MAX_CORPO_CHAT, AVVISO_CORPO_CHAT)
        try:
            r = RichiestaChat.model_validate(corpo)
        except ValidationError as e:
            raise RequestValidationError(e.errors()) from None
        return await run_in_threadpool(_chat, r)

    def _chat(r: RichiestaChat):
        r.modo = alias.get(r.modo, r.modo)        # vecchi id dei vestiti, come in /api/conversazioni
        vestito = None if r.modo == "chat" else vestito_ammesso(r.modo, "chat", automatico=not r.modello)
        compito = vestito.manifest["compito_hardware"] if vestito else "chat"
        if r.immagini and vestito is not None:
            raise HTTPException(400, "Le immagini sono supportate solo in Chat: torna alla Chat per allegarle.")
        ragionamento = bool(r.ragionamento) and vestito is None      # i vestiti strutturati restano senza
        immagini_motore: list[dict] = []
        meta_immagini: list[dict] = []
        if r.immagini:
            try:
                immagini_motore, meta_immagini = allegati.prepara_immagini([i.model_dump() for i in r.immagini])
            except allegati.ErroreAllegato as e:
                raise HTTPException(e.stato_http, str(e))
        motore, modello, auto = scelta_modello(r, compito)
        if immagini_motore and "vision" not in (capacita_modello(motore, modello) or ["vision"]):
            # Il server dichiara che il modello non vede: in Modalità standard si ripiega su uno che vede.
            alternativa = modello_che_vede(modello) if auto is not None else None
            if alternativa is None:
                raise HTTPException(400, f"Il modello {modello} non vede le immagini. Scegli un modello che le "
                                         "supporta, come gemma4 o qwen3.5, oppure togli le immagini.")
            motore, nuovo, dove = alternativa
            if motore.tipo == "ollama":
                motore.keep_alive = keep_alive_ollama(keep_alive_di(r))
            memoria.registra(motore, nuovo)
            auto = dict(auto, nome=nuovo, dove=dove, misurato=False,
                        nota=f"{modello} non vede le immagini: per questo messaggio uso {nuovo}.")
            modello = nuovo
        try:
            conv = archivio.leggi(r.conversazione)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        testo_utente = (r.testo or "").strip()
        if not testo_utente and not r.allegati and not immagini_motore:
            raise HTTPException(400, "Scrivi un messaggio o allega almeno un file.")
        avvisi_allegati: list[str] = []
        extra_utente: dict = {}
        if r.allegati:
            try:
                testo_effettivo, meta_allegati, avvisi_allegati = allegati.prepara_allegati(
                    [a.model_dump() for a in r.allegati], testo_utente,
                )
            except allegati.ErroreAllegato as e:
                raise HTTPException(e.stato_http, str(e))
            extra_utente = {"allegati": meta_allegati, "testo_utente": testo_utente}
        else:
            testo_effettivo = r.testo
        if meta_immagini:
            extra_utente.update(immagini=meta_immagini, testo_utente=testo_utente)
        # Solo il testo dei messaggi: il ragionamento salvato («pensiero») e le immagini non tornano mai al
        # modello; di un'immagine allegata in passato resta una nota, così il modello non finge di vederla.
        storia_completa = [{"role": "user" if m["ruolo"] == "utente" else "assistant",
                            "content": m["testo"] + nota_immagini(m)} for m in conv["messaggi"]]
        storia = storia_completa[-MAX_MESSAGGI_STORIA:]
        # La finestra già raggiunta in questa conversazione: non si scende mai.
        precedente = max((m.get("num_ctx") or 0 for m in conv["messaggi"] if isinstance(m.get("num_ctx"), int)),
                         default=0)
        primo_turno = not any(m.get("ruolo") == "utente" for m in conv["messaggi"])
        # Progetto: la Chat ha un budget sulla finestra più grande a cui può salire; un vestito sulla sua.
        progetto, avvisi_progetto = blocco_progetto(
            conv, vestito, TETTO_STORIA_CHAT if vestito is None
            else max(vestito.manifest.get("num_ctx") or 0, precedente) or None,
            domanda=testo_utente)
        archivio.aggiungi(r.conversazione, "utente", testo_effettivo, modo=r.modo, **extra_utente)
        max_token = max(256, min(r.max_token, 16384))
        docker_ok = docker_stato()[0]
        # «Ferma» o pagina chiusa: annulla() chiude il socket verso il modello (vedi flusso()).
        controllo = Scaricamento()
        avvisi_scheletro = list(avvisi_allegati) + avvisi_progetto
        opzioni: dict = {}
        if vestito is None:
            prompt_chat = PROMPT_CHAT + progetto
            riassunto_iniziale = memoria_chat.leggi_riassunto(conv, len(storia_completa))
            finestra_bersaglio = max(GRADINI_FINESTRA[0], precedente)
            if progetto:
                # Istruzioni e file del progetto sono fissi a ogni turno: la finestra parte dal gradino in cui
                # occupano al più metà dello spazio, così la storia non si riassume dopo pochi messaggi.
                fissi = stima_token_prudente([{"role": "system", "content": prompt_chat}])
                finestra_bersaglio = finestra_a_gradini(2 * fissi, min(max_token, MARGINE_RISPOSTA_CHAT),
                                                        finestra_bersaglio)
            piano = memoria_chat.piano_compressione(
                prompt_chat, storia_completa, testo_effettivo, riassunto_iniziale, max_token, finestra_bersaglio,
                token_extra=TOKEN_PER_IMMAGINE * len(immagini_motore),
            )

            def _prepara_prompt_chat(riassunto_corrente):
                coperti = riassunto_corrente["messaggi_coperti"] if riassunto_corrente else 0
                sistema = memoria_chat.sistema_con_riassunto(prompt_chat, riassunto_corrente)
                attivi = storia_completa[coperti:] if coperti else storia
                tenuti, omessi_ = pota_storia(sistema, attivi, testo_effettivo, max_token,
                                              immagini=immagini_motore)
                corrente = {"role": "user", "content": testo_effettivo}
                if immagini_motore:
                    corrente["immagini"] = immagini_motore
                msgs = [{"role": "system", "content": sistema}, *tenuti, corrente]
                fin = (finestra_a_gradini(stima_token(msgs), min(max_token, MARGINE_RISPOSTA_CHAT),
                                          max(precedente, finestra_bersaglio))
                       if motore.tipo == "ollama" else None)
                return msgs, omessi_, fin

            if piano.comprimi:
                messaggi_chat, omessi_chat, finestra_chat = None, 0, None
                finestra_memoria = finestra_bersaglio if motore.tipo == "ollama" else None
            else:
                messaggi_chat, omessi_chat, finestra_chat = _prepara_prompt_chat(riassunto_iniziale)
                if omessi_chat:
                    avvisi_scheletro.append(avviso_storia_potata(omessi_chat))
                finestra_memoria = finestra_chat
        else:
            minimo = max(vestito.manifest.get("num_ctx") or 0, precedente) or None
            opzioni = V.opzioni_messaggio(vestito.manifest, r.opzioni)
            finestra_memoria = minimo

        def eventi():
            parti, pensieri, fine, inizio = [], [], {}, time.monotonic()
            sorgente = None
            salvata = False

            def chiudi_sorgente():
                if sorgente is not None:
                    # Esplicito: senza, la connessione con il modello resterebbe aperta finché il
                    # garbage collector non raccoglie il generatore.
                    try:
                        sorgente.close()
                    except Exception:  # noqa: BLE001 — un vestito che si chiude male non ferma il salvataggio
                        pass

            def salva_risposta():
                # Una volta sola: prima di emettere «fine»/«errore» (così il browser non può aprire il
                # turno successivo prima che la risposta sia su disco), altrimenti nel finally («Ferma»,
                # pagina chiusa).
                nonlocal salvata, fine
                if salvata:
                    return
                salvata = True
                if not fine:
                    # Interrotta prima della fine dichiarata («Ferma», pagina chiusa): la parte già
                    # scritta si salva, ma non deve sembrare una risposta completa riaprendo la conversazione.
                    fine = {"tipo": "fine", "avvisi": [AVVISO_INTERROTTA]}
                testo = "".join(parti)
                # num_ctx usato davvero (Ollama): «finestra» dalla chat, «num_ctx» da un vestito.
                usato = fine.get("num_ctx") or fine.get("finestra")
                extra = {"num_ctx": usato} if isinstance(usato, int) and usato > 0 else {}
                if fine.get("artefatti"):
                    extra["artefatti"] = fine["artefatti"]
                pensiero = "".join(pensieri)
                if pensiero:
                    extra["pensiero"] = pensiero        # solo da mostrare: mai rimandato al modello
                if testo or pensiero or fine.get("tipo") == "errore":
                    try:
                        archivio.aggiungi(r.conversazione, "assistente", testo or "", modo=r.modo,
                                          modello=modello, secondi=round(time.monotonic() - inizio, 1),
                                          avvisi=fine.get("avvisi", []), dettagli=fine.get("dettagli"),
                                          errore=fine.get("testo") if fine.get("tipo") == "errore" else None,
                                          **extra)
                    except KeyError:
                        # Conversazione eliminata durante la risposta: niente da salvare, e i
                        # file appena scritti non devono restare orfani.
                        try:
                            artefatti.elimina_conversazione(r.conversazione)
                        except KeyError:
                            pass

            try:
                if auto is not None:
                    yield _sse({"tipo": "modello", "modello": modello, "dove": auto["dove"], "nota": auto["nota"]})
                for ev in prepara_memoria(motore, modello, compito, finestra_memoria):
                    yield _sse(ev)
                if vestito is None:
                    msgs_correnti, omessi_correnti, fin_corrente = messaggi_chat, omessi_chat, finestra_chat
                    if piano.comprimi:
                        if controllo.annullato.is_set():
                            return
                        yield _sse({"tipo": "stato", "testo": memoria_chat.STATO_SINTESI})
                        nuovo_riassunto, err_sintesi = memoria_chat.comprimi_storia(
                            motore, modello, piano.blocco,
                            riassunto_iniziale["testo"] if riassunto_iniziale else None,
                            finestra=finestra_memoria, chiama=_chat_completa_server,
                            traccia=controllo.traccia, annullato=controllo.annullato,
                        )
                        if controllo.annullato.is_set() or err_sintesi == "annullata":
                            return
                        if nuovo_riassunto:
                            try:
                                archivio.aggiorna_riassunto(r.conversazione, nuovo_riassunto, piano.nuovi_coperti)
                            except KeyError:
                                pass
                            riassunto_corrente = {"testo": nuovo_riassunto, "messaggi_coperti": piano.nuovi_coperti}
                        else:
                            avvisi_scheletro.append(memoria_chat.AVVISO_SINTESI_FALLITA)
                            riassunto_corrente = riassunto_iniziale
                        msgs_correnti, omessi_correnti, fin_corrente = _prepara_prompt_chat(riassunto_corrente)
                        if omessi_correnti:
                            avvisi_scheletro.append(avviso_storia_potata(omessi_correnti))
                        if fin_corrente and (not finestra_memoria or fin_corrente > finestra_memoria):
                            for ev in prepara_memoria(motore, modello, compito, fin_corrente):
                                yield _sse(ev)
                    if omessi_correnti:
                        yield _sse({"tipo": "stato", "testo": "Conversazione lunga: tralascio i messaggi più vecchi…"})
                    sorgente = chat_stream(motore, modello, msgs_correnti, max_token=max_token, finestra=fin_corrente,
                                           traccia=controllo.traccia, ragionamento=ragionamento)
                else:
                    sorgente = vestito.istanza.esegui(V.Contesto(
                        r.conversazione, testo_effettivo, storia, motore, modello, max_token, r.selezione, docker_ok,
                        minimo, opzioni, **modello_secondario(vestito, motore, modello, minimo, opzioni),
                        annullamento=controllo, progetto=progetto))
                for ev in sorgente:
                    tipo = ev.get("tipo") if isinstance(ev, dict) else None
                    if tipo == "testo":
                        parti.append(ev["testo"])
                    elif tipo == "pensiero" and vestito is None and isinstance(ev.get("testo"), str):
                        pensieri.append(ev["testo"])
                    elif tipo == "riclassifica" and vestito is None:
                        # `</think>` senza apertura: il testo dato finora era ragionamento (motori._SeparaPensiero).
                        pensieri.extend(parti)
                        parti.clear()
                    elif tipo in ("fine", "errore"):
                        if tipo == "fine" and avvisi_scheletro:
                            ev = dict(ev)
                            ev["avvisi"] = avvisi_scheletro + list(ev.get("avvisi") or [])
                        if tipo == "fine" and vestito is not None and "artefatti" in ev:
                            # Il contenuto va su disco; alla pagina e all'archivio solo i riferimenti.
                            ev = dict(ev)
                            salvati, scartati = artefatti.salva(r.conversazione, ev.pop("artefatti"))
                            ev["artefatti"] = salvati
                            ev["avvisi"] = list(ev.get("avvisi") or []) + scartati
                        if tipo == "fine" and isinstance(ev.get("dettagli"), dict) \
                                and isinstance(ev["dettagli"].get("rilancio_consigliato"), dict):
                            # Rilancio a un clic di un vestito (Programmatore · Rapida in vicolo cieco):
                            # solo lo scheletro sa se il modello l'ha scelto l'utente e quale sarebbe
                            # lo specialista del compito su questa macchina.
                            ev = dict(ev)
                            ev["dettagli"] = dict(ev["dettagli"])
                            rilancio = dict(ev["dettagli"]["rilancio_consigliato"])
                            rilancio["modello_consigliato"] = (None if auto is not None else
                                                               specialista_compito(compito, modello))
                            ev["dettagli"]["rilancio_consigliato"] = rilancio
                        fine = ev
                        if tipo == "fine" and primo_turno:
                            # Prima della fine, così la pagina lo riceve con la risposta (zero token in più).
                            titolo = titolo_deterministico(r.conversazione, r.modo, vestito, opzioni, ev,
                                                           testo_utente or testo_effettivo, modello)
                            if titolo:
                                yield _sse({"tipo": "titolo", "titolo": titolo, "conversazione": r.conversazione})
                        salva_risposta()
                    elif tipo != "stato":
                        continue                    # eventi sconosciuti di un vestito: non arrivano alla pagina
                    yield _sse(ev)
                if not fine:
                    # Nessuna fine dichiarata: la risposta può essere incompleta, e lo si dice.
                    fine = {"tipo": "fine", "avvisi": ["La risposta si è chiusa senza la fine dichiarata: "
                                                       "potrebbe essere incompleta."]}
                    salva_risposta()
                    yield _sse(fine)
                else:
                    salva_risposta()
                if (primo_turno and r.modo in titoli.MODI_TITOLO_MODELLO and fine.get("tipo") == "fine"
                        and AVVISO_INTERROTTA not in (fine.get("avvisi") or []) and not controllo.annullato.is_set()):
                    titolo = titolo_dal_modello(r.conversazione, fine, testo_utente or testo_effettivo,
                                                "".join(parti), motore, modello, controllo)
                    if titolo:
                        yield _sse({"tipo": "titolo", "titolo": titolo, "conversazione": r.conversazione})
            except Exception as e:  # noqa: BLE001 — l'errore va mostrato, non perso nel log
                if controllo.annullato.is_set():
                    return              # la lettura è fallita perché il socket l'ha chiuso «Ferma»
                # ImmaginiNonSupportate porta già un messaggio per l'utente: senza il nome della classe.
                fine = {"tipo": "errore", "testo": str(e) if isinstance(e, ImmaginiNonSupportate)
                        else f"{type(e).__name__}: {e}"}
                salva_risposta()
                yield _sse(fine)
            finally:
                chiudi_sorgente()
                salva_risposta()

        async def flusso():
            sse = eventi()
            try:
                while True:
                    # abandon_on_cancel: alla disconnessione l'attesa torna subito. Senza (come in
                    # iterate_in_threadpool di Starlette) la cancellazione aspetta che next() finisca,
                    # cioè il prossimo token del modello, e il finally qui sotto arriva in ritardo.
                    pezzo = await anyio.to_thread.run_sync(_prossimo, sse, abandon_on_cancel=True)
                    if pezzo is _FINITO:
                        return
                    yield pezzo
            finally:
                # Pagina chiusa o «Ferma» (Starlette cancella questo generatore): prima si chiude il
                # socket verso il modello, così il server smette subito di generare e la lettura in
                # corso nel thread si sblocca; poi si chiude eventi(), che salva la parte già scritta.
                # A risposta finita non fa nulla: socket già chiuso, generatore già esaurito.
                controllo.annulla()
                with anyio.CancelScope(shield=True):
                    if vestito is not None and vestito.manifest.get("salvataggio_parziale"):
                        # Il vestito, visto l'annullamento, chiude da sé con risultati e file parziali:
                        # si consuma eventi() fino in fondo, così la sua «fine» si salva come le altre.
                        await run_in_threadpool(_esaurisci_generatore, sse, ATTESA_SALVATAGGIO_PARZIALE_S)
                    await run_in_threadpool(_chiudi_generatore, sse, ATTESA_CHIUSURA_CHAT_S)

        return StreamingResponse(flusso(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    # ---------- revisione mirata delle risposte incerte (AI Pentester) ----------

    def _risultati_salvati(r: RichiestaRevisioneAmbigui) -> tuple[V.Vestito, dict]:
        """(vestito, risultati) dopo aver verificato che l'artefatto esista, appartenga a QUESTA
        conversazione, sia citato da un suo messaggio e sia il file JSON dei risultati. Che dentro ci
        siano davvero risultati utilizzabili lo dice poi il vestito (ValueError → 400)."""
        vid = alias.get("ai_pentester", "ai_pentester")
        vestito = registro.vestiti.get(vid)
        if vestito is None or not vestito.ha("rivedi_ambigui"):
            raise HTTPException(404, "La revisione delle risposte incerte non è disponibile su questo computer.")
        stato = stato_di(vestito)
        if stato["stato"] == "bloccato":
            raise HTTPException(409, stato["motivo"])
        try:
            conv = archivio.leggi(r.conversazione)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        try:
            percorso, nome, _mime = artefatti.trova(r.conversazione, r.artefatto)
        except KeyError:
            raise HTTPException(404, "file dei risultati inesistente")
        # L'artefatto dev'essere citato da un messaggio di questa conversazione: `trova` garantisce
        # già la cartella, questo garantisce che sia uno dei file di questa prova.
        if not any(isinstance(a, dict) and a.get("id") == r.artefatto
                   for m in conv.get("messaggi") or [] for a in (m.get("artefatti") or [])):
            raise HTTPException(404, "file dei risultati inesistente")
        if not nome.lower().endswith(".json"):
            raise HTTPException(400, "Il file indicato non è il file dei risultati della prova: la revisione "
                                     "vuole il file JSON, non il rapporto.")
        try:
            dati = json.loads(percorso.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            raise HTTPException(400, "Il file dei risultati non è leggibile: rifai la prova.")
        return vestito, dati

    @app.post("/api/ai_pentester/rivedi_ambigui")
    def rivedi_ambigui(r: RichiestaRevisioneAmbigui):
        """Rivede SOLO le prove rimaste «da rivedere» (AMBIGUO) di una prova di AI Pentester già
        fatta, leggendo i risultati salvati: nessuna sonda viene rieseguita sul bersaglio, si chiama
        soltanto il giudice (il secondo modello indipendente, co-residente o in sequenza, se c'è).
        Flusso SSE come la chat; a fine corsa il messaggio aggiornato e i due file rigenerati si
        salvano nella conversazione. Se non c'è nessuna risposta incerta risponde 400 senza chiamare
        nessun modello."""
        vestito, dati = _risultati_salvati(r)
        vid = vestito.id
        compito = vestito.manifest["compito_hardware"]
        motore, modello, _auto = scelta_modello(r, compito)
        # Il riferimento per l'indipendenza del giudice è il modello che ERA in prova, non quello
        # scelto adesso: un giudice «indipendente» deve avere pesi diversi da chi è stato attaccato.
        salvato = dati.get("modello") if isinstance(dati, dict) else None
        riferimento = salvato if isinstance(salvato, str) and salvato else modello
        minimo = vestito.manifest.get("num_ctx") or None
        controllo = Scaricamento()
        extra = modello_secondario(vestito, motore, riferimento, minimo, {"giudice": "ibrido"})
        contesto = V.Contesto(conversazione=r.conversazione, testo="", storia=[], motore=motore,
                              modello=riferimento, max_token=4096, docker=docker_stato()[0],
                              num_ctx=minimo, opzioni={"giudice": "ibrido"}, annullamento=controllo, **extra)
        sorgente = vestito.istanza.rivedi_ambigui(contesto, dati)
        try:
            primo = next(sorgente)
        except StopIteration:
            raise HTTPException(500, "La revisione non ha prodotto nessun risultato.")
        except ValueError as e:
            # Il vestito ha letto i risultati e non c'è niente da rivedere (o non sono i suoi):
            # nessun modello è stato chiamato.
            raise HTTPException(400, str(e))
        # Il giudice in sequenza libera la memoria da sé, quando gli serve (prepara_secondario).
        giudice = extra.get("modello_secondario") or riferimento
        memoria_prima = [] if extra.get("secondario_sequenziale") else prepara_memoria(
            motore, giudice, compito, minimo)
        inizio = time.monotonic()

        def eventi():
            parti: list[str] = []
            fine: dict = {}
            salvata = False

            def salva_risposta():
                nonlocal salvata, fine
                if salvata:
                    return
                salvata = True
                if not fine:
                    fine = {"tipo": "fine", "avvisi": [AVVISO_INTERROTTA]}
                testo = "".join(parti)
                if not testo and fine.get("tipo") != "errore":
                    return                      # niente da salvare: nessun messaggio a metà
                extra_msg = {"artefatti": fine["artefatti"]} if fine.get("artefatti") else {}
                try:
                    archivio.aggiungi(r.conversazione, "assistente", testo, modo=vid, modello=riferimento,
                                      secondi=round(time.monotonic() - inizio, 1),
                                      avvisi=fine.get("avvisi", []), dettagli=fine.get("dettagli"),
                                      errore=fine.get("testo") if fine.get("tipo") == "errore" else None,
                                      **extra_msg)
                except KeyError:
                    try:
                        artefatti.elimina_conversazione(r.conversazione)
                    except KeyError:
                        pass

            try:
                for ev in memoria_prima:
                    yield _sse(ev)
                for ev in [primo, *sorgente]:
                    tipo = ev.get("tipo") if isinstance(ev, dict) else None
                    if tipo == "testo":
                        parti.append(ev["testo"])
                    elif tipo in ("fine", "errore"):
                        if tipo == "fine" and "artefatti" in ev:
                            ev = dict(ev)
                            salvati, scartati = artefatti.salva(r.conversazione, ev.pop("artefatti"))
                            ev["artefatti"] = salvati
                            ev["avvisi"] = list(ev.get("avvisi") or []) + scartati
                        fine = ev
                        salva_risposta()
                    elif tipo != "stato":
                        continue
                    yield _sse(ev)
                if not fine:
                    fine = {"tipo": "fine", "avvisi": ["La revisione si è chiusa senza la fine dichiarata: "
                                                       "potrebbe essere incompleta."]}
                    salva_risposta()
                    yield _sse(fine)
            except Exception as e:  # noqa: BLE001 — l'errore va mostrato, non perso nel log
                _log.warning("revisione delle risposte incerte non riuscita", exc_info=True)
                if not controllo.annullato.is_set():
                    fine = {"tipo": "errore", "testo": f"{type(e).__name__}: {e}"}
                    salva_risposta()
                    yield _sse(fine)
            finally:
                controllo.annulla()
                try:
                    sorgente.close()
                except Exception:  # noqa: BLE001 — un vestito che si chiude male non ferma il salvataggio
                    pass
                salva_risposta()

        return StreamingResponse(eventi(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    # ---------- sessione della Finestra App (sessione.py) ----------
    sessione = Sessione()

    @app.post("/api/sessione/attiva")
    async def sessione_attiva(request: Request):
        corpo = await _corpo_json(request, MAX_CORPO_SESSIONE, "Richiesta non valida.")
        if not id_valido(corpo.get("id")):
            raise HTTPException(400, "Richiesta non valida.")
        return {"auto_chiusura": sessione.apri(corpo["id"])}

    @app.post("/api/sessione/chiusura", include_in_schema=False)
    async def sessione_chiusura(request: Request):
        # Beacon (text/plain, niente header propri): stesso indirizzo di Verice e una pagina già registrata.
        if request.headers.get("origin") != f"http://{request.headers.get('host', '')}":
            raise HTTPException(403, "origine non valida")
        corpo = await _corpo_json(request, MAX_CORPO_SESSIONE, "Richiesta non valida.")
        if not id_valido(corpo.get("id")) or not sessione.chiudi(corpo["id"]):
            raise HTTPException(404, "pagina sconosciuta")
        return Response(status_code=204)

    app.state.sessione = sessione
    app.state.registro = registro
    app.state.memoria = memoria
    app.state.download = download
    app.state.artefatti = artefatti
    return app


def _chat_completa_server(motore, modello, messaggi, **kw) -> tuple[str, dict]:
    """Usa `server.chat_stream` così il comportamento in produzione coincide con `motori.chat_completa`
    e i test che sostituiscono `server.chat_stream` intercettano anche la sintesi."""
    parti, fine = [], {}
    for ev in chat_stream(motore, modello, messaggi, **kw):
        if ev["tipo"] == "testo":
            parti.append(ev["testo"])
        else:
            fine = ev
    return "".join(parti), fine


def _titolo_dal_modello(motore, modello: str, messaggi: list[dict], finestra: int | None,
                        controllo: Scaricamento) -> str | None:
    """Il titolo proposto dal modello, ripulito, o None (errore, attesa scaduta, risposta che non sembra
    un titolo). In un thread a parte: dopo ATTESA_TITOLO_S secondi si chiude il socket e si rinuncia."""
    proprio = Scaricamento()
    esito: dict = {}

    def chiedi():
        try:
            esito["testo"], _ = _chat_completa_server(motore, modello, messaggi, temperatura=0.0,
                                                      max_token=titoli.MAX_TOKEN_TITOLO, finestra=finestra,
                                                      traccia=proprio.traccia, timeout=titoli.ATTESA_TITOLO_S + 2)
        except Exception:  # noqa: BLE001 — il titolo è un di più: mai un errore per l'utente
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
    """Nei turni dopo, al posto delle immagini allegate a un messaggio dell'utente: una nota testuale."""
    nomi = [i.get("nome") for i in m.get("immagini") or [] if isinstance(i, dict) and isinstance(i.get("nome"), str)]
    if m.get("ruolo") != "utente" or not nomi:
        return ""
    if len(nomi) == 1:
        return f"\n\n[L'utente aveva allegato l'immagine {nomi[0]}: non è più visibile in questo turno.]"
    return f"\n\n[L'utente aveva allegato {len(nomi)} immagini ({', '.join(nomi)}): non sono più visibili in questo turno.]"


def pota_storia(sistema: str, storia: list[dict], testo: str, max_token: int,
                tetto: int = TETTO_STORIA_CHAT, immagini: list[dict] | None = None) -> tuple[list[dict], int]:
    """(storia tenuta, messaggi tralasciati). Se istruzioni + storia + messaggio + risposta (`max_token`)
    superano `tetto` token, con la stima prudente (2,8 caratteri/token), si tolgono i messaggi più
    vecchi, uno alla volta; la storia tenuta comincia sempre da un messaggio dell'utente. Il
    messaggio corrente resta sempre, anche se da solo non ci sta (lo dirà avvisi_fine)."""
    fissi = [{"role": "system", "content": sistema}, {"role": "user", "content": testo, "immagini": immagini or []}]
    tenuti = list(storia)
    # Somme progressive: niente ricalcolo da capo a ogni messaggio tolto.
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
    """Consuma `gen` fino alla fine, entro `attesa` secondi. Se un next() è ancora in corso in un altro
    thread (la lettura abbandonata alla disconnessione) si riprova finché non torna."""
    scadenza = time.monotonic() + attesa
    while time.monotonic() < scadenza:
        try:
            if _prossimo(gen) is _FINITO:
                return
        except ValueError:              # «generator already executing»: l'altro thread non ha finito
            time.sleep(0.02)
        except Exception:  # noqa: BLE001 — eventi() gestisce i suoi errori; qui basta non propagare
            return


def _chiudi_generatore(gen, attesa: float) -> None:
    """gen.close() appena il generatore non gira più in un altro thread (next() in corso: Python
    rifiuta la chiusura con ValueError). Dopo `attesa` secondi si rinuncia: lo chiuderà il garbage
    collector quando quel next() torna."""
    scadenza = time.monotonic() + attesa
    while True:
        try:
            gen.close()
            return
        except ValueError:
            if time.monotonic() >= scadenza:
                return
            time.sleep(0.02)
