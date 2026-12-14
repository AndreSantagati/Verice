"""
Vestito «grc»: il rapporto di valutazione del rischio (`rapporto.py`, Regia 2.1 del
banco A, metodologie in `metodologie/`) dietro il protocollo «lavoro» dei vestiti.

Il protocollo è dello scheletro (endpoint, tetto sull'upload a blocchi, polling della
pagina); qui si traducono solo nomi ed errori, e si scrive il testo di avanzamento che
prima stava nella pagina.

Metodologie (`definizioni.py`): le quattro integrate più quelle dell'utente, che le rotte
/api/grc/metodologie di server.py elencano, creano, aggiornano ed eliminano chiamando i
metodi `metodologie_*` qui sotto. Le rotte /api/grc/metodologie/genera preparano una bozza
con il modello (`generatore.py`); salvandola con `"riferimento": <id della bozza>` il documento
analizzato resta indicizzato accanto alla metodologia (`riferimento.py`).
"""
from .. import ErroreVestito
from . import definizioni as D
from . import generatore as G
from . import rapporto as R
from . import riferimento as RF

CHIAMATE_ATTESE = 80     # banco A, Regia 2.1 su a001: 46-93 chiamate (misurato), budget 160
FINITI = ("completato", "fallito", "annullato")


def inizializza(ambiente):
    return Grc(ambiente)


MODALITA = [
    {"id": "crea", "nome": "Crea documento",
     "descrizione": "Scrive il documento dai tuoi documenti, sezione per sezione, seguendo la metodologia scelta."},
    {"id": "revisiona", "nome": "Revisiona bozza",
     "descrizione": "Carica la tua bozza insieme ai documenti del prodotto: segnala sezioni mancanti, valutazioni "
                    "incoerenti con la matrice e correzioni con le fonti."}]


def _avanzamento(d: dict) -> dict:
    attese = d.get("attese") or CHIAMATE_ATTESE
    if d["stato"] == "conversione":
        testo = f"Converto i documenti… {d.get('fase') or ''}".strip()
    elif d["stato"] == "in_preparazione":
        testo = "Carico i documenti…"
    elif d.get("modalita") == "revisiona":
        testo = f"Il modello sta rivedendo la bozza sezione per sezione: {d['chiamate']} chiamate, ora: {d.get('fase') or 'avvio'}"
    elif d.get("fasi") and attese != CHIAMATE_ATTESE:
        testo = f"Il modello sta scrivendo il documento fase per fase: {d['chiamate']} chiamate, ora: {d.get('fase') or 'avvio'}"
    else:
        testo = (f"Il modello sta scrivendo il rapporto: {d['chiamate']} chiamate (di solito 50-100), "
                 f"ora: {d.get('fase') or 'avvio'}")
    return d | {"finito": d["stato"] in FINITI, "testo_progresso": testo,
                "progresso": min(0.97, d["chiamate"] / attese)}


class Grc:
    def __init__(self, ambiente):
        self.cartella_dati = ambiente.cartella_dati
        self.rapporti = R.Rapporti(ambiente.cartella_dati, ambiente.archivio, **(ambiente.opzioni or {}))

    def opzioni(self) -> dict:
        return {"disponibile": True, "motivo": "",
                "scelte": {"metodologia": self.rapporti.metodologie.scelte(), "modalita": MODALITA}}

    # ---------- metodologie (rotte /api/grc/metodologie) ----------

    @staticmethod
    def _definizioni(funzione, *argomenti):
        try:
            return funzione(*argomenti)
        except D.ErroreDefinizione as e:
            raise ErroreVestito(str(e), e.stato) from e

    def _con_riferimento(self, v: dict) -> dict:
        if v.get("personalizzata"):
            v["riferimento"] = RF.info(self.cartella_dati, v["id"])
        return v

    def metodologie_elenco(self) -> dict:
        e = self.rapporti.metodologie.elenco()
        e["voci"] = [self._con_riferimento(v) for v in e["voci"]]
        return e

    def metodologia_crea(self, dati) -> dict:
        """Con `"riferimento": <id della bozza>` salva anche il documento analizzato, indicizzato."""
        gid = dati.pop("riferimento", None) if isinstance(dati, dict) else None
        rif = None
        if gid is not None:
            try:
                rif = self.rapporti.generatore.riferimento(gid)
            except G.ErroreGenerazione as e:
                raise ErroreVestito(str(e), e.stato) from e
        v = self._definizioni(self.rapporti.metodologie.crea, dati)
        if rif is not None:
            testo, indice, info = rif
            try:
                RF.salva(self.cartella_dati, v["id"], testo, indice, info)
            except OSError as e:
                self._definizioni(self.rapporti.metodologie.elimina, v["id"])
                raise ErroreVestito(f"Metodologia non salvata: il documento di riferimento non si scrive su disco ({e}).",
                                    500) from e
        return self._con_riferimento(v)

    def metodologia_aggiorna(self, mid: str, dati) -> dict:
        if isinstance(dati, dict):
            dati.pop("riferimento", None)          # il documento di riferimento resta quello salvato
        return self._con_riferimento(self._definizioni(self.rapporti.metodologie.aggiorna, mid, dati))

    def metodologia_elimina(self, mid: str) -> dict:
        self._definizioni(self.rapporti.metodologie.elimina, mid)
        RF.elimina(self.cartella_dati, mid)
        return {"eliminata": mid}

    # ---------- bozza con il modello (rotte /api/grc/metodologie/genera) ----------

    def metodologia_genera(self, descrizione, file, motore, modello) -> dict:
        try:
            return self.rapporti.generatore.avvia(descrizione, file, motore, modello)
        except G.ErroreGenerazione as e:
            raise ErroreVestito(str(e), e.stato) from e

    def metodologia_generazione(self, gid: str) -> dict:
        try:
            return self.rapporti.generatore.stato(gid)
        except KeyError:
            raise ErroreVestito("Bozza non trovata: forse l'app è stata riavviata. Analizza di nuovo.", 404) from None

    def metodologia_genera_annulla(self, gid: str) -> dict:
        try:
            return self.rapporti.generatore.annulla(gid)
        except KeyError:
            raise ErroreVestito("Bozza non trovata.", 404) from None

    @staticmethod
    def metodologia_esempio() -> tuple[str, str]:
        """(testo, nome del file) dell'esempio scaricabile: valido e importabile così com'è."""
        return D.serializza(D.valida(D.ESEMPIO)) + "\n", "esempio-configurazione.json"

    def max_byte_file(self) -> int:
        return R.MAX_BYTE_FILE          # letto a ogni richiesta: i test lo abbassano

    def crea_lavoro(self, conversazione, testo, campi, motore, modello) -> dict:
        try:
            l = self.rapporti.crea(campi.get("sistema", ""), testo, motore, modello, conversazione,
                                   campi.get("metodologia") or D.PREDEFINITA, campi.get("modalita") or "crea",
                                   campi.get("bozza") or "")
        except R.ErroreRapporto as e:
            raise ErroreVestito(str(e), 400) from e
        return _avanzamento(l.a_dict())

    def aggiungi_file(self, lid, nome, dati) -> dict:
        try:
            return _avanzamento(self.rapporti.aggiungi_documento(lid, nome, dati))
        except R.ErroreRapporto as e:
            raise ErroreVestito(str(e), 400) from e

    def avvia(self, lid) -> dict:
        self.rapporti.lavoro(lid)                       # KeyError: rapporto inesistente
        try:
            return _avanzamento(self.rapporti.avvia(lid))
        except R.ErroreRapporto as e:
            raise ErroreVestito(str(e), 409) from e

    def stato_lavoro(self, lid) -> dict:
        return _avanzamento(self.rapporti.lavoro(lid).a_dict())

    def annulla(self, lid) -> dict:
        return _avanzamento(self.rapporti.annulla(lid))

    def scarica(self, lid):
        try:
            testo = self.rapporti.testo(lid)
        except R.ErroreRapporto as e:
            raise ErroreVestito(str(e), 409) from e
        return testo, self.rapporti.nome_file(lid), "text/markdown; charset=utf-8"
