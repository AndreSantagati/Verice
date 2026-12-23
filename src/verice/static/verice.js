// Verice: logica della pagina (servita da /static/verice.js, nessuna risorsa esterna).
"use strict";
const $ = (s) => document.querySelector(s);

// ── Tema: «Sistema» (default, segue prefers-color-scheme), «Chiaro» o «Scuro», ricordato in localStorage.
// Si applica qui, prima di qualsiasi disegno, mettendo data-tema su <html> (i token sono in verice.css).
const chiaveTema = "verice.tema", TEMI = ["sistema", "chiaro", "scuro"];
const sistemaScuro = matchMedia("(prefers-color-scheme: dark)");
function temaSalvato() { const t = localStorage.getItem(chiaveTema); return TEMI.includes(t) && t !== "sistema" ? t : "sistema"; }
function temaEffettivo() { const t = temaSalvato(); return t === "sistema" ? (sistemaScuro.matches ? "scuro" : "chiaro") : t; }
function applicaTema() {
  const t = temaSalvato();
  if (t === "sistema") delete document.documentElement.dataset.tema; else document.documentElement.dataset.tema = t;
  for (const b of document.querySelectorAll("#tema button")) b.setAttribute("aria-pressed", b.dataset.tema === t ? "true" : "false");
  // Barra del titolo della finestra dedicata: dello stesso colore della barra laterale.
  const meta = document.querySelector('meta[name="theme-color"]');
  const lato = getComputedStyle(document.documentElement).getPropertyValue("--side").trim();
  if (meta && lato) meta.content = lato;
}
function impostaTema(t) {
  if (!TEMI.includes(t)) t = "sistema";
  if (t === "sistema") localStorage.removeItem(chiaveTema); else localStorage.setItem(chiaveTema, t);
  applicaTema();
}
applicaTema();
sistemaScuro.addEventListener("change", applicaTema);
const SEGNAPOSTO = "Scrivi un messaggio…  (Invio per inviare, Maiusc+Invio per andare a capo)";
// Prima della risposta di /api/vestiti c'è solo la chat dello scheletro.
const CHAT = { id: "chat", nome: "Chat", descrizione: "Conversazione libera con il modello locale", tipo_input: "chat",
  nota: "Chat libera con il modello locale.", stato: "pronto", motivo: "", modello_auto: null, contesto_progetto: true };
const stato = { motori: [], vestiti: [CHAT], spenti: [], avvisoPacchetti: null, gruppi: null, alias: {}, scartati: [], fascia: null, caricati: false,
  conv: null, modo: "chat", inCorso: null, titoloInCorso: null, opzioni: {}, lavoro: null, avvio: null, download: null, memoria: null,
  calibrazione: null, cal: null, revisione: null, prova: null, avvisiMotore: [],
  allegati: [], immagini: [], caricaAllegati: false,
  progetti: [], voci: [], progettoAttivo: null, guidaAperta: false,
  avanzata: localStorage.getItem("verice.avanzata") === "1" };
let aprendoProgetto = false;
// Gli strumenti dei pacchetti spenti (/api/vestiti, «spenti») non si vedono da nessuna parte, tranne dove una
// conversazione vecchia li nomina: lì servono il nome vero e il pacchetto da accendere.
const PACCHETTI = { sviluppo: "Sviluppo", sicurezza: "Sicurezza" };
const spento = (modo) => stato.spenti.find((v) => v.id === (stato.alias[modo] || modo)) || null;
// Una conversazione nata con uno strumento spento è in sola lettura, qualunque strumento si scelga.
const convSpenta = () => (stato.conv ? spento(stato.conv.modo) : null);
const vestito = (id) => {
  const s = spento(id);
  return stato.vestiti.find((v) => v.id === id) || (s ? { ...s, descrizione: "", tipo_input: "chat", nota: "", stato: "bloccato",
    motivo: "", modello_auto: null, segnaposto: "Conversazione in sola lettura" } : undefined);
};

// ── Markdown minimale e sicuro (modulo dedicato /static/verice_markdown.js) ──
const { esc, senzaSegnaposto, inline, markdown } = window.VericeMarkdown;

// ── API ──
async function api(percorso, opzioni = {}) {
  const r = await fetch(percorso, { headers: { "Content-Type": "application/json", "X-Verice": "1" }, ...opzioni });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  return r.json();
}
const urlVestito = (vid, resto = "") => `/api/vestiti/${encodeURIComponent(vid)}${resto}`;
const urlLavoro = (vid, lid, resto = "") => urlVestito(vid, `/lavori/${encodeURIComponent(lid)}${resto}`);

// ── Nomi dei modelli ──
// I tag di Hugging Face («hf.co/<org>/<repo>:<quant>») restano interi dove contano (valore della
// tendina, titoli, richieste al server); a video si mostra «<repo> · <quant> (HF)», con «<org>/» solo se
// fra i modelli installati due organizzazioni hanno un repository con lo stesso nome. Funzioni pure:
// i test le provano da sole in Chrome headless.
const TAG_HF = /^(?:hf\.co|huggingface\.co)\/([^/\s:]+)\/([^/\s:]+)(?::([^/\s:]+))?$/i;
// Ollama confronta i nomi senza maiuscole e aggiunge «:latest» se manca la variante.
function tagModelloNormalizzato(tag) {
  let t = String(tag ?? "").trim().toLowerCase().replace(/^huggingface\.co\//, "hf.co/");
  if (t && !/:[^/]*$/.test(t)) t += ":latest";
  return t;
}
function stessoModello(a, b) {
  const x = tagModelloNormalizzato(a);
  return !!x && x === tagModelloNormalizzato(b);
}
function etichettaModello(tag, installati = []) {
  const s = String(tag ?? ""), m = s.match(TAG_HF);
  if (!m) return s;
  const [, org, repo, quant] = m;
  const omonimo = (installati || []).some((x) => {
    const n = String(x ?? "").match(TAG_HF);
    return !!n && n[2].toLowerCase() === repo.toLowerCase() && n[1].toLowerCase() !== org.toLowerCase();
  });
  const variante = quant && quant.toLowerCase() !== "latest" ? ` · ${quant}` : "";
  return `${omonimo ? org + "/" : ""}${repo}${variante} (HF)`;
}
// ── fine nomi dei modelli ──
// I modelli installati, di tutti i motori (etichette) o solo di Ollama (quelli che Verice scarica).
function modelliInstallati(soloOllama) {
  return (stato.motori || []).filter((m) => !soloOllama || m.tipo === "ollama").flatMap((m) => m.modelli || []);
}
function eInstallato(tag) { return modelliInstallati(true).some((x) => stessoModello(x, tag)); }

async function caricaStato() {
  const s = await api("/api/stato");
  stato.motori = s.motori;
  $("#versione").textContent = "v" + s.versione;
  $("#cartella").textContent = s.cartella_dati;
  const chip = $("#chip-docker");
  chip.hidden = !s.docker_serve;           // nessuno strumento acceso usa Docker: il server non lo controlla
  chip.textContent = s.docker ? "Docker attivo" : "Docker spento";
  chip.className = "chip avanzato" + (s.docker ? "" : " no");
  chip.title = s.docker ? "Docker attivo: i vestiti con la sandbox possono eseguire il codice" :
    `Docker non pronto (${s.motivo_docker || "non attivo"}): i vestiti che lo usano lo segnalano.`;
  const sel = $("#modello"); sel.innerHTML = "";
  const salvato = localStorage.getItem("verice.modello") || AUTO;
  // Prima voce: il modello lo sceglie Verice per il vestito attivo, come nella Modalità standard.
  const auto = document.createElement("option"); auto.value = AUTO; auto.id = "modello-auto";
  auto.selected = salvato === AUTO; sel.appendChild(auto);
  for (const m of s.motori) {
    const g = document.createElement("optgroup"); g.label = m.nome;
    for (const mod of m.modelli) {
      const o = document.createElement("option");
      // Il valore porta il tag intero (lo legge l'invio); a video il nome compatto, intero nel titolo.
      o.value = JSON.stringify({ tipo: m.tipo, url: m.url, modello: mod });
      o.textContent = etichettaModello(mod, modelliInstallati()); o.title = mod;
      if (o.value === salvato) o.selected = true; g.appendChild(o);
    }
    sel.appendChild(g);
  }
  if (!s.motori.length || !s.motori.some((m) => m.modelli.length)) {
    const o = document.createElement("option"); o.textContent = "Nessun modello locale trovato"; o.value = ""; sel.appendChild(o);
  }
  if (!sel.value) sel.value = AUTO;      // la scelta salvata non c'è più (modello rimosso)
  preselezionaModello();
  stato.avvio = s.avvio || null; stato.avvisiMotore = s.avvisi_motore || [];
  disegnaAvvio(); aggiornaNotaModello();
  aggiornaInvia();
  riagganciaDownload();
}

// «Automatico (per compito)»: accanto al nome, il modello che Verice userà per il vestito attivo.
// Cambiando vestito si aggiorna da sé; una scelta manuale resta finché non si torna qui.
const AUTO = "auto";
function preselezionaModello() {
  const o = $("#modello-auto");
  if (!o) return;
  const auto = ((vestito(convSpenta() ? "chat" : stato.modo) || CHAT).modello_auto || {}).nome;
  o.textContent = `Automatico (per compito) · ${auto ? etichettaModello(auto, modelliInstallati()) : "nessun modello adatto"}`;
  o.title = "Verice sceglie il modello installato migliore per il vestito attivo";
}

// ── Vestiti: la barra dei modi si costruisce da /api/vestiti ──
async function caricaVestiti() {
  const d = await api("/api/vestiti"), prima = stato.caricati && stato.spenti.map((v) => v.id).join();
  stato.spenti = d.spenti || []; stato.avvisoPacchetti = d.avviso_pacchetti || null;
  stato.vestiti = d.vestiti; stato.alias = d.alias || {}; stato.scartati = d.scartati || []; stato.fascia = d.fascia;
  stato.gruppi = d.gruppi || null;
  stato.caricati = true;
  disegnaModi(); preselezionaModello();
  impostaModo(stato.conv ? stato.conv.modo || "chat" : stato.modo);
  disegnaAvvisoPacchetti();
  const cambiati = prima !== stato.spenti.map((v) => v.id).join();
  // La barra laterale può essere stata disegnata prima che si sapessero i nomi degli strumenti.
  if (cambiati && !document.querySelector("#elenco .rinomina-campo")) disegnaBarra();
  if ((!stato.conv || !stato.conv.messaggi.length) && !stato.lavoro) mostra();
  else if (cambiati && !stato.inCorso && !stato.lavoro && !stato.revisione) {
    // Un pacchetto è cambiato, qui o in un'altra finestra: i pulsanti dei messaggi si ridisegnano sul posto.
    const y = $("#messaggi").scrollTop; mostra(); $("#messaggi").scrollTop = y;
  }
}

// ── Pacchetti: gli strumenti sperimentali, spenti di serie ──
const RIGHE_PACCHETTI = {
  sviluppo: "scrive codice Python e, se Docker è attivo, lo prova in uno spazio chiuso e senza rete. Con questo " +
    "pacchetto anche la calibrazione dei modelli esegue sul tuo computer una breve funzione scritta dal modello, senza Docker.",
  sicurezza: "aiutano a cercare problemi, ma possono non vederne o segnalarne di inesistenti. Usali solo su sistemi tuoi o con un'autorizzazione scritta.",
};
// I nomi degli strumenti vengono dai manifest, accesi o spenti che siano.
function rigaPacchetto(id) {
  const nomi = [...stato.vestiti, ...stato.spenti].filter((v) => v.pacchetto === id).map((v) => v.nome);
  return (nomi.length ? nomi.join(", ") + ": " : "") + (RIGHE_PACCHETTI[id] || "");
}
async function impostaPacchetto(id, acceso) {
  try {
    await api("/api/impostazioni", { method: "PATCH", body: JSON.stringify({ [`pacchetto_${id}_attivo`]: acceso }) });
  } catch (e) { notifica(`Pacchetto ${PACCHETTI[id]} non ${acceso ? "acceso" : "spento"}: ` + e.message, "errore"); return false; }
  stato.opzioni = {}; stato.motoriSicurezza = null; $("#selezione").dataset.vestito = "";
  try {
    await Promise.all([caricaStato(), caricaVestiti()]);
    await caricaElenco();
    if (stato.avanzata && $("#computer").style.display === "block") caricaComputer();
  } catch (e) { notifica("Pagina non aggiornata: " + e.message, "errore"); }
  return true;
}
async function apriPacchetti() {
  let valori;
  try { valori = await api("/api/impostazioni"); } catch (e) { notifica("Pacchetti non disponibili: " + e.message, "errore"); return; }
  const dlg = $("#pacchetti"); dlg.innerHTML = "";
  const box = nodo("div", "gestione-box"), testa = nodo("div", "gestione-testa"), titolo = nodo("h2", "", "Pacchetti");
  titolo.id = "pacchetti-titolo";
  const chiudi = nodo("button", "chiudi-dialogo", "×"); chiudi.type = "button"; chiudi.setAttribute("aria-label", "Chiudi");
  chiudi.onclick = () => dlg.close();
  testa.append(titolo, chiudi);
  box.append(testa, nodo("p", "gestione-nota", "Verice parte con Chat, Progetti e Documenti. Questi strumenti sono sperimentali: accendili " +
    "solo se ti servono. Spegnendoli, le loro conversazioni restano e si possono leggere."));
  for (const [id, nome] of Object.entries(PACCHETTI)) {
    const riga = nodo("div", "pacchetto"), etichetta = nodo("label", "interruttore"), casella = nodo("input"), testo = nodo("p", "", rigaPacchetto(id));
    casella.type = "checkbox"; casella.dataset.pacchetto = id; casella.checked = valori[`pacchetto_${id}_attivo`] === true;
    testo.id = `pacchetto-${id}`; casella.setAttribute("aria-describedby", testo.id);
    casella.onchange = async () => {
      const acceso = casella.checked;
      casella.disabled = true;
      if (!await impostaPacchetto(id, acceso)) casella.checked = !acceso;
      casella.disabled = false; casella.focus();
    };
    etichetta.append(casella, " " + nome); riga.append(etichetta, testo); box.append(riga);
  }
  dlg.append(box);
  dlg.onclick = (e) => { if (e.target === dlg) dlg.close(); };
  if (!dlg.open) dlg.showModal();
}
$("#pacchetti-btn").onclick = () => { impostaBarra(false); apriPacchetti(); };

// Una volta sola, per chi ha già conversazioni di strumenti ora spenti: resta finché non si chiude o non si
// accende un pacchetto (il server se lo ricorda).
function disegnaAvvisoPacchetti() {
  const el = $("#avviso-pacchetti"), a = stato.avvisoPacchetti;
  el.hidden = !a; el.innerHTML = "";
  if (!a) return;
  const nomi = a.pacchetti.map((p) => PACCHETTI[p] || p), una = a.conversazioni === 1, riga = nodo("div", "riga-pacchetti");
  const chiudi = bottone("Ho capito", async () => {
    try { await api("/api/impostazioni", { method: "PATCH", body: JSON.stringify({ avviso_pacchetti_visto: true }) }); }
    catch (e) { notifica("Avviso non chiuso: " + e.message, "errore"); return; }
    stato.avvisoPacchetti = null; disegnaAvvisoPacchetti();
  }, true);
  riga.append(nodo("span", "", `Gli strumenti ${nomi.length > 1 ? "dei pacchetti" : "del pacchetto"} ${nomi.join(" e ")} ora sono spenti e si accendono da ` +
    `«Pacchetti». ${una ? "Una tua conversazione li usa" : `${a.conversazioni} tue conversazioni li usano`}: non è stato cancellato niente, ` +
    `${una ? "puoi leggerla" : "puoi leggerle"} e scaricarne i file.`), bottone("Apri «Pacchetti»", apriPacchetti), chiudi);
  el.appendChild(riga);
}

function usabile(v) {
  return v.stato === "pronto" || v.stato === "limitato" || (v.stato === "sotto_fascia" && stato.avanzata);
}

// La barra resta leggibile anche con molti vestiti: una categoria con un solo vestito è un
// bottone diretto, una con due o più è un bottone con un menu (i gruppi li calcola il server).
function classiModo(b, v) {
  if (!usabile(v)) b.classList.add("spento"); else if (v.stato !== "pronto") b.classList.add("limitato");
}
function chiudiMenuModi() { const m = document.querySelector(".menu-modi"); if (m) m.remove(); }
function disegnaModi() {
  chiudiMenuModi();
  const el = $("#modi"); el.innerHTML = "";
  const gruppi = stato.gruppi || stato.vestiti.map((v) => ({ categoria: v.categoria || "", vestiti: [v.id] }));
  for (const g of gruppi) {
    const membri = g.vestiti.map(vestito).filter(Boolean);
    if (!membri.length) continue;
    if (membri.length === 1) {
      const v = membri[0], b = document.createElement("button");
      b.dataset.modo = v.id; b.textContent = v.nome;
      b.title = v.descrizione + (v.motivo ? " — " + v.motivo : "");
      classiModo(b, v);
      b.classList.toggle("on", v.id === stato.modo);
      b.onclick = () => scegliModo(v.id);
      el.appendChild(b);
      continue;
    }
    const attivo = membri.find((v) => v.id === stato.modo);
    const b = document.createElement("button");
    b.className = "gruppo"; b.dataset.gruppo = g.categoria;
    b.textContent = attivo ? `${g.categoria}: ${attivo.nome}` : g.categoria;
    b.title = membri.map((v) => v.nome).join(", ");
    b.classList.toggle("on", !!attivo);
    b.onclick = (e) => {
      e.stopPropagation();
      const aperto = document.querySelector(".menu-modi");
      chiudiMenuModi();
      if (aperto && aperto.dataset.gruppo === g.categoria) return;
      const menu = document.createElement("div"); menu.className = "menu-modi"; menu.dataset.gruppo = g.categoria;
      for (const v of membri) {
        const voce = document.createElement("button");
        voce.dataset.modo = v.id; voce.textContent = v.nome;
        voce.title = v.descrizione + (v.motivo ? " — " + v.motivo : "");
        classiModo(voce, v);
        voce.classList.toggle("on", v.id === stato.modo);
        voce.onclick = () => { chiudiMenuModi(); scegliModo(v.id); };
        menu.appendChild(voce);
      }
      const box = b.getBoundingClientRect();
      menu.style.left = box.left + "px"; menu.style.top = (box.bottom + 4) + "px";
      document.body.appendChild(menu);
      // Allineato al bottone, ma dentro la finestra: a destra il bottone di categoria può essere vicino al bordo.
      menu.style.left = Math.max(8, Math.min(box.left, innerWidth - menu.offsetWidth - 8)) + "px";
    };
    el.appendChild(b);
  }
  // Su schermi stretti la barra dei modi scorre: lo strumento attivo resta in vista.
  const attivo = el.querySelector("button.on");
  if (attivo && el.scrollWidth > el.clientWidth) el.scrollLeft = Math.max(0, attivo.offsetLeft - (el.clientWidth - attivo.offsetWidth) / 2);
}
document.addEventListener("click", (e) => { if (!e.target.closest(".menu-modi")) chiudiMenuModi(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") chiudiMenuModi(); });
addEventListener("resize", chiudiMenuModi);

// Uno strumento scelto dalla barra mentre si legge una conversazione in sola lettura ne comincia una nuova: la
// storia dell'altro strumento non finisce nella Chat.
function scegliModo(id) {
  if (convSpenta()) nuovaChat(null);
  impostaModo(id);
}

function impostaModo(modo) {
  const sola = convSpenta();
  modo = sola ? sola.id : spento(modo) ? "chat" : stato.alias[modo] || modo;
  const v = vestito(modo) || CHAT;
  stato.modo = v.id;
  disegnaModi();
  $("#nota").textContent = v.nota || "";
  const av = $("#avviso-vestito"); av.innerHTML = "";
  if (sola) {
    const riga = nodo("div", "riga-pacchetti"), nome = PACCHETTI[sola.pacchetto] || sola.pacchetto;
    const accendi = bottone(`Accendi ${nome}`, () => impostaPacchetto(sola.pacchetto, true)); accendi.title = rigaPacchetto(sola.pacchetto);
    riga.append(nodo("span", "", `Sola lettura: questa conversazione è di «${sola.nome}», del pacchetto ${nome}, che è spento. Per continuarla accendi il pacchetto.`), accendi);
    av.appendChild(riga);
  }
  if (v.stato !== "pronto" && v.motivo) {
    const s = document.createElement("div"); s.className = usabile(v) ? "avviso" : "errore";
    s.textContent = (usabile(v) ? "⚠ " : "Non disponibile: ") + v.motivo +
      (v.stato === "sotto_fascia" && !stato.avanzata ? " Puoi provarlo comunque dalla Modalità avanzata." : "");
    av.appendChild(s);
  }
  av.style.display = av.childNodes.length ? "block" : "none";
  $("#selezione").style.display = v.selezione ? "block" : "none";
  if (v.selezione) caricaSelezione(v);
  $("#modulo").style.display = v.tipo_input === "lavoro" ? "block" : "none";
  if (v.tipo_input === "lavoro") disegnaModulo(v);
  $("#testo").placeholder = v.segnaposto || SEGNAPOSTO;
  const eLavoro = v.tipo_input === "lavoro";
  $("#allega").hidden = eLavoro;
  $("#allegati-pronti").hidden = eLavoro;
  // Ragionamento e immagini sono della sola Chat: negli altri strumenti l'interruttore sparisce e le
  // immagini in attesa si tolgono (il server le rifiuterebbe), dicendolo.
  $("#ragionamento-box").hidden = v.id !== "chat";
  if (v.id !== "chat" && !sola && stato.immagini.length) {
    togliImmagini(stato.immagini); stato.immagini = []; disegnaAllegati();
    $("#nota").textContent = "Le immagini si possono allegare solo in Chat: le ho tolte dal messaggio.";
  }
  preselezionaModello();
  disegnaScelte();
  aggiornaNotaModello();
  disegnaGuida();
  // La schermata vuota presenta il vestito attivo: cambiando strumento si ridisegna.
  if ((!stato.conv || !stato.conv.messaggi.length) && $("#messaggi .benvenuto")) mostra();
  else aggiornaBannerProgetto();
  aggiornaInvia();
}

// ── Scelte per messaggio («opzioni_messaggio» del manifest): selettore compatto accanto all'invio.
// La pagina non conosce i vestiti: disegna quello che il manifest dichiara; il server rifiltra.
const chiaveScelta = (v, o) => `verice.scelta.${v.id}.${o.id}`;
function sceltaSalvata(v, o) {
  const s = localStorage.getItem(chiaveScelta(v, o));
  return o.valori.some((x) => x.id === s) ? s : o.predefinito;
}
function scelteDi(v) {
  const out = {};
  for (const o of v.opzioni_messaggio || []) out[o.id] = sceltaSalvata(v, o);
  return out;
}
function disegnaScelte() {
  const el = $("#scelte"), v = vestito(stato.modo) || CHAT;
  el.innerHTML = "";
  for (const o of (v.tipo_input === "chat" && v.opzioni_messaggio) || []) {
    const g = document.createElement("div"); g.className = "segmenti";
    g.setAttribute("role", "group"); g.setAttribute("aria-label", o.nome);
    const attuale = sceltaSalvata(v, o);
    for (const x of o.valori) {
      const b = document.createElement("button"); b.type = "button"; b.textContent = x.nome;
      b.dataset.scelta = x.id; b.title = x.aiuto || "";
      b.setAttribute("aria-pressed", String(x.id === attuale));
      b.onclick = () => { localStorage.setItem(chiaveScelta(v, o), x.id); disegnaScelte(); $("#testo").focus(); };
      g.appendChild(b);
    }
    el.appendChild(g);
  }
  if (v.id === "vuln_scanner") aggiornaSuggerimentoMotoriSicurezza(el);
}

function _testoMotoriSicurezza(dati) {
  const esterni = ((dati && dati.motori) || []).filter((m) => !m.nativo);
  const ok = esterni.filter((m) => m.disponibile).map((m) => m.versione ? `${m.nome} ${m.versione}` : m.nome);
  return ok.length ? `Motori locali disponibili: ${ok.join(", ")}.` : "Nessun motore esterno (bandit, semgrep, trivy) rilevato al momento.";
}

function aggiornaSuggerimentoMotoriSicurezza(el) {
  const btn = el && el.querySelector('[data-scelta="tutti"]');
  if (!btn) return;
  const applica = (dati) => { if (btn.isConnected) btn.title = `${btn.title ? btn.title + " " : ""}${_testoMotoriSicurezza(dati)}`.trim(); };
  if (stato.motoriSicurezza) { applica(stato.motoriSicurezza); return; }
  if (stato.motoriSicurezzaInCorso) return;
  stato.motoriSicurezzaInCorso = true;
  api("/api/sicurezza/motori").then((d) => { stato.motoriSicurezza = d; applica(d); }).catch(() => {})
    .finally(() => { stato.motoriSicurezzaInCorso = false; });
}

function aggiornaNotaModello() {
  const el = $("#nota-modello"), v = vestito(stato.modo) || CHAT;
  if (stato.avanzata || !stato.caricati || avvioBloccante() || convSpenta()) { el.textContent = ""; return; }    // la scheda dice già cosa manca
  const m = v.modello_auto;
  el.textContent = m ? `Modello scelto per questo computer: ${m.nome}.` :
    "Nessun modello locale utilizzabile: avvia Ollama, LM Studio o llama.cpp con almeno un modello installato.";
  // La nota tecnica della scelta (memoria, prove) sta nella Modalità avanzata, non qui.
  el.title = m ? "Scelto in base alla memoria e alla scheda video di questo computer. I dettagli sono nella Modalità avanzata." : "";
}

async function opzioniDi(v) {
  if (!stato.opzioni[v.id]) {
    stato.opzioni[v.id] = await api(urlVestito(v.id, "/opzioni")).catch((e) => ({ disponibile: false, motivo: e.message }));
  }
  return stato.opzioni[v.id];
}

function avvisoIn(el, testo) {
  const s = document.createElement("span"); s.className = "avviso"; s.textContent = testo; el.appendChild(s);
}

async function caricaSelezione(v) {
  const el = $("#selezione");
  if (el.dataset.vestito === v.id && stato.opzioni[v.id]) return;    // non perdere le spunte dell'utente
  el.dataset.vestito = v.id; el.textContent = "Carico…";
  const o = await opzioniDi(v);
  if (stato.modo !== v.id) return;
  el.innerHTML = "";
  if (!o.disponibile) avvisoIn(el, "Non disponibile: " + o.motivo);
  else if (!(o.voci || []).length) el.textContent = o.vuoto || "Niente da selezionare.";
  else {
    const t = document.createElement("strong"); t.textContent = (o.etichetta || "Usa:") + " "; el.appendChild(t);
    for (const x of o.voci) {
      const l = document.createElement("label");
      const i = document.createElement("input"); i.type = "checkbox"; i.checked = true; i.value = x.id;
      const s = document.createElement("span"); s.textContent = x.titolo;
      l.append(i, " ", s); el.appendChild(l);
    }
  }
  aggiornaInvia();
}

async function disegnaModulo(v) {
  const el = $("#modulo");
  if (el.dataset.vestito === v.id) return;                           // non perdere quello che l'utente ha scritto
  el.dataset.vestito = v.id; el.innerHTML = "";
  const modulo = v.modulo || {}, riga = document.createElement("div"); riga.className = "riga";
  const gestiti = [];
  for (const c of modulo.campi || []) {
    const l = document.createElement("label"); l.append(c.etichetta + " ");
    let i;
    if (c.tipo === "scelta") i = document.createElement("select");
    else { i = document.createElement("input"); i.type = "text"; if (c.max) i.maxLength = c.max; if (c.segnaposto) i.placeholder = c.segnaposto; }
    i.dataset.campo = c.id; i.addEventListener("input", aggiornaInvia); i.addEventListener("change", aggiornaInvia);
    l.appendChild(i); riga.appendChild(l);
    // «mostra_se»: il campo compare solo quando un altro campo ha quel valore (es. una modalità).
    if (c.mostra_se && typeof c.mostra_se.campo === "string") {
      l.dataset.mostraCampo = c.mostra_se.campo; l.dataset.mostraValore = String(c.mostra_se.valore); l.hidden = true;
    }
    const g = c.tipo === "scelta" && gestioneDi(c);
    if (g) {
      const b = nodo("button", "chip gestisci", g.bottone || "Gestisci"); b.type = "button"; b.dataset.per = c.id;
      b.setAttribute("aria-haspopup", "dialog");
      b.onclick = () => apriGestione(v, c);
      gestiti.push([c.id, b]);
    }
  }
  const f = modulo.file;
  if (f) {
    // Come nel dialog: un bottone in italiano apre l'input nascosto (niente «Choose Files» del sistema).
    const i = document.createElement("input"); i.type = "file"; i.multiple = true; i.id = "m-file";
    if (f.accetta) i.accept = f.accetta;
    i.onchange = elencoFile;
    const gruppo = nodo("div", "campo-file"); gruppo.setAttribute("role", "group");
    const titolo = nodo("span", "", f.etichetta); titolo.id = "m-file-etichetta";
    gruppo.setAttribute("aria-labelledby", titolo.id);
    gruppo.append(titolo, rigaSceltaFile(i, titolo.id));
    riga.appendChild(gruppo);
  }
  el.appendChild(riga);
  // Sotto la riga: che cosa fa la voce scelta e, accanto, il bottone per gestire l'elenco.
  for (const [id, b] of gestiti) {
    const info = nodo("div", "scelta-info"), d = nodo("span", "descrizione-scelta"); d.dataset.per = id;
    info.append(d, b); el.appendChild(info);
  }
  if (f) { const n = document.createElement("div"); n.className = "file"; n.id = "m-elenco"; n.textContent = f.nota || ""; el.appendChild(n); }
  const o = await opzioniDi(v);
  for (const s of el.querySelectorAll("select[data-campo]")) {
    riempiScelte(s, (o.scelte || {})[s.dataset.campo] || []);
    s.addEventListener("change", () => { aggiornaDescrizioneScelta(s); aggiornaCondizionali(); });
    aggiornaDescrizioneScelta(s);
  }
  aggiornaCondizionali();
  if (!o.disponibile) avvisoIn(el, "Non disponibile: " + o.motivo);
  aggiornaInvia();
}

// Le voci di una scelta, raggruppate se il vestito le divide in gruppi (es. integrate e tue).
function riempiScelte(s, voci, valore) {
  const prima = valore || s.value;
  s.innerHTML = "";
  const gruppi = new Map();
  for (const x of voci) { const k = x.gruppo || ""; if (!gruppi.has(k)) gruppi.set(k, []); gruppi.get(k).push(x); }
  for (const [nome, lista] of gruppi) {
    let dove = s;
    if (gruppi.size > 1 && nome) { dove = document.createElement("optgroup"); dove.label = nome; s.appendChild(dove); }
    for (const x of lista) {
      const op = document.createElement("option"); op.value = x.id; op.textContent = x.nome;
      if (x.descrizione) op.title = x.descrizione;
      dove.appendChild(op);
    }
  }
  if (prima && voci.some((x) => x.id === prima)) s.value = prima;
}
function aggiornaCondizionali() {
  for (const l of $("#modulo").querySelectorAll("label[data-mostra-campo]")) {
    const s = $("#modulo").querySelector(`[data-campo="${CSS.escape(l.dataset.mostraCampo)}"]`);
    l.hidden = !s || s.value !== l.dataset.mostraValore;
  }
}
function voceScelta(s) {
  const v = vestito(stato.modo), o = v && stato.opzioni[v.id];
  return ((o && o.scelte && o.scelte[s.dataset.campo]) || []).find((x) => x.id === s.value) || null;
}
// Sotto la scelta, che cosa fa la voce scelta; il suo esempio diventa il suggerimento del messaggio.
function aggiornaDescrizioneScelta(s) {
  const d = $("#modulo").querySelector(`.descrizione-scelta[data-per="${s.dataset.campo}"]`);
  if (!d) return;
  const x = voceScelta(s), v = vestito(stato.modo);
  d.textContent = (x && x.descrizione) || ""; d.title = d.textContent;
  if (v) $("#testo").placeholder = x && x.esempio ? "Per esempio: " + x.esempio : (v.segnaposto || SEGNAPOSTO);
}
async function ricaricaScelte(v, campo, valore) {
  delete stato.opzioni[v.id];
  const o = await opzioniDi(v);
  const s = $("#modulo").querySelector(`select[data-campo="${campo}"]`);
  if (!s || $("#modulo").dataset.vestito !== v.id) return;
  riempiScelte(s, (o.scelte || {})[campo] || [], valore);
  aggiornaDescrizioneScelta(s); aggiornaInvia();
}
// Una carta d'esempio può portare valori per i campi del modulo: le scelte si impostano se esistono,
// i testi solo se l'utente non li ha già scritti.
function impostaCampi(campi) {
  for (const [k, val] of Object.entries(campi || {})) {
    const i = $("#modulo").querySelector(`[data-campo="${CSS.escape(k)}"]`);
    if (!i || typeof val !== "string") continue;
    if (i.tagName === "SELECT" ? ![...i.options].some((o) => o.value === val) : i.value.trim()) continue;
    i.value = val; i.dispatchEvent(new Event("change"));
  }
}

function campiModulo() {
  const campi = {};
  for (const i of $("#modulo").querySelectorAll("[data-campo]")) if (!i.closest("label[hidden]")) campi[i.dataset.campo] = i.value.trim();
  return campi;
}

function elencoFile() {
  const v = vestito(stato.modo), nota = ((v && v.modulo && v.modulo.file) || {}).nota || "";
  const f = [...$("#m-file").files];
  $("#m-elenco").textContent = f.length ? f.map((x) => `${x.name} (${Math.max(1, Math.round(x.size / 1024))} KB)`).join(" · ") : nota;
  aggiornaInvia();
}

function sceltaModello() {
  // Modalità standard: niente modello, lo sceglie il server per questo computer e questo vestito.
  if (!stato.avanzata) return {};
  const s = $("#modello").value;
  if (!s) return null;
  if (s === AUTO) return {};
  const { tipo, url, modello } = JSON.parse(s);
  return { motore_tipo: tipo, motore_url: url, modello };
}

function modelloPronto(v) {
  const s = $("#modello").value;
  return stato.avanzata && s !== AUTO ? !!s : !!(v && v.modello_auto);
}

function opzioniKo(v) { const o = stato.opzioni[v.id]; return (v.selezione || v.tipo_input === "lavoro") && !!o && o.disponibile === false; }

function aggiornaInvia() {
  const v = vestito(stato.modo) || CHAT, inv = $("#invia"), sola = !!convSpenta();
  $("#testo").disabled = sola;
  if (sola && !stato.inCorso) { inv.textContent = "Invia"; inv.disabled = $("#allega").disabled = true; return; }
  const pronto = usabile(v) && modelloPronto(v) && !opzioniKo(v);
  if (v.tipo_input === "lavoro") {
    const corre = stato.lavoro && stato.conv && stato.lavoro.conv === stato.conv.id;
    const file = $("#m-file"), campi = Object.values(campiModulo());
    inv.textContent = corre ? "Annulla" : "Avvia";
    inv.disabled = !corre && (!!stato.lavoro || !pronto || !$("#testo").value.trim() || campi.some((x) => !x)
      || (!!file && !file.files.length));
    return;
  }
  const occupato = !!stato.inCorso;
  const haContenuto = !!$("#testo").value.trim() || stato.allegati.length > 0 || stato.immagini.length > 0;
  inv.textContent = occupato ? "Ferma" : "Invia";
  inv.disabled = !occupato && (!pronto || !haContenuto || stato.caricaAllegati);
  $("#allega").disabled = occupato || stato.caricaAllegati;
}

// ── Barra laterale (Blocco 1): Progetti (cartelle di un livello) e Chat libere ──
// Una chat con un progetto che non esiste più (eliminato a metà, file copiati a mano) sta fra le Chat libere.
const chiaveAperti = "verice.progetti.aperti";
function progettiAperti() {
  try { return new Set(JSON.parse(localStorage.getItem(chiaveAperti) || "[]")); } catch (e) { return new Set(); }
}
function salvaAperti(s) { localStorage.setItem(chiaveAperti, JSON.stringify([...s])); }
const progetto = (pid) => stato.progetti.find((p) => p.id === pid) || null;

function chiudiMenuSposta() { const m = document.querySelector(".menu-sposta"); if (m) m.remove(); }
function impostaBarra(aperta) {
  const attiva = !!aperta;
  document.body.classList.toggle("barra-aperta", attiva);
  const btn = $("#barra-btn"), sfondo = $("#barra-sfondo");
  if (btn) { btn.setAttribute("aria-expanded", attiva ? "true" : "false"); btn.classList.toggle("on", attiva); }
  if (sfondo) sfondo.hidden = !attiva;
}
document.addEventListener("click", (e) => { if (!e.target.closest(".menu-sposta, .voce .sposta")) chiudiMenuSposta(); });
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  chiudiMenuSposta();
  const dlg = $("#progetto-dialogo");
  if ((dlg && dlg.open) || $("#conferma").open || $("#gestione").open || $("#pacchetti").open) return;
  if (stato.guidaAperta) { stato.guidaAperta = false; disegnaGuida(); $("#guida-btn").focus(); }
  if (document.body.classList.contains("barra-aperta")) { impostaBarra(false); $("#barra-btn").focus(); }
});
addEventListener("resize", () => { chiudiMenuSposta(); if (innerWidth > 760) impostaBarra(false); });
$("#barra-btn").onclick = () => impostaBarra(!document.body.classList.contains("barra-aperta"));
$("#barra-sfondo").onclick = () => { impostaBarra(false); $("#barra-btn").focus(); };

function azione(testo, classe, etichetta, fn) {
  const b = nodo("button", "azione " + classe, testo); b.type = "button";
  b.title = etichetta; b.setAttribute("aria-label", etichetta);
  b.onclick = (e) => { e.stopPropagation(); fn(e); };
  return b;
}

async function caricaElenco() {
  const [voci, progetti] = await Promise.all([api("/api/conversazioni"), api("/api/progetti").catch(() => stato.progetti)]);
  stato.progetti = progetti;
  stato.voci = voci;
  disegnaBarra();
}

function disegnaBarra() {
  const el = $("#elenco"); el.innerHTML = "";
  const aperti = progettiAperti();
  const ids = new Set(stato.progetti.map((p) => p.id));
  const testa = nodo("div", "sezione-barra");
  testa.append(nodo("span", "", "Progetti"));
  const nuovo = nodo("button", "piccolo", "+ Progetto"); nuovo.type = "button"; nuovo.id = "nuovo-progetto";
  nuovo.title = "Crea un progetto: raccoglie chat, istruzioni e file comuni";
  nuovo.onclick = () => apriProgetto(null);
  testa.append(nuovo);
  el.appendChild(testa);
  if (!stato.progetti.length) el.appendChild(nodo("div", "vuoto-barra", "Nessun progetto. Un progetto tiene insieme le chat dello stesso lavoro."));
  for (const p of stato.progetti) {
    const aperto = aperti.has(p.id);
    const cartella = nodo("div", "cartella" + (stato.progettoAttivo === p.id && !stato.conv ? " attiva" : ""));
    cartella.dataset.progetto = p.id;
    const freccia = nodo("button", "freccia", aperto ? "▾" : "▸"); freccia.type = "button";
    freccia.setAttribute("aria-expanded", aperto ? "true" : "false");
    freccia.setAttribute("aria-label", (aperto ? "Chiudi " : "Apri ") + p.nome);
    const nome = nodo("span", "t", p.nome); nome.title = p.nome;
    const nCaricati = (p.file || []).length;
    const nCartella = (p.stato_cartella && p.stato_cartella.ok) ? (p.stato_cartella.file || 0) : 0;
    const nFile = nCaricati + nCartella;
    const badge = nodo("span", "badge", `${p.chat} chat · ${nFile} file`);
    badge.title = `${p.chat} ${p.chat === 1 ? "conversazione" : "conversazioni"}, ${nFile} file di progetto` +
      (p.cartella_locale ? ` (${nCartella} da cartella collegata)` : "");
    const comprimi = () => {
      const s = progettiAperti();
      if (aperto) s.delete(p.id); else s.add(p.id);
      salvaAperti(s); disegnaBarra();
    };
    freccia.onclick = (e) => { e.stopPropagation(); comprimi(); };
    cartella.onclick = comprimi;
    cartella.append(freccia, nome, badge,
      azione("+", "nuova-in", `Nuova chat nel progetto ${p.nome}`, () => nuovaChat(p.id)),
      azione("⋯", "impostazioni", `Istruzioni e file del progetto ${p.nome}`, () => apriProgetto(p.id)));
    el.appendChild(cartella);
    if (aperto) {
      const figli = stato.voci.filter((v) => v.progetto_id === p.id);
      const gruppo = nodo("div", "figli");
      if (!figli.length) gruppo.appendChild(nodo("div", "vuoto-barra", "Nessuna chat: usa + per iniziarne una."));
      for (const v of figli) gruppo.appendChild(vocePer(v));
      el.appendChild(gruppo);
    }
  }
  const libere = nodo("div", "sezione-barra"); libere.append(nodo("span", "", "Chat libere"));
  el.appendChild(libere);
  const fuori = stato.voci.filter((v) => !v.progetto_id || !ids.has(v.progetto_id));
  if (!fuori.length) el.appendChild(nodo("div", "vuoto-barra", "Nessuna conversazione."));
  for (const v of fuori) el.appendChild(vocePer(v));
  aggiornaBannerProgetto();            // il numero di file del progetto può essere cambiato
}

function vocePer(v) {
  const d = nodo("div", "voce" + (stato.conv && stato.conv.id === v.id ? " attiva" : ""));
  d.dataset.id = v.id; d.tabIndex = 0;
  const t = nodo("span", "t", v.titolo); t.title = v.titolo;
  const modo = stato.alias[v.modo] || v.modo;
  const m = nodo("span", "m", modo === "chat" ? "" : ((vestito(modo) || {}).nome || modo));
  d.append(t, m,
    azione("✎", "rinomina", "Rinomina", () => rinomina(d, v)),
    azione("⇄", "sposta", "Sposta in un progetto", (e) => menuSposta(e.currentTarget, v)),
    azione("✕", "x", "Elimina", () => eliminaConversazione(v)));
  d.onclick = () => apri(v.id);
  d.onkeydown = (e) => { if (e.key === "Enter" && e.target === d) apri(v.id); };
  return d;
}

// ── Conferme e notifiche in pagina: niente confirm()/alert() del browser, che bloccano la pagina,
// ignorano il tema e nella finestra dedicata mostrano l'indirizzo locale come titolo. ──
let confermaAperta = null;
function chiedi({ titolo, testo = "", conferma = "Elimina", annulla = "Annulla", distruttivo = true }) {
  const dlg = $("#conferma");
  if (confermaAperta) confermaAperta(false);                  // una sola domanda alla volta
  dlg.innerHTML = "";
  const box = nodo("div", "conferma-box");
  const no = nodo("button", "bottone secondario conferma-no", annulla); no.type = "button";
  const si = nodo("button", "bottone conferma-si" + (distruttivo ? " distruttivo" : ""), conferma); si.type = "button";
  const azioni = nodo("div", "conferma-azioni"); azioni.append(no, si);
  const t = nodo("h2", "", titolo); t.id = "conferma-titolo";
  const p = nodo("p", "", testo); p.id = "conferma-testo";
  box.append(t, p, azioni); dlg.append(box);
  const prima = document.activeElement;
  return new Promise((risolvi) => {
    const fine = (esito) => {
      if (confermaAperta !== fine) return;
      confermaAperta = null;
      dlg.onclick = dlg.oncancel = dlg.onclose = null;
      if (dlg.open) dlg.close();
      if (prima && prima.isConnected && typeof prima.focus === "function") prima.focus();
      risolvi(esito);
    };
    confermaAperta = fine;
    no.onclick = () => fine(false);
    si.onclick = () => fine(true);
    dlg.oncancel = (e) => { e.preventDefault(); fine(false); };           // Escape
    dlg.onclose = () => fine(false);
    dlg.onclick = (e) => { if (e.target === dlg) fine(false); };          // clic sullo sfondo
    dlg.showModal();
    no.focus();                                                           // l'azione sicura ha il fuoco
  });
}
function notifica(testo, tipo = "ok") {
  const n = $("#notifica");
  n.textContent = testo; n.className = tipo; n.hidden = false;
  clearTimeout(notifica._timer); notifica._timer = setTimeout(() => { n.hidden = true; }, tipo === "errore" ? 6000 : 3000);
}

// ── Elenchi gestibili dall'utente (manifest: modulo.campi[].gestione) ──
// Il vestito dichiara testi e indirizzo (solo locale: /api/...); lo scheletro offre l'editor «matrice_rischio»:
// nome, due scale, livelli, matrice completa e istruzioni per il modello. Le altre parti della definizione
// (valori calcolati, campi per riga, sezioni) restano come sono: si cambiano importando un file. La validazione
// vera è del server: qui solo i controlli che evitano un giro inutile.
// La «nuova» voce si crea da tre corsie dichiarate dal vestito (gestione.corsie): «genera» (il modello prepara una
// bozza da una descrizione o da un documento: anteprima da confermare), «modello» (una base pronta) e «importa»
// (un file esportato). Nell'editor restano in vista nome, descrizione e istruzioni; scale e matrice stanno in un
// riquadro avanzato chiuso. Se il vestito dichiara i tipi (gestione.tipi), l'editor offre anche il tipo «senza»
// griglia: niente scale né matrice, solo fasi con stati chiusi (la base arriva dal server, gestione.tipi.senza.modello).
const gestione = { v: null, c: null, g: null, dati: null, bozza: null, modo: "elenco", editor: "nuova", matrice: {}, origine: null,
  corsia: 0, generazione: null, riferimento: null, senza: false, assi: [] };
function gestioneDi(c) {
  const g = c && c.gestione;
  return g && g.tipo === "matrice_rischio" && typeof g.api === "string" && /^\/api\/[a-z0-9_/-]+$/.test(g.api) ? g : null;
}
function chiaveLibera(base) {
  const usate = new Set(((gestione.dati && gestione.dati.voci) || []).map((x) => x.id));
  const radice = (base || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_").replace(/^[_-]+|[_-]+$/g, "").slice(0, 40) || "voce";
  let id = radice, n = 2;
  while (usate.has(id)) id = `${radice}_${n++}`;
  return id;
}
async function caricaGestione() {
  gestione.dati = await api(gestione.g.api);
  return gestione.dati;
}
async function apriGestione(v, c) {
  const g = gestioneDi(c), dlg = $("#gestione");
  if (!g) return;
  Object.assign(gestione, { v, c, g, origine: document.activeElement });
  dlg.onclose = () => {
    const o = gestione.origine; gestione.modo = "elenco"; fermaGenerazione();
    if (o && o.isConnected) o.focus();
  };
  // Escape nell'editor o nella scelta della corsia torna all'elenco; nell'elenco chiude.
  dlg.oncancel = (e) => { if (gestione.modo !== "elenco") { e.preventDefault(); fermaGenerazione(); disegnaElencoGestione(); } };
  try { await caricaGestione(); } catch (e) { gestione.dati = { voci: [], problemi: [] }; notifica("Elenco non disponibile: " + e.message, "errore"); }
  disegnaElencoGestione();
  if (!dlg.open) dlg.showModal();
  const primo = dlg.querySelector(".gestione-voce button, .gestione-piede button");
  if (primo) primo.focus();
}
function testaGestione(titolo) {
  const t = nodo("div", "gestione-testa"), h = nodo("h2", "", titolo); h.id = "gestione-titolo";
  const x = nodo("button", "chiudi-dialogo", "×"); x.type = "button"; x.setAttribute("aria-label", "Chiudi");
  x.onclick = () => $("#gestione").close();
  t.append(h, x);
  return t;
}
function disegnaElencoGestione() {
  gestione.modo = "elenco";
  const dlg = $("#gestione"), g = gestione.g, d = gestione.dati || { voci: [], problemi: [] };
  dlg.innerHTML = "";
  const box = nodo("div", "gestione-box");
  box.append(testaGestione(g.titolo || g.bottone || "Gestisci"));
  if (g.nota) box.append(nodo("p", "gestione-nota", g.nota));
  if ((d.problemi || []).length) {
    const a = nodo("div", "avviso gestione-problemi");
    a.append(nodo("strong", "", "Alcuni file su questo computer non sono stati caricati:"));
    const ul = nodo("ul");
    for (const p of d.problemi) ul.append(nodo("li", "", `${p.file}: ${p.motivo}`));
    a.append(ul); box.append(a);
  }
  const err = nodo("div", "gestione-errore"); err.setAttribute("role", "alert"); box.append(err);
  const ul = nodo("ul", "gestione-elenco");
  for (const x of d.voci || []) {
    const li = nodo("li", "gestione-voce"); li.dataset.id = x.id;
    const testo = nodo("div", "gv-testo"), titolo = nodo("div", "gv-titolo");
    titolo.append(nodo("strong", "", x.nome),
      nodo("span", "gv-badge" + (x.personalizzata ? " tua" : ""), x.personalizzata ? (g.personalizzata || "Tua") : (g.integrata || "Integrata")));
    testo.append(titolo, nodo("span", "gv-desc", x.descrizione || ""));
    if (x.riferimento && x.riferimento.nome) testo.append(nodo("span", "gv-rif", `${g.con_riferimento || "Riferimento"}: ${x.riferimento.nome}`));
    const az = nodo("div", "gv-azioni");
    if (x.personalizzata) az.append(bottone("Modifica", () => apriEditor("modifica", x.definizione), true));
    else az.append(bottone("Duplica come base", () => apriEditor("nuova", duplicato(x.definizione)), true));
    az.append(bottone("Esporta", () => esportaDefinizione(x.definizione), true));
    if (x.personalizzata) { const b = bottone("Elimina", () => eliminaVoceGestione(x), true); b.classList.add("pd-elimina"); az.append(b); }
    for (const b of az.children) b.type = "button";
    li.append(testo, az); ul.append(li);
  }
  box.append(ul);
  const piede = nodo("div", "gestione-piede");
  const nuova = bottone("＋ " + (g.nuova || "Nuova"), () => apriNuova()); nuova.type = "button"; nuova.id = "gestione-nuova";
  piede.append(nodo("span", "spazio"), nuova);
  box.append(piede);
  dlg.append(box);
}
function corsie() { return (gestione.g.corsie || []).filter((c) => ["genera", "modello", "importa"].includes(c.tipo)); }
function corsiaDi(tipo) { return corsie().find((c) => c.tipo === tipo) || {}; }
// Le tre corsie come schede (tastiera: frecce, Home, Fine). Senza corsie dichiarate: l'editor sul modello vuoto.
function apriNuova(indice) {
  const lista = corsie();
  if (!lista.length) { apriEditor("nuova", structuredClone(gestione.dati.modello_vuoto || {})); return; }
  gestione.modo = "nuova"; gestione.corsia = Math.min(Math.max(0, indice ?? gestione.corsia ?? 0), lista.length - 1);
  const g = gestione.g, dlg = $("#gestione");
  dlg.innerHTML = "";
  const box = nodo("div", "gestione-box gestione-nuova");
  box.append(testaGestione(g.nuova || "Nuova"));
  const schede = nodo("div", "gestione-schede"); schede.setAttribute("role", "tablist");
  schede.setAttribute("aria-label", g.nuova || "Nuova");
  const pannelli = [];
  lista.forEach((c, i) => {
    const t = nodo("button", "gs-scheda", c.scheda || c.titolo); t.type = "button"; t.id = `gs-scheda-${c.tipo}`;
    t.setAttribute("role", "tab"); t.setAttribute("aria-controls", `gs-pannello-${c.tipo}`);
    const scelta = i === gestione.corsia;
    t.setAttribute("aria-selected", String(scelta)); t.tabIndex = scelta ? 0 : -1;
    t.onclick = () => { if (i !== gestione.corsia) { fermaGenerazione(); apriNuova(i); $(`#gs-scheda-${c.tipo}`).focus(); } };
    t.onkeydown = (e) => {
      const n = lista.length, dove = { ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 }[e.key];
      if (dove === undefined) return;
      e.preventDefault(); fermaGenerazione(); apriNuova(dove); $(`#gs-scheda-${lista[dove].tipo}`).focus();
    };
    schede.append(t);
    if (scelta) {
      const p = nodo("section", "gestione-pannello"); p.id = `gs-pannello-${c.tipo}`;
      p.setAttribute("role", "tabpanel"); p.setAttribute("aria-labelledby", t.id);
      p.append(nodo("h3", "gestione-sottotitolo", c.titolo || c.scheda));
      if (c.nota) p.append(nodo("p", "gestione-nota", c.nota));
      ({ genera: pannelloGenera, modello: pannelloModello, importa: pannelloImporta })[c.tipo](p, c);
      pannelli.push(p);
    }
  });
  const err = nodo("div", "gestione-errore"); err.setAttribute("role", "alert");
  const piede = nodo("div", "gestione-piede");
  const indietro = bottone("Indietro", () => { fermaGenerazione(); disegnaElencoGestione(); }, true); indietro.type = "button";
  piede.append(indietro);
  box.append(schede, ...pannelli, err, piede);
  dlg.append(box);
}
function pannelloGenera(p, c) {
  const testo = document.createElement("textarea"); testo.id = "gn-testo"; testo.rows = 4; testo.maxLength = 6000;
  if (c.segnaposto) testo.placeholder = c.segnaposto;
  const file = document.createElement("input"); file.type = "file"; file.id = "gn-file"; file.accept = c.accetta || "";
  const avvia = nodo("button", "bottone", c.bottone || "Analizza"); avvia.type = "button"; avvia.id = "gn-avvia";
  avvia.onclick = () => avviaGenerazione(c);
  const stato = nodo("div", "gn-stato"); stato.id = "gn-stato"; stato.hidden = true;
  const barra = document.createElement("progress"); barra.id = "gn-barra"; barra.max = 1; barra.value = 0;
  const testoStato = nodo("span", "gn-testo-stato"); testoStato.id = "gn-testo-stato";
  testoStato.setAttribute("role", "status"); testoStato.setAttribute("aria-live", "polite");
  const ferma = nodo("button", "bottone secondario", c.annulla || "Annulla"); ferma.type = "button"; ferma.id = "gn-annulla";
  ferma.onclick = () => fermaGenerazione(true);
  barra.setAttribute("aria-labelledby", testoStato.id);
  stato.append(barra, testoStato, ferma);
  const azioni = nodo("div", "gn-azioni"); azioni.append(avvia);
  p.append(campoEditor(c.etichetta_testo || "Descrizione", testo),
    sceltaFile(file, c.etichetta_file || "Documento", c.aiuto_file), azioni, stato);
}
// Il controllo file del browser scrive «Choose File» nella lingua del sistema: qui un bottone in italiano
// apre lo stesso input (nascosto), e accanto c'è il nome del file scelto. Nome accessibile: etichetta + bottone;
// descrizione: il file scelto (o quanti, se l'input ne accetta più d'uno).
function rigaSceltaFile(input, etichettaId) {
  const nessuno = "Nessun file scelto", nome = nodo("span", "nome-file", nessuno); nome.id = `${input.id}-nome`;
  const b = nodo("button", "bottone secondario", "Scegli file"); b.type = "button"; b.id = `${input.id}-scegli`;
  b.setAttribute("aria-labelledby", `${etichettaId} ${b.id}`); b.setAttribute("aria-describedby", nome.id);
  b.onclick = () => input.click();
  input.hidden = true; input.tabIndex = -1;
  input.addEventListener("change", () => {
    const f = [...input.files];
    nome.textContent = !f.length ? nessuno : f.length > 1 ? `${f.length} file scelti`
      : `${f[0].name} (${Math.max(1, Math.round(f[0].size / 1024))} KB)`;
  });
  const riga = nodo("div", "scelta-file-riga"); riga.append(b, nome, input);
  return riga;
}
function sceltaFile(input, etichetta, aiuto) {
  const box = nodo("div", "pd-campo ge-campo scelta-file"), titolo = nodo("span", "", etichetta);
  titolo.id = `${input.id}-etichetta`;
  box.append(titolo, rigaSceltaFile(input, titolo.id));
  if (aiuto) box.append(nodo("span", "pd-aiuto", aiuto));
  return box;
}
function pannelloModello(p, c) {
  const s = document.createElement("select"); s.id = "gm-base";
  for (const m of (gestione.dati && gestione.dati.modelli) || []) {
    const o = document.createElement("option"); o.value = m.id; o.textContent = m.nome; s.append(o);
  }
  const usa = nodo("button", "bottone", "Continua"); usa.type = "button"; usa.id = "gm-continua";
  usa.onclick = () => {
    const m = ((gestione.dati && gestione.dati.modelli) || []).find((x) => x.id === s.value);
    if (!m) return;
    const d = structuredClone(m.definizione);
    const integrata = ((gestione.dati && gestione.dati.voci) || []).some((v) => v.id === m.id);
    if (integrata) { d.nome = (d.nome + " (copia)").slice(0, 120); d.id = chiaveLibera(m.id + "_copia"); }
    else { d.nome = ""; d.id = ""; }
    apriEditor("nuova", d);
  };
  const azioni = nodo("div", "gn-azioni"); azioni.append(usa);
  p.append(campoEditor(c.etichetta || "Base", s), azioni);
}
function pannelloImporta(p, c) {
  if (c.aiuto) p.append(nodo("p", "gestione-aiuto", c.aiuto));
  const file = document.createElement("input"); file.type = "file"; file.accept = ".json,application/json"; file.hidden = true;
  file.id = "gestione-file"; file.onchange = () => { const f = file.files[0]; file.value = ""; importaDefinizione(f); };
  const scegli = bottone(c.bottone || "Scegli il file…", () => file.click()); scegli.type = "button"; scegli.id = "gi-scegli";
  const azioni = nodo("div", "gn-azioni"); azioni.append(file, scegli);
  if (typeof c.esempio === "string" && /^\/api\/[a-z0-9_/-]+$/.test(c.esempio)) {
    const es = bottone(c.esempio_bottone || "Esempio", () => scaricaConStato(es, () => scaricaFile(c.esempio, "esempio.json"),
      es.textContent), true);
    es.type = "button"; es.id = "gi-esempio"; azioni.append(es);
  }
  p.append(azioni);
}
async function avviaGenerazione(c) {
  if (typeof c.api !== "string" || !/^\/api\/[a-z0-9_/-]+$/.test(c.api)) return;
  const testo = $("#gn-testo").value.trim(), f = $("#gn-file").files[0];
  if (!testo && !f) { errore("Scrivi una descrizione o scegli un documento."); $("#gn-testo").focus(); return; }
  if (f && f.size > 10 * 1024 * 1024) { errore("Il documento supera 10 MB."); return; }
  const scelta = sceltaModello();
  if (scelta === null) { errore("Scegli un modello nella barra in alto."); return; }
  errore("");
  const avvia = $("#gn-avvia"); avvia.disabled = true;
  $("#gn-stato").hidden = false; $("#gn-barra").value = 0; $("#gn-testo-stato").textContent = "Invio…";
  try {
    const corpo = { descrizione: testo, ...scelta, keep_alive: keepAlive() };
    if (f) corpo.file = { nome: f.name, contenuto_b64: await fileABase64(f) };
    const g = await api(c.api, { method: "POST", body: JSON.stringify(corpo) });
    gestione.generazione = { id: g.id, api: c.api };
    await seguiGenerazione(c, g);
  } catch (e) {
    errore("Non riuscita: " + e.message);
    if (avvia.isConnected) { avvia.disabled = false; $("#gn-stato").hidden = true; }
  }
}
async function seguiGenerazione(c, s) {
  const id = s.id;
  while (gestione.generazione && gestione.generazione.id === id) {
    if ($("#gn-barra")) { $("#gn-barra").value = s.progresso || 0; $("#gn-testo-stato").textContent = s.testo_progresso || ""; }
    if (s.finito) break;
    await new Promise((r) => setTimeout(r, 600));
    if (!gestione.generazione || gestione.generazione.id !== id) return;
    s = await api(`${c.api}/${encodeURIComponent(id)}`);
  }
  if (!gestione.generazione || gestione.generazione.id !== id) return;
  gestione.generazione = null;
  if (s.stato === "completato" && s.bozza) {
    const d = s.bozza; d.id = chiaveLibera(d.id || d.nome);
    apriEditor("nuova", d, { riepilogo: s, riferimento: s.riferimento ? id : null });
    return;
  }
  if ($("#gn-avvia")) { $("#gn-avvia").disabled = false; $("#gn-stato").hidden = true; }
  if (s.stato === "fallito") errore(s.errore || "Non riuscita.");
}
// Ferma il controllo dell'avanzamento; con `chiedi` (o se il dialog si chiude a metà) ferma anche il lavoro.
function fermaGenerazione(annullaSulServer = true) {
  const g = gestione.generazione;
  gestione.generazione = null;
  if (g && annullaSulServer) api(`${g.api}/${encodeURIComponent(g.id)}/annulla`, { method: "POST" }).catch(() => {});
  if ($("#gn-avvia")) { $("#gn-avvia").disabled = false; $("#gn-stato").hidden = true; }
}
function duplicato(def) {
  const d = structuredClone(def);
  d.nome = (d.nome + " (copia)").slice(0, 120);
  d.id = chiaveLibera(def.id + "_copia");
  return d;
}
function testoValori(lista, chiave) {
  return (lista || []).map((v) => v[chiave] ? `${v.valore} — ${v[chiave]}` : v.valore).join("\n");
}
function valoriDa(testo, chiave) {
  return testo.split("\n").map((r) => r.trim()).filter(Boolean).map((r) => {
    const m = r.match(/^(.*?)\s+[—–-]\s+(.*)$/);
    return m ? { valore: m[1].trim(), [chiave]: m[2].trim() } : { valore: r, [chiave]: "" };
  });
}
function campoEditor(etichetta, el, aiuto) {
  const l = nodo("label", "pd-campo ge-campo"); l.append(etichetta, el);
  if (aiuto) l.append(nodo("span", "pd-aiuto", aiuto));
  return l;
}
// ── Tipo di valutazione: con scala e matrice, oppure senza (fasi e stati) ──
function tipiDi(g) {
  const t = g && g.tipi;
  return t && typeof t.campo === "string" && t.senza && typeof t.senza.valore === "string" ? t : null;
}
function senzaGriglia(d) { const t = tipiDi(gestione.g); return !!t && !!d && d[t.campo] === t.senza.valore; }
function baseSenza() { const t = tipiDi(gestione.g); return (t && gestione.dati && gestione.dati[t.senza.modello]) || null; }
// Le fasi nel tipo «senza»: quelle della bozza, ma una fase di un tipo che la base non usa (quella che stima le scale)
// diventa come la fase a stati della base, con i suoi stati; nessuna fase: quelle della base.
function fasiSenza(fasi) {
  const base = baseSenza();
  if (!base) return fasi || [];
  if (!(fasi || []).length) return structuredClone(base.fasi || []);
  const tipi = new Set((base.fasi || []).map((f) => f.tipo)), stati = (base.fasi || []).find((f) => Array.isArray(f.stati));
  return fasi.map((f) => tipi.has(f.tipo) || !stati ? f : { ...f, tipo: stati.tipo, stati: structuredClone(stati.stati) });
}
function fasiCorrenti() { return gestione.senza ? fasiSenza(gestione.bozza.fasi) : (gestione.bozza.fasi || []); }
function testoFase(f) {
  const t = f.prefisso ? `${f.titolo} (${f.prefisso}-01, ${f.prefisso}-02…)` : f.titolo;
  return Array.isArray(f.stati) ? `${t} — ${f.stati.map((x) => x.valore || x).join(" · ")}` : t;
}
function disegnaFasi() {
  const fasi = fasiCorrenti();
  for (const ol of document.querySelectorAll("#gestione .ge-fasi-elenco")) {
    ol.innerHTML = ""; for (const f of fasi) ol.append(nodo("li", "", testoFase(f)));
  }
  const box = $("#ge-fasi"); if (box) box.hidden = !fasi.length;
}
// La riga «Scala» del riepilogo: le due scale e i livelli, oppure (senza griglia) gli stati delle fasi a stati.
function rigaScala(d, c) {
  const t = tipiDi(gestione.g);
  if (gestione.senza || !Array.isArray(d.assi) || d.assi.length !== 2) {
    const stati = fasiCorrenti().filter((f) => Array.isArray(f.stati));
    return [(t && t.stati) || "Stati", stati.map((f) => `${f.titolo}: ${f.stati.map((x) => x.valore || x).join(" · ")}`).join("; ") || "—"];
  }
  const [a0, a1] = d.assi, vals = (a) => (a.valori || []).map((x) => x.valore).join(" → ");
  return [c.scala || "Scala", `${a0.nome}: ${vals(a0)} · ${a1.nome}: ${vals(a1)} · ${(d.livelli_rischio || []).map((x) => x.valore).join(" → ")}`];
}
function cambiaTipo(senza) {
  const t = tipiDi(gestione.g);
  if (!t || (senza && !baseSenza())) return;
  gestione.senza = senza;
  $("#ge-griglia").hidden = senza;
  $("#ge-avanzate summary").textContent = senza ? (t.avanzate_senza || gestione.g.avanzate || "Avanzate") : (gestione.g.avanzate || "Avanzate");
  disegnaFasi();
  const dt = $("#ge-riepilogo-scala");
  if (dt) { const [k, v] = rigaScala(gestione.bozza, corsiaDi("genera")); dt.textContent = k; dt.nextElementSibling.textContent = v; }
}
function riepilogoBozza(d, r) {
  const c = corsiaDi("genera"), box = nodo("section", "ge-riepilogo"); box.id = "ge-riepilogo";
  box.append(nodo("h3", "gestione-sottotitolo", c.riepilogo || "Riepilogo"));
  const dl = nodo("dl");
  const voce = (k, v) => { const dt = nodo("dt", "", k); dl.append(dt); const dd = nodo("dd"); dd.append(v); dl.append(dd); return dt; };
  voce("Nome", d.nome);
  if (fasiCorrenti().length) voce(c.fasi || "Fasi", nodo("ol", "ge-fasi-elenco"));
  else voce(c.fasi || "Fasi", (d.sezioni_rapporto || []).map((x) => x.titolo).join(" · "));
  voce(...rigaScala(d, c)).id = "ge-riepilogo-scala";
  voce(c.istruzioni || "Istruzioni", d.istruzioni_dominio || "—");
  if (r.riferimento) voce(c.riferimento || "Riferimento", `${r.riferimento.nome}${r.riferimento.pagine ? ` · ${r.riferimento.pagine} pagine` : ""}`);
  if ((r.note || []).length) { const ul = nodo("ul"); for (const n of r.note) ul.append(nodo("li", "", n)); voce(c.note || "Note", ul); }
  box.append(dl);
  return box;
}
function apriEditor(modo, def, extra = {}) {
  const griglia = def && Array.isArray(def.assi) && def.assi.length === 2 && Array.isArray(def.livelli_rischio);
  const senza = senzaGriglia(def);
  // Senza griglia le scale dell'editor (nascoste) partono dal modello vuoto: servono solo se si cambia tipo.
  const base = griglia ? def : senza ? (gestione.dati && gestione.dati.modello_vuoto) : null;
  if (!def || !base || (senza && !baseSenza())) {
    errore("Il file non contiene una definizione utilizzabile: servono due scale e i livelli di rischio."); return;
  }
  gestione.riferimento = extra.riferimento || null;
  gestione.modo = "editor"; gestione.editor = modo; gestione.bozza = structuredClone(def); gestione.senza = senza;
  gestione.assi = structuredClone(base.assi); gestione.matrice = structuredClone(base.matrice || {});
  const g = gestione.g, dlg = $("#gestione"), d = gestione.bozza;
  dlg.innerHTML = "";
  const form = nodo("form", "gestione-box gestione-editor"); form.noValidate = true;
  form.onsubmit = (e) => { e.preventDefault(); salvaEditor(); };
  form.append(testaGestione(modo === "modifica" ? (g.modifica || "Modifica") : (g.nuova || "Nuova")));
  const input = (id, valore, max) => { const i = document.createElement("input"); i.id = id; i.value = valore || ""; i.maxLength = max; i.autocomplete = "off"; return i; };
  const area = (id, valore, max, righe) => { const t = document.createElement("textarea"); t.id = id; t.value = valore || ""; t.maxLength = max; t.rows = righe; return t; };
  if (extra.riepilogo) form.append(riepilogoBozza(d, extra.riepilogo));
  else {
    const f = nodo("div", "ge-campo pd-campo ge-fasi"); f.id = "ge-fasi";
    f.append(nodo("span", "", corsiaDi("genera").fasi || "Fasi"), nodo("ol", "ge-fasi-elenco")); form.append(f);
  }
  form.append(campoEditor("Nome", input("ge-nome", d.nome, 120)),
    campoEditor("Ambito e descrizione", area("ge-descrizione", d.descrizione, 600, 2)),
    campoEditor("Istruzioni per il modello", area("ge-istruzioni", d.istruzioni_dominio, 4000, 4),
      "Linee guida del tuo dominio. Le regole sulle citazioni dai documenti restano comunque attive."));
  const tipi = tipiDi(g);
  if (tipi && baseSenza()) {
    const fs = nodo("fieldset", "ge-tipo"); fs.append(nodo("legend", "", tipi.etichetta || "Tipo"));
    for (const [chiave, o] of [["con", tipi.con || {}], ["senza", tipi.senza]]) {
      const l = nodo("label", "ge-tipo-voce"), r = document.createElement("input");
      r.type = "radio"; r.name = "ge-tipo"; r.id = `ge-tipo-${chiave}`; r.checked = (chiave === "senza") === senza;
      r.onchange = () => cambiaTipo(chiave === "senza");
      const testo = nodo("span", "ge-tipo-testo"); testo.append(nodo("strong", "", o.etichetta || chiave));
      if (o.aiuto) { const a = nodo("span", "pd-aiuto", o.aiuto); a.id = `ge-tipo-${chiave}-aiuto`; r.setAttribute("aria-describedby", a.id); testo.append(a); }
      l.append(r, testo); fs.append(l);
    }
    form.append(fs);
  }
  // Scale, livelli e matrice: già compilati e validi, in un riquadro chiuso; senza griglia restano nascosti.
  const avanzate = nodo("details", "ge-avanzate"); avanzate.id = "ge-avanzate";
  avanzate.append(nodo("summary", "", g.avanzate || "Avanzate"));
  const corpo = nodo("div", "ge-avanzate-corpo");
  corpo.append(campoEditor("Riferimento", input("ge-standard", d.standard, 120), "Norma o documento di riferimento, se c'è."));
  const blocco = nodo("div", "ge-griglia"); blocco.id = "ge-griglia";
  const scale = nodo("div", "ge-scale");
  gestione.assi.forEach((a, n) => {
    const f = nodo("fieldset", "ge-scala");
    f.append(nodo("legend", "", n === 0 ? "Prima scala (righe della matrice)" : "Seconda scala (colonne)"));
    f.append(campoEditor("Nome", input(`ge-asse-${n}-nome`, a.nome, 60)));
    const t = area(`ge-asse-${n}-valori`, testoValori(a.valori, "descrizione"), 2400, 5);
    if (a.derivato) {
      t.readOnly = true;
      f.append(campoEditor("Valori, dal più basso al più alto", t, "Si calcola da altre stime della definizione: per cambiarla esporta il file, modificalo e importalo."));
    } else {
      t.oninput = disegnaMatrice;
      f.append(campoEditor("Valori, dal più basso al più alto", t, "Uno per riga, facoltativo «Valore — spiegazione»."));
    }
    scale.append(f);
  });
  blocco.append(scale);
  const livelli = area("ge-livelli", testoValori(base.livelli_rischio, "definizione"), 2400, 4); livelli.oninput = disegnaMatrice;
  blocco.append(campoEditor("Livelli di rischio, dal più basso al più alto", livelli, "Uno per riga, facoltativo «Livello — significato»."));
  const m = nodo("div", "ge-campo pd-campo"); m.append(nodo("span", "", "Matrice: il livello per ogni coppia di valori"));
  const tabella = nodo("div", "griglia-matrice"); tabella.id = "ge-matrice"; tabella.setAttribute("role", "group");
  tabella.setAttribute("aria-label", "Matrice dei livelli");
  m.append(tabella); blocco.append(m); corpo.append(blocco);
  corpo.append(campoEditor("Esempio di ambito", area("ge-esempio", d.esempio_guida, 1000, 2), "Compare come suggerimento nel messaggio. Usa solo scenari di fantasia."));
  avanzate.append(corpo); form.append(avanzate);
  const err = nodo("div", "gestione-errore"); err.setAttribute("role", "alert"); form.append(err);
  const piede = nodo("div", "gestione-piede");
  const indietro = bottone("Indietro", () => disegnaElencoGestione(), true); indietro.type = "button";
  const esporta = bottone("Esporta su file", () => { const x = leggiEditor(); if (x) esportaDefinizione(x); }, true); esporta.type = "button";
  const salva = nodo("button", "bottone", "Salva"); salva.type = "submit";
  piede.append(indietro, esporta, nodo("span", "spazio"), salva);
  form.append(piede);
  dlg.append(form);
  disegnaMatrice(); disegnaFasi(); cambiaTipo(senza);
  $("#ge-nome").focus();
}
function scalaEditor(n) {
  const a = gestione.assi[n];
  return a.derivato ? (a.valori || []).map((v) => v.valore) : valoriDa($(`#ge-asse-${n}-valori`).value, "descrizione").map((v) => v.valore);
}
function livelloSuggerito(i, j, n1, n2, livelli) {
  const peso = n1 + n2 > 2 ? (i + j) / (n1 + n2 - 2) : 0;
  return livelli[Math.round(peso * (livelli.length - 1))];
}
function disegnaMatrice() {
  const griglia = $("#ge-matrice");
  if (!griglia) return;
  const righe = scalaEditor(0), colonne = scalaEditor(1);
  const livelli = valoriDa($("#ge-livelli").value, "definizione").map((v) => v.valore);
  griglia.innerHTML = "";
  if (righe.length < 2 || colonne.length < 2 || livelli.length < 2) {
    griglia.append(nodo("p", "pd-aiuto", "Servono almeno due valori per scala e due livelli.")); return;
  }
  const [a0, a1] = [$("#ge-asse-0-nome").value || "Prima scala", $("#ge-asse-1-nome").value || "Seconda scala"];
  const t = nodo("table"), testa = nodo("tr"), angolo = nodo("th", "angolo", `${a0} ↓ · ${a1} →`);
  angolo.scope = "col"; testa.append(angolo);
  for (const c of colonne) { const th = nodo("th", "", c); th.scope = "col"; testa.append(th); }
  const thead = nodo("thead"); thead.append(testa); t.append(thead);
  const corpo = nodo("tbody");
  // Il valore più alto in cima, come nelle matrici di rischio stampate.
  for (let i = righe.length - 1; i >= 0; i--) {
    const r = righe[i], tr = nodo("tr"), th = nodo("th", "", r); th.scope = "row"; tr.append(th);
    colonne.forEach((c, j) => {
      const td = nodo("td"), s = document.createElement("select");
      for (const l of livelli) { const o = document.createElement("option"); o.value = o.textContent = l; s.append(o); }
      const attuale = gestione.matrice[r] && gestione.matrice[r][c];
      s.value = livelli.includes(attuale) ? attuale : livelloSuggerito(i, j, righe.length, colonne.length, livelli);
      (gestione.matrice[r] ||= {})[c] = s.value;
      s.setAttribute("aria-label", `${r} × ${c}`);
      const tinta = () => { td.style.setProperty("--peso", String(livelli.indexOf(s.value) / (livelli.length - 1))); };
      s.onchange = () => { gestione.matrice[r][c] = s.value; tinta(); };
      tinta(); td.append(s); tr.append(td);
    });
    corpo.append(tr);
  }
  t.append(corpo); griglia.append(t);
}
function errore(testo) {
  const e = $("#gestione .gestione-errore");
  if (e) e.textContent = testo; else if (testo) notifica(testo, "errore");
}
function leggiEditor() {
  const d = structuredClone(gestione.bozza);
  d.nome = $("#ge-nome").value.trim(); d.standard = $("#ge-standard").value.trim();
  d.descrizione = $("#ge-descrizione").value.trim(); d.istruzioni_dominio = $("#ge-istruzioni").value.trim();
  d.esempio_guida = $("#ge-esempio").value.trim();
  if (!d.nome) { errore("Scrivi un nome."); $("#ge-nome").focus(); return null; }
  if (!d.descrizione) { errore("Scrivi una descrizione breve."); $("#ge-descrizione").focus(); return null; }
  const tipi = tipiDi(gestione.g);
  if (gestione.senza) {
    // Senza griglia: le fasi (con i loro stati) e nient'altro da stimare. Il server valida il resto.
    Object.assign(d, { [tipi.campo]: tipi.senza.valore, fasi: fasiSenza(gestione.bozza.fasi), fattori: [], assi: [],
      livelli_rischio: [], matrice: {}, campi_extra: [] });
    if (gestione.editor === "nuova") d.id = chiaveLibera(d.id || d.nome);
    return d;
  }
  if (tipi) delete d[tipi.campo];
  if (!Array.isArray(d.assi) || d.assi.length !== 2) {     // la bozza era senza griglia: si riparte dal modello vuoto
    const vuoto = (gestione.dati && gestione.dati.modello_vuoto) || {};
    Object.assign(d, { assi: structuredClone(gestione.assi), fattori: [], campi_extra: [] });
    if (!(d.sezioni_rapporto || []).length) d.sezioni_rapporto = structuredClone(vuoto.sezioni_rapporto || []);
  }
  d.assi.forEach((a, n) => {
    const nome = $(`#ge-asse-${n}-nome`).value.trim();
    if (nome !== a.nome) { a.nome = nome; delete a.etichetta; }
    if (!a.derivato) a.valori = valoriDa($(`#ge-asse-${n}-valori`).value, "descrizione");
  });
  d.livelli_rischio = valoriDa($("#ge-livelli").value, "definizione");
  const righe = scalaEditor(0), colonne = scalaEditor(1), livelli = d.livelli_rischio.map((v) => v.valore);
  if (d.assi.some((a) => !a.nome) || righe.length < 2 || colonne.length < 2 || livelli.length < 2) {
    errore("Ogni scala vuole un nome e almeno due valori; servono almeno due livelli di rischio."); return null;
  }
  d.matrice = {};
  righe.forEach((r, i) => {
    d.matrice[r] = {};
    colonne.forEach((c, j) => {
      const v = gestione.matrice[r] && gestione.matrice[r][c];
      d.matrice[r][c] = livelli.includes(v) ? v : livelloSuggerito(i, j, righe.length, colonne.length, livelli);
    });
  });
  if (gestione.editor === "nuova") d.id = chiaveLibera(d.id || d.nome);
  return d;
}
async function salvaEditor() {
  const d = leggiEditor();
  if (!d) return;
  const g = gestione.g, nuova = gestione.editor === "nuova";
  try {
    const corpo = nuova && gestione.riferimento ? { ...d, riferimento: gestione.riferimento } : d;
    const r = await api(nuova ? g.api : `${g.api}/${encodeURIComponent(d.id)}`, { method: nuova ? "POST" : "PUT", body: JSON.stringify(corpo) });
    gestione.riferimento = null;
    await caricaGestione();
    disegnaElencoGestione();
    await ricaricaScelte(gestione.v, gestione.c.id, r.id);
    notifica(g.salvata || "Salvataggio completato.");
    const b = $("#gestione").querySelector(`.gestione-voce[data-id="${CSS.escape(r.id)}"] button`);
    if (b) b.focus();
  } catch (e) { errore("Non salvata: " + e.message); }
}
function esportaDefinizione(def) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(def, null, 1) + "\n"], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url; a.download = `${def.id || chiaveLibera(def.nome)}.json`;
  a.rel = "noopener"; a.style.display = "none";
  document.body.appendChild(a); a.click();
  setTimeout(() => a.remove(), 1000); setTimeout(() => URL.revokeObjectURL(url), 60000);
}
async function importaDefinizione(file) {
  if (!file) return;
  const limite = ((gestione.dati && gestione.dati.limiti) || {}).byte || 51200;
  if (file.size > limite * 2) { errore(`Il file è troppo grande (al massimo ${Math.round(limite / 1024)} KB).`); return; }
  let d;
  try { d = JSON.parse(await file.text()); } catch { errore("Il file non è leggibile: non contiene una definizione."); return; }
  if (!d || typeof d !== "object" || Array.isArray(d)) { errore("Il file non contiene una definizione."); return; }
  // Un file che riusa un nome già presente diventa una voce nuova: niente sovrascritture silenziose.
  d.id = chiaveLibera(typeof d.id === "string" ? d.id : d.nome);
  apriEditor("nuova", d);
}
async function eliminaVoceGestione(x) {
  const g = gestione.g;
  const ok = await chiedi({ titolo: `Eliminare «${x.nome}»?`,
    testo: "Sparisce dall'elenco su questo computer. I rapporti già fatti non cambiano. Non si può annullare." });
  if (!ok) return;
  try { await api(`${g.api}/${encodeURIComponent(x.id)}`, { method: "DELETE" }); }
  catch (e) { errore("Eliminazione non riuscita: " + e.message); return; }
  const s = $("#modulo").querySelector(`select[data-campo="${gestione.c.id}"]`);
  const eraScelta = s && s.value === x.id;
  await caricaGestione().catch(() => {});
  disegnaElencoGestione();
  await ricaricaScelte(gestione.v, gestione.c.id, eraScelta ? gestione.dati.predefinita : undefined);
  notifica(g.eliminata || "Eliminazione completata.");
  const b = $("#gestione").querySelector(".gestione-voce button, .gestione-piede button");
  if (b) b.focus();
}

async function eliminaConversazione(v) {
  const ok = await chiedi({ titolo: "Eliminare questa conversazione?",
    testo: `«${v.titolo || "Senza titolo"}» e i suoi messaggi verranno cancellati da questo computer. Non si può annullare.` });
  if (!ok) return;
  fermaTitoloInCorso();
  if (stato.conv && stato.conv.id === v.id) fermaInCorso();
  try {
    await api(`/api/conversazioni/${v.id}`, { method: "DELETE" });
  } catch (e) { notifica("Conversazione non eliminata: " + e.message, "errore"); return; }
  if (stato.conv && stato.conv.id === v.id) { stato.conv = null; mostra(); }
  caricaElenco();
  notifica("Conversazione eliminata.");
}

function rinomina(d, v) {
  const t = d.querySelector(".t");
  const campo = document.createElement("input");
  campo.className = "rinomina-campo"; campo.value = v.titolo; campo.maxLength = 80;
  campo.setAttribute("aria-label", "Nuovo titolo");
  let fatto = false;
  const chiudi = async (salva) => {
    if (fatto) return; fatto = true;
    const nuovo = campo.value.trim();
    if (salva && nuovo && nuovo !== v.titolo) {
      fermaTitoloInCorso();
      try {
        await api(`/api/conversazioni/${v.id}`, { method: "PATCH", body: JSON.stringify({ titolo: nuovo }) });
        v.titolo = nuovo; v.titolo_manuale = true;
        if (stato.conv && stato.conv.id === v.id) { stato.conv.titolo = nuovo; stato.conv.titolo_manuale = true; }
      } catch (e) { $("#nota").textContent = "Titolo non cambiato: " + e.message; }
    }
    caricaElenco();
  };
  campo.onclick = (e) => e.stopPropagation();
  campo.onkeydown = (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); chiudi(true); }
    else if (e.key === "Escape") { e.preventDefault(); chiudi(false); }
  };
  campo.onblur = () => chiudi(true);
  t.replaceWith(campo); campo.focus(); campo.select();
}

function menuSposta(bottone, v) {
  const giaAperto = document.querySelector(".menu-sposta");
  chiudiMenuSposta();
  if (giaAperto && giaAperto.dataset.id === v.id) return;
  const menu = nodo("div", "menu-sposta"); menu.dataset.id = v.id; menu.setAttribute("role", "menu");
  const voce = (testo, pid) => {
    const b = nodo("button", pid === (v.progetto_id || null) ? "on" : "", testo); b.type = "button";
    b.setAttribute("role", "menuitem");
    b.onclick = async (e) => {
      e.stopPropagation(); chiudiMenuSposta();
      try {
        await api(`/api/conversazioni/${v.id}`, { method: "PATCH", body: JSON.stringify({ progetto_id: pid }) });
        if (stato.conv && stato.conv.id === v.id) { stato.conv.progetto_id = pid; stato.progettoAttivo = pid; }
        if (pid) { const s = progettiAperti(); s.add(pid); salvaAperti(s); }
      } catch (err) { $("#nota").textContent = "Conversazione non spostata: " + err.message; }
      caricaElenco();
    };
    menu.appendChild(b);
  };
  menu.appendChild(nodo("div", "titolo-menu", "Sposta in"));
  for (const p of stato.progetti) voce(p.nome, p.id);
  voce("Chat libere", null);
  document.body.appendChild(menu);
  const r = bottone.getBoundingClientRect();
  const larghezza = menu.offsetWidth, altezza = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(r.left, innerWidth - larghezza - 8)) + "px";
  menu.style.top = (r.bottom + altezza + 8 > innerHeight ? Math.max(8, r.top - altezza - 4) : r.bottom + 4) + "px";
  const primo = menu.querySelector("button"); if (primo) primo.focus();
}

function nuovaChat(pid) {
  fermaInCorso();
  impostaBarra(false);
  stato.conv = null; stato.progettoAttivo = pid || null;
  if (pid) { const s = progettiAperti(); s.add(pid); salvaAperti(s); }
  mostra(); disegnaBarra(); aggiornaInvia(); $("#testo").focus();
}

// ── Pannello del progetto (dialog nativo): nome, istruzioni, cartella locale e file ──
const MAX_ISTRUZIONI = 4000, MAX_FILE_PROGETTO = 50;
async function caricaFileProgettoBinario(pid, file) {
  const r = await fetch(`/api/progetti/${pid}/file`, {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Verice": "1",
      "X-File-Name": encodeURIComponent(file.name),
    },
    body: file,
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  return r.json();
}
async function apriProgetto(pid) {
  const dlg = $("#progetto-dialogo");
  if (aprendoProgetto || dlg.open) return;
  aprendoProgetto = true;
  let p = null;
  try {
    if (pid) {
      p = await api(`/api/progetti/${pid}`).catch((e) => { $("#nota").textContent = "Progetto non aperto: " + e.message; return null; });
      if (!p) return;
    }
  } finally {
    aprendoProgetto = false;
  }
  if (dlg.open) return;
  dlg.innerHTML = `<form method="dialog" class="pd">
    <h2 id="pd-titolo"></h2>
    <label class="pd-campo">Nome<input id="pd-nome" maxlength="80" required autocomplete="off"></label>
    <label class="pd-campo"><span class="pd-riga">Istruzioni di progetto <span class="pd-conta" id="pd-conta"></span></span>
      <textarea id="pd-istruzioni" rows="5" maxlength="${MAX_ISTRUZIONI}" placeholder="Es. Rispondi in modo formale. Il cliente è un'azienda di logistica: usa i termini del settore."></textarea></label>
    <div class="pd-aiuto">Valgono per tutte le chat del progetto, insieme ai file qui sotto.</div>
    <label class="pd-campo"><span class="pd-riga">Cartella locale (sola lettura) <span class="pd-badge-cartella" id="pd-cartella-stato" hidden></span></span>
      <input id="pd-cartella" autocomplete="off" placeholder="Es. C:\\Lavoro\\DocumentiProgetto oppure /home/utente/progetto"></label>
    <div class="pd-aiuto">I file restano sul tuo PC senza limiti di 10 MB e senza copiarli. Verice li legge automaticamente quando serve.</div>
    <div class="pd-cartella-avviso" id="pd-cartella-avviso" hidden></div>
    <div class="pd-file" id="pd-file-zona">
      <div class="pd-testa"><b>File di progetto</b> <span class="pd-conta" id="pd-file-conta"></span></div>
      <div id="pd-file-elenco"></div>
      <div class="pd-aggiungi">
        <input type="file" id="pd-file-input" multiple hidden accept=".txt,.md,.markdown,.csv,.json,.log,.py,.js,.ts,.html,.css,.xml,.yaml,.yml,.toml,.ini,.cfg,.conf,.sql,.sh,.pdf,.docx,.xlsx">
        <button type="button" class="bottone secondario" id="pd-file-aggiungi">Aggiungi file</button>
        <span class="pd-aiuto">oppure trascinali qui · testo, codice, CSV, PDF, Word o Excel · al massimo ${MAX_FILE_PROGETTO} file</span>
      </div>
    </div>
    <div class="pd-nota" id="pd-nota" role="status"></div>
    <div class="pd-azioni">
      <button type="button" class="bottone secondario pd-elimina" id="pd-elimina" hidden>Elimina progetto</button>
      <span class="spazio"></span>
      <button type="button" class="bottone secondario" id="pd-chiudi">Chiudi</button>
      <button type="submit" class="bottone" id="pd-salva"></button>
    </div></form>`;
  const nome = dlg.querySelector("#pd-nome"), istr = dlg.querySelector("#pd-istruzioni"),
    cartella = dlg.querySelector("#pd-cartella"), notaPd = dlg.querySelector("#pd-nota");
  let inAttesa = [];
  const conta = () => { dlg.querySelector("#pd-conta").textContent = `${istr.value.length} / ${MAX_ISTRUZIONI}`; };
  const disegna = () => {
    dlg.querySelector("#pd-titolo").textContent = p ? "Progetto" : "Nuovo progetto";
    dlg.querySelector("#pd-salva").textContent = p ? "Salva" : "Crea progetto";
    dlg.querySelector("#pd-elimina").hidden = !p;
    dlg.querySelector("#pd-file-zona").hidden = false;
    const badgeCart = dlg.querySelector("#pd-cartella-stato");
    const avvisoCart = dlg.querySelector("#pd-cartella-avviso");
    const stCart = p && p.stato_cartella;
    if (stCart) {
      badgeCart.hidden = false;
      badgeCart.className = "pd-badge-cartella " + (stCart.ok ? "ok" : "avviso");
      badgeCart.textContent = stCart.ok ? `Cartella collegata · ${stCart.file} file` : "Cartella non trovata";
      avvisoCart.hidden = !stCart.avviso;
      avvisoCart.textContent = stCart.avviso || "";
    } else {
      badgeCart.hidden = true;
      badgeCart.textContent = "";
      avvisoCart.hidden = true;
      avvisoCart.textContent = "";
    }
    const elenco = dlg.querySelector("#pd-file-elenco"); elenco.innerHTML = "";
    const lista = p ? p.file : inAttesa;
    dlg.querySelector("#pd-file-conta").textContent = `${lista.length} / ${MAX_FILE_PROGETTO}`;
    if (!lista.length) {
      elenco.appendChild(nodo("div", "pd-aiuto", "Nessun file caricato. Puoi collegare una cartella qui sopra oppure aggiungere documenti qui."));
      return;
    }
    if (p) {
      for (const f of p.file) {
        const infoParti = [f.nome];
        if (f.pagine) infoParti.push(`${f.pagine} pag.`);
        if (f.caratteri) infoParti.push(`${f.caratteri.toLocaleString("it-IT")} car.`);
        elenco.appendChild(chipAllegato({
          nome: f.nome, byte: f.dimensione, troncato: f.troncato, avviso: f.avviso, info: infoParti.join(" · "),
        }, async () => {
          try { p = await api(`/api/progetti/${p.id}/file/${f.id}`, { method: "DELETE" }); disegna(); caricaElenco(); }
          catch (e) { notaPd.textContent = "File non rimosso: " + e.message; }
        }));
      }
    } else {
      inAttesa.forEach((f, idx) => {
        elenco.appendChild(chipAllegato({ nome: f.name, byte: f.size }, () => {
          inAttesa.splice(idx, 1); notaPd.textContent = ""; disegna();
        }));
      });
    }
  };
  const carica = async (files) => {
    if (!files || !files.length) return;
    if (!p) {
      const avvisi = [];
      for (const f of files) {
        const idxEsistente = inAttesa.findIndex((x) => x.name === f.name);
        if (idxEsistente >= 0) {
          inAttesa[idxEsistente] = f;
          continue;
        }
        if (inAttesa.length >= MAX_FILE_PROGETTO) {
          avvisi.push(`Al massimo ${MAX_FILE_PROGETTO} file per progetto.`);
          break;
        }
        inAttesa.push(f);
      }
      notaPd.textContent = avvisi.join(" ");
      disegna();
      return;
    }
    const avvisi = [];
    for (const f of files) {
      notaPd.textContent = `Leggo ${f.name}…`;
      try {
        const r = await caricaFileProgettoBinario(p.id, f);
        p = r.progetto;
        if (r.file && r.file.avviso) avvisi.push(r.file.avviso);
      } catch (e) { avvisi.push(`${f.name}: ${e.message}`); }
    }
    notaPd.textContent = avvisi.join(" ");
    disegna(); caricaElenco();
  };
  nome.value = p ? p.nome : ""; istr.value = p ? (p.istruzioni || "") : "";
  cartella.value = p ? (p.cartella_locale || "") : "";
  istr.oninput = conta; conta(); disegna();
  dlg.querySelector("#pd-file-aggiungi").onclick = () => dlg.querySelector("#pd-file-input").click();
  dlg.querySelector("#pd-file-input").onchange = (e) => { const scelti = [...e.target.files]; e.target.value = ""; carica(scelti); };
  const zona = dlg.querySelector("#pd-file-zona");
  zona.ondragover = (e) => { if (e.dataTransfer && [...e.dataTransfer.types].includes("Files")) { e.preventDefault(); zona.classList.add("trascina"); } };
  zona.ondragleave = (e) => { if (!zona.contains(e.relatedTarget)) zona.classList.remove("trascina"); };
  zona.ondrop = (e) => { e.preventDefault(); zona.classList.remove("trascina"); carica([...e.dataTransfer.files]); };
  dlg.querySelector("#pd-chiudi").onclick = () => dlg.close();
  dlg.querySelector("#pd-elimina").onclick = async () => {
    const ok = await chiedi({ titolo: `Eliminare il progetto «${p.nome}»?`,
      testo: "Le sue istruzioni e i file caricati si cancellano. Le sue chat restano: tornano fra le Chat libere. " +
             "Una cartella collegata non viene toccata." });
    if (!ok) return;
    try {
      await api(`/api/progetti/${p.id}`, { method: "DELETE" });
      if (stato.progettoAttivo === p.id) stato.progettoAttivo = null;
      if (stato.conv && stato.conv.progetto_id === p.id) stato.conv.progetto_id = null;
      dlg.close(); caricaElenco();
      notifica("Progetto eliminato: le sue chat sono fra le Chat libere.");
    } catch (e) { notaPd.textContent = "Progetto non eliminato: " + e.message; }
  };
  dlg.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    const corpo = {
      nome: nome.value.trim(),
      istruzioni: istr.value,
      cartella_locale: cartella.value.trim() || null,
    };
    if (!corpo.nome) { notaPd.textContent = "Dai un nome al progetto."; nome.focus(); return; }
    const salvaBtn = dlg.querySelector("#pd-salva");
    salvaBtn.disabled = true;
    try {
      if (p) {
        p = await api(`/api/progetti/${p.id}`, { method: "PATCH", body: JSON.stringify(corpo) });
        await caricaElenco();
        dlg.close();
      } else {
        p = await api("/api/progetti", { method: "POST", body: JSON.stringify(corpo) });
        const s = progettiAperti(); s.add(p.id); salvaAperti(s);
        const coda = [...inAttesa]; inAttesa = [];
        const errori = [], avvisi = [];
        for (const f of coda) {
          notaPd.textContent = `Carico ${f.name}…`;
          try {
            const r = await caricaFileProgettoBinario(p.id, f);
            p = r.progetto;
            if (r.file && r.file.avviso) avvisi.push(r.file.avviso);
          } catch (errFile) {
            errori.push(`${f.name}: ${errFile.message}`);
          }
        }
        await caricaElenco();
        disegna();
        if (errori.length) {
          notaPd.textContent = "Progetto creato, ma alcuni file non sono stati caricati: " + errori.join(" ");
        } else {
          if (avvisi.length) $("#nota").textContent = avvisi.join(" ");
          dlg.close();
        }
      }
    } catch (err) {
      notaPd.textContent = "Non salvato: " + err.message;
    } finally {
      salvaBtn.disabled = false;
    }
  };
  if (!dlg.open) dlg.showModal();
  nome.focus();
}

// ── Guida dello strumento («guida» del manifest): bottone «? Guida» e pannello sotto l'intestazione ──
function disegnaGuida() {
  const v = vestito(stato.modo) || CHAT, g = v.guida, btn = $("#guida-btn"), el = $("#guida");
  btn.hidden = !g;
  if (!g) stato.guidaAperta = false;
  btn.setAttribute("aria-expanded", stato.guidaAperta ? "true" : "false");
  btn.classList.toggle("on", !!stato.guidaAperta);
  el.hidden = !stato.guidaAperta;
  el.innerHTML = "";
  if (!stato.guidaAperta) return;
  const testa = nodo("div", "guida-testa");
  testa.append(nodo("h2", "", v.nome));
  const chiudi = nodo("button", "azione", "✕"); chiudi.type = "button"; chiudi.setAttribute("aria-label", "Chiudi la guida");
  chiudi.onclick = () => { stato.guidaAperta = false; disegnaGuida(); $("#guida-btn").focus(); };
  testa.append(chiudi);
  el.append(testa, nodo("p", "", g.cosa_fa));
  if (g.quando_usarlo) { const p = nodo("p", ""); p.append(nodo("b", "", "Quando usarlo: "), g.quando_usarlo); el.append(p); }
  const elenco = (titolo, voci, chiave, testo, classe) => {
    if (!voci || !voci.length) return;
    el.append(nodo("h3", "", titolo));
    const dl = nodo("dl", classe);
    for (const x of voci) { dl.append(nodo("dt", "", x[chiave]), nodo("dd", "", x[testo])); }
    el.append(dl);
  };
  elenco("Opzioni", g.opzioni, "nome", "spiegazione", "guida-opzioni");
  elenco("Comandi", g.comandi, "prefisso", "spiegazione", "guida-comandi");
  if (g.esempi && g.esempi.length) {
    el.append(nodo("h3", "", "Esempi"));
    const riga = nodo("div", "guida-esempi");
    for (const x of g.esempi) {
      const b = nodo("button", "esempio", x.etichetta); b.type = "button"; b.title = x.testo;
      b.onclick = () => { $("#testo").value = x.testo; autoAltezza(); aggiornaInvia(); $("#testo").focus(); };
      riga.append(b);
    }
    el.append(riga, nodo("div", "pd-aiuto", "Un clic su un esempio lo scrive nel messaggio: puoi modificarlo prima di inviarlo."));
  }
}
$("#guida-btn").onclick = () => {
  stato.guidaAperta = !stato.guidaAperta;
  if (stato.guidaAperta) $("#computer").style.display = "none";
  disegnaGuida();
};

function fermaTitoloInCorso() {
  if (!stato.titoloInCorso) return;
  const c = stato.titoloInCorso;
  stato.titoloInCorso = null;
  c.abort();
}
function fermaInCorso() { if (stato.inCorso) stato.inCorso.abort(); fermaTitoloInCorso(); }

async function apri(id) {
  fermaInCorso();
  impostaBarra(false);
  stato.conv = await api(`/api/conversazioni/${id}`);
  stato.progettoAttivo = stato.conv.progetto_id || null;
  if (stato.progettoAttivo) { const s = progettiAperti(); s.add(stato.progettoAttivo); salvaAperti(s); }
  impostaModo(stato.conv.modo || "chat");
  mostra(); caricaElenco();
  riprendiLavoro();
}

// L'id di un lavoro nei dettagli del messaggio. «rapporto» è la chiave dei rapporti
// salvati prima dei vestiti: senza, il loro pulsante di download sparirebbe.
function lavoroDi(m) { const d = m.dettagli; return d ? d.lavoro || d.rapporto || null : null; }

// Messaggi dell'utente oltre i 10 KB (un log, un output di nmap, un file incollato): si mostra
// l'inizio e un pulsante. Il testo intero nel DOM costava secondi di impaginazione a ogni ridisegno.
const MAX_BYTE_MESSAGGIO_APERTO = 10 * 1024, CARATTERI_ANTEPRIMA = 1500;
function testoUtente(b, testo) {
  const byte = new TextEncoder().encode(testo).length;
  if (byte <= MAX_BYTE_MESSAGGIO_APERTO) { b.textContent = testo; return; }
  const corpo = document.createElement("span"), pulsante = document.createElement("button");
  pulsante.className = "scarica espandi"; pulsante.type = "button";
  const kb = Math.round(byte / 1024);
  const chiudi = () => {
    corpo.textContent = testo.slice(0, CARATTERI_ANTEPRIMA) + "…";
    pulsante.textContent = `Mostra tutto (${kb} KB)`; pulsante.setAttribute("aria-expanded", "false");
  };
  pulsante.onclick = () => {
    if (pulsante.getAttribute("aria-expanded") === "true") return chiudi();
    corpo.textContent = testo; pulsante.textContent = "Mostra meno"; pulsante.setAttribute("aria-expanded", "true");
  };
  chiudi();
  b.classList.add("lungo"); b.append(corpo, pulsante);
}

function chipAllegato(a, suRimuovi) {
  const chip = document.createElement("span"); chip.className = "allegato-chip";
  const dimTxt = a.byte != null ? (a.byte < 1024 ? `${a.byte} B` : (a.byte >= 1024 * 1024 ? `${(a.byte / (1024 * 1024)).toFixed(1).replace(".", ",")} MB` : `${Math.max(1, Math.round(a.byte / 1024))} KB`)) : "";
  chip.title = a.avviso || a.info || (dimTxt ? `${a.nome} · ${dimTxt}` : a.nome);
  if (a.url) {
    // Miniatura dall'URL «blob:» del file scelto: resta nella pagina, nessuna richiesta di rete.
    const img = document.createElement("img"); img.className = "miniatura"; img.src = a.url; img.alt = "";
    chip.appendChild(img);
  } else { const ic = document.createElement("span"); ic.textContent = a.mime ? "🖼" : "📄"; chip.appendChild(ic); }
  const nm = document.createElement("span"); nm.className = "nome"; nm.textContent = a.nome;
  chip.appendChild(nm);
  if (dimTxt) { const dm = document.createElement("span"); dm.className = "dim"; dm.textContent = "· " + dimTxt; chip.appendChild(dm); }
  if (a.troncato) { const tg = document.createElement("span"); tg.className = "tag"; tg.textContent = "⚠ tagliato"; chip.appendChild(tg); }
  if (suRimuovi) {
    const x = document.createElement("button"); x.type = "button"; x.className = "togli";
    x.textContent = "×"; x.title = `Rimuovi ${a.nome}`; x.onclick = suRimuovi;
    chip.appendChild(x);
  }
  return chip;
}
function disegnaAllegati() {
  const el = $("#allegati-pronti"); el.innerHTML = "";
  stato.allegati.forEach((a, idx) => {
    el.appendChild(chipAllegato(a, () => { stato.allegati.splice(idx, 1); disegnaAllegati(); aggiornaInvia(); }));
  });
  stato.immagini.forEach((a, idx) => {
    el.appendChild(chipAllegato(a, () => { togliImmagini(stato.immagini.splice(idx, 1)); disegnaAllegati(); aggiornaInvia(); }));
  });
}
// ── Immagini (solo Chat, per i modelli che vedono): controllate qui e di nuovo dal server ──
const MAX_IMMAGINI = 4, MAX_BYTE_IMMAGINE = 8 * 1024 * 1024;
const ESTENSIONI_IMMAGINE = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp" };
function eImmagine(f) {
  const est = ((f.name || "").match(/\.([A-Za-z0-9]+)$/) || [])[1];
  return /^image\/(png|jpeg|webp)$/.test(f.type || "") || !!(est && ESTENSIONI_IMMAGINE[est.toLowerCase()]);
}
// Il tipo vero dai primi byte (come allegati.tipo_da_magic): PNG, JPEG, WEBP; null altrimenti.
function tipoDaMagic(b) {
  const ugualeA = (off, xs) => xs.every((x, i) => b[off + i] === x);
  if (ugualeA(0, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return "image/png";
  if (ugualeA(0, [0xff, 0xd8, 0xff])) return "image/jpeg";
  if (b.length >= 12 && ugualeA(0, [0x52, 0x49, 0x46, 0x46]) && ugualeA(8, [0x57, 0x45, 0x42, 0x50])) return "image/webp";
  return null;
}
function togliImmagini(lista) { for (const i of lista || []) if (i.url) URL.revokeObjectURL(i.url); }
async function leggiImmagine(f, avvisi) {
  if (stato.immagini.length >= MAX_IMMAGINI) { avvisi.push(`Puoi allegare al massimo ${MAX_IMMAGINI} immagini per messaggio.`); return; }
  if (f.size > MAX_BYTE_IMMAGINE) { avvisi.push(`Immagine non allegata (${f.name}): supera 8 MB.`); return; }
  const mime = tipoDaMagic(new Uint8Array(await f.slice(0, 16).arrayBuffer()));
  if (!mime) { avvisi.push(`Immagine non allegata (${f.name}): non è un'immagine PNG, JPEG o WEBP valida.`); return; }
  // Gli screenshot incollati arrivano spesso senza nome o con un nome generico: l'estensione segue il contenuto.
  const est = mime === "image/jpeg" ? "jpg" : mime.slice(6);
  let nome = (f.name || "").trim() || `immagine.${est}`;
  const suaEst = ((nome.match(/\.([A-Za-z0-9]+)$/) || [])[1] || "").toLowerCase();
  if (ESTENSIONI_IMMAGINE[suaEst] !== mime) nome = nome.replace(/\.[A-Za-z0-9]+$/, "") + "." + est;
  stato.immagini.push({ nome, mime, byte: f.size, b64: await fileABase64(f), url: URL.createObjectURL(f) });
}
async function fileABase64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = "";
  for (let i = 0; i < bytes.length; i += 8192) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
  }
  return btoa(bin);
}
async function leggiFileAllegati(files) {
  const v = vestito(stato.modo) || CHAT;
  if (v.tipo_input === "lavoro" || convSpenta() || stato.inCorso || !files || !files.length) return;
  stato.caricaAllegati = true; aggiornaInvia();
  const avvisi = [];
  try {
    for (const f of files) {
      if (eImmagine(f)) {
        if (v.id !== "chat") { avvisi.push(`Immagine non allegata (${f.name}): le immagini si possono allegare solo in Chat.`); continue; }
        await leggiImmagine(f, avvisi);
        continue;
      }
      if (stato.allegati.length >= 3) {
        avvisi.push("Puoi allegare al massimo 3 file per messaggio.");
        break;
      }
      try {
        const d = await api("/api/allegati/leggi", {
          method: "POST",
          body: JSON.stringify({ nome: f.name, contenuto_b64: await fileABase64(f) }),
        });
        stato.allegati.push({ ...d, byte: f.size });
        if (d.avviso && !avvisi.includes(d.avviso)) avvisi.push(d.avviso);
        for (const av of d.avvisi_copertura || []) {
          if (av && !avvisi.includes(av)) avvisi.push(av);
        }
      } catch (e) {
        avvisi.push(`File non allegato (${f.name}): ${e.message}`);
      }
    }
  } finally {
    stato.caricaAllegati = false; disegnaAllegati(); aggiornaInvia();
    if (avvisi.length) $("#nota").textContent = avvisi.join(" ");
  }
}

function bolla(m) {
  const d = document.createElement("div");
  d.className = "msg " + (m.ruolo === "utente" ? "utente" : "assistente");
  const b = document.createElement("div"); b.className = "bolla";
  if (m.ruolo === "utente") {
    if ((m.allegati || []).length || (m.immagini || []).length) {
      const box = document.createElement("div"); box.className = "allegati-msg";
      for (const a of m.allegati || []) box.appendChild(chipAllegato(a, null));
      // Delle immagini inviate restano nome e dimensione: il contenuto non si salva.
      for (const a of m.immagini || []) box.appendChild(chipAllegato({ nome: a.nome, mime: a.mime || "image/*", byte: a.byte }, null));
      b.appendChild(box);
      const tUtente = typeof m.testo_utente === "string" ? m.testo_utente : (m.testo || "");
      if (tUtente) {
        const span = document.createElement("div"); span.className = "testo-utente";
        testoUtente(span, tUtente); b.appendChild(span);
      }
    } else {
      testoUtente(b, m.testo || "");
    }
  } else b.innerHTML = markdown(m.testo);
  if (m.ruolo !== "utente" && m.pensiero) d.appendChild(bloccoPensiero(m.pensiero, false, !!m.pensieroAperto));
  d.appendChild(b);
  if (m.ruolo !== "utente") {
    const modo = stato.alias[m.modo] || m.modo;
    const meta = document.createElement("div"); meta.className = "meta";
    // dettagli.etichetta: come il vestito ha lavorato (es. «Rapida», «Approfondita · 3 candidati»).
    const come = m.dettagli && typeof m.dettagli.etichetta === "string" ? m.dettagli.etichetta : "";
    meta.textContent = [etichettaModello(m.modello, modelliInstallati()), modo && modo !== "chat" ? ((vestito(modo) || {}).nome || modo) : "", come, m.secondi ? `${String(m.secondi).replace(".", ",")} s` : ""].filter(Boolean).join(" · ");
    if (m.modello && TAG_HF.test(m.modello)) meta.title = m.modello;
    d.appendChild(meta);
    for (const a of m.avvisi || []) { const w = document.createElement("div"); w.className = "avviso"; w.textContent = "⚠ " + a; d.appendChild(w); }
    if (m.errore) { const e = document.createElement("div"); e.className = "errore"; e.textContent = "Errore: " + m.errore; d.appendChild(e); }
    // File prodotti dal vestito (verice/artefatti.py): una card ciascuno (estensione, nome, dimensione).
    if ((m.artefatti || []).length) {
      const cid = m.cid || (stato.conv && stato.conv.id);
      const box = document.createElement("div"); box.className = "artefatti";
      for (const a of m.artefatti) {
        const s = cartaFile(a.nome, dimensioneLeggibile(a.dimensione));
        s.dataset.artefattoId = a.id; s.dataset.artefattoNome = a.nome;
        s.onclick = () => scaricaConStato(s, () => scaricaFile(`/api/artefatti/${encodeURIComponent(cid)}/${encodeURIComponent(a.id)}`, a.nome), "⬇ " + a.nome);
        box.appendChild(s);
      }
      const grafoArt = m.artefatti.find((a) => a.nome === "grafo_sicurezza.json");
      let contenitoreGrafo = null;
      if (grafoArt && cid && window.VericeGrafoSicurezza) {
        const apri = document.createElement("button");
        apri.type = "button";
        apri.className = "bottone secondario gs-apri";
        apri.textContent = "Esplora grafo sicurezza";
        apri.setAttribute("aria-expanded", "false");
        contenitoreGrafo = document.createElement("div");
        contenitoreGrafo.className = "gs-contenitore";
        contenitoreGrafo.hidden = true;
        let caricato = false;
        apri.onclick = async () => {
          if (caricato) {
            contenitoreGrafo.hidden = !contenitoreGrafo.hidden;
            const aperto = !contenitoreGrafo.hidden;
            apri.setAttribute("aria-expanded", String(aperto));
            apri.textContent = aperto ? "Nascondi grafo sicurezza" : "Esplora grafo sicurezza";
            return;
          }
          apri.disabled = true;
          apri.textContent = "Carico grafo…";
          try {
            const resp = await fetch(`/api/artefatti/${encodeURIComponent(cid)}/${encodeURIComponent(grafoArt.id)}`,
              { headers: { "X-Verice": "1" } });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const dati = await resp.json();
            window.VericeGrafoSicurezza.render(contenitoreGrafo, dati);
            caricato = true;
            contenitoreGrafo.hidden = false;
            apri.setAttribute("aria-expanded", "true");
            apri.textContent = "Nascondi grafo sicurezza";
          } catch (e) {
            contenitoreGrafo.textContent = "Impossibile caricare il grafo di sicurezza.";
            contenitoreGrafo.hidden = false;
            apri.textContent = "Esplora grafo sicurezza";
          } finally {
            apri.disabled = false;
          }
        };
        box.appendChild(apri);
      }
      d.appendChild(box);
      if (contenitoreGrafo) d.appendChild(contenitoreGrafo);
    }
    const lid = lavoroDi(m);
    if (lid && m.dettagli.stato === "completato" && modo) {
      const s = document.createElement("button"); s.type = "button"; s.className = "scarica";
      const etichetta = "⬇ Scarica il risultato";
      s.textContent = etichetta;
      s.onclick = () => scaricaConStato(s, () => scaricaLavoro(modo, lid), etichetta);
      d.appendChild(s);
    }
    const azioni = azioniRisposta(m);
    if (azioni) d.appendChild(azioni);
  }
  return d;
}

// ── Azioni a un clic sotto una risposta ──
// Nascono dai campi che il vestito mette nei «dettagli» dell'evento di fine: la pagina non conosce
// nessun vestito, mostra quello che la risposta porta con sé. Solo sull'ULTIMA risposta della
// conversazione: su una risposta già superata (rivista, o rifatta in Approfondita) il pulsante
// proporrebbe di nuovo qualcosa che l'utente ha già fatto.
function ultimaRisposta(m) {
  const msg = (stato.conv && stato.conv.messaggi) || [];
  return msg.length > 0 && msg[msg.length - 1] === m;
}

function azioniRisposta(m) {
  const det = m.dettagli || {};
  if (!ultimaRisposta(m)) return null;
  const box = nodo("div", "azioni-risposta"), manca = spento(m.modo);
  // AI Pentester: rivedere SOLO le prove rimaste «da rivedere», senza rifare nessun attacco.
  const amb = det.rivedi_ambigui;
  if (amb && amb.ambigui > 0) {
    const cid = m.cid || (stato.conv && stato.conv.id);
    const art = (m.artefatti || []).find((a) => a.nome === amb.artefatto);
    if (cid && art) {
      const b = nodo("button", "bottone secondario rivedi-ambigui", `Rivedi solo gli ambigui (${amb.ambigui})`);
      b.type = "button";
      b.title = "Fa rileggere a un giudice solo le prove rimaste «da rivedere», usando le risposte già " +
        "salvate: nessuna prova viene rifatta sul modello.";
      b.dataset.ambigui = String(amb.ambigui);
      b.onclick = () => rivediAmbigui(b, cid, art.id);
      box.appendChild(b);
    }
  }
  // Programmatore · Rapida finita in un vicolo cieco: rifare con più soluzioni a confronto.
  const ril = det.rilancio_consigliato;
  if (ril && ril.modalita && ril.richiesta) {
    const b = nodo("button", "bottone secondario riprova-approfondita", "Riprova in Approfondita");
    b.type = "button";
    b.title = [ril.motivo, ril.consiglio].filter(Boolean).join(" ");
    b.onclick = () => riprovaRichiesta(b, m, { modalita: ril.modalita });
    box.appendChild(b);
    if (ril.modello_consigliato) {
      const a = nodo("button", "bottone secondario riprova-automatico", "Riprova con Automatico");
      a.type = "button";
      a.title = `Rifà la stessa richiesta lasciando scegliere il modello a Verice (${ril.modello_consigliato}).`;
      a.onclick = () => riprovaRichiesta(a, m, { automatico: true });
      box.appendChild(a);
    }
  }
  if (!box.children.length) return null;
  if (manca) {                       // lo strumento di QUESTO messaggio è spento: rifarlo in Chat sarebbe un'altra cosa
    for (const b of box.children) b.disabled = true;
    box.append(nodo("div", "serve-pacchetto", `Per rifarlo serve «${manca.nome}»: accendi il pacchetto ${PACCHETTI[manca.pacchetto] || manca.pacchetto} da «Pacchetti».`));
  }
  return box;
}

// Rimanda la stessa richiesta cambiando una cosa sola: la modalità del vestito, oppure la scelta del
// modello («Automatico»). Niente scorciatoie: si usa la stessa invia() di sempre.
async function riprovaRichiesta(btn, m, { modalita, automatico } = {}) {
  if (stato.inCorso || stato.creando || stato.revisione || spento(m.modo) || convSpenta()) return;
  const ril = (m.dettagli || {}).rilancio_consigliato || {};
  const modo = stato.alias[m.modo] || m.modo;
  const v = vestito(modo);
  if (!v || !ril.richiesta) return;
  // L'azione è stata presa: la riga sparisce subito, così la vecchia risposta non la ripropone
  // (la bolla di prima non viene ridisegnata quando se ne aggiunge una nuova).
  const riga = btn && btn.closest(".azioni-risposta");
  if (riga) riga.remove();
  if (stato.modo !== modo) impostaModo(modo);
  if (modalita) {
    const opzione = (v.opzioni_messaggio || []).find((o) => (o.valori || []).some((x) => x.id === modalita));
    if (opzione) { localStorage.setItem(chiaveScelta(v, opzione), modalita); disegnaScelte(); }
  }
  if (automatico && stato.avanzata) {
    $("#modello").value = AUTO;
    localStorage.setItem("verice.modello", AUTO);
  }
  $("#testo").value = ril.richiesta;
  autoAltezza(); aggiornaInvia();
  await invia();
}

// Revisione dei soli «da rivedere» (AI Pentester): stream SSE con l'avanzamento su una riga sola,
// il pulsante disabilitato mentre gira e «Ferma» per chiuderla. Al termine la conversazione si
// rilegge dal server, così bolla e file sono quelli aggiornati (e il pulsante sparisce se non
// restano prove incerte).
async function rivediAmbigui(btn, cid, aid) {
  if (stato.inCorso || stato.revisione) return;
  const controller = new AbortController();
  stato.revisione = controller;
  btn.disabled = true;
  const riga = nodo("div", "avanzamento");
  riga.setAttribute("role", "status"); riga.setAttribute("aria-live", "polite");
  riga.innerHTML = `<div class="riga"><span class="giro"></span><span class="t">Preparo la revisione…</span><span class="tempo"></span></div><div class="barra" hidden><div></div></div>`;
  const ferma = nodo("button", "bottone secondario", "Ferma");
  ferma.type = "button"; ferma.onclick = () => controller.abort();
  riga.appendChild(ferma);
  btn.after(riga);
  let errore = null;
  try {
    const r = await fetch("/api/ai_pentester/rivedi_ambigui", { method: "POST", signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-Verice": "1" },
      body: JSON.stringify({ conversazione: cid, artefatto: aid, ...sceltaModello(), keep_alive: keepAlive() }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    const lettore = r.body.getReader(), dec = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await lettore.read();
      buffer += done ? dec.decode() : dec.decode(value, { stream: true });
      const parti = buffer.split(/\r?\n\r?\n/);
      buffer = done ? "" : parti.pop();
      for (const p of parti) {
        if (!p.trim().startsWith("data:")) continue;
        const ev = JSON.parse(p.trim().slice(5));
        if (ev.tipo === "stato") {
          riga.querySelector(".t").textContent = ev.testo;
          const barra = riga.querySelector(".barra");
          if (Number.isInteger(ev.passo) && Number.isInteger(ev.passi) && ev.passi > 0) {
            barra.hidden = false;
            barra.firstChild.style.width = Math.min(100, Math.round((100 * ev.passo) / ev.passi)) + "%";
            riga.querySelector(".tempo").textContent = `${Math.min(ev.passo, ev.passi)} di ${ev.passi}`;
          }
        } else if (ev.tipo === "errore") errore = ev.testo;
      }
      if (done) break;
    }
  } catch (e) {
    errore = e.name === "AbortError" ? null : e.message;
  } finally {
    stato.revisione = null;
    riga.remove();
    btn.disabled = false;
    if (errore) $("#nota").textContent = "Revisione non riuscita: " + errore;
    try {
      if (stato.conv && stato.conv.id === cid) { stato.conv = await api(`/api/conversazioni/${cid}`); mostra(); }
    } catch (e) { $("#nota").textContent = "Conversazione non ricaricata: " + e.message; }
    caricaElenco();
  }
}

function dimensioneLeggibile(b) {
  if (typeof b !== "number" || !isFinite(b) || b < 0) return "";
  return b < 1024 ? `${b} byte` : b < 1024 * 1024 ? `${Math.round(b / 1024)} KB` : `${(b / 1048576).toFixed(1).replace(".", ",")} MB`;
}
// Card di un file da scaricare: un <button class="scarica file"> con estensione, nome e riga di stato
// (dimensione, poi «Scarico…» e «✓ Scaricato» da scaricaConStato).
function cartaFile(nome, dettaglio) {
  const b = nodo("button", "scarica file"); b.type = "button";
  const est = (String(nome).match(/\.([A-Za-z0-9]{1,5})$/) || [, "file"])[1];
  const dati = nodo("span", "dati");
  const riga = nodo("span", "stato", dettaglio || "Scarica");
  b.dataset.statoBase = riga.textContent;
  dati.append(nodo("span", "nome", nome), riga);
  b.append(nodo("span", "ext", est), dati, nodo("span", "freccia", "⬇"));
  b.title = `Scarica ${nome}` + (dettaglio ? ` (${dettaglio})` : "");
  b.setAttribute("aria-label", b.title);
  return b;
}

// Il ragionamento del modello: chiuso di default, sempre passato da esc() (testo del modello, mai HTML).
function bloccoPensiero(testo, inCorso, aperto) {
  const det = document.createElement("details"); det.className = "pensiero"; det.open = !!aperto;
  const sm = document.createElement("summary"); sm.textContent = inCorso ? "Ragionamento in corso…" : "Ragionamento";
  const corpo = document.createElement("div"); corpo.className = "testo-pensiero"; corpo.innerHTML = esc(testo || "");
  det.append(sm, corpo);
  return det;
}
const chiaveRagionamento = "verice.ragionamento";
function ragionamentoAttivo() { return localStorage.getItem(chiaveRagionamento) === "1"; }

function fileDelProgetto(p) {
  const daCartella = (p.stato_cartella && p.stato_cartella.ok) ? (p.stato_cartella.file || 0) : 0;
  return (p.file || []).length + daCartella;
}
function aggiornaBannerProgetto() {
  const box = $("#messaggi .in-progetto");
  if (!box) return;
  box.innerHTML = "";
  const pa = stato.progettoAttivo && progetto(stato.progettoAttivo);
  if (!pa) return;
  const v = vestito(stato.modo) || CHAT, n = fileDelProgetto(pa);
  const testa = nodo("div", "testa-progetto");
  const nome = nodo("span", "nome-progetto", "📁 " + pa.nome); nome.title = pa.nome;
  testa.append(nome, nodo("span", "file-progetto", n === 1 ? "1 file" : `${n} file`));
  box.append(testa, nodo("div", "", v.contesto_progetto === false
    ? `Nuova chat nel progetto: in ${v.nome} le istruzioni e i file del progetto non vengono applicati.`
    : "Nuova chat nel progetto: valgono le sue istruzioni e i suoi file."));
}

// Schermata vuota: il vestito attivo si presenta (nome, cosa fa) e offre 2-4 avvii rapidi presi da
// guida.esempi del manifest. Un clic su una carta scrive l'esempio nella casella, senza inviarlo.
function disegnaBenvenuto(el) {
  const v = vestito(stato.modo) || CHAT, g = v.guida || {};
  const box = nodo("div", "benvenuto");
  const icona = nodo("img", "icona-vestito"); icona.src = "/static/icona.svg"; icona.alt = "";
  box.append(icona);
  if (v.id !== "chat" && v.categoria && v.categoria !== v.nome) box.append(nodo("div", "categoria", v.categoria));
  box.append(nodo("h1", "", v.id === "chat" ? "Di che cosa parliamo?" : v.nome),
    nodo("p", "descrizione", g.cosa_fa || v.descrizione || "Il tuo assistente, sul tuo computer: nessun dato lascia questa macchina."),
    nodo("div", "in-progetto"));
  const esempi = (g.esempi || []).filter((x) => x && x.etichetta && x.testo).slice(0, 4);
  if (esempi.length) {
    const griglia = nodo("div", "avvio-rapido");
    griglia.setAttribute("aria-label", "Esempi per cominciare");
    griglia.dataset.n = esempi.length;
    for (const x of esempi) {
      const c = nodo("button", "carta"); c.type = "button";
      c.append(nodo("span", "etichetta", x.etichetta), nodo("span", "anteprima", x.testo));
      c.title = "Scrive l'esempio nel messaggio: puoi modificarlo prima di inviarlo";
      c.onclick = () => { const t = $("#testo"); t.value = x.testo; impostaCampi(x.campi); autoAltezza(); aggiornaInvia(); t.focus(); t.setSelectionRange(t.value.length, t.value.length); };
      griglia.append(c);
    }
    box.append(griglia);
  }
  const consigli = nodo("div", "scorciatoie");
  if (v.tipo_input !== "lavoro") consigli.append(nodo("span", "", v.id === "chat" ? "Trascina nella casella file o immagini" : "Trascina nella casella i file da allegare"));
  if (v.guida) { const s = nodo("span", ""); s.append(nodo("kbd", "", "? Guida"), " spiega opzioni e comandi"); consigli.append(s); }
  const tasti = nodo("span", ""); tasti.append(nodo("kbd", "", "Invio"), " per inviare, ", nodo("kbd", "", "Maiusc"), " + ", nodo("kbd", "", "Invio"), " per andare a capo");
  consigli.append(tasti);
  box.append(consigli);
  el.appendChild(box);
  aggiornaBannerProgetto();
}

function mostra() {
  const el = $("#messaggi");
  if (spento(stato.modo) && !convSpenta()) impostaModo("chat");      // lasciata una conversazione in sola lettura
  // Dalla schermata vuota alla conversazione: i messaggi entrano con una transizione breve.
  const dalBenvenuto = !!el.querySelector(".benvenuto");
  el.innerHTML = "";
  if ((!stato.conv || !stato.conv.messaggi.length) && avvioBloccante()) { el.appendChild(schedaAvvio()); return; }
  if (!stato.conv || !stato.conv.messaggi.length) { disegnaBenvenuto(el); return; }
  for (const m of stato.conv.messaggi) el.appendChild(bolla(m));
  if (dalBenvenuto) {
    el.classList.add("dal-benvenuto");
    clearTimeout(mostra._timer); mostra._timer = setTimeout(() => el.classList.remove("dal-benvenuto"), 400);
  }
  el.scrollTop = el.scrollHeight;
}

// ── Avvio senza preparazione: nessun motore, nessun modello, download guidato con Ollama ──
// Il download parte SOLO dal clic sul pulsante: niente qui lo avvia da solo.
function avvioBloccante() { return !!stato.avvio && ["nessun_motore", "nessun_modello"].includes(stato.avvio.caso); }
function gb(b) {
  if (b == null) return "?";
  return b >= 1e9 ? (b / 1e9).toFixed(1).replace(".", ",") + " GB" : Math.round(b / 1e6) + " MB";
}
function nodo(tag, classe, testo) {
  const n = document.createElement(tag);
  if (classe) n.className = classe;
  if (testo != null) n.textContent = testo;
  return n;
}
function bottone(testo, azione, secondario) {
  const b = nodo("button", "bottone" + (secondario ? " secondario" : ""), testo); b.onclick = azione; return b;
}
function riprova() { caricaStato().then(() => caricaVestiti()).catch((e) => { $("#nota").textContent = "Errore: " + e.message; }); }

// Avanzamento di un download: gli eventi arrivano anche a decine al secondo. La struttura (barra, stato,
// numeri) la disegna una volta sola disegnaAvvio; qui si cambiano sul posto solo testi e larghezza della
// barra, al più ogni PASSO_AVANZAMENTO_MS. Ridisegnare tutto a ogni evento faceva ripartire l'animazione
// d'ingresso della schermata vuota (lo «sfarfallio»). Gli eventi finali non aspettano: vedi scaricaModello.
const PASSO_AVANZAMENTO_MS = 100;
function programmaAvanzamento() {
  if (programmaAvanzamento.timer) return;
  programmaAvanzamento.timer = setTimeout(() => { programmaAvanzamento.timer = null; aggiornaAvanzamento(); }, PASSO_AVANZAMENTO_MS);
}
function fermaAvanzamento() { clearTimeout(programmaAvanzamento.timer); programmaAvanzamento.timer = null; }
const testoStatoDownload = (d) => d.testo || "Avvio il download…";
const testoQuantoDownload = (d) => d.totale ? `— ${gb(d.scaricati)} di ${gb(d.totale)} (${Math.floor(d.percentuale || 0)}%)` : "";
const testoPercentuale = (d) => d.totale ? `${Math.floor(d.percentuale || 0)}%` : "…";
function aggiornaAvanzamento() {
  const d = stato.download;
  if (!d || !d.corre) return;
  for (const box of document.querySelectorAll("[data-download]")) {
    if (box.dataset.download !== d.modello) continue;
    const riempi = box.querySelector(".barra > div");
    if (riempi) riempi.style.width = (d.percentuale || 0) + "%";
    const s = box.querySelector(".dl-stato");
    if (s && s.textContent !== testoStatoDownload(d)) { s.textContent = testoStatoDownload(d); s.title = s.textContent; }
    const q = box.querySelector(".dl-quanto");
    if (q) q.textContent = testoQuantoDownload(d);
    const p = box.querySelector(".dl-perc");
    if (p) p.textContent = testoPercentuale(d);
  }
}
// Barra e righe di testo di un download in corso, aggiornate poi da aggiornaAvanzamento.
function barraDownload(d) {
  const barra = nodo("div", "barra"), riempi = nodo("div");
  riempi.style.width = (d.percentuale || 0) + "%"; barra.appendChild(riempi);
  return barra;
}
function statoDownload(d) { const s = nodo("span", "dl-stato", testoStatoDownload(d)); s.title = s.textContent; return s; }

// Barra, testo e pulsanti del download: uguali nella scheda e nell'avviso.
function pannelloDownload(sugg, etichetta) {
  const box = nodo("div", "download"), d = stato.download, azioni = nodo("div", "azioni");
  if (d && d.corre) {
    box.dataset.download = d.modello;
    box.appendChild(barraDownload(d));
    const testo = nodo("div", "testo");
    testo.append(statoDownload(d), nodo("span", "dl-quanto", testoQuantoDownload(d)));
    box.appendChild(testo);
    azioni.appendChild(bottone("Annulla", annullaDownload, true));
  } else if (stato.avvio && stato.avvio.download_in_corso) {
    box.appendChild(nodo("div", "testo", "C'è già un download in corso (aperto da un'altra finestra o prima di ricaricare la pagina)."));
    azioni.append(bottone("Annulla quel download", annullaDownload, true), bottone("Riprova", riprova, true));
  } else {
    if (d && d.errore) box.appendChild(nodo("div", "errore", d.errore));
    if (d && d.annullato) box.appendChild(nodo("div", "testo", "Download annullato. Puoi riprovare quando vuoi."));
    // «Riprova» ripete quello che non è riuscito, che può essere un'alternativa e non la proposta.
    const ripeti = d && (d.errore || d.annullato);
    azioni.appendChild(bottone(ripeti ? "Riprova il download" : etichetta, () => scaricaModello(ripeti ? d.modello : sugg.modello)));
  }
  box.appendChild(azioni);
  return box;
}

// Le altre opzioni di primo avvio (al più due): parole semplici, nessun punteggio.
function alternativeAvvio(s) {
  const altre = (s.consigliati || []).filter((x) => !x.consigliato);
  if (!altre.length || (stato.download && stato.download.corre)) return null;
  const box = nodo("div", "alternative");
  box.appendChild(nodo("div", "piccolo", "Oppure scegli tu:"));
  for (const x of altre) {
    const riga = nodo("div", "alternativa"), testo = nodo("div", "alternativa-testo");
    testo.append(nodo("b", "", x.etichetta), nodo("span", "", `${x.nome}, circa ${gb(x.byte)}`));
    riga.append(testo, bottone("Scarica", () => scaricaModello(x.modello), true));
    box.appendChild(riga);
  }
  return box;
}

function schedaAvvio() {
  const a = stato.avvio, s = a.suggerito, c = nodo("div", "scheda");
  if (a.caso === "nessun_motore") {
    c.appendChild(nodo("h1", "", "Serve un programma per far funzionare i modelli"));
    c.appendChild(nodo("p", "", "Verice usa un programma gratuito che fa funzionare l'intelligenza artificiale direttamente sul tuo computer. Non sembra acceso."));
    // Niente link: la pagina non contiene indirizzi esterni (test della pagina).
    const p = nodo("p", "", "Il più semplice è Ollama: scaricalo dal sito ");
    p.append(nodo("b", "", "ollama.com"), ", installalo e aprilo. Se usi già LM Studio o llama.cpp, basta avviarlo.");
    c.appendChild(p);
    c.appendChild(nodo("p", "piccolo", "Quando è acceso, premi «Riprova»."));
    const az = nodo("div", "azioni"); az.appendChild(bottone("Riprova", riprova)); c.appendChild(az);
    return c;
  }
  // nessun_modello
  c.appendChild(nodo("h1", "", "Ultimo passo: scarica un modello"));
  if (!a.scaricabile) {
    c.appendChild(nodo("p", "", `Il programma dei modelli è acceso, ma non ha ancora un modello. Aprilo e scaricane uno dal suo catalogo: per questo computer ti consigliamo ${s.nome}.`));
    c.appendChild(nodo("p", "piccolo", "Poi premi «Riprova»."));
    const az = nodo("div", "azioni"); az.appendChild(bottone("Riprova", riprova)); c.appendChild(az);
    return c;
  }
  c.appendChild(nodo("p", "", `Ollama è acceso, ma non ha ancora un modello. Per questo computer ti consigliamo ${s.nome}: circa ${gb(s.byte)}.`));
  c.appendChild(nodo("p", "piccolo", s.motivo));
  c.appendChild(nodo("p", "piccolo", "Ollama lo scarica da internet una sola volta. Dopo, Verice funziona anche senza connessione e le tue conversazioni non lasciano mai il computer."));
  if (s.avviso) c.appendChild(nodo("div", "avviso", s.avviso));
  if (a.spazio_sufficiente === false) c.appendChild(nodo("div", "avviso", `Sul disco sembra non esserci abbastanza spazio libero: servono circa ${gb(s.byte)}.`));
  c.appendChild(pannelloDownload(s, "Scarica il modello consigliato"));
  const altre = alternativeAvvio(s);
  if (altre) c.appendChild(altre);
  return c;
}

// Caso 3: ci sono modelli, ma nessuno fra i consigliati. Avviso discreto, chiudibile, non bloccante.
function disegnaAvvisoModello() {
  const el = $("#avviso-modello"); el.innerHTML = "";
  const scaricando = !!(stato.download && stato.download.corre);
  const proprio = scaricando ? null : (schedaProva() || schedaMotoreVecchio());
  if (proprio) { el.style.display = "block"; el.appendChild(proprio); return; }
  const a = stato.avvio;
  // «Non ora» vale anche se la proposta cambia con la RAM libera: basta che il modello rifiutato sia
  // ancora fra le opzioni, altrimenti l'avviso tornerebbe a ogni oscillazione.
  const proposti = a && a.suggerito ? [a.suggerito.modello, ...(a.suggerito.consigliati || []).map((x) => x.modello)] : [];
  const vedi = a && a.caso === "nessun_consigliato" && a.scaricabile &&
    (!proposti.includes(localStorage.getItem("verice.nascondi_modello")) || (stato.download && stato.download.modello === a.suggerito.modello));
  el.style.display = vedi ? "block" : "none";
  if (!vedi) return;
  const s = a.suggerito, box = nodo("div", "avviso-modello");
  box.appendChild(nodo("div", "", `Per questo computer c'è un modello più adatto di quelli che hai: ${s.nome} (circa ${gb(s.byte)}). Puoi continuare a usare i tuoi intanto.`));
  box.appendChild(nodo("div", "piccolo", s.motivo + " Ollama lo scarica da internet una sola volta."));
  if (s.avviso) box.appendChild(nodo("div", "piccolo", s.avviso));
  const pd = pannelloDownload(s, "Scaricalo");
  if (!(stato.download && stato.download.corre)) {
    pd.querySelector(".azioni").appendChild(bottone("Non ora", () => { localStorage.setItem("verice.nascondi_modello", s.modello); disegnaAvvisoModello(); }, true));
  }
  box.appendChild(pd);
  el.appendChild(box);
}

function disegnaAvvio() {
  disegnaAvvisoModello();
  disegnaDownloadCatalogo();
  if ((!stato.conv || !stato.conv.messaggi.length) && !stato.lavoro) mostra();
}

// ── Prova di avvio: dopo un download il server fa partire davvero il modello e controlla che funzioni. ──
// L'utente legge «Funziona» o che cosa fare, mai i parametri; i numeri stanno nella Modalità avanzata.
// Se intanto scrive un messaggio, il server ferma la prova da sé: la precedenza è la sua.
function schedaProva() {
  const p = stato.prova;
  if (!p || (!p.corre && !p.avviso)) return null;
  const box = nodo("div", "avviso-modello"), azioni = nodo("div", "azioni"), alt = p.alternativa || {};
  box.appendChild(nodo("div", "", p.corre ? p.testo : `${p.modello}: ${p.testo}`));
  if (p.corre) azioni.appendChild(bottone("Salta", annullaProva, true));
  else {
    if (alt.installato) box.appendChild(nodo("div", "piccolo", `Con la scelta automatica Verice usa ${alt.installato}.`));
    if (alt.da_scaricare) {
      const d = alt.da_scaricare;
      box.appendChild(nodo("div", "piccolo", `Per questo computer c'è un modello più leggero: ${d.nome} (circa ${gb(d.byte)}).`));
      azioni.appendChild(bottone("Scaricalo", () => { stato.prova = null; scaricaModello(d.tag); }));
    }
    azioni.appendChild(bottone("Chiudi", () => { stato.prova = null; disegnaAvvisoModello(); }, true));
  }
  box.appendChild(azioni);
  return box;
}

// Versione del motore con un difetto noto che fa fallire le analisi: si dice prima che succeda.
function schedaMotoreVecchio() {
  const a = stato.avvisiMotore.find((x) => x.effetto === "json" && localStorage.getItem("verice.nascondi_motore") !== x.id);
  if (!a) return null;
  const box = nodo("div", "avviso-modello"), azioni = nodo("div", "azioni");
  box.appendChild(nodo("div", "", a.testo));
  azioni.appendChild(bottone("Non ora", () => { localStorage.setItem("verice.nascondi_motore", a.id); disegnaAvvisoModello(); }, true));
  box.appendChild(azioni);
  return box;
}

async function annullaProva() {
  try { await api("/api/modelli/prova/annulla", { method: "POST" }); } catch (e) { /* finisce da sé */ }
}

async function provaModello(modello, motoreUrl = null, dopoDownload = false) {
  if ((stato.prova && stato.prova.corre) || (stato.cal && stato.cal.corre)) return;
  stato.prova = { modello, corre: true, testo: `Controllo che ${modello} funzioni…` };
  disegnaAvvisoModello(); disegnaCalibrazione();
  let esito = null;
  try {
    const r = await fetch("/api/modelli/prova", { method: "POST", headers: { "Content-Type": "application/json", "X-Verice": "1" },
      body: JSON.stringify({ modello, motore_url: motoreUrl, dopo_download: dopoDownload }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    const lettore = r.body.getReader(), dec = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await lettore.read();
      buffer += done ? dec.decode() : dec.decode(value, { stream: true });
      const parti = buffer.split(/\r?\n\r?\n/);
      buffer = done ? "" : parti.pop();
      for (const p of parti) {
        if (!p.trim().startsWith("data:")) continue;
        const ev = JSON.parse(p.trim().slice(5));
        if (["progresso", "stato"].includes(ev.tipo)) { stato.prova.testo = ev.testo; disegnaAvvisoModello(); }
        else esito = ev;
      }
      if (done) break;
    }
    if (!esito) esito = { tipo: "errore", testo: "La prova si è interrotta prima della fine." };
  } catch (e) {
    esito = { tipo: "errore", testo: e.message };
  }
  const p = esito.prova, bene = !!p && p.testo === "Funziona.";
  stato.prova = esito.tipo === "annullato" || bene ? null
    : { modello, corre: false, avviso: true, testo: p ? p.testo : esito.testo, alternativa: esito.alternativa };
  // L'esito può cambiare il modello scelto in automatico: si rileggono i vestiti, che lo dichiarano.
  if (p) await caricaVestiti().catch(() => {});
  disegnaAvvisoModello();
  await aggiornaCalibrazione();
  if (bene) $("#nota").textContent = "Il modello funziona: puoi scrivere." + (esito.seguito
    ? " Quando il computer è libero, Verice lo prova ancora per qualche minuto." : "");
}

// Un download già partito (la pagina è stata ricaricata, o l'ha avviato un'altra finestra): la barra
// riprende da dove è arrivato. Il server continua a scaricare per qualche secondo senza pagine.
const MASSIMO_RIAGGANCI = 5;      // di fila senza un avanzamento: poi si mostra «C'è già un download in corso»
function riagganciaDownload() {
  const a = stato.avvio;
  if (!a || !a.download_in_corso || !a.download_modello || (stato.download && stato.download.corre)) return;
  if ((stato.riagganci || 0) >= MASSIMO_RIAGGANCI) return;
  stato.riagganci = (stato.riagganci || 0) + 1;
  const s = a.download_stato || {};
  scaricaModello(a.download_modello, { testo: s.fase, scaricati: s.scaricati, totale: s.totale, percentuale: s.percentuale });
}

// `ripresa`: l'avanzamento da cui ripartire se il download è già in corso (si segue, non si avvia).
async function scaricaModello(modello, ripresa = null) {
  if (stato.download && stato.download.corre) return;
  const controller = new AbortController();
  stato.download = { modello, corre: true, controller, testo: "Avvio il download…", ...(ripresa || {}) };
  disegnaAvvio();
  let esito = null;
  try {
    const r = ripresa ? await fetch("/api/modelli/scarica/segui", { signal: controller.signal, headers: { "X-Verice": "1" } })
      : await fetch("/api/modelli/scarica", { method: "POST", signal: controller.signal,
        headers: { "Content-Type": "application/json", "X-Verice": "1" }, body: JSON.stringify({ modello }) });
    if (ripresa && r.status === 409) {           // finito proprio adesso: lo dice /api/stato
      stato.download = null;
      await caricaStato().catch(() => {});
      return;
    }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    const lettore = r.body.getReader(), dec = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await lettore.read();
      buffer += done ? dec.decode() : dec.decode(value, { stream: true });
      const parti = buffer.split(/\r?\n\r?\n/);
      buffer = done ? "" : parti.pop();
      for (const p of parti) {
        if (!p.trim().startsWith("data:")) continue;
        const ev = JSON.parse(p.trim().slice(5));
        if (ev.tipo === "progresso") {
          Object.assign(stato.download, { testo: ev.stato, scaricati: ev.scaricati, totale: ev.totale,
            percentuale: ev.percentuale ?? stato.download.percentuale });
          stato.riagganci = 0;
          programmaAvanzamento();                // sul posto, al più ogni 100 ms
        } else if (["fine", "errore", "annullato"].includes(ev.tipo)) esito = ev;
      }
      if (done) break;
    }
    if (!esito) esito = { tipo: "errore", testo: "Il download si è interrotto prima della fine: riprova." };
  } catch (e) {
    esito = e.name === "AbortError" ? { tipo: "annullato" } : { tipo: "errore", testo: e.message };
  }
  fermaAvanzamento();                          // l'esito finale passa subito, senza attese
  stato.download = { modello, corre: false, errore: esito.tipo === "errore" ? esito.testo : null, annullato: esito.tipo === "annullato" };
  if (esito.tipo === "fine") {
    stato.download = null;
    // caricaStato ridisegna anche le righe dei risultati Hugging Face in pagina: il modello appena
    // scaricato vi compare «Installato» senza rifare la ricerca.
    await caricaStato().catch(() => {});
    await caricaVestiti().catch(() => {});
    if ($("#computer").style.display === "block") caricaComputer();
    $("#nota").textContent = "Modello pronto: ora puoi scrivere.";      // dopo impostaModo, che riscrive la nota
    provaModello(modello, null, true);           // non si aspetta: intanto si può già scrivere
  } else {
    await caricaStato().catch(() => disegnaAvvio());
  }
}

async function annullaDownload() {
  try { await api("/api/modelli/scarica/annulla", { method: "POST" }); } catch (e) { /* il server chiude comunque la connessione */ }
  if (stato.download && stato.download.controller) stato.download.controller.abort();
  if (!stato.download) riprova();
}

// ── Vestiti «lavoro»: il lavoro gira sul server; la pagina lo crea, carica i file e ne segue lo stato. ──
function scaricaLavoro(vid, lid) { return scaricaFile(urlLavoro(vid, lid, "/scarica"), `${vid}-${lid.slice(0, 8)}.txt`); }

// Download con l'header dell'app (un link diretto non lo manderebbe): fetch, blob, clic.
async function scaricaConStato(btn, azione, etichettaBase) {
  if (btn.disabled) return;
  clearTimeout(btn._timer);
  // Card di un file (cartaFile): cambia solo la riga di stato, nome ed estensione restano.
  const riga = btn.querySelector(".stato");
  const scrivi = (testo, base) => { if (riga) riga.textContent = base ? btn.dataset.statoBase : testo; else btn.textContent = base ? etichettaBase : testo; };
  btn.disabled = true; btn.classList.remove("fatto"); scrivi("Scarico…");
  try {
    const nome = await azione();
    scrivi(riga ? "✓ Scaricato" : "✓ " + (nome || etichettaBase.replace(/^⬇\s*/, "")));
    btn.classList.add("fatto"); btn.disabled = false;
    btn._timer = setTimeout(() => { scrivi("", true); btn.classList.remove("fatto"); }, 2000);
  } catch (e) {
    btn.disabled = false; scrivi("", true);
    $("#nota").textContent = "Download non riuscito: " + e.message;
  }
}

async function scaricaFile(url, nomeDefault) {
  const r = await fetch(url, { headers: { "X-Verice": "1" }, cache: "no-store" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  const nome = ((r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/) || [])[1] || nomeDefault;
  const blob = URL.createObjectURL(new Blob([await r.arrayBuffer()], { type: "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = blob; a.download = nome; a.rel = "noopener"; a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  setTimeout(() => a.remove(), 1000);
  setTimeout(() => URL.revokeObjectURL(blob), 60000);
  return nome;
}

function disegnaProgresso(s) {
  if (!stato.conv || !stato.lavoro || stato.conv.id !== stato.lavoro.conv) return;
  let n = $("#progresso-lavoro");
  if (!n) {
    n = document.createElement("div"); n.className = "msg assistente"; n.id = "progresso-lavoro";
    n.innerHTML = `<div class="progresso"><span></span><div class="barra"><div></div></div></div>`;
    $("#messaggi").appendChild(n);
  }
  const tot = Math.round(s.secondi || 0), min = Math.floor(tot / 60), sec = tot % 60;
  n.querySelector("span").textContent = `${s.testo_progresso || "In corso…"} · ${min} min ${sec} s`;
  n.querySelector(".barra div").style.width = (s.progresso == null ? 0 : Math.min(100, s.progresso * 100)) + "%";
}

async function seguiLavoro(vid, lid, conv) {
  stato.lavoro = { vid, id: lid, conv }; aggiornaInvia();
  let finale = null;
  try {
    for (;;) {
      const s = await api(urlLavoro(vid, lid));
      if (s.finito) { finale = s; break; }
      disegnaProgresso(s);
      await new Promise((ok) => setTimeout(ok, 2000));
    }
  } catch (e) {
    $("#nota").textContent = "Stato del lavoro non disponibile: " + e.message;
  } finally {
    stato.lavoro = null; aggiornaInvia();
    if (finale && finale.errore && finale.stato !== "annullato") $("#nota").textContent = finale.errore;
    try {
      if (stato.conv && stato.conv.id === conv) { stato.conv = await api(`/api/conversazioni/${conv}`); mostra(); }
    } catch (e) { $("#nota").textContent = "Conversazione non ricaricata: " + e.message; }
    caricaElenco();
  }
}

function riprendiLavoro() {
  // Pagina ricaricata o conversazione riaperta mentre il lavoro gira: si riprende a seguirlo.
  const ultimo = stato.conv && stato.conv.messaggi[stato.conv.messaggi.length - 1];
  const lid = ultimo && ultimo.ruolo === "utente" && lavoroDi(ultimo);
  const vid = stato.conv && stato.conv.modo;
  if (!lid || !vid || stato.lavoro) return;
  const convId = stato.conv.id;   // catturato ora: l'utente può cambiare conversazione prima della risposta
  api(urlLavoro(vid, lid)).then((s) => { if (!stato.lavoro && !s.finito) seguiLavoro(vid, lid, convId); }).catch(() => {});
}

async function inviaLavoro() {
  if (stato.lavoro) {
    if (stato.conv && stato.lavoro.conv === stato.conv.id && await chiedi({ titolo: "Fermare il lavoro in corso?",
      testo: "Il rapporto non verrà completato: quello fatto finora si perde.", conferma: "Ferma il lavoro", annulla: "Continua" })) {
      if (stato.lavoro.upload) stato.lavoro.upload.abort();   // ferma anche un caricamento a metà
      await api(urlLavoro(stato.lavoro.vid, stato.lavoro.id, "/annulla"), { method: "POST" }).catch(() => {});
    }
    return;
  }
  const vid = stato.modo, testo = $("#testo").value.trim(), campi = campiModulo();
  const file = $("#m-file") ? [...$("#m-file").files] : [];
  const modello = sceltaModello();
  if (!testo || !modello || stato.creando) return;
  stato.creando = true;
  try {
    if (!stato.conv || stato.conv.messaggi.length) stato.conv = await api("/api/conversazioni", { method: "POST", body: JSON.stringify({ modo: vid, progetto_id: stato.progettoAttivo }) });
    const conv = stato.conv;
    const l = await api(urlVestito(vid, "/lavori"), { method: "POST", body: JSON.stringify({ conversazione: conv.id, testo, campi, ...modello, keep_alive: keepAlive() }) });
    const notaLavoro = [l.memoria_testo, ...(l.avvisi_progetto || []),
      (l.file_progetto || []).length ? `Aggiunti i file del progetto: ${l.file_progetto.join(", ")}.` : ""].filter(Boolean);
    if (notaLavoro.length) $("#nota").textContent = notaLavoro.join(" ");
    stato.lavoro = { vid, id: l.id, conv: conv.id, upload: new AbortController() };
    aggiornaInvia();
    mostra(); disegnaProgresso(l);
    for (const f of file) {
      const r = await fetch(urlLavoro(vid, l.id, `/file?nome=${encodeURIComponent(f.name)}`),
        { method: "PUT", headers: { "Content-Type": "application/octet-stream", "X-Verice": "1" }, body: f,
          signal: stato.lavoro.upload.signal });
      if (!r.ok) throw new Error(`${f.name}: ` + ((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`));
    }
    stato.lavoro.upload = null;
    await api(urlLavoro(vid, l.id, "/avvia"), { method: "POST" });
    $("#testo").value = ""; autoAltezza();
    stato.conv = await api(`/api/conversazioni/${conv.id}`); mostra(); caricaElenco();
    seguiLavoro(vid, l.id, conv.id);
  } catch (e) {
    stato.lavoro = null;
    const n = $("#progresso-lavoro"); if (n) n.remove();
    $("#nota").textContent = "Lavoro non avviato: " + e.message;
  } finally { stato.creando = false; aggiornaInvia(); }
}

async function invia() {
  const v = vestito(stato.modo) || CHAT;
  if (v.tipo_input === "lavoro") return inviaLavoro();
  if (stato.inCorso) { stato.inCorso.abort(); fermaTitoloInCorso(); return; }
  if (convSpenta()) return;
  const testo = $("#testo").value.trim();
  const allegatiInviati = [...stato.allegati];
  const immaginiInviate = v.id === "chat" ? [...stato.immagini] : [];
  const scelta = sceltaModello();
  if ((!testo && !allegatiInviati.length && !immaginiInviate.length) || !scelta || stato.creando || stato.caricaAllegati) return;
  fermaTitoloInCorso();
  const selezione = v.selezione ? [...document.querySelectorAll("#selezione input:checked")].map((i) => i.value) : null;
  const o = stato.opzioni[v.id];
  if (selezione && !selezione.length && o && o.disponibile && (o.voci || []).length) { $("#nota").textContent = "Spunta almeno una voce."; return; }
  if (stato.avanzata) localStorage.setItem("verice.modello", $("#modello").value);
  if (!stato.conv) {
    stato.creando = true;
    try { stato.conv = await api("/api/conversazioni", { method: "POST", body: JSON.stringify({ modo: v.id, progetto_id: stato.progettoAttivo }) }); }
    finally { stato.creando = false; }
  }
  const conv = stato.conv;   // la risposta appartiene a QUESTA conversazione, anche se l'utente cambia
  $("#testo").value = ""; autoAltezza();
  stato.allegati = []; stato.immagini = []; disegnaAllegati();
  const metaAllegati = allegatiInviati.map((a) => ({ nome: a.nome, estensione: a.estensione, caratteri: a.caratteri, troncato: !!a.troncato }));
  const domanda = { ruolo: "utente", testo };
  if (allegatiInviati.length || immaginiInviate.length) domanda.testo_utente = testo;
  if (allegatiInviati.length) domanda.allegati = metaAllegati;
  if (immaginiInviate.length) domanda.immagini = immaginiInviate.map((a) => ({ nome: a.nome, mime: a.mime, byte: a.byte }));
  const ragiona = v.id === "chat" && ragionamentoAttivo();
  stato.conv.messaggi.push(domanda);       // ottimistico: si toglie se il server rifiuta (4xx)
  const el = $("#messaggi");
  // Si aggiunge solo la bolla nuova: ridisegnare tutta la conversazione a ogni invio rifaceva il
  // markdown di ogni risposta. Al primo messaggio si toglie la schermata di benvenuto.
  if (conv.messaggi.length === 1 || !el.querySelector(".msg")) mostra();
  else { el.appendChild(bolla(domanda)); el.scrollTop = el.scrollHeight; }
  const risposta = { ruolo: "assistente", testo: "", modello: scelta.modello || (v.modello_auto || {}).nome, modo: v.id, avvisi: [] };
  const nodo = bolla(risposta); el.appendChild(nodo);
  const corpo = nodo.querySelector(".bolla");
  // Avanzamento: una riga che si aggiorna sul posto (testo dello stato, passo, secondi).
  const st = document.createElement("div"); st.className = "avanzamento";
  st.setAttribute("role", "status"); st.setAttribute("aria-live", "polite");
  st.innerHTML = `<div class="riga"><span class="giro"></span><span class="t">Preparo la risposta…</span><span class="tempo"></span></div><div class="barra" hidden><div></div></div>`;
  nodo.insertBefore(st, corpo.nextSibling);
  const inizio = performance.now();
  let passo = "";
  const tempo = () => { st.querySelector(".tempo").textContent = [passo, `${Math.round((performance.now() - inizio) / 1000)} s`].filter(Boolean).join(" · "); };
  const orologio = setInterval(tempo, 1000);
  stato.inCorso = new AbortController(); aggiornaInvia();
  const controllo = stato.inCorso;
  let chiusa = false, rifiutata = false, conclusa = false, flussoFinito = false;
  // Alla «fine» la pagina si sblocca subito; la lettura continua solo per l'eventuale «titolo» (pochi secondi).
  const concludi = () => {
    if (conclusa) return; conclusa = true;
    clearInterval(orologio);
    if (stato.inCorso === controllo) {
      stato.inCorso = null;
      if (!flussoFinito && !rifiutata && !risposta.errore) stato.titoloInCorso = controllo;
      aggiornaInvia();
    }
    risposta.secondi = ((performance.now() - inizio) / 1000).toFixed(1);
    if (rifiutata) {
      const i = conv.messaggi.lastIndexOf(domanda);
      if (i >= 0) conv.messaggi.splice(i, 1);
      if (stato.conv === conv) {
        mostra();
        if (!$("#testo").value) { $("#testo").value = testo; autoAltezza(); }
        if (!stato.allegati.length && allegatiInviati.length) { stato.allegati = allegatiInviati; disegnaAllegati(); }
        if (!stato.immagini.length && immaginiInviate.length) { stato.immagini = immaginiInviate; disegnaAllegati(); }
        else togliImmagini(immaginiInviate);
        aggiornaInvia();
        $("#nota").textContent = "Messaggio non inviato: " + risposta.errore;
      }
    } else {
      togliImmagini(immaginiInviate);
      const det = nodo.querySelector("details.pensiero");
      if (det) risposta.pensieroAperto = det.open;
      conv.messaggi.push(risposta);
      if (stato.conv === conv) { nodo.replaceWith(bolla(risposta)); el.scrollTop = el.scrollHeight; }
    }
    caricaElenco(); aggiornaMemoria();
  };
  try {
    const r = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json", "X-Verice": "1" }, signal: stato.inCorso.signal,
      body: JSON.stringify({ conversazione: conv.id, testo, modo: v.id, selezione, opzioni: scelteDi(v),
        allegati: allegatiInviati.map((a) => ({
          nome: a.nome, testo: a.testo, troncato: !!a.troncato,
          avvisi_copertura: Array.isArray(a.avvisi_copertura) ? a.avvisi_copertura : [],
        })),
        immagini: immaginiInviate.map((a) => ({ nome: a.nome, mime: a.mime, contenuto_b64: a.b64 })),
        ragionamento: ragiona, ...scelta, keep_alive: keepAlive() }) });
    if (!r.ok) {
      const errore = new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
      errore.stato = r.status;
      throw errore;
    }
    const lettore = r.body.getReader(), dec = new TextDecoder();
    let buffer = "", ultimo = 0, ultimoPensiero = 0;
    const gestisci = (riga) => {
      if (!riga.startsWith("data:")) return;
      const ev = JSON.parse(riga.slice(5));
      if (ev.tipo === "pensiero" && typeof ev.testo === "string") {
        risposta.pensiero = (risposta.pensiero || "") + ev.testo;
        let det = nodo.querySelector("details.pensiero");
        if (!det) { det = bloccoPensiero("", true, false); nodo.insertBefore(det, corpo); }
        if (!risposta.testo) { st.hidden = false; st.querySelector(".t").textContent = "Il modello sta ragionando…"; }
        const ora = performance.now();
        if (ora - ultimoPensiero > 80) { det.querySelector(".testo-pensiero").innerHTML = esc(risposta.pensiero); ultimoPensiero = ora; }
      } else if (ev.tipo === "riclassifica") {
        // «</think>» senza apertura: il testo mostrato finora era il ragionamento del modello.
        risposta.pensiero = (risposta.pensiero || "") + risposta.testo; risposta.testo = ""; corpo.innerHTML = "";
        let det = nodo.querySelector("details.pensiero");
        if (!det) { det = bloccoPensiero("", true, false); nodo.insertBefore(det, corpo); }
        det.querySelector("summary").textContent = "Ragionamento in corso…";
        det.querySelector(".testo-pensiero").innerHTML = esc(risposta.pensiero);
        st.hidden = false; st.querySelector(".t").textContent = "Il modello sta ragionando…";
      } else if (ev.tipo === "testo") {
        const det = nodo.querySelector("details.pensiero");
        if (det && !risposta.testo) {
          det.querySelector("summary").textContent = "Ragionamento";
          det.querySelector(".testo-pensiero").innerHTML = esc(risposta.pensiero || "");
        }
        risposta.testo += ev.testo; st.hidden = true;
        const ora = performance.now();
        if (ora - ultimo > 60) { corpo.innerHTML = markdown(risposta.testo); ultimo = ora; el.scrollTop = el.scrollHeight; }
      } else if (ev.tipo === "modello") { risposta.modello = ev.modello; }
      else if (ev.tipo === "stato") {
        st.hidden = false; st.querySelector(".t").textContent = ev.testo;
        const barra = st.querySelector(".barra");
        if (Number.isInteger(ev.passo) && Number.isInteger(ev.passi) && ev.passi > 0) {
          passo = `${Math.min(ev.passo, ev.passi)} di ${ev.passi}`;
          barra.hidden = false; barra.firstChild.style.width = Math.min(100, 100 * (ev.passo - 1) / ev.passi) + "%";
        } else { passo = ""; barra.hidden = true; }
        tempo();
      }
      else if (ev.tipo === "fine") { risposta.avvisi = ev.avvisi || []; risposta.artefatti = ev.artefatti || []; risposta.dettagli = ev.dettagli || null; risposta.cid = conv.id; chiusa = true; concludi(); }
      else if (ev.tipo === "errore") { risposta.errore = ev.testo; chiusa = true; concludi(); }
      else if (ev.tipo === "titolo" && typeof ev.titolo === "string") {
        // Titolo deciso dal server dopo la prima risposta (già salvato): aggiorna senza rompere una rinomina.
        const voce = stato.voci.find((x) => x.id === conv.id);
        if ((voce && voce.titolo_manuale) || conv.titolo_manuale) return;
        const inModifica = document.querySelector("#elenco .rinomina-campo");
        if (inModifica && inModifica.closest(".voce")?.dataset.id === conv.id) return;
        conv.titolo = ev.titolo;
        if (voce) {
          voce.titolo = ev.titolo;
          if (inModifica) {
            const span = document.querySelector(`#elenco .voce[data-id="${conv.id}"] .t`);
            if (span) { span.textContent = ev.titolo; span.title = ev.titolo; }
          } else disegnaBarra();
        } else if (!inModifica) caricaElenco();
      }
    };
    for (;;) {
      const { value, done } = await lettore.read();
      buffer += done ? dec.decode() : dec.decode(value, { stream: true });
      const parti = buffer.split(/\r?\n\r?\n/);
      buffer = done ? "" : parti.pop();
      for (const p of parti) if (p.trim()) gestisci(p.trim());
      if (done) break;
    }
    if (!chiusa) risposta.avvisi.push("La risposta si è interrotta prima della fine: potrebbe essere incompleta.");
  } catch (e) {
    // Dopo la «fine» la risposta è già completa e salvata: un'interruzione toglie solo il titolo in arrivo.
    if (conclusa) return;
    if (e.name !== "AbortError") risposta.errore = e.message; else risposta.avvisi.push("Interrotta dall'utente.");
    // 4xx prima dello stream: il server ha rifiutato la richiesta senza salvare nulla (né la
    // domanda né la risposta). La pagina torna come il server: domanda tolta, testo restituito.
    rifiutata = e.stato >= 400 && e.stato < 500;
  } finally {
    flussoFinito = true;
    if (stato.titoloInCorso === controllo) stato.titoloInCorso = null;
    concludi();
  }
}

function autoAltezza() {
  const t = $("#testo"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 240) + "px";
  // La barra di scorrimento solo quando il testo supera l'altezza massima (non per il segnaposto).
  t.style.overflowY = t.value && t.scrollHeight > 240 ? "auto" : "hidden";
}

$("#testo").addEventListener("input", () => { autoAltezza(); aggiornaInvia(); });
$("#testo").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); invia(); } });
$("#invia").onclick = invia;
$("#allega").onclick = () => { $("#allega-input").value = ""; $("#allega-input").click(); };
$("#allega-input").onchange = (e) => leggiFileAllegati([...e.target.files]);
// Incolla (Cmd+V / Ctrl+V) uno screenshot o un file: va fra gli allegati; il testo si incolla come sempre.
$("#testo").addEventListener("paste", (e) => {
  const v = vestito(stato.modo) || CHAT;
  const file = [...((e.clipboardData && e.clipboardData.files) || [])];
  if (!file.length || v.tipo_input === "lavoro") return;
  e.preventDefault(); leggiFileAllegati(file);
});
$("#ragionamento").checked = ragionamentoAttivo();
$("#ragionamento").onchange = (e) => { localStorage.setItem(chiaveRagionamento, e.target.checked ? "1" : "0"); $("#testo").focus(); };
const comp = $("#compositore");
comp.addEventListener("dragover", (e) => {
  const v = vestito(stato.modo) || CHAT;
  if (v.tipo_input === "lavoro") return;
  e.preventDefault(); comp.classList.add("trascina");
});
comp.addEventListener("dragleave", (e) => { if (!comp.contains(e.relatedTarget)) comp.classList.remove("trascina"); });
comp.addEventListener("drop", (e) => {
  comp.classList.remove("trascina");
  const v = vestito(stato.modo) || CHAT;
  if (v.tipo_input === "lavoro") return;
  if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
    e.preventDefault(); leggiFileAllegati([...e.dataTransfer.files]);
  }
});
$("#modello").onchange = () => { localStorage.setItem("verice.modello", $("#modello").value); aggiornaInvia(); };
$("#nuova").onclick = () => { fermaInCorso(); impostaBarra(false); stato.conv = null; stato.progettoAttivo = null; mostra(); caricaElenco(); aggiornaInvia(); $("#testo").focus(); };
// «Copia» sui blocchi di codice: appunti del sistema; se l'API non c'è o è negata, selezione + copia.
async function copiaTesto(testo) {
  try { await navigator.clipboard.writeText(testo); return true; } catch (e) { /* si prova il ripiego */ }
  const t = document.createElement("textarea"); t.value = testo; t.setAttribute("readonly", "");
  t.style.position = "fixed"; t.style.opacity = "0"; document.body.appendChild(t); t.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  t.remove(); return ok;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest(".copia");
  if (!b) return;
  const codice = b.closest(".codice").querySelector("code").textContent;
  const ok = await copiaTesto(codice);
  b.textContent = ok ? "✓ Copiato" : "Non copiato"; b.classList.toggle("fatto", ok);
  clearTimeout(b._timer); b._timer = setTimeout(() => { b.textContent = "Copia"; b.classList.remove("fatto"); }, 1500);
});

// ── Modalità avanzata: scelta manuale del modello e diagnostica del computer ──
function impostaAvanzata(attiva) {
  stato.avanzata = attiva;
  localStorage.setItem("verice.avanzata", attiva ? "1" : "0");
  document.body.classList.toggle("avanzata", attiva);
  $("#avanzata").checked = attiva;
  if (!attiva) $("#computer").style.display = "none";
  disegnaModi(); impostaModo(stato.modo); disegnaMemoria();
}
$("#avanzata").onchange = () => impostaAvanzata($("#avanzata").checked);

// ── Il tuo computer: componenti, fascia, modelli consigliati e vestiti (GET /api/hardware) ──
const DOVE = { gpu: "● GPU", moe_offload: "◕ GPU, esperti in RAM", mista: "◐ GPU + CPU", cpu: "○ solo CPU", non_entra: "✕ non entra", sconosciuto: "? sconosciuto" };
const STATI = { pronto: "pronto", limitato: "⚠ limitato", sotto_fascia: "sotto la fascia", bloccato: "✕ bloccato" };
function gib(x) { return x == null ? "?" : x.toFixed(1) + " GiB"; }
async function caricaComputer() {
  const el = $("#computer");
  // Già disegnato (catalogo aggiornato, download finito): resta com'è finché arrivano i dati nuovi, e
  // dopo si torna allo stesso punto. Svuotarlo riportava in cima chi stava leggendo l'elenco.
  const scorrimento = $("#catalogo-online") ? el.scrollTop : null;
  if (scorrimento === null) el.textContent = "Rilevo i componenti…";
  let d;
  try { d = await api("/api/hardware"); } catch (e) { el.textContent = "Rilevamento non riuscito: " + e.message; return; }
  const hw = d.hardware, gpu = (hw.gpu || []).filter((g) => g.vram_gib || g.fonte === "sysctl");
  $("#chip-pc").textContent = `🖥 ${d.fascia.codice} · ${d.fascia.nome}`;
  const t = (x) => esc(String(x ?? ""));
  let h = `<div><b>${t(d.fascia.codice)}</b> — ${t(d.fascia.nome)} (${t(d.fascia.dettaglio)})</div>
    <div class="nota-pc">CPU ${t(hw.cpu || "?")}, ${t(hw.thread)} thread · RAM ${gib(hw.ram_gib)} (libera ${gib(hw.ram_libera_gib)}) ·
    ${gpu.length ? gpu.map((g) => `${t(g.nome)} ${g.vram_gib ? gib(g.vram_gib) : ""}`).join(", ") : "nessuna GPU rilevata"} · disco libero ${gib(hw.disco_libero_gib)}</div>
    <div class="nota-pc">Cache KV di Ollama: <b>${t(d.kv.tipo)}</b> (${t(d.kv.spiegazione)}; letta da: ${t(d.kv.fonte || "variabili d'ambiente")})</div>
    ${hw.memoria_unificata && hw.memoria_gpu_gib ? `<div class="nota-pc">Memoria concessa alla GPU (Metal): ${gib(hw.memoria_gpu_gib)} — ${t(hw.memoria_gpu_fonte)}</div>` : ""}`;
  stato.computer = d;
  // Su un computer senza modelli la prima cosa da vedere è che cosa si può scaricare.
  const catalogo = `<h3>Catalogo dei modelli</h3><div id="catalogo-online"></div>`;
  el.classList.toggle("senza-modelli", !d.modelli.length);
  if (!d.modelli.length) h += catalogo;
  h += `<h3>Memoria dei modelli</h3><div id="memoria-pc"></div>`;
  h += `<h3>Calibrazione locale dei modelli</h3><div id="calibrazione-pc"></div>`;
  const s = d.suggerimento_kv;
  if (s) {
    const dove = hw.memoria_unificata ? "nella memoria concessa alla GPU" : "in VRAM";
    const passi = ((s.comandi || {}).passi || []).map((p) => `<div>${t(p.testo)}</div>${p.codice ? `<pre class="comando"><code>${t(p.codice)}</code></pre>` : ""}`).join("");
    h += `<div class="avviso">💡 ${t(s.misti.join(", "))} ${s.misti.length > 1 ? "girano" : "gira"} in parte sulla CPU, più lento.
      Una cache KV q8_0 occupa circa metà della f16, con una perdita di precisione minima secondo la documentazione di Ollama.
      ${s.in_vram_con_q8_0.length ? `Secondo la stima ${t(s.in_vram_con_q8_0.join(", "))} entrerebbe${s.in_vram_con_q8_0.length > 1 ? "ro" : ""} allora tutto ${dove}.` : `Non basta a farli entrare tutti ${dove}, secondo la stima, ma ne sposta di più sulla GPU.`}
      <div style="margin-top:6px">Per attivarla:</div>${passi}<div>Poi riavvia Verice perché la rilevi.</div></div>`;
  }
  h += `<h3>Modello consigliato per compito</h3><table><tr><th>Compito</th><th>Modello</th><th>Contesto</th><th>Dove gira</th><th>Prove</th></tr>`;
  for (const c of d.compiti) {
    const prove = c.evidenze.map((e) => `${t(e.esito)} <span class="nota-pc">(${t(e.dove)}, ${e.esecuzioni} esec.)</span>`).join("<br>");
    // Il banco di riferimento è una prova, non un lavoro completo: non toglie il «non misurato».
    const b = c.banco;
    const banco = b ? `<div class="nota-pc" title="${t(b.fonte)}">Banco: ${t(b.esito)}, ${b.esecuzioni} varianti, ${t(b.dove_breve)}</div>` : "";
    h += `<tr><td>${t(c.nome)}</td><td>${t(c.modello || "—")}</td><td>${c.finestra ? t(c.finestra / 1024) + "k" : "—"}</td><td class="dove">${t(DOVE[c.dove] || "—")}</td>
      <td>${prove || "<i>non misurato</i>"}${banco}${c.spiegazione ? `<div class="spiegazione-pc">${codiceInline(c.spiegazione)}</div>` : ""}<div class="nota-pc">${t(c.nota)}</div></td></tr>`;
  }
  h += "</table>";
  if (d.modelli.length) h += catalogo;
  // Una sola serie (memoria richiesta a 32k token di contesto) contro due soglie: VRAM e RAM utili.
  // Le soglie le calcola il server (hardware.soglie_memoria: integrate escluse, RAM mai negativa);
  // su un Mac a memoria unificata la soglia «GPU» è la memoria che macOS concede a Metal.
  const soglie = d.soglie || {};
  const vram = soglie.gpu_gib || null;
  const ram = soglie.ram_utile_gib || null;
  const scala = Math.max(...d.modelli.map((m) => m.memoria_gib || 0), (vram || 0) + (ram || 0) * 0.25, 1);
  const pos = (x) => Math.min(100, (100 * x) / scala).toFixed(1) + "%";
  h += `<h3>Memoria richiesta dai modelli installati (contesto ${t((d.finestra_modelli || 32768) / 1024)}k, cache KV ${t(d.kv_tipo || "f16")})</h3><table><tr><th>Modello</th><th>GiB</th><th style="width:40%">
    ${vram ? `┆ ${hw.memoria_unificata ? "GPU (Metal)" : "VRAM utile"} ${gib(vram)}` : ""} ${ram ? ` ┆ RAM utile ${gib(ram)}` : ""}</th><th>Dove gira</th></tr>`;
  for (const m of d.modelli) {
    const tip = `${m.nome}: ${gib(m.memoria_gib)} (${m.memoria_provenienza}) — ${m.spiegazione}`;
    h += `<tr title="${t(tip)}"><td>${t(m.nome)}</td><td>${gib(m.memoria_gib)}${m.memoria_provenienza === "misurata" ? "" : "*"}</td>
      <td><div class="mem"><div class="b" style="width:${pos(m.memoria_gib || 0)}"></div>
      ${vram ? `<div class="l" style="left:${pos(vram)}"></div>` : ""}${ram && ram < scala ? `<div class="l" style="left:${pos(ram)}"></div>` : ""}</div></td>
      <td class="dove">${t(DOVE[m.dove] || m.dove)}</td></tr>`;
  }
  h += `</table><div class="nota-pc">* stimata dal file del modello e dalla cache KV a 32k token (passa il mouse sulla riga per la provenienza); senza asterisco misurata con <code>ollama ps</code>.
    Ogni compito è valutato al suo contesto tipico (colonna «Contesto» sopra): a 8k un modello può entrare in VRAM anche se qui risulta misto.
    Le linee tratteggiate sono la VRAM e la RAM utili (meno 1,5 GiB per schermo e driver e 4 GiB per il sistema, stime).
    Le prove sono esecuzioni registrate nel repo; «non misurato» vuol dire che il consiglio è un giudizio, non una misura.</div>`;
  h += `<h3>Vestiti</h3><table><tr><th>Vestito</th><th>Versione</th><th>Fascia minima</th><th>Contesto</th><th>Stato</th><th>Modello automatico</th></tr>`;
  for (const v of stato.vestiti) {
    h += `<tr><td>${t(v.nome)} <span class="nota-pc">(${t(v.id)}, ${t(v.origine || "")})</span></td><td>${t(v.versione || "—")}</td>
      <td>${t(v.fascia_minima || "—")}</td><td>${v.num_ctx ? t(v.num_ctx / 1024) + "k" : "a gradini"}</td><td>${t(STATI[v.stato] || v.stato)}<div class="nota-pc">${t(v.motivo)}</div></td>
      <td>${t((v.modello_auto || {}).nome || "—")}<div class="nota-pc">${t((v.modello_auto || {}).nota || "")}</div></td></tr>`;
  }
  h += "</table>";
  if (stato.scartati.length) {
    h += `<h3>Vestiti non caricati</h3><table><tr><th>Cartella</th><th>Motivo</th></tr>` +
      stato.scartati.map((s) => `<tr><td>${t(s.cartella)}</td><td>${t(s.motivo)}</td></tr>`).join("") + "</table>";
  }
  h += `<h3>Registro chiamate IA</h3><div id="audit-llm-pc"></div>`;
  el.innerHTML = h;
  disegnaCatalogoOnline(d.catalogo_stato, d.catalogo_scaricabile);
  disegnaDownloadCatalogo();
  disegnaMemoria();
  if (window.VericeAuditLLM) window.VericeAuditLLM.monta($("#audit-llm-pc"), { api, chiedi, notifica });
  if (scorrimento !== null) el.scrollTop = scorrimento;
  await aggiornaCalibrazione();
}

// ── Calibrazione locale: tre micro-prove deterministiche sul computer dell'utente ──
// Vive solo qui dentro (#computer ha la classe «avanzato»): la Modalità standard non vede né i
// punteggi né i tok/s né i pulsanti. La barra si aggiorna SUL POSTO, come quella del download:
// ridisegnare la tabella a ogni evento faceva ripartire l'animazione e ballare i numeri.
const STATI_CAL = { calibrato: "calibrato", stantio: "da rifare: prove aggiornate o modello riscaricato",
  incompleto: "da completare: manca la prova di codice", non_calibrato: "non calibrato" };
const PASSO_CALIBRAZIONE_MS = 100;
// La prova di avvio in una cella: esito e finestra; velocità e memoria misurate stanno nel titolo.
const ESITI_PROVA = { funziona: "funziona", lento: "lento", non_parte: "non parte" };
const STRUMENTI_PROVA = { ok: "corretti", non_supportati: "non previsti dal modello", template_rotto: "formato sbagliato",
  argomenti_errati: "argomenti sbagliati", non_chiamato: "non usati", errore: "errore" };
function provaBreve(p) {
  if (!p) return "—";
  const f = p.finestra_fluida || p.finestra_max || p.finestra_provata;
  return [ESITI_PROVA[p.esito] + (f ? ` · ${Math.round(f / 1024)}k` : ""), p.json === false ? "JSON no" : "",
    p.da_riprovare ? "da riprovare" : ""].filter(Boolean).join(" · ");
}
function dettagliProva(p) {
  if (!p) return "Mai provato: «Prova» fa partire il modello e controlla velocità, risposte JSON e strumenti.";
  const v = (x, u) => (x == null ? null : `${x} ${u}`);
  return [p.testo, ["caricamento", v(p.caricamento_s, "s")], ["lettura", v(p.lettura_tok_s, "tok/s")],
    ["scrittura", v(p.tok_s, "tok/s")], ["memoria", v(p.memoria_gib, "GiB")], ["di cui in VRAM", v(p.vram_gib, "GiB")],
    ["strumenti", STRUMENTI_PROVA[p.strumenti]],
    ["altre finestre", (p.tentativi || []).slice(0, -1).map((x) => `${x.finestra}: ${ESITI_PROVA[x.esito]} ${x.motivo || ""}`.trim()).join("; ")],
    ["nota", p.da_riprovare ? "il motore è stato aggiornato dopo questa prova" : ""]]
    .map((x) => (Array.isArray(x) ? (x[1] ? `${x[0]}: ${x[1]}` : "") : x)).filter(Boolean).join("\n");
}
const puntoBreve = (x) => (x == null ? "—" : String(Math.round(x)));
// Le micro-prove che si fanno adesso: quella di codice c'è solo col pacchetto Sviluppo acceso.
const NOMI_PROVE = { json: "JSON", codice: "Codice", fedelta: "Fedeltà" };
const proveBrevi = () => (stato.calibrazione && stato.calibrazione.prove) || Object.keys(NOMI_PROVE);
const puntiBrevi = (v) => proveBrevi().map((p) => puntoBreve(v[p])).join(" · ");
// Prove lunghe: documento da 16K, da 32K e più passi con strumenti. «–» = provata ma non misurabile qui.
const PROVE_LUNGHE = [["documento_16k", "documento"], ["documento_32k", "documento 32K"], ["strumenti", "strumenti"]];
function lungheBrevi(v) {
  const l = v.lunghe || {};
  return PROVE_LUNGHE.filter(([k]) => l[k]).map(([k, n]) => `${n} ${l[k].punteggio == null ? "–" : Math.round(l[k].punteggio)}`).join(" · ");
}
// Ogni prova si fa su tre testi e conta la mediana: nel suggerimento anche il voto più basso e il più alto.
const intervalloLunga = (e) => (e.esecuzioni > 1 && e.minimo != null
  ? `mediana di ${e.esecuzioni} testi, da ${Math.round(e.minimo)} a ${Math.round(e.massimo)}; ` : "");
const dettagliLunghe = (v) => PROVE_LUNGHE.filter(([k]) => (v.lunghe || {})[k])
  .map(([k, n]) => `${n}: ${intervalloLunga(v.lunghe[k])}${v.lunghe[k].motivo || "nessun errore"}`).join("\n");
async function proveLunghe(azione) {
  try {
    const r = await api("/api/modelli/prove-lunghe" + (azione === "ferma" ? "/annulla" : ""), { method: "POST",
      body: JSON.stringify({ modello: null }) });
    if (azione !== "ferma" && !r.sottofondo) $("#nota").textContent = "Nessun altro modello può fare le prove lunghe su questo computer.";
  } catch (e) { $("#nota").textContent = e.message; }
  await aggiornaCalibrazione();
}
// Le prove vanno avanti nel server: finché ce ne sono e la sezione si vede, lo stato si rilegge ogni tanto.
function seguiProveLunghe() {
  clearTimeout(seguiProveLunghe.timer);
  if (!stato.calibrazione || !stato.calibrazione.sottofondo) return;
  seguiProveLunghe.timer = setTimeout(() => {
    const el = $("#calibrazione-pc");
    if (el && el.offsetParent && !(stato.cal && stato.cal.corre)) aggiornaCalibrazione(); else seguiProveLunghe();
  }, 5000);
}
const testoStatoCalibrazione = (c) => (c && c.testo) || "Preparo la calibrazione…";
const percentualeCalibrazione = (c) => (c && c.totale ? Math.min(100, Math.round((100 * (c.fatte || 0)) / c.totale)) : 0);

function programmaCalibrazione() {
  if (programmaCalibrazione.timer) return;
  programmaCalibrazione.timer = setTimeout(() => { programmaCalibrazione.timer = null; aggiornaAvanzamentoCalibrazione(); },
    PASSO_CALIBRAZIONE_MS);
}
function fermaAvanzamentoCalibrazione() { clearTimeout(programmaCalibrazione.timer); programmaCalibrazione.timer = null; }
function aggiornaAvanzamentoCalibrazione() {
  const c = stato.cal;
  if (!c || !c.corre) return;
  for (const box of document.querySelectorAll("[data-calibrazione]")) {
    const riempi = box.querySelector(".barra > div");
    if (riempi) riempi.style.width = percentualeCalibrazione(c) + "%";
    const s = box.querySelector(".cal-stato");
    if (s && s.textContent !== testoStatoCalibrazione(c)) { s.textContent = testoStatoCalibrazione(c); s.title = s.textContent; }
    const p = box.querySelector(".cal-perc");
    if (p) p.textContent = percentualeCalibrazione(c) + "%";
  }
}

async function aggiornaCalibrazione() {
  if (!$("#calibrazione-pc")) return;
  try { stato.calibrazione = await api("/api/modelli/calibrazione"); } catch (e) { stato.calibrazione = null; }
  disegnaCalibrazione();
  seguiProveLunghe();
}

function disegnaCalibrazione() {
  const el = $("#calibrazione-pc");
  if (!el) return;
  const d = stato.calibrazione, c = stato.cal, t = (x) => esc(String(x ?? ""));
  if (!d) { el.innerHTML = `<div class="nota-pc">Stato della calibrazione non disponibile.</div>`; return; }
  const corre = !!(c && c.corre) || !!(stato.prova && stato.prova.corre), voci = d.modelli || [];
  const daFare = voci.filter((v) => v.stato !== "calibrato").length, sotto = d.sottofondo;
  const prove = proveBrevi(), quante = prove.length === 3 ? "tre" : "due";
  const senzaLunghe = voci.filter((v) => v.motore_tipo === "ollama" && Object.keys(v.lunghe || {}).length < PROVE_LUNGHE.length).length;
  let h = `<div class="cal-azioni"><button class="scarica" data-calibra-nuovi="1"${corre || !daFare ? " disabled" : ""}
      title="Prova i modelli non ancora calibrati con ${quante} micro-prove brevi, tutte sul tuo computer: nessun dato esce dalla macchina.">Calibra nuovi</button>
    <span class="nota-pc">${daFare ? t(daFare + (daFare > 1 ? " da calibrare" : " da calibrare")) : "tutti calibrati"}</span>
    <button class="scarica" data-lunghe="avvia"${corre || sotto || !senzaLunghe ? " disabled" : ""}
      title="Un documento lungo e un compito in più passi, per ogni modello a cui mancano. Partono quando il computer è libero e si fermano se usi Verice: alcuni minuti per modello.">Prove lunghe</button></div>`;
  if (sotto) {
    h += `<div class="cal-corsa" data-sottofondo="1"><span class="cal-stato" title="${t(sotto.testo)}">${t(sotto.testo)}</span>
      ${sotto.in_coda > 1 ? `<span class="cal-perc">${t(sotto.in_coda)} in coda</span>` : ""}
      <button class="bottone secondario" data-lunghe="ferma">Ferma</button></div>`;
  }
  if (c && c.corre) {
    h += `<div class="cal-corsa" data-calibrazione="${t(c.modello || "nuovi")}">
      <div class="barra"><div style="width:${percentualeCalibrazione(c)}%"></div></div>
      <span class="cal-stato" title="${t(testoStatoCalibrazione(c))}">${t(testoStatoCalibrazione(c))}</span>
      <span class="cal-perc">${percentualeCalibrazione(c)}%</span>
      <button class="bottone secondario" data-cal-ferma="1">Ferma</button></div>`;
  } else if (c && (c.errore || c.annullato)) {
    h += `<div class="nota-pc">${t(c.errore || "Calibrazione fermata: la prova in corso non è stata salvata.")}</div>`;
  }
  if (!voci.length) {
    el.innerHTML = h + `<div class="nota-pc">Nessun modello installato da calibrare.</div>`;
    return;
  }
  h += `<table class="cal-tabella"><tr><th>Modello</th><th>tok/s</th><th>${prove.map((p) => NOMI_PROVE[p]).join(" · ")}</th><th>Stato</th><th>Prova di avvio</th><th></th></tr>`;
  for (const v of voci) {
    const lento = v.lento ? ` <span class="cal-lento" title="Meno di ${t(d.soglia_lento)} token al secondo: il modello potrebbe non entrare in memoria e finire in parte sul disco (swap). Provane uno più piccolo.">⚠ lento</span>` : "";
    const quando = v.aggiornato ? ` title="Calibrato il ${t(dataBreve(v.aggiornato))}"` : "";
    h += `<tr${quando}><td>${t(etichettaModello(v.nome, modelliInstallati()))}</td>
      <td class="cal-num">${v.tok_s == null ? "—" : t(v.tok_s.toFixed(1))}${lento}</td>
      <td class="cal-num">${t(puntiBrevi(v))}${lungheBrevi(v) ? `<div class="cal-lunghe" title="${t(dettagliLunghe(v))}">${t(lungheBrevi(v))}</div>` : ""}</td>
      <td>${t(STATI_CAL[v.stato] || v.stato)}</td>
      <td title="${t(dettagliProva(v.prova))}">${t(provaBreve(v.prova))}</td>
      <td><button class="scarica" data-calibra="${t(v.nome)}"${corre ? " disabled" : ""}>Calibra</button>
        <button class="scarica" data-prova="${t(v.nome)}" data-url="${t(v.motore_url)}"${corre ? " disabled" : ""}>Prova</button></td></tr>`;
  }
  h += `</table><div class="nota-pc">${quante === "tre" ? "Tre" : "Due"} micro-prove brevi e sempre uguali — un oggetto JSON con una lista da ordinare e un
    conteggio da far tornare, ${prove.includes("codice") ? "una funzione Python messa alla prova su sei casi limite, " : ""}e la fedeltà a un documento che
    contiene una regola generale e una deroga che la ribalta — valutate qui sul tuo computer, in modo deterministico e senza
    nessun giudice esterno. I tok/s sono misurati sulle risposte vere, non stimati. Un modello riscaricato con lo stesso nome
    ha pesi diversi, e prove aggiornate non sono confrontabili con le vecchie: in tutti e due i casi le misure risultano «da
    rifare». Le prove lunghe sono due: otto domande su un regolamento che riempie tre quarti della finestra, e due compiti in
    più passi su file finti. Ognuna si fa su tre testi diversi e conta la mediana. Partono da sole dopo un download, a computer libero. I consigli per compito qui sopra si aggiornano riaprendo «Il tuo computer».</div>`;
  el.innerHTML = h;
  el.querySelectorAll("button[data-calibra]").forEach((b) => { b.onclick = () => calibraModelli(b.dataset.calibra); });
  el.querySelectorAll("button[data-prova]").forEach((b) => { b.onclick = () => provaModello(b.dataset.prova, b.dataset.url); });
  const nuovi = el.querySelector("button[data-calibra-nuovi]");
  if (nuovi) nuovi.onclick = () => calibraModelli(null);
  el.querySelectorAll("button[data-lunghe]").forEach((b) => { b.onclick = () => proveLunghe(b.dataset.lunghe); });
  const ferma = el.querySelector("button[data-cal-ferma]");
  if (ferma) ferma.onclick = fermaCalibrazione;
}

function fermaCalibrazione() {
  if (stato.cal && stato.cal.controller) stato.cal.controller.abort();
}

// Una calibrazione alla volta (il server rifiuta la seconda con un 409): due insieme si
// contenderebbero la memoria del computer e darebbero misure di velocità false.
async function calibraModelli(modello) {
  if (stato.cal && stato.cal.corre) return;
  const controller = new AbortController();
  stato.cal = { modello, corre: true, controller, testo: "Preparo la calibrazione…", fatte: 0, totale: 0 };
  disegnaCalibrazione();
  let esito = null;
  try {
    const r = await fetch("/api/modelli/calibra", { method: "POST", signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-Verice": "1" }, body: JSON.stringify({ modello }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    const lettore = r.body.getReader(), dec = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await lettore.read();
      buffer += done ? dec.decode() : dec.decode(value, { stream: true });
      const parti = buffer.split(/\r?\n\r?\n/);
      buffer = done ? "" : parti.pop();
      for (const p of parti) {
        if (!p.trim().startsWith("data:")) continue;
        const ev = JSON.parse(p.trim().slice(5));
        if (ev.tipo === "progresso") {
          Object.assign(stato.cal, { corrente: ev.modello, testo: ev.testo, fatte: ev.fatte, totale: ev.totale });
          programmaCalibrazione();                 // sul posto, al più ogni 100 ms
        } else if (ev.tipo === "risultato") {
          Object.assign(stato.cal, { fatte: ev.totale || stato.cal.totale, testo: `${ev.modello}: fatto.` });
          programmaCalibrazione();
        } else if (["fine", "errore"].includes(ev.tipo)) esito = ev;
      }
      if (done) break;
    }
    if (!esito) esito = { tipo: "errore", testo: "La calibrazione si è interrotta prima della fine: riprova." };
  } catch (e) {
    esito = e.name === "AbortError" ? { tipo: "fine", annullato: true } : { tipo: "errore", testo: e.message };
  }
  fermaAvanzamentoCalibrazione();                  // l'esito finale passa subito, senza attese
  stato.cal = { modello, corre: false, errore: esito.tipo === "errore" ? esito.testo : null,
    annullato: !!esito.annullato };
  // Si ricarica solo questa sezione: rifare tutto «Il tuo computer» farebbe sparire e ricomparire
  // il pannello sotto gli occhi dell'utente, ed è proprio lo sfarfallio che si vuole evitare.
  await aggiornaCalibrazione();
  if (esito.tipo === "errore") $("#nota").textContent = "Calibrazione non riuscita: " + esito.testo;
}

// ── Catalogo dei modelli: quale è in uso, consenso online (spento di default), aggiornamento e ricerca ──
// Solo nella Modalità avanzata (#computer). Con il consenso spento la pagina non chiama né
// /api/catalogo/aggiorna né /api/catalogo/cerca, e il server le rifiuterebbe comunque (403).
const BADGE_DOVE = { gpu: "GPU", moe_offload: "GPU, esperti in RAM", mista: "Mista", cpu: "CPU", non_entra: "Non entra", sconosciuto: "?" };
function codiceInline(s) { return esc(String(s ?? "")).replace(/`([^`]+)`/g, "<code>$1</code>"); }
function dataBreve(iso) {
  const d = iso ? new Date(iso) : null;
  return !d || isNaN(d) ? (iso || "mai") : d.toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" });
}
function dataGiorno(iso) {                // «2026-12-15» è un giorno, non un istante: niente fuso orario
  const d = iso ? new Date(String(iso).slice(0, 10) + "T00:00:00Z") : null;
  return !d || isNaN(d) ? "" : d.toLocaleDateString("it-IT", { timeZone: "UTC" });
}
const adatti = (n) => n === 1 ? "1 modello adatto a questo PC" : `${n} modelli adatti a questo PC`;

// ── Vetrina: i modelli scaricabili, con i filtri. La lista arriva già ordinata dal server ──
const COMPATIBILITA = { gpu: "GPU", moe_offload: "GPU + RAM", mista: "GPU + CPU", cpu_veloce: "CPU veloce", cpu: "CPU", poca_ram: "Poca RAM libera",
  non_entra: "Non entra" };
const COMPATIBILITA_SPIEGATA = { gpu: "Lavora tutto sulla scheda video",
  moe_offload: "Usa insieme la scheda video e la RAM, nel modo adatto a questo modello (stima)", mista: "In parte sulla scheda video, in parte sul processore: più lento",
  cpu_veloce: "Lavora sul processore, con risposte scorrevoli", cpu: "Lavora sul processore: funziona, ma è più lento",
  poca_ram: "Entra nella RAM di questo PC, ma non in quella libera adesso: chiudi qualche applicazione prima di usarlo",
  non_entra: "Serve più memoria di quella di questo PC" };
const COMPITI_VETRINA = { chat: "Chat", codice: "Codice", sicurezza: "Sicurezza", documenti: "Documenti" };
const FILTRI_VETRINA = [["pc", "Per questo PC"], ["tutti", "Tutti"], ["codice", "Codice"], ["chat", "Chat"], ["sicurezza", "Sicurezza"]];
const passaFiltro = (m, f) => f === "tutti" || (f === "pc" ? m.per_questo_pc || !!m.installato : m.compiti.includes(f));

function fontiBenchmark(b) {
  const misure = Object.entries((b || {}).misure || {});
  if (!misure.length) return "";
  const t = (x) => esc(String(x ?? "")), fonti = [...new Set(misure.map(([, v]) => v.fonte))];
  return `<div class="vetrina-fonti" title="${t(misure.map(([k, v]) => `${k}: ${v.valore} (${v.fonte})`).join("\n"))}">Prove pubbliche: ${t(fonti.join(", "))}</div>`;
}

function htmlVetrina() {
  const voci = (stato.computer || {}).vetrina || [], t = (x) => esc(String(x ?? "")), filtro = stato.filtroVetrina || "pc";
  let h = `<div class="vetrina-filtri" role="group" aria-label="Filtra i modelli">` + FILTRI_VETRINA.map(([k, nome]) =>
    `<button type="button" class="filtro" data-filtro="${k}" aria-pressed="${k === filtro}">${nome}</button>`).join("") + `</div>
    <div id="vetrina-download"></div><div id="vetrina">`;
  for (const m of voci) {
    h += `<div class="vetrina-voce" data-tag="${t(m.tag)}"><div class="vetrina-testo">
      <div class="vetrina-titolo"><b>${t(m.nome)}</b>${m.consigliato ? `<span class="vetrina-badge">Consigliato</span>` : ""}
        ${m.compiti.map((c) => `<span class="vetrina-compito">${t(COMPITI_VETRINA[c] || c)}</span>`).join("")}</div>
      <div class="vetrina-desc">${t(m.descrizione)}</div>
      <div class="vetrina-dati"><span>${t(gb(m.byte))} su disco</span>
        <span title="${t(m.memoria_provenienza)}, con una conversazione di lunghezza normale">~${t(gib(m.memoria_gib))} in memoria</span>
        <span class="vetrina-compat ${t(m.compatibilita)}" title="${t(COMPATIBILITA_SPIEGATA[m.compatibilita])}">${t(COMPATIBILITA[m.compatibilita] || m.compatibilita)}</span></div>
      ${fontiBenchmark(m.benchmark)}</div>
      <div class="dl-catalogo" data-tag="${t(m.tag)}" data-installato="${m.installato ? 1 : 0}" data-scaricabile="${stato.catalogoScaricabile ? 1 : 0}"></div></div>`;
  }
  return h + `<div class="nota-pc" id="vetrina-vuota" hidden>Nessun modello con questo filtro.</div></div>
    <div class="nota-pc">Le descrizioni sono un giudizio: «non misurato» vuol dire che Verice non ha ancora provato quel modello. Si scaricano con Ollama, solo quando premi «Scarica».</div>`;
}
// Il filtro nasconde le righe, non le ridisegna: un download in corso non perde la sua barra.
function filtraVetrina() {
  const voci = new Map(((stato.computer || {}).vetrina || []).map((m) => [m.tag, m])), filtro = stato.filtroVetrina || "pc";
  let viste = 0;
  for (const r of document.querySelectorAll("#vetrina .vetrina-voce")) {
    r.hidden = !passaFiltro(voci.get(r.dataset.tag), filtro);
    if (!r.hidden) viste++;
  }
  const vuota = $("#vetrina-vuota"); if (vuota) vuota.hidden = viste > 0;
  for (const b of document.querySelectorAll(".vetrina-filtri .filtro")) b.setAttribute("aria-pressed", String(b.dataset.filtro === filtro));
}

// ── Esito di «Controlla aggiornamenti catalogo»: sempre un testo, uno per caso ──
function esitoCatalogo(r) {
  const data = dataGiorno(r.catalogo_del), del = data ? ` del ${data}` : "";
  const nuovi = (r.nuovi || []).length ? ` Nuovi: ${r.nuovi.slice(0, 4).join(", ")}${r.nuovi.length > 4 ? ` e altri ${r.nuovi.length - 4}` : ""}.` : "";
  const cosa = r.novita ? `Catalogo aggiornato alla versione${del || " più recente"}: ${adatti(r.adatti)}.${nuovi}`
    : `Nessuna novità: hai già la versione corrente del catalogo${data ? ` (${data})` : ""}, ${adatti(r.adatti)}.`;
  if (!r.ollama_attivo) return { caso: "ollama", testo: `${cosa} Ollama però non è attivo: aprilo per scaricare un modello.` };
  return { caso: r.novita ? "novita" : "allineato", testo: cosa };
}
function esitoIniziale(s, n) {
  const data = dataGiorno(s.catalogo_del), base = `Catalogo in uso${data ? ` del ${data}` : ""}: ${adatti(n)}.`;
  return stato.catalogoScaricabile ? { caso: "fermo", testo: base }
    : { caso: "ollama", testo: `${base} Ollama non è attivo: aprilo per scaricare un modello.` };
}
function mostraEsitoCatalogo(e) {
  const el = $("#catalogo-esito");
  if (el) { el.textContent = e.testo; el.dataset.caso = e.caso; }
}

function disegnaCatalogoOnline(s, scaricabile) {
  const el = $("#catalogo-online");
  if (!el || !s) return;
  stato.catalogoScaricabile = !!scaricabile;
  const t = (x) => esc(String(x ?? ""));
  const aggiornato = s.origine === "aggiornato";
  let h = `<div class="nota-pc">In uso: ${aggiornato ? `catalogo aggiornato il ${t(dataBreve(s.aggiornato_il))}` : "catalogo incluso in Verice"}
    (${t(s.modelli)} modelli)${s.utente ? ` + <code>catalogo_utente.json</code>${s.compiti_personalizzati.length ?
    ` (ordine personalizzato: ${t(s.compiti_personalizzati.join(", "))})` : ""}` : ""}.</div>`;
  h += (s.avvisi || []).map((a) => `<div class="avviso">⚠ ${t(a)}</div>`).join("");
  h += `<label class="interruttore"><input type="checkbox" id="consenso-online"${s.online_attivo ? " checked" : ""}>
    Consenti controllo elenco modelli online (opt-in)</label>
    <div class="nota-pc">Scarica solo elenchi pubblici di modelli. Nessun dato del PC, delle chat o dei file viene mai inviato.</div>`;
  const quanti = ((stato.computer || {}).vetrina || []).filter((m) => m.per_questo_pc).length;
  if (s.online_attivo) {
    h += `<div class="catalogo-azioni"><button class="scarica" id="catalogo-aggiorna">Controlla aggiornamenti catalogo</button>
      <span class="nota-pc">Ultimo aggiornamento: ${t(aggiornato ? dataBreve(s.aggiornato_il) : "mai (in uso il catalogo incluso)")}</span></div>
      <div id="catalogo-esito" class="nota-pc" role="status"></div>`;
  }
  h += htmlVetrina();
  if (s.online_attivo) {
    h += `<form id="cerca-hf" class="catalogo-azioni"><input id="cerca-hf-q" maxlength="80" autocomplete="off"
        placeholder="Cerca nuovi modelli (Hugging Face GGUF)" aria-label="Cerca nuovi modelli (Hugging Face GGUF)">
        <button class="scarica" type="submit">Cerca</button></form>
      <div id="ricerche-rapide" class="catalogo-azioni"><span class="nota-pc">Prova con:</span>
        ${((stato.computer || {}).ricerche_rapide || []).map((q) => `<button type="button" class="filtro" data-q="${t(q)}">${t(q)}</button>`).join("")}</div>
      <div id="cerca-hf-risultati"></div>`;
  }
  el.innerHTML = h;
  document.querySelectorAll(".vetrina-filtri .filtro").forEach((b) => {
    b.onclick = () => { stato.filtroVetrina = b.dataset.filtro; filtraVetrina(); disegnaDownloadCatalogo(); };
  });
  filtraVetrina(); disegnaDownloadCatalogo();
  mostraEsitoCatalogo(stato.catalogoEsito || esitoIniziale(s, quanti));
  $("#consenso-online").onchange = async (e) => {
    const box = e.target; box.disabled = true;
    try {
      await api("/api/impostazioni", { method: "PATCH", body: JSON.stringify({ aggiornamenti_catalogo_attivi: box.checked }) });
      if (!box.checked) { stato.ricercaHF = null; stato.catalogoEsito = null; }
      disegnaCatalogoOnline(await api("/api/catalogo/stato"), stato.catalogoScaricabile);
    } catch (err) {
      box.checked = !box.checked; box.disabled = false;
      $("#nota").textContent = "Impostazione non salvata: " + err.message;
    }
  };
  if (!s.online_attivo) return;
  $("#catalogo-aggiorna").onclick = async (e) => {
    const b = e.target; b.disabled = true; mostraEsitoCatalogo({ caso: "attesa", testo: "Controllo l'elenco pubblico…" });
    try {
      stato.catalogoEsito = esitoCatalogo(await api("/api/catalogo/aggiorna", { method: "POST" }));
      mostraEsitoCatalogo(stato.catalogoEsito);
      await caricaComputer();              // consigli e vetrina col catalogo nuovo
    } catch (err) {
      const data = dataGiorno(s.catalogo_del);
      stato.catalogoEsito = { caso: "errore", testo: `Elenco pubblico non raggiunto: controlla la connessione o il proxy. ` +
        `Continuo con il catalogo locale${data ? ` del ${data}` : ""}: ${adatti(quanti)}. Dettaglio: ${err.message}` };
      mostraEsitoCatalogo(stato.catalogoEsito);
    }
    b.disabled = false;
  };
  const chip = $("#ricerche-rapide"), campo = $("#cerca-hf-q");
  const mostraChip = () => { chip.hidden = !!campo.value.trim(); };
  campo.oninput = mostraChip;
  chip.querySelectorAll("button").forEach((b) => { b.onclick = () => { campo.value = b.dataset.q; $("#cerca-hf").requestSubmit(); }; });
  $("#cerca-hf").onsubmit = async (e) => {
    e.preventDefault();
    const q = campo.value.trim();
    mostraChip();
    if (!q) return;
    const out = $("#cerca-hf-risultati"); out.textContent = "Cerco su Hugging Face…";
    try { stato.ricercaHF = await api("/api/catalogo/cerca?q=" + encodeURIComponent(q)); }
    catch (err) { stato.ricercaHF = null; out.textContent = err.message; return; }
    disegnaRicercaHF();
  };
  if (stato.ricercaHF) { campo.value = stato.ricercaHF.q; mostraChip(); disegnaRicercaHF(); }
}
function disegnaRicercaHF() {
  const out = $("#cerca-hf-risultati"), r = stato.ricercaHF;
  if (!out || !r) return;
  const t = (x) => esc(String(x ?? ""));
  if (!r.risultati.length) { out.innerHTML = `<div class="nota-pc">Nessun modello GGUF da chat trovato per «${t(r.q)}».</div>`; return; }
  let h = `<table><tr><th>Modello</th><th>Taglia</th><th>Dove gira (8k)</th><th></th><th></th></tr>`;
  for (const m of r.risultati) {
    h += `<tr title="${t((m.memoria_gib != null ? m.memoria_gib + " GiB, " : "") + m.memoria_provenienza)}"><td>${t(m.repo)}
      <div class="nota-pc"><code>${t(m.tag)}</code>${m.download != null ? ` · ${t(m.download.toLocaleString("it-IT"))} download` : ""}</div></td>
      <td>${m.taglia_b ? t(m.taglia_b) + "B" : "?"}${m.byte_stimati ? ` · ~${t(gb(m.byte_stimati))}` : ""}</td>
      <td><span class="badge-dove ${t(m.dove)}">${t(BADGE_DOVE[m.dove] || m.dove)}</span></td>
      <td><button class="scarica copia-tag" data-tag="${t(m.tag)}">Copia</button></td>
      <td class="dl-catalogo" data-tag="${t(m.tag)}" data-scaricabile="${stato.catalogoScaricabile ? 1 : 0}"></td></tr>`;
  }
  out.innerHTML = h + `</table><div class="nota-pc">Stima fatta su questo computer dalla taglia nel nome e dalla quantizzazione
    dei file (non misurata). «Scarica» lo fa Ollama da huggingface.co, solo quando lo premi.</div>`;
  out.querySelectorAll("button.copia-tag").forEach((b) => {
    b.onclick = async () => {
      const ok = await copiaTesto(b.dataset.tag);
      b.textContent = ok ? "✓ Copiato" : "Non copiato"; b.classList.toggle("fatto", ok);
      clearTimeout(b._timer); b._timer = setTimeout(() => { b.textContent = "Copia"; b.classList.remove("fatto"); }, 1500);
    };
  });
  disegnaDownloadCatalogo();
}

// Ultima colonna della vetrina e dei risultati Hugging Face: download in corso (barra aggiornata sul posto),
// «Installato» se Ollama ha già quel modello (confronto senza maiuscole), altrimenti «Scarica».
function rigaDownload(d) {
  const riga = nodo("div", "dl-riga"); riga.dataset.download = d.modello;
  const numeri = nodo("div", "dl-numeri");
  numeri.append(nodo("span", "dl-perc", testoPercentuale(d)), bottone("Annulla", annullaDownload, true));
  riga.append(barraDownload(d), statoDownload(d), numeri);
  return riga;
}
function disegnaDownloadCatalogo() {
  // Un download senza una riga visibile (ripreso dopo un reload da una ricerca, o nascosto dal filtro)
  // compare sopra la vetrina: altrimenti i pulsanti sarebbero spenti senza dire perché.
  const altrove = $("#vetrina-download"), in_corso = stato.download && stato.download.corre ? stato.download : null;
  if (altrove) {
    altrove.innerHTML = "";
    const visibile = in_corso && [...document.querySelectorAll(".dl-catalogo")].some((x) => x.dataset.tag === in_corso.modello
      && !(x.closest(".vetrina-voce") || {}).hidden);
    if (in_corso && !visibile) {
      altrove.append(nodo("div", "nota-pc", `Sto scaricando ${etichettaModello(in_corso.modello, modelliInstallati())}`), rigaDownload(in_corso));
    }
  }
  for (const td of document.querySelectorAll(".dl-catalogo")) {
    td.innerHTML = "";
    const tag = td.dataset.tag, d = stato.download;
    if (d && d.modello === tag && d.corre) {
      td.appendChild(rigaDownload(d));
    } else if (eInstallato(tag) || td.dataset.installato === "1") {
      const b = nodo("span", "installato", "Installato");
      b.title = "Già scaricato: lo trovi fra i modelli di Ollama";
      td.appendChild(b);
    } else if (td.dataset.scaricabile !== "1") {
      td.appendChild(nodo("span", "nota-pc", "serve Ollama"));
    } else {
      if (d && d.modello === tag && (d.errore || d.annullato)) td.appendChild(nodo("div", "nota-pc", d.errore || "annullato"));
      const b = bottone("Scarica", () => scaricaModello(tag), true);
      b.disabled = !!(d && d.corre);
      td.appendChild(b);
    }
  }
}
// ── Memoria dei modelli (solo Ollama): pill «Libera memoria» e sezione del pannello ──
const INATTIVITA = [["2m", "2 minuti"], ["5m", "5 minuti"], ["10m", "10 minuti"], ["-1", "Mai"]];
function keepAlive() {
  const v = localStorage.getItem("verice.keep_alive");
  return INATTIVITA.some(([k]) => k === v) ? v : undefined;      // undefined = il default della macchina
}
async function aggiornaMemoria() {
  try { stato.memoria = await api("/api/modelli/in_memoria"); } catch (e) { stato.memoria = null; }
  disegnaMemoria();
}
function disegnaMemoria() {
  const chip = $("#chip-memoria"), m = stato.memoria, caricati = m ? m.modelli : [];
  if (!chip.dataset.liberata) {
    chip.hidden = !caricati.length;
    chip.disabled = false;
    // Standard: parole semplici. Avanzata: quali modelli e quanto occupano (nel titolo e nel pannello).
    chip.textContent = stato.avanzata && caricati.length ? `In memoria: ${caricati.length === 1 ? etichettaModello(caricati[0].nome, modelliInstallati()) : caricati.length + " modelli"} · Libera`
      : "In memoria · Libera";
    chip.title = stato.avanzata ? caricati.map((x) => `${x.nome}: ${gib(x.size_gib)} (sulla GPU ${gib(x.size_vram_gib)})`).join("\n") + "\nClic per liberare la memoria"
      : "Il modello resta pronto in memoria per rispondere subito. Clic per liberarla, se serve ad altri programmi.";
  }
  const el = $("#memoria-pc");
  if (!el) return;
  const t = (x) => esc(String(x ?? ""));
  if (!m) { el.innerHTML = `<div class="nota-pc">Stato della memoria non disponibile.</div>`; return; }
  let h = "";
  if (!m.gestibile) h += `<div class="nota-pc">Con LM Studio o llama.cpp la memoria si libera dal loro programma: Verice la gestisce solo con Ollama.</div>`;
  else if (!caricati.length) h += `<div class="nota-pc">Nessun modello caricato in memoria adesso.</div>`;
  else {
    h += `<table><tr><th>Modello</th><th>Memoria</th><th>Sulla GPU</th><th>Si libera tra</th><th></th></tr>`;
    for (const x of caricati) {
      const tra = x.secondi_rimasti == null ? "?" : x.secondi_rimasti > 30 * 24 * 3600 ? "mai" : x.secondi_rimasti <= 0 ? "a breve" :
        x.secondi_rimasti < 90 ? `${x.secondi_rimasti} s` : `${Math.round(x.secondi_rimasti / 60)} min`;
      h += `<tr><td>${t(x.nome)}</td><td>${gib(x.size_gib)}</td><td>${gib(x.size_vram_gib)}</td><td>${t(tra)}</td>
        <td><button class="scarica" data-libera="${t(x.nome)}" data-url="${t(x.motore_url)}">Libera</button></td></tr>`;
    }
    h += "</table>";
  }
  const scelto = keepAlive() || m.keep_alive_predefinito;
  h += `<div class="memoria-pc">${caricati.length > 1 ? `<button class="scarica" data-libera="">Libera tutti</button>` : ""}
    <label>Libera la memoria dopo <select id="inattivita">${INATTIVITA.map(([k, n]) =>
      `<option value="${k}"${k === scelto ? " selected" : ""}>${n}${k === m.keep_alive_predefinito ? " (consigliato qui)" : ""}</option>`).join("")}</select> di inattività</label></div>
    <div class="nota-pc">Vale dalla prossima risposta. Alla chiusura di Verice i modelli usati si liberano da soli; quando Verice passa a un modello che non entra insieme a quello caricato, libera prima il vecchio e lo dice nella riga di avanzamento.</div>`;
  el.innerHTML = h;
  el.querySelectorAll("button[data-libera]").forEach((b) => { b.onclick = () => liberaMemoria(b.dataset.libera || null, b.dataset.url || null, b); });
  $("#inattivita").onchange = (e) => {
    if (e.target.value === m.keep_alive_predefinito) localStorage.removeItem("verice.keep_alive");
    else localStorage.setItem("verice.keep_alive", e.target.value);
  };
}
async function liberaMemoria(modello, url, bottone) {
  if (bottone) bottone.disabled = true;
  const chip = $("#chip-memoria");
  try {
    const r = await api("/api/modelli/scarica_memoria", { method: "POST", body: JSON.stringify({ modello, motore_url: url }) });
    if (!modello && r.scaricati.length && !r.errori.length) {
      chip.dataset.liberata = "1"; chip.hidden = false; chip.disabled = true; chip.textContent = "✓ Memoria liberata";
      chip.title = "";
      setTimeout(() => { delete chip.dataset.liberata; disegnaMemoria(); }, 4000);
    } else if (r.errori.length) {
      $("#nota").textContent = "Memoria non liberata: " + r.errori.map((e) => `${e.modello} (${e.motivo})`).join(", ");
    }
  } catch (e) { $("#nota").textContent = "Memoria non liberata: " + e.message; }
  await aggiornaMemoria();
}
$("#chip-memoria").onclick = () => liberaMemoria(null, null, null);
// Un modello si libera da solo allo scadere dell'inattività: ogni 30 s si ricontrolla (pagina visibile).
setInterval(() => { if (!document.hidden) aggiornaMemoria(); }, 30000);

$("#chip-pc").onclick = () => {
  const el = $("#computer"), aperto = el.style.display === "block";
  el.style.display = aperto ? "none" : "block";
  if (!aperto) {
    if (stato.guidaAperta) { stato.guidaAperta = false; disegnaGuida(); }
    caricaComputer();
  }
};
for (const b of document.querySelectorAll("#tema button")) b.onclick = () => impostaTema(b.dataset.tema);
applicaTema();
document.body.classList.toggle("avanzata", stato.avanzata);
$("#avanzata").checked = stato.avanzata;
if (new URLSearchParams(location.search).has("computer")) { impostaAvanzata(true); $("#chip-pc").click(); }
disegnaModi(); impostaModo("chat"); mostra();
caricaStato().catch((e) => { $("#nota").textContent = "Errore nel contattare il server: " + e.message; });
aggiornaMemoria();
caricaVestiti().catch((e) => { $("#nota").textContent = "Vestiti non caricati: " + e.message; });
caricaElenco();
// Docker o un modello possono cambiare mentre l'app è aperta: si ricontrolla quando si torna sulla pagina.
window.addEventListener("focus", () => {
  caricaVestiti().catch(() => {});
  aggiornaMemoria();
  // Ollama acceso o un modello scaricato da fuori mentre la pagina era in secondo piano.
  if (stato.avvio && stato.avvio.caso !== "pronto" && !(stato.download && stato.download.corre)) caricaStato().catch(() => {});
});

// ── Sessione della pagina: con la finestra dedicata, chiuderla chiude anche Verice ──
// Ogni pagina si registra con un identificativo casuale al caricamento (e al ritorno dalla cache del browser);
// su «pagehide» lo manda con sendBeacon, che parte anche mentre la finestra si chiude. È il server a decidere:
// spegne solo se ha aperto lui la finestra e, dopo qualche secondo di grazia, nessuna pagina si è registrata
// di nuovo (un ricaricamento o un'altra vista lo annullano).
const PAGINA = (crypto.randomUUID ? crypto.randomUUID() : `p-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`);
function registraPagina() {
  api("/api/sessione/attiva", { method: "POST", body: JSON.stringify({ id: PAGINA }) }).catch(() => {});
}
window.addEventListener("pagehide", () => {
  try { navigator.sendBeacon("/api/sessione/chiusura", JSON.stringify({ id: PAGINA })); } catch { /* pagina già chiusa */ }
});
window.addEventListener("pageshow", (e) => { if (e.persisted) registraPagina(); });
registraPagina();
