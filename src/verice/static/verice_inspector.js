// Verice v0.3: Split-Pane Source & Evidence Inspector + Falsification Audit & Workpaper Export.
// Zero external dependencies or remote assets. Strictly XSS-safe DOM construction.
(function (global) {
  "use strict";

  const { esc } = global.VericeMarkdown || {
    esc: (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
  };
  const tr = (k, fb) => (global.VericeI18n ? global.VericeI18n.t(k, fb) : (fb || k));

  let apiFn = null;
  let notifyFn = null;
  let getModelChoiceFn = null;
  let activePid = null;
  let activeTab = "source";
  let lastSpanId = null;
  let projectStatus = null;
  let auditDraft = "";
  let auditDetOnly = false;
  let auditResults = [];
  let auditSummary = null;
  let auditFound = 0;
  let auditAbort = null;
  let activeBlobUrl = null;

  function pane() { return document.getElementById("inspector-pane"); }
  function isOpen() { const p = pane(); return !!(p && !p.hidden); }

  function revokePdfBlob() {
    if (activeBlobUrl) {
      try { URL.revokeObjectURL(activeBlobUrl); } catch { /* ignore */ }
      activeBlobUrl = null;
    }
  }

  function updateHeaderButtons() {
    const ib = document.getElementById("inspector-btn");
    const ab = document.getElementById("audit-btn");
    const open = isOpen();
    if (ib) {
      ib.classList.toggle("on", open && activeTab === "source");
      ib.setAttribute("aria-expanded", String(open && activeTab === "source"));
    }
    if (ab) {
      ab.classList.toggle("on", open && activeTab === "audit");
      ab.setAttribute("aria-expanded", String(open && activeTab === "audit"));
    }
  }

  async function refreshProjectStatus() {
    if (!activePid || !apiFn) { projectStatus = null; return null; }
    try {
      projectStatus = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/status`);
    } catch {
      projectStatus = null;
    }
    return projectStatus;
  }

  function openPane(tab = "source") {
    const p = pane();
    if (!p) return;
    activeTab = tab === "audit" ? "audit" : "source";
    p.hidden = false;
    document.body.classList.add("con-ispettore");
    updateHeaderButtons();
    renderShell();
  }

  function close() {
    const p = pane();
    if (!p || p.hidden) return;
    revokePdfBlob();
    p.hidden = true;
    document.body.classList.remove("con-ispettore");
    updateHeaderButtons();
  }

  function toggle(tab = "source") {
    if (isOpen() && activeTab === tab) close();
    else openPane(tab);
  }

  function setProject(pid) {
    const next = pid || null;
    if (next !== activePid) {
      activePid = next;
      projectStatus = null;
      lastSpanId = null;
      auditResults = [];
      auditSummary = null;
      auditFound = 0;
      revokePdfBlob();
      if (activePid) refreshProjectStatus().then(() => { if (isOpen()) renderShell(); });
      else if (isOpen()) renderShell();
    }
  }

  function renderCorpusSummaryBar() {
    if (!projectStatus || !projectStatus.summary) return "";
    const s = projectStatus.summary;
    const parts = [
      `${s.active_documents || 0} docs`,
      s.superseded_documents ? `${s.superseded_documents} superseded` : "",
      s.tables ? `${s.tables} tbl (${s.materialized_rows || 0} rows)` : "",
      `${s.spans || 0} spans`,
      s.coverage_gaps_unresolved ? `⚠ ${s.coverage_gaps_unresolved} gaps` : "",
    ].filter(Boolean);
    return `<div class="isp-corpus-bar">${esc(parts.join(" · "))}</div>`;
  }

  function renderShell() {
    const p = pane();
    if (!p || p.hidden) return;
    p.innerHTML = `
      <div class="isp-testa">
        <div class="isp-titolo-riga">
          <strong class="isp-titolo">${esc(tr("inspector_title", "Source & Evidence Inspector"))}</strong>
          <button type="button" class="isp-chiudi" id="isp-close-btn" aria-label="Close">×</button>
        </div>
        <div class="isp-tabs" role="tablist">
          <button type="button" role="tab" class="isp-tab${activeTab === "source" ? " on" : ""}" data-isp-tab="source" aria-selected="${activeTab === "source"}">${esc(tr("inspector_tab_source", "Evidence"))}</button>
          <button type="button" role="tab" class="isp-tab${activeTab === "audit" ? " on" : ""}" data-isp-tab="audit" aria-selected="${activeTab === "audit"}">${esc(tr("inspector_tab_audit", "Audit & Cross-Check"))}</button>
        </div>
        ${renderCorpusSummaryBar()}
      </div>
      <div class="isp-corpo" id="isp-body"></div>
    `;
    p.querySelector("#isp-close-btn").onclick = close;
    p.querySelectorAll("[data-isp-tab]").forEach((btn) => {
      btn.onclick = () => {
        activeTab = btn.dataset.ispTab;
        updateHeaderButtons();
        renderShell();
      };
    });

    const body = p.querySelector("#isp-body");
    if (!activePid) {
      body.innerHTML = `<div class="isp-vuoto">${esc(tr("inspector_no_project"))}</div>`;
      return;
    }
    if (activeTab === "source") {
      if (lastSpanId) loadAndRenderSpan(lastSpanId, body);
      else renderSourceOverview(body);
    } else {
      renderAuditTab(body);
    }
  }

  const isScannedGap = (g) => g.gap_type === "scanned_page_unocred";

  // What was not read, with the names of the files that could not be opened at all.
  function gapTextHtml(gaps) {
    const unreadable = gaps.filter((g) => g.gap_type === "unreadable_file");
    const names = unreadable.slice(0, 5).map((g) => `<div>${esc(g.detail || g.filename || "")}</div>`).join("");
    const more = unreadable.length > 5 ? `<div>… +${unreadable.length - 5}</div>` : "";
    return `<div class="isp-gap-testo">⚠ ${gaps.length} ${esc(tr("coverage_gaps", "coverage gap(s): part of the content was not read"))}${names}${more}</div>`;
  }

  async function renderSourceOverview(container) {
    if (!projectStatus) await refreshProjectStatus();
    if (!container.isConnected) return;
    let html = `<div class="isp-vuoto">${esc(tr("inspector_empty"))}</div>`;
    const tables = (projectStatus && projectStatus.tables) || [];
    const gaps = ((projectStatus && projectStatus.coverage_gaps) || []).filter((g) => !g.resolved_by_ocr);

    if (gaps.length) {
      html += `<div class="isp-gap-box">
        ${gapTextHtml(gaps)}
        ${gaps.some(isScannedGap) ? `<button type="button" class="bottone secondario isp-ocr-btn" id="isp-overview-ocr">${esc(tr("run_local_ocr", "Run Local OCR"))}</button>` : ""}
      </div>`;
    }
    if (tables.length) {
      html += `<div class="isp-sezione"><div class="isp-sez-titolo">Materialized SQLite Tables</div>`;
      for (const tb of tables) {
        const tid = tb.table_id;
        const rowCnt = tb.loaded_rows ?? tb.total_rows ?? 0;
        const sheet = tb.sheet_or_section || tb.title || "";
        html += `<button type="button" class="isp-tbl-link" data-open-table="${esc(tid)}">
          <span class="cit-badge">[${esc(tid)}:r1]</span>
          <span>${esc(tb.filename)}${sheet ? " · " + esc(sheet) : ""} (${esc(String(rowCnt))} rows)</span>
        </button>`;
      }
      html += `</div>`;
      const firstSqlTbl = tables[0].sql_table_name || `tbl_${String(tables[0].table_id || "t1").toLowerCase()}`;
      html += buildSqlExplorerHtml(`SELECT * FROM "${firstSqlTbl}" LIMIT 15`);
    }
    container.innerHTML = html;
    bindSqlExplorer(container);
    container.querySelectorAll("[data-open-table]").forEach((b) => {
      b.onclick = () => openSpan(`${b.dataset.openTable}:r1`);
    });
    const ocrBtn = container.querySelector("#isp-overview-ocr");
    if (ocrBtn) ocrBtn.onclick = () => triggerLocalOcr(ocrBtn);
  }

  function buildSqlExplorerHtml(defaultSql) {
    return `<details class="isp-sql-box" open>
      <summary>${esc(tr("sql_title", "Read-Only SQL Explorer"))}</summary>
      <textarea class="isp-sql-input" rows="2" spellcheck="false">${esc(defaultSql || "SELECT span_id, span_kind FROM spans LIMIT 10")}</textarea>
      <div class="isp-sql-azioni">
        <button type="button" class="bottone secondario isp-sql-run">${esc(tr("sql_run", "Run SELECT"))}</button>
      </div>
      <div class="isp-sql-out"></div>
    </details>`;
  }

  function bindSqlExplorer(container) {
    const btn = container.querySelector(".isp-sql-run");
    if (!btn || !activePid) return;
    btn.onclick = async () => {
      const sql = container.querySelector(".isp-sql-input").value.trim();
      const out = container.querySelector(".isp-sql-out");
      if (!sql) return;
      btn.disabled = true;
      out.textContent = "…";
      try {
        const res = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/sql`, {
          method: "POST",
          body: JSON.stringify({ sql, max_rows: 50 }),
        });
        const cols = res.columns || [];
        const rows = res.rows || [];
        if (!rows.length) {
          out.innerHTML = `<div class="nota-pc">0 rows (${esc(String(res.elapsed_ms || 0))} ms)</div>`;
        } else {
          let tbl = `<div class="isp-tabella-scroll"><table class="isp-tabella"><thead><tr>` +
            cols.map((c) => `<th>${esc(c)}</th>`).join("") + `</tr></thead><tbody>`;
          for (const r of rows) {
            tbl += `<tr>` + cols.map((c) => `<td>${esc(r[c] ?? "")}</td>`).join("") + `</tr>`;
          }
          tbl += `</tbody></table></div>`;
          out.innerHTML = tbl;
        }
      } catch (e) {
        out.innerHTML = `<div class="errore">${esc(e.message)}</div>`;
      } finally {
        btn.disabled = false;
      }
    };
  }

  async function openSpan(spanId, pidOverride = null) {
    if (pidOverride && pidOverride !== activePid) activePid = pidOverride;
    if (!activePid) {
      openPane("source");
      return;
    }
    lastSpanId = String(spanId || "").trim().replace(/^\[|\]$/g, "");
    openPane("source");
  }

  async function loadAndRenderSpan(rawSpanId, container) {
    revokePdfBlob();
    container.innerHTML = `<div class="isp-carica">Loading [${esc(rawSpanId)}]…</div>`;
    const tblMatch = rawSpanId.match(/^(T\d+)(?::r(\d+))?$/i);

    try {
      if (tblMatch) {
        const tableId = tblMatch[1].toUpperCase();
        const focusRow = tblMatch[2] ? parseInt(tblMatch[2], 10) : 1;
        const qs = `?row=${encodeURIComponent(focusRow)}&radius=20`;
        const tInfo = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/table/${encodeURIComponent(tableId)}${qs}`);
        if (!container.isConnected) return;
        renderTableEvidence(container, tInfo, tableId, focusRow);
        return;
      }

      const info = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/span/${encodeURIComponent(rawSpanId)}`);
      if (!container.isConnected) return;
      await renderSpanEvidence(container, info);
    } catch (e) {
      if (container.isConnected) {
        container.innerHTML = `<div class="errore">[${esc(rawSpanId)}]: ${esc(e.message)}</div>`;
      }
    }
  }

  function renderRevisionBadge(isSuperseded, revLabel) {
    const cls = isSuperseded ? "isp-rev-badge superato" : "isp-rev-badge attivo";
    const lbl = isSuperseded ? tr("superseded_badge", "Superseded Revision") : tr("active_badge", "Active");
    return `<span class="${cls}">${esc(lbl)}${revLabel ? " · " + esc(revLabel) : ""}</span>`;
  }

  function renderTableEvidence(container, tInfo, tableId, focusRow) {
    const meta = tInfo.table || tInfo || {};
    const rows = tInfo.rows || [];
    const rawCols = meta.columns || [];
    let displayCols = [];
    if (rawCols.length && typeof rawCols[0] === "object") {
      displayCols = rawCols
        .map((c) => ({ key: c.sql_col || c.sql_name || c.name || c.label, label: c.label || c.sql_col || c.name }))
        .filter((c) => c.key && !String(c.key).startsWith("_"));
    } else if (rows.length) {
      displayCols = Object.keys(rows[0])
        .filter((k) => !k.startsWith("_"))
        .map((k) => ({ key: k, label: k }));
    }
    if (!displayCols.length && rows.length) {
      displayCols = Object.keys(rows[0])
        .filter((k) => !k.startsWith("_"))
        .map((k) => ({ key: k, label: k }));
    }

    const sqlTableName = meta.sql_table_name || `tbl_${tableId.toLowerCase()}`;
    const totalRows = meta.loaded_rows ?? meta.total_rows ?? rows.length;
    const sheetName = meta.sheet_or_section || meta.sheet_name || meta.title || "";

    let h = `<div class="isp-card-fonte">
      <div class="isp-meta-riga">
        <span class="cit-badge">[${esc(tableId)}:r${esc(String(focusRow))}]</span>
        ${renderRevisionBadge(!!meta.is_superseded, meta.revision_label)}
      </div>
      <div class="isp-file-nome">${esc(meta.filename || "")}${sheetName ? " — " + esc(sheetName) : ""}</div>
      <div class="isp-sub-meta">${esc(String(totalRows))} rows materialized in SQLite (${esc(sqlTableName)})</div>
      <div class="isp-tabella-scroll" id="isp-table-window">
        <table class="isp-tabella">
          <thead><tr><th>#</th>${displayCols.map((c) => `<th>${esc(c.label)}</th>`).join("")}</tr></thead>
          <tbody>`;

    for (const r of rows) {
      const rNum = Number(r._row_index ?? r._row_num ?? 0);
      const isFocus = rNum === Number(focusRow);
      h += `<tr class="${isFocus ? "riga-evidenziata" : ""}" data-row-num="${esc(String(rNum))}">
        <td class="col-riga">${esc(String(rNum))}</td>
        ${displayCols.map((c) => `<td>${esc(r[c.key] ?? "")}</td>`).join("")}
      </tr>`;
    }
    h += `</tbody></table></div></div>`;
    h += buildSqlExplorerHtml(
      `SELECT * FROM "${sqlTableName}" WHERE _row_index = ${Number(focusRow) || 1}`
    );

    container.innerHTML = h;
    bindSqlExplorer(container);
    const focused = container.querySelector("tr.riga-evidenziata");
    if (focused && focused.scrollIntoView) {
      focused.scrollIntoView({ block: "center", behavior: "instant" });
    }
  }

  async function renderSpanEvidence(container, info) {
    const xrefs = info.xrefs || [];
    let h = `<div class="isp-card-fonte">
      <div class="isp-meta-riga">
        <span class="cit-badge">[${esc(info.span_id)}]</span>
        ${renderRevisionBadge(!!info.is_superseded, info.revision_label)}
        <span class="isp-kind-pill">${esc(info.span_kind || "prose")}</span>
      </div>
      <div class="isp-file-nome">${esc(info.filename || "")}${info.page_num ? ` · p.${esc(String(info.page_num))}` : ""}</div>
      ${info.section_path ? `<div class="isp-sub-meta">${esc(info.section_path)}</div>` : ""}
      <div id="isp-pdf-slot"></div>
      <blockquote class="estratto-verbatim">${esc(info.verbatim_masked || "")}</blockquote>
    </div>`;

    if (xrefs.length) {
      h += `<div class="isp-sezione"><div class="isp-sez-titolo">${esc(tr("xrefs_title", "Linked Waivers & Cross-References"))}</div>`;
      for (const x of xrefs) {
        const targetId = x.src_span_id === info.span_id ? x.dst_span_id : x.src_span_id;
        h += `<div class="isp-xref-item">
          <span class="isp-edge-pill">${esc(x.edge_type)}</span>
          ${targetId ? `<button type="button" class="cit-pill" data-span="${esc(targetId)}">[${esc(targetId)}]</button>` : ""}
          <span class="isp-xref-txt">${esc(x.linked_verbatim || x.detail || x.dst_target || "")}</span>
        </div>`;
      }
      h += `</div>`;
    }
    container.innerHTML = h;

    // If PDF page rendering is available, fetch PNG with X-Verice header and overlay exact SVG bbox
    if (info.doc_type === "pdf" && info.page_num && info.doc_id) {
      const slot = container.querySelector("#isp-pdf-slot");
      try {
        const pageUrl = `/api/epistemic/${encodeURIComponent(activePid)}/page/${encodeURIComponent(info.doc_id)}/${encodeURIComponent(info.page_num)}`;
        const resp = await fetch(pageUrl, { headers: { "X-Verice": "1" } });
        if (resp.ok && slot && slot.isConnected) {
          const wPt = parseFloat(resp.headers.get("X-Page-Width-Pt") || "595") || 595;
          const hPt = parseFloat(resp.headers.get("X-Page-Height-Pt") || "842") || 842;
          const blob = await resp.blob();
          revokePdfBlob();
          activeBlobUrl = URL.createObjectURL(blob);
          let svgOverlay = "";
          if (Array.isArray(info.bbox) && info.bbox.length === 4) {
            const [x0, y0, x1, y1] = info.bbox.map(Number);
            const pad = 3;
            const rx = Math.max(0, x0 - pad);
            const ry = Math.max(0, y0 - pad);
            const rw = Math.max(8, (x1 - x0) + pad * 2);
            const rh = Math.max(8, (y1 - y0) + pad * 2);
            svgOverlay = `<svg class="pdf-bbox-svg" viewBox="0 0 ${wPt} ${hPt}" preserveAspectRatio="none" aria-label="PDF citation highlight">
              <rect class="pdf-bbox-highlight" x="${rx}" y="${ry}" width="${rw}" height="${rh}" rx="3" />
            </svg>`;
          }
          slot.innerHTML = `<div class="pdf-pagina-box">
            <img src="${esc(activeBlobUrl)}" alt="PDF page ${esc(String(info.page_num))}" class="pdf-pagina-img">
            ${svgOverlay}
          </div>`;
        }
      } catch {
        // Verbatim quote remains visible even if raw binary was not stored (legacy project)
      }
    }
  }

  // ── Falsification Audit & Cross-Check Tab ───────────────────────────────────

  // Claims of the draft that got no verdict, also when the audit was stopped halfway.
  function auditUnchecked() {
    if (auditSummary) return auditSummary.claims_unchecked || 0;
    return Math.max(0, auditFound - auditResults.length);
  }

  function auditLimitsHtml() {
    if (auditAbort) return "";
    const unchecked = auditUnchecked();
    const notCheckable = (auditSummary && auditSummary.sentences_not_checkable) || 0;
    const rows = [
      unchecked ? `⚠ ${unchecked} ${tr("audit_unchecked", "claim(s) of the draft were NOT checked")}` : "",
      notCheckable ? `${notCheckable} ${tr("audit_not_checkable", "sentence(s) skipped: nothing this check can verify")}` : "",
    ].filter(Boolean);
    return rows.length ? `<div class="isp-gap-box" id="audit-limits"><div class="isp-gap-testo">${rows.map((t) => `<div>${esc(t)}</div>`).join("")}</div></div>` : "";
  }

  function renderAuditTab(container) {
    const running = !!auditAbort;
    const gaps = ((projectStatus && projectStatus.coverage_gaps) || []).filter((g) => !g.resolved_by_ocr);

    let countsHtml = "";
    if (auditResults.length) {
      const nConf = auditResults.filter((r) => r.verdict === "CONFIRMED_CONFLICT").length;
      const nUnk = auditResults.filter((r) => r.verdict === "COVERAGE_UNKNOWN").length;
      const nVer = auditResults.filter((r) => r.verdict === "VERIFIED").length;
      countsHtml = `<div class="audit-contatori">
        <span class="audit-cnt conflict">🔴 ${nConf} ${esc(tr("verdict_conflict", "Confirmed Conflict"))}</span>
        <span class="audit-cnt unknown">🟡 ${nUnk} ${esc(tr("verdict_unknown", "Coverage Unknown"))}</span>
        <span class="audit-cnt verified">🟢 ${nVer} ${esc(tr("verdict_verified", "Verified"))}</span>
      </div>
      ${auditLimitsHtml()}
      <div class="audit-export-bar">
        <button type="button" class="bottone secondario" data-export-fmt="xlsx">${esc(tr("export_xlsx", "⬇ .xlsx Workpaper"))}</button>
        <button type="button" class="bottone secondario" data-export-fmt="docx">${esc(tr("export_docx", "⬇ .docx Report"))}</button>
        <button type="button" class="bottone secondario" data-export-fmt="md">${esc(tr("export_md", "⬇ .md"))}</button>
      </div>`;
    }

    let gapHtml = "";
    if (gaps.length) {
      gapHtml = `<div class="isp-gap-box">
        ${gapTextHtml(gaps)}
        ${gaps.some(isScannedGap) ? `<button type="button" class="bottone secondario" id="audit-ocr-btn">${esc(tr("run_local_ocr", "Run Local OCR"))}</button>` : ""}
      </div>`;
    }

    container.innerHTML = `
      ${gapHtml}
      <div class="audit-form">
        <textarea id="audit-draft-input" rows="4" placeholder="${esc(tr("audit_placeholder"))}">${esc(auditDraft)}</textarea>
        <label class="audit-det-toggle">
          <input type="checkbox" id="audit-det-only"${auditDetOnly ? " checked" : ""}>
          <span>${esc(tr("audit_det_only"))}</span>
        </label>
        <div class="audit-azioni">
          <button type="button" class="bottone" id="audit-run-btn">${esc(running ? tr("stop", "Stop") : tr("audit_run", "Run Falsification Audit"))}</button>
          <span class="audit-progresso" id="audit-progress-txt"></span>
        </div>
      </div>
      ${countsHtml}
      <div class="audit-lista" id="audit-cards"></div>
    `;

    const draftEl = container.querySelector("#audit-draft-input");
    draftEl.oninput = () => { auditDraft = draftEl.value; };
    const detEl = container.querySelector("#audit-det-only");
    detEl.onchange = () => { auditDetOnly = detEl.checked; };
    const runBtn = container.querySelector("#audit-run-btn");
    runBtn.onclick = () => {
      if (auditAbort) { auditAbort.abort(); auditAbort = null; renderAuditTab(container); }
      else runAuditStream(container);
    };
    const ocrBtn = container.querySelector("#audit-ocr-btn");
    if (ocrBtn) ocrBtn.onclick = () => triggerLocalOcr(ocrBtn);

    container.querySelectorAll("[data-export-fmt]").forEach((btn) => {
      btn.onclick = () => downloadWorkpaper(btn.dataset.exportFmt, btn);
    });

    const listEl = container.querySelector("#audit-cards");
    // Show conflicts first, then coverage unknowns, then verified
    const order = { CONFIRMED_CONFLICT: 0, COVERAGE_UNKNOWN: 1, VERIFIED: 2 };
    const sorted = [...auditResults].sort((a, b) => (order[a.verdict] ?? 9) - (order[b.verdict] ?? 9));
    for (const item of sorted) {
      listEl.appendChild(buildAuditCardNode(item, container));
    }
  }

  function buildAuditCardNode(item, auditContainer) {
    const card = document.createElement("div");
    const vClass = item.verdict === "CONFIRMED_CONFLICT" ? "conflict" : (item.verdict === "COVERAGE_UNKNOWN" ? "unknown" : "verified");
    card.className = `audit-card ${vClass}`;
    const vLabel = item.verdict === "CONFIRMED_CONFLICT"
      ? tr("verdict_conflict", "Confirmed Conflict")
      : (item.verdict === "COVERAGE_UNKNOWN" ? tr("verdict_unknown", "Coverage Unknown") : tr("verdict_verified", "Verified"));

    const sid = item.evidence_span_id || "";
    const citeBtn = sid ? `<button type="button" class="cit-pill" data-span="${esc(sid)}">[${esc(sid)}]</button>` : "";
    const savedNotice = item._ledgerNote ? `<div class="audit-ledger-pill">${esc(item._ledgerNote)}</div>` : "";

    card.innerHTML = `
      <div class="audit-card-head">
        <span class="audit-verdict-badge ${vClass}">${esc(vLabel)}</span>
        <span class="isp-kind-pill">${esc(item.stage || "")}</span>
        ${citeBtn}
      </div>
      <div class="audit-claim-txt">${esc(item.claim || "")}</div>
      ${item.reasoning ? `<div class="audit-reason-txt">${esc(item.reasoning)}</div>` : ""}
      ${item.evidence_verbatim ? `<blockquote class="estratto-verbatim piccolo">${esc(item.evidence_verbatim)}</blockquote>` : ""}
      ${savedNotice}
      ${item.fingerprint ? `<div class="audit-triage-bar">
        <button type="button" class="audit-triage-btn confirm" data-ledger-act="confirm_conflict">${esc(tr("ledger_confirm", "✓ Confirm conflict"))}</button>
        <button type="button" class="audit-triage-btn dismiss" data-ledger-act="dismiss_false_positive">${esc(tr("ledger_dismiss", "✕ Dismiss false alarm"))}</button>
      </div>` : ""}
    `;

    card.querySelectorAll("[data-ledger-act]").forEach((btn) => {
      btn.onclick = async () => {
        const action = btn.dataset.ledgerAct;
        btn.disabled = true;
        try {
          const saved = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/ledger`, {
            method: "POST",
            body: JSON.stringify({
              fingerprint: item.fingerprint,
              action,
              claim: String(item.claim || "").length <= 4000 ? String(item.claim || "") : "",
              claim_preview: String(item.claim || "").slice(0, 220),
              span_id: String(item.evidence_span_id || ""),
            }),
          });
          item.verdict = action === "confirm_conflict" ? "CONFIRMED_CONFLICT" : "VERIFIED";
          item.stage = "human_ledger";
          item.defender_suppressed = action === "dismiss_false_positive";
          // Another source contradicts the claim, or is still to be read: show that instead of "verified"
          const next = saved && saved.item;
          if (action !== "confirm_conflict" && next && next.verdict !== "VERIFIED") Object.assign(item, next);
          item._ledgerNote = action === "confirm_conflict" ? tr("ledger_saved_confirm") : tr("ledger_saved_dismiss");
          await refreshProjectStatus();
          if (auditContainer && auditContainer.isConnected) renderAuditTab(auditContainer);
        } catch (e) {
          if (notifyFn) notifyFn(e.message, "errore");
          btn.disabled = false;
        }
      };
    });
    return card;
  }

  async function runAuditStream(container) {
    const text = (auditDraft || "").trim();
    if (!text || !activePid) return;
    auditResults = [];
    auditSummary = null;
    auditFound = 0;
    const ctrl = new AbortController();
    auditAbort = ctrl;
    renderAuditTab(container);

    const progEl = () => document.getElementById("audit-progress-txt");
    const modelChoice = (!auditDetOnly && getModelChoiceFn) ? (getModelChoiceFn() || {}) : {};

    try {
      const resp = await fetch(`/api/epistemic/${encodeURIComponent(activePid)}/audit`, {
        method: "POST",
        signal: ctrl.signal,
        headers: { "Content-Type": "application/json", "X-Verice": "1" },
        body: JSON.stringify({
          draft_text: text,
          deterministic_only: !!auditDetOnly,
          ...modelChoice,
        }),
      });
      if (!resp.ok) {
        const err = (await resp.json().catch(() => ({}))).detail || `HTTP ${resp.status}`;
        throw new Error(err);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        buf += done ? dec.decode() : dec.decode(value, { stream: true });
        const parts = buf.split(/\r?\n\r?\n/);
        buf = done ? "" : parts.pop();
        for (const chunk of parts) {
          const line = chunk.trim();
          if (!line.startsWith("data:")) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.type === "progress") {
            auditFound = ev.claims_found || ev.total || 0;
            const p = progEl();
            if (p) p.textContent = `${ev.step}/${ev.total}`;
          } else if (ev.type === "claim_verdict" && ev.item) {
            auditResults.push(ev.item);
            const listEl = document.getElementById("audit-cards");
            if (listEl) listEl.appendChild(buildAuditCardNode(ev.item, container));
          } else if (ev.type === "complete") {
            auditSummary = ev.summary || null;
            if (auditSummary && auditSummary.engine_error && notifyFn) {
              notifyFn(`${tr("audit_engine_stopped", "The engine stopped before the end of the audit")}: ${auditSummary.engine_error}`, "errore");
            }
          }
        }
        if (done) break;
      }
    } catch (e) {
      if (e.name !== "AbortError" && notifyFn) notifyFn(e.message, "errore");
    } finally {
      if (auditAbort === ctrl) auditAbort = null;
      await refreshProjectStatus();
      const body = document.getElementById("isp-body");
      if (body && activeTab === "audit") renderAuditTab(body);
    }
  }

  async function triggerLocalOcr(btn) {
    if (!activePid || !apiFn) return;
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = "OCR…";
    try {
      const res = await apiFn(`/api/epistemic/${encodeURIComponent(activePid)}/ocr`, {
        method: "POST",
        body: JSON.stringify({ max_pages: 10 }),
      });
      await refreshProjectStatus();
      if (notifyFn) notifyFn(`Local OCR processed ${res.pages_ocred || 0} page(s).`);
      renderShell();
    } catch (e) {
      if (notifyFn) notifyFn(e.message, "errore");
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function downloadWorkpaper(format, btn) {
    if (!activePid) return;
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch(`/api/epistemic/${encodeURIComponent(activePid)}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Verice": "1" },
        body: JSON.stringify({
          format,
          audit_results: auditResults,
          draft_text: auditDraft,
          claims_unchecked: auditUnchecked(),
          sentences_not_checkable: auditSummary ? (auditSummary.sentences_not_checkable || 0) : null,
        }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const disp = resp.headers.get("Content-Disposition") || "";
      const fnMatch = disp.match(/filename="([^"]+)"/);
      const filename = fnMatch ? fnMatch[1] : `verice_workpaper.${format}`;
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    } catch (e) {
      if (notifyFn) notifyFn(e.message, "errore");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ── Coverage Receipt bar under Verified Ask project chat answers ────────────

  function renderCoverageReceipt(epMeta) {
    if (!epMeta || !epMeta.coverage_receipt) return null;
    const c = epMeta.coverage_receipt;
    const pid = epMeta.project_id;
    const bar = document.createElement("div");
    bar.className = "coverage-receipt";

    const activeDocs = c.documents_active ?? c.active_documents ?? 0;
    const supDocs = c.documents_superseded ?? c.superseded_documents ?? 0;
    const tbls = c.tables_available ?? c.tables ?? 0;
    const gapCount = Array.isArray(c.unresolved_gaps) ? c.unresolved_gaps.length : Number(c.unresolved_gaps || 0);

    const items = [
      `${activeDocs} active doc(s)`,
      supDocs ? `${supDocs} superseded` : "",
      tbls ? `${tbls} table(s) (${c.materialized_rows || 0} rows)` : "",
      gapCount ? `⚠ ${gapCount} coverage gap(s)` : "✓ no coverage gaps detected",
    ].filter(Boolean);

    const txt = document.createElement("span");
    txt.className = "cov-txt";
    txt.textContent = `🛡 ${tr("coverage_receipt", "Coverage Receipt")}: ${items.join(" · ")}`;
    bar.appendChild(txt);

    const auditBtn = document.createElement("button");
    auditBtn.type = "button";
    auditBtn.className = "cov-azione";
    auditBtn.textContent = tr("audit_btn", "✓ Audit");
    auditBtn.onclick = () => {
      if (pid) setProject(pid);
      openPane("audit");
    };
    bar.appendChild(auditBtn);

    if (gapCount > 0 && pid) {
      const ocrBtn = document.createElement("button");
      ocrBtn.type = "button";
      ocrBtn.className = "cov-azione warn";
      ocrBtn.textContent = tr("run_local_ocr", "Run Local OCR");
      ocrBtn.onclick = () => {
        setProject(pid);
        openPane("source");
        triggerLocalOcr(ocrBtn);
      };
      bar.appendChild(ocrBtn);
    }
    return bar;
  }

  function init(opts = {}) {
    apiFn = opts.api || null;
    notifyFn = opts.notifica || null;
    getModelChoiceFn = opts.sceltaModello || null;

    const ib = document.getElementById("inspector-btn");
    if (ib) ib.onclick = () => toggle("source");
    const ab = document.getElementById("audit-btn");
    if (ab) ab.onclick = () => toggle("audit");

    // Global delegated click handler for .cit-pill buttons anywhere in #messaggi or #inspector-pane
    document.addEventListener("click", (e) => {
      const pill = e.target && e.target.closest ? e.target.closest("button.cit-pill[data-span]") : null;
      if (!pill) return;
      e.preventDefault();
      openSpan(pill.dataset.span);
    });

    if (global.VericeI18n) {
      global.VericeI18n.onChange(() => {
        if (isOpen()) renderShell();
      });
    }
  }

  global.VericeInspector = {
    init,
    setProject,
    openSpan,
    openAudit: () => openPane("audit"),
    openInspector: () => openPane("source"),
    close,
    isOpen,
    renderCoverageReceipt,
  };
})(window);
