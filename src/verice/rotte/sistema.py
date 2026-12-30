"""Rotte di sistema: pagina statica, stato, hardware, impostazioni, vestiti, motori sicurezza, audit LLM e sessione."""
import re
import time

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from .. import VERSIONE, hardware, i18n
from .. import vestiti as V
from ..motori import esperti_in_ram
from ..sessione import id_valido
from ._contesto import ContestoApp, corpo_json


def _motivo_sicuro(testo: str) -> str:
    t = re.sub(r"(?:/[^\s'\"]+|[A-Za-z]:\\[^\s'\"]+)", "<percorso>", str(testo or "")).strip()
    return t[:160]


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    @router.get("/")
    def pagina():
        return FileResponse(srv.STATICI / "index.html", headers={"Cache-Control": "no-store"})

    @router.get("/static/{nome}", include_in_schema=False)
    def statico(nome: str):
        tipo = srv.FILE_STATICI.get(nome)
        if tipo is None:
            raise HTTPException(404, "file inesistente")
        return FileResponse(srv.STATICI / nome, media_type=tipo,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    @router.get("/api/stato")
    def stato():
        pronto, motivo = ctx.docker_stato()
        motori = ctx.scopri_motori()
        loc = ctx.impostazioni.locale()
        return {"versione": VERSIONE, "locale": loc, "i18n": i18n.ui_bundle(loc),
                "motori": [m.a_dict() for m in motori],
                "docker": pronto, "motivo_docker": motivo, "docker_serve": ctx.docker_serve(),
                "cartella_dati": str(ctx.dati), "avvio": ctx.avvio(motori),
                "categorie": ctx.categorie(), "avvisi_motore": ctx.avvisi_motore(motori)}

    @router.get("/api/i18n")
    def leggi_i18n(locale: str | None = None):
        loc = i18n.normalize_locale(locale or ctx.impostazioni.locale())
        return {"locale": loc, "supported": list(i18n.SUPPORTED_LOCALES), "strings": i18n.ui_bundle(loc)}

    @router.get("/api/vestiti")
    def elenco_vestiti():
        _, c = ctx.consiglio()
        amb = ctx.ambiente_richiesta(c["fascia"]["codice"])
        voci = [dict(srv.CHAT)] + [V.a_dict(v, ctx.stato_di(v, amb)) for v in ctx.vestiti_attivi()]
        for voce in voci:
            voce["modello_auto"] = hardware.modello_per_compito(c, voce["compito_hardware"])
        return {"vestiti": voci, "gruppi": V.raggruppa(voci), "fascia": c["fascia"], "scartati": ctx.registro.scartati,
                "alias": ctx.alias, "spenti": ctx.spenti(), "avviso_pacchetti": ctx.avviso_pacchetti()}

    @router.get("/api/vestiti/{vid}/opzioni")
    def opzioni_vestito(vid: str):
        v = ctx.registro.vestiti.get(vid)
        if v is None:
            raise HTTPException(404, "vestito inesistente")
        ctx.esigi_attivo(v)
        if not v.ha("opzioni"):
            return {"disponibile": True, "motivo": ""}
        try:
            return v.istanza.opzioni()
        except Exception as e:  # noqa: BLE001
            return {"disponibile": False, "motivo": f"{type(e).__name__}: {e}"}

    def _gib_in_uso(motori) -> float:
        if hardware.budget_ram_libera(ctx.hw_adesso()) is None:
            return 0.0
        return sum(max(0.0, (v.get("size_gib") or 0.0) - (v.get("size_vram_gib") or 0.0))
                   for m in motori if m.tipo == "ollama" for v in ctx.in_memoria(m)["modelli"])

    @router.get("/api/hardware")
    def computer():
        motori, c = ctx.consiglio()
        installati = [n for m in motori for n in m.modelli]
        ollama = any(m.tipo == "ollama" for m in motori)
        adesso = ctx.hw_adesso(_gib_in_uso(motori))
        moe = any(esperti_in_ram(m) for m in motori)
        in_uso = ctx.compiti_in_uso()
        c["compiti"] = [x for x in c["compiti"] if x["compito"] in in_uso]
        return {"hardware": ctx.hw_adesso(), "kv": ctx.kv(), **c,
                "catalogo": hardware.catalogo_compatibile(ctx.hw(), installati, ctx.kv()["tipo"], ctx.catalogo_attivo()["cat"], moe),
                "vetrina": hardware.vetrina_catalogo(adesso, installati, ctx.kv()["tipo"], ctx.catalogo_attivo()["cat"], moe),
                "ricerche_rapide": hardware.ricerche_rapide(ctx.hw()),
                "catalogo_scaricabile": ollama, "soglie": hardware.soglie_memoria(ctx.hw()),
                "catalogo_stato": ctx.stato_catalogo(), "avvisi_motore": ctx.avvisi_motore(motori)}

    @router.get("/api/impostazioni")
    def leggi_impostazioni():
        return ctx.impostazioni.leggi()

    @router.patch("/api/impostazioni")
    def cambia_impostazioni(corpo: dict):
        if any(f"pacchetto_{p}_attivo" in corpo for p in V.PACCHETTI_OPZIONALI):
            corpo = {**corpo, "pacchetti_scelti": True}
        try:
            return ctx.impostazioni.aggiorna(corpo)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.get("/api/sicurezza/motori")
    def sicurezza_motori():
        """Disponibilità locale dei motori di sicurezza (verice + bandit/semgrep/trivy), offline e senza percorsi."""
        voce_v = ctx.registro.vestiti.get("vuln_scanner")
        ctx.esigi_attivo(voce_v)
        adesso = time.monotonic()
        with ctx.lock_motori_sicurezza:
            if ctx.cache_motori_sicurezza["dati"] is not None and adesso < ctx.cache_motori_sicurezza["scadenza"]:
                return ctx.cache_motori_sicurezza["dati"]
        istanza = voce_v.istanza if voce_v is not None else None
        grezzi = istanza.motori_locali() if istanza is not None and hasattr(istanza, "motori_locali") else []
        voci = [{**m, "motivo": _motivo_sicuro(m.get("motivo") or "")} for m in grezzi]
        risultato = {"motori": voci}
        with ctx.lock_motori_sicurezza:
            ctx.cache_motori_sicurezza["dati"] = risultato
            ctx.cache_motori_sicurezza["scadenza"] = time.monotonic() + 60.0
        return risultato

    @router.get("/api/audit/llm")
    def leggi_audit_llm(limite: int = 50, modello: str | None = None, origine: str | None = None):
        """Registro locale mascherato delle chiamate LLM e riepilogo aggregato."""
        return {
            "voci": ctx.registratore_llm.elenco(limite=limite, modello=modello, origine=origine),
            "riepilogo": ctx.registratore_llm.riepilogo(),
        }

    @router.delete("/api/audit/llm")
    def svuota_audit_llm():
        """Svuota il registro locale delle chiamate LLM."""
        ctx.registratore_llm.svuota()
        return {"ok": True}

    @router.post("/api/sessione/attiva")
    async def sessione_attiva(request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_SESSIONE, "Richiesta non valida.")
        if not id_valido(corpo.get("id")):
            raise HTTPException(400, "Richiesta non valida.")
        return {"auto_chiusura": ctx.sessione.apri(corpo["id"])}

    @router.post("/api/sessione/chiusura", include_in_schema=False)
    async def sessione_chiusura(request: Request):
        if request.headers.get("origin") != f"http://{request.headers.get('host', '')}":
            raise HTTPException(403, "origine non valida")
        corpo = await corpo_json(request, srv.MAX_CORPO_SESSIONE, "Richiesta non valida.")
        if not id_valido(corpo.get("id")) or not ctx.sessione.chiudi(corpo["id"]):
            raise HTTPException(404, "pagina sconosciuta")
        return Response(status_code=204)

    return router
