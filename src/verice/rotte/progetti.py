"""Rotte per progetti (cartelle di chat con istruzioni, file comuni e cartella locale)."""
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from .. import allegati
from ..progetti import MAX_BYTE_FILE_PROGETTO, ErroreProgetto
from ._contesto import ContestoApp, RichiestaProgetto, base64_file, corpo_json


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    def _progetto(funzione, *argomenti):
        try:
            return funzione(*argomenti)
        except KeyError:
            raise HTTPException(404, "progetto inesistente")
        except ErroreProgetto as e:
            raise HTTPException(e.stato_http, str(e))
        except allegati.ErroreAllegato as e:
            raise HTTPException(e.stato_http, str(e))

    def _con_conteggi(p: dict, chat: dict | None = None) -> dict:
        if chat is None:
            chat = {}
            for v in ctx.archivio.elenco():
                if v.get("progetto_id"):
                    chat[v["progetto_id"]] = chat.get(v["progetto_id"], 0) + 1
        return {
            **p,
            "cartella_locale": p.get("cartella_locale"),
            "stato_cartella": ctx.progetti.stato_cartella(p),
            "chat": chat.get(p["id"], 0),
        }

    @router.get("/api/progetti")
    def elenco_progetti():
        chat: dict[str, int] = {}
        for v in ctx.archivio.elenco():
            if v.get("progetto_id"):
                chat[v["progetto_id"]] = chat.get(v["progetto_id"], 0) + 1
        return [_con_conteggi(p, chat) for p in ctx.progetti.elenco()]

    @router.post("/api/progetti")
    def crea_progetto(r: RichiestaProgetto):
        p = _progetto(ctx.progetti.crea, r.nome, r.istruzioni, r.cartella_locale)
        if p.get("cartella_locale"):
            ctx.accoda_compilazione_progetto(p["id"])
        return _con_conteggi(p)

    @router.get("/api/progetti/{pid}")
    def leggi_progetto(pid: str):
        return _con_conteggi(_progetto(ctx.progetti.leggi, pid))

    @router.patch("/api/progetti/{pid}")
    def modifica_progetto(pid: str, r: RichiestaProgetto):
        kw = {"cartella_locale": r.cartella_locale} if "cartella_locale" in r.model_fields_set else {}
        p = _progetto(lambda: ctx.progetti.aggiorna(pid, r.nome, r.istruzioni, **kw))
        if p.get("cartella_locale") or p.get("file"):
            ctx.accoda_compilazione_progetto(pid)
        return _con_conteggi(p)

    @router.delete("/api/progetti/{pid}")
    def elimina_progetto(pid: str):
        _progetto(ctx.progetti.elimina, pid)
        return {"ok": True, "chat_liberate": ctx.archivio.stacca_progetto(pid)}

    @router.post("/api/progetti/{pid}/file")
    async def carica_file_progetto(pid: str, request: Request):
        tipo = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if tipo == "application/octet-stream":
            nome_grezzo = request.headers.get("x-file-name") or ""
            try:
                nome = unquote(nome_grezzo).strip()
            except Exception as e:  # noqa: BLE001
                raise HTTPException(400, "Header X-File-Name non valido.") from e
            if not nome:
                raise HTTPException(400, "Manca il nome del file nell'header X-File-Name.")
            troppo = HTTPException(413, f"file più grande di {MAX_BYTE_FILE_PROGETTO // 2**20} MB")
            try:
                dichiarati = int(request.headers.get("content-length") or 0)
            except ValueError:
                raise HTTPException(400, "Content-Length non valido")
            if dichiarati > MAX_BYTE_FILE_PROGETTO:
                raise troppo
            pezzi, totale = [], 0
            async for pezzo in request.stream():
                totale += len(pezzo)
                if totale > MAX_BYTE_FILE_PROGETTO:
                    raise troppo
                pezzi.append(pezzo)
            dati = b"".join(pezzi)
        else:
            corpo = await corpo_json(request, srv.MAX_CORPO_ALLEGATO)
            dati = base64_file(corpo)
            nome = corpo["nome"]
        p, voce = await run_in_threadpool(_progetto, ctx.progetti.aggiungi_file, pid, nome, dati)
        ctx.accoda_compilazione_progetto(pid)
        return {"progetto": _con_conteggi(p), "file": voce}

    @router.delete("/api/progetti/{pid}/file/{fid}")
    def rimuovi_file_progetto(pid: str, fid: str):
        try:
            p = ctx.progetti.rimuovi_file(pid, fid)
            ctx.accoda_compilazione_progetto(pid)
            return _con_conteggi(p)
        except KeyError:
            raise HTTPException(404, "file o progetto inesistente")

    return router
