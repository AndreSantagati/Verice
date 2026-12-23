"""
Lanciatore guardato di nmap: l'UNICO punto di Verice che apre di proposito una connessione di rete.

Tutto il resto della sicurezza non si collega mai (il Pentester legge testo incollato, lo Scanner
forza i motori offline, `adattatori_motori.esegui_comando_sicuro` chiude i proxy; il modello è
vincolato al loopback da `locale.py`). Qui no: nmap deve raggiungere il bersaglio. Per questo il
modulo è separato e il guardrail è costruttivo, non permissivo:

- l'argv NON arriva dall'utente né dal modello: lo costruisce `costruisci_argv` da un'AZIONE di un
  menu chiuso più dei dati (bersaglio, porte) già validati. Il modello sceglie l'azione, non i flag;
- il bersaglio dev'essere dentro l'AMBITO autorizzato salvato all'avvio (`Ambito.contiene`); un CIDR
  oltre `MAX_HOST` host è rifiutato, così come gli indirizzi metadata del cloud;
- `_valida_argv` è una seconda difesa prima di `subprocess`: ogni token dev'essere un flag
  dell'allowlist, un suo valore vincolato, o il bersaglio; niente metacaratteri, niente shell;
- sono esclusi di principio gli `--script` fuori da `SCRIPT_AMMESSI` (niente exploit/brute/dos/
  intrusive, e niente «broadcast»/«external», che escono dall'ambito), i flag di evasione (`-f`, decoy `-D`, `--spoof-mac`, `--data*`, `--source-port`) e la
  scansione SYN/raw che richiede privilegi: si usa solo la connect scan non privilegiata.

Il parsing dell'uscita riusa il lettore deterministico già testato (`nmap.py`), su output `-oN`.
"""
import ipaddress
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field

from . import nmap as NMAP

ESEGUIBILE = "nmap"
MAX_HOST = 4096                      # host di un CIDR: oltre, si rifiuta (niente scansioni di massa)
MAX_TIMEOUT = 1800                   # tetto duro sul tempo di un singolo nmap (s)
MAX_PORTE_TOKEN = 400                # lunghezza massima della specifica di porte «-p»
MAX_TOP_PORTS = 65535
# IP che non si scansionano mai, anche se l'utente li mettesse in ambito: metadata del cloud.
VIETATI = frozenset({ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")})

PROFILI = ("rapida", "standard", "approfondita")
# «contatto»: solo una connessione alle porte date, senza -sV né script. Serve a capire che macchina è prima
# di scansionarla sul serio, e a controllare dopo ogni scansione che risponda ancora.
AZIONI = ("scopri_host", "contatto", "porte_comuni", "porte_tutte", "dettaglio_servizio")
# «safe» da solo comprende gli script «broadcast» (sondano tutta la rete locale, fuori dall'ambito) ed
# «external» (mandano indirizzo e versioni del bersaglio a servizi di terzi): letto in script.db di nmap 7.993.
SCRIPT_AMMESSI = "(default or safe) and not (broadcast or external or intrusive)"

# Profilo → (timing nmap, top-ports per «porte_comuni», script NSE permessi, host-timeout in s).
_PROFILO = {
    "rapida":       {"timing": "-T4", "top": 100,  "script": False, "host_timeout": 180},
    "standard":     {"timing": "-T3", "top": 1000, "script": True,  "host_timeout": 600},
    "approfondita": {"timing": "-T3", "top": 2000, "script": True,  "host_timeout": 1200},
}

# Allowlist dei flag che `_valida_argv` accetta. I valori (porte, top-ports, host-timeout, script,
# file d'uscita) sono vincolati a parte. I flag di timing «-T0..-T4» si trattano a parte.
_FLAG_SENZA_VALORE = frozenset({"-sn", "-sT", "-sV", "-sC", "-Pn", "-6", "-n"})
_FLAG_CON_VALORE = frozenset({"-p", "--top-ports", "--host-timeout", "--script", "--max-retries", "-oN"})
_RE_TIMING = re.compile(r"^-T[0-4]$")
_RE_PORTE = re.compile(r"^(?:\d{1,5}(?:-\d{1,5})?)(?:,\d{1,5}(?:-\d{1,5})?)*$|^-$")
_RE_TOP = re.compile(r"^\d{1,5}$")
_RE_HOST_TIMEOUT = re.compile(r"^\d{1,6}(?:ms|s|m|h)?$")
_RE_RETRIES = re.compile(r"^\d{1,2}$")
_CONTROLLO = re.compile(r"[\x00-\x1f\x7f]")
_METACARATTERI = re.compile(r"[;|&`$<>()\s]")
# Nome host (RFC 1123), senza spazi né metacaratteri: etichette separate da punti.
_RE_HOSTNAME = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(?:\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")
# Variabili d'ambiente che passano a nmap: niente token dell'utente. nmap non usa proxy HTTP.
_AMBIENTE_AMMESSO = ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                     "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "HOME", "USERPROFILE")


class ErroreScansione(ValueError):
    """Un bersaglio, un'azione o un comando rifiutati: non è partita nessuna scansione."""


# ---------- ambito autorizzato ----------

@dataclass
class Ambito:
    """L'autorizzazione: le reti e gli host che si possono scansionare, come l'utente li ha scritti."""
    reti: tuple = ()                 # ipaddress.ip_network
    host: tuple = ()                 # nomi host in minuscolo
    grezzo: str = ""

    @classmethod
    def da_testo(cls, testo: str) -> "Ambito":
        """Legge «192.0.2.0/24, 10.0.0.5, host.esempio.local» (virgole/spazi) in reti e host."""
        reti, host = [], []
        pezzi = [p for p in re.split(r"[,\s]+", (testo or "").strip()) if p]
        if not pezzi:
            raise ErroreScansione("ambito autorizzato vuoto: indica almeno un IP, una rete o un host")
        for p in pezzi:
            rete = _come_rete(p)
            if rete is not None:
                if rete.num_addresses == 1 and rete.network_address in VIETATI:
                    raise ErroreScansione(f"indirizzo non scansionabile (metadata): {p[:80]}")
                reti.append(rete)
            elif _RE_HOSTNAME.fullmatch(p):
                host.append(p.lower())
            else:
                raise ErroreScansione(f"voce dell'ambito non valida: {p[:80]}")
        tot = sum(r.num_addresses for r in reti)
        if tot > MAX_HOST:
            raise ErroreScansione(f"ambito troppo ampio: {tot} indirizzi (massimo {MAX_HOST})")
        return cls(reti=tuple(reti), host=tuple(host), grezzo=(testo or "").strip())

    def contiene(self, bersaglio: str) -> bool:
        """Vero se il bersaglio (IP, rete o host) sta dentro l'autorizzazione."""
        rete = _come_rete(bersaglio)
        if rete is not None:
            return any(rete.version == r.version and rete.subnet_of(r) for r in self.reti)
        return bersaglio.lower() in self.host


def _come_rete(testo: str):
    """L'argomento come ip_network (un IP singolo diventa /32 o /128), o None se non è un indirizzo."""
    try:
        return ipaddress.ip_network(testo, strict=False)
    except ValueError:
        return None


def valida_bersaglio(testo: str, ambito: Ambito, *, solo_singolo: bool = False) -> str:
    """Il bersaglio normalizzato se è dentro l'ambito e non è vietato; altrimenti ErroreScansione.

    `solo_singolo`: le azioni sulle porte vogliono un host solo, non una rete."""
    t = (testo or "").strip()
    if not t or _CONTROLLO.search(t) or _METACARATTERI.search(t):
        raise ErroreScansione(f"bersaglio non valido: {t[:80]}")
    rete = _come_rete(t)
    if rete is not None:
        for v in VIETATI:
            if v in rete:
                raise ErroreScansione(f"indirizzo non scansionabile (metadata): {t[:80]}")
        if rete.num_addresses > MAX_HOST:
            raise ErroreScansione(f"rete troppo ampia: {rete.num_addresses} indirizzi (massimo {MAX_HOST})")
        if solo_singolo and rete.num_addresses != 1:
            raise ErroreScansione("questa azione vuole un host singolo, non una rete")
    elif not _RE_HOSTNAME.fullmatch(t):
        raise ErroreScansione(f"bersaglio non valido: {t[:80]}")
    if not ambito.contiene(t):
        raise ErroreScansione(f"bersaglio fuori dall'ambito autorizzato: {t[:80]}")
    return t


# ---------- costruzione e validazione dell'argv ----------

def costruisci_argv(azione: str, bersaglio: str, *, profilo: str = "standard",
                    porte: str | None = None) -> list[str]:
    """argv di nmap per un'azione del menu chiuso. Non valida l'ambito (lo fa `scansiona`)."""
    if azione not in AZIONI:
        raise ErroreScansione(f"azione non ammessa: {str(azione)[:40]}")
    if profilo not in PROFILI:
        raise ErroreScansione(f"profilo non ammesso: {str(profilo)[:40]}")
    pf = _PROFILO[profilo]
    base = [ESEGUIBILE, "-n", "-oN", "-", pf["timing"], "--max-retries", "2",
            "--host-timeout", f"{pf['host_timeout']}s"]
    rete = _come_rete(bersaglio)
    if rete is not None and rete.version == 6:
        base.append("-6")
    if azione == "scopri_host":
        return [*base, "-sn", bersaglio]
    if azione == "porte_comuni":
        return [*base, "-sT", "-sV", "-Pn", "--top-ports", str(pf["top"]), bersaglio]
    if azione == "porte_tutte":
        return [*base, "-sT", "-sV", "-Pn", "-p", "-", bersaglio]
    # contatto, dettaglio_servizio
    spec = (porte or "").strip()
    if not _RE_PORTE.fullmatch(spec) or spec == "-":
        raise ErroreScansione(f"porte non valide per {azione}: {spec[:80]}")
    if azione == "contatto":
        return [*base, "-sT", "-Pn", "-p", spec, bersaglio]
    argv = [*base, "-sT", "-sV", "-Pn", "-p", spec]
    if pf["script"]:
        argv += ["--script", SCRIPT_AMMESSI]
    return [*argv, bersaglio]


def _valida_argv(argv, ambito: Ambito) -> list[str]:
    """Seconda difesa prima di subprocess: ogni token è un flag dell'allowlist, un suo valore
    vincolato, o un bersaglio nell'ambito. Qualunque altra cosa → ErroreScansione (niente parte)."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ErroreScansione("il comando dev'essere una lista non vuota di testi, mai una stringa")
    if argv[0] != ESEGUIBILE:
        raise ErroreScansione(f"programma non ammesso: {argv[0][:80]} (solo {ESEGUIBILE})")
    for a in argv:
        if _CONTROLLO.search(a):
            raise ErroreScansione("caratteri di controllo in un argomento")
    resto, i = argv[1:], 0
    while i < len(resto):
        a = resto[i]
        i += 1
        if a in _FLAG_SENZA_VALORE or _RE_TIMING.fullmatch(a):
            continue
        if a in _FLAG_CON_VALORE:
            if i >= len(resto):
                raise ErroreScansione(f"manca il valore di {a}")
            _valida_valore(a, resto[i])
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise ErroreScansione(f"flag non ammesso: {a[:80]}")
        # Non è un flag: dev'essere il bersaglio, dentro l'ambito.
        valida_bersaglio(a, ambito)
    return list(argv)


def _valida_valore(flag: str, valore: str) -> None:
    if _METACARATTERI.search(valore) and flag != "-oN" and valore != SCRIPT_AMMESSI:
        raise ErroreScansione(f"metacaratteri nel valore di {flag}: {valore[:80]}")
    if flag == "-p":
        if len(valore) > MAX_PORTE_TOKEN or not _RE_PORTE.fullmatch(valore):
            raise ErroreScansione(f"specifica di porte non valida: {valore[:80]}")
    elif flag == "--top-ports":
        if not _RE_TOP.fullmatch(valore) or not 1 <= int(valore) <= MAX_TOP_PORTS:
            raise ErroreScansione(f"valore di --top-ports non valido: {valore[:80]}")
    elif flag == "--host-timeout":
        if not _RE_HOST_TIMEOUT.fullmatch(valore):
            raise ErroreScansione(f"valore di --host-timeout non valido: {valore[:80]}")
    elif flag == "--max-retries":
        if not _RE_RETRIES.fullmatch(valore):
            raise ErroreScansione(f"valore di --max-retries non valido: {valore[:80]}")
    elif flag == "--script":
        if valore != SCRIPT_AMMESSI:
            raise ErroreScansione(f"script non ammessi: {valore[:80]}")
    elif flag == "-oN":
        if valore != "-":
            raise ErroreScansione("l'uscita di nmap va solo su «-» (stdout)")


# ---------- esecuzione ----------

@dataclass
class EsitoScansione:
    stato: str                        # ok | assente | timeout | errore
    codice: int | None = None
    uscita: str = ""
    errori: str = ""
    secondi: float = 0.0
    porte: list = field(default_factory=list)
    comando: list = field(default_factory=list)


def _trova_nmap() -> str | None:
    trovato = shutil.which(ESEGUIBILE)
    if not trovato:
        return None
    if trovato.lower().endswith((".bat", ".cmd", ".ps1", ".vbs", ".wsf")):
        raise ErroreScansione(f"{ESEGUIBILE} risolve a uno script non ammesso: {trovato[:120]}")
    return trovato


def _ambiente() -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in _AMBIENTE_AMMESSO}
    env |= {"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}
    return env


def nmap_presente() -> bool:
    try:
        return _trova_nmap() is not None
    except ErroreScansione:
        return False


def esegui_nmap(argv: list[str], ambito: Ambito, *, timeout_s: float) -> EsitoScansione:
    """Valida l'argv contro l'ambito e lancia nmap. ErroreScansione se il comando non è ammesso (e
    non parte niente); nmap assente, timeout ed errori di sistema tornano nello stato."""
    if not 0 < timeout_s <= MAX_TIMEOUT:
        raise ErroreScansione(f"il tempo massimo dev'essere fra 0 e {MAX_TIMEOUT} secondi")
    argv = _valida_argv(argv, ambito)
    eseguibile = _trova_nmap()
    if eseguibile is None:
        return EsitoScansione("assente", comando=argv)
    inizio = time.monotonic()
    try:
        p = subprocess.run([eseguibile, *argv[1:]], stdin=subprocess.DEVNULL, shell=False,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=_ambiente(), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return EsitoScansione("timeout", secondi=time.monotonic() - inizio, comando=argv)
    except OSError as e:
        return EsitoScansione("errore", errori=f"{type(e).__name__}: {e}",
                              secondi=time.monotonic() - inizio, comando=argv)
    porte = NMAP.leggi(p.stdout or "")
    return EsitoScansione("ok" if p.returncode == 0 else "errore", p.returncode, p.stdout or "",
                          p.stderr or "", time.monotonic() - inizio, porte, argv)


def scansiona(azione: str, bersaglio: str, ambito: Ambito, *, profilo: str = "standard",
              porte: str | None = None, timeout_s: float | None = None) -> EsitoScansione:
    """Punto unico: valida il bersaglio nell'ambito, costruisce l'argv dell'azione, lo rivalida e
    lancia nmap. Le porte lette dall'uscita stanno in `EsitoScansione.porte`."""
    singolo = azione != "scopri_host"
    bersaglio = valida_bersaglio(bersaglio, ambito, solo_singolo=singolo)
    argv = costruisci_argv(azione, bersaglio, profilo=profilo, porte=porte)
    if timeout_s is None:
        timeout_s = min(MAX_TIMEOUT, _PROFILO[profilo]["host_timeout"] + 120)
    return esegui_nmap(argv, ambito, timeout_s=timeout_s)
