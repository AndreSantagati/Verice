"""
Vestiti: le capacità di Verice come plugin, sopra uno scheletro che fa solo
chat, archivio, scelta del modello e sicurezza locale.

Un vestito è una cartella `<id>/` con:
- `manifest.json`: chi è e che cosa gli serve (vedi `valida_manifest`);
- `plugin.py`: il codice. Tutte le funzioni sono facoltative tranne quelle del suo
  `tipo_input`:
    inizializza(ambiente: AmbienteApp) -> oggetto   lo stato del vestito per questa app;
        se c'è, le funzioni sotto si cercano sull'oggetto restituito, altrimenti sul modulo
    stato(ambiente: dict) -> {"stato", "motivo"}     prerequisiti, chiamata spesso: deve
        essere veloce. "stato" ∈ pronto | limitato | bloccato
    opzioni() -> dict                                dati lenti (es. elenchi o risorse del vestito),
        chiesti solo quando l'utente apre il vestito
  tipo_input "chat":
    esegui(contesto: Contesto) -> iterabile di eventi {"tipo": "stato"|"testo"|"fine"|"errore", ...},
        gli stessi dello streaming SSE di server.py. Uno «stato» può avere "passo" e "passi"
        (interi) per la barra d'avanzamento; «fine» può avere "artefatti" (file da scaricare).
    Le scelte per messaggio (es. Rapida/Approfondita) si dichiarano nel manifest in
    "opzioni_messaggio"; la pagina le mostra e il vestito le riceve, già validate, in
    `contesto.opzioni` (vedi `opzioni_messaggio`).
  tipo_input "lavoro" (processi lunghi con file, seguiti a intervalli):
    crea_lavoro(conversazione, testo, campi, motore, modello) -> dict
    aggiungi_file(lid, nome, dati: bytes) -> dict
    avvia(lid) -> dict;  stato_lavoro(lid) -> dict;  annulla(lid) -> dict
        i dict hanno almeno {"id", "stato", "finito": bool, "testo_progresso": str,
        "progresso": 0..1 o None, "secondi", "errore"}: la pagina li mostra così come sono
    scarica(lid) -> (testo, nome_file, media_type)
    max_byte_file() -> int                           facoltativa, tetto di un file caricato
  Gli errori per l'utente si sollevano come ErroreVestito; KeyError = «non esiste».

Dove si cercano:
- `src/verice/vestiti/<id>/`: i vestiti interni, importati come `verice.vestiti.<id>`;
- `<cartella_dati>/vestiti/<id>/`: vestiti aggiunti dall'utente, SOLO se la variabile
  VERICE_VESTITI_ESTERNI=1. Un plugin è codice Python nel processo dell'app, con
  tutti i suoi permessi: può aprire connessioni di rete e quindi aggirare le garanzie
  di `locale.py`. Caricarlo dev'essere una scelta esplicita, non un effetto collaterale
  di un file copiato in una cartella.

Isolamento: un manifest non valido, un plugin che fallisce all'import o
nell'inizializzazione finiscono in `Registro.scartati` con il motivo; gli altri
vestiti si caricano lo stesso. Un `stato()` che solleva rende il vestito «bloccato»,
non rompe /api/vestiti.
"""
import importlib
import importlib.util
import json
import os
import re
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

from ..hardware import PREFERENZE

CARTELLA_INTERNI = Path(__file__).parent
VARIABILE_ESTERNI = "VERICE_VESTITI_ESTERNI"
FASCE = ("T0", "T1", "T2", "T3")
DESCRIZIONI_FASCE = {"T0": "sotto la fascia minima", "T1": "portatile da 16 GB senza GPU dedicata",
                     "T2": "GPU da circa 8 GB", "T3": "GPU da 16 GB o Mac da 24 GB"}
TIPI_INPUT = ("chat", "lavoro")
COMPITI = tuple(PREFERENZE)          # i compiti per cui hardware.py sa consigliare un modello
RISERVATI = {"chat"}                 # la chat è nello scheletro
# Finestra di contesto dichiarabile da un vestito (num_ctx di Ollama).
NUM_CTX_MIN, NUM_CTX_MAX = 2048, 131072
# Categoria nella barra dei modi: i vestiti della stessa categoria si raggruppano in un menu.
CATEGORIA_DEFAULT = "Altro"
CATEGORIA_CHAT = "Generale"
MAX_CATEGORIA = 24
# Packs: «documenti» is always on; the optional ones follow `pacchetto_<id>_attivo` in the settings, chosen at the
# first start, with `--packs` or from «Pacchetti». Every optional pack needs its key in impostazioni.PREDEFINITE.
PACCHETTI = {"documenti": "Documenti", "sicurezza": "Sicurezza"}
PACCHETTI_OPZIONALI = ("sicurezza",)
MAX_BYTE_MANIFEST = 64 * 1024
# Scelte per messaggio dichiarate nel manifest (selettori compatti accanto all'invio).
MAX_OPZIONI_MESSAGGIO = 4
MAX_VALORI_OPZIONE = 6
_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")      # anche nome di modulo Python e pezzo di URL
_VERSIONE = re.compile(r"^\d+\.\d+\.\d+$")
# Ordine di gravità: lo stato di un vestito è il peggiore fra i controlli.
GRAVITA = {"pronto": 0, "limitato": 1, "sotto_fascia": 2, "bloccato": 3}


class ErroreManifest(ValueError):
    """Manifest assente, illeggibile o non conforme."""


class ErroreVestito(Exception):
    """Errore da mostrare all'utente così com'è, con lo stato HTTP da usare."""

    def __init__(self, messaggio: str, stato_http: int = 400):
        super().__init__(messaggio)
        self.stato_http = stato_http


@dataclass
class AmbienteApp:
    """Quello che un vestito riceve una volta, alla creazione dell'app."""
    cartella_dati: Path
    archivio: object
    opzioni: dict = field(default_factory=dict)


@dataclass
class Contesto:
    """Una richiesta di chat a un vestito."""
    conversazione: str
    testo: str
    storia: list
    motore: object
    modello: str
    max_token: int
    selezione: list | None = None
    docker: bool = False
    # Finestra minima da usare (num_ctx di Ollama): il massimo fra quella del manifest e
    # quella già raggiunta nella conversazione. None = il vestito decide da sé.
    num_ctx: int | None = None
    # Scelte per questo messaggio, una per ogni voce di "opzioni_messaggio" del manifest,
    # sempre con un valore ammesso (il predefinito se la pagina non ne ha mandato uno valido).
    opzioni: dict = field(default_factory=dict)
    # Solo se il manifest dichiara «modello_secondario» (un compito): un secondo modello installato
    # sullo stesso server, con pesi diversi da `modello` (es. il giudice indipendente di AI
    # Pentester). None = non ce n'è uno adatto: il vestito ripiega.
    modello_secondario: str | None = None
    # Solo su Ollama, se il secondo modello entra in memoria da solo ma non insieme a `modello`:
    # True, e `prepara_secondario` è la funzione dello scheletro da chiamare DOPO aver finito con
    # `modello` e PRIMA della prima chiamata al secondo. Libera la memoria come al cambio di modello
    # (scarica i caricati, dal più grande, finché il secondo entra) e restituisce gli eventi «stato»
    # di ciò che ha scaricato, ciascuno con {"memoria": {"scaricato", "caricato"}}. Mai un'eccezione.
    # Se il vestito non usa il secondo modello, non la chiama: nessuno scarico.
    secondario_sequenziale: bool = False
    prepara_secondario: object | None = None
    # «Ferma» o pagina chiusa: lo scheletro chiama annulla() su questo oggetto (motori.Scaricamento),
    # che chiude subito i socket aperti verso il modello. Il vestito passa `traccia_di(contesto)`
    # come `traccia=` a chat_stream / chat_completa; None = nessun annullamento (prove, plugin vecchi).
    # Con «salvataggio_parziale» nel manifest, dopo «Ferma» lo scheletro continua a leggere il vestito
    # (al più qualche secondo): il vestito controlla `annullato_di(contesto)`, smette di chiamare il
    # modello e chiude con un «testo» e una «fine» (con gli artefatti) parziali, che si salvano.
    annullamento: object | None = None
    # Blocco 1: solo se il manifest dichiara «contesto_progetto» e la conversazione è in un progetto.
    # Il blocco pronto (istruzioni e file di progetto, già nel budget di caratteri, con gli avvisi già
    # mandati dallo scheletro) da aggiungere in fondo alle istruzioni di sistema; "" = niente progetto.
    progetto: str = ""


def con_progetto(sistema: str, contesto) -> str:
    """Le istruzioni di sistema del vestito più il blocco del progetto, se c'è."""
    return sistema + (getattr(contesto, "progetto", "") or "")


def traccia_di(contesto) -> object | None:
    """La callback `trace` da passare a chat_stream / chat_completa per questa richiesta, o None.
    Ogni connessione aperta con essa si chiude appena l'utente ferma la risposta, anche durante la
    lettura del prompt, senza aspettare il token successivo."""
    annullamento = getattr(contesto, "annullamento", None)
    return getattr(annullamento, "traccia", None)


def annullato_di(contesto):
    """L'evento (threading.Event) che si accende quando l'utente ferma la risposta, o None."""
    return getattr(getattr(contesto, "annullamento", None), "annullato", None)


@dataclass
class Vestito:
    id: str
    manifest: dict
    cartella: Path
    origine: str                     # "interno" | "esterno"
    istanza: object

    def ha(self, nome: str) -> bool:
        return callable(getattr(self.istanza, nome, None))

    @property
    def tipo_input(self) -> str:
        return self.manifest["tipo_input"]


@dataclass
class Registro:
    vestiti: dict = field(default_factory=dict)      # id -> Vestito, nell'ordine della barra
    scartati: list = field(default_factory=list)     # [{"cartella", "motivo"}]

    def alias(self) -> dict:
        """{vecchio modo: id}: conversazioni salvate prima che il modo diventasse un vestito."""
        return {a: v.id for v in self.vestiti.values() for a in v.manifest.get("alias", [])}


# ---------- manifest ----------

def _testo(d: dict, chiave: str, massimo: int, obbligatorio: bool = True) -> None:
    if chiave not in d:
        if obbligatorio:
            raise ErroreManifest(f"manca «{chiave}»")
        return
    v = d[chiave]
    if not isinstance(v, str) or not v.strip() or len(v) > massimo:
        raise ErroreManifest(f"«{chiave}» dev'essere un testo non vuoto di al massimo {massimo} caratteri")


def _valida_modulo(m) -> None:
    if not isinstance(m, dict):
        raise ErroreManifest("«modulo» dev'essere un oggetto")
    campi = m.get("campi", [])
    if not isinstance(campi, list):
        raise ErroreManifest("«modulo.campi» dev'essere una lista")
    visti = set()
    for c in campi:
        if not isinstance(c, dict) or not _ID.match(str(c.get("id", ""))):
            raise ErroreManifest("ogni campo del modulo vuole un «id» valido")
        if c["id"] in visti:
            raise ErroreManifest(f"campo ripetuto: {c['id']}")
        visti.add(c["id"])
        _testo(c, "etichetta", 60)
        if c.get("tipo", "testo") not in ("testo", "scelta"):
            raise ErroreManifest(f"campo {c['id']}: «tipo» ammessi: testo, scelta")
        _testo(c, "segnaposto", 200, obbligatorio=False)
        if "max" in c and (not isinstance(c["max"], int) or not 1 <= c["max"] <= 10000):
            raise ErroreManifest(f"campo {c['id']}: «max» fra 1 e 10000")
    f = m.get("file")
    if f is not None:
        if not isinstance(f, dict):
            raise ErroreManifest("«modulo.file» dev'essere un oggetto")
        _testo(f, "etichetta", 60)
        _testo(f, "accetta", 200, obbligatorio=False)
        _testo(f, "nota", 300, obbligatorio=False)


MAX_GUIDA = {"opzioni": 8, "comandi": 10, "esempi": 6}


def _valida_guida(g) -> None:
    """«guida» (facoltativa): la spiegazione che la pagina mostra con il bottone «? Guida».
    {"cosa_fa", "quando_usarlo", "opzioni": [{"nome", "spiegazione"}], "comandi": [{"prefisso",
    "spiegazione"}], "esempi": [{"etichetta", "testo"}]}: testi semplici, nessun HTML."""
    if not isinstance(g, dict):
        raise ErroreManifest("«guida» dev'essere un oggetto")
    _testo(g, "cosa_fa", 300)
    _testo(g, "quando_usarlo", 300, obbligatorio=False)
    for chiave, campi in (("opzioni", (("nome", 40), ("spiegazione", 300))),
                          ("comandi", (("prefisso", 24), ("spiegazione", 300))),
                          ("esempi", (("etichetta", 40), ("testo", 2000)))):
        if chiave not in g:
            continue
        lista = g[chiave]
        if not isinstance(lista, list) or len(lista) > MAX_GUIDA[chiave]:
            raise ErroreManifest(f"«guida.{chiave}» dev'essere una lista di al massimo {MAX_GUIDA[chiave]} voci")
        for voce in lista:
            if not isinstance(voce, dict):
                raise ErroreManifest(f"ogni voce di «guida.{chiave}» dev'essere un oggetto")
            for campo, massimo in campi:
                try:
                    _testo(voce, campo, massimo)
                except ErroreManifest as e:
                    raise ErroreManifest(f"guida.{chiave}: {e}") from None


def _valida_opzioni_messaggio(lista) -> None:
    if not isinstance(lista, list) or not 1 <= len(lista) <= MAX_OPZIONI_MESSAGGIO:
        raise ErroreManifest(f"«opzioni_messaggio» dev'essere una lista di 1-{MAX_OPZIONI_MESSAGGIO} opzioni")
    visti = set()
    for o in lista:
        if not isinstance(o, dict) or not isinstance(o.get("id"), str) or not _ID.fullmatch(o["id"]):
            raise ErroreManifest("ogni voce di «opzioni_messaggio» vuole un «id» valido")
        if o["id"] in visti:
            raise ErroreManifest(f"opzione ripetuta: {o['id']}")
        visti.add(o["id"])
        _testo(o, "nome", 40)
        valori = o.get("valori")
        if not isinstance(valori, list) or not 2 <= len(valori) <= MAX_VALORI_OPZIONE:
            raise ErroreManifest(f"opzione {o['id']}: «valori» dev'essere una lista di 2-{MAX_VALORI_OPZIONE} voci")
        ids = []
        for x in valori:
            if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not _ID.fullmatch(x["id"]):
                raise ErroreManifest(f"opzione {o['id']}: ogni valore vuole un «id» valido")
            if x["id"] in ids:
                raise ErroreManifest(f"opzione {o['id']}: valore ripetuto {x['id']}")
            ids.append(x["id"])
            _testo(x, "nome", 40)
            _testo(x, "aiuto", 200, obbligatorio=False)
        if o.get("predefinito") not in ids:
            raise ErroreManifest(f"opzione {o['id']}: «predefinito» dev'essere uno dei valori")


def opzioni_messaggio(manifest: dict, richieste) -> dict:
    """Le scelte da passare al vestito: per ogni opzione dichiarata nel manifest il valore
    chiesto dalla pagina se è fra quelli ammessi, altrimenti il predefinito. Chiavi non
    dichiarate e valori non validi si scartano in silenzio: la pagina non può far arrivare
    al plugin niente che il manifest non preveda."""
    richieste = richieste if isinstance(richieste, dict) else {}
    out = {}
    for o in manifest.get("opzioni_messaggio") or []:
        v = richieste.get(o["id"])
        out[o["id"]] = v if isinstance(v, str) and v in {x["id"] for x in o["valori"]} else o["predefinito"]
    return out


def valida_manifest(dati, nome_cartella: str) -> dict:
    """Il manifest se è conforme, altrimenti ErroreManifest con il primo problema.
    Le chiavi sconosciute si ignorano (vestiti scritti per versioni future)."""
    if not isinstance(dati, dict):
        raise ErroreManifest("il manifest dev'essere un oggetto JSON")
    vid = dati.get("id")
    if not isinstance(vid, str) or not _ID.match(vid):
        raise ErroreManifest("«id»: lettere minuscole, cifre e _, al massimo 32, iniziale una lettera")
    if vid != nome_cartella:
        raise ErroreManifest(f"«id» ({vid}) diverso dal nome della cartella ({nome_cartella})")
    if vid in RISERVATI:
        raise ErroreManifest(f"«{vid}» è riservato allo scheletro")
    _testo(dati, "nome", 40)
    _testo(dati, "descrizione", 200)
    if not isinstance(dati.get("versione"), str) or not _VERSIONE.match(dati["versione"]):
        raise ErroreManifest("«versione» nella forma 1.2.3")
    if dati.get("fascia_minima") not in FASCE:
        raise ErroreManifest(f"«fascia_minima» fra {', '.join(FASCE)}")
    if not isinstance(dati.get("richiede_docker"), bool):
        raise ErroreManifest("«richiede_docker» dev'essere true o false")
    if dati.get("tipo_input") not in TIPI_INPUT:
        raise ErroreManifest(f"«tipo_input» fra {', '.join(TIPI_INPUT)}")
    c = dati.get("compito_hardware")
    if not isinstance(c, str) or not _ID.match(c):
        raise ErroreManifest(f"«compito_hardware»: un id, di solito fra {', '.join(COMPITI)}")
    if c not in COMPITI:
        # Retrocompatibilità: un vestito scritto per uno scheletro più nuovo (o più vecchio) con un
        # compito che questo non conosce si carica lo stesso e usa i modelli della chat.
        dati["compito_dichiarato"] = c
        dati["compito_hardware"] = "chat"
    if "modello_secondario" in dati and dati["modello_secondario"] not in COMPITI:
        raise ErroreManifest(f"«modello_secondario» fra {', '.join(COMPITI)}")
    _testo(dati, "nota", 400, obbligatorio=False)
    _testo(dati, "segnaposto", 200, obbligatorio=False)
    if "ordine" in dati and (not isinstance(dati["ordine"], int) or isinstance(dati["ordine"], bool)):
        raise ErroreManifest("«ordine» dev'essere un intero")
    if "selezione" in dati and not isinstance(dati["selezione"], bool):
        raise ErroreManifest("«selezione» dev'essere true o false")
    if "categoria" in dati:
        c = dati["categoria"]
        if not isinstance(c, str) or not c.strip() or len(c) > MAX_CATEGORIA or c != c.strip():
            raise ErroreManifest(f"«categoria» dev'essere un testo di 1-{MAX_CATEGORIA} caratteri senza spazi ai bordi")
    if "pacchetto" in dati and (not isinstance(dati["pacchetto"], str) or dati["pacchetto"] not in PACCHETTI):
        raise ErroreManifest(f"«pacchetto» fra {', '.join(PACCHETTI)}")
    if "num_ctx" in dati:
        n = dati["num_ctx"]
        if not isinstance(n, int) or isinstance(n, bool) or not NUM_CTX_MIN <= n <= NUM_CTX_MAX:
            raise ErroreManifest(f"«num_ctx» dev'essere un intero fra {NUM_CTX_MIN} e {NUM_CTX_MAX}")
    if "opzioni_messaggio" in dati:
        if dati["tipo_input"] != "chat":
            raise ErroreManifest("«opzioni_messaggio» vale solo per i vestiti di tipo chat")
        _valida_opzioni_messaggio(dati["opzioni_messaggio"])
    if "salvataggio_parziale" in dati and not isinstance(dati["salvataggio_parziale"], bool):
        raise ErroreManifest("«salvataggio_parziale» dev'essere true o false")
    # Blocco 1: true = nelle conversazioni di un progetto il vestito riceve istruzioni e file del
    # progetto (Contesto.progetto; per un «lavoro», nel testo e fra i documenti). Assente = no.
    if "contesto_progetto" in dati and not isinstance(dati["contesto_progetto"], bool):
        raise ErroreManifest("«contesto_progetto» dev'essere true o false")
    if "guida" in dati:
        _valida_guida(dati["guida"])
    if "modello_secondario_se" in dati:
        # {"id opzione": "id valore"}: il secondo modello si cerca solo con quelle scelte (tutte). Una lista
        # di questi oggetti vale come «oppure»: basta che uno sia soddisfatto.
        cond, opz = dati["modello_secondario_se"], {o["id"]: o for o in dati.get("opzioni_messaggio") or []}
        alternative = cond if isinstance(cond, list) and cond else [cond]
        if "modello_secondario" not in dati or any(not isinstance(c, dict) or not c for c in alternative) or any(
                k not in opz or v not in {x["id"] for x in opz[k]["valori"]} for c in alternative for k, v in c.items()):
            raise ErroreManifest("«modello_secondario_se» vuole «modello_secondario» e coppie opzione → valore "
                                 "dichiarate in «opzioni_messaggio»")
    alias = dati.get("alias", [])
    if not isinstance(alias, list) or not all(isinstance(a, str) and _ID.match(a) for a in alias):
        raise ErroreManifest("«alias» dev'essere una lista di id")
    if dati["tipo_input"] == "lavoro":
        _valida_modulo(dati.get("modulo", {}))
    return dati


def leggi_manifest(cartella: Path) -> dict:
    p = Path(cartella) / "manifest.json"
    if not p.is_file():
        raise ErroreManifest("manca manifest.json")
    if p.stat().st_size > MAX_BYTE_MANIFEST:
        raise ErroreManifest(f"manifest.json oltre {MAX_BYTE_MANIFEST // 1024} KB")
    try:
        dati = json.loads(p.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ErroreManifest(f"manifest.json non è JSON valido: {e}") from e
    return valida_manifest(dati, Path(cartella).name)


# ---------- disponibilità ----------

def disponibilita(manifest: dict, fascia: str | None, docker: bool) -> dict:
    """Controlli che lo scheletro fa da solo, senza chiamare il plugin.

    fascia None = rilevamento non riuscito: non si filtra (meglio provare che bloccare
    per un dato che manca)."""
    esiti = []
    if manifest["richiede_docker"] and not docker:
        esiti.append(("bloccato", "Docker non è attivo: avvia Docker Desktop per usare questo vestito."))
    minima = manifest["fascia_minima"]
    if fascia in FASCE and FASCE.index(fascia) < FASCE.index(minima):
        esiti.append(("sotto_fascia",
                      f"Questo vestito chiede un computer di fascia {minima} ({DESCRIZIONI_FASCE[minima]}); "
                      f"il tuo è {fascia} ({DESCRIZIONI_FASCE[fascia]}): potrebbe non girare o essere molto lento."))
    return _peggiore(esiti)


def _peggiore(esiti: list[tuple[str, str]]) -> dict:
    if not esiti:
        return {"stato": "pronto", "motivo": ""}
    stato = max((s for s, _ in esiti), key=GRAVITA.__getitem__)
    return {"stato": stato, "motivo": " ".join(m for _, m in esiti if m)}


def stato_vestito(v: Vestito, ambiente: dict) -> dict:
    """Disponibilità per l'interfaccia. Se il plugin ha `stato()`, decide lui sui
    prerequisiti (per esempio il codice senza Docker gira «limitato», non verificato);
    il controllo di fascia dello scheletro vale sempre."""
    if not v.ha("stato"):
        return disponibilita(v.manifest, ambiente.get("fascia"), bool(ambiente.get("docker")))
    # Solo la fascia: con docker=True il controllo di Docker non scatta (lo decide il plugin).
    solo_fascia = disponibilita(v.manifest, ambiente.get("fascia"), docker=True)
    fascia = [(solo_fascia["stato"], solo_fascia["motivo"])] if solo_fascia["stato"] != "pronto" else []
    try:
        s = v.istanza.stato(dict(ambiente))
        if not isinstance(s, dict) or s.get("stato") not in ("pronto", "limitato", "bloccato"):
            raise ValueError(f"stato() ha restituito {s!r}")
        proprio = [(s["stato"], str(s.get("motivo") or ""))]
    except Exception as e:  # noqa: BLE001 — un vestito rotto non deve rompere l'elenco
        proprio = [("bloccato", f"Il vestito non è riuscito a controllare i suoi prerequisiti ({type(e).__name__}: {e}).")]
    return _peggiore([x for x in proprio if x[0] != "pronto"] + fascia)


# ---------- caricamento ----------

_RICHIESTE = {"chat": ("esegui",),
              "lavoro": ("crea_lavoro", "aggiungi_file", "avvia", "stato_lavoro", "annulla", "scarica")}


def _importa(cartella: Path, vid: str, interno: bool):
    if interno:
        return importlib.import_module(f"{__name__}.{vid}.plugin")
    # Pacchetto sintetico per la cartella: `from . import x` dentro plugin.py trova i
    # moduli accanto. Il nome dipende dal percorso, così due cartelle non si pestano.
    pacchetto = f"_verice_vestito_{vid}_{abs(hash(str(cartella.resolve()))):x}"
    for nome in [n for n in sys.modules if n == pacchetto or n.startswith(pacchetto + ".")]:
        del sys.modules[nome]
    pkg = types.ModuleType(pacchetto)
    pkg.__path__ = [str(cartella)]
    pkg.__package__ = pacchetto
    sys.modules[pacchetto] = pkg
    spec = importlib.util.spec_from_file_location(f"{pacchetto}.plugin", cartella / "plugin.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modulo
    try:
        spec.loader.exec_module(modulo)
    except BaseException:
        sys.modules.pop(spec.name, None)
        sys.modules.pop(pacchetto, None)
        raise
    return modulo


def _carica_uno(cartella: Path, origine: str, ambiente_app, interno: bool) -> Vestito:
    manifest = leggi_manifest(cartella)
    # Un vestito esterno senza pacchetto resta visibile: l'utente l'ha già acceso con VERICE_VESTITI_ESTERNI=1.
    if origine == "interno" and "pacchetto" not in manifest:
        raise ErroreManifest(f"manca «pacchetto»: un vestito interno ne dichiara uno fra {', '.join(PACCHETTI)}")
    if not (cartella / "plugin.py").is_file():
        raise ErroreManifest("manca plugin.py")
    modulo = _importa(cartella, manifest["id"], interno)
    istanza = modulo
    if callable(getattr(modulo, "inizializza", None)):
        # Un ambiente per vestito (le sue opzioni) se ambiente_app è una funzione dell'id.
        ambiente = ambiente_app(manifest["id"]) if callable(ambiente_app) else ambiente_app
        istanza = modulo.inizializza(ambiente)
    mancanti = [f for f in _RICHIESTE[manifest["tipo_input"]] if not callable(getattr(istanza, f, None))]
    if mancanti:
        raise ErroreManifest(f"plugin.py senza {', '.join(mancanti)}, che il tipo_input «{manifest['tipo_input']}» richiede")
    return Vestito(manifest["id"], manifest, cartella, origine, istanza)


def _cartelle(base: Path | None) -> list[Path]:
    if base is None or not Path(base).is_dir():
        return []
    return sorted(p for p in Path(base).iterdir()
                  if p.is_dir() and not p.name.startswith(("_", ".")) and not _solo_resti(p))


def _solo_resti(cartella: Path) -> bool:
    """Cartella vuota o con la sola cache di Python: Git la lascia quando un aggiornamento toglie un vestito."""
    return all(x.name in ("__pycache__", ".DS_Store") for x in cartella.iterdir())


def esterni_attivi(env: dict | None = None) -> bool:
    return (os.environ if env is None else env).get(VARIABILE_ESTERNI) == "1"


def carica(interni: Path | None = CARTELLA_INTERNI, esterni: Path | None = None,
           ambiente_app=None, consenti_esterni: bool | None = None) -> Registro:
    """Scopre e carica i vestiti. Non solleva mai per colpa di un vestito.

    `ambiente_app`: un AmbienteApp per tutti, o una funzione id -> AmbienteApp."""
    consenti_esterni = esterni_attivi() if consenti_esterni is None else consenti_esterni
    registro, trovati = Registro(), []
    for origine, base in (("interno", interni), ("esterno", esterni)):
        for cartella in _cartelle(base):
            if origine == "esterno" and not consenti_esterni:
                registro.scartati.append({"cartella": str(cartella), "motivo":
                                          f"vestiti esterni disattivati: per caricarli imposta {VARIABILE_ESTERNI}=1 "
                                          "(eseguono codice con tutti i permessi dell'app)"})
                continue
            nome = cartella.name
            if nome in {v.id for v in trovati}:
                registro.scartati.append({"cartella": str(cartella), "motivo": f"id «{nome}» già usato da un altro vestito"})
                continue
            try:
                interno = origine == "interno" and Path(base).resolve() == CARTELLA_INTERNI.resolve()
                trovati.append(_carica_uno(cartella, origine, ambiente_app, interno))
            except (Exception, SystemExit) as e:  # noqa: BLE001 — isolamento: gli altri vestiti si caricano
                registro.scartati.append({"cartella": str(cartella), "motivo": f"{type(e).__name__}: {e}"})
    trovati.sort(key=lambda v: (v.manifest.get("ordine", 100), v.manifest["nome"].lower()))
    registro.vestiti = {v.id: v for v in trovati}
    return registro


def a_dict(v: Vestito, stato: dict) -> dict:
    """Quello che la pagina riceve: solo dati del manifest e lo stato, nessun oggetto."""
    m = v.manifest
    voce = {k: m[k] for k in ("id", "nome", "descrizione", "versione", "fascia_minima", "richiede_docker",
                              "tipo_input", "compito_hardware") }
    voce |= {"nota": m.get("nota", ""), "segnaposto": m.get("segnaposto", ""), "selezione": bool(m.get("selezione")),
             "num_ctx": m.get("num_ctx"), "categoria": m.get("categoria") or CATEGORIA_DEFAULT,
             "opzioni_messaggio": m.get("opzioni_messaggio") or [],
             "guida": m.get("guida"), "contesto_progetto": bool(m.get("contesto_progetto")),
             "pacchetto": m.get("pacchetto"), "origine": v.origine, "stato": stato["stato"], "motivo": stato["motivo"]}
    if v.tipo_input == "lavoro":
        voce["modulo"] = m.get("modulo", {})
    return voce


def raggruppa(voci: list[dict]) -> list[dict]:
    """Gruppi della barra dei modi: [{"categoria", "vestiti": [id, ...]}], nell'ordine in cui
    ciascuna categoria compare per la prima volta in `voci` (già ordinate per «ordine»).
    Una categoria con un solo vestito resta un bottone diretto; con due o più la pagina ne
    fa un menu. Il confronto ignora maiuscole e minuscole («Sviluppo» = «sviluppo»)."""
    gruppi, indice = [], {}
    for v in voci:
        nome = (v.get("categoria") or CATEGORIA_DEFAULT).strip()
        chiave = nome.casefold()
        if chiave not in indice:
            indice[chiave] = len(gruppi)
            gruppi.append({"categoria": nome, "vestiti": []})
        gruppi[indice[chiave]]["vestiti"].append(v["id"])
    return gruppi
