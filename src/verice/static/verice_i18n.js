// Verice v0.3: Bilingual runtime localization (EN default + IT parity, zero external resources).
(function (global) {
  "use strict";

  const FALLBACK = {
    en: {
      new_conversation: "＋ New conversation",
      local_only_badge: "Local only",
      local_privacy_prefix: "🔒 100% local: models, documents & SQLite evidence stay on this machine in ",
      your_computer: "🖥 Your computer",
      advanced_mode: "Advanced mode",
      advanced_short: "Advanced",
      guide_btn: "? Guide",
      inspector_btn: "📑 Inspector",
      audit_btn: "✓ Audit",
      inspector_title: "Source & Evidence Inspector",
      inspector_tab_source: "Evidence",
      inspector_tab_audit: "Audit & Cross-Check",
      inspector_empty: "Click any citation badge ([S12], [T1:r4], [F3]) in an answer or audit card to inspect the exact PDF page highlight, spreadsheet row, or scan receipt.",
      inspector_no_project: "Select or create a Project in the left sidebar to compile documents into epistemic.sqlite, inspect evidence spans, run falsification audits, and export workpapers.",
      send: "Send",
      stop: "Stop",
      reasoning: "Reasoning",
      attach_title: "Attach a file (PDF, DOCX, XLSX, CSV, text, code, scan log) or, in Chat, an image (PNG, JPEG, WEBP)",
      placeholder_chat: "Ask a verified question or message…  (Enter to send, Shift+Enter for newline)",
      theme_system: "System",
      theme_light: "Light",
      theme_dark: "Dark",
      verdict_conflict: "Confirmed Conflict",
      verdict_unknown: "Coverage Unknown",
      verdict_verified: "Verified",
      ledger_confirm: "✓ Confirm conflict",
      ledger_dismiss: "✕ Dismiss false alarm",
      ledger_saved_confirm: "Pinned to Project Ledger as confirmed conflict",
      ledger_saved_dismiss: "Dismissed in Project Ledger (false alarm suppressed)",
      export_xlsx: "⬇ .xlsx Workpaper",
      export_docx: "⬇ .docx Report",
      export_md: "⬇ .md",
      coverage_receipt: "Coverage Receipt",
      run_local_ocr: "Run Local OCR",
      superseded_badge: "Superseded Revision",
      active_badge: "Active",
      audit_placeholder: "Paste a draft report, vendor response, policy checklist, or Markdown table to cross-check claim-by-claim against the active Project corpus…",
      audit_det_only: "Deterministic invariants only (0 LLM calls, instant)",
      audit_run: "Run Falsification Audit",
      audit_running: "Auditing claims…",
      audit_unchecked: "claim(s) of the draft were NOT checked",
      audit_engine_stopped: "The engine stopped before the end of the audit",
      audit_not_checkable: "sentence(s) skipped: nothing this check can verify",
      coverage_gaps: "coverage gap(s): part of the content was not read",
      sql_title: "Read-Only SQL Explorer",
      sql_run: "Run SELECT",
      xrefs_title: "Linked Waivers & Cross-References",
      packs_btn: "Packs",
      packs_title: "Packs",
      packs_intro: "Chat, Projects and Documents are always on. Switch on only what you need: a pack that is off disappears from the page, but its conversations stay and can be read.",
      pack_sicurezza: "Security",
      pack_sicurezza_desc: "looks for security problems in code, configurations and scanner reports. It can miss problems or report some that do not exist. Use it only on systems you own or are authorised to test.",
      packs_first: "Choose what this Verice is for. Chat, Projects and Documents are always on; the optional packs can be changed at any time.",
      packs_choose: "Choose packs",
      packs_keep: "Keep everything on",
      packs_readonly: "Read only: this conversation belongs to a tool of a pack that is off. Switch the pack on to continue it. Pack:",
      packs_turn_on: "Switch on",
      packs_error: "Packs not changed:",
      close: "Close",
    },
    it: {
      new_conversation: "＋ Nuova conversazione",
      local_only_badge: "Solo locale",
      local_privacy_prefix: "🔒 Tutto resta su questo computer: modelli locali, conversazioni salvate in ",
      your_computer: "🖥 Il tuo computer",
      advanced_mode: "Modalità avanzata",
      advanced_short: "avanzata",
      guide_btn: "? Guida",
      inspector_btn: "📑 Fonti",
      audit_btn: "✓ Audit",
      inspector_title: "Ispettore Fonti ed Evidenze",
      inspector_tab_source: "Evidenza",
      inspector_tab_audit: "Audit e Verifica",
      inspector_empty: "Clicca su qualsiasi citazione ([S12], [T1:r4], [F3]) in una risposta o scheda di audit per aprire la pagina PDF evidenziata, la riga del foglio di calcolo o la ricevuta dello scanner.",
      inspector_no_project: "Seleziona o crea un Progetto nella barra a sinistra per compilare i documenti in epistemic.sqlite, ispezionare le fonti, eseguire audit di falsificazione ed esportare carte di lavoro.",
      send: "Invia",
      stop: "Ferma",
      reasoning: "Ragionamento",
      attach_title: "Allega un file (testo, codice, log, CSV, PDF, DOCX, XLSX) o, in Chat, un'immagine (PNG, JPEG, WEBP)",
      placeholder_chat: "Scrivi un messaggio…  (Invio per inviare, Maiusc+Invio per andare a capo)",
      theme_system: "Sistema",
      theme_light: "Chiaro",
      theme_dark: "Scuro",
      verdict_conflict: "Conflitto Confermato",
      verdict_unknown: "Copertura Ignota",
      verdict_verified: "Verificato",
      ledger_confirm: "✓ Conferma conflitto",
      ledger_dismiss: "✕ Scarta falso allarme",
      ledger_saved_confirm: "Salvato nel Registro del Progetto come conflitto confermato",
      ledger_saved_dismiss: "Scartato nel Registro del Progetto (falso allarme soppresso)",
      export_xlsx: "⬇ Carta .xlsx",
      export_docx: "⬇ Rapporto .docx",
      export_md: "⬇ .md",
      coverage_receipt: "Ricevuta di Copertura",
      run_local_ocr: "Esegui OCR Locale",
      superseded_badge: "Revisione Superata",
      active_badge: "In vigore",
      audit_placeholder: "Incolla una bozza di rapporto, questionario fornitore, checklist di conformità o tabella Markdown da verificare affermazione per affermazione contro il Progetto…",
      audit_det_only: "Solo invarianti deterministici (0 chiamate LLM, istantaneo)",
      audit_run: "Avvia Audit di Falsificazione",
      audit_running: "Verifica affermazioni…",
      audit_unchecked: "affermazioni della bozza NON controllate",
      audit_engine_stopped: "Il motore si è fermato prima della fine del controllo",
      audit_not_checkable: "frasi saltate: niente che questo controllo possa verificare",
      coverage_gaps: "lacune di copertura: parte del contenuto non è stata letta",
      sql_title: "Esploratore SQL Sola Lettura",
      sql_run: "Esegui SELECT",
      xrefs_title: "Deroghe e Riferimenti Collegati",
      packs_btn: "Pacchetti",
      packs_title: "Pacchetti",
      packs_intro: "Chat, Progetti e Documenti sono sempre accesi. Accendi solo ciò che ti serve: un pacchetto spento sparisce dalla pagina, ma le sue conversazioni restano e si possono leggere.",
      pack_sicurezza: "Sicurezza",
      pack_sicurezza_desc: "cerca problemi di sicurezza in codice, configurazioni e report di altri strumenti. Può non vederne o segnalarne di inesistenti. Usalo solo su sistemi tuoi o con un'autorizzazione.",
      packs_first: "Scegli a che cosa ti serve Verice. Chat, Progetti e Documenti sono sempre accesi; i pacchetti facoltativi si cambiano quando vuoi.",
      packs_choose: "Scegli i pacchetti",
      packs_keep: "Tieni tutto acceso",
      packs_readonly: "Sola lettura: questa conversazione è di uno strumento di un pacchetto spento. Per continuarla accendi il pacchetto. Pacchetto:",
      packs_turn_on: "Accendi",
      packs_error: "Pacchetti non cambiati:",
      close: "Chiudi",
    },
  };

  let currentLocale = "it";
  let serverStrings = {};
  let apiFn = null;
  let initialized = false;
  let userOverrodeInit = false;
  const listeners = [];

  function getLocale() {
    return currentLocale;
  }

  function isReady() {
    return initialized;
  }

  function t(key, fallbackText) {
    const srv = (serverStrings[currentLocale] || {})[key];
    if (typeof srv === "string" && srv) return srv;
    const loc = (FALLBACK[currentLocale] || FALLBACK.en)[key];
    if (typeof loc === "string") return loc;
    return fallbackText !== undefined ? fallbackText : key;
  }

  function applyDOM() {
    document.documentElement.lang = currentLocale;
    for (const b of document.querySelectorAll("#lang-switch button[data-lang]")) {
      b.setAttribute("aria-pressed", b.dataset.lang === currentLocale ? "true" : "false");
    }
    for (const el of document.querySelectorAll("[data-i18n]")) {
      const k = el.dataset.i18n;
      if (k) el.textContent = t(k, el.textContent);
    }
    for (const el of document.querySelectorAll("[data-i18n-title]")) {
      const k = el.dataset.i18nTitle;
      if (k) el.title = t(k, el.title);
    }
    for (const el of document.querySelectorAll("[data-i18n-placeholder]")) {
      const k = el.dataset.i18nPlaceholder;
      if (k && !el.disabled) el.placeholder = t(k, el.placeholder);
    }
    const advLbl = document.getElementById("avanzata-lbl");
    if (advLbl) {
      advLbl.innerHTML = currentLocale === "en"
        ? '<span class="lungo">Advanced </span>mode'
        : '<span class="lungo">Modalità </span>avanzata';
    }
    for (const fn of listeners) {
      try { fn(currentLocale); } catch { /* listener isolation */ }
    }
  }

  async function setLocale(nextLocale, persist = true) {
    userOverrodeInit = true;
    const norm = nextLocale === "it" ? "it" : "en";
    currentLocale = norm;
    applyDOM();
    if (persist && apiFn) {
      try {
        await apiFn("/api/impostazioni", {
          method: "PATCH",
          body: JSON.stringify({ locale: norm }),
        });
        const bundle = await apiFn(`/api/i18n?locale=${encodeURIComponent(norm)}`);
        if (bundle && bundle.strings) {
          serverStrings[norm] = bundle.strings;
          if (currentLocale === norm) applyDOM();
        }
      } catch {
        // Keep optimistic UI switch even if settings write fails transiently
      }
    }
    return currentLocale;
  }

  async function init(opts = {}) {
    apiFn = opts.api || null;
    if (typeof opts.onChange === "function") listeners.push(opts.onChange);
    for (const b of document.querySelectorAll("#lang-switch button[data-lang]")) {
      b.onclick = () => setLocale(b.dataset.lang, true);
    }
    if (apiFn) {
      try {
        const bundle = await apiFn("/api/i18n");
        if (!userOverrodeInit && bundle && (bundle.locale === "en" || bundle.locale === "it")) {
          currentLocale = bundle.locale;
          if (bundle.strings) serverStrings[currentLocale] = bundle.strings;
        }
      } catch {
        // Keep initial DOM language on offline boot error
      }
    }
    initialized = true;
    applyDOM();
    return currentLocale;
  }

  function onChange(fn) {
    if (typeof fn === "function") listeners.push(fn);
  }

  global.VericeI18n = { getLocale, isReady, t, applyDOM, setLocale, init, onChange };
})(window);
