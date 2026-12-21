"""
Vestito «codice»: il modo codice di `codice.py` (Rapida: un candidato verificato e, se
serve, riparato; Approfondita: best-of-N scelto sui test del modello, eseguiti nella sandbox
Docker del banco B) dietro l'interfaccia dei vestiti. Programmatore v2: «Analisi repo» (e
`PATH:`, file allegati o del progetto con una richiesta su codice esistente) va a `repo.py`,
analisi in sola lettura guidata dal grafo di `grafo.py`.

Docker è nel manifest come requisito, ma senza Docker il vestito non si blocca:
scrive il codice e lo dichiara «non verificato», come faceva il modo codice prima
dei vestiti. Per questo il vestito ha un suo `stato()`, che lo scheletro preferisce
al controllo generico di `richiede_docker`.
"""
import threading
import time

from .. import annullato_di, traccia_di
from . import codice, repo

SECONDI_CACHE = 60      # come la cache della sandbox nel server prima dei vestiti


def inizializza(ambiente):
    # Docker fuori dal PATH (Finder su macOS, snap su Linux) lo trova lo scheletro
    # (hardware.trova_docker): il vestito non tocca il PATH del processo.
    return Programmatore()


class Programmatore:
    def __init__(self):
        self._sandbox = (0.0, None)
        self._lock = threading.Lock()

    def _stato_sandbox(self) -> tuple[bool, str]:
        """Demone attivo e immagine della sandbox sul disco (due comandi docker, fino a 16 s):
        si controlla al massimo una volta al minuto."""
        with self._lock:
            quando, valore = self._sandbox
            if valore is None or time.monotonic() - quando > SECONDI_CACHE:
                valore = codice.stato_sandbox()
                self._sandbox = (time.monotonic(), valore)
            return valore

    def stato(self, ambiente: dict) -> dict:
        if not ambiente.get("docker"):
            if codice.esecuzione_locale_attiva():
                return {"stato": "limitato", "motivo": "Docker non è attivo: la verifica userà il processo Python "
                                                       "locale isolato (VERICE_ESECUZIONE_LOCALE=1)."}
            return {"stato": "limitato", "motivo": "Docker non è attivo: il codice verrà scritto ma non eseguito né "
                                                   "verificato. Avvia Docker Desktop per la verifica automatica."}
        pronta, motivo = self._stato_sandbox()
        if not pronta:
            if codice.esecuzione_locale_attiva():
                return {"stato": "limitato", "motivo": f"Docker non pronto ({motivo}): la verifica userà il processo "
                                                       "Python locale isolato (VERICE_ESECUZIONE_LOCALE=1)."}
            return {"stato": "limitato", "motivo": f"L'ambiente di prova isolato non è pronto ({motivo}): il codice "
                                                   "verrà scritto ma non verificato."}
        return {"stato": "pronto", "motivo": ""}

    def esegui(self, contesto):
        fine = None
        # num_ctx vale solo per Ollama: LM Studio e llama-server fissano la finestra al caricamento.
        num_ctx = getattr(contesto, "num_ctx", None) if getattr(contesto.motore, "tipo", None) == "ollama" else None
        # Rapida, Approfondita o Analisi repo: dalle opzioni del messaggio (già filtrate dallo scheletro
        # sul manifest); un valore assente o sconosciuto ricade su Rapida dentro risolvi().
        modalita = (getattr(contesto, "opzioni", None) or {}).get("modalita")
        progetto = getattr(contesto, "progetto", "") or ""
        # Codice esistente (PATH:, 📎, file del progetto) → analisi in sola lettura guidata dal grafo.
        instradamento = repo.instrada(contesto.testo, modalita, progetto, contesto.storia)
        if instradamento is not None:
            eventi = repo.analizza(contesto.motore, contesto.modello, instradamento, contesto.storia,
                                   num_ctx=num_ctx, traccia=traccia_di(contesto), annullato=annullato_di(contesto),
                                   docker=lambda: bool(contesto.docker) and self._stato_sandbox()[0],
                                   progetto=progetto, ttcv=True)
        else:
            verificabile = bool(contesto.docker) and self._stato_sandbox()[0]
            locale_attivo = (not verificabile) and codice.esecuzione_locale_attiva()
            eventi = codice.risolvi(contesto.motore, contesto.modello, contesto.testo, contesto.storia,
                                    modalita=modalita, max_token=max(contesto.max_token, 6144),
                                    docker=verificabile, esecuzione_locale=locale_attivo,
                                    num_ctx=num_ctx, traccia=traccia_di(contesto), progetto=progetto)
        for ev in eventi:
            if ev["tipo"] == "risultato":
                yield {"tipo": "testo", "testo": ev["testo"]}
                dettagli = ev.get("dettagli", {})
                # Avvisi del modello (prompt troncato, risposta tagliata) e della riparazione fallita.
                fine = {"tipo": "fine", "dettagli": dettagli, "avvisi": list(ev.get("avvisi") or []),
                        "num_ctx": dettagli.get("num_ctx")}
                if ev.get("artefatti"):
                    fine["artefatti"] = ev["artefatti"]          # lo scheletro li salva e li fa scaricare
            else:
                yield ev
        if fine is not None:
            yield fine
