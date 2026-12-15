"""Elenchi pubblici di modelli da Internet: SOLO se l'utente lo consente (opt-in) e lo chiede.

È l'unico modulo di Verice che apre connessioni fuori da 127.0.0.1, ed è separato da locale.py
e da motori.py apposta: inferenza, embedding e download dei modelli restano su loopback.

Garanzie (i test le coprono, tests/test_verice_routing_futuro.py):
- spento per impostazione predefinita: con «aggiornamenti_catalogo_attivi» falso nessuna funzione
  di questo modulo viene chiamata dal server, e senza una richiesta esplicita (un clic) neanche
  con il consenso acceso: niente controlli in background;
- solo GET verso un elenco chiuso di host (HOST_AMMESSI), solo https, porta 443, niente
  credenziali nell'URL; i rimandi (redirect) si seguono a mano e solo dentro lo stesso elenco;
- nessun dato dell'utente nella richiesta: né hardware, né modelli installati, né sistema
  operativo, né chat. User-Agent generico; per la ricerca parte solo il testo cercato;
- trust_env=False (niente proxy o certificati presi dall'ambiente), timeout di TIMEOUT secondi,
  risposta letta a pezzi e interrotta oltre MASSIMO_BYTE;
- un catalogo scaricato si valida per intero prima di toccare la cache: se non va, la cache
  di prima resta com'era.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from . import hardware
from .motori import nome_modello_valido

HOST_AMMESSI = frozenset({"raw.githubusercontent.com", "huggingface.co"})
REPO_PUBBLICO = "AndreSantagati/verice"              # la repo pubblica ufficiale di Verice su GitHub
URL_CATALOGO_PREDEFINITO = f"https://raw.githubusercontent.com/{REPO_PUBBLICO}/main/src/verice/catalogo_modelli.json"
VARIABILE_URL_CATALOGO = "VERICE_CATALOGO_URL"       # per i test e per chi tiene un fork: sempre nell'allowlist
URL_RICERCA_HF = "https://huggingface.co/api/models"
TIMEOUT = 8.0
MASSIMO_BYTE = 512 * 1024
MASSIMO_RIMANDI = 3
USER_AGENT = "Verice"
RISULTATI_RICERCA = 20
# Verificato l'11/12/2026: con expand=gguf la risposta porta il chat template di ogni modello (fino
# a 266 KB l'uno) e supera il tetto; siblings + downloads + pipeline_tag stanno sotto i 50 KB per
# 20 risultati. Taglia e quantizzazione si leggono quindi dal nome del repo e dei file.
PARAMETRI_RICERCA = {"filter": "gguf", "sort": "downloads", "direction": "-1", "limit": str(RISULTATI_RICERCA),
                     "expand[]": ["downloads", "siblings", "pipeline_tag"]}
RICERCA_AMMESSA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,79}$")
# Le quantizzazioni che Ollama scarica da hf.co, nell'ordine in cui si propongono: Q4_K_M è il
# compromesso abituale; i file divisi in parti (-00001-of-00002) si saltano.
QUANT_PREFERITE = ("Q4_K_M", "Q4_K_S", "IQ4_XS", "Q4_0", "Q5_K_M", "Q5_K_S", "Q6_K", "Q8_0", "Q3_K_M", "IQ3_M",
                   "Q3_K_S", "Q2_K")
# Byte per parametro dei formati GGUF (bit medi / 8, arrotondati per eccesso): stime, non misure.
BYTE_PER_PARAMETRO = {"Q2": 0.35, "Q3": 0.45, "IQ3": 0.42, "IQ4": 0.55, "Q4": 0.61, "Q5": 0.71, "Q6": 0.83,
                      "Q8": 1.07, "F16": 2.0, "BF16": 2.0}
PIPELINE_NON_CHAT = {"feature-extraction", "sentence-similarity", "automatic-speech-recognition", "text-to-image",
                     "text-to-speech", "image-to-image", "text-ranking", "text-to-video", "image-classification"}


class ErroreRemoto(Exception):
    """Elenco non raggiunto o non valido: il messaggio è per l'utente."""


class NonAmmesso(ErroreRemoto):
    """URL fuori dall'allowlist (anche dopo un rimando)."""


def url_ammesso(url: str) -> bool:
    try:
        p = urlsplit(url)
        porta = p.port
    except ValueError:
        return False
    return (p.scheme == "https" and (p.hostname or "") in HOST_AMMESSI and porta in (None, 443)
            and p.username is None and p.password is None and "\\" not in url)


class Remoto:
    """Il solo client verso Internet. `transport` lo sostituiscono i test (httpx.MockTransport)."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self.richieste: list[str] = []          # URL chiesti: per la diagnostica e i test

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, trust_env=False, follow_redirects=False, timeout=TIMEOUT,
                            headers={"User-Agent": USER_AGENT, "Accept": "application/json"})

    def scarica_json(self, url: str, params: dict | None = None):
        if not url_ammesso(url):
            raise NonAmmesso(f"indirizzo non ammesso: {urlsplit(url).hostname or url!r}")
        with self._client() as client:
            for _ in range(MASSIMO_RIMANDI + 1):
                self.richieste.append(url)
                try:
                    with client.stream("GET", url, params=params) as r:
                        if r.status_code in (301, 302, 303, 307, 308):
                            destinazione = urljoin(str(r.url), r.headers.get("location", ""))
                            if not url_ammesso(destinazione):
                                raise NonAmmesso(f"rimando verso un indirizzo non ammesso: "
                                                 f"{urlsplit(destinazione).hostname or destinazione!r}")
                            url, params = destinazione, None
                            continue
                        if r.status_code != 200:
                            raise ErroreRemoto(f"il server ha risposto {r.status_code}")
                        dichiarati = r.headers.get("content-length")
                        if dichiarati and dichiarati.isdigit() and int(dichiarati) > MASSIMO_BYTE:
                            raise ErroreRemoto(f"risposta troppo grande (oltre {MASSIMO_BYTE // 1024} KB)")
                        corpo = bytearray()
                        for pezzo in r.iter_bytes():
                            corpo += pezzo
                            if len(corpo) > MASSIMO_BYTE:
                                raise ErroreRemoto(f"risposta troppo grande (oltre {MASSIMO_BYTE // 1024} KB)")
                except httpx.HTTPError as e:
                    raise ErroreRemoto(f"connessione non riuscita ({type(e).__name__})") from e
                try:
                    return json.loads(bytes(corpo).decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as e:
                    raise ErroreRemoto("la risposta non è JSON valido") from e
        raise ErroreRemoto("troppi rimandi")


# ---------- aggiornamento del catalogo ----------

def url_catalogo() -> str:
    return os.environ.get(VARIABILE_URL_CATALOGO) or URL_CATALOGO_PREDEFINITO


def _scrivi_atomico(percorso: Path, dati: dict) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=percorso.parent, prefix=".catalogo-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(dati, f, ensure_ascii=False, indent=1)
        os.replace(tmp, percorso)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def aggiorna_catalogo(cartella: Path, remoto: Remoto, url: str | None = None) -> dict:
    """Scarica il catalogo pubblico, lo valida per intero e solo allora lo salva in
    <cartella>/catalogo_cache.json. Un catalogo non valido non tocca la cache di prima.

    Se quello pubblico è più vecchio di quello incluso in questa copia di Verice (una copia più
    avanti del ramo pubblico) non si salva: premere «Controlla» non deve far perdere modelli. Vale
    solo per l'indirizzo predefinito: chi ne imposta uno suo vuole proprio quel catalogo."""
    url = url or url_catalogo()
    dati = remoto.scarica_json(url)
    try:
        hardware.valida_catalogo_esteso(dati)
    except hardware.ErroreCatalogo as e:
        raise ErroreRemoto(f"catalogo scaricato non valido, ignorato: {e}") from e
    quando = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if url == URL_CATALOGO_PREDEFINITO and str(dati.get("aggiornato_il") or "")[:10] < \
            str(hardware.CATALOGO.get("aggiornato_il") or "")[:10]:
        return {"scaricato": quando, "url": url, "modelli": len(dati["modelli"])}
    _scrivi_atomico(Path(cartella) / hardware.NOME_CATALOGO_CACHE, {"scaricato": quando, "url": url, "catalogo": dati})
    return {"scaricato": quando, "url": url, "modelli": len(dati["modelli"])}


# ---------- ricerca di GGUF su Hugging Face, con la stima locale di dove girerebbero ----------

def ricerca_valida(testo) -> str | None:
    if not isinstance(testo, str):
        return None
    testo = testo.strip(" ")                 # solo spazi: a capo, tab e controlli si rifiutano
    return testo if RICERCA_AMMESSA.fullmatch(testo) and ".." not in testo else None


def _quant(nome_file: str) -> str | None:
    """«Qwen4-14B-UD-Q4_K_XL.gguf» → «UD-Q4_K_XL»; i file in più parti, mmproj e simili: None."""
    base = nome_file.rsplit("/", 1)[-1]
    if not base.lower().endswith(".gguf") or re.search(r"-\d{5}-of-\d{5}\.gguf$", base, re.I) \
            or re.search(r"(?:^|[-_.])(?:mmproj|imatrix|mtp)(?:[-_.]|$)", base, re.I):
        return None
    m = re.search(r"(?:^|[-_.])((?:UD-)?I?Q\d(?:_[A-Z0-9]+)*|BF16|F16)\.gguf$", base, re.I)
    return m.group(1).upper() if m else None


def _scegli_quant(quant: set[str]) -> str | None:
    for q in QUANT_PREFERITE:
        for variante in (q, "UD-" + q):
            if variante in quant:
                return variante
    return sorted(quant)[0] if quant else None


def _byte_per_parametro(quant: str) -> float:
    q = quant.upper().removeprefix("UD-")
    for chiave in ("BF16", "F16", "IQ3", "IQ4"):
        if q.startswith(chiave):
            return BYTE_PER_PARAMETRO[chiave]
    return BYTE_PER_PARAMETRO.get(q[:2], BYTE_PER_PARAMETRO["Q8"])


def stima_voce(voce: dict, hw: dict, kv_type: str = "f16") -> dict | None:
    """Una voce della risposta di Hugging Face → {repo, tag, quant, taglia_b, byte_stimati, dove, …}.
    Tutto calcolato qui, sul PC: all'esterno non parte nulla. None se non è un modello da chat."""
    repo = voce.get("id") if isinstance(voce, dict) else None
    if not isinstance(repo, str) or repo.count("/") != 1 or len(repo) > 160:
        return None
    pipeline = voce.get("pipeline_tag")
    if (isinstance(pipeline, str) and pipeline in PIPELINE_NON_CHAT) or hardware.escluso_dal_routing(repo):
        return None
    siblings = voce.get("siblings")
    if not isinstance(siblings, list):
        return None
    file = [s.get("rfilename") for s in siblings if isinstance(s, dict)]
    quant = _scegli_quant({q for f in file if isinstance(f, str) for q in [_quant(f)] if q})
    if not quant:
        return None
    tag = f"hf.co/{repo}:{quant}"
    if not nome_modello_valido(tag):
        return None
    analisi = hardware.analizza_tag(tag)
    taglia = analisi["taglia"]
    byte = int(taglia * 1e9 * _byte_per_parametro(quant)) if taglia else None
    mem, provenienza = hardware.memoria_modello(tag, byte, None, hardware.CONTESTO_COMPITO["chat"], kv_type)
    dove = hardware.adattamento(mem, hw)["dove"]
    download = voce.get("downloads")
    return {"repo": repo, "tag": tag, "quant": quant, "taglia_b": None if taglia is None else round(taglia, 2),
            "byte_stimati": byte, "memoria_gib": None if mem is None else round(mem, 1),
            "memoria_provenienza": provenienza, "dove": dove, "codice": analisi["codice"],
            "download": download if isinstance(download, int) and not isinstance(download, bool) else None,
            "pagina": f"https://huggingface.co/{repo}"}


_ORDINE_DOVE_RICERCA = {"gpu": 0, "mista": 1, "cpu": 2, "sconosciuto": 3, "non_entra": 4}


def cerca_gguf(testo: str, hw: dict, remoto: Remoto, kv_type: str = "f16") -> list[dict]:
    """Cerca su Hugging Face i repo GGUF per `testo` (sola lettura) e stima in locale dove gira
    ciascuno: gpu / mista / cpu. Prima quelli che girano meglio, poi i più scaricati."""
    q = ricerca_valida(testo)
    if q is None:
        raise ErroreRemoto("ricerca non valida: 1-80 caratteri fra lettere, cifre, spazio e . _ / -")
    dati = remoto.scarica_json(URL_RICERCA_HF, params={"search": q, **PARAMETRI_RICERCA})
    if not isinstance(dati, list):
        raise ErroreRemoto("risposta di Hugging Face inattesa")
    voci = [v for v in (stima_voce(x, hw, kv_type) for x in dati[:RISULTATI_RICERCA * 2]) if v]
    voci.sort(key=lambda v: (_ORDINE_DOVE_RICERCA.get(v["dove"], 9), -(v["download"] or 0)))
    return voci[:RISULTATI_RICERCA]
