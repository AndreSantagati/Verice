"""Rotte per conversazioni (CRUD), download artefatti e lettura allegati."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from .. import allegati
from ._contesto import ContestoApp, RichiestaConversazione, base64_file, corpo_json


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    @router.get("/api/conversazioni")
    def elenco():
        return ctx.archivio.elenco()

    @router.post("/api/conversazioni")
    def nuova(corpo: dict | None = None):
        modo = ctx.alias.get((corpo or {}).get("modo", "chat"), (corpo or {}).get("modo", "chat"))
        ctx.esigi_attivo(ctx.registro.vestiti.get(modo) if isinstance(modo, str) else None)
        pid = (corpo or {}).get("progetto_id")
        if pid is not None and not ctx.progetti.esiste(pid):
            raise HTTPException(404, "progetto inesistente")
        return ctx.archivio.nuova(modo if modo in ctx.registro.vestiti else "chat", progetto_id=pid)

    @router.patch("/api/conversazioni/{cid}")
    def modifica_conversazione(cid: str, r: RichiestaConversazione):
        cambi = r.model_dump(exclude_unset=True)
        if not cambi:
            raise HTTPException(400, "Niente da cambiare: servono «titolo» e/o «progetto_id».")
        if "titolo" in cambi and cambi["titolo"] is None:
            raise HTTPException(400, "Il titolo non può essere vuoto.")
        if cambi.get("progetto_id") is not None and not ctx.progetti.esiste(cambi["progetto_id"]):
            raise HTTPException(404, "progetto inesistente")
        try:
            conv = ctx.archivio.aggiorna(cid, **cambi)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {k: conv.get(k) for k in ("id", "titolo", "titolo_manuale", "progetto_id", "modo", "aggiornata")}

    @router.get("/api/conversazioni/{cid}")
    def leggi(cid: str):
        try:
            conv = ctx.archivio.leggi(cid)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        modo = ctx.alias.get(conv.get("modo"), conv.get("modo"))
        conv["modo"] = modo if modo in ctx.registro.vestiti else "chat"
        return conv

    @router.delete("/api/conversazioni/{cid}")
    def elimina(cid: str):
        try:
            ctx.archivio.elimina(cid)
            ctx.artefatti.elimina_conversazione(cid)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        return {"ok": True}

    @router.get("/api/artefatti/{cid}/{aid}")
    def scarica_artefatto(cid: str, aid: str):
        try:
            percorso, nome, mime = ctx.artefatti.trova(cid, aid)
        except KeyError:
            raise HTTPException(404, "file inesistente")
        return FileResponse(percorso, media_type=mime,
                            headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                     "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @router.post("/api/allegati/leggi")
    async def leggi_allegato(request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_ALLEGATO)
        dati = base64_file(corpo)
        try:
            estr = await run_in_threadpool(allegati.estrai_allegato, corpo["nome"], dati, includi_struttura=True)
        except allegati.ErroreAllegato as e:
            raise HTTPException(e.stato_http, str(e))
        risposta = {
            "nome": estr["nome"],
            "estensione": estr["estensione"],
            "testo": estr["testo"],
            "caratteri": estr["caratteri"],
            "troncato": estr["troncato"],
            "avviso": estr["avviso"],
        }
        if estr.get("avvisi_copertura"):
            risposta["avvisi_copertura"] = estr["avvisi_copertura"]
        if estr.get("figure_rilevate"):
            risposta["figure_rilevate"] = estr["figure_rilevate"]
        return risposta

    return router
