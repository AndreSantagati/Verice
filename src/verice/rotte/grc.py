"""Rotte per le metodologie del vestito GRC (delegazione pura via registro, zero import del vestito)."""
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError

from .. import vestiti as V
from ._contesto import ContestoApp, SceltaModello, base64_file, corpo_json


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    def _metodologie(funzione: str, *argomenti):
        v = ctx.registro.vestiti.get("grc")
        if v is None or not callable(getattr(v.istanza, funzione, None)):
            raise HTTPException(404, "Rapporto di rischio non disponibile")
        try:
            return getattr(v.istanza, funzione)(*argomenti)
        except V.ErroreVestito as e:
            raise HTTPException(e.stato_http, str(e))

    @router.get("/api/grc/metodologie")
    def elenco_metodologie():
        return _metodologie("metodologie_elenco")

    @router.post("/api/grc/metodologie")
    async def crea_metodologia(request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_METODOLOGIA, "La metodologia supera la dimensione massima.")
        return _metodologie("metodologia_crea", corpo)

    @router.put("/api/grc/metodologie/{mid}")
    async def aggiorna_metodologia(mid: str, request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_METODOLOGIA, "La metodologia supera la dimensione massima.")
        return _metodologie("metodologia_aggiorna", mid, corpo)

    @router.delete("/api/grc/metodologie/{mid}")
    def elimina_metodologia(mid: str):
        return _metodologie("metodologia_elimina", mid)

    @router.post("/api/grc/metodologie/genera")
    async def genera_metodologia(request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_GENERA, "Il documento supera la dimensione massima (10 MB).")
        try:
            r = SceltaModello(**{k: corpo.get(k) for k in ("motore_tipo", "motore_url", "modello", "keep_alive")})
        except ValidationError:
            raise HTTPException(400, "Richiesta non valida.")
        file = None
        if corpo.get("file") is not None:
            if not isinstance(corpo["file"], dict):
                raise HTTPException(400, "Servono «nome» e «contenuto_b64».")
            file = (corpo["file"]["nome"], base64_file(corpo["file"]))
        v = ctx.vestito_ammesso("grc", "lavoro", automatico=not r.modello)
        compito = v.manifest["compito_hardware"]
        motore, modello, _ = ctx.scelta_modello(r, compito)
        ctx.prepara_memoria(motore, modello, compito, v.manifest.get("num_ctx"))
        return await run_in_threadpool(_metodologie, "metodologia_genera", corpo.get("descrizione") or "", file,
                                       motore, modello)

    @router.get("/api/grc/metodologie/genera/{gid}")
    def stato_generazione(gid: str):
        return _metodologie("metodologia_generazione", gid)

    @router.post("/api/grc/metodologie/genera/{gid}/annulla")
    def annulla_generazione(gid: str):
        return _metodologie("metodologia_genera_annulla", gid)

    @router.get("/api/grc/metodologie/esempio")
    def esempio_metodologia():
        testo, nome = _metodologie("metodologia_esempio")
        return Response(testo, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})

    return router
