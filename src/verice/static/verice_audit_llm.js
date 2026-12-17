// Verice: pannello «Registro chiamate IA» (Modalità Avanzata, /static/verice_audit_llm.js).
// Zero dipendenze esterne, zero innerHTML con dati del registro (solo createElement/textContent),
// zero window.confirm/alert (usa il <dialog id="conferma"> passato via chiedi).
(function (global) {
  "use strict";

  const ORIGINE_LABEL = {
    chat: "Chat",
    vestito: "Strumento",
    sintesi_vincolata: "Sintesi sicurezza",
    calibrazione: "Calibrazione",
  };

  function crea(tag, cls, testo) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (testo !== undefined && testo !== null) el.textContent = String(testo);
    return el;
  }

  function fmtDec(valore, cifre = 1) {
    const n = Number(valore);
    if (!Number.isFinite(n)) return "—";
    return n.toFixed(cifre).replace(".", ",");
  }

  function fmtDurata(ms) {
    const n = Number(ms);
    if (!Number.isFinite(n)) return "—";
    if (n >= 1000) return `${fmtDec(n / 1000, 1)} s`;
    return `${Math.round(n)} ms`;
  }

  function fmtOra(ts) {
    const n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return "—";
    const d = new Date(n * 1000);
    const pad = (x) => String(x).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function render(contenitore, dati, opzioni = {}) {
    if (!contenitore) return;
    contenitore.textContent = "";
    const voci = Array.isArray(dati && dati.voci) ? dati.voci : [];
    const riep = (dati && dati.riepilogo) || {};

    const pannello = crea("div", "al-pannello");

    // Barra riepilogo + azioni
    const barra = crea("div", "al-barra");
    const riepilogo = crea("div", "al-riepilogo");
    const tot = Number(riep.chiamate_totali || 0);
    const tokIn = Number(riep.prompt_tokens_totali || 0);
    const tokOut = Number(riep.eval_tokens_totali || 0);
    const errori = Number(riep.errori || 0);
    riepilogo.append(
      crea("span", "al-stat", `Chiamate: ${tot}`),
      crea("span", "al-stat", `Token: ${tokIn} in / ${tokOut} out`),
    );
    if (riep.tok_s_medio != null) {
      riepilogo.append(crea("span", "al-stat al-stat-ok", `Media: ${fmtDec(riep.tok_s_medio)} tok/s`));
    }
    if (errori > 0) {
      riepilogo.append(crea("span", "al-stat al-stat-err", `Errori: ${errori}`));
    }

    const azioni = crea("div", "al-azioni");
    const btnAggiorna = crea("button", "bottone secondario al-btn", "Aggiorna");
    btnAggiorna.type = "button";
    btnAggiorna.setAttribute("data-audit-aggiorna", "1");
    btnAggiorna.addEventListener("click", () => {
      if (typeof opzioni.onAggiorna === "function") opzioni.onAggiorna();
    });

    const btnSvuota = crea("button", "bottone secondario al-btn al-btn-pericolo", "Svuota registro");
    btnSvuota.type = "button";
    btnSvuota.setAttribute("data-audit-svuota", "1");
    btnSvuota.disabled = voci.length === 0 && tot === 0;
    btnSvuota.addEventListener("click", () => {
      if (typeof opzioni.onSvuota === "function") opzioni.onSvuota();
    });

    azioni.append(btnAggiorna, btnSvuota);
    barra.append(riepilogo, azioni);
    pannello.append(barra);

    const nota = crea(
      "div",
      "al-nota",
      "Archivio solo locale (massimo 500 chiamate recenti): salva solo metadati e anteprime mascherate, mai il testo completo di prompt o risposte.",
    );
    pannello.append(nota);

    if (!voci.length) {
      pannello.append(crea("div", "al-vuoto", "Nessuna chiamata IA registrata."));
      contenitore.append(pannello);
      return;
    }

    const lista = crea("div", "al-lista");
    for (const v of voci) {
      const riga = crea("div", "al-voce");
      const testa = crea("div", "al-voce-testa");

      testa.append(
        crea("span", "al-ora", fmtOra(v.timestamp)),
        crea("span", "al-modello", v.modello || "—"),
        crea("span", "al-badge al-origine", ORIGINE_LABEL[v.origine] || v.origine || "chat"),
      );

      const esito = String(v.esito || "ok").toLowerCase();
      const clsEsito = esito === "ok" ? "al-esito-ok" : (esito === "interrotto" ? "al-esito-warn" : "al-esito-err");
      testa.append(crea("span", `al-badge ${clsEsito}`, esito));

      const partiMetriche = [fmtDurata(v.durata_ms)];
      if (v.prompt_tokens != null || v.eval_tokens != null) {
        partiMetriche.push(`${v.prompt_tokens ?? "—"}→${v.eval_tokens ?? "—"} tok`);
      }
      if (v.tok_s != null) {
        partiMetriche.push(`${fmtDec(v.tok_s)} tok/s`);
      }
      testa.append(crea("span", "al-metriche", partiMetriche.join(" · ")));

      if (v.schema_vincolato) {
        const labelSchema = v.schema_fallback ? "Schema (fallback)" : "Schema JSON";
        const clsSchema = v.schema_fallback ? "al-badge al-warn" : "al-badge al-schema";
        testa.append(crea("span", clsSchema, labelSchema));
      }
      if (v.prompt_cache_hit) {
        testa.append(crea("span", "al-badge al-cache", "Cache KV"));
      }
      if (v.confidenza_bassa) {
        const warn = crea("span", "al-badge al-warn", "⚠ Confidenza bassa");
        if (v.confidenza_media != null) {
          warn.title = `Confidenza media: ${fmtDec(v.confidenza_media, 2)}`;
        }
        testa.append(warn);
      }

      riga.append(testa);

      if (v.anteprima_mascherata || v.sha256_prompt) {
        const corpo = crea("div", "al-voce-corpo");
        if (v.anteprima_mascherata) {
          corpo.append(crea("span", "al-anteprima", v.anteprima_mascherata));
        }
        if (v.sha256_prompt) {
          const sha = crea("code", "al-sha", `sha256:${String(v.sha256_prompt).slice(0, 10)}`);
          sha.title = `Hash prompt: ${v.sha256_prompt}`;
          corpo.append(sha);
        }
        riga.append(corpo);
      }

      if (Array.isArray(v.avvisi) && v.avvisi.length) {
        const boxAvvisi = crea("div", "al-avvisi");
        for (const a of v.avvisi) {
          boxAvvisi.append(crea("span", "al-avviso", String(a)));
        }
        riga.append(boxAvvisi);
      }

      lista.append(riga);
    }

    pannello.append(lista);
    contenitore.append(pannello);
  }

  async function monta(contenitore, { api, chiedi, notifica } = {}) {
    if (!contenitore || typeof api !== "function") return;
    contenitore.textContent = "Carico il registro chiamate IA…";

    async function ricarica() {
      try {
        const dati = await api("/api/audit/llm?limite=50");
        render(contenitore, dati, {
          onAggiorna: () => { ricarica(); },
          onSvuota: async () => {
            if (typeof chiedi !== "function") return;
            const confermato = await chiedi({
              titolo: "Svuota il registro chiamate IA?",
              testo: "Verranno eliminati tutti i metadati delle chiamate salvati in locale. Le conversazioni non saranno modificate.",
              conferma: "Svuota",
              annulla: "Annulla",
              distruttivo: true,
            });
            if (!confermato) return;
            try {
              await api("/api/audit/llm", { method: "DELETE" });
              if (typeof notifica === "function") notifica("Registro chiamate IA svuotato.");
              await ricarica();
            } catch (e) {
              if (typeof notifica === "function") notifica("Svuotamento non riuscito: " + e.message, "errore");
            }
          },
        });
      } catch (e) {
        contenitore.textContent = "Registro non disponibile: " + (e && e.message ? e.message : String(e));
      }
    }

    await ricarica();
  }

  global.VericeAuditLLM = { monta, render };
})(window);
