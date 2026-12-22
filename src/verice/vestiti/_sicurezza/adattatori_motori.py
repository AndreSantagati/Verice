"""
Adattatori dei motori di sicurezza: da ciascuno alla forma comune di `grafo_fatti.Rilievo`.

Due strade, stessi lettori (`vuln_scanner/motore_scan.py`, uno per strumento):
- **report già pronti**, incollati o trovati nella cartella: `da_bandit_json`, `da_semgrep_json`,
  `da_trivy_json`, `da_nmap`, `da_http`, e `da_finding` per i problemi già letti dallo scanner;
- **esecuzione locale** di bandit, semgrep e trivy (`esegui_motore`), solo se l'utente la chiede con
  la riga `MOTORI:` (`leggi_direttiva`). nmap non si esegue mai QUI: aprirebbe connessioni, e questo
  comando sicuro le vieta. L'unico punto che lancia nmap verso un bersaglio è `scansione_rete.py`
  (vestito `recon_attivo`), separato e con il suo guardrail.

`esegui_comando_sicuro` è l'unico punto che lancia un processo. Le difese:
- argv è una lista, mai una shell; eseguibile, sottocomando, opzioni e valori da un elenco chiuso;
- i percorsi restano nella radice analizzata (o nella cartella neutra da cui si parte);
- le opzioni offline ci sono sempre, e chi le contraddice è rifiutato;
- l'ambiente del processo è ricostruito da pochi nomi ammessi: niente token dell'utente né
  `TRIVY_SERVER`, e i proxy puntano a una porta locale chiusa, così anche un'uscita HTTP non
  prevista fallisce. È una seconda difesa, non un firewall: un programma che ignora i proxy
  potrebbe ancora aprire una connessione.
- si parte da una cartella vuota e temporanea: nel progetto analizzato un `trivy.yaml` o un
  `.bandit` potrebbero cambiare le opzioni (per esempio far scrivere un file).

Un motore assente, lento o rotto non è un errore: si dice, e il resto della scansione va avanti.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..pentester import evidenze as EV
from ..vuln_scanner import motore_scan as MS
from . import nmap as NMAP
from .grafo_fatti import CLASSE_CREDENZIALI, Mascheratore, Rilievo, classe_di

MOTORI = ("bandit", "semgrep", "trivy")
NATIVO = "verice"
TIMEOUT_VERSIONE = 15
TIMEOUT_MOTORE = {"bandit": 120, "semgrep": 180, "trivy": 180}
MAX_TIMEOUT = 600
MAX_CARATTERI_USCITA = 32 * 1024 * 1024
MAX_MOTIVO = 300
# Che cosa guarda ogni motore: con «Codice» o «Configurazioni» gli altri non servono.
AMBITI = {"bandit": ("auto", "codice"), "semgrep": ("auto", "codice"), "trivy": ("auto", "configurazioni")}
CONFIG_SEMGREP = (".semgrep.yml", ".semgrep.yaml", ".semgrep")


class ErroreComando(ValueError):
    """Un comando rifiutato dal guardrail: non è stato eseguito."""


@dataclass
class EsitoComando:
    stato: str                          # ok | assente | timeout | errore
    codice: int | None = None
    uscita: str = ""
    errori: str = ""
    secondi: float = 0.0


# ---------- guardrail ----------

# Valori ammessi: None = opzione senza valore; un insieme = solo quelli; PERCORSO = un percorso che
# esiste nella radice o nella cartella di partenza; TESTO = libero non-flag; INTERO / DURATA / REGOLE = vincolati.
PERCORSO, TESTO, INTERO, DURATA, REGOLE = "percorso", "testo", "intero", "durata", "regole"
_OPZIONI = {
    "bandit": {"-r": None, "-q": None, "--exit-zero": None, "-f": {"json"}, "--ini": PERCORSO, "-x": TESTO, "-s": REGOLE},
    "semgrep": {"--json": None, "--quiet": None, "--no-git-ignore": None, "--disable-version-check": None,
                "--metrics": {"off"}, "--config": PERCORSO, "--exclude": TESTO, "--timeout": INTERO, "--jobs": INTERO,
                "--max-memory": INTERO},
    "trivy": {"--quiet": None, "--offline-scan": None, "--skip-db-update": None, "--skip-java-db-update": None,
              "--disable-telemetry": None, "--no-progress": None,
              "--format": {"json"}, "--scanners": {"vuln", "misconfig", "vuln,misconfig"}, "--skip-dirs": TESTO,
              "--timeout": DURATA},
}
_SOTTOCOMANDO = {"semgrep": "scan", "trivy": "fs"}
OBBLIGATORIE = {"bandit": (), "semgrep": ("--metrics=off", "--no-git-ignore", "--disable-version-check"),
                "trivy": ("--offline-scan", "--skip-db-update", "--skip-java-db-update")}
_CONTROLLO = re.compile(r"[\x00-\x1f\x7f]")
_METACARATTERI = re.compile(r"[;|&`$<>]")
_PATTERN_VALORE = {
    INTERO: re.compile(r"^\d{1,6}$"),
    DURATA: re.compile(r"^\d{1,6}[smh]?$"),
    REGOLE: re.compile(r"^[A-Za-z0-9_]+(?:,[A-Za-z0-9_]+)*$"),
}
# Variabili che passano al processo: servono a trovare programmi e cartelle di sistema.
# XDG_* e TRIVY_CACHE_DIR sono gestite esplicitamente da `_ambiente`.
_AMBIENTE_AMMESSO = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                     "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
                     "NUMBER_OF_PROCESSORS")
_PROXY_CHIUSO = "http://127.0.0.1:9"       # porta «discard»: nessuno ascolta, la connessione fallisce subito
_SCRIPT_WINDOWS = (".bat", ".cmd", ".ps1", ".vbs", ".wsf")


def _percorso_di_rete(testo) -> bool:
    """Vero per percorsi UNC o dispositivi Windows (\\\\server\\share, //server/share, \\\\?\\..., \\\\.\\...)."""
    t = str(testo or "").strip()
    return len(t) >= 2 and t[0] in ("\\", "/") and t[1] in ("\\", "/")


def _link_verso_rete(p: Path) -> bool:
    """Vero se il percorso è un collegamento simbolico la cui destinazione è un percorso di rete/UNC."""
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


def _trivy_cache_esistente() -> str | None:
    """Restituisce la cache Trivy pre-installata (per non nascondere il DB offline già scaricato), o None."""
    candidati: list[Path] = []
    if explicit := (os.environ.get("TRIVY_CACHE_DIR") or "").strip():
        if not _percorso_di_rete(explicit):
            candidati.append(Path(explicit))
    if xdg := (os.environ.get("XDG_CACHE_HOME") or "").strip():
        if not _percorso_di_rete(xdg):
            candidati.append(Path(xdg) / "trivy")
    try:
        home = Path.home()
    except OSError:
        home = None
    if os.name == "nt":
        if local := (os.environ.get("LOCALAPPDATA") or "").strip():
            if not _percorso_di_rete(local):
                candidati.append(Path(local) / "trivy")
    elif sys.platform == "darwin" and home is not None:
        candidati.append(home / "Library" / "Caches" / "trivy")
    if home is not None:
        candidati.append(home / ".cache" / "trivy")
    for c in candidati:
        try:
            if not _link_verso_rete(c) and c.is_dir() and ((c / "db").is_dir() or (c / "fanal").is_dir() or any(c.iterdir())):
                return str(c.resolve())
        except OSError:
            continue
    return None


def _ambiente(cartella: Path, nome_motore: str = "") -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in _AMBIENTE_AMMESSO}
    for nome in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[nome] = env[nome.lower()] = _PROXY_CHIUSO
    env["NO_PROXY"] = env["no_proxy"] = ""
    cfg, cache, state = cartella / "config", cartella / "cache", cartella / "state"
    for d in (cfg, cache, state):
        d.mkdir(parents=True, exist_ok=True)
    env |= {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file",
            "DO_NOT_TRACK": "1", "NO_COLOR": "1",
            "XDG_CONFIG_HOME": str(cfg), "XDG_CACHE_HOME": str(cache), "XDG_STATE_HOME": str(state),
            "SEMGREP_SEND_METRICS": "off", "SEMGREP_ENABLE_VERSION_CHECK": "0",
            # semgrep scrive impostazioni, cache versione e log nella cartella dell'utente: qui nella temporanea
            "SEMGREP_SETTINGS_FILE": str(cartella / "semgrep_settings.yml"),
            "SEMGREP_LOG_FILE": str(cartella / "semgrep.log"),
            "SEMGREP_VERSION_CACHE_PATH": str(cartella / "semgrep_version"),
            "TRIVY_OFFLINE_SCAN": "true", "TRIVY_SKIP_DB_UPDATE": "true", "TRIVY_SKIP_JAVA_DB_UPDATE": "true",
            "TRIVY_SKIP_CHECK_UPDATE": "true", "TRIVY_SKIP_VERSION_CHECK": "true",
            "TRIVY_DISABLE_TELEMETRY": "true", "TRIVY_NO_PROGRESS": "true"}
    if nome_motore == "trivy":
        # Preserva il DB offline pre-installato se presente; altrimenti isola anche la cache Trivy nella temporanea.
        esistente = _trivy_cache_esistente()
        if esistente is not None:
            env["TRIVY_CACHE_DIR"] = esistente
        else:
            trivy_tmp = cartella / "trivy_cache"
            trivy_tmp.mkdir(parents=True, exist_ok=True)
            env["TRIVY_CACHE_DIR"] = str(trivy_tmp)
    return env


def _dentro(percorso: Path, basi) -> bool:
    return any(percorso == b or percorso.is_relative_to(b) for b in basi)


def _controlla_percorso(valore: str, cwd: Path, basi) -> None:
    if _percorso_di_rete(valore):
        raise ErroreComando(f"percorso di rete o dispositivo non ammesso: {valore[:80]}")
    candidato = cwd / valore
    if _link_verso_rete(candidato):
        raise ErroreComando(f"collegamento verso percorso di rete non ammesso: {valore[:80]}")
    try:
        reale = candidato.resolve()
        if _percorso_di_rete(str(reale)):
            raise ErroreComando(f"percorso di rete o dispositivo non ammesso: {valore[:80]}")
        st = os.stat(reale)
    except ErroreComando:
        raise
    except FileNotFoundError:
        st, reale = None, None
        try:
            reale = candidato.resolve()
        except (OSError, ValueError, RuntimeError):
            reale = None
        if reale is None or not _dentro(reale, basi):
            raise ErroreComando(f"percorso fuori dalla cartella analizzata: {valore[:80]}")
        raise ErroreComando(f"percorso inesistente: {valore[:80]}")
    except (OSError, ValueError, RuntimeError):
        raise ErroreComando(f"percorso non accessibile: {valore[:80]}")
    if not _dentro(reale, basi):
        raise ErroreComando(f"percorso fuori dalla cartella analizzata: {valore[:80]}")
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        raise ErroreComando(f"non è un file normale né una cartella: {valore[:80]}")


def _argv_controllato(argv, cwd: Path, radice: Path) -> list[str]:
    """argv con le opzioni obbligatorie, o ErroreComando."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ErroreComando("il comando dev'essere una lista non vuota di testi, mai una stringa")
    nome, resto = argv[0], argv[1:]
    if nome not in _OPZIONI:
        raise ErroreComando(f"programma non ammesso: {nome[:80]} (solo {', '.join(MOTORI)})")
    for a in argv:
        if _CONTROLLO.search(a):
            raise ErroreComando("caratteri di controllo in un argomento")
        # La radice (e la cartella temporanea) le ha scelte l'utente/sistema e possono contenere «&»
        # (es. «R&D»): senza shell non è un rischio. Tutto il resto non ha motivo di avere metacaratteri.
        ripulito = a.replace(str(radice), "").replace(str(cwd), "")
        if _METACARATTERI.search(ripulito):
            raise ErroreComando(f"metacaratteri in un argomento: {a[:80]}")
    if resto == ["--version"]:
        return list(argv)
    sotto = _SOTTOCOMANDO.get(nome)
    if sotto and (not resto or resto[0] != sotto):
        raise ErroreComando(f"{nome}: ammesso solo «{nome} {sotto}»")
    opzioni, basi = _OPZIONI[nome], (radice, cwd)
    viste, i, resto, solo_posizionali = set(), 0, resto[1:] if sotto else resto, False
    while i < len(resto):
        a = resto[i]
        i += 1
        if solo_posizionali:
            _controlla_percorso(a, cwd, basi)
            continue
        if a == "--":
            solo_posizionali = True
            continue
        if not a.startswith("-"):
            _controlla_percorso(a, cwd, basi)
            continue
        opzione, uguale, valore = a.partition("=")
        if opzione not in opzioni:
            raise ErroreComando(f"{nome}: opzione non ammessa: {opzione[:40]}")
        viste.add(opzione)
        ammessi = opzioni[opzione]
        if ammessi is None:
            if uguale:
                raise ErroreComando(f"{nome}: {opzione} non accetta un valore")
            continue
        if not uguale:
            if i >= len(resto):
                raise ErroreComando(f"{nome}: manca il valore di {opzione}")
            valore = resto[i]
            i += 1
        if not valore or valore.startswith("-"):
            raise ErroreComando(f"{nome}: valore non ammesso per {opzione}: {valore[:80]}")
        if ammessi == PERCORSO:
            _controlla_percorso(valore, cwd, basi)
        elif isinstance(ammessi, str) and ammessi in _PATTERN_VALORE:
            if not _PATTERN_VALORE[ammessi].fullmatch(valore):
                raise ErroreComando(f"{nome}: valore non ammesso per {opzione}: {valore[:80]}")
        elif ammessi != TESTO and valore not in ammessi:
            raise ErroreComando(f"{nome}: valore non ammesso per {opzione}: {valore[:80]}")
    if nome == "bandit" and "--ini" not in viste:
        raise ErroreComando("bandit senza --ini leggerebbe le opzioni da un file .bandit del progetto")
    if nome == "trivy" and (cwd / "trivy.yaml").exists():
        raise ErroreComando("trivy prenderebbe le opzioni dal trivy.yaml della cartella corrente")
    mancanti = [o for o in OBBLIGATORIE[nome] if o.partition("=")[0] not in viste]
    return [nome, *([sotto] if sotto else []), *mancanti, *argv[2 if sotto else 1:]]


def _trova_eseguibile(nome: str, radice: Path) -> str | None:
    trovato = shutil.which(nome)
    if not trovato:
        return None
    if _percorso_di_rete(trovato) or _link_verso_rete(Path(trovato)):
        raise ErroreComando(f"{nome} punta a un percorso di rete non ammesso")
    if trovato.lower().endswith(_SCRIPT_WINDOWS):
        # Su Windows .bat/.cmd/.ps1 passano da interpreti che reinterpretano gli argomenti.
        raise ErroreComando(f"{nome} è uno script non ammesso ({Path(trovato).suffix}): non si lancia")
    candidati = [Path(os.path.abspath(trovato))]
    try:
        candidati.append(Path(trovato).resolve())
    except OSError:
        pass
    if any(_dentro(p, (radice,)) for p in candidati):
        raise ErroreComando(f"{nome} sta dentro la cartella analizzata: un progetto non può fornire il programma che lo controlla")
    return trovato


def esegui_comando_sicuro(argv: list[str], cwd, timeout_s: float, *, radice=None) -> EsitoComando:
    """Lancia bandit, semgrep o trivy con argv chiuso. ErroreComando se il comando non è ammesso (e non
    parte niente); programma assente, timeout ed errori di sistema tornano nello stato.

    `radice`: la cartella analizzata, se diversa da `cwd`: i percorsi devono stare in una delle due."""
    if _percorso_di_rete(cwd) or (radice is not None and _percorso_di_rete(radice)):
        raise ErroreComando("percorso di rete o dispositivo non ammesso")
    cwd_p = Path(cwd)
    radice_p = Path(radice) if radice is not None else cwd_p
    if _link_verso_rete(cwd_p) or _link_verso_rete(radice_p):
        raise ErroreComando("collegamento verso percorso di rete non ammesso")
    cwd = cwd_p.resolve()
    radice = radice_p.resolve()
    if _percorso_di_rete(str(cwd)) or _percorso_di_rete(str(radice)):
        raise ErroreComando("percorso di rete o dispositivo non ammesso")
    if not cwd.is_dir():
        raise ErroreComando("la cartella di partenza non esiste")
    if not 0 < timeout_s <= MAX_TIMEOUT:
        raise ErroreComando(f"il tempo massimo dev'essere fra 0 e {MAX_TIMEOUT} secondi")
    argv = _argv_controllato(argv, cwd, radice)
    eseguibile = _trova_eseguibile(argv[0], radice)
    if eseguibile is None:
        return EsitoComando("assente")
    inizio = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="verice-env-") as env_dir:
        try:
            p = subprocess.run([eseguibile, *argv[1:]], cwd=str(cwd), env=_ambiente(Path(env_dir).resolve(), argv[0]),
                               stdin=subprocess.DEVNULL, shell=False, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return EsitoComando("timeout", secondi=time.monotonic() - inizio)
        except OSError as e:
            return EsitoComando("errore", errori=f"{type(e).__name__}: {e}", secondi=time.monotonic() - inizio)
    return EsitoComando("ok" if p.returncode == 0 else "errore", p.returncode, p.stdout or "", p.stderr or "",
                        time.monotonic() - inizio)


# ---------- scoperta e richiesta ----------

def rileva_motori_locali(con_versione: bool = True) -> dict[str, dict]:
    """{nome: {"disponibile", "versione", "motivo"}}. Senza `con_versione` non si lancia niente."""
    out = {}
    with tempfile.TemporaryDirectory(prefix="verice-motori-") as neutra:
        for nome in MOTORI:
            voce = {"disponibile": False, "versione": None, "motivo": "non installato"}
            try:
                if _trova_eseguibile(nome, Path(neutra)):
                    voce.update(disponibile=True, motivo="")
                    if con_versione:
                        voce["versione"] = _versione(nome, Path(neutra))
            except ErroreComando as e:
                voce["motivo"] = str(e)
            out[nome] = voce
    return out


def _versione(nome: str, neutra: Path) -> str | None:
    m = re.search(r"\d+\.\d+(?:\.\d+)?", esegui_comando_sicuro([nome, "--version"], neutra, TIMEOUT_VERSIONE).uscita)
    return m[0] if m else None


_DIRETTIVA = re.compile(r"^[ \t]*MOTORI[ \t]*:[ \t]*([^\n]*?)[ \t]*\r?$")


def leggi_direttiva(testo: str) -> tuple[list[str] | None, str, list[str]]:
    """(motori chiesti, testo senza la riga, nomi sconosciuti). None = riga assente.

    `MOTORI: tutti`, `MOTORI: bandit, trivy` o `MOTORI: nessuno`, in maiuscolo, nella prima riga o
    subito dopo quella del percorso: più sotto è materiale incollato, non una richiesta."""
    righe = (testo or "").split("\n")
    piene = [i for i, r in enumerate(righe) if r.strip()][:2]
    for posto, i in enumerate(piene):
        m = _DIRETTIVA.match(righe[i])
        if not m:
            continue
        if posto == 1:
            try:
                if MS.percorso_richiesto(righe[piene[0]]) is None:
                    break
            except MS.ErroreInput:
                break
        nomi = [n for n in re.split(r"[,;\s]+", m[1].lower()) if n]
        ignoti = [n for n in nomi if n not in (*MOTORI, "tutti", "nessuno")]
        scelti = [n for n in MOTORI if n in nomi or "tutti" in nomi]
        return ([] if "nessuno" in nomi else scelti), "\n".join(righe[:i] + righe[i + 1:]), ignoti
    return None, testo or "", []


# ---------- dai problemi dello scanner alla forma comune ----------

# Nome su PyPI o npm → modulo da importare, quando non coincidono.
_MODULI = {"pyyaml": "yaml", "pillow": "pil", "beautifulsoup4": "bs4", "scikit_learn": "sklearn", "opencv_python": "cv2",
           "pyjwt": "jwt", "python_dateutil": "dateutil", "python_jose": "jose", "pycryptodome": "crypto",
           "mysqlclient": "mysqldb", "psycopg2_binary": "psycopg2", "djangorestframework": "rest_framework"}


def normale(nome: str) -> str:
    """Il nome di un pacchetto o di un modulo per i confronti: minuscolo, «-» e «.» come «_»."""
    n = re.sub(r"[-.]+", "_", (nome or "").strip().lower())
    return _MODULI.get(n, n)


def percorso_canonico(file: str, radice: str | Path | None = None) -> str:
    """Il percorso con «/», relativo alla radice quando ci sta dentro, senza «./» davanti."""
    f = (file or "").replace("\\", "/")
    if radice:
        base = str(radice).replace("\\", "/").rstrip("/")
        if f.startswith(base + "/"):
            f = f[len(base) + 1:]
    while f.startswith("./"):
        f = f[2:]
    return f


def _servizio_web(p: dict) -> bool:
    return "http" in NMAP.nome_servizio(p)


def da_finding(finding: list[dict], radice: str | Path | None = None) -> list[Rilievo]:
    """I problemi di `motore_scan` (nativi e letti dai report) nella forma comune."""
    out = []
    for f in finding:
        origine = f["origine"]
        motore = NATIVO if origine in ("regola", "controllo") else origine
        file = percorso_canonico(f["file"], radice)
        comune = {"motore": motore, "regola": f["regola"], "titolo": f["titolo"], "severita": f["severita"], "cwe": f["cwe"],
                  "classe": classe_di(f["regola"], f["cwe"]), "estratto": f["estratto"], "finding": {**f, "file": file},
                  "tipo_ricevuta": "estratto_file" if motore == NATIVO else f.get("tipo_ricevuta", "output_tool"),
                  "confidenza": {"high": "alta", "low": "bassa"}.get(f.get("confidenza"), "media")}
        if rete := f.get("rete"):
            out.append(_rilievo_rete(f, rete, file, comune))
        elif f.get("riferimento"):
            pacchetto, versione = f.get("pacchetto") or "sconosciuto", f.get("versione") or ""
            meta_dip = {"pacchetto": pacchetto, "versione": versione}
            if f.get("ecosistema"):
                meta_dip["ecosistema"] = str(f["ecosistema"]).strip().lower()
            if f.get("classe_pacchetto"):
                meta_dip["classe_pacchetto"] = str(f["classe_pacchetto"]).strip().lower()
            if file:
                meta_dip["manifest"] = file
            dipendenza = ("dipendenza", f"{pacchetto}@{versione}" if versione else pacchetto, meta_dip)
            out.append(Rilievo(dipendenza[0], dipendenza[1], cve=f["riferimento"], sorgente=file, metadati=dipendenza[2],
                               relazioni=[(("file", file, {}), dipendenza, "usa_dipendenza")], **comune))
        else:
            out.append(Rilievo("file", file, riga=f.get("riga_inizio") or f["riga"],
                               riga_fine=f.get("riga_fine") or f["riga"], **comune))
    return out


def _rilievo_rete(f: dict, rete: dict, file: str, comune: dict) -> Rilievo:
    host = rete["host"] or "host non indicato"
    chiave = f"{host}:{rete['porta']}/{rete['protocollo']}"
    descrizione = f"{rete['servizio']} {rete['versione']}".strip()
    porta = ("porta", chiave, {"porta": rete["porta"], "protocollo": rete["protocollo"], "servizio": rete["servizio"],
                               "versione": rete["versione"], "web": _servizio_web(rete)})
    servizio = ("servizio", f"{descrizione} @ {chiave}", {"servizio": rete["servizio"], "versione": rete["versione"]})
    return Rilievo("porta", chiave, sorgente=file, riga=f["riga"], metadati=porta[2],
                   relazioni=[(("host", host, {}), porta, "espone_servizio"), (porta, servizio, "espone_servizio")], **comune)


def importazioni(importati: dict[str, dict[str, int]]) -> list[Rilievo]:
    """Gli import di ogni file come metadati dell'asset: il correlatore li incrocia con le dipendenze."""
    return [Rilievo("file", percorso_canonico(file), NATIVO, metadati={"importa": moduli})
            for file, moduli in sorted(importati.items())]


def _testo_json(dato) -> str:
    return dato if isinstance(dato, str) else json.dumps(dato)


def da_bandit_json(dato, nome: str = "bandit.json", radice=None) -> list[Rilievo]:
    return da_finding(MS.leggi_bandit(_testo_json(dato), nome), radice) if _testo_json(dato).strip()[:1] == "{" else []


def da_semgrep_json(dato, nome: str = "semgrep.json", radice=None) -> list[Rilievo]:
    return da_finding(MS.leggi_semgrep(_testo_json(dato), nome), radice)


def da_trivy_json(dato, nome: str = "trivy.json", radice=None) -> list[Rilievo]:
    return da_finding(MS.leggi_trivy(_testo_json(dato), nome), radice) if _testo_json(dato).strip()[:1] == "{" else []


def da_nmap(testo: str, nome: str = "nmap.txt") -> list[Rilievo]:
    return da_finding(MS.leggi_nmap(testo, nome))


def da_http(testo: str, nome: str = "http.txt") -> list[Rilievo]:
    """Richieste e risposte HTTP incollate, con il lettore del Penetration Tester. I valori dei cookie
    quel lettore non li conserva."""
    righe = EV.leggi_header(testo)
    if not righe:
        return []
    estratti = [e for e in EV.estrai(testo)["endpoint"] if e["metodo"]][:20]
    bersaglio = f"{estratti[0]['metodo']} {estratti[0]['percorso']}" if estratti else "risposta HTTP"
    out = [Rilievo("endpoint", f"{e['metodo']} {e['percorso']}", "http", metadati={"web": True}) for e in estratti]
    for o in EV.analizza_header(righe)[1]:
        regola = re.sub(r"[^a-z0-9_]", "_", o["id"].lower())
        finding = MS._finding(regola, o["titolo"], "configurazione", o["severita"], o["cwe"], nome, 0, o["dettaglio"], o["rimedio"],
                              "http", dove=bersaglio)
        out.append(Rilievo("endpoint", bersaglio, "http", regola, o["titolo"], o["severita"], o["cwe"], estratto=o["dettaglio"],
                           sorgente=nome, metadati={"web": True}, finding=finding))
    return out


# ---------- esecuzione locale ----------

def _escluso(relativo: str) -> bool:
    return any(p in MS.CARTELLE_SALTATE for p in PurePosixPath(relativo).parts[:-1])


SENZA_ARCHIVIO = re.compile(r"first run|DB error|database error", re.I)
MOTIVO_SENZA_ARCHIVIO = ("solo configurazioni: manca l'archivio delle vulnerabilità, che Verice non scarica; per averlo lancia una "
                         "volta `trivy fs --download-db-only`")


def _argomenti(nome: str, bersaglio: Path, radice: Path, neutra: Path, config: Path | None) -> list[str]:
    saltate = sorted(MS.CARTELLE_SALTATE)
    if nome == "bandit":
        ini = neutra / "bandit.ini"
        ini.write_text("[bandit]\n", encoding="utf-8")
        # B101 (assert) e B403/B404 («hai importato pickle/subprocess») non indicano un problema in un punto.
        argv = ["bandit", "-r", "-q", "-f", "json", "--exit-zero", "--ini", str(ini), "-s", "B101,B403,B404"]
        if not re.search(r"[,*?\[\]]", str(radice)):        # in -x la virgola separa e * ? [ ] sono jolly
            argv += ["-x", ",".join(f"{radice}*{os.sep}{c}{os.sep}*" for c in saltate)]
        return [*argv, "--", str(bersaglio)]
    if nome == "semgrep":
        return ["semgrep", "scan", "--json", "--quiet", "--metrics=off", "--no-git-ignore", "--disable-version-check",
                "--timeout=10", "--jobs=2", "--max-memory=2000", f"--config={config}",
                *(f"--exclude={c}" for c in saltate), "--", str(bersaglio)]
    return ["trivy", "fs", "--offline-scan", "--skip-db-update", "--skip-java-db-update", "--quiet", "--format", "json",
            "--scanners", "vuln,misconfig", *(f"--skip-dirs=**/{c}" for c in saltate), "--", str(bersaglio)]


def _ripulisci_semgrep(dato: dict) -> None:
    """Con regole locali il nome della regola comincia con il percorso del file di configurazione («home.utente.
    progetto.mia-regola»): resta solo il nome."""
    for r in MS._voci(dato, "results"):
        r["check_id"] = str(r.get("check_id") or "").rsplit(".", 1)[-1]


def rileggi_estratto(f: dict, leggi) -> None:
    """Mette nel problema le righe vere del file, rilette da Verice (`leggi(file)` → testo o None):
    la ricevuta vale di più della copia di un altro programma, e semgrep senza account non la dà."""
    inizio, fine = f.get("riga_inizio") or f["riga"], f.get("riga_fine") or f["riga"]
    testo = leggi(f["file"]) if inizio else None
    righe = testo.splitlines() if testo else []
    if 0 < inizio <= len(righe):
        f["estratto"] = "\n".join(righe[inizio - 1:min(fine, inizio + 2)]).strip("\n")
        f["tipo_ricevuta"] = "estratto_file"


def lettore_da_disco(radice: str | Path):
    """`leggi(file)` con le difese di lettura dello scanner; tiene in memoria un file alla volta."""
    ultimo: list = [None, None]

    def leggi(file: str) -> str | None:
        if ultimo[0] != file:
            try:
                ultimo[:] = file, MS.leggi_relativo(radice, file)
            except (OSError, ValueError):
                ultimo[:] = file, None
        return ultimo[1]
    return leggi


def _motivo(esito: EsitoComando, maschera) -> str:
    righe = [r.strip() for r in (esito.errori or esito.uscita).splitlines() if r.strip()]
    return maschera(re.sub(r"\s+", " ", righe[-1]) if righe else f"codice d'uscita {esito.codice}")[:MAX_MOTIVO]


def esegui_motore(nome: str, percorso, *, maschera=None, timeout_s: float | None = None) -> dict:
    """Esegue un motore su un file o una cartella: {"nome", "stato", "versione", "motivo", "secondi", "comando",
    "rilievi"}. Non solleva per colpa del motore: `stato` ∈ ok | assente | saltato | timeout | errore."""
    maschera = maschera or Mascheratore()
    out = {"nome": nome, "stato": "assente", "versione": None, "motivo": "non installato", "secondi": 0.0, "comando": "", "rilievi": []}
    try:
        if _percorso_di_rete(percorso):
            raise ErroreComando("percorso di rete o dispositivo non ammesso")
        p = Path(percorso)
        if _link_verso_rete(p):
            raise ErroreComando("collegamento verso percorso di rete non ammesso")
        st = os.stat(p)
        if stat.S_ISDIR(st.st_mode):
            radice = bersaglio = p.resolve()
        elif stat.S_ISREG(st.st_mode):
            radice = p.absolute().parent.resolve()
            bersaglio = (radice / p.name).resolve()
            if not _dentro(bersaglio, (radice,)):
                raise ErroreComando("collegamento a un file fuori dalla cartella scelta")
        else:
            raise ErroreComando("il percorso non è né un file normale né una cartella")
        if _percorso_di_rete(str(bersaglio)) or _percorso_di_rete(str(radice)):
            raise ErroreComando("percorso di rete o dispositivo non ammesso")
        if _trova_eseguibile(nome, radice) is None:
            return out
        config = None
        if nome == "semgrep":
            config = next((radice / c for c in CONFIG_SEMGREP if (radice / c).exists()), None)
            if config is None:
                return out | {"stato": "saltato", "motivo": "servono regole locali (.semgrep.yml o .semgrep/ nella cartella): "
                                                             "quelle pubbliche andrebbero scaricate"}
        with tempfile.TemporaryDirectory(prefix="verice-motori-") as t:
            neutra = Path(t).resolve()
            out["versione"] = _versione(nome, neutra)
            argv = _argomenti(nome, bersaglio, radice, neutra, config)
            # Nel rapporto il comando senza i percorsi della macchina e senza il lungo elenco degli esclusi.
            visibili = [a for a in argv if not a.startswith(("--exclude=", "--skip-dirs="))]
            if "-x" in visibili:
                del visibili[visibili.index("-x"):visibili.index("-x") + 2]
            out["comando"] = " ".join(visibili).replace(str(radice), "<cartella>").replace(str(neutra), "<temporanea>")
            esito = esegui_comando_sicuro(argv, neutra, timeout_s or TIMEOUT_MOTORE[nome], radice=radice)
            motivo_ok = ""
            if nome == "trivy" and esito.stato == "errore" and SENZA_ARCHIVIO.search(esito.errori):
                ripiego = esegui_comando_sicuro(["misconfig" if a == "vuln,misconfig" else a for a in argv], neutra,
                                                timeout_s or TIMEOUT_MOTORE[nome], radice=radice)
                if ripiego.stato == "ok":
                    esito, motivo_ok = ripiego, MOTIVO_SENZA_ARCHIVIO
                    out["comando"] = out["comando"].replace("vuln,misconfig", "misconfig")
        out["secondi"] = round(esito.secondi, 1)
        if esito.stato != "ok":
            motivi = {"timeout": f"oltre {timeout_s or TIMEOUT_MOTORE[nome]:g} secondi, interrotto", "assente": "non installato"}
            return out | {"stato": esito.stato, "motivo": motivi.get(esito.stato) or _motivo(esito, maschera)}
        if len(esito.uscita) > MAX_CARATTERI_USCITA:
            return out | {"stato": "errore", "motivo": "ha prodotto un risultato troppo grande"}
        dato = MS._da_json(esito.uscita)
        if not dato:
            return out | {"stato": "errore", "motivo": "ha prodotto un risultato non leggibile"}
        if nome == "semgrep":
            _ripulisci_semgrep(dato)
        leggi, finding = lettore_da_disco(radice), []
        for f in MS.LETTORI[nome](json.dumps(dato), ""):
            f["file"] = percorso_canonico(f["file"], radice)
            # I motori seguono regole loro su cartelle e collegamenti: valgono quelle dello scanner.
            if f["file"].startswith("/") or ".." in PurePosixPath(f["file"]).parts or re.match(r"[A-Za-z]:", f["file"]) \
                    or _escluso(f["file"]):
                continue
            if not f.get("riferimento"):
                rileggi_estratto(f, leggi)
            credenziale = classe_di(f["regola"], f["cwe"]) == CLASSE_CREDENZIALI
            finding.append({**f, "titolo": maschera.titolo(f["titolo"], credenziale=credenziale),
                            "estratto": maschera(f["estratto"], credenziale=credenziale),
                            "rimedio": maschera(f["rimedio"])})
        return out | {"stato": "ok", "motivo": motivo_ok, "rilievi": da_finding(finding)}
    except (ErroreComando, OSError) as e:
        return out | {"stato": "errore", "motivo": maschera(str(e))[:MAX_MOTIVO]}
