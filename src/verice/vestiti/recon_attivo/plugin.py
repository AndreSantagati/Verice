"""
Vestito «recon_attivo»: ricognizione di rete autonoma su bersaglio autorizzato.

Unico vestito che si collega: `recon.esegui` guida nmap (via `_sicurezza/scansione_rete.py`). Il
prerequisito è nmap nel PATH: `stato()` lo segnala, così la pagina lo mostra «bloccato» se manca.
"""
from ...strumenti import COME_INSTALLARE
from .. import traccia_di
from .._sicurezza import scansione_rete as SR
from . import recon


def inizializza(ambiente):
    return ReconAttivo()


class ReconAttivo:
    def stato(self, ambiente=None):
        if SR.nmap_presente():
            return {"stato": "pronto", "motivo": ""}
        return {"stato": "bloccato", "motivo": f"nmap non è installato: {COME_INSTALLARE}"}

    def esegui(self, contesto):
        # num_ctx vale solo per Ollama: LM Studio e llama-server fissano la finestra al caricamento.
        num_ctx = getattr(contesto, "num_ctx", None) if getattr(contesto.motore, "tipo", None) == "ollama" else None
        yield from recon.esegui(contesto.motore, contesto.modello, contesto.testo,
                                getattr(contesto, "opzioni", None) or {}, num_ctx=num_ctx,
                                traccia=traccia_di(contesto),
                                conversazione=getattr(contesto, "conversazione", None))
