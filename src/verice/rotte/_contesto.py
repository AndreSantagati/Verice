"""Contesto applicativo condiviso fra le rotte FastAPI di Verice e modelli Pydantic di richiesta.

Nessun import di vestiti: i vestiti arrivano solo tramite `registro` (caricato dai manifest)."""
import base64
import binascii
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from .. import allegati, calibrazione, catalogo_remoto, hardware, prova_avvio, titoli
from .. import vestiti as V
from ..artefatti import Artefatti
from ..conversazioni import Archivio
from ..impostazioni import Impostazioni
from ..locale import URLNonLocaleError
from ..motori import (KEEP_ALIVE_AMMESSI, SERVER_NOTI, Motore, esperti_in_ram, keep_alive_ollama,
                      scarica_tutti)
from ..progetti import Progetti, budget_caratteri, budget_documenti_interi
from ..registratore_llm import RegistratoreLLM
from ..sessione import Sessione
from ..sottofondo import ASPETTA, PRONTO, TOGLI, Sottofondo
from ._schemi import (AllegatoChat, ImmagineChat, RichiestaCalibrazione, RichiestaChat,
                      RichiestaConversazione, RichiestaLavoro, RichiestaMemoria,
                      RichiestaProgetto, RichiestaProva, RichiestaRevisioneAmbigui, RichiestaScarica,
                      SceltaModello)

_log = logging.getLogger(__name__)
MAX_LETTURA_DOCUMENTI_S = 40    # attesa massima per leggere documenti interi, alla velocità misurata su questo PC


class MemoriaSessione:
    """I modelli che Verice ha usato su Ollama in questa sessione, per scaricarli alla chiusura."""

    def __init__(self, scarica_tutti_=scarica_tutti):
        self._usati: dict[tuple[str, str], None] = {}
        self._lock = threading.Lock()
        self._scarica_tutti = scarica_tutti_

    def registra(self, motore: Motore, modello: str) -> None:
        if motore.tipo == "ollama" and modello:
            with self._lock:
                self._usati[(motore.url, modello)] = None

    def usati(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._usati)

    def scarica_usati(self, timeout: float = 2.5) -> list[dict]:
        """Scarica i modelli usati (una volta sola: le chiamate dopo non fanno nulla)."""
        with self._lock:
            usati, self._usati = list(self._usati), {}
        if not usati:
            return []
        motori = [Motore("ollama", "Ollama", u) for u in dict.fromkeys(u for u, _ in usati)]
        return self._scarica_tutti(motori, usati, timeout=timeout)


def nome_motore(tipo: str, url: str) -> str:
    """Etichetta leggibile per un server (da SERVER_NOTI per porta, altrimenti dal tipo)."""
    porta = urlparse(url).port
    return next((n for _, n, u in SERVER_NOTI if urlparse(u).port == porta),
                "Ollama" if tipo == "ollama" else "Server OpenAI locale")


def crea_motore(tipo: str, url: str) -> Motore:
    if tipo not in ("ollama", "openai"):
        raise HTTPException(400, "motore_tipo dev'essere 'ollama' o 'openai'")
    try:
        return Motore(tipo, nome_motore(tipo, url), url)
    except URLNonLocaleError as e:
        raise HTTPException(400, str(e))


def stesso_modello(a: str, b: str) -> bool:
    return a == b or a == b + ":latest" or b == a + ":latest"


async def corpo_json(request: Request, massimo: int,
                     troppo: str = "Il file supera la dimensione massima consentita.") -> dict:
    """Il corpo JSON letto a blocchi con un tetto (anche senza Content-Length): oltre, 413 con `troppo`."""
    try:
        dichiarati = int(request.headers.get("content-length") or 0)
    except ValueError:
        raise HTTPException(400, "Content-Length non valido")
    if dichiarati > massimo:
        raise HTTPException(413, troppo)
    pezzi, totale = [], 0
    async for pezzo in request.stream():
        totale += len(pezzo)
        if totale > massimo:
            raise HTTPException(413, troppo)
        pezzi.append(pezzo)
    try:
        corpo = json.loads(b"".join(pezzi))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(400, "Richiesta non valida.")
    if not isinstance(corpo, dict):
        raise HTTPException(400, "Richiesta non valida.")
    return corpo


def base64_file(corpo: dict) -> bytes:
    if not isinstance(corpo.get("nome"), str) or not isinstance(corpo.get("contenuto_b64"), str):
        raise HTTPException(400, "Servono «nome» e «contenuto_b64».")
    try:
        return base64.b64decode(corpo["contenuto_b64"], validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "Contenuto del file non valido (base64).")


@dataclass
class ContestoApp:
    """Stato e servizi condivisi fra tutte le rotte di un'istanza FastAPI creata da `crea_app`."""
    srv: Any
    dati: Path
    archivio: Archivio
    artefatti: Artefatti
    progetti: Progetti
    impostazioni: Impostazioni
    remoto: catalogo_remoto.Remoto
    registro: Any
    alias: dict
    registratore_llm: RegistratoreLLM
    sessione: Sessione
    memoria: MemoriaSessione
    scopri_motori: Any
    docker: bool | None
    rileva_hardware: Any
    info: Any
    rileva_kv: Any
    scarica: Any
    in_memoria: Any
    scarica_memoria: Any
    calibra: Any
    rileva_ram_libera: Any
    cache: dict = field(default_factory=lambda: {"docker": (0.0, None), "info": {}, "modelli": {}, "catalogo": (None, None)})
    lock_cache: threading.Lock = field(default_factory=threading.Lock)
    lock_rilevazioni: threading.RLock = field(default_factory=threading.RLock)
    lock_docker: threading.Lock = field(default_factory=threading.Lock)
    lock_memoria: threading.Lock = field(default_factory=threading.Lock)
    download: dict = field(default_factory=lambda: {
        "lock": threading.Lock(), "corrente": None, "modello": None, "progresso": None,
        "esito": None, "esito_di": None, "pagine": set(),
    })
    calibrazione_stato: dict = field(default_factory=lambda: {"lock": threading.Lock(), "corrente": None, "modelli": None, "prova": None})
    cache_motori_sicurezza: dict = field(default_factory=lambda: {"scadenza": 0.0, "dati": None})
    lock_motori_sicurezza: threading.Lock = field(default_factory=threading.Lock)
    sottofondo: Sottofondo | None = None

    def __post_init__(self):
        if self.sottofondo is None:
            self.sottofondo = Sottofondo(self.lavora_sottofondo, self.posto_sottofondo)

    # ---------- pacchetti: quali strumenti sono accesi ----------

    def attivo(self, v: V.Vestito) -> bool:
        """L'unico posto che decide se uno strumento è acceso. Si rilegge ogni volta: accendere o spegnere un
        pacchetto vale subito, senza riavvio."""
        pacchetto = v.manifest.get("pacchetto")
        return pacchetto not in V.PACCHETTI_OPZIONALI or self.impostazioni.pacchetto_attivo(pacchetto)

    def vestiti_attivi(self) -> list[V.Vestito]:
        return [v for v in self.registro.vestiti.values() if self.attivo(v)]

    def spenti(self) -> list[dict]:
        return [{"id": v.id, "nome": v.manifest["nome"], "pacchetto": v.manifest["pacchetto"]}
                for v in self.registro.vestiti.values() if not self.attivo(v)]

    def esigi_attivo(self, v: V.Vestito | None) -> None:
        """409 se lo strumento è spento. Va in ogni rotta che avvia un lavoro o usa uno strumento; leggere,
        annullare e scaricare restano sempre possibili."""
        if v is not None and not self.attivo(v):
            raise HTTPException(409, f"«{v.manifest['nome']}» fa parte del pacchetto "
                                     f"{V.PACCHETTI[v.manifest['pacchetto']]}, che è spento: accendilo in «Pacchetti».")

    def esigi_scrivibile(self, conv: dict) -> None:
        """409 se la conversazione è nata con uno strumento spento: si legge, ma non continua, nemmeno in Chat
        (la storia dell'altro strumento finirebbe nel prompt)."""
        modo = conv.get("modo")
        self.esigi_attivo(self.registro.vestiti.get(self.alias.get(modo, modo)))

    def categorie(self) -> list[dict]:
        return V.raggruppa([{"id": "chat", "categoria": V.CATEGORIA_CHAT}] +
                           [{"id": v.id, "categoria": v.manifest.get("categoria")} for v in self.vestiti_attivi()])

    def compiti_in_uso(self) -> set[str]:
        """I compiti per cui serve un modello: la chat e quelli degli strumenti accesi."""
        return {"chat"} | {c for v in self.vestiti_attivi()
                           for c in (v.manifest["compito_hardware"], v.manifest.get("modello_secondario")) if c}

    def avviso_pacchetti(self) -> dict | None:
        return None

    def con_codice(self) -> bool:
        """Calibration never executes LLM-generated code on the host in v0.3."""
        return False

    def docker_serve(self) -> bool:
        return any(v.manifest["richiede_docker"] for v in self.vestiti_attivi())

    def docker_stato(self) -> tuple[bool, str]:
        # Prima di tutto il resto: se nessuno strumento acceso usa Docker, nessuna rotta lo interroga.
        if not self.docker_serve():
            return False, "nessuno strumento acceso usa Docker"
        if self.docker is not None:
            return self.docker, "" if self.docker else "Docker non disponibile"

        def fresco():
            with self.lock_cache:
                quando, valore = self.cache["docker"]
            return valore if valore is not None and time.monotonic() - quando <= self.srv.SECONDI_CACHE_DOCKER else None

        valore = fresco()
        if valore is not None:
            return valore
        with self.lock_docker:
            valore = fresco()
            if valore is None:
                valore = self.srv.stato_docker()
                with self.lock_cache:
                    self.cache["docker"] = (time.monotonic(), valore)
            return valore

    def una_volta(self, chiave: str, rileva):
        with self.lock_cache:
            if chiave in self.cache:
                return self.cache[chiave]
        with self.lock_rilevazioni:
            with self.lock_cache:
                if chiave in self.cache:
                    return self.cache[chiave]
            valore = rileva()
            with self.lock_cache:
                self.cache[chiave] = valore
            return valore

    def hw(self) -> dict:
        return self.una_volta("hardware", self.rileva_hardware)

    def hw_adesso(self, in_uso_gib: float = 0.0) -> dict:
        libera = self.rileva_ram_libera() if self.rileva_ram_libera else None
        libera = self.hw().get("ram_libera_gib") if libera is None else libera
        return {**self.hw(), "ram_libera_gib": None if libera is None else libera + in_uso_gib}

    def kv(self) -> dict:
        return self.una_volta("kv", self.rileva_kv)

    def catalogo_attivo(self) -> dict:
        def firma(p: Path):
            try:
                st = p.stat()
                return st.st_mtime_ns, st.st_size
            except OSError:
                return None
        chiave = tuple(firma(p) for p in (self.dati / hardware.NOME_CATALOGO_CACHE,
                                          self.dati / hardware.NOME_CATALOGO_UTENTE,
                                          hardware.PERCORSO_CATALOGO))
        with self.lock_cache:
            vecchia, valore = self.cache["catalogo"]
        if vecchia == chiave and valore is not None:
            return valore
        prima = (valore or {}).get("avvisi", [])
        valore = hardware.catalogo_effettivo(self.dati)
        for avviso in valore["avvisi"]:
            if avviso not in prima:
                _log.warning("catalogo dei modelli: %s", avviso)
        with self.lock_cache:
            self.cache["catalogo"] = (chiave, valore)
        return valore

    def stato_catalogo(self) -> dict:
        c = self.catalogo_attivo()
        return {k: v for k, v in c.items() if k != "cat"} | {
            "online_attivo": self.impostazioni.catalogo_online(), "url_aggiornamento": catalogo_remoto.url_catalogo(),
            "modelli": len(c["cat"]["modelli"]), "catalogo_del": c["cat"].get("aggiornato_il")}

    def configurazione_prova(self, tipo: str, digest: str = "", versione: str = "") -> dict:
        """Ciò da cui dipende una prova di avvio: se cambia, la prova salvata non vale più."""
        hw = self.hw()
        g = hardware.gpu_dedicata(hw) or {}
        return {"digest": digest, "motore": tipo, "versione": versione, "kv": self.kv()["tipo"],
                "hardware": f"{g.get('nome') or 'nessuna GPU'}, {round(g.get('vram_gib') or 0)} GiB, "
                            f"RAM {round(hw.get('ram_gib') or 0)} GiB"}

    def prove_avvio(self, motore: Motore) -> dict[str, dict]:
        """Le prove di avvio valide adesso per `motore`, per nome normalizzato."""
        with self.lock_cache:
            digests = {calibrazione.normalizza(n): (v["info"] or {}).get("verice.digest") or ""
                       for (url, n), v in self.cache["modelli"].items() if url == motore.url}
        prove = {}
        for nome, voce in calibrazione.leggi(self.dati)["modelli"].items():
            if "prova_avvio" in voce:
                p = calibrazione.prova_avvio_di(voce, self.configurazione_prova(
                    motore.tipo, digests.get(nome, ""), getattr(motore, "versione", "")))
                if p:
                    prove[nome] = p
        return prove

    def applica_limiti(self, motore: Motore) -> None:
        if motore.tipo == "ollama":
            motore.finestre_massime = {n: p["finestra_max"] for n, p in self.prove_avvio(motore).items()
                                       if p.get("finestra_max")}

    def ferma_prova(self) -> None:
        """Interrompe la prova di avvio in corso e quelle in sottofondo: la precedenza è di chi usa Verice."""
        with self.calibrazione_stato["lock"]:
            controllo = self.calibrazione_stato.get("prova")
        if controllo is not None:
            controllo.annulla()
        self.sottofondo.cedi()

    # ---------- idle background worker (Tier-1 Epistemic Project Compilation) ----------

    def accoda_compilazione_progetto(self, pid: str) -> None:
        """Queue a Project ID for progressive idle Tier-1 proposition extraction."""
        if pid and self.progetti.esiste(pid):
            self.sottofondo.accoda([pid])

    def riprendi_compilazioni(self) -> None:
        """Queue existing projects with files or linked folders for progressive idle Tier-1 compilation."""
        try:
            pids = [
                p["id"]
                for p in self.progetti.elenco()
                if p.get("file") or p.get("cartella_locale")
            ]
            if pids:
                self.sottofondo.accoda(pids)
        except Exception:  # noqa: BLE001
            _log.debug("riprendi_compilazioni skipped", exc_info=True)

    def ferma_sottofondo(self) -> None:
        self.sottofondo.svuota()

    def posto_sottofondo(self, pid: str) -> str:
        with self.calibrazione_stato["lock"]:
            if self.calibrazione_stato["corrente"] is not None:
                return ASPETTA
        if not self.progetti.esiste(pid):
            return TOGLI
        motori = self.scopri_motori()
        if not motori or not any(m.modelli for m in motori):
            return ASPETTA
        for m in motori:
            if m.tipo == "ollama":
                miei = {calibrazione.normalizza(n) for u, n in self.memoria.usati() if u == m.url}
                altrui = [v["nome"] for v in self.in_memoria(m)["modelli"]
                          if calibrazione.normalizza(v["nome"]) not in miei]
                if altrui:
                    return ASPETTA
        return PRONTO

    def lavora_sottofondo(self, pid: str, controllo, avanza) -> None:
        """Compile a project via Tier-0 + progressive idle Tier-1 slices, yielding immediately to user activity."""
        from .. import epistemic as EP
        from ..motori import chat_completa

        motori_list, c = self.consiglio()
        scelta = hardware.modello_per_compito(c, "sicurezza_analisi") or hardware.modello_per_compito(c, "chat")
        if scelta is None:
            return
        trovato = next((m for m in motori_list if scelta["nome"] in m.modelli), None)
        if trovato is None:
            return
        motore = Motore(trovato.tipo, trovato.nome, trovato.url)
        if motore.tipo == "ollama":
            motore.keep_alive = keep_alive_ollama(hardware.keep_alive_predefinito(self.hw()))
        self.applica_limiti(motore)
        self.memoria.registra(motore, scelta["nome"])

        locale = self.impostazioni.leggi().get("locale", "en")

        def _llm(msgs: list[dict], schema: dict) -> str:
            txt, _ = chat_completa(
                motore,
                scelta["nome"],
                msgs,
                temperatura=0.0,
                max_token=480,
                schema=schema,
                traccia=controllo.traccia,
            )
            return txt

        with EP.compile_project_tier0(self.dati, self.progetti, pid) as store:
            while not controllo.annullato.is_set():
                if store.summary()["tier1_pending_documents"] == 0:
                    break
                res = EP.compile_tier1_slice(
                    store,
                    llm_call=_llm,
                    locale=locale,
                    max_spans=6,
                    should_stop=controllo.annullato.is_set,
                    progress_cb=avanza,
                )
                if res["spans_processed"] == 0:
                    break

    def avvisi_motore(self, motori: list[Motore]) -> list[dict]:
        try:
            return [a for m in motori
                    for a in prova_avvio.avvisi_motore(m, lambda nome, m=m: self.capacita_modello(m, nome))]
        except Exception:  # noqa: BLE001 — un avviso in meno non deve fermare la pagina
            _log.warning("avvisi sulla versione del motore non calcolati", exc_info=True)
            return []

    def consiglio(self) -> tuple[list[Motore], dict]:
        motori = self.scopri_motori()
        modelli, voci = [], calibrazione.leggi(self.dati)["modelli"]
        for m in motori:
            digests = getattr(m, "digests", {}) or {}
            for n in m.modelli:
                chiave = (m.url, n, m.dimensioni.get(n))
                with self.lock_cache:
                    dettagli = self.cache["info"].get(chiave)
                if dettagli is None:
                    dettagli = self.info(m, n)
                    with self.lock_cache:
                        dettagli = self.cache["info"].setdefault(chiave, dettagli)
                if digests.get(n):
                    dettagli = {**dettagli, "verice.digest": digests[n]}
                modelli.append({"nome": n, "dimensione": m.dimensioni.get(n), "info": dettagli,
                                "esperti_in_ram": esperti_in_ram(m, n, dettagli),
                                "prova": calibrazione.prova_avvio_di(
                                    voci.get(calibrazione.normalizza(n)),
                                    self.configurazione_prova(m.tipo, digests.get(n, ""), getattr(m, "versione", "")))})
                with self.lock_cache:
                    self.cache["modelli"][(m.url, n)] = modelli[-1]
        return motori, hardware.consiglia(self.hw(), modelli, self.kv()["tipo"], self.catalogo_attivo()["cat"],
                                          calibrazione=voci, con_codice=self.con_codice())

    def ambiente_richiesta(self, fascia: str | None = None) -> dict:
        if fascia is None:
            fascia = hardware.fascia(self.hw())["codice"]
        return {"docker": self.docker_stato()[0], "fascia": fascia}

    def stato_di(self, v: V.Vestito, amb: dict | None = None) -> dict:
        return V.stato_vestito(v, amb or self.ambiente_richiesta())

    def keep_alive_di(self, r: SceltaModello) -> str:
        if r.keep_alive is not None and r.keep_alive not in KEEP_ALIVE_AMMESSI:
            raise HTTPException(400, f"keep_alive fra {', '.join(KEEP_ALIVE_AMMESSI)}")
        return r.keep_alive or hardware.keep_alive_predefinito(self.hw())

    def scelta_modello(self, r: SceltaModello, compito: str) -> tuple[Motore, str, dict | None]:
        ka = self.keep_alive_di(r)
        if r.modello:
            if not (r.motore_tipo and r.motore_url):
                raise HTTPException(400, "con il modello servono anche motore_tipo e motore_url")
            motore, modello, auto = crea_motore(r.motore_tipo, r.motore_url), r.modello, None
        else:
            motori, c = self.consiglio()
            scelta = hardware.modello_per_compito(c, compito)
            if scelta is None:
                raise HTTPException(409, "Nessun modello locale utilizzabile su questo computer: avvia Ollama, LM "
                                         "Studio o llama.cpp con almeno un modello installato.")
            trovato = next(m for m in motori if scelta["nome"] in m.modelli)
            motore, modello, auto = Motore(trovato.tipo, trovato.nome, trovato.url), scelta["nome"], scelta
        if motore.tipo == "ollama":
            motore.keep_alive = keep_alive_ollama(ka)
        self.applica_limiti(motore)
        self.ferma_prova()
        self.memoria.registra(motore, modello)
        return motore, modello, auto

    def stima_memoria(self, url: str, nome: str, finestra: int) -> float | None:
        with self.lock_cache:
            voce = self.cache["modelli"].get((url, nome))
        if voce is None:
            self.consiglio()
            with self.lock_cache:
                voce = self.cache["modelli"].get((url, nome))
        if voce is None:
            return None
        return hardware.memoria_modello(nome, voce["dimensione"], voce["info"], finestra, self.kv()["tipo"])[0]

    def digest_modello(self, url: str, nome: str) -> str:
        """L'impronta dei pesi data da Ollama, "" se non si sa: `scelta_modello` crea un Motore che non la porta."""
        with self.lock_cache:
            voce = self.cache["modelli"].get((url, nome))
        if voce is None:
            self.consiglio()
            with self.lock_cache:
                voce = self.cache["modelli"].get((url, nome)) or {}
        return (voce.get("info") or {}).get("verice.digest") or ""

    def prepara_memoria(self, motore: Motore, modello: str, compito: str, finestra: int | None = None) -> list[dict]:
        if motore.tipo != "ollama":
            return []
        with self.lock_memoria:
            return self._prepara_memoria(motore, modello, compito, finestra)

    def _prepara_memoria(self, motore: Motore, modello: str, compito: str, finestra: int | None) -> list[dict]:
        try:
            budget = hardware.budget_memoria(self.hw())
            serve = self.stima_memoria(motore.url, modello, finestra or hardware.CONTESTO_COMPITO.get(compito, 8192))
            if not budget or serve is None:
                return []
            caricati = self.in_memoria(motore)
            altri = [v for v in caricati["modelli"] if not stesso_modello(v["nome"], modello)]
            questo = [v for v in caricati["modelli"] if stesso_modello(v["nome"], modello)]
            if not altri:
                return []
            if questo:
                gia = max((v.get("finestra") or 0) for v in questo)
                if not finestra or not gia or gia >= finestra:
                    return []
            occupata = sum(v["size_gib"] or 0.0 for v in altri)
            eventi = []
            for v in sorted(altri, key=lambda x: -(x["size_gib"] or 0.0)):
                if occupata + serve <= budget:
                    break
                esito = self.scarica_memoria(motore, v["nome"])
                if esito.get("ok"):
                    occupata -= v["size_gib"] or 0.0
                    eventi.append({"tipo": "stato", "testo": f"Libero la memoria da {v['nome']} prima di caricare "
                                                            f"{modello}…",
                                   "memoria": {"scaricato": v["nome"], "caricato": modello}})
            return eventi
        except Exception:  # noqa: BLE001
            _log.warning("gestione della memoria prima di %s non riuscita: nessun modello scaricato", modello,
                         exc_info=True)
            return []

    def modello_secondario(self, vestito: V.Vestito, motore: Motore, modello: str, finestra: int | None = None,
                           opzioni: dict | None = None) -> dict:
        opzioni = opzioni or {}
        compito = vestito.manifest.get("modello_secondario")
        if not compito:
            return {}
        condizione = vestito.manifest.get("modello_secondario_se") or {}
        alternative = condizione if isinstance(condizione, list) else [condizione]
        if not any(all(opzioni.get(k) == v for k, v in c.items()) for c in alternative):
            return {}
        finestra = finestra or vestito.manifest.get("num_ctx") or hardware.CONTESTO_COMPITO.get(compito, 8192)
        try:
            motori, c = self.consiglio()
            installati = next((m.modelli for m in motori if m.url == motore.url), [])
            stime = {n: self.stima_memoria(motore.url, n, finestra) for n in set(installati) | {modello}}
            scelto = hardware.secondo_modello(c, compito, modello, installati, self.hw(), stime,
                                              sequenziale=motore.tipo == "ollama", cat=self.catalogo_attivo()["cat"])
        except Exception:  # noqa: BLE001
            _log.warning("scelta del secondo modello (%s) non riuscita: il vestito ripiega", compito, exc_info=True)
            return {}
        if not scelto:
            return {}
        nome = scelto["nome"]
        self.memoria.registra(motore, nome)
        if scelto["insieme"]:
            return {"modello_secondario": nome}
        return {"modello_secondario": nome, "secondario_sequenziale": True,
                "prepara_secondario": lambda finestra_vestito=None: self.prepara_memoria(
                    motore, nome, compito, max(finestra_vestito or 0, finestra))}

    def specialista_compito(self, compito: str, modello: str) -> str | None:
        try:
            _, c = self.consiglio()
            scelta = hardware.modello_per_compito(c, compito)
        except Exception:  # noqa: BLE001
            _log.warning("specialista di %s non calcolato", compito, exc_info=True)
            return None
        if not scelta or not scelta.get("nome") or stesso_modello(scelta["nome"], modello):
            return None
        return scelta["nome"]

    def capacita_modello(self, motore: Motore, modello: str) -> list[str] | None:
        with self.lock_cache:
            voce = self.cache["modelli"].get((motore.url, modello))
        dettagli = voce["info"] if voce else None
        if dettagli is None:
            try:
                dettagli = self.info(motore, modello)
            except Exception:  # noqa: BLE001
                dettagli = {}
        capacita = (dettagli or {}).get("verice.capabilities")
        return capacita if isinstance(capacita, list) else None

    def modello_che_vede(self, escluso: str) -> tuple[Motore, str, str] | None:
        motori, c = self.consiglio()
        for v in c.get("modelli", []):
            if v["nome"] == escluso or v.get("escluso_dal_routing") or v.get("dove") == "non_entra":
                continue
            trovato = next((m for m in motori if v["nome"] in m.modelli), None)
            if trovato and "vision" in (self.capacita_modello(trovato, v["nome"]) or []):
                return Motore(trovato.tipo, trovato.nome, trovato.url), v["nome"], v.get("dove")
        return None

    def vestito_ammesso(self, modo: str, tipo: str, automatico: bool) -> V.Vestito:
        v = self.registro.vestiti.get(modo)
        if v is None or v.tipo_input != tipo:
            raise HTTPException(400 if tipo == "chat" else 404, f"modo sconosciuto per la {tipo}: {modo}")
        self.esigi_attivo(v)
        s = self.stato_di(v)
        if s["stato"] == "bloccato":
            raise HTTPException(409, s["motivo"])
        if s["stato"] == "sotto_fascia" and automatico:
            raise HTTPException(409, s["motivo"] + " Puoi provarlo comunque dalla Modalità avanzata, scegliendo il "
                                                   "modello a mano.")
        return v

    def blocco_progetto(self, conv: dict, vestito, num_ctx: int | None, domanda: str = "",
                        finestra_interi: int = 0, pianifica=None,
                        ricerche: list | None = None) -> tuple[str, list[str]]:
        pid = conv.get("progetto_id")
        if not pid or not self.progetti.esiste(pid):
            return "", []
        if vestito is not None and not vestito.manifest.get("contesto_progetto"):
            try:
                p = self.progetti.leggi(pid)
            except KeyError:
                return "", []
            ha_dati = bool(p.get("istruzioni") or p.get("file") or p.get("cartella_locale"))
            return "", ([self.srv.AVVISO_PROGETTO_ESCLUSO] if ha_dati else [])
        return self.progetti.contesto(pid, budget_caratteri(num_ctx), domanda=domanda,
                                      budget_interi=budget_documenti_interi(finestra_interi),
                                      pianifica=pianifica, avvisa_parziali=vestito is None, ricerche=ricerche)

    def finestra_modello(self, motore: Motore, modello: str, tetto: int) -> int:
        """La finestra che la Chat userà con un progetto grande: `tetto`, o meno se la prova di avvio ha trovato
        un limite. 0 per i motori che decidono da soli la finestra."""
        if motore.tipo != "ollama":
            return 0
        prova = self.prove_avvio(motore).get(calibrazione.normalizza(modello)) or {}
        return min(tetto, prova.get("finestra_max") or tetto, prova.get("finestra_fluida") or tetto)

    def finestra_comoda(self, motore: Motore, modello: str, tetto: int) -> int:
        """La finestra più grande in cui il modello legge documenti lunghi senza rallentare o finire la memoria
        (prova di avvio), entro `tetto`. 0 per i motori che decidono da soli la finestra: non sappiamo quanto è."""
        if motore.tipo != "ollama":
            return 0
        prova = self.prove_avvio(motore).get(calibrazione.normalizza(modello)) or {}
        finestra = self.finestra_modello(motore, modello, tetto)
        velocita = prova.get("lettura_tok_s")
        # I documenti interi occupano al massimo metà della finestra: qui si limita il tempo per leggerla
        entro_il_tempo = int(2 * MAX_LETTURA_DOCUMENTI_S * velocita) if isinstance(velocita, (int, float)) else tetto
        return min(finestra, entro_il_tempo)

    def stato_download(self) -> dict:
        with self.download["lock"]:
            in_corso = self.download["corrente"] is not None
            modello, p = self.download["modello"], self.download["progresso"]
        return {"download_in_corso": in_corso, "download_modello": modello if in_corso else None,
                "download_stato": None if not in_corso or not p else
                {"fase": p.get("stato"), **{k: p.get(k) for k in ("percentuale", "scaricati", "totale")}}}

    def avvio(self, motori: list[Motore]) -> dict:
        ollama = next((m for m in motori if m.tipo == "ollama"), None)
        installati = [n for m in motori for n in m.modelli]
        suggerito = hardware.suggerisci_primo_modello(
            self.hw_adesso(), installati, self.kv()["tipo"], self.catalogo_attivo()["cat"],
            any(esperti_in_ram(m) for m in motori)
        )
        if not motori:
            caso = "nessun_motore"
        elif not installati:
            caso = "nessun_modello"
        elif ollama and suggerito["da_scaricare"]:
            caso = "nessun_consigliato"
        else:
            caso = "pronto"
        libero = self.hw().get("disco_libero_gib")
        spazio = None if libero is None else libero * hardware.GIB >= suggerito["byte"] * 1.05
        return {"caso": caso, "suggerito": suggerito, "scaricabile": ollama is not None, "spazio_sufficiente": spazio,
                "ollama_url": ollama.url if ollama else None, **self.stato_download()}

    def consenso_online(self) -> None:
        if not self.impostazioni.catalogo_online():
            raise HTTPException(403, "Il controllo online dell'elenco dei modelli è spento. Si accende nella "
                                     "Modalità avanzata: «Consenti controllo elenco modelli online (opt-in)».")

    def titolo_deterministico(self, cid: str, modo: str, vestito, opzioni: dict, fine: dict, testo_utente: str,
                              modello: str) -> str | None:
        try:
            manifest = vestito.manifest if vestito is not None else self.srv.CHAT
            titolo = titoli.deterministico(modo, manifest, opzioni, fine.get("dettagli"), testo_utente, modello)
            if titolo and self.archivio.imposta_titolo_automatico(cid, titolo):
                return titoli.accorcia(titolo)
        except Exception:  # noqa: BLE001
            _log.warning("titolo automatico non riuscito", exc_info=True)
        return None

    def titolo_dal_modello(self, cid: str, fine: dict, testo_utente: str, risposta: str, motore: Motore,
                           modello: str, controllo) -> str | None:
        try:
            if not self.srv.TITOLO_DAL_MODELLO or not risposta.strip() or self.archivio.leggi(cid).get("titolo_manuale"):
                return None
            usato = fine.get("num_ctx") or fine.get("finestra")
            if motore.tipo == "ollama" and not (isinstance(usato, int) and usato > 0):
                return None
            titolo = self.srv._titolo_dal_modello(motore, modello, titoli.messaggi_titolo(testo_utente, risposta),
                                                  usato if motore.tipo == "ollama" else None, controllo)
            if titolo and self.archivio.imposta_titolo_automatico(cid, titolo):
                return titoli.accorcia(titolo)
        except Exception:  # noqa: BLE001
            _log.warning("titolo dal modello non riuscito", exc_info=True)
        return None
