"""
Spegnimento automatico di Verice quando si chiude la sua Finestra App (avvio con `--app=`, vedi __main__).

Due segnali:
1. il processo Chromium avviato da Verice termina: Cmd+Q su macOS; × o Alt+F4 su Windows e Linux, dove chiudere
   l'ultima finestra chiude il browser. __main__ sorveglia il processo e chiama `processo_terminato`;
2. la pagina si chiude: è il pallino rosso × su macOS, dove la finestra sparisce ma il browser resta aperto,
   vuoto, nel Dock. Ogni pagina si registra al caricamento con un identificativo casuale (`apri`, rotta con
   l'header dell'app) e su `pagehide` manda `navigator.sendBeacon` (`chiudi`). Quando non resta nessuna pagina
   aperta parte una grazia di GRAZIA secondi: un ricaricamento (Cmd+R, F5) o un'altra vista che si registra la
   annulla. Scaduta la grazia senza pagine, Verice chiude con garbo (terminate) solo il processo Chromium che ha
   avviato lui e ferma uvicorn; lo scarico dei modelli da Ollama segue come a ogni uscita ordinata.

Spenta finché __main__ non la abilita (`abilita`) e non registra la finestra che ha davvero aperto
(`registra_processo`): mai con --browser, --non-aprire/--no-browser o --resta-aperto, mai se la finestra non
si è aperta (ripiego sul browser predefinito) o era un passaggio a una finestra già aperta. Le pagine si
registrano comunque: una chiusura arrivata dopo l'attivazione trova anche quelle caricate prima.
"""
import logging
import re
import threading

GRAZIA = 3.0                    # secondi: un ricaricamento della pagina ci sta largo
ATTESA_FIGLIO = 3.0             # secondi concessi al browser per chiudersi dopo terminate()
MAX_PAGINE = 64                 # identificativi tenuti: una pagina guasta non fa crescere l'insieme senza fine
ID_PAGINA = re.compile(r"[A-Za-z0-9-]{8,64}")

_log = logging.getLogger(__name__)


def id_valido(v) -> bool:
    return isinstance(v, str) and bool(ID_PAGINA.fullmatch(v))


class Sessione:
    def __init__(self, grazia: float = GRAZIA, timer=threading.Timer, attesa_figlio: float = ATTESA_FIGLIO):
        self.grazia, self.attesa_figlio = grazia, attesa_figlio
        self._timer_di = timer
        self._lock = threading.Lock()
        self._timer = None
        self._spegni = None
        self.pagine: set[str] = set()
        self.processo = None
        self.spenta = False
        self.motivo = ""

    # ---------- configurazione (__main__) ----------

    def abilita(self, spegni) -> None:
        """Permette lo spegnimento automatico: `spegni(motivo)` ferma il server (uvicorn.Server.should_exit)."""
        with self._lock:
            self._spegni = spegni

    def registra_processo(self, processo) -> None:
        """La finestra che Verice ha aperto: da qui la chiusura delle pagine può spegnere Verice."""
        with self._lock:
            if self._spegni is not None:
                self.processo = processo

    @property
    def attiva(self) -> bool:
        return self._spegni is not None and self.processo is not None and not self.spenta

    def stato(self) -> dict:
        with self._lock:
            return {"auto_chiusura": self.attiva, "pagine": len(self.pagine), "in_grazia": self._timer is not None}

    # ---------- segnali della pagina ----------

    def apri(self, pid: str) -> bool:
        """Una pagina caricata (o tornata dalla cache del browser): annulla la grazia in corso."""
        with self._lock:
            if pid in self.pagine or len(self.pagine) < MAX_PAGINE:
                self.pagine.add(pid)
            self._annulla()
            return self.attiva

    def chiudi(self, pid: str) -> bool:
        """Una pagina chiusa. False se l'identificativo non è di una pagina registrata (nessun effetto)."""
        with self._lock:
            if pid not in self.pagine:
                return False
            self.pagine.discard(pid)
            if not self.pagine and self.attiva:
                self._annulla()
                self._timer = self._timer_di(self.grazia, self._scaduta)
                self._timer.daemon = True
                self._timer.start()
            return True

    def _annulla(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _scaduta(self) -> None:
        with self._lock:
            self._timer = None
            if self.pagine or not self.attiva:
                return
        self.spegni("finestra chiusa")

    # ---------- segnale del processo (__main__) ----------

    def processo_terminato(self) -> None:
        if self.attiva:
            self.spegni("finestra chiusa")

    # ---------- spegnimento ----------

    def spegni(self, motivo: str) -> None:
        """Una volta sola: chiude con garbo il browser avviato da Verice se è ancora aperto, poi ferma il server."""
        with self._lock:
            if self.spenta or self._spegni is None:
                return
            self.spenta, self.motivo = True, motivo
            self._annulla()
            processo, spegni = self.processo, self._spegni
        self._termina(processo)
        spegni(motivo)

    def chiudi_finestra(self) -> bool:
        """All'uscita di Verice (Ctrl+C, SIGTERM): chiude il browser che Verice ha aperto e registrato, se è
        ancora aperto. Senza auto-chiusura (--resta-aperto, --browser…) non c'è processo registrato: la finestra
        resta. True se l'ha chiuso; mai un'eccezione."""
        with self._lock:
            processo = self.processo
        return self._termina(processo)

    def _termina(self, processo) -> bool:
        try:
            if processo is not None and processo.poll() is None:
                processo.terminate()
                processo.wait(timeout=self.attesa_figlio)
                return True
        except Exception:  # noqa: BLE001 — un browser che non si chiude non deve tenere acceso Verice
            _log.warning("la finestra non si è chiusa da sola", exc_info=True)
        return False
