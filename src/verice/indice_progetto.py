"""
Grafo Documentale deterministico e cache pigra su ``mtime`` per i Progetti di Verice.

- Zero nuove dipendenze Python, zero chiamate al modello linguistico.
- Sola lettura rigorosa sull'eventuale cartella locale dell'utente: nessuna scrittura né file temporaneo
  dentro la cartella collegata; tutta la cache vive sotto ``<cartella_dati>/progetti/<pid>/indice/``.
- Doppia corsia a runtime:
  1. Se l'intero corpus del progetto entra nel budget caratteri -> testo integrale (zero perdita).
  2. Se supera il budget -> indice compatto dei file/sezioni + selezione BM25 con boost su codici e nomi
     + espansione a 1 salto sul Grafo Documentale (``rimanda`` e contenitore), entro il budget.
"""
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections import Counter
from pathlib import Path

from . import allegati

VERSIONE_INDICE = 1
MAX_FILE_CARTELLA = 200
MAX_VOCI_SCANSIONE = 8000
MAX_CARATTERI_FILE_PROGETTO = 3_000_000
MAX_BYTE_FILE_PROGETTO = 100 * 1024 * 1024
MAX_BYTE_TESTO_CARTELLA = 50 * 1024 * 1024

SOGLIA_CARATTERI_NODO = 2400
TARGET_CARATTERI_NODO = 1800
SOVRAPPOSIZIONE_NODO = 200
MAX_TOC_CARATTERI = 3500
MIN_PASSAGGIO_TAGLIO = 240

CARTELLE_SALTATE = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__",
    "dist", "build", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".next", ".nuxt", "target", ".idea", ".vscode",
})

_CARTELLE_UTENTE_VIETATE = frozenset({
    "downloads", "desktop", "documents", "documenti", "scaricati", "scrivania",
    "pictures", "immagini", "videos", "video", "music", "musica",
    "onedrive", "appdata", "library", ".ssh", ".gnupg", ".aws",
})

_DELIMITATORE_FILE = re.compile(r"(?m)^([ \t]*)(--- (?:File (?:di progetto|allegato)|Fine file):)")
_RE_PAGINA = re.compile(r"^\[Pagina\s+(\d+)\]$")
_RE_MD_TITOLO = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_RE_CLAUSOLA = re.compile(
    r"^(art\.?|articolo|sez\.?|sezione|cap\.?|capitolo|par\.?|paragrafo|"
    r"allegato|appendice|annex|appendix|tabella|table|figura|figure)\s+"
    r"([A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*)(?:\s*[:.\-–—]\s*(.*)|\s+(.*))?$",
    re.IGNORECASE,
)
_RE_NUMERATO = re.compile(r"^(\d+(?:\.\d+){0,4})\.?\s+([A-ZÀ-ÖØ-Þ][^\n]{1,90})$")
_RE_CODICE_TITOLO = re.compile(
    r"^((?:REQ|ID|SPEC|SRS|FR|NFR|UC|TC)[-_][A-Za-z0-9._-]+)(?:\s*[:.\-–—]\s*(.*))?$"
)
_RE_RIMANDO = re.compile(
    r"(?:vedi|vedere|cfr\.?|confronta|ai\s+sensi(?:\s+(?:dell['’]|del|della|degli|delle|di))?|"
    r"di\s+cui(?:\s+(?:all['’]|al|alla|agli|alle|a))?|secondo|"
    r"come\s+(?:indicato|descritto|previsto|definito|riportato)\s+(?:in|nel|nella|all['’]|al)|"
    r"in|nel|nella|see|refer\s+to|per)\s+"
    r"(?:l['’]|il|la|lo|gli|le|the\s+)?"
    r"(art\.?|articolo|sez\.?|sezione|cap\.?|capitolo|par\.?|paragrafo|"
    r"allegato|appendice|annex|appendix|tabella|table|figura|figure)\s+"
    r"([A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*)",
    re.IGNORECASE,
)
_RE_CODICE_MENZIONATO = re.compile(r"\b((?:REQ|ID|SPEC|SRS|FR|NFR|UC|TC)[-_][A-Za-z0-9._-]+)\b")
_RE_TOKEN = re.compile(r"[a-z0-9àèéìòù]+(?:[-_.][a-z0-9àèéìòù]+)*")

_STOPWORD = frozenset({
    "il", "lo", "la", "i", "gli", "le", "di", "a", "da", "in", "con", "su", "per", "tra", "fra",
    "e", "o", "ma", "che", "chi", "cui", "un", "uno", "una", "del", "della", "dei", "delle",
    "al", "alla", "ai", "alle", "nel", "nella", "sul", "sulla", "è", "sono", "si", "non", "più",
    "come", "cosa", "quale", "quali", "dove", "quando", "questo", "questa", "questi", "queste",
    "the", "is", "are", "of", "to", "and", "or", "for", "on", "with", "this", "that", "what", "how",
})

_MAPPA_TIPO = {
    "art": "art", "articolo": "art",
    "sez": "sez", "sezione": "sez",
    "cap": "cap", "capitolo": "cap",
    "par": "par", "paragrafo": "par",
    "allegato": "allegato", "appendice": "allegato", "annex": "allegato", "appendix": "allegato",
    "tabella": "tabella", "table": "tabella",
    "figura": "figura", "figure": "figura",
}


class ErroreCartella(ValueError):
    """Percorso locale non valido, bloccato per sicurezza o illeggibile."""

    def __init__(self, messaggio: str, stato_http: int = 400):
        super().__init__(messaggio)
        self.stato_http = stato_http


# ---------- Sicurezza filesystem (sola lettura rigorosa) ----------

def _percorso_di_rete(raw: str) -> bool:
    s = (raw or "").strip()
    if not s:
        return False
    # UNC (\\server\share, //server/share) o namespace dispositivi Windows (\\.\, \\?\)
    return s.startswith("\\\\") or s.startswith("//")


def _link_verso_rete(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if not stat.S_ISLNK(st.st_mode):
        return False
    try:
        dest = os.readlink(p)
    except OSError:
        return True
    return _percorso_di_rete(dest)


def _e_cartella_proibita(radice: Path) -> bool:
    if radice.parent == radice:
        return True
    try:
        home = Path.home().resolve()
    except OSError:
        home = None
    if home is not None:
        if radice == home:
            return True
        if radice.parent == home and radice.name.casefold() in _CARTELLE_UTENTE_VIETATE:
            return True
    radici_temp = set()
    for candidato in (tempfile.gettempdir(), "/tmp", "/var/tmp"):
        try:
            radici_temp.add(Path(candidato).resolve())
        except OSError:
            pass
    if radice in radici_temp:
        return True
    if os.name == "nt":
        s = str(radice).casefold().rstrip("\\")
        win = os.environ.get("SystemRoot", r"C:\Windows").casefold().rstrip("\\")
        if s == win or s.startswith(win + "\\"):
            return True
        for var, default in (
            ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            ("ProgramData", r"C:\ProgramData"),
        ):
            base = os.environ.get(var, default).casefold().rstrip("\\")
            if s == base:
                return True
    else:
        posix = radice.as_posix()
        if posix in {"/etc", "/usr", "/bin", "/sbin", "/var", "/proc", "/sys", "/dev",
                     "/root", "/boot", "/lib", "/lib64", "/System", "/Library"}:
            return True
        if any(posix.startswith(pref + "/") for pref in ("/etc", "/proc", "/sys", "/dev")):
            return True
    return False


def valida_cartella_locale(percorso: str) -> Path:
    """Valida il percorso della cartella locale prima di qualsiasi accesso a file o rete."""
    if not isinstance(percorso, str) or "\x00" in percorso:
        raise ErroreCartella("Percorso della cartella non valido.")
    grezzo = percorso.strip()
    if not grezzo:
        raise ErroreCartella("Indica il percorso di una cartella esistente.")
    if _percorso_di_rete(grezzo):
        raise ErroreCartella("I percorsi di rete (UNC) non sono ammessi: scegli una cartella su questo PC.")
    espanso = os.path.expanduser(grezzo)
    if _percorso_di_rete(espanso):
        raise ErroreCartella("I percorsi di rete (UNC) non sono ammessi: scegli una cartella su questo PC.")
    p = Path(espanso)
    if _link_verso_rete(p):
        raise ErroreCartella("Il collegamento simbolico punta a un percorso di rete non ammesso.")
    try:
        st_link = os.lstat(p)
        if stat.S_ISLNK(st_link.st_mode):
            raise ErroreCartella("La cartella collegata non può essere un collegamento simbolico.")
        radice = p.resolve()
        if _percorso_di_rete(str(radice)):
            raise ErroreCartella("I percorsi di rete (UNC) non sono ammessi.")
        st = os.stat(radice)
    except ErroreCartella:
        raise
    except OSError:
        raise ErroreCartella(f"Cartella non trovata o non accessibile: {grezzo}.") from None
    if not stat.S_ISDIR(st.st_mode):
        raise ErroreCartella(f"Il percorso indicato non è una cartella: {grezzo}.")
    if _e_cartella_proibita(radice):
        raise ErroreCartella(
            "Per sicurezza non puoi collegare l'intero disco, la cartella utente principale, "
            "Desktop/Download/Documenti o cartelle di sistema. Scegli una cartella di progetto dedicata."
        )
    return radice


def scansiona_cartella_locale(radice: Path) -> dict:
    """Scansiona in sola lettura i file supportati dentro ``radice`` senza seguire symlink né FIFO."""
    candidati: list[dict] = []
    saltati = 0
    troncata = False
    voci_visitate = 0
    for base, sottocartelle, nomi_file in os.walk(radice, followlinks=False):
        filtrate = []
        for nome_dir in sottocartelle:
            if nome_dir.startswith(".") or nome_dir.casefold() in CARTELLE_SALTATE:
                continue
            p_dir = Path(base) / nome_dir
            if os.path.islink(p_dir):
                saltati += 1
                continue
            filtrate.append(nome_dir)
        sottocartelle[:] = sorted(filtrate, key=str.casefold)
        for nome_file in sorted(nomi_file, key=str.casefold):
            voci_visitate += 1
            if voci_visitate > MAX_VOCI_SCANSIONE:
                troncata = True
                break
            p = Path(base) / nome_file
            try:
                st = os.lstat(p)
            except OSError:
                saltati += 1
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                saltati += 1
                continue
            if p.suffix.lower() not in allegati.ESTENSIONI_AMMESSE:
                saltati += 1
                continue
            try:
                risolto = p.resolve()
            except OSError:
                saltati += 1
                continue
            if not risolto.is_relative_to(radice):
                saltati += 1
                continue
            if len(candidati) >= MAX_FILE_CARTELLA:
                troncata = True
                break
            rel = p.relative_to(radice).as_posix()
            candidati.append({
                "rel": rel,
                "percorso": p,
                "mtime_ns": int(st.st_mtime_ns),
                "size": int(st.st_size),
            })
        if troncata:
            break
    candidati.sort(key=lambda c: c["rel"].casefold())
    avvisi = []
    if troncata:
        avvisi.append(
            f"La cartella collegata contiene più di {MAX_FILE_CARTELLA} file supportati: "
            f"vengono usati solo i primi {MAX_FILE_CARTELLA}."
        )
    return {"file": candidati, "saltati": saltati, "troncata": troncata, "avvisi": avvisi}


def _leggi_file_sicuro(percorso: Path, radice: Path, max_byte: int) -> bytes:
    if _link_verso_rete(percorso) or os.path.islink(percorso):
        raise ErroreCartella(f"Collegamento simbolico saltato: {percorso.name}.")
    try:
        risolto = percorso.resolve()
    except OSError:
        raise ErroreCartella(f"Impossibile leggere «{percorso.name}».") from None
    if not risolto.is_relative_to(radice):
        raise ErroreCartella(f"Percorso fuori dalla cartella del progetto: {percorso.name}.")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(percorso, flags)
    except OSError as e:
        raise ErroreCartella(f"Impossibile aprire «{percorso.name}»: {e.strerror or type(e).__name__}.") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ErroreCartella(f"File speciale non ammesso: {percorso.name}.")
        if st.st_size > max_byte:
            raise ErroreCartella(
                f"«{percorso.name}» supera il limite di {max_byte // (1024 * 1024)} MB."
            )
        pezzi = []
        totale = 0
        while True:
            blocco = os.read(fd, 65536)
            if not blocco:
                break
            totale += len(blocco)
            if totale > max_byte:
                raise ErroreCartella(
                    f"«{percorso.name}» supera il limite di {max_byte // (1024 * 1024)} MB."
                )
            pezzi.append(blocco)
        return b"".join(pezzi)
    finally:
        os.close(fd)


# ---------- Spezzamento strutturale e Grafo Documentale ----------

def _normalizza_chiave_clausola(tipo: str, numero: str) -> list[str]:
    norm = _MAPPA_TIPO.get(tipo.rstrip(".").lower())
    if not norm:
        return []
    n = numero.strip().rstrip(".").lower()
    chiavi = [f"{norm}:{n}"]
    if norm in ("sez", "cap", "par"):
        chiavi.append(f"num:{n}")
    return chiavi


def _chiavi_da_titolo(titolo: str) -> list[str]:
    chiavi: list[str] = []
    t = titolo.strip()
    m = _RE_CLAUSOLA.match(t)
    if m:
        chiavi.extend(_normalizza_chiave_clausola(m.group(1), m.group(2)))
    m_num = _RE_NUMERATO.match(t)
    if m_num:
        n = m_num.group(1).lower()
        chiavi.extend([f"num:{n}", f"sez:{n}"])
    for m_cod in _RE_CODICE_MENZIONATO.finditer(t):
        chiavi.append(f"code:{m_cod.group(1).lower()}")
    return list(dict.fromkeys(chiavi))


def _riconosce_titolo(riga: str) -> tuple[int, str] | None:
    s = riga.strip()
    if not s or len(s) > 120:
        return None
    if m := _RE_MD_TITOLO.match(s):
        return len(m.group(1)), m.group(2).strip()
    if m := _RE_CODICE_TITOLO.match(s):
        codice, resto = m.group(1), (m.group(2) or "").strip()
        titolo = f"{codice}: {resto}" if resto else codice
        return 3, titolo
    if m := _RE_CLAUSOLA.match(s):
        coda = (m.group(3) or m.group(4) or "").strip()
        # Evita falsi positivi su frasi discorsive lunghe senza separatore dopo l'identificatore
        if m.group(4) and (len(coda.split()) > 8 or coda.endswith((".", ";"))):
            return None
        tipo = m.group(1).lower()
        livello = 1 if tipo.startswith(("cap", "allegat", "appendic", "annex", "append")) else 2
        return livello, s
    if m := _RE_NUMERATO.match(s):
        num = m.group(1)
        if num.count(".") == 0 and len(num) >= 4:
            return None  # es. anno "2026 ..."
        livello = min(4, num.count(".") + 1)
        return livello, s
    return None


def _etichetta_pagine(pagine_viste: list[int]) -> str:
    if not pagine_viste:
        return ""
    p0, p1 = min(pagine_viste), max(pagine_viste)
    return f"pag. {p0}" if p0 == p1 else f"pag. {p0}-{p1}"


def _dividi_testo_lungo(testo: str) -> list[str]:
    if len(testo) <= SOGLIA_CARATTERI_NODO:
        return [testo]
    pezzi: list[str] = []
    pos = 0
    n = len(testo)
    while pos < n:
        fine = min(n, pos + TARGET_CARATTERI_NODO)
        if fine < n:
            taglio = testo.rfind("\n\n", pos + TARGET_CARATTERI_NODO // 2, fine)
            if taglio < 0:
                taglio = testo.rfind("\n", pos + TARGET_CARATTERI_NODO // 2, fine)
            if taglio < 0:
                taglio = testo.rfind(" ", pos + TARGET_CARATTERI_NODO // 2, fine)
            if taglio > pos:
                fine = taglio
        pezzo = testo[pos:fine].strip()
        if pezzo:
            pezzi.append(pezzo)
        if fine >= n:
            break
        nuovo_pos = max(pos + 1, fine - SOVRAPPOSIZIONE_NODO)
        pos = nuovo_pos
    return pezzi


def spezza_documento(doc_id: str, nome_file: str, testo: str) -> dict:
    """Costruisce i nodi strutturali e l'indice dei titoli di un documento."""
    testo_norm = testo.replace("\r\n", "\n").replace("\r", "\n")
    sezioni: list[dict] = []
    righe_correnti: list[str] = []
    pagine_correnti: list[int] = []
    titolo_corrente = nome_file
    livello_corrente = 1
    pagina_attiva: int | None = None
    pagine_totali: set[int] = set()

    def _chiudi_sezione():
        corpo = "\n".join(righe_correnti).strip()
        if not corpo and not sezioni and titolo_corrente == nome_file:
            return
        if corpo or titolo_corrente != nome_file:
            sezioni.append({
                "titolo": titolo_corrente,
                "livello": livello_corrente,
                "testo": corpo,
                "pagine": _etichetta_pagine(pagine_correnti),
            })

    for riga in testo_norm.split("\n"):
        if m_pag := _RE_PAGINA.match(riga.strip()):
            pagina_attiva = int(m_pag.group(1))
            pagine_totali.add(pagina_attiva)
            pagine_correnti.append(pagina_attiva)
            righe_correnti.append(riga)
            continue
        if riconosciuto := _riconosce_titolo(riga):
            riga_pag = None
            while righe_correnti and not righe_correnti[-1].strip():
                righe_correnti.pop()
            if righe_correnti and _RE_PAGINA.match(righe_correnti[-1].strip()):
                riga_pag = righe_correnti.pop()
                if pagine_correnti and pagine_correnti[-1] == pagina_attiva:
                    pagine_correnti.pop()
            if righe_correnti or titolo_corrente != nome_file:
                _chiudi_sezione()
            livello_corrente, titolo_corrente = riconosciuto
            righe_correnti = [riga_pag, riga] if riga_pag else [riga]
            pagine_correnti = [pagina_attiva] if pagina_attiva is not None else []
            continue
        if pagina_attiva is not None and not pagine_correnti:
            pagine_correnti.append(pagina_attiva)
        righe_correnti.append(riga)
    _chiudi_sezione()

    if not sezioni and testo_norm.strip():
        sezioni.append({
            "titolo": nome_file,
            "livello": 1,
            "testo": testo_norm.strip(),
            "pagine": _etichetta_pagine(sorted(pagine_totali)),
        })

    nodi: list[dict] = []
    titoli_toc: list[dict] = []
    pila: list[tuple[int, str]] = []  # (livello, node_id)
    contatore = 0

    for sez in sezioni:
        livello = sez["livello"]
        while pila and pila[-1][0] >= livello:
            pila.pop()
        padre_sezione = pila[-1][1] if pila else None
        parti = _dividi_testo_lungo(sez["testo"] or sez["titolo"])
        chiavi = _chiavi_da_titolo(sez["titolo"])
        id_primario = None
        for idx_p, parte in enumerate(parti, 1):
            contatore += 1
            nid = f"{doc_id}#n{contatore}"
            if idx_p == 1:
                id_primario = nid
                pila.append((livello, id_primario))
                if sez["titolo"] != nome_file or len(sezioni) > 1:
                    titoli_toc.append({
                        "titolo": sez["titolo"],
                        "livello": livello,
                        "pagine": sez["pagine"],
                    })
            nodi.append({
                "id": nid,
                "file": nome_file,
                "sezione": sez["titolo"] if idx_p == 1 else f"{sez['titolo']} (parte {idx_p})",
                "livello": livello,
                "pagine": sez["pagine"],
                "padre": padre_sezione if idx_p == 1 else id_primario,
                "chiavi_rif": chiavi if idx_p == 1 else [],
                "testo": parte,
            })

    return {
        "doc_id": doc_id,
        "nome": nome_file,
        "caratteri": len(testo_norm),
        "pagine": len(pagine_totali),
        "titoli": titoli_toc[:40],
        "nodi": nodi,
        "testo_intero": testo_norm,
    }


def _chiavi_rimando_nel_testo(testo: str) -> list[str]:
    chiavi: list[str] = []
    for m in _RE_RIMANDO.finditer(testo):
        chiavi.extend(_normalizza_chiave_clausola(m.group(1), m.group(2)))
    for m in _RE_CODICE_MENZIONATO.finditer(testo):
        chiavi.append(f"code:{m.group(1).lower()}")
    return list(dict.fromkeys(chiavi))


def costruisci_grafo(nodi: list[dict]) -> dict:
    """Costruisce gli archi ``contiene`` e ``rimanda`` sui nodi estratti."""
    per_chiave: dict[str, list[dict]] = {}
    for n in nodi:
        for k in n.get("chiavi_rif") or ():
            per_chiave.setdefault(k, []).append(n)

    contiene: list[tuple[str, str]] = []
    rimanda: list[tuple[str, str]] = []
    rimanda_da: dict[str, list[str]] = {}

    for n in nodi:
        nid = n["id"]
        if n.get("padre"):
            contiene.append((n["padre"], nid))
        proprie = set(n.get("chiavi_rif") or ())
        dest_viste: list[str] = []
        for k in _chiavi_rimando_nel_testo(n.get("testo") or ""):
            if k in proprie:
                continue
            candidati = per_chiave.get(k) or ()
            stesso_file = [c for c in candidati if c["file"] == n["file"] and c["id"] != nid]
            scelti = stesso_file if stesso_file else [c for c in candidati if c["id"] != nid]
            for c in scelti:
                if c["id"] not in dest_viste:
                    dest_viste.append(c["id"])
                if len(dest_viste) >= 8:
                    break
            if len(dest_viste) >= 8:
                break
        if dest_viste:
            rimanda_da[nid] = dest_viste
            for d in dest_viste:
                rimanda.append((nid, d))

    return {"contiene": contiene, "rimanda": rimanda, "rimanda_da": rimanda_da}


# ---------- Cache pigra su mtime_ns + size ----------

def _scrivi_atomico(percorso: Path, testo: str) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=percorso.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(testo)
        os.replace(tmp, percorso)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _id_doc(sorgente: str, chiave: str) -> str:
    return hashlib.sha256(f"{sorgente}:{chiave}".encode("utf-8")).hexdigest()[:12]


def aggiorna_indice(progetto: dict, cartella_progetto: Path) -> dict:
    """Aggiorna in modo pigro (``mtime_ns`` + ``size``) l'indice del progetto e costruisce il grafo."""
    cartella_indice = cartella_progetto / "indice"
    manifest_path = cartella_indice / "manifest.json"
    manifest_vecchio: dict[str, dict] = {}
    if manifest_path.is_file():
        try:
            dati_m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if dati_m.get("versione") == VERSIONE_INDICE and isinstance(dati_m.get("voci"), dict):
                manifest_vecchio = dati_m["voci"]
        except (OSError, ValueError):
            manifest_vecchio = {}

    manifest_nuovo: dict[str, dict] = {}
    documenti: list[dict] = []
    avvisi: list[str] = []
    da_cache = 0
    aggiornati = 0

    def _carica_o_ricostruisci(chiave: str, mtime_ns: int, size: int, doc_id: str,
                              nome: str, estrai_fn) -> dict | None:
        nonlocal da_cache, aggiornati
        file_doc = cartella_indice / f"doc_{doc_id}.json"
        prec = manifest_vecchio.get(chiave)
        if (
            prec is not None
            and prec.get("mtime_ns") == mtime_ns
            and prec.get("size") == size
            and prec.get("doc_id") == doc_id
            and file_doc.is_file()
        ):
            try:
                doc = json.loads(file_doc.read_text(encoding="utf-8"))
                manifest_nuovo[chiave] = prec
                da_cache += 1
                return doc
            except (OSError, ValueError):
                pass
        testo = estrai_fn()
        if testo is None:
            return None
        doc = spezza_documento(doc_id, nome, testo)
        _scrivi_atomico(file_doc, json.dumps(doc, ensure_ascii=False))
        manifest_nuovo[chiave] = {
            "doc_id": doc_id, "nome": nome, "mtime_ns": mtime_ns, "size": size,
        }
        aggiornati += 1
        return doc

    # 1. File caricati manualmente nel progetto
    for voce in progetto.get("file") or []:
        fid = voce.get("id")
        if not fid:
            continue
        txt_path = cartella_progetto / "file" / f"{fid}.txt"
        try:
            st = txt_path.stat()
        except OSError:
            continue
        chiave = f"caricato:{fid}"
        doc_id = _id_doc("caricato", fid)
        doc = _carica_o_ricostruisci(
            chiave, int(st.st_mtime_ns), int(st.st_size), doc_id, voce["nome"],
            lambda p=txt_path: p.read_text(encoding="utf-8"),
        )
        if doc is not None:
            documenti.append(doc)

    # 2. Eventuale cartella locale collegata in sola lettura
    cartella_locale = progetto.get("cartella_locale")
    if cartella_locale:
        try:
            radice = valida_cartella_locale(cartella_locale)
            scan = scansiona_cartella_locale(radice)
            avvisi.extend(scan["avvisi"])
            totale_testo = 0
            for voce in scan["file"]:
                rel = voce["rel"]
                chiave = f"locale:{rel}"
                doc_id = _id_doc("locale", rel)

                def _estrai(v=voce, r=radice):
                    dati = _leggi_file_sicuro(v["percorso"], r, MAX_BYTE_FILE_PROGETTO)
                    estr = allegati.estrai_allegato(
                        v["percorso"].name,
                        dati,
                        max_caratteri=MAX_CARATTERI_FILE_PROGETTO,
                        max_byte_testo=MAX_BYTE_TESTO_CARTELLA,
                        max_byte_documento=MAX_BYTE_FILE_PROGETTO,
                        numera_pagine=True,
                    )
                    return estr["testo"]

                try:
                    doc = _carica_o_ricostruisci(
                        chiave, voce["mtime_ns"], voce["size"], doc_id, rel, _estrai,
                    )
                except (ErroreCartella, allegati.ErroreAllegato, OSError) as e:
                    avvisi.append(f"File locale saltato («{rel}»): {e}")
                    continue
                if doc is not None:
                    totale_testo += int(doc.get("caratteri", 0))
                    if totale_testo > MAX_BYTE_TESTO_CARTELLA:
                        avvisi.append(
                            f"La cartella collegata supera {MAX_BYTE_TESTO_CARTELLA // 2**20} MB di testo: "
                            f"«{rel}» e i seguenti non sono stati indicizzati."
                        )
                        break
                    documenti.append(doc)
        except ErroreCartella as e:
            avvisi.append(f"Cartella collegata non disponibile: {e}")

    # Pulizia vecchie cache di file rimossi/spostati
    rimossi = 0
    doc_attivi = {v["doc_id"] for v in manifest_nuovo.values()}
    if cartella_indice.is_dir():
        for voce_f in cartella_indice.iterdir():
            if voce_f.name.startswith("doc_") and voce_f.suffix == ".json":
                did = voce_f.stem[4:]
                if did not in doc_attivi:
                    voce_f.unlink(missing_ok=True)
                    rimossi += 1

    if documenti or manifest_vecchio:
        _scrivi_atomico(
            manifest_path,
            json.dumps({"versione": VERSIONE_INDICE, "voci": manifest_nuovo}, ensure_ascii=False, indent=1),
        )

    tutti_nodi = [n for d in documenti for n in d.get("nodi", [])]
    grafo = costruisci_grafo(tutti_nodi)
    return {
        "documenti": documenti,
        "nodi": tutti_nodi,
        "grafo": grafo,
        "avvisi": avvisi,
        "statistiche": {"da_cache": da_cache, "aggiornati": aggiornati, "rimossi": rimossi},
    }


# ---------- Selezione a doppia corsia (BM25 + Boost esatti + Grafo 1-salto) ----------

def _neutralizza_delimitatori(testo: str) -> str:
    return _DELIMITATORE_FILE.sub(r"\1> \2", testo)


def _tokenizza(testo: str) -> list[str]:
    tokens: list[str] = []
    for m in _RE_TOKEN.finditer((testo or "").lower()):
        t = m.group(0)
        if t in _STOPWORD or len(t) < 2:
            continue
        tokens.append(t)
        if any(sep in t for sep in ("-", "_", ".")):
            for sub in re.split(r"[-_.]+", t):
                if len(sub) >= 2 and sub not in _STOPWORD and sub != t:
                    tokens.append(sub)
    return tokens


def _punteggi_bm25(nodi: list[dict], domanda: str) -> list[float]:
    if not nodi or not (domanda or "").strip():
        return [0.0] * len(nodi)
    q_tokens = _tokenizza(domanda)
    q_unici = list(dict.fromkeys(q_tokens))
    # Segnali forti esatti dalla domanda
    dom_lower = domanda.lower()
    codici_forti = [
        m.group(0).lower()
        for m in _RE_TOKEN.finditer(dom_lower)
        if any(c.isdigit() for c in m.group(0)) or "-" in m.group(0) or "_" in m.group(0)
    ]
    chiavi_rif_domanda = set(_chiavi_rimando_nel_testo(domanda))
    for m_cl in _RE_CLAUSOLA.finditer(domanda):
        chiavi_rif_domanda.update(_normalizza_chiave_clausola(m_cl.group(1), m_cl.group(2)))

    nomi_file = {n["file"] for n in nodi}
    file_citati = {
        fn for fn in nomi_file
        if fn.lower() in dom_lower or Path(fn).name.lower() in dom_lower
    }

    corpus_tf: list[Counter[str]] = []
    lunghezze: list[int] = []
    df: Counter[str] = Counter()
    for n in nodi:
        toks = _tokenizza(f"{n.get('sezione', '')} {n.get('testo', '')}")
        tf = Counter(toks)
        corpus_tf.append(tf)
        lunghezze.append(len(toks))
        for t in tf:
            df[t] += 1

    N = len(nodi)
    avgdl = (sum(lunghezze) / N) if N else 1.0
    k1, b = 1.5, 0.75
    punteggi: list[float] = []

    for idx, n in enumerate(nodi):
        tf = corpus_tf[idx]
        dl = lunghezze[idx] or 1
        bm25 = 0.0
        for qt in q_unici:
            f = tf.get(qt, 0)
            if not f:
                continue
            n_df = df.get(qt, 0)
            idf = math.log(1.0 + (N - n_df + 0.5) / (n_df + 0.5))
            bm25 += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))

        testo_l = (n.get("testo") or "").lower()
        sez_l = (n.get("sezione") or "").lower()
        boost = 0.0
        for cod in codici_forti:
            if len(cod) >= 3:
                if cod in sez_l:
                    boost += 8.0
                elif cod in testo_l:
                    boost += 6.0
        chiavi_nodo = set(n.get("chiavi_rif") or ())
        if chiavi_rif_domanda & chiavi_nodo:
            boost += 8.0
        if n["file"] in file_citati:
            boost += 4.0
        if q_unici:
            match_sez = sum(1 for qt in q_unici if qt in sez_l)
            if match_sez:
                boost += 2.0 * (match_sez / len(q_unici))
        punteggi.append(bm25 + boost)
    return punteggi


def _costruisci_toc(documenti: list[dict], budget_toc: int) -> str:
    if budget_toc < 220 or not documenti:
        return ""
    righe = ["Indice dei documenti del progetto:"]
    for d in documenti:
        info = f" ({d['caratteri']} car." + (f", {d['pagine']} pag." if d.get("pagine") else "") + ")"
        righe.append(f"- {d['nome']}{info}")
        for t in (d.get("titoli") or [])[:12]:
            indent = "  " * min(3, max(1, t.get("livello", 1)))
            pag = f" [{t['pagine']}]" if t.get("pagine") else ""
            righe.append(f"{indent}· {t['titolo'][:80]}{pag}")
    toc = "\n".join(righe)
    if len(toc) <= budget_toc:
        return toc
    # Compatta mostrando solo i file + primi titoli finché entra
    compatto = ["Indice dei documenti del progetto:"]
    for d in documenti:
        riga_f = f"- {d['nome']} ({d['caratteri']} car.)"
        if sum(len(x) + 1 for x in compatto) + len(riga_f) > budget_toc - 40:
            compatto.append("- ...")
            break
        compatto.append(riga_f)
    return "\n".join(compatto)[:budget_toc]


def _elenco_nomi(nomi: list[str]) -> str:
    q = [f"«{n}»" for n in nomi]
    return q[0] if len(q) == 1 else ", ".join(q[:-1]) + " e " + q[-1]


def _riassumi_pagine(pagine: list[str]) -> str:
    numeri: list[int] = []
    for p in pagine:
        m = re.findall(r"\d+", p or "")
        for x in m:
            numeri.append(int(x))
    if not numeri:
        return ""
    unici = sorted(set(numeri))
    if len(unici) == 1:
        return f"pag. {unici[0]}"
    if len(unici) <= 4:
        return "pag. " + ", ".join(str(x) for x in unici)
    return f"pag. {unici[0]}-{unici[-1]}"


def seleziona_contesto(
    indice: dict,
    nome_progetto: str,
    domanda: str,
    budget_caratteri: int,
    *,
    espandi_grafo: bool = True,
) -> dict:
    """Seleziona i contenuti del progetto per il prompt entro ``budget_caratteri``."""
    documenti = indice.get("documenti") or []
    avvisi = list(indice.get("avvisi") or [])
    if not documenti:
        return {
            "testo": "", "corsia": 1, "avvisi": avvisi, "nota_trasparenza": "",
            "selezionati": [], "rimandi_aggiunti": [],
        }
    if budget_caratteri <= 0:
        nomi = [d["nome"] for d in documenti]
        avvisi.append(
            f"File di progetto esclusi perché il testo delle istruzioni occupa tutto lo spazio disponibile: "
            f"{_elenco_nomi(nomi)} {'è stato escluso' if len(nomi) == 1 else 'sono stati esclusi'}."
        )
        return {
            "testo": "", "corsia": 1, "avvisi": avvisi, "nota_trasparenza": "",
            "selezionati": [], "rimandi_aggiunti": [],
        }

    # Corsia 1: progetto piccolo -> tutto integrale come prima
    blocchi_interi = []
    for d in documenti:
        testo_n = _neutralizza_delimitatori(d.get("testo_intero") or "")
        blocchi_interi.append(
            f"--- File di progetto: {d['nome']} ---\n{testo_n}\n--- Fine file: {d['nome']} ---"
        )
    tutto = "\n\n".join(blocchi_interi)
    if len(tutto) <= budget_caratteri:
        return {
            "testo": tutto,
            "corsia": 1,
            "avvisi": avvisi,
            "nota_trasparenza": "",
            "selezionati": [d["nome"] for d in documenti],
            "rimandi_aggiunti": [],
        }

    # Corsia 2: progetto grande -> TOC + passaggi mirati + espansione 1-salto
    nodi = indice.get("nodi") or []
    nodi_per_id = {n["id"]: n for n in nodi}
    grafo = indice.get("grafo") or {}
    rimanda_da = grafo.get("rimanda_da") or {}

    budget_toc = min(MAX_TOC_CARATTERI, max(500, int(budget_caratteri * 0.15))) if budget_caratteri >= 1800 else 0
    toc = _costruisci_toc(documenti, budget_toc)
    spazio_resid = budget_caratteri - (len(toc) + 2 if toc else 0)

    punteggi = _punteggi_bm25(nodi, domanda)
    ha_match = max(punteggi, default=0.0) > 0.0
    if ha_match:
        ordine = sorted(range(len(nodi)), key=lambda i: (-punteggi[i], i))
    else:
        # Domanda generica / panoramica: prendi l'inizio di ciascun documento a giro
        per_doc: dict[str, list[int]] = {}
        for i, n in enumerate(nodi):
            per_doc.setdefault(n["file"], []).append(i)
        ordine = []
        max_len = max((len(v) for v in per_doc.values()), default=0)
        for k in range(max_len):
            for lista in per_doc.values():
                if k < len(lista):
                    ordine.append(lista[k])

    def _formatta_nodo(n: dict, ruolo: str = "") -> str:
        pag = f" · {n['pagine']}" if n.get("pagine") else ""
        nota_r = f" · {ruolo}" if ruolo else ""
        testa = f"--- File di progetto: {n['file']} ({n['sezione']}{pag}{nota_r}) ---"
        coda = f"--- Fine file: {n['file']} ---"
        corpo = _neutralizza_delimitatori(n.get("testo") or "")
        return f"{testa}\n{corpo}\n{coda}"

    scelti_id: list[str] = []
    scelti_set: set[str] = set()
    rimandi_aggiunti: list[str] = []
    blocchi_passaggi: list[str] = []

    def _prova_aggiungere(nid: str, ruolo: str = "", forza_taglio: bool = False) -> bool:
        nonlocal spazio_resid
        if nid in scelti_set or nid not in nodi_per_id:
            return False
        n = nodi_per_id[nid]
        blocco = _formatta_nodo(n, ruolo=ruolo)
        sep = 2 if blocchi_passaggi else 0
        if len(blocco) + sep <= spazio_resid:
            blocchi_passaggi.append(blocco)
            scelti_id.append(nid)
            scelti_set.add(nid)
            spazio_resid -= (len(blocco) + sep)
            return True
        if forza_taglio and spazio_resid - sep >= MIN_PASSAGGIO_TAGLIO:
            pag = f" · {n['pagine']}" if n.get("pagine") else ""
            testa = f"--- File di progetto: {n['file']} ({n['sezione']}{pag}) ---\n"
            coda = f"\n[… passaggio abbreviato per limite di spazio]\n--- Fine file: {n['file']} ---"
            disp = spazio_resid - sep - len(testa) - len(coda)
            if disp >= 80:
                corpo = _neutralizza_delimitatori(n.get("testo") or "")[:disp]
                blocchi_passaggi.append(testa + corpo + coda)
                scelti_id.append(nid)
                scelti_set.add(nid)
                spazio_resid = 0
                return True
        return False

    for idx_n in ordine:
        if spazio_resid < MIN_PASSAGGIO_TAGLIO:
            break
        n = nodi[idx_n]
        if ha_match and punteggi[idx_n] <= 0.0 and scelti_id:
            break
        nid = n["id"]
        aggiunto = _prova_aggiungere(nid, forza_taglio=(not scelti_id))
        if not aggiunto:
            continue
        if espandi_grafo and spazio_resid >= MIN_PASSAGGIO_TAGLIO:
            for dest_id in rimanda_da.get(nid, []):
                if _prova_aggiungere(dest_id, ruolo="richiamato per rimando"):
                    rimandi_aggiunti.append(dest_id)
                if spazio_resid < MIN_PASSAGGIO_TAGLIO:
                    break
            padre_id = n.get("padre")
            if padre_id and padre_id not in scelti_set and padre_id in nodi_per_id and spazio_resid >= 600:
                blocco_padre = _formatta_nodo(nodi_per_id[padre_id], ruolo="sezione contenitore")
                if len(blocco_padre) <= spazio_resid // 2:
                    _prova_aggiungere(padre_id, ruolo="sezione contenitore")

    parti_finale = [*([toc] if toc else []), *blocchi_passaggi]
    testo_finale = "\n\n".join(parti_finale)
    if len(testo_finale) > budget_caratteri:
        testo_finale = testo_finale[:budget_caratteri]

    # Nota di trasparenza leggibile (zero gergo tecnico)
    file_usati: list[str] = []
    pagine_per_file: dict[str, list[str]] = {}
    for nid in scelti_id:
        n = nodi_per_id[nid]
        if n["file"] not in file_usati:
            file_usati.append(n["file"])
        if n.get("pagine"):
            pagine_per_file.setdefault(n["file"], []).append(n["pagine"])

    if file_usati:
        dettagli_file = []
        for fn in file_usati[:4]:
            riass_pag = _riassumi_pagine(pagine_per_file.get(fn, []))
            dettagli_file.append(f"«{fn}» ({riass_pag})" if riass_pag else f"«{fn}»")
        if len(file_usati) > 4:
            dettagli_file.append(f"e altri {len(file_usati) - 4}")
        extra_rim = (
            f" + {len(rimandi_aggiunti)} {'sezione collegata' if len(rimandi_aggiunti) == 1 else 'sezioni collegate'} per rimando"
            if rimandi_aggiunti else ""
        )
        n_pass = len(scelti_id)
        nota = (
            f"Progetto «{nome_progetto}»: consultati {n_pass} "
            f"{'passaggio' if n_pass == 1 else 'passaggi'} da {', '.join(dettagli_file)}{extra_rim}."
        )
    else:
        nota = f"Progetto «{nome_progetto}»: incluso l'indice di {len(documenti)} file."
    avvisi.append(nota)

    return {
        "testo": testo_finale,
        "corsia": 2,
        "avvisi": avvisi,
        "nota_trasparenza": nota,
        "selezionati": scelti_id,
        "rimandi_aggiunti": rimandi_aggiunti,
    }
