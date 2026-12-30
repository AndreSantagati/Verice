"""User settings persisted atomically at <data_dir>/impostazioni.json.

Defaults:
- `locale`: `"en"` (`"en"` or `"it"` supported);
- `aggiornamenti_catalogo_attivi`: `False` (opt-in online public catalog check);
- `ocr_locale_attivo`: `False` (opt-in local OCR via Ollama Vision or Tesseract on scanned pages);
- `pacchetto_<id>_attivo`: one per optional pack, `True` until the user chooses, so nothing disappears unasked;
- `pacchetti_scelti`: `False` until the user has chosen the packs (the page offers the choice).

Missing, oversized, or malformed files safely fall back to defaults.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from .i18n import DEFAULT_LOCALE, SUPPORTED_LOCALES

NOME_FILE = "impostazioni.json"
PREDEFINITE = {
    "locale": DEFAULT_LOCALE,
    "aggiornamenti_catalogo_attivi": False,
    "ocr_locale_attivo": False,
    "pacchetto_sicurezza_attivo": True,
    "pacchetti_scelti": False,
}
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
                v = dati.get(chiave)
                if chiave == "locale":
                    if isinstance(v, str) and v in SUPPORTED_LOCALES:
                        valori[chiave] = v
                elif isinstance(v, type(predefinito)):
                    valori[chiave] = v
        return valori

    def aggiorna(self, cambi: dict) -> dict:
        """Only known keys with valid types/values are persisted (ValueError otherwise); atomic write."""
        ignote = sorted(set(cambi) - set(PREDEFINITE))
        if ignote:
            raise ValueError(f"impostazioni sconosciute: {', '.join(ignote)}")
        for chiave, valore in cambi.items():
            if chiave == "locale":
                if not isinstance(valore, str) or valore not in SUPPORTED_LOCALES:
                    raise ValueError(f"«locale» must be one of {', '.join(SUPPORTED_LOCALES)}")
            elif not isinstance(valore, type(PREDEFINITE[chiave])):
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

    def locale(self) -> str:
        return self.leggi()["locale"]

    def catalogo_online(self) -> bool:
        return self.leggi()["aggiornamenti_catalogo_attivi"] is True

    def ocr_attivo(self) -> bool:
        return self.leggi()["ocr_locale_attivo"] is True

    def pacchetto_attivo(self, pacchetto: str) -> bool:
        return self.leggi().get(f"pacchetto_{pacchetto}_attivo") is True

    def scegli_pacchetti(self, accesi: set[str], opzionali: tuple[str, ...]) -> dict:
        """The whole choice at once (`--packs`): the optional packs not in `accesi` are switched off."""
        return self.aggiorna({f"pacchetto_{p}_attivo": p in accesi for p in opzionali} | {"pacchetti_scelti": True})
