"""Rotte SSE di chat (chat libera e vestiti «chat») e revisione mirata delle risposte incerte."""
import json
import logging
import time

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from .. import allegati, memoria_chat, ricerca_mirata, titoli
from .. import vestiti as V
from ..calibrazione import normalizza
from ..lingua import istruzione_lingua
from ..motori import (GRADINI_FINESTRA, MARGINE_RISPOSTA_CHAT, TOKEN_PER_IMMAGINE,
                      ImmaginiNonSupportate, finestra_a_gradini, keep_alive_ollama,
                      stima_token, stima_token_prudente)
from ._contesto import ContestoApp, RichiestaChat, RichiestaRevisioneAmbigui, corpo_json

_log = logging.getLogger(__name__)


def crea_router(ctx: ContestoApp) -> APIRouter:
    router = APIRouter()
    srv = ctx.srv

    @router.post("/api/chat")
    async def chat(request: Request):
        corpo = await corpo_json(request, srv.MAX_CORPO_CHAT, srv.AVVISO_CORPO_CHAT)
        try:
            r = RichiestaChat.model_validate(corpo)
        except ValidationError as e:
            raise RequestValidationError(e.errors()) from None
        return await run_in_threadpool(_chat, r)

    def _chat(r: RichiestaChat):
        r.modo = ctx.alias.get(r.modo, r.modo)
        vestito = None if r.modo == "chat" else ctx.vestito_ammesso(r.modo, "chat", automatico=not r.modello)
        compito = vestito.manifest["compito_hardware"] if vestito else "chat"
        if r.immagini and vestito is not None:
            raise HTTPException(400, "Le immagini sono supportate solo in Chat: torna alla Chat per allegarle.")
        ragionamento = bool(r.ragionamento) and vestito is None
        immagini_motore: list[dict] = []
        meta_immagini: list[dict] = []
        if r.immagini:
            try:
                immagini_motore, meta_immagini = allegati.prepara_immagini([i.model_dump() for i in r.immagini])
            except allegati.ErroreAllegato as e:
                raise HTTPException(e.stato_http, str(e))
        motore, modello, auto = ctx.scelta_modello(r, compito)
        if immagini_motore and "vision" not in (ctx.capacita_modello(motore, modello) or ["vision"]):
            alternativa = ctx.modello_che_vede(modello) if auto is not None else None
            if alternativa is None:
                raise HTTPException(400, f"Il modello {modello} non vede le immagini. Scegli un modello che le "
                                         "supporta, come gemma4 o qwen3.5, oppure togli le immagini.")
            motore, nuovo, dove = alternativa
            if motore.tipo == "ollama":
                motore.keep_alive = keep_alive_ollama(ctx.keep_alive_di(r))
            ctx.applica_limiti(motore)
            ctx.memoria.registra(motore, nuovo)
            auto = dict(auto, nome=nuovo, dove=dove, misurato=False,
                        nota=f"{modello} non vede le immagini: per questo messaggio uso {nuovo}.")
            modello = nuovo
        try:
            conv = ctx.archivio.leggi(r.conversazione)
        except KeyError:
            raise HTTPException(404, "conversazione inesistente")
        ctx.esigi_scrivibile(conv)
        testo_utente = (r.testo or "").strip()
        if not testo_utente and not r.allegati and not immagini_motore:
            raise HTTPException(400, "Scrivi un messaggio o allega almeno un file.")
        avvisi_allegati: list[str] = []
        extra_utente: dict = {}
        if r.allegati:
            try:
                testo_effettivo, meta_allegati, avvisi_allegati = allegati.prepara_allegati(
                    [a.model_dump() for a in r.allegati], testo_utente,
                )
            except allegati.ErroreAllegato as e:
                raise HTTPException(e.stato_http, str(e))
            extra_utente = {"allegati": meta_allegati, "testo_utente": testo_utente}
        else:
            testo_effettivo = r.testo
        if meta_immagini:
            extra_utente.update(immagini=meta_immagini, testo_utente=testo_utente)
        storia_completa = [{"role": "user" if m["ruolo"] == "utente" else "assistant",
                            "content": m["testo"] + srv.nota_immagini(m)} for m in conv["messaggi"]]
        storia = storia_completa[-srv.MAX_MESSAGGI_STORIA:]
        precedente = max((m.get("num_ctx") or 0 for m in conv["messaggi"] if isinstance(m.get("num_ctx"), int)),
                         default=0)
        primo_turno = not any(m.get("ruolo") == "utente" for m in conv["messaggi"])
        eventi_piano: list[dict] = []
        piano_ricerca: ricerca_mirata.Piano = []
        finestra_piano = 0

        def _chiedi_parole(messaggi: list[dict]) -> str:
            nonlocal finestra_piano
            finestra_piano = max(ctx.finestra_modello(motore, modello, srv.TETTO_STORIA_CHAT), precedente)
            finestra = finestra_piano or None
            eventi_piano.extend(ctx.prepara_memoria(motore, modello, compito, finestra))
            testo, _ = srv._chat_completa_server(motore, modello, messaggi, temperatura=0.0, finestra=finestra,
                                                 max_token=ricerca_mirata.MAX_TOKEN_PIANO,
                                                 schema_json=ricerca_mirata.SCHEMA_PIANO,
                                                 timeout=ricerca_mirata.ATTESA_PIANO_S)
            return testo

        def _pianifica(domanda: str, documenti: list[dict]) -> ricerca_mirata.Piano:
            return ricerca_mirata.crea_piano(domanda, documenti, _chiedi_parole)

        progetto, avvisi_progetto = ctx.blocco_progetto(
            conv, vestito, srv.TETTO_STORIA_CHAT if vestito is None
            else max(vestito.manifest.get("num_ctx") or 0, precedente) or None,
            domanda=testo_utente,
            finestra_interi=ctx.finestra_comoda(motore, modello, srv.TETTO_STORIA_CHAT) if vestito is None else 0,
            pianifica=_pianifica if vestito is None else None, ricerche=piano_ricerca)
        epistemic_meta: dict | None = None
        epistemic_addon = ""
        pid_conv = conv.get("progetto_id")
        if vestito is None and pid_conv and ctx.progetti.esiste(pid_conv):
            try:
                from .. import epistemic as EP
                with EP.compile_project_tier0(ctx.dati, ctx.progetti, pid_conv) as ep_store:
                    summary_ep = ep_store.summary()
                    if summary_ep["documents"] > 0:
                        built = EP.build_verified_context(
                            ep_store, testo_utente or testo_effettivo, budget_chars=5500, top_k=10,
                            searches=piano_ricerca,
                        )
                        if built["span_map"]:
                            # If `progetto` already injected full prose text and there are no structured tables,
                            # waivers, superseded docs, or coverage gaps, attach a compact citation anchor index
                            # (~400 chars) instead of duplicating entire paragraphs in KV cache.
                            has_structural = (
                                summary_ep["tables"] > 0
                                or summary_ep["superseded_documents"] > 0
                                or summary_ep["xrefs"] > 0
                                or summary_ep["coverage_gaps_unresolved"] > 0
                            )
                            if has_structural or not progetto:
                                epistemic_addon = (
                                    "\n\n## Epistemic Citation Index (cite [S#], [T#:r#], [F#] for factual claims)\n"
                                    + built["context_text"]
                                )
                            else:
                                anchors = [
                                    f"- [{sid}] {m['filename']}"
                                    + (f" · {m['section_path']}" if m.get("section_path") else "")
                                    + (f" (p.{m['page_num']})" if m.get("page_num") else "")
                                    for sid, m in list(built["span_map"].items())[:10]
                                ]
                                epistemic_addon = (
                                    "\n\n## Epistemic Citation Anchors (cite [S#] when referencing project facts)\n"
                                    + "\n".join(anchors)
                                )
                        epistemic_meta = {
                            "project_id": pid_conv,
                            "spans": built["span_map"],
                            "coverage_receipt": built["coverage_receipt"],
                        }
            except Exception:  # noqa: BLE001 — epistemic enrichment must never fail normal chat
                _log.debug("epistemic enrichment in chat skipped", exc_info=True)
        ctx.archivio.aggiungi(r.conversazione, "utente", testo_effettivo, modo=r.modo, **extra_utente)
        max_token = max(256, min(r.max_token, 16384))
        docker_ok = ctx.docker_stato()[0]
        controllo = srv.Scaricamento()
        avvisi_scheletro = list(avvisi_allegati) + avvisi_progetto
        opzioni: dict = {}
        if vestito is None:
            passati = [m.get("testo_utente") or m["testo"] for m in conv["messaggi"] if m["ruolo"] == "utente"]
            prompt_chat = srv.PROMPT_CHAT + progetto + epistemic_addon + istruzione_lingua(
                testo_utente, passati, con_documenti=bool(progetto))
            riassunto_iniziale = memoria_chat.leggi_riassunto(conv, len(storia_completa))
            prova = ctx.prove_avvio(motore).get(normalizza(modello)) or {}
            massima, fluida = prova.get("finestra_max"), prova.get("finestra_fluida")
            # Se il modello ha già cercato le parole, la risposta tiene la stessa finestra: con un num_ctx diverso
            # Ollama lo ricaricherebbe
            finestra_bersaglio = max(GRADINI_FINESTRA[0], precedente, finestra_piano)
            if progetto:
                fissi = stima_token_prudente([{"role": "system", "content": srv.PROMPT_CHAT + progetto}])
                finestra_bersaglio = finestra_a_gradini(2 * fissi, min(max_token, MARGINE_RISPOSTA_CHAT),
                                                        finestra_bersaglio)
            piano = memoria_chat.piano_compressione(
                prompt_chat, storia_completa, testo_effettivo, riassunto_iniziale, max_token, finestra_bersaglio,
                token_extra=TOKEN_PER_IMMAGINE * len(immagini_motore),
            )

            def _prepara_prompt_chat(riassunto_corrente):
                coperti = riassunto_corrente["messaggi_coperti"] if riassunto_corrente else 0
                sistema = memoria_chat.sistema_con_riassunto(prompt_chat, riassunto_corrente)
                attivi = storia_completa[coperti:] if coperti else storia
                tenuti, omessi_ = srv.pota_storia(sistema, attivi, testo_effettivo, max_token,
                                                  min(srv.TETTO_STORIA_CHAT, massima or srv.TETTO_STORIA_CHAT),
                                                  immagini=immagini_motore)
                corrente = {"role": "user", "content": testo_effettivo}
                if immagini_motore:
                    corrente["immagini"] = immagini_motore
                msgs = [{"role": "system", "content": sistema}, *tenuti, corrente]
                fin = (finestra_a_gradini(stima_token(msgs), min(max_token, MARGINE_RISPOSTA_CHAT),
                                          max(precedente, finestra_bersaglio))
                       if motore.tipo == "ollama" else None)
                margine = min(max_token, MARGINE_RISPOSTA_CHAT)
                if fin and fluida and precedente <= fluida < fin and stima_token_prudente(msgs) + margine <= fluida:
                    # Nella prova di avvio le finestre più grandi erano lente: si resta su quella fluida finché
                    # il prompt ci sta. Se non ci sta si sale lo stesso: meglio lento che un testo tagliato.
                    fin = fluida
                return msgs, omessi_, min(fin, massima) if fin and massima else fin

            if piano.comprimi:
                messaggi_chat, omessi_chat, finestra_chat = None, 0, None
                finestra_memoria = finestra_bersaglio if motore.tipo == "ollama" else None
            else:
                messaggi_chat, omessi_chat, finestra_chat = _prepara_prompt_chat(riassunto_iniziale)
                if omessi_chat:
                    avvisi_scheletro.append(srv.avviso_storia_potata(omessi_chat))
                finestra_memoria = finestra_chat
        else:
            minimo = max(vestito.manifest.get("num_ctx") or 0, precedente) or None
            opzioni = V.opzioni_messaggio(vestito.manifest, r.opzioni)
            finestra_memoria = minimo

        def eventi():
            parti, pensieri, fine, inizio = [], [], {}, time.monotonic()
            sorgente = None
            salvata = False

            def chiudi_sorgente():
                if sorgente is not None:
                    try:
                        sorgente.close()
                    except Exception:  # noqa: BLE001
                        pass

            def salva_risposta():
                nonlocal salvata, fine
                if salvata:
                    return
                salvata = True
                if not fine:
                    fine = {"tipo": "fine", "avvisi": [srv.AVVISO_INTERROTTA]}
                testo = "".join(parti)
                usato = fine.get("num_ctx") or fine.get("finestra")
                extra = {"num_ctx": usato} if isinstance(usato, int) and usato > 0 else {}
                if fine.get("artefatti"):
                    extra["artefatti"] = fine["artefatti"]
                pensiero = "".join(pensieri)
                if pensiero:
                    extra["pensiero"] = pensiero
                if testo or pensiero or fine.get("tipo") == "errore":
                    try:
                        ctx.archivio.aggiungi(r.conversazione, "assistente", testo or "", modo=r.modo,
                                              modello=modello, secondi=round(time.monotonic() - inizio, 1),
                                              avvisi=fine.get("avvisi", []), dettagli=fine.get("dettagli"),
                                              errore=fine.get("testo") if fine.get("tipo") == "errore" else None,
                                              **extra)
                    except KeyError:
                        try:
                            ctx.artefatti.elimina_conversazione(r.conversazione)
                        except KeyError:
                            pass

            try:
                if auto is not None:
                    yield srv._sse({"tipo": "modello", "modello": modello, "dove": auto["dove"], "nota": auto["nota"]})
                for ev in [*eventi_piano, *ctx.prepara_memoria(motore, modello, compito, finestra_memoria)]:
                    yield srv._sse(ev)
                if vestito is None:
                    msgs_correnti, omessi_correnti, fin_corrente = messaggi_chat, omessi_chat, finestra_chat
                    if piano.comprimi:
                        if controllo.annullato.is_set():
                            return
                        yield srv._sse({"tipo": "stato", "testo": memoria_chat.STATO_SINTESI})
                        nuovo_riassunto, err_sintesi = memoria_chat.comprimi_storia(
                            motore, modello, piano.blocco,
                            riassunto_iniziale["testo"] if riassunto_iniziale else None,
                            finestra=finestra_memoria, chiama=srv._chat_completa_server,
                            traccia=controllo.traccia, annullato=controllo.annullato,
                        )
                        if controllo.annullato.is_set() or err_sintesi == "annullata":
                            return
                        if nuovo_riassunto:
                            try:
                                ctx.archivio.aggiorna_riassunto(r.conversazione, nuovo_riassunto, piano.nuovi_coperti)
                            except KeyError:
                                pass
                            riassunto_corrente = {"testo": nuovo_riassunto, "messaggi_coperti": piano.nuovi_coperti}
                        else:
                            avvisi_scheletro.append(memoria_chat.AVVISO_SINTESI_FALLITA)
                            riassunto_corrente = riassunto_iniziale
                        msgs_correnti, omessi_correnti, fin_corrente = _prepara_prompt_chat(riassunto_corrente)
                        if omessi_correnti:
                            avvisi_scheletro.append(srv.avviso_storia_potata(omessi_correnti))
                        if fin_corrente and (not finestra_memoria or fin_corrente > finestra_memoria):
                            for ev in ctx.prepara_memoria(motore, modello, compito, fin_corrente):
                                yield srv._sse(ev)
                    if omessi_correnti:
                        yield srv._sse({"tipo": "stato", "testo": "Conversazione lunga: tralascio i messaggi più vecchi…"})
                    sorgente = srv.chat_stream(motore, modello, msgs_correnti, max_token=max_token, finestra=fin_corrente,
                                               traccia=controllo.traccia, ragionamento=ragionamento)
                else:
                    sorgente = vestito.istanza.esegui(V.Contesto(
                        r.conversazione, testo_effettivo, storia, motore, modello, max_token, r.selezione, docker_ok,
                        minimo, opzioni, **ctx.modello_secondario(vestito, motore, modello, minimo, opzioni),
                        annullamento=controllo, progetto=progetto))
                for ev in sorgente:
                    tipo = ev.get("tipo") if isinstance(ev, dict) else None
                    if tipo == "testo":
                        parti.append(ev["testo"])
                    elif tipo == "pensiero" and vestito is None and isinstance(ev.get("testo"), str):
                        pensieri.append(ev["testo"])
                    elif tipo == "riclassifica" and vestito is None:
                        pensieri.extend(parti)
                        parti.clear()
                    elif tipo in ("fine", "errore"):
                        if tipo == "fine" and avvisi_scheletro:
                            ev = dict(ev)
                            ev["avvisi"] = avvisi_scheletro + list(ev.get("avvisi") or [])
                        if tipo == "fine" and epistemic_meta is not None:
                            ev = dict(ev)
                            det = dict(ev.get("dettagli") or {})
                            det["epistemic"] = epistemic_meta
                            ev["dettagli"] = det
                        if tipo == "fine" and vestito is not None and "artefatti" in ev:
                            ev = dict(ev)
                            salvati, scartati = ctx.artefatti.salva(r.conversazione, ev.pop("artefatti"))
                            ev["artefatti"] = salvati
                            ev["avvisi"] = list(ev.get("avvisi") or []) + scartati
                        if tipo == "fine" and isinstance(ev.get("dettagli"), dict) \
                                and isinstance(ev["dettagli"].get("rilancio_consigliato"), dict):
                            ev = dict(ev)
                            ev["dettagli"] = dict(ev["dettagli"])
                            rilancio = dict(ev["dettagli"]["rilancio_consigliato"])
                            rilancio["modello_consigliato"] = (None if auto is not None else
                                                               ctx.specialista_compito(compito, modello))
                            ev["dettagli"]["rilancio_consigliato"] = rilancio
                        fine = ev
                        if tipo == "fine" and primo_turno:
                            titolo = ctx.titolo_deterministico(r.conversazione, r.modo, vestito, opzioni, ev,
                                                               testo_utente or testo_effettivo, modello)
                            if titolo:
                                yield srv._sse({"tipo": "titolo", "titolo": titolo, "conversazione": r.conversazione})
                        salva_risposta()
                    elif tipo != "stato":
                        continue
                    yield srv._sse(ev)
                if not fine:
                    fine = {"tipo": "fine", "avvisi": ["La risposta si è chiusa senza la fine dichiarata: "
                                                       "potrebbe essere incompleta."]}
                    salva_risposta()
                    yield srv._sse(fine)
                else:
                    salva_risposta()
                if (primo_turno and r.modo in titoli.MODI_TITOLO_MODELLO and fine.get("tipo") == "fine"
                        and srv.AVVISO_INTERROTTA not in (fine.get("avvisi") or []) and not controllo.annullato.is_set()):
                    titolo = ctx.titolo_dal_modello(r.conversazione, fine, testo_utente or testo_effettivo,
                                                    "".join(parti), motore, modello, controllo)
                    if titolo:
                        yield srv._sse({"tipo": "titolo", "titolo": titolo, "conversazione": r.conversazione})
            except Exception as e:  # noqa: BLE001
                if controllo.annullato.is_set():
                    return
                fine = {"tipo": "errore", "testo": str(e) if isinstance(e, ImmaginiNonSupportate)
                        else f"{type(e).__name__}: {e}"}
                salva_risposta()
                yield srv._sse(fine)
            finally:
                chiudi_sorgente()
                salva_risposta()

        async def flusso():
            sse = eventi()
            try:
                while True:
                    pezzo = await anyio.to_thread.run_sync(srv._prossimo, sse, abandon_on_cancel=True)
                    if pezzo is srv._FINITO:
                        return
                    yield pezzo
            finally:
                controllo.annulla()
                with anyio.CancelScope(shield=True):
                    if vestito is not None and vestito.manifest.get("salvataggio_parziale"):
                        await run_in_threadpool(srv._esaurisci_generatore, sse, srv.ATTESA_SALVATAGGIO_PARZIALE_S)
                    await run_in_threadpool(srv._chiudi_generatore, sse, srv.ATTESA_CHIUSURA_CHAT_S)

        return StreamingResponse(flusso(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    return router
