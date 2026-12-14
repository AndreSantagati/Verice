"""
Artefatti: file prodotti da un vestito (codice, rapporti, tabelle) che la pagina fa
scaricare. Li gestisce lo scheletro, così un vestito nuovo non deve toccare server.py né
index.html: gli basta mettere `artefatti` nell'evento di fine.

Su disco: <cartella dati>/artefatti/<id conversazione>/<id artefatto>/<nome>. Il messaggio
dell'archivio tiene solo i riferimenti (id, nome, dimensione, mime), non il contenuto.

Il contenuto arriva da un plugin, che a sua volta lo prende spesso da un modello: si
tratta come non fidato. Nomi ripuliti (niente percorsi, solo caratteri sicuri, niente
nomi riservati di Windows), estensioni e tipi MIME da un elenco fisso (mai text/html, che il
browser eseguirebbe), tetti a numero e dimensione, id esadecimali verificati prima di
toccare il disco, scrittura atomica.
"""
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from pathlib import Path

# Estensione -> tipo MIME servito. Il MIME dichiarato dal plugin si ignora: decide l'estensione.
ESTENSIONI = {".py": "text/x-python; charset=utf-8", ".md": "text/markdown; charset=utf-8",
              ".json": "application/json", ".csv": "text/csv; charset=utf-8", ".txt": "text/plain; charset=utf-8",
              ".patch": "text/x-diff; charset=utf-8"}     # proposta.patch del Programmatore (Analisi repo)
MAX_ARTEFATTI = 20                       # per messaggio
# 8 MiB: i risultati JSON di un output di nmap o di una cartella grande superavano i 2 MiB di prima.
MAX_BYTE_ARTEFATTO = 8 * 1024 * 1024
MAX_BYTE_MESSAGGIO = 16 * 1024 * 1024     # rapporto .md + risultati .json della stessa risposta
# Un JSON oltre questa soglia si riscrive compatto (senza rientri né spazi): con indent=2 un elenco
# di centinaia di porte o di problemi pesa il doppio. Sotto resta leggibile così com'è.
SOGLIA_JSON_COMPATTO = 1024 * 1024
MAX_NOME = 100
_ID = re.compile(r"[0-9a-f]{32}")
_NOME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RISERVATI_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class ErroreArtefatto(ValueError):
    """Un artefatto rifiutato: il messaggio dice perché, per l'avviso sotto la risposta."""


def id_valido(valore) -> bool:
    return isinstance(valore, str) and bool(_ID.fullmatch(valore))


def nome_sicuro(nome) -> str:
    """Il nome con cui salvare e scaricare il file, o ErroreArtefatto.

    Si tiene solo l'ultimo componente (niente «../», «C:\\», cartelle), i caratteri fuori da
    [A-Za-z0-9._-] diventano «_», punti e trattini iniziali si tolgono."""
    if not isinstance(nome, str) or not nome.strip():
        raise ErroreArtefatto("artefatto senza nome")
    base = nome.replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip("._-")
    radice, estensione = os.path.splitext(base)
    if not base or len(base) > MAX_NOME or not _NOME.fullmatch(base) or ".." in base or not radice:
        raise ErroreArtefatto(f"nome di file non valido: {nome[:60]!r}")
    if estensione.lower() not in ESTENSIONI:
        raise ErroreArtefatto(f"tipo di file non ammesso per {base}: solo {', '.join(sorted(ESTENSIONI))}")
    if radice.split(".")[0].upper() in _RISERVATI_WINDOWS:
        base = "_" + base
    return base


def json_compatto(dati: bytes) -> bytes:
    """Lo stesso JSON senza rientri (separators=(",", ":")); i byte di partenza se non è JSON valido."""
    try:
        return json.dumps(json.loads(dati), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except ValueError:
        return dati


class Artefatti:
    def __init__(self, cartella_dati: Path):
        self.cartella = Path(cartella_dati) / "artefatti"
        self.cartella.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _conversazione(self, cid: str) -> Path:
        if not id_valido(cid):
            raise KeyError(cid)
        return self.cartella / cid

    def salva(self, cid: str, elenco) -> tuple[list[dict], list[str]]:
        """(riferimenti salvati, avvisi). Un artefatto non valido si scarta con un avviso e
        gli altri si salvano: la risposta del vestito non si perde per un file."""
        cartella = self._conversazione(cid)
        if not isinstance(elenco, list):
            return [], ["Il vestito ha prodotto artefatti in un formato non valido: ignorati."]
        riferimenti, avvisi, totale = [], [], 0
        if len(elenco) > MAX_ARTEFATTI:
            avvisi.append(f"Il vestito ha prodotto {len(elenco)} file: si tengono i primi {MAX_ARTEFATTI}.")
        for voce in elenco[:MAX_ARTEFATTI]:
            try:
                if not isinstance(voce, dict) or not isinstance(voce.get("contenuto"), str):
                    raise ErroreArtefatto("artefatto senza contenuto testuale")
                nome = nome_sicuro(voce.get("nome"))
                dati = voce["contenuto"].encode("utf-8")
                if nome.lower().endswith(".json") and len(dati) > SOGLIA_JSON_COMPATTO:
                    dati = json_compatto(dati)
                if len(dati) > MAX_BYTE_ARTEFATTO:
                    raise ErroreArtefatto(f"{nome} supera {MAX_BYTE_ARTEFATTO // 2**20} MiB")
                if totale + len(dati) > MAX_BYTE_MESSAGGIO:
                    raise ErroreArtefatto(f"{nome}: superato il tetto di {MAX_BYTE_MESSAGGIO // 2**20} MiB per risposta")
            except ErroreArtefatto as e:
                avvisi.append(f"File non salvato: {e}.")
                continue
            aid = uuid.uuid4().hex
            destinazione = cartella / aid
            with self._lock:
                destinazione.mkdir(parents=True, exist_ok=False)
                fd, tmp = tempfile.mkstemp(dir=destinazione, suffix=".tmp")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(dati)
                    os.replace(tmp, destinazione / nome)
                except BaseException:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                    raise
            totale += len(dati)
            riferimenti.append({"id": aid, "nome": nome, "dimensione": len(dati),
                                "mime": ESTENSIONI[os.path.splitext(nome)[1].lower()]})
        return riferimenti, avvisi

    def trova(self, cid: str, aid: str) -> tuple[Path, str, str]:
        """(percorso, nome, mime) dell'artefatto, o KeyError. Gli id si verificano prima di
        costruire il percorso, e il percorso risolto deve restare dentro la cartella."""
        if not id_valido(aid):
            raise KeyError(aid)
        cartella = self._conversazione(cid) / aid
        try:
            # Verice scrive solo file veri: un collegamento simbolico qui non l'ha messo lui.
            file = [f for f in cartella.iterdir()
                    if f.is_file() and not f.is_symlink() and not f.name.endswith(".tmp")]
        except OSError:
            raise KeyError(aid)
        if len(file) != 1:
            raise KeyError(aid)
        percorso = file[0].resolve()
        if not percorso.is_relative_to(self.cartella.resolve()):
            raise KeyError(aid)
        nome = file[0].name
        mime = ESTENSIONI.get(os.path.splitext(nome)[1].lower())
        if mime is None:
            raise KeyError(aid)
        return percorso, nome, mime

    def elimina_conversazione(self, cid: str) -> None:
        cartella = self._conversazione(cid)
        with self._lock:
            shutil.rmtree(cartella, ignore_errors=True)
