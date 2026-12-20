"""
Lavoro sui modelli mentre il computer è libero: oggi le prove lunghe dopo un download (prove_lunghe.py).

Una coda e un thread. Il thread aspetta che Verice non chiami modelli da ATTESA secondi e che il posto sia
libero, poi lavora un modello alla volta. La precedenza è sempre di chi usa Verice: alla prima chiamata vera
(motori.ATTIVITA) `cedi` chiude subito la connessione, e il modello resta in testa alla coda per riprovare più
tardi. Chi lavora salva ogni prova appena finisce, quindi si riprende da lì.

Il thread nasce quando c'è qualcosa da fare e finisce con la coda: senza lavoro non resta acceso niente.
"""
from __future__ import annotations

import logging
import threading

from .motori import ATTIVITA, Scaricamento

ATTESA = 60.0                   # secondi senza chiamate prima di considerare libero il computer (giudizio)
PASSO = 5.0                     # ogni quanto si ricontrolla
PASSO_OCCUPATO = 20.0           # lo stesso, quando il posto è occupato: il controllo interroga il motore

PRONTO, ASPETTA, TOGLI = "pronto", "aspetta", "togli"
_log = logging.getLogger(__name__)


class Sottofondo:
    """`lavora(modello, controllo, avanza)` fa il lavoro e torna quando ha finito o quando `controllo` è annullato;
    `avanza(testo)` aggiorna lo stato mostrato. `posto(modello)` -> PRONTO, ASPETTA (il motore è spento o lo usa
    un altro programma) o TOGLI (il modello non c'è più)."""

    def __init__(self, lavora, posto, *, attivita=ATTIVITA, attesa: float | None = None, passo: float = PASSO,
                 passo_occupato: float = PASSO_OCCUPATO):
        self._lavora, self._posto, self._attivita = lavora, posto, attivita
        self.attesa = ATTESA if attesa is None else attesa
        self.passo, self.passo_occupato = passo, passo_occupato
        self._lock = threading.Lock()
        self._sveglia = threading.Event()
        self._coda: list[str] = []
        self._thread: threading.Thread | None = None
        self._controllo: Scaricamento | None = None
        self._testo = ""
        self._chiuso = False

    def accoda(self, modelli) -> None:
        with self._lock:
            if self._chiuso:
                return
            self._coda += [m for m in dict.fromkeys(modelli) if m not in self._coda]
            if self._coda and self._thread is None:
                self._thread = threading.Thread(target=self._gira, daemon=True, name="verice-sottofondo")
                self._thread.start()

    def cedi(self) -> None:
        """Interrompe il lavoro in corso, che riproverà quando il computer torna libero."""
        self._attivita.tocca()
        with self._lock:
            controllo = self._controllo
        if controllo is not None:
            controllo.annulla()

    def svuota(self) -> list[str]:
        """«Ferma»: toglie tutto dalla coda e interrompe. Restituisce i modelli tolti."""
        with self._lock:
            tolti, self._coda = self._coda, []
        self._sveglia.set()
        self.cedi()
        return tolti

    def chiudi(self) -> None:
        """All'uscita di Verice: da qui in poi non parte più niente, o un modello tornerebbe in memoria dopo lo
        scarico finale."""
        with self._lock:
            self._chiuso = True
        self.svuota()

    def stato(self) -> dict | None:
        """{"modello", "testo", "corre", "in_coda"} o None se non c'è niente da fare."""
        with self._lock:
            if not self._coda:
                return None
            corre = self._controllo is not None
            return {"modello": self._coda[0], "corre": corre, "in_coda": len(self._coda),
                    "testo": self._testo if corre and self._testo else
                    f"{self._coda[0]}: aspetto che il computer sia libero."}

    def aspetta_fine(self, timeout: float = 5.0) -> bool:
        """Per i test e per l'uscita: vero se il thread è finito."""
        t = self._thread
        if t is not None:
            t.join(timeout)
        return t is None or not t.is_alive()

    # ---------- il thread ----------

    def _avanza(self, testo: str) -> None:
        with self._lock:
            self._testo = testo

    def _gira(self) -> None:
        while True:
            with self._lock:
                self._sveglia.clear()
                if not self._coda:
                    self._thread = None         # sotto il lock: accoda vede un thread vivo o ne crea uno nuovo
                    return
                modello = self._coda[0]
            manca = self.attesa - self._attivita.libera_da()
            if manca > 0:
                self._sveglia.wait(min(self.passo, manca))
                continue
            try:
                posto = self._posto(modello)
            except Exception:  # noqa: BLE001 — il motore può sparire in ogni momento: si riprova
                _log.info("posto in sottofondo non verificato per %s", modello, exc_info=True)
                posto = ASPETTA
            if posto == ASPETTA:
                self._sveglia.wait(self.passo_occupato)
                continue
            if posto == PRONTO and not self._esegui(modello):
                continue
            with self._lock:
                if self._coda and self._coda[0] == modello:
                    self._coda.pop(0)

    def _esegui(self, modello: str) -> bool:
        """Vero se il modello è finito (bene o male), falso se è stato interrotto e va ripreso."""
        controllo = Scaricamento()
        with self._lock:
            if not self._coda or self._coda[0] != modello:
                return False
            self._controllo, self._testo = controllo, ""
        try:
            # Una chiamata vera arrivata fra il controllo e qui non ha trovato niente da fermare.
            if self._attivita.libera_da() < self.attesa:
                return False
            with self._attivita.sottofondo():
                self._lavora(modello, controllo, self._avanza)
            return not controllo.annullato.is_set()
        except Exception:  # noqa: BLE001 — un modello che fallisce non si riprova all'infinito
            _log.warning("lavoro in sottofondo su %s non riuscito", modello, exc_info=True)
            return not controllo.annullato.is_set()
        finally:
            with self._lock:
                self._controllo = None
