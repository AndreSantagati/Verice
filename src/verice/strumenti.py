"""
Strumenti di sicurezza esterni (bandit, semgrep, trivy, nmap): dove stanno e come renderli trovabili.

Qui non si scarica niente: l'installazione è di `scripts/installa_strumenti.py`, che i lanciatori
chiamano al primo avvio e che chiede il permesso. Gli strumenti gestiti da Verice stanno nella cartella
dati dell'utente e non nel repository: lo Scanner rifiuta un programma che sta dentro la cartella che
analizza, e chi analizza Verice con Verice resterebbe senza motori.

I lanciatori avviano il Python di .venv senza attivarla, quindi i programmi installati lì non sono nel
PATH; e un terminale aperto prima di installare nmap non ne vede la cartella. `assicura_nel_path` ripara
entrambi i casi aggiungendo le cartelle IN CODA: quello che l'utente ha già nel PATH vince.
"""
import os
import shutil
import sys
from pathlib import Path

from .locale import cartella_dati

STRUMENTI = ("bandit", "semgrep", "trivy", "nmap")
COME_INSTALLARE = "lancia scripts/installa_strumenti.py con il Python di .venv e riavvia Verice"


def cartella_strumenti() -> Path:
    return cartella_dati() / "strumenti"


def cartella_programmi(venv: Path) -> Path:
    """Dove una venv tiene i programmi: Scripts su Windows, bin altrove."""
    return venv / ("Scripts" if os.name == "nt" else "bin")


def _cartelle_nmap() -> list[Path]:
    if os.name == "nt":
        basi = (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"))
        return [Path(b) / "Nmap" for b in basi if b]
    return [Path(p) for p in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")]


def cartelle_note(nome: str) -> list[Path]:
    """Le cartelle in cui cercare uno strumento che non è nel PATH, in ordine di preferenza."""
    if nome == "nmap":
        return _cartelle_nmap()
    base = cartella_strumenti()
    if nome == "trivy":
        return [base / "trivy"]
    return [cartella_programmi(base / "python"), Path(sys.executable).parent]


def assicura_nel_path(which=None) -> dict[str, str | None]:
    """{strumento: percorso o None}, aggiungendo in coda al PATH del processo le cartelle che servono.
    La chiama lo scheletro all'avvio (server.crea_app), come per docker."""
    which = which or shutil.which
    trovati = {}
    for nome in STRUMENTI:
        trovati[nome] = which(nome)
        if trovati[nome]:
            continue
        for cartella in cartelle_note(nome):
            percorso = shutil.which(nome, path=str(cartella))
            # Su Windows `which` guarda anche la cartella corrente: vale solo ciò che sta in quella nota.
            if not percorso or Path(percorso).parent != cartella:
                continue
            voci = os.environ.get("PATH", "").split(os.pathsep)
            if str(cartella) not in voci:
                os.environ["PATH"] = os.pathsep.join([*(v for v in voci if v), str(cartella)])
            trovati[nome] = percorso
            break
    return trovati
