"""Rotte per i vestiti «lavoro» (processi lunghi con file caricati e download del risultato)."""
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from .. import titoli
from .. import vestiti as V
from ._contesto import ContestoApp, RichiestaLavoro


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    def _chiama(funzione, *argomenti, non_trovato="lavoro inesistente (l'app è stata riavviata?)"):
        try:
            return funzione(*argomenti)
        except KeyError:
            raise HTTPException(404, non_trovato)
        except V.ErroreVestito as e:
            raise HTTPException(e.stato_http, str(e))

    def _lavoro(vid, avvia: bool = False) -> V.Vestito:
        """`avvia`: la rotta fa partire o alimenta un lavoro, quindi vuole lo strumento acceso. Stato,
        annullamento e scarico no."""
        v = ctx.registro.vestiti.get(vid)
        if avvia:
            ctx.esigi_attivo(v)
        if v is None or v.tipo_input != "lavoro":
            raise HTTPException(404, "vestito inesistente")
        return v

    @router.post("/api/vestiti/{vid}/lavori")
    def crea_lavoro(vid: str, r: RichiestaLavoro):
        _lavoro(vid, avvia=True)
        v = ctx.vestito_ammesso(vid, "lavoro", automatico=not r.modello)
        compito = v.manifest["compito_hardware"]
        motore, modello, _ = ctx.scelta_modello(r, compito)
        try:
            conv = ctx.archivio.leggi(r.conversazione)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        ctx.esigi_scrivibile(conv)
        testo, avvisi_progetto, file_progetto = r.testo, [], []
        pid = conv.get("progetto_id")
        if pid and v.manifest.get("contesto_progetto") and ctx.progetti.esiste(pid):
            p = ctx.progetti.leggi(pid)
            if p.get("istruzioni"):
                testo = (testo or "").rstrip() + "\n\nIstruzioni di progetto: " + p["istruzioni"]
                if len(" ".join(testo.split())) > srv.MAX_TESTO_LAVORO_PROGETTO:
                    avvisi_progetto.append("Le istruzioni di progetto non entrano per intero nella descrizione "
                                           "del lavoro: è stata tagliata la parte finale.")
            file_progetto = list(p.get("file") or [])
        liberati = ctx.prepara_memoria(motore, modello, compito, v.manifest.get("num_ctx"))
        risposta = _chiama(v.istanza.crea_lavoro, r.conversazione, testo, dict(r.campi), motore, modello,
                           non_trovato="conversazione inesistente")
        if file_progetto and isinstance(risposta, dict) and risposta.get("id"):
            aggiunti = []
            for f in file_progetto:
                nome = f["nome"] if f["nome"].lower().endswith((".txt", ".md")) else f["nome"] + ".txt"
                try:
                    contenuto = ctx.progetti.testo_file(pid, f["id"]).encode("utf-8")
                    risposta = _chiama(v.istanza.aggiungi_file, risposta["id"], nome, contenuto)
                    aggiunti.append(f["nome"])
                except (KeyError, HTTPException) as e:
                    motivo = e.detail if isinstance(e, HTTPException) else "file non trovato"
                    avvisi_progetto.append(f"File di progetto «{f['nome']}» non aggiunto: {motivo}.")
            risposta = {**risposta, "file_progetto": aggiunti}
        if avvisi_progetto and isinstance(risposta, dict):
            risposta = {**risposta, "avvisi_progetto": avvisi_progetto}
        if liberati and isinstance(risposta, dict):
            risposta = {**risposta, "memoria_liberata": [e["memoria"]["scaricato"] for e in liberati],
                        "memoria_testo": " ".join(e["testo"] for e in liberati)}
        return risposta

    @router.put("/api/vestiti/{vid}/lavori/{lid}/file")
    async def carica_file(vid: str, lid: str, nome: str, request: Request):
        v = _lavoro(vid, avvia=True)
        massimo = min(v.istanza.max_byte_file() if v.ha("max_byte_file") else srv.MAX_BYTE_FILE_DEFAULT,
                      srv.MAX_BYTE_FILE_ASSOLUTO)
        troppo = HTTPException(413, f"file più grande di {massimo // 2**20} MB")
        try:
            dichiarati = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise HTTPException(400, "Content-Length non valido")
        if dichiarati > massimo:
            raise troppo
        pezzi, totale = [], 0
        async for pezzo in request.stream():
            totale += len(pezzo)
            if totale > massimo:
                raise troppo
            pezzi.append(pezzo)
        return await run_in_threadpool(_chiama, v.istanza.aggiungi_file, lid, nome, b"".join(pezzi))

    @router.post("/api/vestiti/{vid}/lavori/{lid}/avvia")
    def avvia_lavoro(vid: str, lid: str):
        v = _lavoro(vid, avvia=True)
        risposta = _chiama(v.istanza.avvia, lid)
        cid = risposta.get("conversazione") if isinstance(risposta, dict) else None
        if isinstance(cid, str):
            try:
                conv = ctx.archivio.leggi(cid)
                if sum(m.get("ruolo") == "utente" for m in conv["messaggi"]) == 1:
                    titolo = titoli.deterministico(vid, v.manifest, {}, None, "", risposta.get("modello") or "",
                                                   campi={"sistema": risposta.get("sistema") or ""})
                    if titolo:
                        ctx.archivio.imposta_titolo_automatico(cid, titolo)
            except (KeyError, ValueError, TypeError):
                pass
        return risposta

    @router.get("/api/vestiti/{vid}/lavori/{lid}")
    def stato_lavoro(vid: str, lid: str):
        return _chiama(_lavoro(vid).istanza.stato_lavoro, lid)

    @router.post("/api/vestiti/{vid}/lavori/{lid}/annulla")
    def annulla_lavoro(vid: str, lid: str):
        return _chiama(_lavoro(vid).istanza.annulla, lid)

    @router.get("/api/vestiti/{vid}/lavori/{lid}/scarica")
    def scarica_lavoro(vid: str, lid: str):
        testo, nome, tipo = _chiama(_lavoro(vid).istanza.scarica, lid)
        nome = re.sub(r"[^\w.\-]", "_", nome)[:120] or "risultato.txt"
        return PlainTextResponse(testo, media_type=tipo,
                                 headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                          "Cache-Control": "no-store"})

    return router
