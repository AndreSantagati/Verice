"""FastAPI routes for Verice v0.3's Epistemic Compiler, Source Inspector, Read-Only SQL, Ledger & Audit.

Zero imports from `verice.vestiti` (strictly core layer).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .. import epistemic as EP
from .. import export_workpaper as EW
from .. import i18n, mcp_server
from ..epistemic.second_check import TOP_TOKENS, chars_for_window
from ..motori import GRADINI_FINESTRA, MARGINE_RISPOSTA_CHAT, finestra_a_gradini, stima_token
from ..progetti import budget_documenti_interi
from ._contesto import ContestoApp, SceltaModello, corpo_json


class RichiestaSQL(BaseModel):
    sql: str = Field(..., min_length=1, max_length=4000)
    max_rows: int = Field(200, ge=1, le=1000)


class RichiestaLedger(BaseModel):
    fingerprint: str = Field(..., min_length=4, max_length=64)
    action: str
    note: str = Field("", max_length=400)
    claim_preview: str = Field("", max_length=240)
    claim: str = Field("", max_length=4000)   # whole text: with it the answer says what the claim is worth now
    span_id: str = Field("", max_length=40)


class RichiestaCompile(SceltaModello):
    tier1_max_spans: int = Field(0, ge=0, le=30)


class RichiestaOCR(SceltaModello):
    doc_id: Optional[str] = None
    max_pages: int = Field(10, ge=1, le=15)


class RichiestaAudit(SceltaModello):
    draft_text: str = Field(..., min_length=1, max_length=250_000)
    deterministic_only: bool = False
    max_claims: int = Field(40, ge=1, le=80)
    conversazione: Optional[str] = None


class RichiestaExport(BaseModel):
    format: str = Field("xlsx", pattern="^(xlsx|docx|md)$")
    audit_results: list[dict] = Field(default_factory=list, max_length=500)
    draft_text: str = Field("", max_length=250_000)
    claims_unchecked: Optional[int] = Field(None, ge=0)
    sentences_not_checkable: Optional[int] = Field(None, ge=0)


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    def _open_project_store(pid: str) -> EP.EpistemicStore:
        if not ctx.progetti.esiste(pid):
            raise HTTPException(404, "Project not found.")
        try:
            return EP.compile_project_tier0(ctx.dati, ctx.progetti, pid)
        except KeyError:
            raise HTTPException(404, "Project not found.") from None

    @router.get("/api/epistemic/{pid}/status")
    def epistemic_status(pid: str):
        with _open_project_store(pid) as store:
            with store._lock:
                docs = [
                    dict(r)
                    for r in store.db.execute(
                        "SELECT doc_id, filename, doc_type, page_count, revision_rank, revision_label, "
                        "is_superseded, tier1_status FROM documents ORDER BY filename"
                    ).fetchall()
                ]
                gaps = [
                    dict(r)
                    for r in store.db.execute(
                        "SELECT cg.*, d.filename FROM coverage_gaps cg "
                        "JOIN documents d ON d.doc_id = cg.doc_id ORDER BY cg.gap_id"
                    ).fetchall()
                ]
            return {
                "project_id": pid,
                "summary": store.summary(),
                "documents": docs,
                "tables": EP.list_tables_schema(store, include_superseded=True),
                "coverage_gaps": gaps,
                "background": ctx.sottofondo.stato(),
            }

    @router.post("/api/epistemic/{pid}/compile")
    def epistemic_compile(pid: str, r: RichiestaCompile):
        locale = ctx.impostazioni.leggi().get("locale", "en")
        with _open_project_store(pid) as store:
            tier1_res = None
            if r.tier1_max_spans > 0:
                motore, modello, _ = ctx.scelta_modello(r, "sicurezza_analisi")

                def _llm(msgs: list[dict], schema: dict) -> str:
                    txt, _ = srv._chat_completa_server(
                        motore, modello, msgs, temperatura=0.0, max_token=480, schema=schema
                    )
                    return txt

                tier1_res = EP.compile_tier1_slice(
                    store, llm_call=_llm, locale=locale, max_spans=r.tier1_max_spans
                )
            return {
                "project_id": pid,
                "summary": store.summary(),
                "tier1": tier1_res,
            }

    @router.get("/api/epistemic/{pid}/span/{span_id}")
    def epistemic_span(pid: str, span_id: str):
        with _open_project_store(pid) as store:
            info = EP.inspect_span(store, span_id)
            if info is None:
                raise HTTPException(404, f"Span {span_id!r} not found.")
            return info

    @router.get("/api/epistemic/{pid}/table/{table_id}")
    def epistemic_table(pid: str, table_id: str, row: Optional[int] = None, radius: int = 25):
        with _open_project_store(pid) as store:
            info = EP.inspect_table_window(store, table_id, focus_row=row, radius=radius)
            if info is None:
                raise HTTPException(404, f"Table {table_id!r} not found.")
            return info

    @router.get("/api/epistemic/{pid}/page/{doc_id}/{page_num}")
    def epistemic_pdf_page(pid: str, doc_id: str, page_num: int, dpi: int = 140):
        with _open_project_store(pid) as store:
            with store._lock:
                doc = store.db.execute(
                    "SELECT filename, doc_type, source_path FROM documents WHERE doc_id = ?", (doc_id,)
                ).fetchone()
        if doc is None:
            raise HTTPException(404, "Document not found.")
        if doc["doc_type"] != "pdf":
            raise HTTPException(400, "Page image rendering is only available for PDF documents.")
        src_path = doc["source_path"]
        if not src_path or not Path(src_path).is_file():
            raise HTTPException(404, "Original PDF binary is not available for rendering.")
        try:
            rendered = EP.render_pdf_page_png(Path(src_path).read_bytes(), page_num, dpi=dpi)
        except IndexError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return Response(
            content=rendered["png_bytes"],
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "X-Page-Width-Pt": str(rendered["width_pt"]),
                "X-Page-Height-Pt": str(rendered["height_pt"]),
                "X-Page-Count": str(rendered["page_count"]),
            },
        )

    @router.post("/api/epistemic/{pid}/sql")
    def epistemic_sql(pid: str, r: RichiestaSQL):
        with _open_project_store(pid) as store:
            try:
                return EP.query_table_sql(store, r.sql, max_rows=r.max_rows)
            except EP.EpistemicSQLTimeoutError as e:
                raise HTTPException(408, str(e)) from None
            except EP.EpistemicSQLError as e:
                raise HTTPException(400, str(e)) from None

    @router.get("/api/epistemic/{pid}/ledger")
    def epistemic_list_ledger(pid: str):
        with _open_project_store(pid) as store:
            return {"entries": store.list_human_ledger()}

    @router.post("/api/epistemic/{pid}/ledger")
    def epistemic_record_ledger(pid: str, r: RichiestaLedger):
        with _open_project_store(pid) as store:
            try:
                entry = store.record_human_judgment(
                    fingerprint=r.fingerprint,
                    action=r.action,
                    note=r.note,
                    claim_preview=r.claim_preview,
                    span_id=r.span_id,
                )
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            # Another source may contradict the claim too: the page must not show it as verified
            item = EP.verify_claim(store, r.claim) if r.claim.strip() else None
            return {"ok": True, "entry": entry, "item": item}

    @router.post("/api/epistemic/{pid}/ocr")
    def epistemic_ocr(pid: str, r: RichiestaOCR):
        with _open_project_store(pid) as store:
            with store._lock:
                if r.doc_id:
                    doc_ids = [r.doc_id]
                else:
                    doc_ids = [
                        row["doc_id"]
                        for row in store.db.execute(
                            "SELECT DISTINCT doc_id FROM coverage_gaps "
                            "WHERE gap_type = 'scanned_page_unocred' AND resolved_by_ocr = 0"
                        ).fetchall()
                    ]
            if not doc_ids:
                return {"ok": True, "pages_ocred": 0, "documents": []}

            vision_fn = None
            if r.modello:
                motore, modello, _ = ctx.scelta_modello(r, "chat")
                vision_fn = EP.make_ollama_vision_ocr_fn(motore, modello)
            else:
                alt = ctx.modello_che_vede("")
                if alt is not None:
                    motore, modello, _ = alt
                    ctx.memoria.registra(motore, modello)
                    vision_fn = EP.make_ollama_vision_ocr_fn(motore, modello)

            results = []
            total_pages = 0
            for did in doc_ids:
                try:
                    res = EP.run_local_ocr(store, doc_id=did, vision_fn=vision_fn, max_pages=r.max_pages)
                    results.append(res)
                    total_pages += int(res.get("pages_ocred") or 0)
                except (KeyError, FileNotFoundError) as e:
                    results.append({"doc_id": did, "pages_ocred": 0, "error": str(e)})
            return {"ok": True, "pages_ocred": total_pages, "documents": results, "summary": store.summary()}

    @router.post("/api/epistemic/{pid}/audit")
    def epistemic_audit(pid: str, r: RichiestaAudit):
        if not ctx.progetti.esiste(pid):
            raise HTTPException(404, "Project not found.")
        locale = i18n.normalize_locale(ctx.impostazioni.leggi().get("locale", "en"))

        motore = None
        modello = None
        if not r.deterministic_only:
            motore, modello, _ = ctx.scelta_modello(r, "sicurezza_analisi")

        controllo = srv.Scaricamento()

        def _stream_events():
            with EP.compile_project_tier0(ctx.dati, ctx.progetti, pid) as store:
                llm_fn, documenti, secondo = None, [], None
                if motore is not None and modello is not None:
                    comoda = ctx.finestra_comoda(motore, modello, GRADINI_FINESTRA[-1])
                    frasi = [c["text"] for c in EP.scan_draft(r.draft_text, every_statement=True)[0][:r.max_claims]]
                    documenti = EP.whole_documents_for(store, frasi, budget_documenti_interi(comoda))
                    testo = "".join(sp["verbatim_masked"] + " " * 12 for sp in documenti)
                    finestra = finestra_a_gradini(stima_token([{"content": testo}]), MARGINE_RISPOSTA_CHAT, 8192)
                    for mem_ev in ctx.prepara_memoria(motore, modello, "sicurezza_analisi", finestra):
                        yield srv._sse(mem_ev)

                    def _call(msgs: list[dict], schema: dict) -> str:
                        txt, _ = srv._chat_completa_server(
                            motore,
                            modello,
                            msgs,
                            temperatura=0.0,
                            max_token=420,
                            finestra=finestra if motore.tipo == "ollama" else None,
                            schema=schema,
                            traccia=controllo.traccia,
                        )
                        return txt

                    llm_fn = _call
                    soglia = EP.calibrated_threshold(ctx.digest_modello(motore.url, modello))
                    if soglia is not None:
                        def _prime_lettere(msgs: list[dict]) -> list[dict] | None:
                            _, fine = srv._chat_completa_server(
                                motore, modello, msgs, temperatura=0.0, max_token=1, top_logprobs=TOP_TOKENS,
                                finestra=finestra if motore.tipo == "ollama" else None, traccia=controllo.traccia,
                            )
                            return fine.get("primo_token")

                        # Stessa finestra della verifica: cambiarla farebbe ricaricare il modello a ogni frase
                        secondo = EP.SecondCheck(_prime_lettere, soglia, max_chars=chars_for_window(finestra))

                for ev in EP.audit_draft_stream(
                    store,
                    r.draft_text,
                    llm_call=llm_fn,
                    locale=locale,
                    max_claims=r.max_claims,
                    should_stop=controllo.annullato.is_set,
                    documents=documenti,
                    second_check=secondo,
                ):
                    yield srv._sse(ev)

        async def _flusso():
            gen = _stream_events()
            try:
                while True:
                    chunk = await anyio.to_thread.run_sync(srv._prossimo, gen, abandon_on_cancel=True)
                    if chunk is srv._FINITO:
                        return
                    yield chunk
            finally:
                controllo.annulla()
                with anyio.CancelScope(shield=True):
                    await run_in_threadpool(srv._chiudi_generatore, gen, srv.ATTESA_CHIUSURA_CHAT_S)

        return StreamingResponse(_flusso(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @router.post("/api/epistemic/{pid}/export")
    def epistemic_export(pid: str, r: RichiestaExport):
        if not ctx.progetti.esiste(pid):
            raise HTTPException(404, "Project not found.")
        proj = ctx.progetti.leggi(pid)
        project_name = str(proj.get("nome") or pid)
        locale = i18n.normalize_locale(ctx.impostazioni.leggi().get("locale", "en"))

        with _open_project_store(pid) as store:
            summary = store.summary()
            with store._lock:
                gaps = [
                    dict(row)
                    for row in store.db.execute(
                        "SELECT cg.*, d.filename FROM coverage_gaps cg "
                        "JOIN documents d ON d.doc_id = cg.doc_id ORDER BY cg.gap_id"
                    ).fetchall()
                ]

            results = [dict(x) for x in r.audit_results if isinstance(x, dict)]
            audited = True
            claims_unchecked = r.claims_unchecked
            not_checkable = r.sentences_not_checkable
            if not results and r.draft_text.strip():
                for ev in EP.audit_draft_stream(store, r.draft_text, llm_call=None, locale=locale):
                    if ev.get("type") == "claim_verdict":
                        results.append(ev["item"])
                    elif ev.get("type") == "complete":
                        claims_unchecked = ev["summary"]["claims_unchecked"]
                        not_checkable = ev["summary"]["sentences_not_checkable"]
            elif not results:
                # No audit was run: list what the project holds, without giving any verdict on it
                audited = False
                for entry in store.list_human_ledger():
                    results.append({
                        "verdict": EW.ANALYST_DECISION,
                        "stage": "human_ledger",
                        "claim": entry["claim_preview"],
                        "evidence_span_id": entry["span_id"],
                        "reasoning": f"{entry['action']}: {entry['note']}" if entry["note"] else entry["action"],
                    })
                with store._lock:
                    obs = store.db.execute(
                        """
                        SELECT c.entity_key, c.attribute, c.value_raw, c.span_id, d.filename, s.verbatim_masked
                        FROM claims c
                        JOIN spans s ON s.span_id = c.span_id
                        JOIN documents d ON d.doc_id = s.doc_id
                        WHERE c.is_superseded = 0
                        ORDER BY c.claim_id ASC
                        LIMIT 100
                        """
                    ).fetchall()
                for row in obs:
                    results.append({
                        "verdict": EW.NOT_AUDITED,
                        "stage": "compiled_corpus",
                        "claim": f"{row['entity_key']} · {row['attribute']}: {row['value_raw']}",
                        "evidence_span_id": row["span_id"],
                        "evidence_filename": row["filename"],
                        "evidence_verbatim": row["verbatim_masked"],
                        "reasoning": "Read from the document, not checked against anything",
                    })

        scope = {"audited": audited, "claims_unchecked": claims_unchecked, "sentences_not_checkable": not_checkable}
        slug = EW.safe_filename_slug(project_name)
        fmt = r.format.lower()
        if fmt == "xlsx":
            payload = EW.export_workpaper_xlsx(
                project_name=project_name,
                summary=summary,
                audit_results=results,
                coverage_gaps=gaps,
                locale=locale,
                scope=scope,
            )
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif fmt == "docx":
            payload = EW.export_workpaper_docx(
                project_name=project_name,
                summary=summary,
                audit_results=results,
                coverage_gaps=gaps,
                locale=locale,
                scope=scope,
            )
            mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            payload = EW.export_workpaper_markdown(
                project_name=project_name,
                summary=summary,
                audit_results=results,
                coverage_gaps=gaps,
                locale=locale,
                scope=scope,
            )
            mime = "text/markdown; charset=utf-8"

        return Response(
            content=payload,
            media_type=mime,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{slug}_workpaper.{fmt}"',
            },
        )

    mcp_dispatcher = mcp_server.VericeMCPDispatcher(data_dir=ctx.dati, progetti=ctx.progetti)

    @router.post("/api/mcp")
    async def epistemic_mcp_http(request: Request):
        payload = await corpo_json(request, 2 * 1024 * 1024, "Invalid JSON-RPC payload.")
        resp = await run_in_threadpool(mcp_dispatcher.handle_jsonrpc, payload)
        if resp is None:
            return Response(status_code=202)
        return JSONResponse(resp, headers={"Cache-Control": "no-store"})

    return router
