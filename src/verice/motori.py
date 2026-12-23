"""
Motori locali: scoperta dei server di modelli e chat in streaming.

Tre server noti, tutti sondati solo su loopback:
- Ollama (:11434, API propria `/api/chat`, che permette di dimensionare la
  finestra per richiesta e di spegnere il ragionamento);
- LM Studio (:1234) e llama.cpp `llama-server` (:8080), API compatibile OpenAI.

Lo streaming produce eventi `{"tipo": "testo"|"fine", ...}` (e `"pensiero"` solo con il ragionamento
acceso dalla Chat, vedi chat_stream). L'evento di fine
porta i token dichiarati dal server e gli avvisi sui due guasti silenziosi
misurati durante lo sviluppo: il prompt troncato dalla finestra e la
risposta tagliata dal limite di generazione (`finish_reason` = `length`, P2).
"""
import concurrent.futures
import hashlib
import json
import math
import re
import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx

from . import gguf
from .locale import verifica_locale

# Calibrazioni misurate durante lo sviluppo (stime per dimensionare, non garanzie).
CARATTERI_PER_TOKEN = 3.5      # stima per dimensionare
# Limite per rilevare il troncamento: sotto 1 token ogni 5,5 caratteri il server non ha letto tutto.
# Misurato il 10/12 su Ollama 0.40.21 (prompt_eval_count conta anche il prefisso in cache): file veri
# del progetto 2,8-3,7 car/token con gemma4 e qwen3.5, italiano ripetitivo 4,3-4,6. Solo righe fatte
# di 24 spazi e trattini arrivano a 8,2 (gemma): lì l'avviso può scattare a torto, mai il contrario.
MAX_CARATTERI_PER_TOKEN = 5.5
SOGLIA_SATURAZIONE = 0.98      # letti ≥ 98% della finestra: il prompt l'ha riempita (come grc/rapporto.py)
PASSO_FINESTRA = 1024
FINESTRA_MIN = 4096
MARGINE = 1.25

SERVER_NOTI = (
    ("ollama", "Ollama", "http://127.0.0.1:11434"),
    ("lmstudio", "LM Studio", "http://127.0.0.1:1234"),
    ("llamacpp", "llama.cpp", "http://127.0.0.1:8080"),
)

# Modelli che non generano testo (embedding): non vanno offerti in chat.
_SOLO_EMBEDDING = ("embed", "bge-", "rerank")

# Telemetria passiva dei tok/s (calibrazione.registra_velocita): la cartella dati la imposta lo
# scheletro all'avvio (server.crea_app). None = nessuna telemetria, ed è il default: usato come
# libreria (o nei test) motori non scrive niente sul disco dell'utente.
CARTELLA_TELEMETRIA = None
# Audit locale best-effort delle chiamate LLM (impostato da server.crea_app; None nei test/libreria).
REGISTRATORE_LLM = None


class Attivita:
    """Chi sta usando i modelli adesso. Le prove in sottofondo (sottofondo.py) partono solo a computer libero e si
    fermano appena arriva una chiamata vera. Tutte le chiamate ai modelli passano da chat_stream, quindi basta
    contarle qui: anche quelle dei lavori lunghi e dei vestiti, che non ne devono sapere niente."""

    def __init__(self, orologio=time.monotonic):
        self._orologio, self._lock, self._thread = orologio, threading.Lock(), threading.local()
        self._in_corso, self._ultima = 0, orologio()
        self.al_primo_piano = None          # chiamata senza argomenti, all'inizio di ogni chiamata vera

    @contextmanager
    def sottofondo(self):
        """Le chiamate fatte da questo thread dentro il blocco non contano come uso del computer."""
        self._thread.sottofondo = True
        try:
            yield
        finally:
            self._thread.sottofondo = False

    def inizio(self) -> bool:
        """Vero se è una chiamata vera: allora va chiusa con fine()."""
        if getattr(self._thread, "sottofondo", False):
            return False
        with self._lock:
            self._in_corso += 1
        try:
            if self.al_primo_piano is not None:
                self.al_primo_piano()
        except Exception:  # noqa: BLE001 — fermare il sottofondo non deve far fallire la risposta
            pass
        return True

    def fine(self) -> None:
        with self._lock:
            self._in_corso -= 1
            self._ultima = self._orologio()

    def tocca(self) -> None:
        """Il computer serve a chi usa Verice anche se la chiamata non è ancora partita."""
        with self._lock:
            self._ultima = self._orologio()

    def libera_da(self) -> float:
        """Secondi dall'ultima chiamata vera; 0 se ce n'è una in corso."""
        with self._lock:
            return 0.0 if self._in_corso else self._orologio() - self._ultima


ATTIVITA = Attivita()


def _registra_audit_llm(motore: "Motore", modello: str, messaggi: list[dict], *,
                        esito: str, fine: dict | None = None, anteprima: str = "",
                        schema_richiesto: bool = False, origine: str = "chat") -> None:
    reg = REGISTRATORE_LLM
    if reg is None:
        return
    try:
        from .registratore_llm import hash_messaggi
        f = fine or {}
        conf = f.get("confidenza") if isinstance(f.get("confidenza"), dict) else {}
        media = conf.get("media") if conf.get("disponibile") else None
        incerti = int(conf.get("token_incerti") or 0) if conf.get("disponibile") else 0
        totali = int(conf.get("token_totali") or 0) if conf.get("disponibile") else 0
        bassa = bool(conf.get("confidenza_bassa")) if "confidenza_bassa" in conf else bool(
            conf.get("disponibile") and (
                (isinstance(media, (int, float)) and media < 0.60)
                or (totali > 0 and incerti / totali >= 0.15)
            )
        )
        reg.registra({
            "origine": origine,
            "motore": getattr(motore, "tipo", ""),
            "modello": modello,
            "esito": esito,
            "durata_ms": f.get("durata_ms") or 0.0,
            "prompt_tokens": f.get("prompt_tokens") if f.get("prompt_tokens") is not None else (f.get("token_letti") or 0),
            "eval_tokens": f.get("eval_tokens") if f.get("eval_tokens") is not None else (f.get("token_generati") or 0),
            "tok_s": f.get("tok_s"),
            "prompt_cache_hit": f.get("prompt_cache_hit"),
            "schema_vincolato": bool(schema_richiesto and not f.get("schema_fallback")),
            "schema_fallback": bool(f.get("schema_fallback")),
            "confidenza_media": media,
            "confidenza_bassa": bassa,
            "avvisi": f.get("avvisi") or [],
            "sha256_prompt": hash_messaggi(messaggi),
            "anteprima": anteprima,
        })
    except Exception:  # noqa: BLE001 — l'audit non deve mai fermare una generazione LLM
        pass


def _registra_velocita(modello: str, dato: dict) -> None:
    """I tok/s dello chunk `done: true` di Ollama, quando li dichiara. Mai bloccante: un errore di
    I/O qui non deve far fallire la risposta che l'utente sta leggendo."""
    cartella = CARTELLA_TELEMETRIA
    if cartella is None:
        return
    try:
        conto, durata = dato.get("eval_count"), dato.get("eval_duration")
        if isinstance(conto, int) and not isinstance(conto, bool) and conto > 0 \
                and isinstance(durata, (int, float)) and not isinstance(durata, bool) and durata > 0:
            from .calibrazione import registra_velocita      # qui: calibrazione importa motori
            registra_velocita(cartella, modello, conto, durata)
    except Exception:  # noqa: BLE001 — la telemetria non deve mai fermare una risposta
        pass


@dataclass
class Motore:
    tipo: str            # "ollama" | "openai"
    nome: str
    url: str
    modelli: list[str] = field(default_factory=list)
    dimensioni: dict[str, int] = field(default_factory=dict)   # byte su disco, solo Ollama
    # Quanto Ollama tiene il modello in memoria dopo l'ultima richiesta («2m», «5m», «10m», -1 =
    # sempre; None = default del server). Sta sul motore perché lo scheletro lo passa ai vestiti
    # con il motore stesso: vale per ogni chiamata, senza variabili d'ambiente del sistema.
    keep_alive: str | int | None = None
    # Digest dei pesi dichiarato da /api/tags (solo Ollama): lo stesso tag riscaricato ne ha uno
    # diverso, ed è così che la calibrazione sa che le sue misure non valgono più.
    digests: dict[str, str] = field(default_factory=dict)
    # Versione dichiarata da /api/version e, per modello, il formato dei pesi di /api/tags («gguf», …;
    # solo Ollama, vuoti se il server non li dice): servono a esperti_in_ram.
    versione: str = ""
    formati: dict[str, str] = field(default_factory=dict)
    # Finestra oltre la quale un modello non è partito nella prova di avvio, per nome normalizzato
    # (calibrazione.normalizza). Sul motore per lo stesso motivo di keep_alive: vale anche per le
    # chiamate dei vestiti, e per il secondo modello che usa lo stesso motore.
    finestre_massime: dict[str, int] = field(default_factory=dict)

    def __post_init__(self):
        self.url = verifica_locale(self.url)        # e senza «/» finali

    def a_dict(self):
        return {"tipo": self.tipo, "nome": self.nome, "url": self.url, "modelli": self.modelli}


def _client_locale(timeout) -> httpx.Client:
    """Client HTTP che ignora proxy e .netrc dell'ambiente.

    Con trust_env=True (il default di httpx) un HTTP_PROXY di sistema fa passare
    anche le richieste a 127.0.0.1 dal proxy: prompt e conversazione uscirebbero
    dalla macchina. Rilievo di Gemini del 4/12, verificato con httpx 0.28.1.

    follow_redirects=False esplicito (è anche il default di httpx): un servizio locale che
    risponde con un reindirizzamento non deve poter mandare la richiesta altrove.
    """
    return httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)


def _reindirizzamento(r) -> bool:
    """Una risposta 3xx: Verice non segue i reindirizzamenti e lo dice invece di fallire più avanti
    con un errore di decodifica poco chiaro."""
    return 300 <= r.status_code < 400


def _filtra(modelli):
    return [m for m in modelli if not any(s in m.lower() for s in _SOLO_EMBEDDING)]


# Connessione su loopback: un server in ascolto risponde in meno di un millisecondo. Su Windows
# una porta chiusa NON rifiuta subito: il connect ritenta e fallisce dopo ~2 s (misurato il
# 5/12: 2,04 s con un socket nudo, 1,67 s per porta con httpx e timeout 1,5 s). Con le due porte
# di LM Studio e llama.cpp spente, /api/stato impiegava 3,9 s.
CONNESSIONE_S = 0.25


def _versione_ollama(client: httpx.Client, url: str) -> str:
    """La versione di Ollama, o "" se non la dice: non saperla non deve nascondere i modelli."""
    try:
        r = client.get(f"{url}/api/version")
        r.raise_for_status()
        versione = r.json().get("version")
        return versione if isinstance(versione, str) and len(versione) <= 40 else ""
    except (httpx.HTTPError, ValueError, AttributeError):
        return ""


def _sonda(client: httpx.Client, chiave: str, nome: str, url: str) -> Motore | None:
    try:
        if chiave == "ollama":
            r = client.get(f"{url}/api/tags")
            r.raise_for_status()
            voci = r.json().get("models", [])
            modelli = [m["name"] for m in voci]
            dimensioni = {m["name"]: m["size"] for m in voci if isinstance(m.get("size"), int)}
            digests = {m["name"]: m["digest"] for m in voci
                       if isinstance(m.get("digest"), str) and m["digest"]}
            formati = {m["name"]: m["details"]["format"] for m in voci
                       if isinstance(m.get("details"), dict) and isinstance(m["details"].get("format"), str)}
            return Motore("ollama", nome, url, _filtra(modelli), dimensioni, digests=digests,
                          versione=_versione_ollama(client, url), formati=formati)
        r = client.get(f"{url}/v1/models")
        r.raise_for_status()
        modelli = [m["id"] for m in r.json().get("data", [])]
        return Motore("openai", nome, url, _filtra(modelli))
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def scopri(client: httpx.Client | None = None, timeout: float = 1.5) -> list[Motore]:
    """Sonda i server noti, in parallelo, e restituisce quelli che rispondono, con i loro modelli."""
    if client is not None:
        trovati = [_sonda(client, *s) for s in SERVER_NOTI]
        return [m for m in trovati if m]

    def una(server):
        with _client_locale(httpx.Timeout(timeout, connect=CONNESSIONE_S)) as c:
            return _sonda(c, *server)

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(SERVER_NOTI)) as ex:
        trovati = list(ex.map(una, SERVER_NOTI))     # map conserva l'ordine di SERVER_NOTI
    return [m for m in trovati if m]


# La versione di Ollama più vecchia in cui si è visto, nei suoi log, il llama-server interno spostare in
# RAM gli esperti di un MoE e tenere il resto sulla scheda video (8-10/12/2026, Windows con CUDA,
# gemma4:26b-a4b-it-qat). Forse lo faceva già prima: non verificato, quindi prima vale «mista».
OLLAMA_ESPERTI_IN_RAM_DA = (0, 40, 21)


def versione_numerica(versione) -> tuple[int, int, int] | None:
    """(0, 40, 21) da «0.40.21» o «0.40.21-rc1»; None se non è una versione leggibile."""
    m = re.match(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", versione) if isinstance(versione, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def esperti_in_ram(motore: "Motore", modello: str | None = None, info: dict | None = None) -> bool:
    """Vero se questo motore, quando un MoE non entra nella VRAM, ne tiene in RAM i soli esperti invece
    di dividerlo per strati interi. È l'unico punto che lo decide. Senza `modello` risponde per un
    modello ancora da scaricare.

    Con un «num_gpu» fissato nel modello (i Modelfile che emulano una fascia) Ollama impone il numero
    di strati sulla GPU e l'adattamento automatico non agisce. I pesi non GGUF (MLX) non passano da
    llama.cpp. Il «runner» di /api/tags invece non distingue: il 26B-A4B è dichiarato «ggml» e nei log
    gira su llama-server come gli altri (18/12). LM Studio e llama-server esterni: non sappiamo con
    quali opzioni girano, quindi falso."""
    if motore.tipo != "ollama":
        return False
    versione = versione_numerica(getattr(motore, "versione", ""))
    if versione is None or versione < OLLAMA_ESPERTI_IN_RAM_DA:
        return False
    if modello is not None and (getattr(motore, "formati", None) or {}).get(modello, "gguf") != "gguf":
        return False
    return (info or {}).get("verice.num_gpu") is None


_BLOB_OLLAMA = re.compile(r"sha256-[0-9a-f]{64}")


def _file_pesi(modelfile) -> list[str]:
    """I percorsi dei pesi nelle righe FROM del Modelfile. Solo blob di Ollama e mai percorsi di rete:
    su Windows aprire «\\\\server\\…» uscirebbe dal computer."""
    righe = re.findall(r"^FROM[ \t]+(.+?)[ \t]*$", modelfile, re.M) if isinstance(modelfile, str) else []
    percorsi = [r.strip('"') for r in righe]
    return [p for p in percorsi if p[:2].replace("\\", "/") != "//"
            and _BLOB_OLLAMA.fullmatch(re.split(r"[\\/]", p)[-1])]


def _dettagli_moe(corpo: dict, info: dict) -> dict:
    """Quello che serve a esperti_in_ram e a hardware.ripartizione_moe: «verice.num_gpu» se il modello
    lo fissa e, solo per i MoE, i byte veri di esperti e resto letti dal file. Se Ollama gira con un
    altro utente il file può non essere leggibile: le chiavi mancano e la ripartizione si stima."""
    fuori = {}
    parametri = corpo.get("parameters")
    m = re.search(r"^num_gpu\s+(\d+)\s*$", parametri, re.M) if isinstance(parametri, str) else None
    if m:
        fuori["verice.num_gpu"] = int(m.group(1))
    if info.get(f"{info.get('general.architecture')}.expert_count"):
        for percorso in _file_pesi(corpo.get("modelfile")):
            parti = gguf.ripartizione(percorso)
            if parti and parti["esperti"]:
                fuori.update({f"verice.{k}_byte": v for k, v in parti.items()})
                break
    return fuori


def info_modello(motore: "Motore", modello: str, client: httpx.Client | None = None) -> dict:
    """Metadati GGUF del modello (`model_info` di /api/show), solo per Ollama; {} se mancano.
    Le «capabilities» di /api/show (completion, tools, embedding, …) vanno in «verice.capabilities»:
    servono all'euristica dei modelli fuori catalogo (hardware.analizza_tag)."""
    verifica_locale(motore.url)
    if motore.tipo != "ollama":
        return {}
    proprio = client is None
    client = client or _client_locale(5)
    try:
        r = client.post(f"{motore.url}/api/show", json={"model": modello})
        r.raise_for_status()
        corpo = r.json()
        info = dict(corpo.get("model_info") or {})
        capacita = corpo.get("capabilities")
        if isinstance(capacita, list) and all(isinstance(x, str) for x in capacita):
            info["verice.capabilities"] = capacita[:20]
        info.update(_dettagli_moe(corpo, info))
        return info
    except (httpx.HTTPError, ValueError):
        return {}
    finally:
        if proprio:
            client.close()


# Immagini allegate in Chat (campo interno «immagini» = [{"mime", "base64"}] del messaggio): ogni modello
# vision le converte in un numero di token che dipende da lui e dalla risoluzione (Gemma: fisso o quasi;
# Qwen-VL: cresce con i pixel). Stima prudente, non misurata su questa macchina: serve solo a far salire la
# finestra di gradino in tempo. Uno screenshot molto grande su Qwen-VL può costare di più (rischio noto).
TOKEN_PER_IMMAGINE = 1500


def _token_immagini(messaggi: list[dict]) -> int:
    return TOKEN_PER_IMMAGINE * sum(len(m.get("immagini") or ()) for m in messaggi)


def stima_token(messaggi: list[dict]) -> int:
    caratteri = sum(len(m.get("content") or "") for m in messaggi)
    return int(caratteri / CARATTERI_PER_TOKEN) + 8 * len(messaggi) + _token_immagini(messaggi)


# Stima per eccesso, per i tetti: codice, JSON e output di nmap stanno a 2,4-2,8 caratteri per token
# (misurato il 10/12 con gemma4 e qwen3.5). Si usa dove sottostimare costa un troncamento.
CARATTERI_PER_TOKEN_DENSO = 2.8


def stima_token_prudente(messaggi: list[dict]) -> int:
    caratteri = sum(len(m.get("content") or "") for m in messaggi)
    return int(caratteri / CARATTERI_PER_TOKEN_DENSO) + 8 * len(messaggi) + _token_immagini(messaggi)


def token_minimi(messaggi: list[dict], caratteri_per_token: float = MAX_CARATTERI_PER_TOKEN) -> int:
    """Sotto questo numero di token letti il server non può aver visto tutto il prompt.
    `caratteri_per_token`: il limite usato (il modo rapporto GRC, dove è un errore bloccante, usa 10,0)."""
    return int(sum(len(m.get("content") or "") for m in messaggi) / caratteri_per_token)


def finestra_per(messaggi: list[dict], max_token: int, tetto: int) -> int:
    serve = int(stima_token(messaggi) * MARGINE) + max_token
    serve = -(-serve // PASSO_FINESTRA) * PASSO_FINESTRA
    return max(FINESTRA_MIN, min(serve, tetto))


# Gradini di num_ctx. Ogni num_ctx diverso fa ricaricare il modello a Ollama e butta la cache
# del prefisso: per questo la finestra sale a scatti e, dentro una conversazione, non scende
# mai. 8k bastano alle chat brevi e costano ~1/4 della cache KV di 32k (vedi hardware.kv_gib).
GRADINI_FINESTRA = (8192, 16384, 32768)
SOGLIA_GRADINO = 0.75           # prompt stimato + margine ≤ 75% della finestra
MARGINE_RISPOSTA_CHAT = 2048    # token riservati alla risposta nella scelta del gradino (stima)


def finestra_a_gradini(token_stimati: int, margine: int, minimo: int | None = None) -> int:
    """Il gradino più piccolo, non sotto `minimo`, in cui token_stimati + margine stanno
    entro il 75% della finestra; se non ci stanno in nessuno, il più grande.

    `minimo` è la finestra già raggiunta (o dichiarata dal vestito): non si scende mai.
    Se supera l'ultimo gradino resta quello."""
    minimo = minimo or 0
    candidati = sorted({g for g in GRADINI_FINESTRA if g >= minimo} | ({minimo} if minimo else set()))
    for g in candidati:
        if token_stimati + margine <= SOGLIA_GRADINO * g:
            return g
    return candidati[-1]


# Testi senza gergo (Blocco 4): li legge anche chi usa la Modalità standard. Costanti perché i
# vestiti che fanno molte chiamate brevi (AI Pentester) li riconoscono e li riformulano.
AVVISO_PROMPT_TRONCATO = (
    "La conversazione è stata troncata: era troppo lunga per la memoria di lavoro del modello, "
    "che ne ha letto solo una parte. La risposta può ignorare i messaggi più vecchi: per un "
    "argomento nuovo apri una nuova conversazione.")
AVVISO_RISPOSTA_TAGLIATA = (
    "Risposta tagliata: il modello ha raggiunto la lunghezza massima di una risposta. "
    "Scrivi «continua» per avere il resto.")
AVVISO_FINESTRA_SATURA = (
    "La memoria di lavoro del modello si è riempita: la domanda e la risposta insieme non ci stavano, "
    "quindi una delle due è stata tagliata. Accorcia il testo o apri una nuova conversazione.")
AVVISO_SOLO_RAGIONAMENTO = (
    "Il modello ha passato tutto il tempo a ragionare fra sé e non ha scritto la risposta. "
    "Riprova con una domanda più breve o scegli un altro modello: «continua» non servirebbe.")


def avvisi_fine(messaggi, motivo, letti, generati, max_token, finestra=None, solo_ragionamento=False) -> list[str]:
    """Avvisi da mostrare accanto alla risposta: mai far passare in silenzio un taglio.

    `finestra` (num_ctx di Ollama): se prompt + risposta la riempiono, o il prompt da solo ne occupa
    il 98%, qualcosa è stato tagliato anche quando i token letti sembrano bastare. `solo_ragionamento`:
    sono arrivati token di ragionamento e nessun testo, «continua» non aiuterebbe."""
    avvisi = []
    if letti and letti < token_minimi(messaggi):
        avvisi.append(AVVISO_PROMPT_TRONCATO)
    elif finestra and letti and (letti + (generati or 0) >= finestra or letti >= int(finestra * SOGLIA_SATURAZIONE)):
        avvisi.append(AVVISO_FINESTRA_SATURA)
    if solo_ragionamento:
        avvisi.append(AVVISO_SOLO_RAGIONAMENTO)
    elif motivo == "length":
        avvisi.append(AVVISO_RISPOSTA_TAGLIATA)
    return avvisi


class ImmaginiNonSupportate(RuntimeError):
    """Il server o il modello rifiuta le immagini allegate: il messaggio è già pronto per l'utente."""


def _messaggio_immagini(modello: str, errore: str) -> str:
    return (f"Il modello {modello} non vede le immagini (il server ha risposto: {errore.strip()[:160]}). "
            "Scegli un modello che le supporta, come gemma4 o qwen3.5, oppure togli le immagini.")


# Un errore è «il modello non vede le immagini» solo se parla di immagini E di mancato supporto, e non di
# altro: memoria, finestra, immagine troppo grande, modello assente restano errori veri, non mascherati.
_TERMINI_IMMAGINE = ("image", "vision", "multimodal", "mmproj", "projector")
_SEGNI_NON_SUPPORTATO = ("not support", "unsupported", "missing data required", "not enabled", "not available",
                         "cannot process", "can't process", "unable to process", "not a vision", "no vision",
                         "invalid content type", "unknown content type", "only text", "text-only", "text only")
_ERRORI_NON_CORRELATI = ("out of memory", "oom", "context", "n_ctx", "too large", "too big", "exceed", "timeout",
                         "timed out", "not found", "no such model", "pull", "decode", "corrupt", "invalid image")


def _errore_immagini(errore: str) -> bool:
    """True quando un errore del server dice che il modello (o il server) non accetta immagini: «does not
    support images/image input», «missing data required for image input» (Ollama), «image input is not
    supported … mmproj» (llama-server senza proiettore), «invalid content type image_url»."""
    err = (errore or "").lower()
    return (any(t in err for t in _TERMINI_IMMAGINE) and any(s in err for s in _SEGNI_NON_SUPPORTATO)
            and not any(n in err for n in _ERRORI_NON_CORRELATI))


def _con_immagini(messaggi: list[dict]) -> bool:
    return any(m.get("immagini") for m in messaggi)


def _messaggi_ollama(messaggi: list[dict]) -> list[dict]:
    """Il campo interno «immagini» diventa «images» (base64 puro) di /api/chat. Senza immagini la
    lista resta la stessa, così i prefissi e i test che la confrontano non cambiano."""
    if not _con_immagini(messaggi):
        return messaggi
    fuori = []
    for m in messaggi:
        immagini = m.get("immagini")
        m = {k: v for k, v in m.items() if k != "immagini"}
        if immagini:
            m["images"] = [i["base64"] for i in immagini]
        fuori.append(m)
    return fuori


def _messaggi_openai(messaggi: list[dict]) -> list[dict]:
    """Le immagini come parti `image_url` con URL `data:` (formato delle API OpenAI, accettato da LM Studio
    e da llama-server con il proiettore multimodale). Il testo vuoto non diventa una parte."""
    if not _con_immagini(messaggi):
        return messaggi
    fuori = []
    for m in messaggi:
        immagini = m.get("immagini")
        m = {k: v for k, v in m.items() if k != "immagini"}
        if immagini:
            testo = m.get("content") or ""
            m["content"] = ([{"type": "text", "text": testo}] if testo else []) + [
                {"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['base64']}"}}
                for i in immagini]
        fuori.append(m)
    return fuori


class _SeparaPensiero:
    """Separa in streaming un ragionamento `<think>…</think>` (o `<thinking>…</thinking>`) scritto IN TESTA
    al contenuto: modelli e template che non usano il campo dedicato del server. I pezzi possono spezzare
    i tag in qualunque punto: si trattiene solo quel che potrebbe ancora essere un tag.

    Chiusura senza apertura: alcuni template mettono `<think>` nel prompt, quindi il modello comincia a
    ragionare senza scriverlo e il primo tag che si vede è `</think>`. Finché non lo si vede, quel testo
    sembra la risposta e va mostrato subito («provvisorio»); se poi arriva una chiusura orfana (fuori da
    un blocco di codice, senza un'apertura prima) tutto il testo già dato diventa ragionamento: evento
    («riclassifica», "") e il seguito è la risposta. Solo la prima, e mai dopo un'apertura vista.
    `pezzo()` restituisce [(tipo, testo)] con tipo «pensiero», «testo» o «riclassifica»."""

    _APERTURE = ("<think>", "<thinking>")
    _CHIUSURE = ("</think>", "</thinking>")

    def __init__(self):
        self.stato = "inizio"           # inizio → dentro → fuori, oppure inizio → provvisorio (→ fuori)
        self.attesa = ""
        self.dopo_chiusura = False      # gli a capo subito dopo </think> non sono la risposta
        self.emesso = ""                # testo già dato nello stato «provvisorio»

    def _in_codice(self, prima: str) -> bool:
        """Il punto dopo `prima` (testo già dato + quel che precede il tag) è dentro codice Markdown."""
        tutto = self.emesso + prima
        return tutto.count("```") % 2 == 1 or tutto.endswith("`")

    @staticmethod
    def _prefisso_di(testo: str, tag: tuple[str, ...]) -> bool:
        return any(t.startswith(testo.lower()) for t in tag)

    def pezzo(self, testo: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        self.attesa += testo
        while self.attesa:
            if self.stato == "inizio":
                corpo = self.attesa.lstrip()
                if not corpo:
                    return out                      # solo spazi finora: si aspetta
                tag = next((t for t in self._APERTURE if corpo.lower().startswith(t)), None)
                if tag:
                    self.stato, self.attesa = "dentro", corpo[len(tag):].lstrip()
                    continue
                if self._prefisso_di(corpo, self._APERTURE):
                    return out                      # «<thi»: forse un tag, serve il pezzo dopo
                self.stato = "provvisorio"
                continue
            if self.stato == "provvisorio":
                basso = self.attesa.lower()
                pos = min(((basso.find(t), t) for t in self._CHIUSURE if t in basso), default=None)
                if pos:
                    i, t = pos
                    prima = self.attesa[:i]
                    aperta = any(a in (self.emesso + prima).lower() for a in self._APERTURE)
                    if aperta:
                        self.stato = "fuori"        # coppia aperta nel testo: niente da riclassificare
                        continue
                    if self._in_codice(prima):
                        out.append(("testo", self.attesa[:i + len(t)]))     # un tag citato nel codice
                        self.emesso += self.attesa[:i + len(t)]
                        self.attesa = self.attesa[i + len(t):]
                        continue
                    out.append(("riclassifica", ""))
                    if prima:
                        out.append(("pensiero", prima))
                    self.stato, self.attesa, self.dopo_chiusura, self.emesso = "fuori", self.attesa[i + len(t):], True, ""
                    continue
                tieni = next((k for k in range(min(len(self.attesa), 12), 0, -1)
                              if self._prefisso_di(self.attesa[-k:], self._CHIUSURE)), 0)
                emetti = self.attesa[:len(self.attesa) - tieni]
                if emetti:
                    out.append(("testo", emetti))
                    self.emesso += emetti
                self.attesa = self.attesa[len(self.attesa) - tieni:]
                return out
            if self.stato == "dentro":
                basso = self.attesa.lower()
                pos = min(((basso.find(t), t) for t in self._CHIUSURE if t in basso), default=None)
                if pos:
                    i, t = pos
                    if i:
                        out.append(("pensiero", self.attesa[:i]))
                    self.stato, self.attesa, self.dopo_chiusura = "fuori", self.attesa[i + len(t):], True
                    continue
                # Si trattiene la coda che potrebbe essere l'inizio di «</think>».
                tieni = next((k for k in range(min(len(self.attesa), 12), 0, -1)
                              if self._prefisso_di(self.attesa[-k:], self._CHIUSURE)), 0)
                emetti = self.attesa[:len(self.attesa) - tieni]
                if emetti:
                    out.append(("pensiero", emetti))
                self.attesa = self.attesa[len(self.attesa) - tieni:]
                return out
            # fuori
            if self.dopo_chiusura:
                self.attesa = self.attesa.lstrip()
                if not self.attesa:
                    return out
                self.dopo_chiusura = False
            out.append(("testo", self.attesa))
            self.attesa = ""
        return out

    def chiudi(self) -> list[tuple[str, str]]:
        """Fine del flusso: quel che resta trattenuto (un «<thi» mai completato, la coda di un pensiero)."""
        resto, self.attesa = self.attesa, ""
        if not resto or (self.stato == "fuori" and self.dopo_chiusura and not resto.strip()):
            return []
        self.emesso = ""
        return [("pensiero" if self.stato == "dentro" else "testo", resto)]


def _eventi_separati(coppie, stato: dict):
    """Gli eventi dalle coppie di _SeparaPensiero; `stato` tiene «testo» e «pensiero» visti (per gli avvisi).
    Dopo una «riclassifica» il testo dato finora era ragionamento: non conta più come risposta."""
    for tipo, t in coppie:
        if tipo == "riclassifica":
            stato["testo"], stato["pensiero"] = False, True
            yield {"tipo": "riclassifica"}
            continue
        stato["testo" if tipo == "testo" else "pensiero"] = True
        yield {"tipo": tipo, "testo": t}


class StrumentiNonSupportati(RuntimeError):
    """Il server o il modello rifiuta gli strumenti (`tools`, function calling) con un errore HTTP:
    il chiamante può ripiegare su un formato testuale (AI Pentester: chiamate in JSON nel testo)."""


def _argomenti(valore):
    """Gli argomenti di una chiamata a strumento: un dict se sono JSON valido, altrimenti il testo così com'è
    (una chiamata malformata resta visibile, non diventa {}). Decodifica anche stringhe JSON doppiamente
    serializzate."""
    if isinstance(valore, dict):
        return valore
    if isinstance(valore, str):
        try:
            dato = json.loads(valore) if valore.strip() else {}
        except json.JSONDecodeError:
            return valore
        if isinstance(dato, str) and dato.lstrip().startswith("{"):
            try:
                dato2 = json.loads(dato)
            except json.JSONDecodeError:
                return valore
            return dato2 if isinstance(dato2, dict) else valore
        return dato if isinstance(dato, dict) else valore
    return {} if valore is None else str(valore)


def _errore_strumenti_non_supportati(errore: str, tipo: str) -> bool:
    """True solo quando il messaggio HTTP indica davvero mancato supporto a tools/template."""
    err = (errore or "").lower()
    if any(e in err for e in ("context", "n_ctx", "not found", "loaded", "out of memory", "oom")):
        return False
    if tipo == "ollama":
        return "tool" in err and ("support" in err or "template" in err)
    return (any(p in err for p in ("tool", "function", "jinja"))
            and any(p in err for p in ("support", "jinja", "unrecognized", "unknown", "not implemented", "invalid")))


SOGLIA_TOKEN_INCERTO = 0.35

_ERRORI_SCHEMA_ESCLUSI = (
    "context", "n_ctx", "too long", "overflow", "exceed", "max_tokens", "not found",
    "no such model", "loaded", "out of memory", "oom", "timeout", "timed out",
)
_TERMINI_SCHEMA = ("response_format", "json_schema", "schema", "structured", "grammar")
_SEGNI_SCHEMA_NON_SUPPORTATO = (
    "not support", "unsupported", "unknown", "unrecognized", "invalid", "not implemented",
    "not allowed", "unexpected", "must be", "only", "does not accept", "cannot use",
)


def _errore_schema_non_supportato(errore: str) -> bool:
    """True solo quando HTTP 400 indica mancato supporto a response_format/json_schema (mai context overflow o modello assente)."""
    err = (errore or "").lower()
    if any(e in err for e in _ERRORI_SCHEMA_ESCLUSI):
        return False
    return any(t in err for t in _TERMINI_SCHEMA) and any(s in err for s in _SEGNI_SCHEMA_NON_SUPPORTATO)


def _errore_logprobs_non_supportati(errore: str) -> bool:
    err = (errore or "").lower()
    if any(e in err for e in _ERRORI_SCHEMA_ESCLUSI):
        return False
    return "logprob" in err and any(s in err for s in _SEGNI_SCHEMA_NON_SUPPORTATO)


def _errore_cache_prompt_non_supportato(errore: str) -> bool:
    err = (errore or "").lower()
    if any(e in err for e in _ERRORI_SCHEMA_ESCLUSI):
        return False
    return "cache_prompt" in err and any(s in err for s in _SEGNI_SCHEMA_NON_SUPPORTATO)


def _calcola_confidenza(logprob_valori: list[float], soglia: float = SOGLIA_TOKEN_INCERTO) -> dict:
    """Riepilogo statistico dai logprob dei token emessi, o {'disponibile': False}."""
    if not logprob_valori:
        return {"disponibile": False}
    probs = [math.exp(min(0.0, lp)) for lp in logprob_valori]
    return {
        "disponibile": True,
        "media": round(sum(probs) / len(probs), 4),
        "minima": round(min(probs), 4),
        "token_incerti": sum(1 for p in probs if p < soglia),
        "token_totali": len(probs),
    }


def chat_stream(motore: Motore, modello: str, messaggi: list[dict], *,
                temperatura: float = 0.3, max_token: int = 4096, tetto_finestra: int = 32768,
                client: httpx.Client | None = None, timeout: float = 900,
                schema: dict | None = None, schema_json: dict | None = None,
                logprobs: bool = False, finestra: int | None = None, traccia=None,
                keep_alive: str | int | None = None, tools: list[dict] | None = None,
                ragionamento: bool = False, seed: int | None = None,
                cache_prompt: bool | None = None):
    """Generatore di eventi della risposta in streaming.

    `schema` / `schema_json` (JSON Schema) vincola la decodifica: `format` di Ollama,
    `response_format` delle API OpenAI (con fallback automatico su HTTP 400 di mancato supporto).
    `logprobs`: se True richiede i logprob dei token sui backend OpenAI-compat e calcola `confidenza` in `fine`.
    `finestra` fissa num_ctx di Ollama invece di dimensionarlo sul prompt: la regia del modo rapporto manda sempre lo stesso
    prefisso, e un num_ctx che cambia fra le chiamate fa ricaricare il modello e
    butta la cache. `traccia` è il callback `trace` di httpcore: il modo rapporto lo usa
    per avere il socket e chiuderlo quando l'utente annulla. `keep_alive` (solo Ollama):
    quanto il modello resta in memoria dopo la risposta; None = quello del motore.
    `tools` (schema degli strumenti OpenAI/Ollama): li offre al modello; le chiamate arrivano
    nell'evento di fine come `tool_calls` = [{"name", "arguments": dict | testo}]. Se il server
    li rifiuta: StrumentiNonSupportati. Senza `tools` richiesta ed eventi sono quelli di sempre.
    `ragionamento` (solo la Chat, su richiesta dell'utente): Ollama riceve `think: true`, e il
    ragionamento del modello (campo `thinking`, `reasoning_content`/`reasoning` delle API OpenAI, o un
    blocco `<think>…</think>` in testa al contenuto) arriva come eventi {"tipo": "pensiero", "testo"}
    distinti dal testo. Se arriva un `</think>` senza apertura, {"tipo": "riclassifica"} dice che il testo
    dato finora era ragionamento (vedi _SeparaPensiero). Spento (il default, per titoli, memoria e vestiti) tutto resta come prima.
    Un messaggio può portare il campo interno `immagini` = [{"mime", "base64"}]: diventa `images` per
    Ollama e parti `image_url` per le API OpenAI. Se il server rifiuta le immagini: ImmaginiNonSupportate.

    Eventi: {"tipo": "testo", "testo": str} ... poi
    {"tipo": "fine", "motivo", "token_letti", "token_generati", "finestra", "avvisi", ...}.
    """
    verifica_locale(motore.url)
    schema_eff = schema_json if schema_json is not None else schema
    nome_schema = "verice_slot" if schema_json is not None else "passo"
    origine_audit = "sintesi_vincolata" if schema_json is not None else "chat"
    proprio = client is None
    client = client or _client_locale(httpx.Timeout(timeout, connect=5))
    coda_testo = ""
    fine_emessa = False
    vera = ATTIVITA.inizio()
    try:
        if motore.tipo == "ollama":
            ka = keep_alive if keep_alive is not None else getattr(motore, "keep_alive", None)
            flusso = _stream_ollama(client, motore, modello, messaggi, temperatura,
                                    max_token, tetto_finestra, schema_eff, finestra, traccia, ka, tools,
                                    ragionamento, logprobs=logprobs, seed=seed)
        else:
            flusso = _stream_openai(client, motore, modello, messaggi, temperatura, max_token, schema_eff, traccia,
                                    tools, ragionamento, logprobs=logprobs, nome_schema=nome_schema,
                                    seed=seed, cache_prompt=cache_prompt)
        for ev in flusso:
            if ev.get("tipo") == "testo":
                coda_testo = (coda_testo + (ev.get("testo") or ""))[-300:]
            elif ev.get("tipo") == "riclassifica":
                coda_testo = ""
            elif ev.get("tipo") == "fine":
                fine_emessa = True
                esito_ev = "interrotto" if ev.get("motivo") == "interrotta" else "ok"
                _registra_audit_llm(
                    motore, modello, messaggi, esito=esito_ev, fine=ev, anteprima=coda_testo,
                    schema_richiesto=bool(schema_eff), origine=origine_audit,
                )
            yield ev
    except Exception as e:
        if not fine_emessa:
            _registra_audit_llm(
                motore, modello, messaggi, esito="errore", anteprima=f"{type(e).__name__}: {e}",
                schema_richiesto=bool(schema_eff), origine=origine_audit,
            )
        raise
    finally:
        if vera:
            ATTIVITA.fine()
        if proprio:
            client.close()


def _entro_il_massimo(motore, modello: str, finestra: int) -> int:
    """La finestra chiesta, o quella massima con cui il modello è partito davvero (prova di avvio): sopra,
    il motore risponderebbe con un errore di memoria. Se il prompt non ci sta lo dicono gli avvisi di fine."""
    massime = getattr(motore, "finestre_massime", None)
    if not massime:
        return finestra
    from .calibrazione import normalizza      # qui: calibrazione importa motori
    return min(finestra, massime.get(normalizza(modello)) or finestra)


def _al_secondo(quanti, durata_ns) -> float | None:
    valido = all(isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 for x in (quanti, durata_ns))
    return round(quanti / (durata_ns / 1e9), 2) if valido else None


def _estensioni(traccia):
    return {"trace": traccia} if traccia else None


def _stream_ollama(client, motore, modello, messaggi, temperatura, max_token, tetto, schema=None, finestra=None,
                   traccia=None, keep_alive=None, tools=None, ragionamento=False, *, logprobs: bool = False,
                   seed: int | None = None):
    finestra = _entro_il_massimo(motore, modello, finestra or finestra_per(messaggi, max_token, tetto))
    opzioni = {"num_ctx": finestra, "temperature": temperatura, "num_predict": max_token}
    if seed is not None:
        opzioni["seed"] = int(seed)
    corpo = {"model": modello, "messages": _messaggi_ollama(messaggi), "stream": True,
             # Ragionamento spento salvo richiesta esplicita della Chat: con 32k token gemma 4 e
             # qwen 3.5 possono passare interi turni a ragionare senza scrivere nulla (osservato in sviluppo).
             "think": bool(ragionamento),
             "options": opzioni}
    if schema:
        corpo["format"] = schema
    if keep_alive is not None:
        corpo["keep_alive"] = keep_alive
    if tools:
        corpo["tools"] = tools
    inizio = time.monotonic()
    while True:
        with client.stream("POST", f"{motore.url}/api/chat", json=corpo, extensions=_estensioni(traccia)) as r:
            if _reindirizzamento(r):
                raise RuntimeError(f"Ollama ha risposto con un reindirizzamento (HTTP {r.status_code}): rifiutato, "
                                   "Verice parla solo con l'indirizzo configurato.")
            if r.status_code >= 400 and _con_immagini(messaggi):
                errore = r.read().decode("utf-8", "replace")
                if _errore_immagini(errore):
                    raise ImmaginiNonSupportate(_messaggio_immagini(modello, _testo_errore(errore)))
            if r.status_code == 400 and tools:
                errore = r.read().decode("utf-8", "replace")
                # «… does not support tools»: modello senza chiamate a strumenti native.
                if _errore_strumenti_non_supportati(errore, "ollama"):
                    raise StrumentiNonSupportati(f"Ollama: {modello} non supporta gli strumenti ({errore[:200]})")
            if r.status_code == 400 and "think" in corpo:
                errore = r.read().decode("utf-8", "replace")
                if "think" not in errore.lower():
                    raise RuntimeError(f"Ollama ha rifiutato la richiesta: {errore[:300]}")
                if corpo["think"] is False and "not support" not in errore.lower():
                    # Modelli che non spengono il ragionamento (gpt-oss su alcune versioni di Ollama
                    # accettano solo «low»/«medium»/«high»): il minimo possibile.
                    corpo["think"] = "low"
                else:
                    corpo.pop("think")          # modello senza modalità di ragionamento (o «low» rifiutato)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Ollama: HTTP {r.status_code}: {r.read()[:300]!r}")
            testo_visto = ragionamento_visto = False
            chiamate: list[dict] = []
            extra = (lambda: {"tool_calls": chiamate}) if tools else dict
            separa = _SeparaPensiero() if ragionamento else None
            for riga in r.iter_lines():
                if not riga.strip():
                    continue
                dato = json.loads(riga)
                if dato.get("error"):
                    if _con_immagini(messaggi) and _errore_immagini(str(dato["error"])):
                        raise ImmaginiNonSupportate(_messaggio_immagini(modello, str(dato["error"])))
                    raise RuntimeError(f"Ollama: {dato['error']}")
                messaggio = dato.get("message") or {}
                pezzo = messaggio.get("content") or ""
                for c in messaggio.get("tool_calls") or []:
                    f = (c or {}).get("function") or {}
                    chiamate.append({"name": str(f.get("name") or ""), "arguments": _argomenti(f.get("arguments"))})
                if separa is not None:
                    if messaggio.get("thinking"):
                        ragionamento_visto = True
                        yield {"tipo": "pensiero", "testo": messaggio["thinking"]}
                    visti = {"testo": testo_visto, "pensiero": ragionamento_visto}
                    yield from _eventi_separati(separa.pezzo(pezzo) + (separa.chiudi() if dato.get("done") else []),
                                                visti)
                    testo_visto, ragionamento_visto = visti["testo"], visti["pensiero"]
                elif pezzo:
                    testo_visto = True
                    yield {"tipo": "testo", "testo": pezzo}
                elif messaggio.get("thinking"):
                    ragionamento_visto = True   # gpt-oss ragiona anche con think spento (misurato il 10/12)
                if dato.get("done"):
                    motivo = dato.get("done_reason") or "stop"
                    letti = dato.get("prompt_eval_count") or 0
                    generati = dato.get("eval_count") or 0
                    _registra_velocita(modello, dato)
                    elapsed = max(0.0, time.monotonic() - inizio)
                    tot_ns = dato.get("total_duration")
                    durata_ms = (round(tot_ns / 1e6, 1)
                                 if isinstance(tot_ns, (int, float)) and not isinstance(tot_ns, bool) and tot_ns > 0
                                 else round(elapsed * 1000, 1))
                    ev_ns = dato.get("eval_duration")
                    if generati > 0 and isinstance(ev_ns, (int, float)) and not isinstance(ev_ns, bool) and ev_ns > 0:
                        tok_s = round(generati / (ev_ns / 1e9), 2)
                    elif generati > 0 and elapsed > 0:
                        tok_s = round(generati / elapsed, 2)
                    else:
                        tok_s = None
                    fine = {"tipo": "fine", "motivo": motivo, "token_letti": letti,
                            "token_generati": generati, "finestra": finestra,
                            "prompt_tokens": letti, "eval_tokens": generati,
                            "durata_ms": durata_ms, "tok_s": tok_s,
                            "avvisi": avvisi_fine(messaggi, motivo, letti, generati, max_token, finestra,
                                                  solo_ragionamento=ragionamento_visto and not testo_visto
                                                  and not chiamate),
                            **extra()}
                    if "prompt_cache_hit" in dato:
                        fine["prompt_cache_hit"] = bool(dato["prompt_cache_hit"])
                    lettura = _al_secondo(letti, dato.get("prompt_eval_duration"))
                    if lettura is not None:
                        fine["lettura_tok_s"] = lettura
                    carico_ns = dato.get("load_duration")
                    if isinstance(carico_ns, (int, float)) and not isinstance(carico_ns, bool) and carico_ns >= 0:
                        fine["caricamento_ms"] = round(carico_ns / 1e6, 1)
                    if schema:
                        fine["schema_fallback"] = False
                    yield fine
                    return
            # Flusso chiuso senza l'evento finale: la risposta può essere incompleta.
            if separa is not None:
                yield from _eventi_separati(separa.chiudi(), {})
            fine = {"tipo": "fine", "motivo": "interrotta", "token_letti": 0, "token_generati": 0,
                    "finestra": finestra, "prompt_tokens": 0, "eval_tokens": 0,
                    "durata_ms": round(max(0.0, time.monotonic() - inizio) * 1000, 1), "tok_s": None,
                    "avvisi": ["Il server ha chiuso il flusso prima della fine: risposta forse incompleta."], **extra()}
            if schema:
                fine["schema_fallback"] = False
            yield fine
            return


def _testo_errore(errore: str) -> str:
    """Il messaggio di un corpo d'errore JSON ({"error": "…"} o {"error": {"message": "…"}}), o il testo."""
    try:
        dato = json.loads(errore)
    except ValueError:
        return errore
    e = dato.get("error") if isinstance(dato, dict) else None
    if isinstance(e, dict):
        e = e.get("message")
    return e if isinstance(e, str) and e else errore


def _stream_openai(client, motore, modello, messaggi, temperatura, max_token, schema=None, traccia=None, tools=None,
                   ragionamento=False, *, logprobs: bool = False, nome_schema: str = "passo",
                   seed: int | None = None, cache_prompt: bool | None = None):
    corpo = {"model": modello, "messages": _messaggi_openai(messaggi), "stream": True,
             "temperature": temperatura, "max_tokens": max_token,
             "stream_options": {"include_usage": True}}
    if seed is not None:
        corpo["seed"] = int(seed)
    usa_cache = cache_prompt if cache_prompt is not None else ("llama" in (motore.nome or "").lower())
    if usa_cache:
        corpo["cache_prompt"] = True
    if schema:
        corpo["response_format"] = {"type": "json_schema",
                                    "json_schema": {"name": nome_schema, "strict": True, "schema": schema}}
    if logprobs:
        corpo["logprobs"] = True
    if tools:
        corpo["tools"] = tools
    schema_fallback = False
    inizio = time.monotonic()
    while True:
        motivo, letti, generati, finito = None, 0, 0, False
        testo_visto = ragionamento_visto = False
        parziali: dict[int, dict] = {}           # chiamate a strumenti, per indice: gli argomenti arrivano a pezzi
        ultimo_senza_indice: dict = {"id": None, "indice": -1}
        separa = _SeparaPensiero() if ragionamento else None
        logprob_valori: list[float] = []
        tok_s_server: float | None = None
        lettura_server: float | None = None
        prompt_cache_hit: bool | None = None
        with client.stream("POST", f"{motore.url}/v1/chat/completions", json=corpo,
                           extensions=_estensioni(traccia)) as r:
            if _reindirizzamento(r):
                raise RuntimeError(f"{motore.nome}: reindirizzamento (HTTP {r.status_code}) rifiutato: Verice parla solo "
                                   "con l'indirizzo configurato.")
            if r.status_code >= 400:
                errore_bytes = r.read()
                errore = errore_bytes.decode("utf-8", "replace")
                if _con_immagini(messaggi) and _errore_immagini(errore):
                    raise ImmaginiNonSupportate(_messaggio_immagini(modello, _testo_errore(errore)))
                if tools and _errore_strumenti_non_supportati(errore, "openai"):
                    raise StrumentiNonSupportati(f"{motore.nome}: {modello} non supporta gli strumenti "
                                                 f"(HTTP {r.status_code}: {errore[:200]})")
                if r.status_code == 400 and "response_format" in corpo and _errore_schema_non_supportato(errore):
                    corpo.pop("response_format")
                    schema_fallback = True
                    continue
                if r.status_code == 400 and "logprobs" in corpo and _errore_logprobs_non_supportati(errore):
                    corpo.pop("logprobs")
                    continue
                if r.status_code == 400 and "cache_prompt" in corpo and _errore_cache_prompt_non_supportato(errore):
                    corpo.pop("cache_prompt")
                    continue
                raise RuntimeError(f"{motore.nome}: HTTP {r.status_code}: {errore_bytes[:300]!r}")
            for riga in r.iter_lines():
                if not riga.startswith("data:"):
                    continue
                carico = riga[5:].strip()
                if not carico:
                    continue                      # keepalive
                if carico == "[DONE]":
                    finito = True
                    break
                dato = json.loads(carico)
                if dato.get("error"):
                    errore = dato["error"]
                    testo_err = str(errore.get("message", errore) if isinstance(errore, dict) else errore)
                    if _con_immagini(messaggi) and _errore_immagini(testo_err):
                        raise ImmaginiNonSupportate(_messaggio_immagini(modello, testo_err))
                    raise RuntimeError(f"{motore.nome}: {testo_err}")
                if isinstance(dato.get("usage"), dict):
                    usage = dato["usage"]
                    letti = usage.get("prompt_tokens") or letti
                    generati = usage.get("completion_tokens") or generati
                    dettagli = usage.get("prompt_tokens_details")
                    if isinstance(dettagli, dict) and isinstance(dettagli.get("cached_tokens"), int):
                        prompt_cache_hit = dettagli["cached_tokens"] > 0
                if isinstance(dato.get("timings"), dict):
                    timings = dato["timings"]
                    pps = timings.get("predicted_per_second")
                    if isinstance(pps, (int, float)) and not isinstance(pps, bool) and pps > 0:
                        tok_s_server = round(float(pps), 2)
                    lps = timings.get("prompt_per_second")
                    if isinstance(lps, (int, float)) and not isinstance(lps, bool) and lps > 0:
                        lettura_server = round(float(lps), 2)
                    if isinstance(timings.get("cache_n"), int):
                        prompt_cache_hit = timings["cache_n"] > 0
                for scelta in dato.get("choices") or []:
                    delta = scelta.get("delta") or {}
                    pezzo = delta.get("content") or ""
                    if logprobs and isinstance(scelta.get("logprobs"), dict):
                        for voce_lp in scelta["logprobs"].get("content") or []:
                            if isinstance(voce_lp, dict):
                                lp_val = voce_lp.get("logprob")
                                if isinstance(lp_val, (int, float)) and not isinstance(lp_val, bool) and math.isfinite(lp_val):
                                    logprob_valori.append(float(lp_val))
                    for i, c in enumerate(delta.get("tool_calls") or []):
                        if not isinstance(c, dict):
                            continue
                        idx_raw = c.get("index")
                        if isinstance(idx_raw, int) and not isinstance(idx_raw, bool):
                            indice = idx_raw
                        else:
                            cid = c.get("id")
                            if cid and cid != ultimo_senza_indice["id"]:
                                indice = max(parziali, default=-1) + 1
                                ultimo_senza_indice.update(id=cid, indice=indice)
                            elif ultimo_senza_indice["indice"] >= 0 and i == 0:
                                indice = ultimo_senza_indice["indice"]
                            else:
                                indice = i
                        voce = parziali.setdefault(indice, {"name": "", "arguments": ""})
                        f = c.get("function") if isinstance(c.get("function"), dict) else {}
                        nome_delta = str(f.get("name") or "")
                        if nome_delta and nome_delta != voce["name"]:
                            voce["name"] += nome_delta
                        args = f.get("arguments")
                        voce["arguments"] += json.dumps(args) if isinstance(args, dict) else (
                            str(args) if args is not None else "")
                    if separa is not None:
                        pensiero = delta.get("reasoning_content") or delta.get("reasoning")
                        if isinstance(pensiero, str) and pensiero:
                            ragionamento_visto = True
                            yield {"tipo": "pensiero", "testo": pensiero}
                        visti = {"testo": testo_visto, "pensiero": ragionamento_visto}
                        yield from _eventi_separati(separa.pezzo(pezzo if isinstance(pezzo, str) else ""), visti)
                        testo_visto, ragionamento_visto = visti["testo"], visti["pensiero"]
                    elif pezzo:
                        testo_visto = True
                        yield {"tipo": "testo", "testo": pezzo}
                    elif delta.get("reasoning_content") or delta.get("reasoning"):
                        ragionamento_visto = True   # llama.cpp: reasoning_content; LM Studio: anche reasoning
                    if scelta.get("finish_reason"):
                        motivo = scelta["finish_reason"]
        break
    if separa is not None:
        visti = {"testo": testo_visto, "pensiero": ragionamento_visto}
        yield from _eventi_separati(separa.chiudi(), visti)
        testo_visto, ragionamento_visto = visti["testo"], visti["pensiero"]
    avvisi = avvisi_fine(messaggi, motivo, letti, generati, max_token,
                         solo_ragionamento=ragionamento_visto and not testo_visto and not parziali)
    if not finito and motivo is None:
        # Connessione chiusa senza finish_reason né [DONE]: non spacciarla per una fine normale.
        motivo = "interrotta"
        avvisi.append("Il server ha chiuso il flusso prima della fine: risposta forse incompleta.")
    elapsed = max(0.0, time.monotonic() - inizio)
    durata_ms = round(elapsed * 1000, 1)
    tok_s = tok_s_server if tok_s_server is not None else (round(generati / elapsed, 2) if generati > 0 and elapsed > 0 else None)
    fine = {"tipo": "fine", "motivo": motivo or "stop", "token_letti": letti, "token_generati": generati,
            "finestra": None, "prompt_tokens": letti, "eval_tokens": generati,
            "durata_ms": durata_ms, "tok_s": tok_s, "avvisi": avvisi}
    if prompt_cache_hit is not None:
        fine["prompt_cache_hit"] = prompt_cache_hit
    if lettura_server is not None:
        fine["lettura_tok_s"] = lettura_server
    if schema:
        fine["schema_fallback"] = schema_fallback
    if logprobs:
        fine["confidenza"] = _calcola_confidenza(logprob_valori)
    if tools:
        fine["tool_calls"] = [{"name": v["name"], "arguments": _argomenti(v["arguments"])}
                              for _, v in sorted(parziali.items())]
    yield fine


_PENSIERO = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_FINE_PENSIERO = re.compile(r"^.*</think(?:ing)?>", re.S | re.I)


def estrai_json(testo: str, chiave: str | None = None) -> dict | None:
    """Il primo oggetto JSON nella risposta di un modello, anche dentro ```json … ```, con prosa attorno
    o dopo un ragionamento `<think>…</think>` (che si toglie prima: può contenere graffe e bozze di
    JSON). Con `chiave`, il primo oggetto che la contiene. None se non c'è.

    Un `</think>` senza apertura (alcuni template la mangiano) toglie tutto ciò che lo precede."""
    t = _PENSIERO.sub("", testo or "")
    t = _FINE_PENSIERO.sub("", t)
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", t):
        try:
            valore, _ = decoder.raw_decode(t, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(valore, dict) and (chiave is None or chiave in valore):
            return valore
    return None


def chat_completa(motore, modello, messaggi, tools: list[dict] | None = None, *,
                  schema_json: dict | None = None, logprobs: bool = False, **kw) -> tuple[str, dict]:
    """Versione non in streaming: (testo, evento di fine). Con `tools` l'evento di fine porta
    `tool_calls` (vedi chat_stream); un server che li rifiuta solleva StrumentiNonSupportati.
    `schema_json` attiva structured output vincolato (con fallback automatico su HTTP 400 OpenAI-compat);
    `logprobs` raccoglie la confidenza statistica dei token dove il backend la espone."""
    parti, fine = [], {}
    if tools:
        kw["tools"] = tools
    if schema_json is not None:
        kw["schema_json"] = schema_json
    if logprobs:
        kw["logprobs"] = True
    for ev in chat_stream(motore, modello, messaggi, **kw):
        if ev["tipo"] == "testo":
            parti.append(ev["testo"])
        elif ev["tipo"] == "riclassifica":
            parti.clear()               # il testo dato finora era ragionamento (solo con ragionamento=True)
        elif ev["tipo"] == "fine":
            fine = ev
    return "".join(parti), fine


# ---------- prefisso canonico, DCCD ("reason free, constrain late") e fan-out parallelo ----------

def ordina_prefisso_canonico(sistema: str, contesto_statico: str = "",
                             richiesta_dinamica: str = "") -> list[dict]:
    """Ordina sempre statico → dinamico per preservare il prefix caching KV su llama-server/Ollama.
    Evita di inserire metadati per-turno o istruzioni variabili prima del contesto di sistema/documenti."""
    messaggi: list[dict] = []
    sist = (sistema or "").strip()
    stat = (contesto_statico or "").strip()
    if sist and stat:
        messaggi.append({"role": "system", "content": f"{sist}\n\n{stat}"})
    elif sist:
        messaggi.append({"role": "system", "content": sist})
    elif stat:
        messaggi.append({"role": "system", "content": stat})
    din = (richiesta_dinamica or "").strip()
    if din:
        messaggi.append({"role": "user", "content": din})
    return messaggi


def impronta_prefisso(messaggi: list[dict], *, escludi_ultimo: bool = False) -> str:
    """Impronta SHA-256 breve del prefisso dei messaggi, per verificare che resti immutato fra turni."""
    fetta = messaggi[:-1] if escludi_ultimo and len(messaggi) > 1 else messaggi
    carico = json.dumps([{"role": m.get("role", ""), "content": m.get("content", "")} for m in fetta],
                        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(carico.encode("utf-8")).hexdigest()[:16]


_ISTRUZIONE_BOZZA_DCCD = (
    "Ragiona in modo breve e preciso in testo semplice (massimo 6-8 righe): verifica fatti, "
    "negazioni, eccezioni e valori esatti. NON emettere ancora JSON."
)
_ISTRUZIONE_PROIEZIONE_DCCD = (
    "Converti esattamente l'analisi precedente nell'oggetto JSON richiesto dallo schema, "
    "senza cambiare conclusioni o aggiungere fatti non presenti."
)


def chat_dccd(motore, modello: str, messaggi: list[dict], schema_json: dict, *,
              max_token_bozza: int = 384, max_token_proiezione: int = 1024,
              temperatura_bozza: float = 0.2, temperatura_proiezione: float = 0.0,
              istruzione_bozza: str = _ISTRUZIONE_BOZZA_DCCD,
              istruzione_proiezione: str = _ISTRUZIONE_PROIEZIONE_DCCD,
              logprobs: bool = False, finestra: int | None = None,
              chiama=None, **kw) -> tuple[str, dict]:
    """Draft-Conditioned Constrained Decoding («Reason Free, Constrain Late»).

    1. Genera una breve bozza non vincolata (schema_json=None) preservando la massa di probabilità
       del ragionamento sui modelli 4B-9B (niente Constraint Tax dal token 1).
    2. Proietta la bozza nello schema_json vincolato, appendendo i turni in coda così il prefisso
       KV statico resta in cache. Se la bozza fallisce o è vuota, ripiega su chiamata diretta."""
    fn = chiama or chat_completa
    kw_base = dict(kw)
    if finestra is not None:
        kw_base["finestra"] = finestra

    # Passo 1: bozza libera mantenendo intatto il prefisso dei messaggi.
    msg_bozza = [*messaggi, {"role": "user", "content": istruzione_bozza}]
    bozza = ""
    fine_bozza: dict = {}
    try:
        bozza, fine_bozza = fn(motore, modello, msg_bozza,
                               temperatura=temperatura_bozza, max_token=max_token_bozza,
                               schema_json=None, logprobs=False, **kw_base)
        bozza = _PENSIERO.sub("", bozza or "").strip()
    except Exception:  # noqa: BLE001 — fail-safe: chiamata vincolata diretta
        bozza = ""

    if not bozza:
        testo, fine = fn(motore, modello, messaggi, temperatura=temperatura_proiezione,
                         max_token=max_token_proiezione, schema_json=schema_json,
                         logprobs=logprobs, **kw_base)
        fine = dict(fine or {})
        fine["dccd"] = False
        fine["dccd_fallback"] = True
        return testo, fine

    # Passo 2: proiezione vincolata condizionata alla bozza (append-only per cache KV).
    msg_proj = [
        *messaggi,
        {"role": "assistant", "content": bozza},
        {"role": "user", "content": istruzione_proiezione},
    ]
    testo, fine_proj = fn(motore, modello, msg_proj, temperatura=temperatura_proiezione,
                          max_token=max_token_proiezione, schema_json=schema_json,
                          logprobs=logprobs, **kw_base)
    fine = dict(fine_proj or {})
    fine["dccd"] = True
    fine["dccd_fallback"] = False
    fine["bozza_caratteri"] = len(bozza)
    fine["token_generati_bozza"] = int((fine_bozza or {}).get("token_generati") or 0)
    fine["token_letti_tot"] = int((fine_bozza or {}).get("token_letti") or 0) + int(fine.get("token_letti") or 0)
    fine["token_generati_tot"] = fine["token_generati_bozza"] + int(fine.get("token_generati") or 0)
    fine["durata_ms_tot"] = round(
        float((fine_bozza or {}).get("durata_ms") or 0.0) + float(fine.get("durata_ms") or 0.0), 1
    )
    return testo, fine


def chat_parallela(motore: Motore, modello: str, messaggi_prefisso: list[dict],
                   varianti: list[str] | None = None, *, n: int | None = None,
                   max_concorrenza: int = 8, temperature: list[float] | None = None,
                   semi: list[int] | None = None, temperatura_default: float = 0.7,
                   max_token: int = 2048, timeout: float = 300,
                   schema_json: dict | None = None, logprobs: bool = False,
                   finestra: int | None = None, chiama=None, **kw) -> list[dict]:
    """Fan-out parallelo di K candidati sullo stesso prefisso KV immutabile (llama-server --parallel
    o OLLAMA_NUM_PARALLEL). Mantiene l'ordine deterministico dei risultati [0..K-1].

    Si può passare `varianti` (lista di messaggi utente finali, uno per ramo) oppure `n` (K repliche
    dello stesso prefisso con temperature/semi diversi per esplorazione Best-of-K / RSA)."""
    if varianti is not None:
        k = len(varianti)
    elif n is not None and n > 0:
        k = int(n)
    else:
        return []
    if k == 0:
        return []

    fn = chiama or chat_completa
    workers = max(1, min(int(max_concorrenza), k))
    impronta = impronta_prefisso(messaggi_prefisso)

    def _costruisci(i: int):
        msgs = list(messaggi_prefisso)
        if varianti is not None and varianti[i]:
            msgs.append({"role": "user", "content": varianti[i]})
        temp = temperature[i] if temperature and i < len(temperature) else temperatura_default
        seed = semi[i] if semi and i < len(semi) else (1000 + i)
        return msgs, temp, seed

    # Client condiviso con pool dimensionato sui worker (solo se non si usa una funzione stub in test).
    client_condiviso = None
    if chiama is None:
        verifica_locale(motore.url)
        client_condiviso = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=5), trust_env=False, follow_redirects=False,
            limits=httpx.Limits(max_connections=workers + 2, max_keepalive_connections=workers + 2),
        )

    def _esegui_uno(i: int) -> dict:
        msgs, temp, seed = _costruisci(i)
        call_kw = dict(kw)
        if finestra is not None:
            call_kw["finestra"] = finestra
        if client_condiviso is not None:
            call_kw["client"] = client_condiviso
        try:
            testo, fine = fn(motore, modello, msgs, temperatura=temp, max_token=max_token,
                             timeout=timeout, schema_json=schema_json, logprobs=logprobs,
                             seed=seed, **call_kw)
            return {"indice": i, "testo": testo, "fine": fine or {}, "errore": None,
                    "temperatura": temp, "seed": seed, "impronta_prefisso": impronta}
        except Exception as e:  # noqa: BLE001 — un ramo guasto non blocca gli altri candidati
            return {"indice": i, "testo": "", "fine": {}, "errore": f"{type(e).__name__}: {e}",
                    "temperatura": temp, "seed": seed, "impronta_prefisso": impronta}

    try:
        if workers == 1:
            return [_esegui_uno(i) for i in range(k)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futuri = [pool.submit(_esegui_uno, i) for i in range(k)]
            return [f.result() for f in futuri]
    finally:
        if client_condiviso is not None:
            client_condiviso.close()


# ---------- download di un modello (solo Ollama, solo su richiesta dell'utente) ----------

# Nome di un modello della libreria di Ollama: «modello[:tag]» o «utente/modello[:tag]».
# Niente host di registro (hf.co/…, un server qualsiasi), spazi, «..» o caratteri di controllo.
# Libreria di Ollama («utente/»modello:tag) oppure un GGUF di Hugging Face come lo scarica Ollama:
# «hf.co/utente/Repo:QUANT» (maiuscole ammesse, sono quelle del repo). «..» resta vietato sotto.
NOME_MODELLO = re.compile(r"^(?:(?:[a-z0-9][a-z0-9._-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,79}"
                          r"|hf\.co/[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95})"
                          r"(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,79})?$")
TIMEOUT_PULL = httpx.Timeout(connect=5, read=600, write=30, pool=5)   # la verifica del file tace a lungo

STATI_PULL = {"pulling manifest": "Preparo il download…", "verifying sha256 digest": "Controllo che il file sia integro…",
              "writing manifest": "Registro il modello…", "removing any unused layers": "Faccio pulizia…",
              "removing unused layers": "Faccio pulizia…", "success": "Fatto."}


def nome_modello_valido(nome) -> bool:
    return isinstance(nome, str) and bool(NOME_MODELLO.fullmatch(nome)) and ".." not in nome


class Scaricamento:
    """Una richiesta lunga verso il server di modelli (un download, una risposta in streaming).
    `traccia` va passato come callback `trace` di httpcore; `annulla()` (da qualunque thread)
    chiude subito il socket: chiudere il client httpx da un altro thread non sblocca una lettura
    in corso (vedi vestiti/grc/rapporto.py, misurato il 4/12), shutdown() + close() del socket sì.
    Il server, vista la connessione chiusa, smette di generare."""

    def __init__(self):
        self.annullato = threading.Event()
        self._prese = []
        self._lock = threading.Lock()

    def traccia(self, evento, info):
        if evento == "connection.connect_tcp.complete" and info.get("return_value") is not None:
            presa = info["return_value"].get_extra_info("socket")
            with self._lock:
                self._prese.append(presa)
            if self.annullato.is_set():
                self._chiudi()

    def _chiudi(self):
        with self._lock:
            prese = list(self._prese)
        for s in prese:
            for passo in (lambda: s.shutdown(socket.SHUT_RDWR), lambda: s.close()):
                try:
                    passo()
                except (OSError, AttributeError):
                    pass

    def annulla(self):
        self.annullato.set()
        self._chiudi()


def scarica_ollama(motore: Motore, modello: str, *, controllo: Scaricamento | None = None,
                   client: httpx.Client | None = None):
    """Scarica `modello` con `POST /api/pull` di Ollama e ne inoltra l'avanzamento.

    Eventi: {"tipo": "progresso", "stato", "stato_ollama", "scaricati", "totale",
    "percentuale"} ... poi uno fra {"tipo": "fine", "modello"}, {"tipo": "errore", "testo"},
    {"tipo": "annullato"}. La percentuale somma i byte di tutti i layer annunciati finora e
    non torna mai indietro: Ollama scarica i layer uno dopo l'altro, il primo è il modello e
    pesa quasi tutto. Nessun proxy (`trust_env=False`), solo URL locali."""
    verifica_locale(motore.url)
    if motore.tipo != "ollama":
        raise ValueError("solo Ollama scarica i modelli da Verice: con LM Studio o llama.cpp si usa il loro programma")
    if not nome_modello_valido(modello):
        raise ValueError(f"nome di modello non valido: {modello!r}")
    controllo = controllo or Scaricamento()
    proprio = client is None
    client = client or _client_locale(TIMEOUT_PULL)
    totali, fatti, percentuale = {}, {}, 0.0
    try:
        with client.stream("POST", f"{motore.url}/api/pull", json={"model": modello, "stream": True},
                           extensions={"trace": controllo.traccia}) as r:
            if _reindirizzamento(r):
                yield {"tipo": "errore", "testo": f"Ollama ha risposto con un reindirizzamento (HTTP {r.status_code}): "
                                                  "download rifiutato, Verice parla solo con l'indirizzo configurato."}
                return
            if r.status_code >= 400:
                testo = r.read().decode("utf-8", "replace")
                try:
                    testo = json.loads(testo).get("error") or testo
                except (ValueError, AttributeError):
                    pass
                yield {"tipo": "errore", "testo": f"Ollama ha rifiutato il download (HTTP {r.status_code}): {testo[:300]}"}
                return
            for riga in r.iter_lines():
                if controllo.annullato.is_set():
                    yield {"tipo": "annullato"}
                    return
                if not riga.strip():
                    continue
                dato = json.loads(riga)
                if dato.get("error"):
                    yield {"tipo": "errore", "testo": f"Ollama non è riuscito a scaricare il modello: {dato['error']}"}
                    return
                stato = str(dato.get("status") or "")
                if stato == "success":
                    yield {"tipo": "fine", "modello": modello}
                    return
                digest = dato.get("digest")
                if digest and isinstance(dato.get("total"), int):
                    totali[digest] = dato["total"]
                    fatti[digest] = min(int(dato.get("completed") or 0), dato["total"])
                totale, scaricati = sum(totali.values()), sum(fatti.values())
                if totale:
                    percentuale = max(percentuale, round(100 * scaricati / totale, 1))
                leggibile = STATI_PULL.get(stato) or ("Scarico il modello…" if stato.startswith("pulling") else stato)
                yield {"tipo": "progresso", "stato": leggibile, "stato_ollama": stato,
                       "scaricati": scaricati if totale else None, "totale": totale or None,
                       "percentuale": percentuale if totale else None}
        if controllo.annullato.is_set():
            yield {"tipo": "annullato"}
        else:
            yield {"tipo": "errore", "testo": "Il download si è interrotto prima della fine: riprova."}
    except (httpx.HTTPError, OSError, ValueError) as e:
        if controllo.annullato.is_set():
            yield {"tipo": "annullato"}
        elif isinstance(e, httpx.ConnectError):
            yield {"tipo": "errore", "testo": "Ollama non risponde: è ancora aperto?"}
        else:
            yield {"tipo": "errore", "testo": f"Download interrotto: {type(e).__name__}: {e}"}
    finally:
        if proprio:
            client.close()


# ---------- memoria: modelli caricati e scarico (solo Ollama) ----------

# Valori di inattività proposti all'utente. «-1» = mai: Ollama vuole il numero -1, perché la
# stringa «-1» senza unità non è una durata valida per lui (time.ParseDuration di Go).
KEEP_ALIVE_AMMESSI = ("2m", "5m", "10m", "-1")
TIMEOUT_MEMORIA = httpx.Timeout(3.0, connect=0.5)


def keep_alive_ollama(valore: str | None) -> str | int | None:
    """Il valore da mandare a Ollama per una scelta dell'utente; None se non è fra gli ammessi."""
    if valore not in KEEP_ALIVE_AMMESSI:
        return None
    return -1 if valore == "-1" else valore


def _nome_caricabile(nome) -> bool:
    # I nomi arrivano da /api/ps o dalla pagina e vanno solo in un corpo JSON verso il loopback:
    # basta escludere vuoti, troppo lunghi e caratteri di controllo (hf.co/… è un nome valido).
    return isinstance(nome, str) and 0 < len(nome) <= 200 and not any(ord(c) < 32 for c in nome)


def _secondi_alla_scadenza(scadenza: str, ora=None) -> int | None:
    """Secondi da ora a `expires_at` di Ollama (ISO 8601 con nanosecondi); None se illeggibile."""
    from datetime import datetime, timezone
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$", scadenza or "")
    if not m:
        return None
    testo = m.group(1) + ("." + m.group(2)[:6].ljust(6, "0") if m.group(2) else "") + \
        ("+00:00" if m.group(3) in (None, "Z") else m.group(3))
    try:
        quando = datetime.fromisoformat(testo)
    except ValueError:
        return None
    return int((quando - (ora or datetime.now(timezone.utc))).total_seconds())


def modelli_in_memoria(motore: Motore, client: httpx.Client | None = None) -> dict:
    """I modelli che il server ha caricato adesso, da `GET /api/ps` di Ollama.

    {"gestibile", "raggiungibile", "modelli": [{"nome", "size_gib", "size_vram_gib", "scadenza",
    "secondi_rimasti", "finestra"}]}. `finestra` è il `context_length` con cui il modello è caricato
    (None se Ollama non lo dice). Le dimensioni sono in GiB (2^30), come nel resto di Verice: `size_gib`
    è la memoria totale occupata (pesi + cache), `size_vram_gib` la parte sulla GPU. LM Studio e
    llama-server non hanno quest'interfaccia: «gestibile» falso, lista vuota, nessun errore.
    Ollama spento: «raggiungibile» falso. Mai un'eccezione."""
    verifica_locale(motore.url)
    if motore.tipo != "ollama":
        return {"gestibile": False, "raggiungibile": True, "modelli": []}
    proprio = client is None
    client = client or _client_locale(TIMEOUT_MEMORIA)
    try:
        r = client.get(f"{motore.url}/api/ps")
        r.raise_for_status()
        voci = r.json().get("models") or []
    except (httpx.HTTPError, ValueError, AttributeError, OSError):
        return {"gestibile": True, "raggiungibile": False, "modelli": []}
    finally:
        if proprio:
            client.close()
    modelli = []
    for v in voci if isinstance(voci, list) else []:
        if not isinstance(v, dict) or not _nome_caricabile(v.get("name") or v.get("model")):
            continue
        totale = v.get("size") if isinstance(v.get("size"), int) else None
        vram = v.get("size_vram") if isinstance(v.get("size_vram"), int) else None
        scadenza = v.get("expires_at") if isinstance(v.get("expires_at"), str) else None
        modelli.append({"nome": v.get("name") or v.get("model"),
                        "size_gib": None if totale is None else round(totale / 2 ** 30, 2),
                        "size_vram_gib": None if vram is None else round(vram / 2 ** 30, 2),
                        "scadenza": scadenza, "secondi_rimasti": _secondi_alla_scadenza(scadenza) if scadenza else None,
                        "finestra": v.get("context_length") if isinstance(v.get("context_length"), int) else None})
    return {"gestibile": True, "raggiungibile": True, "modelli": modelli}


def scarica_modello(motore: Motore, modello: str, client: httpx.Client | None = None,
                    timeout: float = 3.0) -> dict:
    """Toglie subito `modello` dalla memoria (RAM e VRAM): `POST /api/generate` senza prompt e
    con `keep_alive: 0`, che Ollama tratta come scarico senza caricare nulla
    (`done_reason: "unload"`, verificato in model_manager.py il 1/8). Timeout breve.

    {"ok", "modello", "motivo"}: con Ollama spento, un nome non valido o un motore che non
    lo permette (LM Studio, llama-server) «ok» è falso e «motivo» lo dice. Mai un'eccezione."""
    verifica_locale(motore.url)
    if motore.tipo != "ollama":
        return {"ok": False, "modello": modello, "motivo": f"{motore.nome or 'Questo server'} non permette di "
                                                           "liberare la memoria da Verice: usa il suo programma."}
    if not _nome_caricabile(modello):
        return {"ok": False, "modello": modello, "motivo": "nome di modello non valido"}
    proprio = client is None
    client = client or _client_locale(httpx.Timeout(timeout, connect=min(0.5, timeout)))
    try:
        r = client.post(f"{motore.url}/api/generate", json={"model": modello, "keep_alive": 0, "stream": False})
        if r.status_code == 404:
            # Modello sconosciuto al server: non può essere in memoria.
            return {"ok": True, "modello": modello, "motivo": "non era in memoria"}
        r.raise_for_status()
        return {"ok": True, "modello": modello, "motivo": ""}
    except httpx.TimeoutException:
        return {"ok": False, "modello": modello, "motivo": "Ollama non ha risposto in tempo"}
    except (httpx.HTTPError, OSError) as e:
        return {"ok": False, "modello": modello,
                "motivo": "Ollama non risponde" if isinstance(e, httpx.ConnectError) else f"{type(e).__name__}: {e}"[:200]}
    finally:
        if proprio:
            client.close()


_SCADUTO = object()          # esito di un compito che non ha finito entro la scadenza
TEMPO_MINIMO_CHIAMATA = 0.1  # secondi: sotto, una chiamata HTTP non ha senso nemmeno sul loopback


class _Fallito:
    def __init__(self, errore: BaseException):
        self.errore = errore


def _entro(compiti: list, scadenza: float, nome: str = "verice-memoria") -> list:
    """Esegue ogni compito (callable senza argomenti) in un thread daemon e aspetta al più fino a
    `scadenza` (time.monotonic()). Esiti nello stesso ordine: il valore, `_Fallito` se il compito ha
    sollevato, `_SCADUTO` se non ha finito in tempo o se il thread non è partito.

    Thread daemon e non ThreadPoolExecutor: all'uscita dell'interprete `concurrent.futures`
    aspetta (join) i suoi thread senza tetto, quindi un Ollama lento avrebbe tenuto aperto il
    processo oltre il timeout dopo Ctrl+C o SIGTERM. Un thread daemon rimasto appeso non trattiene
    nessuno. Mai un'eccezione, nemmeno CancelledError."""
    esiti = [_SCADUTO] * len(compiti)

    def esegui(i, compito):
        try:
            esiti[i] = compito()
        except Exception as e:  # noqa: BLE001 — l'esito di un compito non deve fermare gli altri
            esiti[i] = _Fallito(e)

    thread = []
    for i, compito in enumerate(compiti):
        t = threading.Thread(target=esegui, args=(i, compito), name=f"{nome}-{i}", daemon=True)
        try:
            t.start()
        except RuntimeError:            # troppi thread: questo compito resta «scaduto»
            continue
        thread.append(t)
    for t in thread:
        t.join(max(0.0, scadenza - time.monotonic()))
    return list(esiti)                  # copia: un thread in ritardo non cambia più il risultato


def _rimasto(scadenza: float) -> float:
    return max(TEMPO_MINIMO_CHIAMATA, scadenza - time.monotonic())


def scarica_tutti(motori: list[Motore], modelli: list[tuple[str, str]] | None = None, timeout: float = 2.5,
                  scarica=None) -> list[dict]:
    """Scarica in parallelo, entro `timeout` secondi in tutto. `modelli` = [(url, nome)]; None =
    tutti quelli che ciascun Ollama dichiara caricati (e anche quella domanda sta nei `timeout`
    secondi). Per la chiusura di Verice: l'uscita resta immediata anche con Ollama spento o lento,
    perché ogni chiamata gira in un thread daemon e riceve solo il tempo che resta (vedi _entro).
    Mai un'eccezione."""
    scadenza = time.monotonic() + timeout          # prima di tutto, anche della domanda a /api/ps
    scarica = scarica or scarica_modello
    per_url = {m.url: m for m in motori if m.tipo == "ollama"}
    if modelli is None:
        # Anche /api/ps in un thread daemon sotto la stessa scadenza: un Ollama che non risponde
        # non allunga la chiusura oltre `timeout`.
        risposte = _entro([lambda m=m: modelli_in_memoria(m) for m in per_url.values()], scadenza, "verice-memoria-ps")
        modelli = [(m.url, v["nome"]) for m, r in zip(per_url.values(), risposte) if isinstance(r, dict)
                   for v in r.get("modelli") or []]
    lavori = [(per_url[u], n) for u, n in dict.fromkeys(modelli) if u in per_url]
    if not lavori:
        return []

    def compito(m, n):
        # Il tempo rimasto si calcola quando il thread parte, non quando si prepara il compito.
        return lambda: scarica(m, n, timeout=_rimasto(scadenza))

    esiti = []
    for (m, n), esito in zip(lavori, _entro([compito(m, n) for m, n in lavori], scadenza, "verice-scarica-memoria")):
        if esito is _SCADUTO:
            esito = {"ok": False, "modello": n, "motivo": "nessuna risposta entro il tempo"}
        elif isinstance(esito, _Fallito):
            esito = {"ok": False, "modello": n, "motivo": f"{type(esito.errore).__name__}: {esito.errore}"[:200]}
        esiti.append(esito)
    return esiti
