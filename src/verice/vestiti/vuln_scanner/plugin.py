"""
Vestito «vuln_scanner»: analisi statica locale di codice, configurazioni e output di scanner
(motore deterministico in `motore_scan.py`), con revisione facoltativa del modello locale sui
problemi trovati (`scanner.py`).

Nessun prerequisito oltre al modello (e nemmeno quello con «Solo regole»): niente `stato()`.
Le regole si validano in `inizializza`: un `regole_sicurezza.json` guasto scarta solo questo vestito.

Il grafo dei fatti (`vestiti/_sicurezza/`) è sempre attivo da qui; i motori esterni (bandit, semgrep,
trivy) si usano solo se il messaggio lo chiede con la riga `MOTORI:`.

Opzioni per messaggio (manifest, filtrate dallo scheletro): «ambito» auto | codice |
configurazioni | output_tool, «analisi» con_ia | solo_regole.
"""
from pathlib import Path

from .. import annullato_di, traccia_di
from .._sicurezza import adattatori_motori as AM
from ...artefatti import id_valido
from . import motore_scan, scanner


def inizializza(ambiente):
    return VulnScanner(motore_scan.Libreria(motore_scan.carica_regole()), getattr(ambiente, "cartella_dati", None))


class VulnScanner:
    def __init__(self, libreria, cartella_dati=None):
        self.libreria = libreria
        self.cartella_dati = cartella_dati

    def motori_locali(self) -> list[dict]:
        """Disponibilità locale dei motori deterministici (verice + bandit/semgrep/trivy), offline."""
        rilevati = AM.rileva_motori_locali(con_versione=True)
        voci = [{"nome": AM.NATIVO, "disponibile": True, "versione": None, "nativo": True, "motivo": ""}]
        for nome in AM.MOTORI:
            info_m = rilevati.get(nome) or {}
            voci.append({
                "nome": nome,
                "disponibile": bool(info_m.get("disponibile")),
                "versione": info_m.get("versione") if isinstance(info_m.get("versione"), str) else None,
                "nativo": False,
                "motivo": str(info_m.get("motivo") or ""),
            })
        return voci

    def _percorso_grafo(self, conversazione) -> str | Path:
        """Il database dei fatti sta accanto agli artefatti della conversazione: chi la elimina elimina
        anche quello. Senza una conversazione valida, in memoria."""
        if self.cartella_dati is None or not id_valido(conversazione):
            return ":memory:"
        return Path(self.cartella_dati) / "artefatti" / conversazione / "grafo_fatti.sqlite"

    def esegui(self, contesto):
        # num_ctx vale solo per Ollama: LM Studio e llama-server fissano la finestra al caricamento.
        num_ctx = getattr(contesto, "num_ctx", None) if getattr(contesto.motore, "tipo", None) == "ollama" else None
        yield from scanner.esegui(contesto.motore, contesto.modello, contesto.testo,
                                  getattr(contesto, "opzioni", None) or {}, self.libreria, num_ctx=num_ctx,
                                  traccia=traccia_di(contesto), annullato=annullato_di(contesto),
                                  grafo=self._percorso_grafo(getattr(contesto, "conversazione", None)))
