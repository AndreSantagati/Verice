"""
Garanzie di località: URL dei modelli solo su loopback, dati in una cartella dell'utente.

Il vincolo «solo locale» è scritto qui nel codice invece che affidato alla
configurazione: un URL remoto messo per errore in `config.local.yaml` farebbe
uscire le conversazioni dalla macchina senza che nessuno se ne accorga.
"""
import ipaddress
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

# Solo «localhost» (RFC 6761 lo riserva al loopback). «localhost.localdomain» non è
# riservato e su macOS e Windows non sta in /etc/hosts: lo risolverebbe il DNS della
# rete, magari verso un altro computer (rilievo di Gemini del 4/12).
NOMI_LOCALI = {"localhost"}


class URLNonLocaleError(ValueError):
    """Un URL di modello punta fuori dalla macchina."""


def _caratteri_ammessi(url: str) -> bool:
    """Niente query, frammento, caratteri di controllo, spazi o barre rovesciate.

    Gli URL dei modelli sono basi a cui Verice aggiunge «/api/chat» e simili: con un «#» in
    fondo («http://127.0.0.1:6379/x#») il percorso aggiunto finirebbe nel frammento e la
    richiesta andrebbe a un percorso qualsiasi di un altro servizio locale; con «?» nella query.
    \\r \\n \\t e le barre rovesciate i parser di URL li trattano in modi diversi fra loro."""
    return isinstance(url, str) and not any(c in "?#\\" or ord(c) <= 32 or ord(c) == 127 for c in url)


def e_locale(url: str) -> bool:
    """Vero se l'host dell'URL è la macchina stessa (loopback IPv4/IPv6 o localhost) e l'URL è
    una base pulita: niente query, frammento o caratteri di controllo (vedi _caratteri_ammessi)."""
    if not _caratteri_ammessi(url):
        return False
    try:
        u = urlparse(url)
        host = u.hostname
        u.port                      # una porta non numerica o fuori intervallo solleva ValueError
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or u.username or u.password or u.query or u.fragment:
        return False
    if not host:
        return False
    host = host.lower()
    if host in NOMI_LOCALI:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def verifica_locale(url: str) -> str:
    """Restituisce l'URL, senza «/» finali, se è locale; altrimenti solleva URLNonLocaleError.

    Senza le «/» finali la base si concatena pulita: «http://127.0.0.1:11434/» + «/api/chat»
    darebbe «//api/chat»."""
    if not e_locale(url):
        raise URLNonLocaleError(
            f"URL non locale rifiutato: {url!r}. Verice parla solo con modelli "
            f"sulla stessa macchina (localhost, 127.0.0.1, ::1), con un URL semplice "
            f"(senza «?», «#» o caratteri di controllo)."
        )
    return url.rstrip("/")


def cartella_dati(piattaforma: str | None = None, env: dict | None = None,
                  home: Path | None = None) -> Path:
    """Cartella dei dati dell'utente secondo le convenzioni di ciascun sistema.

    macOS: ~/Library/Application Support/Verice
    Windows: %APPDATA%\\Verice
    Linux e altri: $XDG_DATA_HOME/verice, o ~/.local/share/verice
    La variabile VERICE_DATI ha la precedenza (test, installazioni portabili).
    """
    piattaforma = piattaforma or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()
    if env.get("VERICE_DATI"):
        return Path(env["VERICE_DATI"])
    if piattaforma == "darwin":
        return home / "Library" / "Application Support" / "Verice"
    if piattaforma.startswith("win"):
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / "Verice"
    base = env.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(base) / "verice"
