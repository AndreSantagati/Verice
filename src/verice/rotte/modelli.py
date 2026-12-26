"""Rotte per modelli locali: download Ollama, memoria, micro-calibrazione e catalogo online (opt-in)."""
import asyncio
import logging
import queue
import threading

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .. import calibrazione, catalogo_remoto, hardware, prova_avvio
from ..motori import (KEEP_ALIVE_AMMESSI, Motore, Scaricamento, esperti_in_ram, keep_alive_ollama,
                      nome_modello_valido)
from ._contesto import (ContestoApp, RichiestaCalibrazione, RichiestaMemoria, RichiestaProva, RichiestaScarica,
                        crea_motore, stesso_modello)

_log = logging.getLogger(__name__)


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv
    download = ctx.download
    calibrazione_stato = ctx.calibrazione_stato

    def libera_download(controllo) -> None:
        with download["lock"]:
            if download["corrente"] is controllo:
                download.update(corrente=None, modello=None, progresso=None, pagine=set())

    def arriva_pagina(controllo) -> object:
        gettone = object()
        with download["lock"]:
            if download["corrente"] is controllo:
                download["pagine"].add(gettone)
        return gettone

    def lascia_pagina(controllo, gettone: object) -> None:
        def nessuno() -> bool:
            with download["lock"]:
                return download["corrente"] is controllo and not download["pagine"]

        with download["lock"]:
            download["pagine"].discard(gettone)
        if not nessuno():
            return
        attesa = threading.Timer(srv.GRAZIA_DOWNLOAD_S, lambda: controllo.annulla() if nessuno() else None)
        attesa.daemon = True
        try:
            attesa.start()
        except RuntimeError:
            controllo.annulla()

    @router.post("/api/modelli/scarica")
    async def scarica_modello(r: RichiestaScarica):
        if not nome_modello_valido(r.modello):
            raise HTTPException(400, "nome di modello non valido")
        if r.motore_tipo is not None and r.motore_tipo != "ollama":
            raise HTTPException(400, "Da Verice si scarica solo con Ollama: con LM Studio o llama.cpp scarica il "
                                     "modello dal loro programma.")
        if r.motore_url:
            motore = crea_motore("ollama", r.motore_url)
        else:
            trovati = await run_in_threadpool(ctx.scopri_motori)
            motore = next((m for m in trovati if m.tipo == "ollama"), None)
            if motore is None:
                raise HTTPException(409, "Ollama non è acceso: aprilo e riprova. Con LM Studio o llama.cpp il modello "
                                         "si scarica dal loro programma." if trovati else
                                         "Ollama non è acceso: aprilo e riprova.")
            motore = Motore("ollama", motore.nome, motore.url)
        controllo = srv.Scaricamento()
        with download["lock"]:
            in_corso = download["modello"] if download["corrente"] is not None else None
            if in_corso is None:
                download.update(corrente=controllo, modello=r.modello, progresso=None, pagine=set())
        if in_corso is not None:
            raise HTTPException(409, f"C'è già un download in corso ({in_corso}): aspetta che finisca o annullalo.")
        coda: queue.Queue = queue.Queue(maxsize=srv.CODA_DOWNLOAD)

        def metti(ev) -> None:
            while True:
                try:
                    coda.put_nowait(ev)
                    return
                except queue.Full:
                    try:
                        coda.get_nowait()
                    except queue.Empty:
                        pass

        def lavora():
            def annota(ev) -> None:
                with download["lock"]:
                    if ev.get("tipo") == "progresso":
                        download["progresso"] = ev
                    else:
                        download.update(esito=ev, esito_di=controllo)
                metti(ev)

            try:
                for ev in ctx.scarica(motore, r.modello, controllo=controllo):
                    annota(ev)
            except Exception as e:  # noqa: BLE001
                annota({"tipo": "errore", "testo": f"{type(e).__name__}: {e}"})
            finally:
                libera_download(controllo)
                metti(None)

        avvio = {"stato": "attesa"}

        def scaduto():
            with download["lock"]:
                if avvio["stato"] != "attesa":
                    return
                avvio["stato"] = "scaduto"
            controllo.annulla()
            libera_download(controllo)

        guardia = threading.Timer(srv.ATTESA_AVVIO_DOWNLOAD_S, scaduto)
        guardia.daemon = True
        try:
            guardia.start()
        except RuntimeError:
            libera_download(controllo)
            raise HTTPException(503, "Non riesco ad avviare il download adesso: riprova fra poco.")

        async def eventi():
            with download["lock"]:
                if avvio["stato"] == "attesa":
                    avvio["stato"] = "avviato"
                avviato = avvio["stato"] == "avviato"
            guardia.cancel()
            if not avviato:
                yield srv._sse({"tipo": "errore", "testo": "Il download non è partito in tempo: riprova."})
                return
            gettone = arriva_pagina(controllo)
            try:
                try:
                    threading.Thread(target=lavora, name="verice-scarica", daemon=True).start()
                except RuntimeError as e:
                    libera_download(controllo)
                    yield srv._sse({"tipo": "errore", "testo": f"Non riesco ad avviare il download: {e}"})
                    return
                while True:
                    try:
                        ev = coda.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.05)
                        continue
                    if ev is None:
                        return
                    yield srv._sse(ev)
            finally:
                lascia_pagina(controllo, gettone)

        return StreamingResponse(eventi(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @router.get("/api/modelli/scarica/segui")
    async def segui_download():
        with download["lock"]:
            controllo, modello = download["corrente"], download["modello"]
        if controllo is None:
            raise HTTPException(409, "Nessun download in corso.")

        async def eventi():
            gettone, ultimo = arriva_pagina(controllo), None
            try:
                while True:
                    with download["lock"]:
                        in_corso, progresso = download["corrente"] is controllo, download["progresso"]
                        esito = download["esito"] if download["esito_di"] is controllo else None
                    if not in_corso:
                        yield srv._sse(esito or {"tipo": "errore",
                                                 "testo": "Il download si è interrotto prima della fine: riprova."})
                        return
                    if progresso is not None and progresso is not ultimo:
                        ultimo = progresso
                        yield srv._sse({**progresso, "modello": modello})
                    await asyncio.sleep(0.1)
            finally:
                lascia_pagina(controllo, gettone)

        return StreamingResponse(eventi(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @router.post("/api/modelli/scarica/annulla")
    def annulla_download():
        with download["lock"]:
            corrente = download["corrente"]
        if corrente is None:
            return {"annullato": False}
        corrente.annulla()
        return {"annullato": True}

    @router.get("/api/modelli/in_memoria")
    def modelli_caricati():
        motori = ctx.scopri_motori()
        voci, piatti = [], []
        for m in motori:
            stato_m = ctx.in_memoria(m)
            voci.append({"nome": m.nome, "tipo": m.tipo, "url": m.url, **stato_m})
            piatti += [{**v, "motore_url": m.url, "motore_nome": m.nome} for v in stato_m["modelli"]]
        return {"motori": voci, "modelli": piatti, "gestibile": any(v["gestibile"] for v in voci if v["tipo"] == "ollama"),
                "keep_alive_predefinito": hardware.keep_alive_predefinito(ctx.hw()),
                "keep_alive_ammessi": list(KEEP_ALIVE_AMMESSI)}

    @router.post("/api/modelli/scarica_memoria")
    def libera_memoria(r: RichiestaMemoria):
        if r.motore_url:
            ollama = [crea_motore("ollama", r.motore_url)]
        else:
            ollama = [Motore("ollama", m.nome, m.url) for m in ctx.scopri_motori() if m.tipo == "ollama"]
        if not ollama:
            raise HTTPException(409, "Ollama non è acceso: non c'è memoria da liberare da qui. Con LM Studio o "
                                     "llama.cpp si libera dal loro programma.")
        esiti = []
        for m in ollama:
            caricati = [v["nome"] for v in ctx.in_memoria(m)["modelli"]]
            bersagli = [n for n in caricati if not r.modello or stesso_modello(n, r.modello)]
            esiti += [ctx.scarica_memoria(m, n) for n in bersagli]
        return {"scaricati": [e["modello"] for e in esiti if e.get("ok")],
                "errori": [{"modello": e["modello"], "motivo": e.get("motivo", "")} for e in esiti if not e.get("ok")]}

    def _ollama_per_calibrare(url: str | None) -> tuple[Motore, dict]:
        trovati = ctx.scopri_motori()
        if url:
            scelto = next((m for m in trovati if m.url == crea_motore("ollama", url).url), None)
        else:
            scelto = next((m for m in trovati if m.tipo == "ollama"), None) or next(iter(trovati), None)
        if scelto is None:
            raise HTTPException(409, "Nessun server di modelli acceso: apri Ollama (o LM Studio, o llama.cpp) "
                                     "e riprova.")
        return (Motore(scelto.tipo, scelto.nome, scelto.url, list(scelto.modelli), dict(scelto.dimensioni),
                       digests=dict(getattr(scelto, "digests", {}) or {})),
                dict(getattr(scelto, "digests", {}) or {}))

    def _voci_calibrazione() -> tuple[list[dict], bool]:
        voci, gestibile = [], False
        for m in ctx.scopri_motori():
            digests = getattr(m, "digests", {}) or {}
            gestibile = True
            salvate = calibrazione.leggi(ctx.dati)["modelli"]
            for v in calibrazione.stato_modelli(ctx.dati, [(n, digests.get(n, "")) for n in m.modelli], ctx.con_codice()):
                conf = ctx.configurazione_prova(m.tipo, digests.get(v["nome"], ""), getattr(m, "versione", ""))
                prova = calibrazione.prova_avvio_di(salvate.get(calibrazione.normalizza(v["nome"])), conf)
                voci.append({**v, "motore_url": m.url, "motore_nome": m.nome, "motore_tipo": m.tipo,
                             "prova": prova_avvio.pubblica(prova)})
        return voci, gestibile

    @router.get("/api/modelli/calibrazione")
    def stato_calibrazione():
        voci, gestibile = _voci_calibrazione()
        with calibrazione_stato["lock"]:
            in_corso = list(calibrazione_stato["modelli"] or ()) if calibrazione_stato["corrente"] else None
        return {"modelli": voci, "gestibile": gestibile, "in_corso": in_corso,
                "soglia_lento": calibrazione.VELOCITA_LENTA, "velocita_piena": calibrazione.VELOCITA_PIENA,
                "prove": [p for p in calibrazione.PROVE if p != "codice" or ctx.con_codice()], "sottofondo": ctx.sottofondo.stato()}

    @router.post("/api/modelli/prove-lunghe")
    def avvia_prove_lunghe(r: RichiestaCalibrazione):
        """Mette in coda le prove lunghe di un modello (da capo, se le ha già) o di tutti quelli a cui mancano.
        Partono quando il computer è libero."""
        motori, _ = ctx.consiglio()                  # riempie la cache con i metadati che servono alla stima
        url = crea_motore("ollama", r.motore_url).url if r.motore_url else None
        motore = next((m for m in motori if m.tipo == "ollama" and url in (None, m.url)), None)
        if motore is None:
            raise HTTPException(409, "Le prove lunghe funzionano con Ollama: aprilo e riprova.")
        digests = motore.digests or {}
        if r.modello is not None:
            nome = next((n for n in motore.modelli if stesso_modello(n, r.modello)), None)
            if nome is None:
                raise HTTPException(404, f"{r.modello} non è installato su {motore.nome}")
            if not ctx.finestre_lunghe(motore, nome):
                raise HTTPException(400, f"{nome} non può fare le prove lunghe su questo computer: non basta la memoria, "
                                         "o non è un modello che risponde ai messaggi.")
            ctx.accoda_prove(motore, [nome], da_capo=not ctx.prove_da_fare(nome, digests.get(nome, "")))
        else:
            ctx.accoda_prove(motore, [n for n in motore.modelli if ctx.prove_da_fare(n, digests.get(n, ""))
                                      and ctx.finestre_lunghe(motore, n)])
        return {"sottofondo": ctx.sottofondo.stato()}

    @router.post("/api/modelli/prove-lunghe/annulla")
    def ferma_prove_lunghe():
        ctx.ferma_sottofondo()
        return {"ok": True}

    @router.post("/api/modelli/calibra")
    def avvia_calibrazione(r: RichiestaCalibrazione):
        motore, digests = _ollama_per_calibrare(r.motore_url)
        con_codice = ctx.con_codice()
        if r.modello is not None:
            if not nome_modello_valido(r.modello):
                raise HTTPException(400, "nome di modello non valido")
            if r.modello not in motore.modelli:
                raise HTTPException(404, f"{r.modello} non è installato su {motore.nome}")
            da_fare = [r.modello]
        else:
            voci = {v["nome"]: v for v in calibrazione.stato_modelli(
                ctx.dati, [(n, digests.get(n, "")) for n in motore.modelli], con_codice)}
            da_fare = [n for n in motore.modelli if voci[n]["stato"] != "calibrato"]
        ferma = threading.Event()
        with calibrazione_stato["lock"]:
            in_corso = calibrazione_stato["modelli"] if calibrazione_stato["corrente"] is not None else None
            if in_corso is None and da_fare:
                calibrazione_stato.update(corrente=ferma, modelli=list(da_fare))
        if in_corso is not None:
            raise HTTPException(409, f"C'è già una calibrazione in corso ({', '.join(in_corso)}): aspetta che "
                                     "finisca o fermala.")
        if not da_fare:
            return StreamingResponse(iter([srv._sse({"tipo": "fine", "calibrati": [], "annullato": False,
                                                     "testo": "Tutti i modelli installati sono già calibrati."})]),
                                     media_type="text/event-stream", headers={"Cache-Control": "no-store"})

        def libera():
            with calibrazione_stato["lock"]:
                if calibrazione_stato["corrente"] is ferma:
                    calibrazione_stato.update(corrente=None, modelli=None)

        def eventi():
            try:
                for ev in ctx.calibra(motore, da_fare, ctx.dati, annulla=ferma, digests=digests,
                                      con_codice=con_codice):
                    yield srv._sse(ev)
                    if ferma.is_set() and ev.get("tipo") == "fine":
                        return
            except Exception as e:  # noqa: BLE001
                _log.warning("calibrazione non riuscita", exc_info=True)
                yield srv._sse({"tipo": "errore", "testo": f"{type(e).__name__}: {e}"[:300]})
            finally:
                ferma.set()
                libera()

        return StreamingResponse(eventi(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    def _alternativa(motore: Motore, modello: str, byte: int | None) -> dict | None:
        """Che cosa usare al posto di un modello che non va: uno già installato («installato»), che Verice in
        automatico sceglie da sé, o il primo più leggero del catalogo («da_scaricare»), che si scarica solo
        se l'utente lo chiede. None se non c'è niente di meglio."""
        motori, c = ctx.consiglio()
        scelto = hardware.modello_per_compito(c, "chat")
        if scelto and not stesso_modello(scelto["nome"], modello):
            return {"installato": scelto["nome"]}
        installati = [n for m in motori for n in m.modelli]
        vetrina = hardware.vetrina_catalogo(ctx.hw_adesso(), installati, ctx.kv()["tipo"], ctx.catalogo_attivo()["cat"],
                                            any(esperti_in_ram(m) for m in motori))
        voce = next((v for v in vetrina if v["per_questo_pc"] and not v["installato"] and "chat" in v["compiti"]
                     and byte and v["byte"] < byte), None)
        return {"da_scaricare": {k: voce[k] for k in ("tag", "nome", "byte")}} if voce and motore.tipo == "ollama" else None

    @router.post("/api/modelli/prova")
    def avvia_prova(r: RichiestaProva):
        motori, _ = ctx.consiglio()                  # riempie la cache con i metadati che servono alla stima
        url = crea_motore("ollama", r.motore_url).url if r.motore_url else None
        motore, modello = next(((m, n) for m in motori if url in (None, m.url) for n in m.modelli
                                if stesso_modello(n, r.modello)), (None, None))
        if motore is None:
            raise HTTPException(404 if motori else 409, "Questo modello non è installato." if motori else
                                "Nessun server di modelli acceso: apri Ollama (o LM Studio, o llama.cpp) e riprova.")
        with ctx.lock_cache:
            voce = ctx.cache["modelli"][(motore.url, modello)]
        if hardware.analizza_tag(modello, voce["info"])["non_generativo"]:
            raise HTTPException(400, f"{modello} non risponde ai messaggi: non c'è niente da provare.")
        with calibrazione_stato["lock"]:
            if calibrazione_stato["corrente"] is not None:
                raise HTTPException(409, "C'è già una prova in corso: aspetta che finisca o fermala.")
        contesto = hardware.analizza_tag(modello, voce["info"])["contesto"]
        finestre = prova_avvio.finestre_da_provare(
            lambda f: hardware.dove_gira(voce, ctx.hw(), f, ctx.kv()["tipo"]) != "non_entra", contesto)
        conf = ctx.configurazione_prova(motore.tipo, (motore.digests or {}).get(modello, ""), motore.versione)
        # Senza i limiti della prova precedente: questa serve proprio a rivederli.
        pulito = Motore(motore.tipo, motore.nome, motore.url)
        if motore.tipo == "ollama":
            pulito.keep_alive = keep_alive_ollama(hardware.keep_alive_predefinito(ctx.hw()))
        controllo = Scaricamento()

        def eventi():
            # Il posto si prende qui e non prima: se la pagina sparisce prima di leggere il primo evento, un
            # generatore mai partito non eseguirebbe il «finally» e la prova resterebbe «in corso» per sempre.
            with calibrazione_stato["lock"]:
                libero = calibrazione_stato["corrente"] is None
                if libero:
                    calibrazione_stato.update(corrente=controllo, modelli=[modello], prova=controllo)
            if not libero:
                yield srv._sse({"tipo": "errore", "testo": "C'è già una prova in corso: aspetta che finisca o fermala."})
                return
            try:
                if not finestre and motore.tipo == "ollama":
                    yield srv._sse({"tipo": "non_provato", "modello": modello,
                                    "testo": "Secondo la stima questo modello non entra nella memoria del computer: "
                                             "non lo provo, per non bloccarlo.",
                                    "alternativa": _alternativa(motore, modello, voce["dimensione"])})
                    return
                ctx.memoria.registra(pulito, modello)         # alla chiusura si scarica come gli altri
                for ev in ctx.prepara_memoria(pulito, modello, "chat", finestre[0] if finestre else None):
                    yield srv._sse(ev)
                for ev in prova_avvio.prova(pulito, modello, finestre, configurazione=conf, cartella=ctx.dati,
                                            controllo=controllo, chat=srv._chat_completa_server,
                                            in_memoria=ctx.in_memoria):
                    if ev["tipo"] == "risultato" and ev["prova"]["esito"] != "funziona":
                        ev = {**ev, "alternativa": _alternativa(motore, modello, voce["dimensione"])}
                    elif ev["tipo"] == "risultato" and r.dopo_download and motore.tipo == "ollama" \
                            and ctx.prove_da_fare(modello, (motore.digests or {}).get(modello, "")) \
                            and ctx.finestre_lunghe(motore, modello):
                        ctx.accoda_prove(motore, [modello])
                        ev = {**ev, "seguito": True}
                    yield srv._sse(ev)
            except Exception as e:  # noqa: BLE001
                _log.warning("prova di avvio non riuscita", exc_info=True)
                yield srv._sse({"tipo": "errore", "testo": f"{type(e).__name__}: {e}"[:300]})
            finally:
                controllo.annulla()
                with calibrazione_stato["lock"]:
                    if calibrazione_stato["corrente"] is controllo:
                        calibrazione_stato.update(corrente=None, modelli=None, prova=None)

        return StreamingResponse(eventi(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @router.post("/api/modelli/prova/annulla")
    def annulla_prova():
        ctx.ferma_prova()
        return {"ok": True}

    @router.get("/api/catalogo/stato")
    def catalogo_stato():
        return ctx.stato_catalogo()

    @router.post("/api/catalogo/aggiorna")
    def aggiorna_catalogo():
        ctx.consenso_online()
        contenuto = lambda cat: {k: cat[k] for k in ("modelli", "preferenze", "preferenze_cpu", "consigliati")}  # noqa: E731
        prima = contenuto(ctx.catalogo_attivo()["cat"])
        try:
            esito = catalogo_remoto.aggiorna_catalogo(ctx.dati, ctx.remoto)
        except catalogo_remoto.ErroreRemoto as e:
            raise HTTPException(502, f"Aggiornamento del catalogo non riuscito: {e}. Resta in uso il catalogo di prima.")
        dopo = ctx.catalogo_attivo()["cat"]
        motori = ctx.scopri_motori()
        vetrina = hardware.vetrina_catalogo(ctx.hw_adesso(), [], ctx.kv()["tipo"], dopo, any(esperti_in_ram(m) for m in motori))
        noti = {m["tag"] for m in prima["modelli"]}
        return {**esito, "stato": ctx.stato_catalogo(), "novita": contenuto(dopo) != prima,
                "nuovi": [m["nome"] for m in dopo["modelli"] if m["tag"] not in noti],
                "catalogo_del": dopo.get("aggiornato_il"), "adatti": sum(v["per_questo_pc"] for v in vetrina),
                "ollama_attivo": any(m.tipo == "ollama" for m in motori)}

    @router.get("/api/catalogo/cerca")
    def cerca_modelli(q: str = ""):
        ctx.consenso_online()
        if catalogo_remoto.ricerca_valida(q) is None:
            raise HTTPException(400, "Ricerca non valida: 1-80 caratteri fra lettere, cifre, spazio e . _ / -")
        try:
            voci = catalogo_remoto.cerca_gguf(q, ctx.hw(), ctx.remoto, ctx.kv()["tipo"])
        except catalogo_remoto.ErroreRemoto as e:
            raise HTTPException(502, f"Ricerca su Hugging Face non riuscita: {e}")
        return {"q": q, "risultati": voci}

    return router
