/* Verice: Console operativa «Grafo & Ricevute» per grafo_sicurezza.json.
   100% locale, zero librerie esterne, zero innerHTML (solo createElement + textContent: immune a XSS). */
(function () {
  "use strict";

  const SEVERITA = ["critica", "alta", "media", "bassa"];
  const ETICHETTA_SEV = {
    tutte: "Tutte",
    critica: "Critica",
    alta: "Alta",
    media: "Media",
    bassa: "Bassa",
  };
  const ETICHETTA_STATO_MOTORE = {
    ok: "eseguito",
    non_richiesto: "non usato",
    assente: "non installato",
    saltato: "saltato",
    timeout: "scaduto",
    errore: "errore",
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function svuota(nodo) {
    while (nodo.firstChild) nodo.removeChild(nodo.firstChild);
  }

  function doveFatto(f) {
    if (!f) return "";
    if (f.asset_tipo === "file" && f.riga) return `${f.asset}:${f.riga}`;
    return String(f.asset || "");
  }

  function riassunto(grafo) {
    const fatti = Array.isArray(grafo && grafo.fatti) ? grafo.fatti : [];
    const catene = Array.isArray(grafo && grafo.catene) ? grafo.catene : [];
    const multi = fatti.filter((f) => Boolean(f && f.multi_motore)).length;
    const verificabili = catene.filter((c) => c && c.certezza === "verificabile").length;
    const ipotesi = catene.length - verificabili;
    return {
      fatti: fatti.length,
      multi,
      verificabili,
      ipotesi,
    };
  }

  function costruisciMotori(grafo) {
    const wrap = el("div", "gs-motori");
    const motori = Array.isArray(grafo && grafo.motori) ? grafo.motori.slice() : [];
    const presenti = new Set(motori.map((m) => String(m && m.nome || "")));
    // Aggiunge eventuali motori da report incollati (es. nmap, http) presenti nei fatti.
    const fatti = Array.isArray(grafo && grafo.fatti) ? grafo.fatti : [];
    const extra = new Map();
    for (const f of fatti) {
      for (const m of (Array.isArray(f && f.motori) ? f.motori : [])) {
        if (!presenti.has(m)) extra.set(m, (extra.get(m) || 0) + 1);
      }
    }
    for (const [nome, conteggio] of extra.entries()) {
      motori.push({ nome, stato: "ok", trovati: conteggio, versione: null, motivo: "" });
    }
    for (const m of motori) {
      if (!m || !m.nome) continue;
      const stato = String(m.stato || "assente");
      const pill = el("span", `gs-pill-motore gs-stato-${stato.replace(/[^a-z_]/g, "")}`);
      const nome = m.nome === "verice" ? "verice" : String(m.nome);
      const etichettaStato = ETICHETTA_STATO_MOTORE[stato] || stato;
      const conteggio = stato === "ok" && typeof m.trovati === "number" ? ` (${m.trovati})` : "";
      pill.textContent = `${nome}: ${etichettaStato}${conteggio}`;
      const dettagli = [];
      if (m.versione) dettagli.push(`v${m.versione}`);
      if (m.motivo) dettagli.push(String(m.motivo));
      if (dettagli.length) pill.title = dettagli.join(" — ");
      wrap.appendChild(pill);
    }
    return wrap;
  }

  function costruisciRicevute(f, ricevutePerId) {
    const box = el("div", "gs-ricevute");
    const ids = Array.isArray(f && f.ricevute) ? f.ricevute : [];
    if (!ids.length) {
      box.appendChild(el("div", "gs-nota-vuota", "Nessuna ricevuta allegata."));
      return box;
    }
    for (const rid of ids) {
      const r = typeof rid === "object" && rid !== null ? rid : ricevutePerId.get(rid);
      if (!r) continue;
      const card = el("div", "gs-ricevuta");
      const testa = el("div", "gs-ric-testa");
      testa.appendChild(el("span", "gs-badge-motore", String(r.motore || "motore")));
      if (r.regola_id) testa.appendChild(el("code", "gs-regola", String(r.regola_id)));
      const righe = r.riga_inizio
        ? (r.riga_fine && r.riga_fine > r.riga_inizio ? `:${r.riga_inizio}-${r.riga_fine}` : `:${r.riga_inizio}`)
        : "";
      if (r.sorgente) testa.appendChild(el("span", "gs-sorgente", `${r.sorgente}${righe}`));
      if (r.sha256) {
        const fullSha = String(r.sha256);
        const sha = el("code", "gs-sha", `sha256:${fullSha.slice(0, 12)}…`);
        sha.title = fullSha;
        testa.appendChild(sha);
      }
      card.appendChild(testa);
      if (r.estratto) {
        const pre = el("pre", "gs-estratto");
        pre.appendChild(el("code", "", String(r.estratto)));
        card.appendChild(pre);
      }
      box.appendChild(card);
    }
    return box;
  }

  function costruisciCatene(catene) {
    const sez = el("section", "gs-catene");
    sez.appendChild(el("h4", "gs-titolo-sez", `Catene di rischio (${catene.length})`));
    for (const c of catene) {
      if (!c) continue;
      const card = el("div", "gs-catena");
      const testa = el("div", "gs-cat-testa");
      testa.appendChild(el("span", "gs-id", String(c.id || "C?")));
      const sev = String(c.severita || "bassa").toLowerCase();
      testa.appendChild(el("span", `gs-sev gs-sev-${sev}`, sev));
      const verificabile = c.certezza === "verificabile";
      testa.appendChild(
        el(
          "span",
          verificabile ? "gs-cert gs-cert-ok" : "gs-cert gs-cert-ipotesi",
          verificabile ? "Verificabile" : "Ipotesi (da verificare)"
        )
      );
      if (Array.isArray(c.fatti) && c.fatti.length) {
        testa.appendChild(el("span", "gs-cat-fatti", c.fatti.join(", ")));
      }
      card.appendChild(testa);
      card.appendChild(el("div", "gs-cat-titolo", String(c.titolo || "")));
      const passi = Array.isArray(c.passi) ? c.passi : [];
      if (passi.length) {
        const ul = el("ul", "gs-passi");
        for (const p of passi) {
          if (!p) continue;
          const li = el("li", "gs-passo");
          const pref = p.legame === "stesso_materiale" ? "[ipotesi] " : "";
          li.textContent = `${p.da || "?"} → ${p.a || "?"}: ${pref}${p.motivo || ""}`;
          ul.appendChild(li);
        }
        card.appendChild(ul);
      }
      sez.appendChild(card);
    }
    return sez;
  }

  function costruisciTelemetria(tel) {
    if (!tel || typeof tel !== "object") return null;
    // Classe .avanzato: nascosta automaticamente in Modalità Standard da verice.css.
    const box = el("div", "gs-telemetria avanzato");
    const parti = [];
    if (tel.modalita_sintesi) parti.push(`Sintesi: ${tel.modalita_sintesi}`);
    if (tel.modello) parti.push(`modello: ${tel.modello}`);
    if (typeof tel.tentativi === "number" && tel.tentativi > 0) parti.push(`tentativi: ${tel.tentativi}`);
    if (typeof tel.durata_ms === "number" && tel.durata_ms > 0) {
      parti.push(`${(tel.durata_ms / 1000).toFixed(2).replace(".", ",")} s`);
    }
    if (typeof tel.tok_s === "number") parti.push(`${String(tel.tok_s).replace(".", ",")} tok/s`);
    if (typeof tel.slot_accettati === "number") {
      parti.push(`slot: ${tel.slot_accettati} accettati / ${tel.slot_scartati || 0} scartati`);
    }
    if (typeof tel.chiamate_giudice === "number" && tel.chiamate_giudice > 0) {
      parti.push(`giudice: ${tel.chiamate_giudice} chiamate (${tel.errori_json_giudice || 0} errori JSON)`);
    }
    if (typeof tel.confidenza_bassa_count === "number" && tel.confidenza_bassa_count > 0) {
      parti.push(`confidenza bassa: ${tel.confidenza_bassa_count}`);
    }
    if (tel.schema_fallback) parti.push("schema fallback");
    box.appendChild(el("span", "gs-tel-testo", parti.join(" · ")));
    const conf = tel.confidenza;
    if (conf && conf.disponibile && conf.confidenza_bassa) {
      box.appendChild(
        el(
          "span",
          "gs-tel-avviso",
          `⚠ Confidenza modello bassa (media ${conf.media ?? "—"}, min ${conf.minima ?? "—"})`
        )
      );
    }
    return box;
  }

  function render(contenitore, grafo) {
    if (!contenitore) return null;
    svuota(contenitore);
    const pan = el("div", "grafo-sicurezza-pannello");
    if (!grafo || typeof grafo !== "object") {
      pan.appendChild(el("div", "gs-nota-vuota", "Grafo di sicurezza non leggibile."));
      contenitore.appendChild(pan);
      return pan;
    }

    const r = riassunto(grafo);
    const fatti = Array.isArray(grafo.fatti) ? grafo.fatti : [];
    const catene = Array.isArray(grafo.catene) ? grafo.catene : [];
    const ricevutePerId = new Map();
    for (const rc of (Array.isArray(grafo.ricevute) ? grafo.ricevute : [])) {
      if (rc && rc.id) ricevutePerId.set(rc.id, rc);
    }

    // 1. Barra riepilogo
    const barra = el("div", "gs-barra");
    const stats = el("div", "gs-stats");
    const vociStat = [
      ["Fatti", r.fatti, ""],
      ["Multi-motore", r.multi, r.multi > 0 ? "gs-stat-ok" : ""],
      ["Catene verificabili", r.verificabili, ""],
      ["Catene ipotesi", r.ipotesi, r.ipotesi > 0 ? "gs-stat-warn" : ""],
    ];
    for (const [label, valore, extraCls] of vociStat) {
      const chip = el("span", `gs-stat ${extraCls}`.trim());
      chip.appendChild(el("strong", "", String(valore)));
      chip.appendChild(document.createTextNode(` ${label}`));
      stats.appendChild(chip);
    }
    barra.appendChild(stats);
    barra.appendChild(costruisciMotori(grafo));
    pan.appendChild(barra);

    // 2. Filtri lato client
    let sevAttiva = "tutte";
    let soloMulti = false;
    const barraFiltri = el("div", "gs-filtri");
    const gruppoSev = el("div", "gs-gruppo-sev");
    gruppoSev.setAttribute("role", "group");
    gruppoSev.setAttribute("aria-label", "Filtra per gravità");
    const bottoniSev = [];
    for (const sev of ["tutte", ...SEVERITA]) {
      const b = el("button", "gs-filtro-btn", ETICHETTA_SEV[sev]);
      b.type = "button";
      b.dataset.sev = sev;
      b.setAttribute("aria-pressed", String(sev === "tutte"));
      bottoniSev.push(b);
      gruppoSev.appendChild(b);
    }
    barraFiltri.appendChild(gruppoSev);

    const lblMulti = el("label", "gs-toggle-multi");
    const chkMulti = document.createElement("input");
    chkMulti.type = "checkbox";
    chkMulti.setAttribute("data-filtro-multi", "1");
    lblMulti.appendChild(chkMulti);
    lblMulti.appendChild(document.createTextNode(" Solo multi-motore"));
    barraFiltri.appendChild(lblMulti);

    const contatore = el("span", "gs-contatore");
    barraFiltri.appendChild(contatore);
    pan.appendChild(barraFiltri);

    // 3. Lista fatti con ricevute espandibili
    const listaFatti = el("div", "gs-fatti");
    const nodiFatti = [];
    for (const f of fatti) {
      if (!f) continue;
      const sev = String(f.severita || "bassa").toLowerCase();
      const det = el("details", `gs-fatto${f.multi_motore ? " gs-multi" : ""}`);
      det.dataset.sev = sev;
      det.dataset.multi = f.multi_motore ? "1" : "0";

      const sum = document.createElement("summary");
      sum.className = "gs-fatto-testa";
      sum.appendChild(el("span", "gs-id", String(f.id || "F?")));
      sum.appendChild(el("span", `gs-sev gs-sev-${sev}`, sev));
      const dove = doveFatto(f);
      if (dove) sum.appendChild(el("code", "gs-dove", dove));
      const deb = f.cve || f.cwe;
      if (deb) sum.appendChild(el("span", "gs-deb", String(deb)));
      if (f.origine === "proposto_llm") {
        sum.appendChild(el("span", "gs-badge-llm", "Proposto IA"));
      }
      if (f.multi_motore) {
        const mm = el("span", "gs-badge-multi", "Multi-motore");
        if (Array.isArray(f.motori) && f.motori.length) mm.title = `Confermato da: ${f.motori.join(", ")}`;
        sum.appendChild(mm);
      }
      sum.appendChild(el("span", "gs-fatto-titolo", String(f.titolo || "")));
      det.appendChild(sum);
      det.appendChild(costruisciRicevute(f, ricevutePerId));

      listaFatti.appendChild(det);
      nodiFatti.push(det);
    }
    const vuotoFatti = el("div", "gs-nota-vuota", "Nessun fatto corrisponde ai filtri selezionati.");
    vuotoFatti.hidden = fatti.length > 0;
    listaFatti.appendChild(vuotoFatti);
    pan.appendChild(listaFatti);

    function applicaFiltri() {
      let visibili = 0;
      for (const nodo of nodiFatti) {
        const okSev = sevAttiva === "tutte" || nodo.dataset.sev === sevAttiva;
        const okMulti = !soloMulti || nodo.dataset.multi === "1";
        const mostra = okSev && okMulti;
        nodo.hidden = !mostra;
        if (mostra) visibili += 1;
      }
      for (const b of bottoniSev) {
        b.setAttribute("aria-pressed", String(b.dataset.sev === sevAttiva));
      }
      vuotoFatti.hidden = visibili > 0;
      contatore.textContent = `${visibili} di ${nodiFatti.length} fatti`;
    }

    for (const b of bottoniSev) {
      b.addEventListener("click", () => {
        sevAttiva = b.dataset.sev || "tutte";
        applicaFiltri();
      });
    }
    chkMulti.addEventListener("change", () => {
      soloMulti = chkMulti.checked;
      applicaFiltri();
    });
    applicaFiltri();

    // 4. Catene di rischio (se presenti)
    if (catene.length) {
      pan.appendChild(costruisciCatene(catene));
    }

    // 5. Telemetria IA (visibile solo in Modalità Avanzata)
    const telEl = costruisciTelemetria(grafo.telemetria_ia);
    if (telEl) pan.appendChild(telEl);

    contenitore.appendChild(pan);
    return pan;
  }

  window.VericeGrafoSicurezza = { render, riassunto };
})();
