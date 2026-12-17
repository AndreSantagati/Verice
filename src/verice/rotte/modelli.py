"""Rotte per modelli locali: download Ollama, memoria, micro-calibrazione e catalogo online (opt-in)."""
import asyncio
import logging
import queue
import threading

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .. import calibrazione, catalogo_remoto, hardware
from ..motori import KEEP_ALIVE_AMMESSI, Motore, nome_modello_valido
from ._contesto import (ContestoApp, RichiestaCalibrazione, RichiestaMemoria, RichiestaScarica,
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
            for v in calibrazione.stato_modelli(ctx.dati, [(n, digests.get(n, "")) for n in m.modelli]):
                voci.append({**v, "motore_url": m.url, "motore_nome": m.nome, "motore_tipo": m.tipo})
        return voci, gestibile

    @router.get("/api/modelli/calibrazione")
    def stato_calibrazione():
        voci, gestibile = _voci_calibrazione()
        with calibrazione_stato["lock"]:
            in_corso = list(calibrazione_stato["modelli"] or ()) if calibrazione_stato["corrente"] else None
        return {"modelli": voci, "gestibile": gestibile, "in_corso": in_corso,
                "soglia_lento": calibrazione.VELOCITA_LENTA, "velocita_piena": calibrazione.VELOCITA_PIENA,
                "prove": list(calibrazione.PROVE)}

    @router.post("/api/modelli/calibra")
    def avvia_calibrazione(r: RichiestaCalibrazione):
        motore, digests = _ollama_per_calibrare(r.motore_url)
        if r.modello is not None:
            if not nome_modello_valido(r.modello):
                raise HTTPException(400, "nome di modello non valido")
            if r.modello not in motore.modelli:
                raise HTTPException(404, f"{r.modello} non è installato su {motore.nome}")
            da_fare = [r.modello]
        else:
            voci = {v["nome"]: v for v in calibrazione.stato_modelli(
                ctx.dati, [(n, digests.get(n, "")) for n in motore.modelli])}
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
                for ev in ctx.calibra(motore, da_fare, ctx.dati, annulla=ferma, digests=digests):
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
        vetrina = hardware.vetrina_catalogo(ctx.hw_adesso(), [], ctx.kv()["tipo"], dopo)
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
