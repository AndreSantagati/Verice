#!/usr/bin/env bash
# Verice — avvio su macOS e Linux (Ubuntu, Debian, Fedora…).
# Al primo avvio crea l'ambiente Python in .venv; lo aggiorna se cambiano i requisiti.
# Senza rete parte lo stesso, se .venv ha già le dipendenze.
# Opzioni passate a Verice: --porta N, --browser, --non-aprire (o --no-browser), --resta-aperto.
set -euo pipefail

CARTELLA="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$CARTELLA"
SISTEMA="$(uname -s)"

# Lanciato dal Finder (doppio clic su .command) il PATH è minimo: aggiungo Homebrew.
if [ "$SISTEMA" = "Darwin" ]; then
  for d in /opt/homebrew/bin /usr/local/bin; do
    case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
  done
  export PATH
fi

consiglio_python() {
  echo "Serve Python 3.10 o più recente."
  if [ "$SISTEMA" = "Darwin" ]; then
    echo "  Installalo da https://www.python.org/downloads/macos/ oppure con: brew install python"
  elif command -v apt-get >/dev/null 2>&1; then
    echo "  Installalo con: sudo apt install python3 python3-venv"
  elif command -v dnf >/dev/null 2>&1; then
    echo "  Installalo con: sudo dnf install python3"
  else
    echo "  Installalo con il gestore di pacchetti della tua distribuzione."
  fi
}

PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 \
     && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    PY="$c"; break
  fi
done

# Un .venv creato da Windows (Scripts/ invece di bin/) non va toccato: è di un altro sistema.
if [ -d .venv/Scripts ] && [ ! -d .venv/bin ]; then
  echo "La cartella .venv è stata creata da Windows: lì usa avvia_verice.bat."
  echo "Per usare Verice da qui, sposta o cancella .venv e rilancia questo script."
  exit 1
fi

# Un .venv rotto (Python aggiornato o cancellato) va rifatto da capo; uno con un Python sotto la
# 3.10 anche, come fa avvia_verice.bat (Verice usa sintassi della 3.10).
if [ -d .venv ] && ! .venv/bin/python -c 'import sys' >/dev/null 2>&1; then
  echo "L'ambiente Python in .venv non funziona più: lo ricreo."
  rm -rf .venv
elif [ -d .venv ] && ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
  echo "L'ambiente .venv usa un Python troppo vecchio: lo ricreo."
  rm -rf .venv
fi

if [ ! -x .venv/bin/python ]; then
  [ -n "$PY" ] || { consiglio_python; exit 1; }
  # Debian e Ubuntu separano venv/ensurepip dal pacchetto python3.
  if ! "$PY" -c 'import venv, ensurepip' >/dev/null 2>&1; then
    VER="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
    echo "Manca il modulo venv di Python $VER."
    echo "  Su Debian/Ubuntu installalo con: sudo apt install python3-venv"
    echo "  (se non basta: sudo apt install python$VER-venv), poi rilancia questo script."
    exit 1
  fi
  echo "Primo avvio: creo l'ambiente Python in .venv…"
  if ! "$PY" -m venv .venv; then
    rm -rf .venv
    echo "Non sono riuscito a creare .venv. Su Debian/Ubuntu: sudo apt install python3-venv"
    exit 1
  fi
fi

# Dipendenze: reinstallo quando il file dei requisiti cambia (o se manca qualcosa). È
# requirements-verice.txt nella repo di sviluppo, requirements.txt nella repo pubblica.
REQUISITI="requirements-verice.txt"
[ -f "$REQUISITI" ] || REQUISITI="requirements.txt"
TIMBRO=".venv/.requisiti-verice"
IMPRONTA="$(cksum < "$REQUISITI")"
dipendenze_ok() { .venv/bin/python -c 'import fastapi, uvicorn, httpx' >/dev/null 2>&1; }
if [ ! -f "$TIMBRO" ] || [ "$(cat "$TIMBRO")" != "$IMPRONTA" ] || ! dipendenze_ok; then
  echo "Installo le dipendenze di Verice…"
  # Aggiornare pip è un di più: senza rete non deve fermare l'avvio.
  .venv/bin/python -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  if .venv/bin/python -m pip install --quiet -r "$REQUISITI"; then
    printf '%s\n' "$IMPRONTA" > "$TIMBRO"
  elif dipendenze_ok; then
    # Offline (o PyPI irraggiungibile) con .venv già popolata: si parte con quello che c'è e
    # si riprova al prossimo avvio (il timbro non si aggiorna).
    echo "Non riesco a scaricare le dipendenze (sei senza rete?): avvio con quelle già installate."
  else
    echo "Non riesco a installare le dipendenze di Verice: controlla la connessione e rilancia."
    exit 1
  fi
fi

# Strumenti di sicurezza (bandit, semgrep, trivy, nmap): chiede una volta sola, non ferma mai l'avvio.
if [ -f scripts/installa_strumenti.py ]; then
  .venv/bin/python scripts/installa_strumenti.py --avvio || true
fi

cd src
exec ../.venv/bin/python -m verice "$@"
