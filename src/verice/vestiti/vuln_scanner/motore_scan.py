"""
Motore deterministico del Vulnerability Scanner: puro Python, nessuna dipendenza, nessuna rete.

Ingressi:
- testo incollato nel messaggio: blocchi ```lingua [file=nome] … ``` (uno per elemento) o tutto
  il messaggio come un solo elemento; il tipo (Python, Dockerfile, .env, requirements, nginx,
  YAML, JSON, JavaScript…) si indovina dalla lingua del blocco o dal contenuto;
- output incollati di nmap, bandit (testo o JSON), trivy (tabella o JSON), semgrep (JSON);
- `PATH: <percorso>` (chiave in maiuscolo a inizio riga): un file o una cartella locale, in
  sola lettura. Si saltano .git, node_modules, ambienti virtuali, cartelle di build e di
  dipendenze (dist, build, target, vendor, coverage…), cache, file binari, minimizzati, mappe e
  lockfile; al massimo MAX_FILE file letti (prima il codice sorgente, poi configurazioni e
  manifest, per ultimi test e documentazione: `livello_priorita`), MAX_BYTE_FILE per file e
  MAX_BYTE_TOTALI in tutto; un collegamento simbolico che porta fuori dalla cartella scelta non
  si segue. I file si leggono uno alla volta (`itera_da_percorso`): dei file letti da disco
  restano solo i problemi e le righe attorno, non il testo intero.

Controlli: le regole di `regole_sicurezza.json`, nel nucleo (espressioni regolari riga per riga, o «controllo» con
nome: controlli sull'albero sintattico Python e sui file requirements, implementati qui) e i
lettori degli output degli strumenti. I finding si deduplicano, si ordinano per gravità e
portano riga esatta ed estratto breve, con i segreti nascosti (`maschera`).
"""
import ast
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

# Le regole e il mascheramento dei segreti stanno nel nucleo (li usa anche documenti_mirati.py). Qui si
# riespongono con gli stessi nomi: chi importa questo modulo non cambia.
from ...utilita_verifica import (CATEGORIE, CONTROLLI, ESTENSIONI_CODICE, MIN_REGOLE, ORDINE_SEVERITA, PERCORSO_REGOLE,  # noqa: F401
                                 SEVERITA, ErroreRegole, Libreria, applicabile, carica_regole,
                                 valida_regole)
from .._sicurezza import nmap as NMAP
from .._sicurezza.grafo_fatti import CLASSE_CREDENZIALI, Mascheratore, classe_di, nascondi_valori
from .._sicurezza.evidenze import maschera_credenziali

AMBITI = ("auto", "codice", "configurazioni", "output_tool")

MAX_FILE = 2000
MAX_BYTE_FILE = 256 * 1024
# Tetto prudente sui byte letti in tutto: 2000 file da 256 KB sarebbero 500 MB. 64 MB bastano per
# migliaia di sorgenti normali (scelto, non misurato su repository reali).
MAX_BYTE_TOTALI = 64 * 1024 * 1024
MAX_VOCI_VISITATE = 50_000        # file e cartelle guardati in tutto, anche se saltati (solo nomi)
MAX_SALTATI_ELENCATI = 200        # esclusi elencati uno per uno nel rapporto; gli altri solo contati
MAX_NOME_SALTATO = 300            # caratteri del percorso di un escluso nel rapporto
MAX_CARATTERI_TESTO = 400_000     # testo incollato
MAX_ESTRATTO = 160
CARTELLE_SALTATE = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
                    ".pytest_cache", ".tox", ".ruff_cache", ".idea", ".gradle", "target", "dist-packages",
                    "site-packages", ".next", ".terraform",
                    # build, dipendenze copiate e cache dei framework: rumore nelle repository reali
                    "dist", "build", "vendor", "coverage", ".nuxt", ".cache"}
# File generati o enormi senza valore per l'analisi: minimizzati, bundle, mappe, lockfile.
FILE_GENERATI = frozenset({"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock"})
SUFFISSI_GENERATI = (".min.js", ".min.css", ".bundle.js", ".map")
MOTIVO_GENERATO = "file generato (minimizzato, bundle, mappa o lockfile)"
# Priorità di lettura (livello_priorita): cartelle dei sorgenti, dei test e della documentazione.
CARTELLE_SORGENTI = frozenset({"src", "app", "lib", "pkg", "cmd", "internal", "server", "backend", "frontend"})
CARTELLE_TEST = frozenset({"test", "tests", "__tests__", "spec", "specs", "fixture", "fixtures", "testdata", "e2e"})
CARTELLE_DOC = frozenset({"docs", "doc", "documentation", "examples", "example", "esempi", "samples", "benchmarks",
                          "bench"})
ESTENSIONI_DOC = frozenset({".md", ".rst", ".txt", ".adoc", ".markdown", ".html", ".htm", ".csv", ".svg"})
_NOMI_CONFIG = re.compile(r"(^|/)(dockerfile[^/]*|containerfile|[^/]*\.dockerfile|\.env[^/]*|requirements[^/]*\.txt|"
                          r"pipfile|gemfile|makefile|procfile|package\.json|composer\.json|go\.mod|pom\.xml|"
                          r"build\.gradle(\.kts)?|[^/]+\.(toml|ini|cfg|conf|ya?ml|json|properties|tf|xml))$", re.I)
ESTENSIONI_BINARIE = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".pdf", ".zip", ".gz", ".tgz", ".bz2",
                      ".xz", ".7z", ".rar", ".tar", ".exe", ".dll", ".so", ".dylib", ".bin", ".pyc", ".pyo", ".whl",
                      ".jar", ".class", ".war", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov",
                      ".avi", ".wav", ".sqlite", ".db", ".parquet", ".pkl", ".npy", ".onnx", ".gguf", ".safetensors"}
class ErroreInput(ValueError):
    """Ingresso non utilizzabile (percorso inesistente, troppo grande…): detto all'utente così com'è."""


# ---------- elementi da analizzare ----------

@dataclass
class Elemento:
    nome: str                 # nome del file (vero o indovinato: «snippet.py», «Dockerfile»…)
    testo: str
    origine: str              # "incollato" | "file"
    percorso: str = ""        # relativo alla radice, per i file


@dataclass
class Scansione:
    finding: list = field(default_factory=list)
    analizzati: list = field(default_factory=list)      # [{"nome", "tipo", "righe"}]
    saltati: list = field(default_factory=list)         # [{"nome", "motivo"}]
    avvisi: list = field(default_factory=list)
    strumenti: list = field(default_factory=list)       # output riconosciuti: ["nmap", ...]
    radice: str = ""
    # nome → testo intero, solo per il testo incollato (per il contesto della revisione IA)
    testi: dict = field(default_factory=dict)
    # nome → (righe totali, {numero: riga}): per i file letti da disco solo le righe attorno ai problemi
    finestre: dict = field(default_factory=dict)
    # nome → {modulo importato: riga}: collega un file alle dipendenze che usa (grafo dei fatti)
    importati: dict = field(default_factory=dict)
    cartelle_escluse: int = 0
    trovati_totali: int = 0          # file candidati trovati nella cartella (dopo esclusioni e filtri)
    letti: int = 0                   # file effettivamente letti e analizzati
    byte_letti: int = 0
    troncato_per_tetto: bool = False  # il tetto dei file o dei byte ha lasciato fuori dei candidati


# Percorso da leggere: solo come PRIMA riga del messaggio, perché un «PATH: /usr/bin» dentro uno
# YAML incollato non deve far partire la lettura di una cartella. Il prefisso vale in qualunque
# maiuscola/minuscola; senza prefisso basta una riga sola con la forma di un percorso.
_PREFISSO = re.compile(r"\A\s*(PATH|PERCORSO|FILE)[ \t]*:[ \t]*([^\n]*?)[ \t]*(?:\r?\n|\Z)", re.I)
_FORMA_PERCORSO = re.compile(r"""\A["']?(?:[A-Za-z]:[\\/]|\\\\[^\\\s]|~[\\/]|\.{1,2}[\\/]|/(?![/*]))""")
_RIGA_CHIAVE = re.compile(r"(?m)^\s*-?\s*[\w.\"'-]+\s*:")
# Percorso relativo senza «./» («src/verice/locale.py», «src\app.py»): pezzi di lettere, cifre, «._-»
# (con spazi singoli in mezzo) separati da «/» o «\». Niente «=», parentesi, «:», virgolette
# interne: una riga di codice come «x = a/b» o «eval(x)/2» non ha questa forma.
_SEGMENTO = r"[\w.-]+(?: [\w.-]+)*"
_FORMA_RELATIVA = re.compile(rf"\A{_SEGMENTO}(?:[\\/]{_SEGMENTO})*[\\/]?\Z")
_ESTENSIONE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,9}\Z")


def _percorso_relativo(riga: str) -> bool:
    """Una riga sola, già senza virgolette, che è un percorso relativo senza «./» davanti: se esiste
    su disco (rispetto alla cartella di lavoro) basta la forma; se non esiste serve una forma
    inequivocabile, senza spazi e con un'estensione o la barra finale («src/app.py», «docs/»),
    così «totale/conteggio» o «1/2» restano materiale da analizzare."""
    if not re.search(r"[\\/]", riga) or not _FORMA_RELATIVA.match(riga):
        return False
    try:
        if Path(os.path.expandvars(riga)).expanduser().exists():
            return True
    except (OSError, ValueError):
        pass
    ultimo = re.split(r"[\\/]", riga.rstrip("\\/"))[-1]
    return " " not in riga and (riga[-1] in "\\/" or bool(_ESTENSIONE.search(ultimo)))


def percorso_richiesto(testo: str) -> str | None:
    """Il percorso che il messaggio chiede di leggere, senza virgolette, o None se il messaggio
    è materiale da analizzare. ErroreInput se c'è il prefisso ma manca il percorso."""
    t = testo or ""
    if m := _PREFISSO.match(t):
        resto = t[m.end():]
        # «path: x» minuscolo seguito da altre chiavi è uno YAML, non una richiesta
        if not m[1].isupper() and _RIGA_CHIAVE.search(resto):
            return None
        percorso = m[2].strip().strip("\"'").strip()
        if not percorso:
            raise ErroreInput(f"Dopo «{m[1]}:» manca il percorso del file o della cartella da analizzare.")
        return percorso
    riga = t.strip()
    if not riga or "\n" in riga:
        return None
    if _FORMA_PERCORSO.match(riga):
        return riga.strip("\"'").strip()
    senza_virgolette = re.sub(r"""\A(["'])(.*)\1\Z""", r"\2", riga).strip()
    if _percorso_relativo(senza_virgolette):
        return senza_virgolette
    return None
_BLOCCO = re.compile(r"```([^\n`]*)\n(.*?)(?:```|\Z)", re.S)

_LINGUE = {"python": "snippet.py", "py": "snippet.py", "python3": "snippet.py",
           "javascript": "snippet.js", "js": "snippet.js", "typescript": "snippet.ts", "ts": "snippet.ts",
           "jsx": "snippet.jsx", "tsx": "snippet.tsx", "dockerfile": "Dockerfile", "docker": "Dockerfile",
           "yaml": "config.yaml", "yml": "config.yaml", "json": "config.json", "nginx": "nginx.conf",
           "ini": "config.ini", "toml": "config.toml", "conf": "config.conf", "bash": "script.sh", "sh": "script.sh",
           "shell": "script.sh", "zsh": "script.sh", "env": ".env", "dotenv": ".env", "requirements": "requirements.txt",
           "pip": "requirements.txt"}


def indovina_nome(testo: str, lingua: str = "") -> str:
    """Il nome con cui trattare un testo incollato, dalla lingua del blocco o dal contenuto."""
    lingua = (lingua or "").strip().lower()
    if m := re.search(r"\bfile=(\S+)", lingua):
        return Path(m[1].replace("\\", "/")).name or "snippet.txt"
    if lingua.split() and lingua.split()[0] in _LINGUE:
        return _LINGUE[lingua.split()[0]]
    t = testo or ""
    righe = [r.strip() for r in t.splitlines() if r.strip() and not r.strip().startswith("#")]
    if re.search(r"(?im)^\s*FROM\s+\S+", t) and re.search(r"(?im)^\s*(RUN|COPY|CMD|ENTRYPOINT|WORKDIR|USER|ENV|EXPOSE|ADD)\b", t):
        return "Dockerfile"
    if re.search(r"(?m)^\s*(server|location|http|upstream)\b[^\n{]*\{", t) and re.search(r";\s*$", t, re.M):
        return "nginx.conf"
    if righe and all(re.match(r"^(export\s+)?[A-Za-z_][A-Za-z0-9_]*=", r) for r in righe):
        return ".env"
    requisito = re.compile(r"^(-r\s|-c\s|-e\s|--\S+|[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?\s*((===?|>=|<=|~=|!=|>|<)\s*[^\s;#,]+\s*,?\s*)*(;.*)?$)")
    if len(righe) >= 2 and all(requisito.match(r) for r in righe) and any("==" in r or ">=" in r for r in righe):
        return "requirements.txt"
    if t.strip()[:1] in "{[":
        try:
            json.loads(t)
            return "config.json"
        except ValueError:
            pass
    if _albero_python(t)[0] is not None and re.search(r"(?m)^\s*(import |from \S+ import|def |class |@|if __name__)|\w\(.*\)|^\s*\w+\s*=", t):
        return "snippet.py"
    if re.search(r"\b(function\s*\w*\s*\(|const |let |=>|require\(|document\.|window\.)", t):
        return "snippet.js"
    if len(righe) >= 2 and sum(bool(re.match(r"^-?\s*[\w.\"'-]+\s*:\s*(\S.*)?$", r)) for r in righe) >= 0.6 * len(righe):
        return "config.yaml"
    return "testo.txt"


def strumento_di(testo: str) -> str | None:
    """Quale output di strumento è il testo, o None."""
    t = (testo or "").strip()
    if not t:
        return None
    if t[:1] in "{[":
        try:
            dato = json.loads(t)
        except ValueError:
            dato = None
        if isinstance(dato, dict):
            risultati = dato.get("results")
            if isinstance(risultati, list) and risultati and isinstance(risultati[0], dict):
                if "test_id" in risultati[0]:
                    return "bandit"
                if "check_id" in risultati[0]:
                    return "semgrep"
            if isinstance(dato.get("Results"), list):
                return "trivy"
            if "results" in dato and "generated_at" in dato:
                return "bandit"
    if NMAP.e_output_nmap(t):
        return "nmap"
    if re.search(r"^>> Issue: \[B\d{3}", t, re.M):
        return "bandit"
    if re.search(r"\b(?:CVE-\d{4}-\d{4,}|GHSA-[\w-]+)\b", t) and re.search(r"[│|]", t) and \
            re.search(r"\b(CRITICAL|HIGH|MEDIUM|LOW|UNKNOWN)\b", t):
        return "trivy"
    return None


def _nome_incollato(corpo: str, lingua: str, ambito: str) -> str:
    """Il nome di un testo incollato. L'ambito guida l'indovinello: con «codice» un testo non
    riconosciuto si tratta come Python, con «configurazioni» come file di configurazione."""
    if strumento_di(corpo):
        return "output.txt"
    nome = indovina_nome(corpo, lingua)
    if nome == "testo.txt" and ambito == "codice":
        return "snippet.py"
    if nome == "testo.txt" and ambito == "configurazioni":
        return "config.conf"
    return nome


def _numera_doppioni(nomi: list[str]) -> list[str]:
    """Nomi uguali → «snippet_1.py», «snippet_2.py», …: ogni elemento ha il suo testo in
    `scansione.testi` (senza, il secondo blocco sovrascriveva il primo, e contesto e righe dei
    problemi del primo venivano dal secondo). Un nome nuovo non riusa mai un nome già presente."""
    contati = {n: nomi.count(n) for n in nomi}
    usati, visti, out = set(nomi), {}, []
    for n in nomi:
        if contati[n] == 1:
            out.append(n)
            continue
        base, punto, est = n.rpartition(".") if "." in n.lstrip(".") else (n, "", "")
        k = visti.get(n, 0)
        while True:
            k += 1
            nuovo = f"{base}_{k}{punto}{est}"
            if nuovo not in usati:
                break
        visti[n] = k
        usati.add(nuovo)
        out.append(nuovo)
    return out


def elementi_dal_testo(testo: str, ambito: str = "auto") -> list[Elemento]:
    blocchi = [(lingua, corpo) for lingua, corpo in _BLOCCO.findall(testo or "") if corpo.strip()]
    if blocchi:
        nomi = _numera_doppioni([_nome_incollato(corpo, lingua, ambito) for lingua, corpo in blocchi])
        return [Elemento(nome, corpo, "incollato") for nome, (_, corpo) in zip(nomi, blocchi)]
    t = (testo or "").strip()
    if not t:
        return []
    return [Elemento(_nome_incollato(t, "", ambito), t, "incollato")]


# Apertura in sola lettura senza seguire un collegamento nell'ultimo componente (O_NOFOLLOW) e
# senza bloccarsi su una FIFO senza scrittore (O_NONBLOCK; su un file normale non cambia nulla).
# Su Windows i due flag non esistono: getattr(…, 0). O_BINARY serve solo lì.
_FLAG_LETTURA = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) |
                 getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
BYTE_CONTROLLO_BINARIO = 4096


class _NonRegolare(OSError):
    """Il percorso non è (più) un file normale: cartella, FIFO, dispositivo, socket."""


def _leggi_limitato(percorso: Path, massimo: int) -> bytes | None:
    """I byte del file, letti dallo stesso descrittore che si è controllato; None se supera `massimo`.

    Tipo e dimensione si guardano con fstat sul descrittore aperto, non sul percorso: fra il
    controllo e la lettura il file non può essere sostituito (TOCTOU). Si leggono al massimo
    `massimo` + 1 byte, anche se il file cresce mentre lo si legge. _NonRegolare o OSError se
    non si può leggere."""
    fd = os.open(percorso, _FLAG_LETTURA)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _NonRegolare(percorso)
        if st.st_size > massimo:
            return None
        pezzi, letti = [], 0
        while letti <= massimo:
            pezzo = os.read(fd, min(65536, massimo + 1 - letti))
            if not pezzo:
                break
            pezzi.append(pezzo)
            letti += len(pezzo)
        return None if letti > massimo else b"".join(pezzi)
    finally:
        os.close(fd)


def e_rumore(relativo: str) -> bool:
    """Vero per i file generati che non vale la pena leggere: minimizzati, bundle, mappe e lockfile."""
    nome = relativo.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return nome in FILE_GENERATI or nome.endswith(SUFFISSI_GENERATI)


def livello_priorita(relativo: str, focus=()) -> tuple:
    """La chiave d'ordinamento predefinita (più piccola = letta prima), dal percorso relativo con «/»:

    0. il file o la cartella in `focus` (percorsi relativi indicati in modo esplicito);
    1. codice sorgente (estensioni di codice), prima quello sotto src/, app/, lib/…;
    2. configurazioni e manifest utili (Dockerfile, .env, requirements, package.json, toml, yaml…);
    3. test e fixture, poi ogni altro file di testo, per ultimi documentazione ed esempi.

    A parità di livello vengono prima i file meno profondi, poi l'ordine alfabetico: così, quando
    il tetto taglia, restano fuori test e documentazione e non i file che vengono dopo in ordine
    alfabetico."""
    rel = relativo.replace("\\", "/")
    parti = rel.split("/")
    profondita = len(parti)
    for f in focus or ():
        f = (f or "").replace("\\", "/").strip("/")
        if f and (rel == f or rel.startswith(f + "/")):
            return (0, 0, profondita, rel)
    nome = parti[-1].lower()
    cartelle = {c.lower() for c in parti[:-1]}
    suffisso = Path(nome).suffix
    if cartelle & CARTELLE_DOC:
        return (3, 2, profondita, rel)
    if cartelle & CARTELLE_TEST or nome.startswith("test_") or nome == "conftest.py" or \
            re.search(r"(_test\.py|\.(test|spec)\.[cm]?[jt]sx?)$", nome):
        return (3, 0, profondita, rel)
    if suffisso in ESTENSIONI_CODICE:
        sotto_sorgenti = 0 if parti[0].lower() in CARTELLE_SORGENTI else 1
        return (1, sotto_sorgenti, profondita, rel)
    if _NOMI_CONFIG.search(rel):
        return (2, 0, profondita, rel)
    return (3, 2 if suffisso in ESTENSIONI_DOC else 1, profondita, rel)


def nota_tetto(scansione: Scansione) -> str:
    """La nota trasparente per i rapporti quando il tetto ha lasciato fuori dei file, altrimenti ""."""
    if not scansione.troncato_per_tetto:
        return ""
    return (f"Cartella grande: analizzati {scansione.letti} file su {scansione.trovati_totali} trovati, scelti per "
            "priorità (prima il codice sorgente, poi configurazioni e manifest, per ultimi test, fixture e "
            "documentazione). Per coprire il resto, restringi l'analisi a una sottocartella con `PATH:`.")


def _percorso_di_rete(testo: str) -> bool:
    t = str(testo or "").strip()
    return len(t) >= 2 and t[0] in ("\\", "/") and t[1] in ("\\", "/")


def _link_verso_rete(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if not stat.S_ISLNK(st.st_mode):
        return False
    try:
        return _percorso_di_rete(os.readlink(p))
    except OSError:
        return True


def _leggi_candidato(f: Path, radice: Path, budget: int | None = None) -> tuple[str, object]:
    """Un candidato letto con tutte le difese: ("ok", testo) | ("salta", motivo) | ("ignora", None)
    per un collegamento a una sottocartella interna | ("budget", dimensione) se leggerlo farebbe
    superare `budget` byte."""
    if _link_verso_rete(f):
        return "salta", "collegamento che porta a un percorso di rete"
    try:
        reale = f.resolve()
    except OSError:
        return "salta", "non leggibile"
    if _percorso_di_rete(str(reale)) or not reale.is_relative_to(radice):
        return "salta", "collegamento che porta fuori dalla cartella scelta"
    try:
        st = os.lstat(reale)
    except OSError:
        return "salta", "non leggibile"
    if stat.S_ISDIR(st.st_mode):
        return "ignora", None           # collegamento a una sottocartella interna: os.walk non la segue
    if not stat.S_ISREG(st.st_mode):
        return "salta", "non è un file normale"
    if reale.suffix.lower() in ESTENSIONI_BINARIE:
        return "salta", "file binario"
    if st.st_size > MAX_BYTE_FILE:
        return "salta", f"oltre {MAX_BYTE_FILE // 1024} KB"
    if budget is not None and st.st_size > budget:
        return "budget", st.st_size
    try:
        dati = _leggi_limitato(reale, MAX_BYTE_FILE)
    except _NonRegolare:
        return "salta", "non è un file normale"
    except OSError:
        return "salta", "non leggibile"
    if dati is None:                    # cresciuto dopo il controllo della dimensione
        return "salta", f"oltre {MAX_BYTE_FILE // 1024} KB"
    if b"\x00" in dati[:BYTE_CONTROLLO_BINARIO]:
        return "salta", "file binario"
    # Come read_text (e rimozione dell'eventuale BOM UTF-8 iniziale): a capo universali.
    return "ok", dati.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def leggi_relativo(radice: str | Path, relativo: str) -> str:
    """Rilegge un file già scelto (percorso relativo con «/» sotto `radice`) con le stesse difese
    della prima lettura: Analisi repo rilegge così i pochi file che entrano nel contesto del
    modello invece di tenere in memoria il testo di tutti. OSError se non si può più leggere."""
    radice = Path(radice)
    norm = (relativo or "").replace("\\", "/")
    if not norm or _percorso_di_rete(relativo) or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) \
            or ".." in PurePosixPath(norm).parts:
        raise OSError(f"percorso non relativo alla radice: {relativo}")
    esito, valore = _leggi_candidato(radice / norm, radice)
    if esito != "ok":
        raise OSError(f"{relativo}: {valore or 'non è un file'}")
    return valore


def elementi_da_percorso(percorso: str, scansione: Scansione, *, max_file: int | None = None,
                         priorita=None, cartelle_saltate=None, annullato=None,
                         garantiti=None) -> list[Elemento]:
    """I file da analizzare sotto `percorso`, tutti in una lista: vedi `itera_da_percorso`, che li
    dà uno alla volta senza tenerli tutti in memoria. Firma e parametri di sempre."""
    return list(itera_da_percorso(percorso, scansione, max_file=max_file, priorita=priorita,
                                  cartelle_saltate=cartelle_saltate, annullato=annullato, garantiti=garantiti))


def itera_da_percorso(percorso: str, scansione: Scansione, *, max_file: int | None = None,
                      priorita=None, cartelle_saltate=None, annullato=None, garantiti=None,
                      max_byte_totali: int | None = None, focus=()):
    """I file da analizzare sotto `percorso`, in sola lettura, uno alla volta (un iteratore).

    Il percorso si controlla subito (ErroreInput qui, non alla prima lettura); poi si raccolgono
    solo i NOMI dei candidati, si ordinano per priorità e si leggono uno per volta: chi consuma
    l'iteratore tiene solo quello che gli serve di ogni file.

    Limiti: MAX_VOCI_VISITATE voci guardate (file e cartelle), `max_file` (MAX_FILE) file letti,
    MAX_BYTE_FILE byte per file (mai letti oltre), `max_byte_totali` (MAX_BYTE_TOTALI) byte letti in
    tutto, MAX_SALTATI_ELENCATI esclusi elencati uno per uno nel rapporto (gli altri solo contati).
    A fine iterazione `scansione` porta trovati_totali, letti, byte_letti e troncato_per_tetto, e
    fra gli avvisi la nota del tetto (`nota_tetto`).

    `priorita`: funzione del percorso relativo (con «/») → chiave d'ordinamento, o None per non
    leggere quel file; senza, `livello_priorita` (con `focus`). `cartelle_saltate` si aggiungono a
    CARTELLE_SALTATE e si contano in `scansione.cartelle_escluse`; `garantiti` sono file da
    considerare anche se la visita si è fermata prima; `annullato` (threading.Event) ferma tutto."""
    max_file = MAX_FILE if max_file is None else max_file
    max_byte_totali = MAX_BYTE_TOTALI if max_byte_totali is None else max_byte_totali
    grezzo = percorso.strip().strip("\"'")
    if _percorso_di_rete(grezzo):
        raise ErroreInput(f"Non ho analizzato niente: «{percorso}» è un percorso di rete o dispositivo non ammesso.")
    espanso = os.path.expandvars(grezzo)
    if _percorso_di_rete(espanso):
        raise ErroreInput(f"Non ho analizzato niente: «{percorso}» è un percorso di rete o dispositivo non ammesso.")
    p = Path(espanso).expanduser()
    if _percorso_di_rete(str(p)) or _link_verso_rete(p):
        raise ErroreInput(f"Non ho analizzato niente: «{percorso}» è un percorso di rete o dispositivo non ammesso.")
    try:
        esiste = p.exists()
    except (OSError, ValueError):
        esiste = False
    if not esiste:
        raise ErroreInput(f"Non ho analizzato niente: il percorso «{percorso}» non esiste su questo computer "
                          "(o non è scritto per intero). Controllalo e riprova; le virgolette attorno vanno bene.")
    cartella_scelta = p.is_dir()
    try:
        if cartella_scelta:
            with os.scandir(p) as voci:
                next(voci, None)
        else:
            if not stat.S_ISREG(os.stat(p).st_mode):
                raise ErroreInput(f"Non ho analizzato niente: «{percorso}» non è né un file normale né una cartella "
                                  "(una FIFO, un dispositivo, un socket…).")
            os.close(os.open(p, _FLAG_LETTURA & ~getattr(os, "O_NOFOLLOW", 0)))   # qui il collegamento si segue
    except OSError as e:
        raise ErroreInput(f"Non ho analizzato niente: il percorso «{percorso}» esiste ma non è accessibile "
                          f"({type(e).__name__}). Controlla i permessi.") from e
    # La radice e i file si confrontano risolti: su macOS /tmp e /var sono collegamenti a
    # /private/tmp e /private/var, e si cammina dalla radice risolta perché i nomi relativi
    # restino puliti («src/app.py», non «../../tmp/…»). Un collegamento interno che porta
    # fuori dalla radice resta bloccato più sotto.
    if cartella_scelta:
        radice = p.resolve()
        candidati: list[Path] = []
    else:
        # Un file solo: la radice è la sua cartella, NON quella in cui porta un eventuale
        # collegamento. Così vale la stessa regola delle cartelle: un collegamento che porta
        # fuori dalla cartella in cui sta non si segue.
        radice = p.absolute().parent.resolve()
        candidati = [radice / p.name]
        if not candidati[0].resolve().is_relative_to(radice):
            raise ErroreInput(f"Non ho analizzato niente: «{percorso}» è un collegamento a un file fuori dalla sua "
                              "cartella, e i collegamenti che escono dalla cartella scelta non si seguono. Indica "
                              "direttamente il file di destinazione.")
    scansione.radice = str(radice)
    fermo = (lambda: annullato is not None and annullato.is_set())
    extra_saltate = frozenset(cartelle_saltate or ())
    tutte_saltate = CARTELLE_SALTATE | extra_saltate
    if cartella_scelta:
        visitate, troncata = 0, False
        for cartella, sottocartelle, file in os.walk(radice, followlinks=False):
            if fermo():
                break
            if extra_saltate:
                scansione.cartelle_escluse += sum(1 for d in sottocartelle if d in extra_saltate)
            sottocartelle[:] = sorted(d for d in sottocartelle if d not in tutte_saltate)
            for nome in sorted(file):
                if fermo():
                    troncata = True
                    break
                # Il tetto si controlla file per file: una cartella con centinaia di migliaia di
                # file non deve riempire `candidati` prima del controllo.
                if visitate >= MAX_VOCI_VISITATE:
                    troncata = True
                    break
                visitate += 1
                candidati.append(Path(cartella) / nome)
            visitate += len(sottocartelle)
            if fermo():
                break
            if troncata or visitate > MAX_VOCI_VISITATE:
                scansione.avvisi.append(f"La cartella è molto grande: ho guardato solo le prime {MAX_VOCI_VISITATE} voci.")
                break
        if garantiti and not fermo():
            visti_c = {os.path.normcase(str(c)) for c in candidati}
            for g in garantiti:
                gp = Path(g)
                norm = os.path.normcase(str(gp))
                if norm not in visti_c and gp.exists():
                    candidati.append(gp)
                    visti_c.add(norm)
    if fermo():
        return iter(())

    elencati = len(scansione.saltati)
    non_elencati = 0

    def salta(nome: str, motivo: str) -> None:
        nonlocal elencati, non_elencati
        if elencati < MAX_SALTATI_ELENCATI:
            scansione.saltati.append({"nome": nome[:MAX_NOME_SALTATO], "motivo": motivo})
            elencati += 1
        else:
            non_elencati += 1

    def relativo_di(f: Path) -> str:
        return (os.path.relpath(f, radice) if f != radice else f.name).replace("\\", "/")

    # Solo nomi: si scartano fuori ambito, generati e binari (per estensione), poi si ordina.
    chiave_di = priorita if priorita is not None else (lambda rel: livello_priorita(rel, focus))
    scelti, fuori = [], 0
    for f in candidati:
        rel = relativo_di(f)
        chiave = chiave_di(rel)
        if chiave is None:
            fuori += 1
        elif e_rumore(rel):
            salta(rel, MOTIVO_GENERATO)
        elif f.suffix.lower() in ESTENSIONI_BINARIE:
            salta(rel, "file binario")
        else:
            scelti.append((chiave, rel, f))
    del candidati
    scelti.sort(key=lambda x: x[0])
    if fuori:
        scansione.saltati.append({"nome": "…", "motivo": f"{fuori} file non letti: fuori dall'ambito dell'analisi"})
    scansione.trovati_totali = len(scelti)

    def leggi():
        nonlocal elencati, non_elencati
        oltre, motivo_oltre = 0, ""
        for indice, (_, rel, f) in enumerate(scelti):
            if fermo():
                break
            if scansione.letti >= max_file:
                # Raggiunto il tetto: niente più aperture né letture, gli altri si contano soltanto.
                oltre, motivo_oltre = len(scelti) - indice, f"oltre il limite di {max_file} file"
                break
            esito, valore = _leggi_candidato(f, radice, max_byte_totali - scansione.byte_letti)
            if esito == "budget":
                oltre = len(scelti) - indice
                motivo_oltre = f"oltre il tetto di {max_byte_totali // 2**20} MB letti in tutto"
                break
            if esito == "salta":
                salta(rel, valore)
                continue
            if esito == "ignora":
                continue
            scansione.letti += 1
            scansione.byte_letti += len(valore.encode("utf-8"))
            yield Elemento(f.name, valore, "file", rel)
        if oltre:
            scansione.troncato_per_tetto = True
            for _, rel, _f in scelti[len(scelti) - oltre:]:
                salta(rel, motivo_oltre)
        if non_elencati:
            scansione.saltati.append({"nome": "…", "motivo": f"altri {non_elencati} esclusi, non elencati (l'elenco "
                                                             f"si ferma a {MAX_SALTATI_ELENCATI})"})
        if oltre:
            scansione.avvisi.append(nota_tetto(scansione))
    return leggi()


# ---------- abbinamento regole ↔ file ----------

def tipo_di(nome: str) -> str:
    b = nome.lower()
    if b.startswith(("dockerfile", "containerfile")) or b.endswith(".dockerfile"):
        return "configurazioni"
    return "codice" if Path(b).suffix in ESTENSIONI_CODICE else "configurazioni"


# ---------- righe che sono solo un commento ----------
# `// Note: never do el.innerHTML = userInput;` era segnalato come MEDIA CWE-79 (prova dal vivo
# 12/12, clean_fp.js:7): una riga che è solo un commento non esegue niente. Vale per le regole
# regex non-segreti; un segreto dimenticato in un commento resta un segreto e va segnalato.
_COMMENTO_SLASH = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".c", ".h", ".cc", ".cpp", ".cxx",
                             ".hpp", ".java", ".go", ".rs", ".php", ".cs", ".kt", ".kts", ".swift", ".scala",
                             ".dart", ".vue", ".svelte"})
_COMMENTO_CANCELLETTO = frozenset({".py", ".sh", ".bash", ".zsh", ".rb", ".pl", ".pm", ".r", ".yaml", ".yml",
                                   ".toml", ".conf", ".ini", ".cfg", ".properties"})
_NOMI_CANCELLETTO = ("dockerfile", "containerfile", "requirements", "makefile", "procfile", "gemfile", "pipfile")
_SOLO_SLASH = re.compile(r"^[ \t]*//")
_SOLO_CANCELLETTO = re.compile(r"^[ \t]*#")


def commento_monoriga(nome: str):
    """L'espressione che riconosce le righe di solo commento di questo file, o None se non si sa."""
    b = Path(nome.lower()).name
    suffisso = Path(b).suffix
    if suffisso in _COMMENTO_SLASH:
        return _SOLO_SLASH
    if suffisso in _COMMENTO_CANCELLETTO or b.startswith(_NOMI_CANCELLETTO) or b in (".env", ".envrc"):
        return _SOLO_CANCELLETTO
    return None


# ---------- controlli Python (albero sintattico) ----------

def _albero_python(testo: str):
    """(albero, righe tolte in testa) o (None, 0). Prova anche togliendo fino a due righe di
    introduzione («Controlla questo codice:») prima del codice; accetta file vuoti e BOM UTF-8."""
    pulito = (testo or "").lstrip("\ufeff")
    if not pulito.strip():
        return ast.parse(""), 0
    righe = pulito.splitlines()
    for salta in range(0, min(3, len(righe))):
        try:
            return ast.parse("\n".join(righe[salta:])), salta
        except (SyntaxError, ValueError):
            continue
    return None, 0


def _alias(albero) -> dict:
    alias = {}
    for n in ast.walk(albero):
        if isinstance(n, ast.Import):
            for a in n.names:
                alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module:
            for a in n.names:
                alias[a.asname or a.name] = f"{n.module}.{a.name}"
    return alias


def _moduli_python(albero, salta: int = 0) -> dict[str, int]:
    """{modulo di primo livello: prima riga che lo importa}, senza gli import relativi."""
    moduli: dict[str, int] = {}
    for n in ast.walk(albero):
        nomi = [a.name for a in n.names] if isinstance(n, ast.Import) else \
            [n.module] if isinstance(n, ast.ImportFrom) and n.module and not n.level else []
        for nome in nomi:
            radice = nome.split(".")[0]
            moduli[radice] = min(n.lineno + salta, moduli.get(radice, n.lineno + salta))
    return moduli


_ESTENSIONI_JS = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"})
_IMPORT_JS = re.compile(r"""(?:\bfrom\s*|\brequire\(\s*|^\s*import\s*)["']((?:@[\w.-]+/)?[\w][\w.-]*)""")


def _moduli_js(righe: list[str]) -> dict[str, int]:
    """{pacchetto: prima riga} da import e require; i percorsi relativi («./x») non sono pacchetti."""
    moduli: dict[str, int] = {}
    for n, riga in enumerate(righe, 1):
        if _SOLO_SLASH.match(riga):
            continue
        for m in _IMPORT_JS.finditer(riga):
            moduli.setdefault(m[1], n)
    return moduli


def _nome(nodo, alias) -> str | None:
    if isinstance(nodo, ast.Name):
        return alias.get(nodo.id, nodo.id)
    if isinstance(nodo, ast.Attribute):
        base = _nome(nodo.value, alias)
        return f"{base}.{nodo.attr}" if base else None
    return None


def _costante(nodo, valore) -> bool:
    return isinstance(nodo, ast.Constant) and nodo.value is valore if isinstance(valore, bool) else \
        isinstance(nodo, ast.Constant) and nodo.value == valore


def _e_segnaposto_qmark(nodo) -> bool:
    """Vero per «"?"», «["?"]», «("?",)»."""
    if isinstance(nodo, ast.Constant) and nodo.value == "?":
        return True
    if isinstance(nodo, (ast.List, ast.Tuple)) and len(nodo.elts) == 1:
        return isinstance(nodo.elts[0], ast.Constant) and nodo.elts[0].value == "?"
    return False


def _e_placeholder_join(nodo) -> bool:
    """Vero per espressioni deterministiche di soli placeholder SQLite:
    `",".join("?" * n)`, `", ".join(["?"] * n)`, `",".join("?" for _ in xs)`."""
    if not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "join"
            and len(nodo.args) == 1 and not nodo.keywords):
        return False
    sep = nodo.func.value
    if not (isinstance(sep, ast.Constant) and isinstance(sep.value, str) and re.fullmatch(r"\s*,\s*", sep.value)):
        return False
    arg = nodo.args[0]
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mult):
        return _e_segnaposto_qmark(arg.left) or _e_segnaposto_qmark(arg.right)
    if isinstance(arg, ast.GeneratorExp):
        return isinstance(arg.elt, ast.Constant) and arg.elt.value == "?"
    return False


def _e_valore_sql_sicuro(nodo, sicuri: set[str]) -> bool:
    """Vero solo per costanti numeriche, placeholder SQLite (`?`) o nomi provatamente tali nello scope."""
    if isinstance(nodo, ast.Constant):
        return (isinstance(nodo.value, int) and not isinstance(nodo.value, bool)) or (
            isinstance(nodo.value, str) and bool(re.fullmatch(r"[?,\s]+", nodo.value))
        )
    if _e_placeholder_join(nodo):
        return True
    return isinstance(nodo, ast.Name) and nodo.id in sicuri


def _nomi_sql_sicuri_in_corpo(istruzioni: list, esclusi: set[str]) -> tuple[set[str], set[str]]:
    """(sicuri, sporchi) fra le assegnazioni dirette di uno scope: un nome è sicuro solo se tutte
    le sue assegnazioni sono costanti intere o join di placeholder `?` e non è un parametro."""
    sicuri: set[str] = set()
    sporchi: set[str] = set(esclusi)

    def visita(nodi):
        for n in nodi:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(n, ast.Assign):
                val_ok = _e_valore_sql_sicuro(n.value, set())
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        if val_ok and t.id not in sporchi:
                            sicuri.add(t.id)
                        else:
                            sporchi.add(t.id)
                            sicuri.discard(t.id)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
                if _e_valore_sql_sicuro(n.value, set()) and n.target.id not in sporchi:
                    sicuri.add(n.target.id)
                else:
                    sporchi.add(n.target.id)
                    sicuri.discard(n.target.id)
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                sporchi.add(n.target.id)
                sicuri.discard(n.target.id)
            for figlio in ast.iter_child_nodes(n):
                if isinstance(figlio, ast.stmt):
                    visita([figlio])

    visita(istruzioni)
    return sicuri - sporchi, sporchi


def _mappa_sql_sicuri(albero) -> dict[int, set[str]]:
    """Mappa id(nodo Call) → insieme di variabili provatamente sicure in quel punto dell'AST."""
    mappa: dict[int, set[str]] = {}
    mod_sicuri, _ = _nomi_sql_sicuri_in_corpo(getattr(albero, "body", []), set())

    def cammina(nodo, ereditati: set[str]):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = {a.arg for a in (*nodo.args.posonlyargs, *nodo.args.args, *nodo.args.kwonlyargs)}
            if nodo.args.vararg:
                params.add(nodo.args.vararg.arg)
            if nodo.args.kwarg:
                params.add(nodo.args.kwarg.arg)
            loc_sicuri, loc_sporchi = _nomi_sql_sicuri_in_corpo(nodo.body, params)
            correnti = (ereditati - loc_sporchi) | loc_sicuri
            for figlio in nodo.body:
                cammina(figlio, correnti)
            return
        if isinstance(nodo, ast.Call):
            mappa[id(nodo)] = ereditati
        for figlio in ast.iter_child_nodes(nodo):
            cammina(figlio, ereditati)

    for stmt in getattr(albero, "body", []):
        cammina(stmt, mod_sicuri)
    return mappa


def _stringa_dinamica(nodo, sicuri: set[str] | None = None) -> bool:
    """Testo costruito incollando valori: f-string con campi non provatamente sicuri, «+»/«%», .format()."""
    if isinstance(nodo, ast.JoinedStr):
        sic = sicuri or set()
        return any(isinstance(v, ast.FormattedValue) and not _e_valore_sql_sicuro(v.value, sic) for v in nodo.values)
    if isinstance(nodo, ast.BinOp) and isinstance(nodo.op, (ast.Add, ast.Mod)):
        lati = (nodo.left, nodo.right)
        return any(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in lati) or \
            any(_stringa_dinamica(x, sicuri) for x in lati)
    if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "format":
        return isinstance(nodo.func.value, ast.Constant) and isinstance(nodo.func.value.value, str)
    return False


_PAROLE_SQL = re.compile(r"(?i)\b(?:select|insert\s+into|update|delete\s+from|create|alter|drop|replace\s+into|truncate|merge)\b")


def _sql_in_variabile(albero, sicuri: dict[int, set[str]]) -> dict[int, bool]:
    """id(Call) → il primo argomento è una variabile che, prima e nello stesso ambito, ha ricevuto SQL costruito."""
    trovati: dict[int, bool] = {}

    def nodi_dell_ambito(corpo):
        for n in corpo:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            yield n
            yield from nodi_dell_ambito(ast.iter_child_nodes(n))

    for ambito in ast.walk(albero):
        if not isinstance(ambito, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodi = list(nodi_dell_ambito(ambito.body))
        chiamate = [n for n in nodi if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Name)]
        if not chiamate:
            continue
        assegnati: dict[str, list] = {}
        for n in nodi:
            bersagli = n.targets if isinstance(n, ast.Assign) else \
                [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) and n.value is not None else []
            for t in bersagli:
                if isinstance(t, ast.Name):
                    assegnati.setdefault(t.id, []).append(n)
        # Un nome che riceve solo testi fissi non porta dentro niente: «TABELLA = "utenti"».
        fissi = {nome for nome, vv in assegnati.items()
                 if all(isinstance(v.value, ast.Constant) and not isinstance(v, ast.AugAssign) for v in vv)}
        for c in chiamate:
            prima = [v for v in assegnati.get(c.args[0].id, ()) if v.lineno <= c.lineno]
            sql = any(isinstance(x, ast.Constant) and isinstance(x.value, str) and _PAROLE_SQL.search(x.value)
                      for v in prima for x in ast.walk(v.value))
            sic = sicuri.get(id(c), set()) | fissi
            trovati[id(c)] = sql and any(_stringa_dinamica(v.value, sic) and _incolla_un_valore(v.value, sic) for v in prima)
    return trovati


def _incolla_un_valore(nodo, sicuri: set[str]) -> bool:
    """Nella stringa costruita entra qualcosa che non è un testo fisso né un valore sicuro."""
    if isinstance(nodo, ast.JoinedStr):
        return _stringa_dinamica(nodo, sicuri)
    if isinstance(nodo, ast.BinOp) and isinstance(nodo.op, (ast.Add, ast.Mod)):
        return _incolla_un_valore(nodo.left, sicuri) or _incolla_un_valore(nodo.right, sicuri)
    if isinstance(nodo, ast.Tuple):
        return any(_incolla_un_valore(x, sicuri) for x in nodo.elts)
    return not isinstance(nodo, ast.Constant) and not _e_valore_sql_sicuro(nodo, sicuri)


# Path traversal (CWE-22): «open(os.path.join("/srv/files", filename))» con `filename` parametro
# della funzione e nessun confinamento nella cartella di base. Su app_vuln.py nessuna delle 37
# regole lo vedeva (prova dal vivo 12/12). Le chiamate che confinano il percorso fanno saltare
# tutta la funzione: se c'è un resolve/relative_to/basename, il controllo non è un falso positivo
# da segnalare (meglio tacere che gridare su src/verice).
# `startswith` da solo non confina («/srv/files/../x» comincia per «/srv/files»): chi confina davvero normalizza prima.
_CONFINAMENTO = frozenset({"resolve", "relative_to", "is_relative_to", "abspath", "realpath",
                           "commonpath", "commonprefix", "basename", "safe_join", "secure_filename", "samefile",
                           "normpath", "relpath"})
_APERTURE = {"open", "io.open", "codecs.open", "gzip.open", "aiofiles.open"}
_JOIN = {"os.path.join", "posixpath.join", "ntpath.join"}


def _percorso_da_parametro(nodo, parametri: set, alias: dict) -> bool:
    """Il nodo costruisce un percorso incollando direttamente un parametro della funzione."""
    if isinstance(nodo, ast.Call) and _nome(nodo.func, alias) in _JOIN:
        return any(isinstance(a, ast.Name) and a.id in parametri for a in nodo.args)
    if isinstance(nodo, ast.BinOp) and isinstance(nodo.op, ast.Div):
        radice = isinstance(nodo.left, ast.Call) and (_nome(nodo.left.func, alias) or "").rsplit(".", 1)[-1] == "Path"
        return bool(radice) and isinstance(nodo.right, ast.Name) and nodo.right.id in parametri
    return False


def _path_traversal(albero, alias: dict) -> list[int]:
    """Righe delle aperture di file su un percorso che incolla un parametro senza confinarlo."""
    righe = set()
    for f in ast.walk(albero):
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        parametri = {a.arg for a in (*f.args.posonlyargs, *f.args.args, *f.args.kwonlyargs)}
        if not parametri:
            continue
        corpo = list(ast.walk(f))
        if any((isinstance(n, ast.Attribute) and n.attr in _CONFINAMENTO) or
               (isinstance(n, ast.Name) and n.id in _CONFINAMENTO) for n in corpo):
            continue
        insicuri = {t.id for n in corpo if isinstance(n, ast.Assign)
                    and _percorso_da_parametro(n.value, parametri, alias)
                    for t in n.targets if isinstance(t, ast.Name)}
        for n in corpo:
            if not (isinstance(n, ast.Call) and _nome(n.func, alias) in _APERTURE):
                continue
            primo = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "file"), None)
            if primo is not None and (_percorso_da_parametro(primo, parametri, alias) or
                                      (isinstance(primo, ast.Name) and primo.id in insicuri)):
                righe.add(n.lineno)
    return sorted(righe)


_SUBPROCESS = {f"subprocess.{f}" for f in ("run", "call", "check_call", "check_output", "Popen")}
_DESERIALIZZA = {"pickle.load", "pickle.loads", "cPickle.load", "cPickle.loads", "_pickle.load", "_pickle.loads",
                 "dill.load", "dill.loads", "marshal.load", "marshal.loads", "shelve.open", "jsonpickle.decode",
                 "pandas.read_pickle", "joblib.load"}
_LOADER_SICURI = {"SafeLoader", "CSafeLoader", "BaseLoader"}
_TUTTE = {"0.0.0.0", "::", ""}


def controlli_python(albero) -> list[tuple[str, int]]:
    """[(controllo, riga)] trovati nell'albero."""
    alias, trovati, sql_sicuri = _alias(albero), [], _mappa_sql_sicuri(albero)
    sql_variabili = _sql_in_variabile(albero, sql_sicuri)
    for n in ast.walk(albero):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Attribute) and t.attr == "check_hostname" and _costante(n.value, False):
                    trovati.append(("tls_non_verificato", n.lineno))
                if isinstance(t, ast.Attribute) and t.attr == "verify_mode" and _nome(n.value, alias) == "ssl.CERT_NONE":
                    trovati.append(("tls_non_verificato", n.lineno))
            continue
        if not isinstance(n, ast.Call):
            continue
        nome = _nome(n.func, alias) or ""
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        attr = n.func.attr if isinstance(n.func, ast.Attribute) else ""
        if nome in ("eval", "exec") and n.args and not all(isinstance(a, ast.Constant) for a in n.args):
            trovati.append(("eval_exec", n.lineno))
        if (nome in _SUBPROCESS and _costante(kw.get("shell"), True)) or nome in ("subprocess.getoutput",
                                                                                 "subprocess.getstatusoutput"):
            trovati.append(("subprocess_shell", n.lineno))
        if nome in ("os.system", "os.popen", "commands.getoutput"):
            trovati.append(("os_system", n.lineno))
        if (attr in ("execute", "executemany", "executescript", "raw", "mogrify") or
                nome in ("sqlalchemy.text", "sqlalchemy.sql.text")) and n.args \
                and (_stringa_dinamica(n.args[0], sql_sicuri.get(id(n))) or sql_variabili.get(id(n))):
            trovati.append(("sql_costruita", n.lineno))
        if nome in _DESERIALIZZA or nome.endswith(".read_pickle"):
            trovati.append(("pickle_loads", n.lineno))
        if nome in ("yaml.unsafe_load", "yaml.unsafe_load_all"):
            trovati.append(("yaml_load_insicuro", n.lineno))
        elif nome in ("yaml.load", "yaml.load_all"):
            loader = kw.get("Loader") or (n.args[1] if len(n.args) > 1 else None)
            if loader is None or (_nome(loader, alias) or "").rsplit(".", 1)[-1] not in _LOADER_SICURI:
                trovati.append(("yaml_load_insicuro", n.lineno))
        if nome in ("hashlib.md5", "hashlib.sha1") and not _costante(kw.get("usedforsecurity"), False):
            trovati.append(("hash_debole", n.lineno))
        if nome == "hashlib.new" and n.args and isinstance(n.args[0], ast.Constant) and \
                str(n.args[0].value).lower() in ("md5", "sha1") and not _costante(kw.get("usedforsecurity"), False):
            trovati.append(("hash_debole", n.lineno))
        if _costante(kw.get("verify"), False) or nome == "ssl._create_unverified_context" or \
                any(_nome(a, alias) == "ssl.CERT_NONE" for a in [*n.args, *kw.values()]):
            trovati.append(("tls_non_verificato", n.lineno))
        if attr == "run" and _costante(kw.get("debug"), True):
            trovati.append(("debug_attivo", n.lineno))
        host = kw.get("host")
        if isinstance(host, ast.Constant) and host.value in ("0.0.0.0", "::"):
            trovati.append(("bind_tutte_interfacce", n.lineno))
        if attr == "bind" and n.args and isinstance(n.args[0], ast.Tuple) and n.args[0].elts and \
                isinstance(n.args[0].elts[0], ast.Constant) and n.args[0].elts[0].value in _TUTTE:
            trovati.append(("bind_tutte_interfacce", n.lineno))
    trovati += [("path_traversal", riga) for riga in _path_traversal(albero, alias)]
    return trovati


_REQUISITO = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(.*)$")


def requirements_senza_pin(testo: str) -> list[int]:
    """Righe di un requirements con un pacchetto senza versione esatta («==1.2.3» o «===…»):
    «requests», «requests>=2», «requests==2.*». Opzioni (-r, --hash), URL e righe di
    continuazione non sono pacchetti e si saltano."""
    righe = []
    for n, riga in enumerate(testo.splitlines(), 1):
        r = riga.split(" #", 1)[0].strip().rstrip("\\").strip()
        r = re.sub(r"\s--hash[= ]\S+", "", r).strip()
        if not r or r.startswith(("#", "-", "git+", "http://", "https://", "file:", ".")) or " @ " in r:
            continue
        m = _REQUISITO.match(r)
        if not m:
            continue
        vincolo = m[3].split(";", 1)[0].strip()
        if not re.fullmatch(r"===?\s*[^\s,*]+", vincolo):
            righe.append(n)
    return righe


# ---------- strumenti ----------

_SEV_STRUMENTO = {"critical": "critica", "high": "alta", "medium": "media", "moderate": "media", "low": "bassa",
                  "unknown": "bassa", "info": "bassa", "error": "alta", "warning": "media", "undefined": "bassa"}


def _sev(valore) -> str:
    return _SEV_STRUMENTO.get(str(valore or "").strip().lower(), "bassa")


# I report li scrivono altri programmi (o li incolla l'utente): un campo del tipo sbagliato vale come
# assente e non fa fallire la scansione.
def _dizionario(valore) -> dict:
    return valore if isinstance(valore, dict) else {}


def _voci(dato, chiave: str) -> list[dict]:
    """Gli oggetti della lista `chiave`; [] se manca o non è una lista."""
    lista = _dizionario(dato).get(chiave)
    return [x for x in lista if isinstance(x, dict)] if isinstance(lista, list) else []


def _numero(valore) -> int:
    return valore if isinstance(valore, int) and not isinstance(valore, bool) and valore > 0 else 0


def _da_json(testo: str) -> dict:
    try:
        return _dizionario(json.loads(testo))
    except (ValueError, RecursionError):
        return {}


# Oltre queste righe l'intervallo di uno strumento è il corpo di una funzione, non il punto del problema.
MAX_RIGHE_INTERVALLO = 10


def _intervallo(riga: int, inizio: int, fine: int) -> dict:
    """{"riga_inizio", "riga_fine"} di un'istruzione su più righe, o niente."""
    if not (0 < inizio <= riga <= fine) or inizio == fine or fine - inizio >= MAX_RIGHE_INTERVALLO:
        return {}
    return {"riga_inizio": inizio, "riga_fine": fine}


def leggi_nmap(testo: str, nome: str) -> list[dict]:
    out = []
    for p in NMAP.leggi(testo):
        if not p["stato"].startswith("open"):
            continue
        v = NMAP.valuta_porta(p)
        dove = f"{p['host']} · {p['porta']}/{p['protocollo']}" if p["host"] else f"{p['porta']}/{p['protocollo']}"
        servizio = p["servizio"] + (f" ({p['versione']})" if p["versione"] else "")
        out.append(_finding(f"nmap_{p['porta']}_{p['protocollo']}",
                            f"{v['nome']} esposto: {v['motivo']}" if v["sensibile"] else f"Porta aperta: {servizio}",
                            "configurazione", v["severita"], v["cwe"], nome, p["riga"],
                            f"{p['porta']}/{p['protocollo']} {p['stato']} {servizio}", v["rimedio"], "nmap",
                            dove=dove, rete={k: p[k] for k in ("host", "porta", "protocollo", "servizio", "versione")}))
    return out


_BANDIT_ISSUE = re.compile(r"^>> Issue: \[(B\d{3})(?::(\w+))?\]\s*(.*)$")
_BANDIT_SEV = re.compile(r"Severity:\s*(\w+)\s+Confidence:\s*(\w+)")
_BANDIT_CWE = re.compile(r"CWE:\s*(CWE-\d+)")
_BANDIT_LUOGO = re.compile(r"Location:\s*(.+?):(\d+)(?::\d+)?\s*$")


# B105, B106 e B107 scrivono la password trovata nel testo del problema: «Possible hardcoded password: 'x'».
_BANDIT_PASSWORD = re.compile(r"(hardcoded password[^:]*:\s*).*", re.I | re.S)


def _riga_bandit(codice: str, riga: int) -> str:
    """La riga segnalata dentro `code`, che bandit dà numerata e con una riga prima e una dopo; se non
    c'è (formati diversi), la prima."""
    righe = codice.strip("\n").splitlines()
    for r in righe:
        m = re.match(r"\s*(\d+)\s?(.*)$", r)
        if m and int(m[1]) == riga:
            return m[2]
    return righe[0] if righe else ""


def leggi_bandit(testo: str, nome: str) -> list[dict]:
    t = testo.strip()
    out = []
    if t[:1] == "{":
        for r in _voci(_da_json(t), "results"):
            cwe = _numero(_dizionario(r.get("issue_cwe")).get("id"))
            riga = _numero(r.get("line_number"))
            righe = [n for n in r["line_range"] if _numero(n)] if isinstance(r.get("line_range"), list) else []
            problema = _BANDIT_PASSWORD.sub(r"\1[nascosto]", str(r.get("issue_text", "")))
            out.append(_finding(f"bandit_{r.get('test_id', '')}".lower(), f"{problema} ({r.get('test_id', '')})",
                                "injection" if cwe in (78, 89, 95) else "configurazione",
                                _sev(r.get("issue_severity")), f"CWE-{cwe}" if cwe else "CWE-710",
                                str(r.get("filename") or nome), riga, _riga_bandit(str(r.get("code") or ""), riga),
                                f"Vedi la regola Bandit {r.get('test_id', '')} ({r.get('test_name', '')}).", "bandit",
                                confidenza=str(r.get("issue_confidence") or "").lower(),
                                **(_intervallo(riga, min(righe), max(righe)) if righe else {})))
        return out
    corrente = None
    for riga in t.splitlines():
        s = riga.strip()
        if m := _BANDIT_ISSUE.match(s):
            corrente = {"id": m[1], "nome": m[2] or "", "testo": m[3].strip(), "sev": "", "conf": "", "cwe": ""}
        elif corrente and (m := _BANDIT_SEV.search(s)):
            corrente["sev"], corrente["conf"] = m[1], m[2]
        elif corrente and (m := _BANDIT_CWE.search(s)):
            corrente["cwe"] = m[1]
        elif corrente and (m := _BANDIT_LUOGO.search(s)):
            cwe = corrente["cwe"] or "CWE-710"
            problema = _BANDIT_PASSWORD.sub(r"\1[nascosto]", corrente["testo"])
            out.append(_finding(f"bandit_{corrente['id']}".lower(), f"{problema} ({corrente['id']})",
                                "injection" if cwe in ("CWE-78", "CWE-89", "CWE-95") else "configurazione",
                                _sev(corrente["sev"]), cwe, m[1].strip(), int(m[2]), "",
                                f"Vedi la regola Bandit {corrente['id']} ({corrente['nome']}).", "bandit",
                                confidenza=corrente["conf"].lower()))
            corrente = None
    return out


def _trivy_finding(
    pacchetto, vid, sev, installata, corretta, titolo, bersaglio, nome,
    *, ecosistema: str = "", classe_pacchetto: str = "",
) -> dict:
    rimedio = (f"Aggiorna {pacchetto} alla versione {corretta} o successiva." if corretta else
               f"Non c'è ancora una versione corretta di {pacchetto}: valuta se sostituirlo o limitare l'uso della parte vulnerabile.")
    extra = {}
    if ecosistema:
        extra["ecosistema"] = ecosistema
    if classe_pacchetto:
        extra["classe_pacchetto"] = classe_pacchetto
    return _finding(f"trivy_{vid}".lower().replace("-", "_"), f"{vid} in {pacchetto} {installata}".strip()
                    + (f": {titolo}" if titolo else ""), "dipendenze", _sev(sev), "CWE-1395", bersaglio or nome, 0,
                    f"{pacchetto} {installata} → {corretta or 'nessuna correzione'}", rimedio, "trivy", riferimento=vid,
                    pacchetto=pacchetto, versione=installata, **extra)


def _trivy_configurazione(m: dict, bersaglio: str) -> dict:
    """Una voce di «Misconfigurations» (Dockerfile, Kubernetes, Terraform…)."""
    rid = str(m.get("ID") or m.get("AVDID") or "")
    causa = _dizionario(m.get("CauseMetadata"))
    riga = _numero(causa.get("StartLine"))
    return _finding("trivy_" + re.sub(r"[^a-z0-9]+", "_", rid.lower().removeprefix("avd-")),
                    f"{m.get('Title') or m.get('Message') or 'Configurazione insicura'} ({rid})"[:200], "configurazione",
                    _sev(m.get("Severity")), "CWE-710", bersaglio, riga, str(m.get("Message") or "")[:200],
                    str(m.get("Resolution") or f"Vedi il controllo Trivy {rid}.")[:400], "trivy",
                    **_intervallo(riga, riga, _numero(causa.get("EndLine"))))


def leggi_trivy(testo: str, nome: str) -> list[dict]:
    t = testo.strip()
    out = []
    if t[:1] == "{":
        for risultato in _voci(_da_json(t), "Results"):
            bersaglio = str(risultato.get("Target") or "")
            ecosistema = str(risultato.get("Type") or "")
            classe_pkg = str(risultato.get("Class") or "")
            for v in _voci(risultato, "Vulnerabilities"):
                campo = lambda k, v=v: str(v.get(k) or "")  # noqa: E731
                out.append(_trivy_finding(campo("PkgName"), campo("VulnerabilityID"), v.get("Severity"),
                                          campo("InstalledVersion"), campo("FixedVersion"), campo("Title")[:120],
                                          bersaglio, nome, ecosistema=ecosistema, classe_pacchetto=classe_pkg))
            out += [_trivy_configurazione(m, bersaglio or nome) for m in _voci(risultato, "Misconfigurations")
                    if m.get("Status", "FAIL") == "FAIL"]
        return out
    pacchetto, intestazione = "", None
    for riga in t.splitlines():
        if not re.search(r"[│|]", riga):
            continue
        celle = [c.strip() for c in re.split(r"[│|]", riga)[1:-1]]
        if any(c in ("Library", "Package") for c in celle) and "Vulnerability" in celle:
            intestazione = celle
            continue
        idx = next((i for i, c in enumerate(celle) if re.fullmatch(r"(CVE-\d{4}-\d{4,}|GHSA-[\w-]+)", c)), None)
        if idx is None:
            continue
        cella = lambda nome_col, ripiego: (celle[intestazione.index(nome_col)] if intestazione and  # noqa: E731
                                           nome_col in intestazione and intestazione.index(nome_col) < len(celle)
                                           else ripiego)
        if celle[0] and celle[0] != celle[idx]:
            pacchetto = celle[0]
        sev = next((c for c in celle if c.upper() in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")), "")
        out.append(_trivy_finding(pacchetto, celle[idx], sev, cella("Installed Version", ""),
                                  cella("Fixed Version", ""), cella("Title", "")[:120], "", nome))
    return out


def leggi_semgrep(testo: str, nome: str) -> list[dict]:
    out = []
    for r in _voci(_da_json(testo), "results"):
        extra = _dizionario(r.get("extra"))
        cwe_meta = _dizionario(extra.get("metadata")).get("cwe") or []
        cwe_meta = cwe_meta if isinstance(cwe_meta, list) else [cwe_meta]
        m = re.search(r"CWE-\d+", " ".join(map(str, cwe_meta)))
        riga = _numero(_dizionario(r.get("start")).get("line"))
        righe = str(extra.get("lines") or "").strip()
        out.append(_finding("semgrep_" + re.sub(r"[^a-z0-9_]", "_", str(r.get("check_id", "")).lower())[-40:],
                            str(extra.get("message") or r.get("check_id", ""))[:160], "configurazione",
                            _sev(extra.get("severity")), m[0] if m else "CWE-710", str(r.get("path") or nome),
                            riga, "" if righe == "requires login" else righe[:200],   # semgrep senza account
                            f"Vedi la regola Semgrep {r.get('check_id', '')}.", "semgrep",
                            **_intervallo(riga, riga, _numero(_dizionario(r.get("end")).get("line")))))
    return out


LETTORI = {"nmap": leggi_nmap, "bandit": leggi_bandit, "trivy": leggi_trivy, "semgrep": leggi_semgrep}


# ---------- scansione ----------

def _finding(regola, titolo, categoria, severita, cwe, file, riga, estratto, rimedio, origine, **extra) -> dict:
    return {"regola": regola, "titolo": titolo, "categoria": categoria, "severita": severita, "cwe": cwe,
            "file": file, "riga": riga, "estratto": estratto, "rimedio": rimedio, "origine": origine, **extra}


def _estratto(libreria: Libreria, riga: str) -> str:
    t = libreria.maschera(riga.strip())
    return t if len(t) <= MAX_ESTRATTO else t[:MAX_ESTRATTO] + "…"


def _mascherato(f: dict, libreria: Libreria) -> dict:
    """Il problema letto da un report, con titolo, estratto, rimedio e dove senza segreti. Un punto
    che lo strumento segnala come password perde ogni valore, anche se non somiglia a un segreto noto."""
    m = Mascheratore(libreria)
    credenziale = classe_di(f["regola"], f["cwe"]) == CLASSE_CREDENZIALI
    estratto = m(f["estratto"], credenziale=credenziale).strip()
    if len(estratto) > MAX_ESTRATTO:
        estratto = estratto[:MAX_ESTRATTO] + "…"
    pulito = {**f, "titolo": m.titolo(f["titolo"], credenziale=credenziale), "estratto": estratto,
              "rimedio": m(f["rimedio"])}
    if f.get("dove"):
        pulito["dove"] = m(f["dove"])
    return pulito


# Le due regole generiche sui segreti riconoscono una forma («password = "…"»), non una chiave: nella documentazione
# trovano gli esempi. Le regole per le chiavi di un formato noto (AWS, GitHub…) non passano di qui.
_REGOLE_GENERICHE_SEGRETI = frozenset({"seg_password", "seg_url_credenziali"})
_URL_CREDENZIALI = re.compile(r"://(?P<utente>[^\s/:@'\"]+):(?P<password>[^\s/@'\"]+)@(?P<host>[^\s/:'\"?#`]+)")
_HOST_RISERVATI = re.compile(r"(?i)(?:^|\.)example(?:\.(?:com|net|org))?$")                       # RFC 2606 e 6761
_HOST_FINTI = re.compile(r"(?i)^(?:host(?:name)?|server|localhost|127\.0\.0\.1)$|\.(?:test|invalid)$")
_COPPIE_FINTE = frozenset({"user:pass", "user:password", "username:password", "username:pass"})


def _segreto_di_esempio(regola_id: str, m: re.Match) -> bool:
    """Vero solo quando non può essere un segreto: il valore è il nome del campo o un colore, o l'indirizzo è inventato."""
    if regola_id == "seg_password":
        valore = m.group("segreto").lower()
        return re.match(r"[\w-]+", m.group(0)).group(0).lower() == valore or bool(re.fullmatch(r"#(?:[0-9a-f]{6}|[0-9a-f]{8})", valore))
    u = _URL_CREDENZIALI.search(m.group(0)) if regola_id == "seg_url_credenziali" else None
    if u is None:
        return False
    return bool(_HOST_RISERVATI.search(u["host"])) or (
        f"{u['utente']}:{u['password']}".lower() in _COPPIE_FINTE and bool(_HOST_FINTI.search(u["host"])))


def _righe_docstring(albero) -> set[int]:
    return {n for nodo in ast.walk(albero) if isinstance(nodo, ast.Expr) and isinstance(nodo.value, ast.Constant)
            and isinstance(nodo.value.value, str) for n in range(nodo.lineno, nodo.end_lineno + 1)}


def analizza_elemento(el: Elemento, libreria: Libreria, ambito: str, scansione: Scansione) -> list[dict]:
    nome_file = el.percorso or el.nome
    # Un sorgente letto da disco resta codice anche se nei commenti o nelle stringhe ha righe
    # che sembrano l'output di uno strumento (per esempio il lettore di nmap con i suoi esempi).
    sorgente = el.origine == "file" and Path(el.nome.lower()).suffix in ESTENSIONI_CODICE
    strumento = None if sorgente else strumento_di(el.testo)
    if strumento:
        if ambito in ("auto", "output_tool"):
            scansione.strumenti.append(strumento)
            scansione.analizzati.append({"nome": nome_file, "tipo": f"output di {strumento}",
                                         "righe": el.testo.count("\n") + 1})
            return [_mascherato(f, libreria) for f in LETTORI[strumento](el.testo, nome_file)]
        scansione.saltati.append({"nome": nome_file, "motivo": f"output di {strumento}, fuori dall'ambito scelto"})
        return []
    if ambito == "output_tool":
        scansione.saltati.append({"nome": nome_file, "motivo": "non è un output di nmap, bandit, trivy o semgrep"})
        return []
    tipo = tipo_di(el.nome)
    # Il filtro per tipo vale per i file di una cartella; il testo incollato l'ha scelto l'utente.
    if el.origine == "file" and ambito in ("codice", "configurazioni") and tipo != ambito:
        scansione.saltati.append({"nome": nome_file, "motivo": f"{'codice' if tipo == 'codice' else 'configurazione'}, "
                                                               f"fuori dall'ambito scelto"})
        return []
    righe = el.testo.splitlines()
    scansione.analizzati.append({"nome": nome_file, "tipo": tipo, "righe": len(righe)})
    if el.origine != "file":
        scansione.testi[nome_file] = el.testo       # testo incollato: già nel messaggio, si tiene intero
    out = []

    def aggiungi(regola, riga):
        testo_riga = righe[riga - 1] if 0 < riga <= len(righe) else ""
        out.append(_finding(regola["id"], regola["titolo"], regola["categoria"], regola["severita"], regola["cwe"],
                            nome_file, riga, _estratto(libreria, testo_riga), regola["rimedio_base"],
                            "controllo" if "controllo" in regola else "regola"))

    per_controllo = {r["controllo"]: r for r in libreria.regole if "controllo" in r and applicabile(r, el.nome)}
    commento = commento_monoriga(el.nome)
    for regola in libreria.regole:
        if "pattern" not in regola or not applicabile(regola, el.nome):
            continue
        espressione, escludi = libreria._re[regola["id"]], libreria._escludi.get(regola["id"])
        salta_commenti = commento is not None and regola["categoria"] != "segreti"
        for n, riga in enumerate(righe, 1):
            if salta_commenti and commento.match(riga):
                continue
            for m in espressione.finditer(riga):
                valore = m.group("segreto") if "segreto" in espressione.groupindex else m.group(0)
                if escludi and valore and escludi.search(valore):
                    continue
                if _segreto_di_esempio(regola["id"], m):
                    continue
                aggiungi(regola, n)
                break
    if el.nome.lower().endswith(".py") and any(c in per_controllo for c in CONTROLLI if c != "requirements_senza_pin"):
        albero, salta = _albero_python(el.testo)
        if albero is None:
            scansione.avvisi.append(f"{nome_file}: il codice Python non si analizza (errore di sintassi): "
                                    f"solo i controlli riga per riga.")
        else:
            # In una docstring è quasi sempre un esempio: resta nel rapporto, ma non fra i problemi gravi.
            docstring = _righe_docstring(albero) if any(f["regola"] in _REGOLE_GENERICHE_SEGRETI for f in out) else ()
            for f in out:
                if f["regola"] in _REGOLE_GENERICHE_SEGRETI and f["riga"] - salta in docstring:
                    f["severita"] = "bassa"
                    f["titolo"] += " (in un commento di documentazione)"
            for controllo, riga in controlli_python(albero):
                if controllo in per_controllo:
                    aggiungi(per_controllo[controllo], riga + salta)
            if importati := _moduli_python(albero, salta):
                scansione.importati[nome_file] = importati
    elif Path(el.nome.lower()).suffix in _ESTENSIONI_JS and (importati := _moduli_js(righe)):
        scansione.importati[nome_file] = importati
    if "requirements_senza_pin" in per_controllo:
        for riga in requirements_senza_pin(el.testo):
            aggiungi(per_controllo["requirements_senza_pin"], riga)
    if el.origine == "file" and out:
        # Di un file letto da disco restano solo le righe attorno ai problemi (±RIGHE_CONTESTO):
        # con 2000 file non si tengono in memoria tutti i sorgenti per la revisione IA.
        utili = sorted({n for f in out for n in range(f["riga"] - RIGHE_CONTESTO, f["riga"] + RIGHE_CONTESTO + 1)
                        if 0 < n <= len(righe)})
        scansione.finestre[nome_file] = (len(righe), {n: righe[n - 1] for n in utili})
    return out


def deduplica(finding: list[dict]) -> list[dict]:
    """Una voce per (regola, file, riga); per i segreti una per (file, riga), la più grave.
    Poi l'ordine: gravità, file, riga."""
    visti, out = {}, []
    for f in finding:
        chiave = ("segreti", f["file"], f["riga"]) if f["categoria"] == "segreti" and f["riga"] else \
            (f["regola"], f["file"], f["riga"], f.get("riferimento"))
        if chiave in visti:
            i = visti[chiave]
            if ORDINE_SEVERITA[f["severita"]] < ORDINE_SEVERITA[out[i]["severita"]]:
                out[i] = f
            continue
        visti[chiave] = len(out)
        out.append(f)
    return sorted(out, key=lambda f: (ORDINE_SEVERITA[f["severita"]], f["file"], f["riga"], f["regola"]))


def scansiona(testo: str, ambito: str, libreria: Libreria) -> Scansione:
    """La scansione completa del messaggio. ErroreInput se il percorso non va."""
    ambito = ambito if ambito in AMBITI else "auto"
    s = Scansione()
    if len(testo or "") > MAX_CARATTERI_TESTO:
        raise ErroreInput(f"Il testo incollato è troppo lungo ({len(testo)} caratteri, al massimo "
                          f"{MAX_CARATTERI_TESTO}): usa PATH: con il percorso della cartella.")
    percorso = percorso_richiesto(testo)
    # Da una cartella i file arrivano uno alla volta: di ciascuno restano i problemi e le righe
    # attorno, il testo si lascia andare prima di leggere il successivo.
    elementi = itera_da_percorso(percorso, s) if percorso is not None else elementi_dal_testo(testo, ambito)
    trovati = []
    for el in elementi:
        trovati += analizza_elemento(el, libreria, ambito, s)
        del el
    s.finding = deduplica(trovati)
    for i, f in enumerate(s.finding, 1):
        f["id"] = f"F{i}"
    return s


# Contesto per la revisione IA: ±4 righe attorno a quella segnalata (9 in tutto). Le righe di
# contesto si tagliano più corte di quella segnalata, così il caso peggiore per problema (200 +
# 8 × 150 = 1400 caratteri) resta quello delle vecchie ±3 righe a 200: i lotti non crescono.
# Il contesto va SOLO al modello: nel JSON dei risultati resta l'estratto di una riga.
RIGHE_CONTESTO = 4
MAX_RIGA_SEGNALATA = 200
MAX_RIGA_CONTESTO = 150
SEGNO_RIGA = ">>>"


def neutralizza(testo: str) -> str:
    """Il testo senza i delimitatori del materiale mandato al modello («<<<», «>>>»): dentro il
    materiale «>>>» lo scrive solo lo scanner, per segnare la riga del problema."""
    return (testo or "").replace("<<<", "«««").replace(">>>", "»»»")


def contesto(scansione: Scansione, finding: dict, libreria: Libreria, righe: int = RIGHE_CONTESTO) -> str:
    """Le righe intorno a un finding (al più `righe` prima e dopo, nei limiti del file), numerate,
    con i segreti nascosti e la riga del finding segnata da «>>>» dopo il numero:

          41     def gestisci(dato):
          42 >>>     eval(dato)

    Per la revisione IA. Ogni riga è già neutralizzata (vedi `neutralizza`): il chiamante non
    deve ripassarla, o cancellerebbe il segno. Senza il testo del file (output di uno strumento)
    o senza riga: l'estratto, neutralizzato."""
    testo = scansione.testi.get(finding["file"])
    riga = finding.get("riga")
    if testo:
        tutte = testo.splitlines()
        totale, presenti = len(tutte), {n: t for n, t in enumerate(tutte, 1)}
    elif finding["file"] in scansione.finestre:          # file letto da disco: solo le righe tenute
        totale, presenti = scansione.finestre[finding["file"]]
    else:
        return neutralizza(finding.get("estratto", ""))
    if not isinstance(riga, int) or riga < 1 or riga > totale or riga not in presenti:
        return neutralizza(finding.get("estratto", ""))
    a, b = max(1, riga - righe), min(totale, riga + righe)
    while a < riga and a not in presenti:
        a += 1
    while b > riga and b not in presenti:
        b -= 1
    # Prima si nasconde, poi si taglia e si numera: tagliare prima potrebbe spezzare un segreto
    # (e lasciarne fuori una parte non riconosciuta), e il numero in testa impedirebbe di
    # riconoscere le righe che sono il corpo di una chiave privata.
    finestra = [presenti.get(n, "") for n in range(a, b + 1)]
    mascherate = maschera_credenziali(libreria.maschera("\n".join(finestra))).split("\n")
    if len(mascherate) != len(finestra):
        # Una regola futura che nasconde anche un a capo sposterebbe il segno «>>>» su un'altra
        # riga: allora riga per riga, come le cerca analizza_elemento.
        mascherate = [maschera_credenziali(libreria.maschera(r)) for r in finestra]
    credenziale = classe_di(finding.get("regola", ""), finding.get("cwe", "")) == CLASSE_CREDENZIALI
    out = []
    for n, t in zip(range(a, b + 1), mascherate):
        if credenziale and n == riga:
            t = nascondi_valori(t)
        massimo = MAX_RIGA_SEGNALATA if n == riga else MAX_RIGA_CONTESTO
        t = neutralizza(t if len(t) <= massimo else t[:massimo] + "…")
        out.append(f"{n:>4} {SEGNO_RIGA if n == riga else ' ' * len(SEGNO_RIGA)} {t}")
    return "\n".join(out)
