"""
Vestito «vuln_scanner»: analisi statica locale di codice, configurazioni e output di scanner
(motore deterministico in `motore_scan.py`), con revisione facoltativa del modello locale sui
problemi trovati (`scanner.py`).

Nessun prerequisito oltre al modello (e nemmeno quello con «Solo regole»): niente `stato()`.
Le regole si validano in `inizializza`: un `regole_sicurezza.json` guasto scarta solo questo vestito.

Opzioni per messaggio (manifest, filtrate dallo scheletro): «ambito» auto | codice |
configurazioni | output_tool, «analisi» con_ia | solo_regole.
"""
from .. import traccia_di
from . import motore_scan, scanner


def inizializza(ambiente):
    return VulnScanner(motore_scan.Libreria(motore_scan.carica_regole()))


class VulnScanner:
    def __init__(self, libreria):
        self.libreria = libreria

    def esegui(self, contesto):
        # num_ctx vale solo per Ollama: LM Studio e llama-server fissano la finestra al caricamento.
        num_ctx = getattr(contesto, "num_ctx", None) if getattr(contesto.motore, "tipo", None) == "ollama" else None
        yield from scanner.esegui(contesto.motore, contesto.modello, contesto.testo,
                                  getattr(contesto, "opzioni", None) or {}, self.libreria, num_ctx=num_ctx,
                                  traccia=traccia_di(contesto))
