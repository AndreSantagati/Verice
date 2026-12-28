// Verice: parser Markdown minimale e XSS-safe (/static/verice_markdown.js, nessuna dipendenza esterna).
// Prima si fa l'escape HTML di tutto il testo, poi si applica solo la formattazione sicura consentita.
(function (global) {
  "use strict";

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // I segnaposto usano \u0000 (inline) e \u0001 (blocchi): se arrivano nel testo del modello si
  // sostituiscono, altrimenti «\u00000\u0000» scritto dal modello prenderebbe il posto di un pezzo.
  function senzaSegnaposto(s) {
    return String(s ?? "").replace(/[\u0000\u0001]/g, "\uFFFD");
  }

  function inline(s) {
    // Codice e link vanno messi da parte PRIMA dell'enfasi: un URL con _x_ non va toccato.
    const pezzi = [];
    const metti = (html) => { pezzi.push(html); return `\u0000${pezzi.length - 1}\u0000`; };
    s = senzaSegnaposto(s);
    s = s.replace(/`([^`\n]+)`/g, (_, c) => metti(`<code>${c}</code>`));
    // Il testo del link può contenere codice già messo da parte: [`f()`](url).
    s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g,
      (_, testo, url) => metti(`<a href="${url}" target="_blank" rel="noopener noreferrer">${testo}</a>`));
    // Citazioni epistemiche compilate ([S12], [T1:r4], [F3]): bottoni per l'Ispettore Fonti.
    s = s.replace(/\[((?:S\d+|F\d+|T\d+(?::r\d+)?))\]/g,
      (_, id) => metti(`<button type="button" class="cit-pill" data-span="${id}">[${id}]</button>`));
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
         .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, "$1<em>$2</em>")
         .replace(/(^|[^_\w])_([^_\n]+)_(?!\w)/g, "$1<em>$2</em>");
    // Si espande anche dentro i pezzi (il link che contiene il codice): un pezzo rimanda solo a pezzi
    // precedenti, quindi la ricorsione finisce.
    const espandi = (x) => x.replace(/\u0000(\d+)\u0000/g, (_, i) => espandi(pezzi[+i]));
    return espandi(s);
  }

  function markdown(src) {
    const blocchi = [];
    // Recinti di 3 o più backtick: si chiudono con lo stesso numero (\1), così un blocco a 4 backtick
    // (i rapporti dei vestiti, vedi _recinto) può contenere ``` senza spezzarsi.
    const t = esc(senzaSegnaposto(src || "")).replace(/(`{3,})([^\n`]*)\n([\s\S]*?)(?:\1(?!`)|$)/g, (_, recinto, lang, corpo) => {
      // lang è già passato da esc(): «python file=soluzione.py» resta testo.
      blocchi.push(`<div class="codice"><div class="testa"><span>${lang.trim() || "codice"}</span>` +
        `<button type="button" class="copia" title="Copia il codice negli appunti">Copia</button></div>` +
        `<pre><code>${corpo.replace(/\n$/, "")}</code></pre></div>`);
      return `\n\u0001${blocchi.length - 1}\u0001\n`;
    });
    const righe = t.split("\n"), out = [];
    let lista = null, para = [], tabella = [];
    const chiudiPara = () => { if (para.length) { out.push(`<p>${inline(para.join("<br>"))}</p>`); para = []; } };
    const chiudiLista = () => { if (lista) { out.push(`</${lista}>`); lista = null; } };
    const chiudiTabella = () => {
      if (!tabella.length) return;
      const celle = (r) => r.replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      const [testa, , ...corpo] = tabella;
      // Nel contenitore .tabella una tabella larga scorre da sola: la pagina non trabocca mai.
      out.push('<div class="tabella"><table><tr>' + celle(testa).map((c) => `<th>${c}</th>`).join("") + "</tr>" +
        corpo.map((r) => "<tr>" + celle(r).map((c) => `<td>${c}</td>`).join("") + "</tr>").join("") + "</table></div>");
      tabella = [];
    };
    for (let i = 0; i < righe.length; i++) {
      const r = righe[i];
      let m;
      if (/^\s*\|.*\|\s*$/.test(r) && (tabella.length || /^\s*\|[\s:|-]+\|\s*$/.test(righe[i + 1] || ""))) {
        chiudiPara(); chiudiLista(); tabella.push(r.trim()); continue;
      } else chiudiTabella();
      if ((m = r.match(/^\u0001(\d+)\u0001$/))) { chiudiPara(); chiudiLista(); out.push(blocchi[+m[1]]); }
      else if ((m = r.match(/^(#{1,3})\s+(.*)$/))) { chiudiPara(); chiudiLista(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); }
      else if ((m = r.match(/^\s*[-*]\s+(.*)$/))) { chiudiPara(); if (lista !== "ul") { chiudiLista(); out.push("<ul>"); lista = "ul"; } out.push(`<li>${inline(m[1])}</li>`); }
      else if ((m = r.match(/^\s*\d+[.)]\s+(.*)$/))) { chiudiPara(); if (lista !== "ol") { chiudiLista(); out.push("<ol>"); lista = "ol"; } out.push(`<li>${inline(m[1])}</li>`); }
      else if ((m = r.match(/^&gt;\s?(.*)$/))) { chiudiPara(); chiudiLista(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); }
      // Solo righe fatte interamente di questi tag (senza attributi) tornano HTML: le usa il
      // server per fonti e test. Altrove, per esempio dentro `codice`, restano testo.
      else if ((m = r.trim().match(/^&lt;details&gt;(?:&lt;summary&gt;(.*)&lt;\/summary&gt;)?$/))) { chiudiPara(); chiudiLista(); out.push("<details>" + (m[1] !== undefined ? `<summary>${inline(m[1])}</summary>` : "")); }
      else if (r.trim() === "&lt;/details&gt;") { chiudiPara(); chiudiLista(); out.push("</details>"); }
      else if (!r.trim()) { chiudiPara(); chiudiLista(); }
      else { chiudiLista(); para.push(r); }
    }
    chiudiTabella(); chiudiPara(); chiudiLista();
    return out.join("\n");
  }

  global.VericeMarkdown = { esc, senzaSegnaposto, inline, markdown };
})(window);
