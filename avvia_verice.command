#!/usr/bin/env bash
# Verice — doppio clic dal Finder su macOS.
# Passo da bash: funziona anche se avvia_verice.sh ha perso il permesso di esecuzione (zip, copie).
set -euo pipefail
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/avvia_verice.sh" "$@"
