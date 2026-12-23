#!/usr/bin/env python3
"""
Installa gli strumenti di sicurezza che Verice usa: bandit, semgrep, trivy e nmap.

    python scripts/installa_strumenti.py            installa quelli che mancano, dopo una domanda
    python scripts/installa_strumenti.py --si       senza domanda
    python scripts/installa_strumenti.py --avvio    come lo chiamano i lanciatori: tace se non serve
                                                    niente o se l'utente ha già detto no, e non
                                                    impedisce mai l'avvio di Verice

- bandit e semgrep: in un ambiente Python loro (semgrep fissa molte librerie, che non devono toccare
  quelle di Verice), a versione fissa e solo da pacchetti già compilati;
- trivy: l'archivio ufficiale di GitHub, controllato con lo SHA-256 scritto qui, più il suo elenco
  delle vulnerabilità (lo Scanner lavora offline);
- nmap: è un programma di sistema. Su Windows si apre l'installatore ufficiale, controllato con lo
  SHA-256; su Linux e macOS si usa il gestore di pacchetti.

Solo libreria standard: gira prima di Verice. È uno script a parte perché l'app non esce in rete.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verice import strumenti as S  # noqa: E402

# Versioni e impronte: si aggiornano insieme. Trivy: trivy_<v>_checksums.txt della release su GitHub.
# nmap: https://nmap.org/dist/sigs/nmap-<v>-setup.exe.digest.txt. Lette il 23/12/2026.
VERSIONI = {"bandit": "1.9.4", "semgrep": "1.190.0", "trivy": "0.77.0", "nmap": "7.993"}
URL_TRIVY = "https://github.com/aquasecurity/trivy/releases/download/v{v}/trivy_{v}_{f}"
FILE_TRIVY = {
    ("Windows", "x86_64"): ("windows-64bit.zip", "a9edb7f1fa8cc1617368dc9012a949448f37e0649f3995028bf15d0915115ceb"),
    ("Linux", "x86_64"): ("Linux-64bit.tar.gz", "c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6"),
    ("Linux", "arm64"): ("Linux-ARM64.tar.gz", "fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595"),
    ("Darwin", "x86_64"): ("macOS-64bit.tar.gz", "80418b41b3371b2013a28d438f6051e0d430ba6619a71efb4bcb423b367fdfd7"),
    ("Darwin", "arm64"): ("macOS-ARM64.tar.gz", "83a0ed9b360e31c07b9bdfed3dadea01136f83fbe3b7f6f57112b2aa033783c5"),
}
URL_NMAP = "https://nmap.org/dist/nmap-{v}-setup.exe"
SHA_NMAP = "22e5928d1738a1b94ffd3643014f52cb87d467dbec4cff9e5f721fe0b3782f1b"
PAGINA_NMAP = "https://nmap.org/download.html"
PACCHETTI_LINUX = (("apt-get", ["install", "-y", "nmap"]), ("dnf", ["install", "-y", "nmap"]),
                   ("zypper", ["--non-interactive", "install", "nmap"]), ("pacman", ["-S", "--noconfirm", "nmap"]),
                   ("apk", ["add", "nmap"]))
MAX_SCARICO = 300 * 1024 * 1024


class ErroreInstallazione(RuntimeError):
    """Uno strumento non si è installato: il messaggio dice perché."""


def _macchina() -> tuple[str, str]:
    m = platform.machine().lower()
    return platform.system(), {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)


def scarica(url: str, sha256: str, destinazione: Path, apri=urllib.request.urlopen) -> Path:
    """Scarica in un file provvisorio; prende il nome vero solo se l'impronta è quella attesa."""
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    provvisorio = destinazione.with_name(destinazione.name + ".parziale")
    impronta, letti = hashlib.sha256(), 0
    try:
        with apri(url, timeout=60) as risposta, open(provvisorio, "wb") as f:
            while blocco := risposta.read(1024 * 1024):
                letti += len(blocco)
                if letti > MAX_SCARICO:
                    raise ErroreInstallazione("file più grande del previsto")
                impronta.update(blocco)
                f.write(blocco)
        if impronta.hexdigest() != sha256:
            raise ErroreInstallazione("l'impronta SHA-256 non corrisponde: file scartato")
        os.replace(provvisorio, destinazione)
    except OSError as e:
        raise ErroreInstallazione(f"scaricamento non riuscito ({type(e).__name__}): controlla la connessione") from e
    finally:
        provvisorio.unlink(missing_ok=True)
    return destinazione


def _lancia(comando: list[str], cosa: str, **kw) -> None:
    try:
        codice = subprocess.run(comando, **kw).returncode
    except OSError as e:
        raise ErroreInstallazione(f"{cosa}: {type(e).__name__}") from e
    if codice:
        raise ErroreInstallazione(f"{cosa}: codice d'uscita {codice}")


def installa_python(nomi: list[str]) -> None:
    """bandit e semgrep, insieme, in <cartella dati>/strumenti/python."""
    venv = S.cartella_strumenti() / "python"
    python = S.cartella_programmi(venv) / ("python.exe" if os.name == "nt" else "python")
    if not python.is_file():
        _lancia([sys.executable, "-m", "venv", "--clear", str(venv)], "ambiente Python non creato")
    _lancia([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary=:all:",
             *(f"{n}=={VERSIONI[n]}" for n in nomi)], "pip non riuscito")


def installa_trivy() -> None:
    voce = FILE_TRIVY.get(_macchina())
    if voce is None:
        raise ErroreInstallazione("nessun pacchetto per questo sistema: vedi https://trivy.dev")
    cartella = S.cartella_strumenti() / "trivy"
    archivio = scarica(URL_TRIVY.format(v=VERSIONI["trivy"], f=voce[0]), voce[1], cartella / voce[0])
    nome = "trivy.exe" if os.name == "nt" else "trivy"
    try:
        # Dall'archivio esce solo il programma, con un nome deciso qui: nessun percorso dell'archivio si usa.
        if archivio.suffix == ".zip":
            with zipfile.ZipFile(archivio) as z, z.open(nome) as da, open(cartella / nome, "wb") as a:
                shutil.copyfileobj(da, a)
        else:
            with tarfile.open(archivio) as t, t.extractfile(nome) as da, open(cartella / nome, "wb") as a:
                shutil.copyfileobj(da, a)
        os.chmod(cartella / nome, 0o755)
    except (OSError, KeyError, zipfile.BadZipFile, tarfile.TarError) as e:
        raise ErroreInstallazione(f"archivio di trivy non leggibile ({type(e).__name__})") from e
    finally:
        archivio.unlink(missing_ok=True)


def scarica_archivio_trivy(programma: str) -> None:
    """L'elenco delle vulnerabilità, nella cache predefinita di trivy: è lì che lo Scanner lo cerca."""
    _lancia([programma, "fs", "--download-db-only", "--no-progress", "--quiet"], "elenco delle vulnerabilità non scaricato")


def installa_nmap() -> None:
    sistema = platform.system()
    if sistema == "Windows":
        setup = scarica(URL_NMAP.format(v=VERSIONI["nmap"]), SHA_NMAP, S.cartella_strumenti() / "nmap-setup.exe")
        print("    Si apre l'installatore ufficiale di nmap: Windows chiede il permesso di amministratore.")
        try:
            # Il percorso passa da una variabile, non dal testo del comando: niente virgolette da indovinare.
            _lancia(["powershell", "-NoProfile", "-Command",
                     "$ErrorActionPreference='Stop'; Start-Process -FilePath $env:VERICE_SETUP -Verb RunAs -Wait"],
                    "installatore di nmap annullato o non riuscito", env={**os.environ, "VERICE_SETUP": str(setup)})
        finally:
            setup.unlink(missing_ok=True)
        return
    if sistema == "Darwin":
        if not shutil.which("brew"):
            raise ErroreInstallazione(f"serve Homebrew, oppure il pacchetto da {PAGINA_NMAP}")
        return _lancia(["brew", "install", "nmap"], "brew non riuscito")
    for gestore, argomenti in PACCHETTI_LINUX:
        if percorso := shutil.which(gestore):
            prefisso = [] if os.geteuid() == 0 else ["sudo"]
            return _lancia([*prefisso, percorso, *argomenti], f"{gestore} non riuscito")
    raise ErroreInstallazione("installa nmap con il gestore di pacchetti della tua distribuzione")


# ---------- che cosa manca, che cosa ha risposto l'utente ----------

def _file_risposta() -> Path:
    return S.cartella_strumenti() / "rifiutati.json"


def rifiutati() -> set[str]:
    try:
        dati = json.loads(_file_risposta().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {n for n in dati if n in S.STRUMENTI} if isinstance(dati, list) else set()


def _ricorda_rifiuto(nomi) -> None:
    try:
        _file_risposta().parent.mkdir(parents=True, exist_ok=True)
        _file_risposta().write_text(json.dumps(sorted(nomi)), encoding="utf-8")
    except OSError:
        pass            # si richiederà al prossimo avvio


def _accetta(mancanti: list[str]) -> bool | None:
    """True o False; None se l'utente non ha risposto (Ctrl+D): si richiede al prossimo avvio."""
    print("\nPer le analisi di sicurezza Verice usa programmi esterni gratuiti. Mancano: " + ", ".join(mancanti) + ".")
    print("Servono la rete e circa 2,5 GB di disco; per nmap il permesso di amministratore.")
    print("Il resto di Verice funziona anche senza.")
    try:
        risposta = input("Li installo adesso? [S/n] ").strip().lower()
    except EOFError:
        return None
    return risposta in ("", "s", "si", "sì", "y", "yes")


def installa(mancanti: list[str]) -> dict[str, str]:
    """Installa ciò che manca; {strumento: motivo} per ciò che non è riuscito. Uno che fallisce non ferma gli altri."""
    falliti = {}
    python = [n for n in mancanti if n in ("bandit", "semgrep")]
    passi = [(python, lambda: installa_python(python))] if python else []
    passi += [([n], f) for n, f in (("trivy", installa_trivy), ("nmap", installa_nmap)) if n in mancanti]
    for nomi, passo in passi:
        print(f"  Installo {' e '.join(nomi)}…", flush=True)
        try:
            passo()
        except (ErroreInstallazione, OSError) as e:
            falliti.update({n: str(e) for n in nomi})
    trovati = S.assicura_nel_path()
    for n in mancanti:
        if not trovati[n]:
            falliti.setdefault(n, "installazione finita, ma il programma non si trova")
    if "trivy" in mancanti and "trivy" not in falliti:
        print("  Scarico l'elenco delle vulnerabilità di trivy…", flush=True)
        try:
            scarica_archivio_trivy(trovati["trivy"])
        except ErroreInstallazione as e:
            print(f"  ⚠ {e}: trivy controllerà solo le configurazioni.")
    return falliti


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Installa gli strumenti di sicurezza usati da Verice.")
    ap.add_argument("--si", action="store_true", help="installa senza chiedere")
    ap.add_argument("--avvio", action="store_true", help="modo dei lanciatori: tace se non serve niente")
    a = ap.parse_args(argv)
    for flusso in (sys.stdout, sys.stderr):
        if hasattr(flusso, "reconfigure"):
            flusso.reconfigure(errors="replace")        # console di Windows senza UTF-8
    trovati = S.assicura_nel_path()
    mancanti = [n for n in S.STRUMENTI if not trovati[n]]
    if a.avvio:
        mancanti = [n for n in mancanti if n not in rifiutati()]
        if not mancanti or not (a.si or sys.stdin.isatty()):
            return 0
    if not mancanti:
        print("Gli strumenti di sicurezza ci sono già tutti: " + ", ".join(S.STRUMENTI) + ".")
        return 0
    if not a.si:
        risposta = _accetta(mancanti)
        if risposta is False:
            _ricorda_rifiuto(rifiutati() | set(mancanti))
            print(f"Va bene. Per installarli più avanti: \"{sys.executable}\" scripts/installa_strumenti.py")
        if not risposta:
            return 0
    falliti = installa(mancanti)
    _ricorda_rifiuto(rifiutati() - set(mancanti))
    for n in mancanti:
        print(f"  {'✗' if n in falliti else '✓'} {n}" + (f": {falliti[n]}" if n in falliti else ""))
    return 0 if a.avvio or not falliti else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInstallazione degli strumenti interrotta.")
        sys.exit(0 if "--avvio" in sys.argv else 130)
