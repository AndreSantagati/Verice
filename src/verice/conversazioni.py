"""
Archivio delle conversazioni: un file JSON per conversazione nella cartella dei dati.

Nessun database: i file si leggono, si copiano e si cancellano a mano, e una
conversazione corrotta non rovina le altre.

Blocco 1 (11/12): `progetto_id` (facoltativo) mette la conversazione in un progetto
(`progetti.py`); le conversazioni salvate prima, senza il campo, sono «Chat libere».
`titolo_manuale` = titolo scelto dall'utente: nessun titolo automatico lo sovrascrive più.

Campi facoltativi dei messaggi di Chat (13/12), assenti nelle conversazioni più vecchie:
`pensiero` sulla risposta (il ragionamento del modello, solo da mostrare) e `immagini` sul messaggio
dell'utente ([{"nome", "mime", "byte"}]: mai il contenuto, che resta in memoria per un solo turno).
"""
import json
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import titoli

_ID_VALIDO = re.compile(r"^[0-9a-f]{32}$")
_NIENTE = object()
MAX_TITOLO = titoli.MAX_TITOLO


def adesso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def titolo_da(testo: str, massimo: int = 60) -> str:
    riga = " ".join((testo or "").split())
    return (riga[:massimo - 1] + "…") if len(riga) > massimo else (riga or "Nuova conversazione")


class Archivio:
    def __init__(self, cartella: Path):
        self.cartella = Path(cartella) / "conversazioni"
        self.cartella.mkdir(parents=True, exist_ok=True)
        # FastAPI esegue rotte e generatori sincroni su più thread: senza lock due
        # aggiungi() concorrenti leggono lo stesso file e l'ultimo salva cancella l'altro.
        self._lock = threading.RLock()
        # elenco(): {percorso: (mtime_ns, dimensione, voce)}. Con decine di conversazioni lunghe
        # (MB di testo incollato) rileggere e decodificare ogni file a ogni aggiornamento della barra
        # costava secondi; ora si rilegge solo un file cambiato. La dimensione copre i file system
        # con l'orologio a grana grossa (due scritture nello stesso tick).
        self._cache: dict[Path, tuple[int, int, dict]] = {}

    def _percorso(self, cid: str) -> Path:
        # L'id arriva dal browser: si accettano solo esadecimali, niente percorsi.
        if not isinstance(cid, str) or not _ID_VALIDO.fullmatch(cid):
            raise KeyError(cid)
        return self.cartella / f"{cid}.json"

    def nuova(self, modo: str = "chat", progetto_id: str | None = None) -> dict:
        conv = {"id": uuid.uuid4().hex, "titolo": "Nuova conversazione", "modo": modo,
                "creata": adesso(), "aggiornata": adesso(), "progetto_id": progetto_id, "messaggi": []}
        self.salva(conv)
        return conv

    def salva(self, conv: dict, tocca: bool = True) -> None:
        # tocca=False: titolo o progetto cambiati, non la conversazione: l'ordine della barra resta.
        if tocca or not conv.get("aggiornata"):
            conv["aggiornata"] = adesso()
        p = self._percorso(conv["id"])
        with self._lock:
            # Scrittura atomica: un'interruzione a metà non lascia un file troncato.
            fd, tmp = tempfile.mkstemp(dir=self.cartella, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(conv, f, ensure_ascii=False, indent=1)
                os.replace(tmp, p)
                self._cache.pop(p, None)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise

    def leggi(self, cid: str) -> dict:
        p = self._percorso(cid)
        with self._lock:
            if not p.exists():
                raise KeyError(cid)
            return json.loads(p.read_text(encoding="utf-8"))

    def elenco(self) -> list[dict]:
        return [{k: x for k, x in v.items() if k != "modi_messaggi"} for v in self.elenco_con_modi()]

    def elenco_con_modi(self) -> list[dict]:
        """Le voci di elenco() con in più «modi_messaggi»: gli strumenti che hanno scritto i messaggi, che
        possono essere diversi da quello con cui la conversazione è nata."""
        voci = []
        with self._lock:
            file = list(self.cartella.glob("*.json"))
            for p in set(self._cache) - set(file):
                del self._cache[p]               # conversazioni eliminate (anche a mano)
        for p in file:
            try:
                with self._lock:
                    st = p.stat()
                    in_cache = self._cache.get(p)
                    if in_cache and in_cache[:2] == (st.st_mtime_ns, st.st_size):
                        voci.append(dict(in_cache[2]))
                        continue
                    c = json.loads(p.read_text(encoding="utf-8"))
                    pid = c.get("progetto_id")
                    messaggi = c.get("messaggi") if isinstance(c.get("messaggi"), list) else []
                    modi = {m["modo"] for m in messaggi if isinstance(m, dict) and isinstance(m.get("modo"), str)}
                    voce = {"id": c["id"], "titolo": c.get("titolo", ""), "modo": c.get("modo", "chat"),
                            "modi_messaggi": sorted(modi),
                            "aggiornata": c.get("aggiornata", ""),
                            "progetto_id": pid if isinstance(pid, str) and _ID_VALIDO.fullmatch(pid) else None,
                            "titolo_manuale": bool(c.get("titolo_manuale"))}
                    self._cache[p] = (st.st_mtime_ns, st.st_size, voce)
                voci.append(dict(voce))
            except (ValueError, KeyError, OSError, TypeError):
                with self._lock:
                    self._cache.pop(p, None)
                continue
        return sorted(voci, key=lambda v: v["aggiornata"], reverse=True)

    def elimina(self, cid: str) -> None:
        p = self._percorso(cid)
        with self._lock:
            self._cache.pop(p, None)
            if p.exists():
                p.unlink()

    def aggiungi(self, cid: str, ruolo: str, testo: str, **meta) -> dict:
        with self._lock:
            conv = self.leggi(cid)
            conv["messaggi"].append({"ruolo": ruolo, "testo": testo, "quando": adesso(), **meta})
            if ruolo == "utente" and conv["titolo"] == "Nuova conversazione" and not conv.get("titolo_manuale"):
                # Titolo provvisorio ripulito (niente codice, file incollati, SYSTEM:…): i vestiti
                # strutturati e il modello lo sostituiscono dopo la risposta (titoli.py).
                base_titolo = meta.get("testo_utente")
                # File di testo e immagini (Chat): i loro nomi, se il messaggio non ha testo.
                nomi = [a.get("nome", "") for a in [*(meta.get("allegati") or []), *(meta.get("immagini") or [])]
                        if isinstance(a, dict) and a.get("nome")]
                if not isinstance(base_titolo, str) or not base_titolo.strip():
                    base_titolo = "" if nomi else testo
                conv["titolo"] = titoli.provvisorio(base_titolo, nomi)
            self.salva(conv)
            return conv

    def aggiorna(self, cid: str, *, titolo=_NIENTE, progetto_id=_NIENTE) -> dict:
        """Rinomina (titolo scelto a mano: `titolo_manuale`) e/o sposta in un progetto (None =
        Chat libere). L'id del progetto lo verifica il chiamante; qui solo la forma."""
        with self._lock:
            conv = self.leggi(cid)
            if titolo is not _NIENTE:
                if not isinstance(titolo, str):
                    raise ValueError("Il titolo dev'essere un testo.")
                titolo = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", titolo).split())
                if not titolo:
                    raise ValueError("Il titolo non può essere vuoto.")
                if len(titolo) > MAX_TITOLO:
                    raise ValueError(f"Il titolo è troppo lungo (al massimo {MAX_TITOLO} caratteri).")
                conv["titolo"], conv["titolo_manuale"] = titolo, True
            if progetto_id is not _NIENTE:
                if progetto_id is not None and not (isinstance(progetto_id, str) and _ID_VALIDO.fullmatch(progetto_id)):
                    raise ValueError("Progetto non valido.")
                conv["progetto_id"] = progetto_id
            self.salva(conv, tocca=False)
            return conv

    def imposta_titolo_automatico(self, cid: str, titolo: str) -> bool:
        """Titolo scelto da Verice (vestiti strutturati o modello). Mai sopra uno scelto a mano."""
        titolo = titoli.accorcia(titolo or "")
        if not titolo:
            return False
        with self._lock:
            try:
                conv = self.leggi(cid)
            except KeyError:
                return False
            if conv.get("titolo_manuale") or conv.get("titolo") == titolo:
                return False
            conv["titolo"] = titolo
            self.salva(conv, tocca=False)
            return True

    def stacca_progetto(self, pid: str) -> int:
        """Progetto eliminato: le sue conversazioni tornano fra le Chat libere. Quante erano."""
        n = 0
        with self._lock:
            for voce in self.elenco():
                if voce.get("progetto_id") == pid:
                    try:
                        self.aggiorna(voce["id"], progetto_id=None)
                        n += 1
                    except KeyError:
                        continue
        return n

    def aggiorna_riassunto(self, cid: str, testo: str, messaggi_coperti: int) -> dict:
        """Salva il riassunto scorrevole della Chat senza modificare i messaggi originali."""
        with self._lock:
            conv = self.leggi(cid)
            conv["riassunto"] = {"testo": testo, "messaggi_coperti": int(messaggi_coperti)}
            self.salva(conv)
            self._cache.pop(self._percorso(cid), None)
            return conv
