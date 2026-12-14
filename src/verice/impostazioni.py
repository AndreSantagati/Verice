"""Impostazioni dell'utente: <cartella dati>/impostazioni.json.

Per ora una sola, e spenta per impostazione predefinita: «aggiornamenti_catalogo_attivi», il
consenso a scaricare elenchi pubblici di modelli (catalogo_remoto.py). Un file assente, rotto o
con valori sbagliati vale come i predefiniti: lo spegnimento non dipende dalla salute del file.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

NOME_FILE = "impostazioni.json"
PREDEFINITE = {"aggiornamenti_catalogo_attivi": False}
_log = logging.getLogger(__name__)


class Impostazioni:
    def __init__(self, cartella: Path):
        self.percorso = Path(cartella) / NOME_FILE
        self._lock = threading.Lock()

    def leggi(self) -> dict:
        valori = dict(PREDEFINITE)
        try:
            if self.percorso.stat().st_size > 64 * 1024:
                raise ValueError("file troppo grande")
            dati = json.loads(self.percorso.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return valori
        except (OSError, ValueError) as e:
            _log.warning("%s ignorato (uso i predefiniti): %s", self.percorso, e)
            return valori
        if isinstance(dati, dict):
            for chiave, predefinito in PREDEFINITE.items():
                if isinstance(dati.get(chiave), type(predefinito)):
                    valori[chiave] = dati[chiave]
        return valori

    def aggiorna(self, cambi: dict) -> dict:
        """Solo chiavi note e del tipo giusto (ValueError altrimenti); scrittura atomica."""
        ignote = sorted(set(cambi) - set(PREDEFINITE))
        if ignote:
            raise ValueError(f"impostazioni sconosciute: {', '.join(ignote)}")
        for chiave, valore in cambi.items():
            if not isinstance(valore, type(PREDEFINITE[chiave])):
                raise ValueError(f"«{chiave}» dev'essere {type(PREDEFINITE[chiave]).__name__}")
        with self._lock:
            valori = {**self.leggi(), **cambi}
            self.percorso.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.percorso.parent, prefix=".impostazioni-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(valori, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.percorso)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        return valori

    def catalogo_online(self) -> bool:
        return self.leggi()["aggiornamenti_catalogo_attivi"] is True
