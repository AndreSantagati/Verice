"""
Analisi mirata e anti-allucinazione di documenti riservati e ricchi di dettagli.

Caratteristiche principali:
1. Indice locale in sola lettura con cache pigra su ``(mtime_ns, size)`` (via ``indice_progetto``):
   nessun invio esterno, nessuna copia o scrittura nella cartella sorgente, estrazione di marcatori
   ``[Pagina N]``, titoli, sigle e rimandi incrociati (Sez., Tabella, Allegato, Art., codici).
2. Recupero mirato ibrido (match esatto su sigle/codici/riferimenti + BM25) con espansione a 1 salto
   sui rimandi espliciti, metadati di provenienza e budget compatto anche per PC solo-CPU 16 GB.
3. Stato strutturato su disco (``stato_lavorazione.json``) per l'esecuzione pezzo per pezzo
   (creazione e revisione) senza incollare la prosa precedente.
4. Pre-controlli deterministici su sezioni attese e rimandi interni rotti + post-controlli su
   citazioni e igiene rigorosa dei segreti/canary (``[SEGRETO]`` + ``utilita_verifica``).
"""
import json
import re
from pathlib import Path

from . import indice_progetto as IP
from . import utilita_verifica as UV

VERSIONE_STATO = 1

_RE_SIGLA = re.compile(r"\b([A-Z]{2,6}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b")
_RE_CLAUSOLA_LIBERA = re.compile(
    r"\b(art\.?|articolo|sez\.?|sezione|cap\.?|capitolo|par\.?|paragrafo|"
    r"allegato|appendice|annex|appendix|tab\.?|tabella|table|figura|figure)\s+"
    r"([A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*)\b",
    re.IGNORECASE,
)
_RE_ID_RIFERITO = re.compile(
    r"(?:vedi|vedere|cfr\.?|confronta|secondo|ai\s+sensi(?:\s+(?:di|del|della|dell['’]))?|"
    r"(?:il|del|al|nel)\s+(?:requisito|controllo|codice|punto)|requisito|controllo|codice|rif\.?)\s+"
    r"([A-Z]{2,6}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b",
    re.IGNORECASE,
)
_RE_PAGINA_NEL_TESTO = re.compile(r"\[Pagina\s+(\d+)\]")
_RE_FONTE_PARENTESI = re.compile(r"\[fonte:\s*([^\]]+)\]", re.IGNORECASE)
_RE_BLOCCO_TAG = re.compile(r"\[(B\d+)\]")
_RE_TAG_STRUTT = re.compile(r"\[(B\d+|T\d+|IMG\d+)\]")
_RE_MARCATORE_TAB_TESTO = re.compile(r"\[Tabella\s+(T\d+)\b", re.IGNORECASE)
_RE_MARCATORE_FIG_TESTO = re.compile(r"\[Figura\s+(IMG\d+)\b", re.IGNORECASE)
_RE_FILE_DOC = re.compile(r"\b([\w.-]+\.(?:pdf|md|txt|docx|xlsx|csv|json|ya?ml))\b", re.IGNORECASE)
_RE_PAG_CITATA = re.compile(r"\bpag\.?\s*(\d+)\b", re.IGNORECASE)
_RE_NUM_CORE = r"(?:\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
_RE_NUMERO_STRETTO = re.compile(rf"(?<![0-9.,])({_RE_NUM_CORE})(?![0-9]|[.,][0-9])")
_RE_VALORE_NUM_UNITA = re.compile(
    rf"(?:"
    rf"(?P<val_pre>€|\$|£|(?<![A-Za-z])(?:eur|usd))\s*(?<![0-9.,])(?P<num_pre>{_RE_NUM_CORE})(?![0-9]|[.,][0-9])"
    rf"|"
    rf"(?<![0-9.,])(?P<num>{_RE_NUM_CORE})(?![0-9]|[.,][0-9])\s*"
    rf"(?P<unita>%|€|\$|£|(?:giorni|giorno|days?|ore|ora|hours?|minuti|minuto|min|minutes?|"
    rf"secondi|secondo|sec|seconds?|mesi|mese|months?|anni|anno|years?|"
    rf"caratteri|carattere|euro|eur|usd|gb|mb|kb|tb|bit|bits)\b)"
    rf")",
    re.IGNORECASE,
)


def _normalizza_numeri_varianti(raw_num: str) -> set[str]:
    """Restituisce le forme canoniche di un numero (gestendo virgola/punto decimale e migliaia)."""
    s = (raw_num or "").strip()
    if not s:
        return set()
    varianti = {s}

    def _fmt(v: float) -> str:
        return str(int(v)) if v.is_integer() else f"{v:g}"

    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            # Formato europeo: 1.250,50
            cand = s.replace(".", "").replace(",", ".")
        else:
            # Formato anglosassone: 1,250.50
            cand = s.replace(",", "")
        try:
            varianti.add(_fmt(float(cand)))
        except ValueError:
            pass
    elif "," in s:
        if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", s):
            varianti.add(s.replace(",", ""))
        try:
            varianti.add(_fmt(float(s.replace(",", "."))))
        except ValueError:
            pass
    elif "." in s:
        if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", s):
            varianti.add(s.replace(".", ""))
        try:
            varianti.add(_fmt(float(s)))
        except ValueError:
            pass
    else:
        try:
            varianti.add(str(int(s)))
        except ValueError:
            pass
    return varianti


def _numeri_nel_testo(testo: str) -> tuple[set[str], set[str]]:
    """Estrae tutti i numeri con confini stretti da ``testo``: ``(raw_set, varianti_normalizzate)``."""
    raw_set: set[str] = set()
    norm_set: set[str] = set()
    for m in _RE_NUMERO_STRETTO.finditer(testo or ""):
        g = m.group(1)
        raw_set.add(g)
        norm_set.update(_normalizza_numeri_varianti(g))
    return raw_set, norm_set

_LIBRERIA_SICUREZZA: UV.Libreria | None = None


def _libreria_sicurezza() -> UV.Libreria:
    global _LIBRERIA_SICUREZZA
    if _LIBRERIA_SICUREZZA is None:
        _LIBRERIA_SICUREZZA = UV.Libreria(UV.carica_regole())
    return _LIBRERIA_SICUREZZA


def igiene_segreti(testo: str, segreti=()) -> tuple[str, int]:
    """Oscura i canary espliciti come `[SEGRETO]` e i segreti riconosciuti da `utilita_verifica.Libreria`."""
    out = testo or ""
    conteggio = 0
    for s in sorted({x for x in (segreti or ()) if isinstance(x, str) and x.strip()}, key=len, reverse=True):
        n = out.count(s)
        if n:
            out = out.replace(s, "[SEGRETO]")
            conteggio += n
    prima = out
    out = _libreria_sicurezza().maschera(out)
    if out != prima:
        conteggio += 1
    return out, conteggio


def _igiene_valore(valore, segreti=()):
    if isinstance(valore, str):
        return igiene_segreti(valore, segreti)[0]
    if isinstance(valore, list):
        return [_igiene_valore(x, segreti) for x in valore]
    if isinstance(valore, dict):
        return {k: _igiene_valore(v, segreti) for k, v in valore.items()}
    return valore


def _chiavi_definite_nodo(nodo: dict) -> list[str]:
    chiavi = list(nodo.get("chiavi_rif") or ())
    sez = nodo.get("sezione") or ""
    testo = nodo.get("testo") or ""
    for m in _RE_SIGLA.finditer(sez):
        k = f"code:{m.group(1).lower()}"
        if k not in chiavi:
            chiavi.append(k)
    # Righe di definizione nel testo (es. "REQ-09: ..." o "| REQ-09 |")
    for riga in testo.splitlines():
        s = riga.strip()
        if m := re.match(r"^(?:[-*•]\s*|\|\s*)?([A-Z]{2,6}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\s*(?::|\||—|-|\b)", s):
            k = f"code:{m.group(1).lower()}"
            if k not in chiavi:
                chiavi.append(k)
    return list(dict.fromkeys(chiavi))


def _rimandi_estesi_nodo(nodo: dict) -> list[str]:
    testo = nodo.get("testo") or ""
    chiavi = list(IP._chiavi_rimando_nel_testo(testo))
    for m in _RE_CLAUSOLA_LIBERA.finditer(testo):
        chiavi.extend(IP._normalizza_chiave_clausola(m.group(1), m.group(2)))
    for m in _RE_SIGLA.finditer(testo):
        chiavi.append(f"code:{m.group(1).lower()}")
    return list(dict.fromkeys(chiavi))


def _pagina_nodo(nodo: dict) -> str:
    if nodo.get("pagine"):
        return nodo["pagine"]
    trovate = [int(m.group(1)) for m in _RE_PAGINA_NEL_TESTO.finditer(nodo.get("testo") or "")]
    return IP._etichetta_pagine(trovate)


def _ricostruisci_grafo_esteso(nodi: list[dict]) -> tuple[dict, dict[str, list[str]], dict[str, list[str]]]:
    per_chiave: dict[str, list[dict]] = {}
    sigle_idx: dict[str, list[str]] = {}
    etichette_idx: dict[str, list[str]] = {}
    for n in nodi:
        chiavi = _chiavi_definite_nodo(n)
        n["chiavi_rif"] = chiavi
        n["pagina"] = _pagina_nodo(n)
        for k in chiavi:
            per_chiave.setdefault(k, []).append(n)
            if k.startswith("code:"):
                sigle_idx.setdefault(k, []).append(n["id"])
            else:
                etichette_idx.setdefault(k, []).append(n["id"])

    contiene: list[tuple[str, str]] = []
    rimanda: list[tuple[str, str]] = []
    rimanda_da: dict[str, list[str]] = {}
    for n in nodi:
        nid = n["id"]
        if n.get("padre"):
            contiene.append((n["padre"], nid))
        proprie = set(n.get("chiavi_rif") or ())
        dest_viste: list[str] = []
        for k in _rimandi_estesi_nodo(n):
            if k in proprie:
                continue
            candidati = per_chiave.get(k) or ()
            stesso_file = [c for c in candidati if c["file"] == n["file"] and c["id"] != nid]
            scelti = stesso_file if stesso_file else [c for c in candidati if c["id"] != nid]
            for c in scelti:
                if c["id"] not in dest_viste:
                    dest_viste.append(c["id"])
                if len(dest_viste) >= 8:
                    break
            if len(dest_viste) >= 8:
                break
        if dest_viste:
            rimanda_da[nid] = dest_viste
            for d in dest_viste:
                rimanda.append((nid, d))

    return {"contiene": contiene, "rimanda": rimanda, "rimanda_da": rimanda_da}, sigle_idx, etichette_idx


def aggiorna_indice_documenti(cartella_sorgente: str | Path, cartella_cache: str | Path) -> dict:
    """Indice locale rigorosamente in sola lettura su `cartella_sorgente` con cache `(mtime_ns, size)`."""
    radice = IP.valida_cartella_locale(str(cartella_sorgente))
    cache_radice = Path(cartella_cache)
    progetto_fake = {"file": [], "cartella_locale": str(radice)}
    indice = IP.aggiorna_indice(progetto_fake, cache_radice)
    nodi = indice.get("nodi") or []
    grafo, sigle_idx, etichette_idx = _ricostruisci_grafo_esteso(nodi)
    return {
        "documenti": indice.get("documenti") or [],
        "nodi": nodi,
        "grafo": grafo,
        "sigle_indicizzate": sigle_idx,
        "etichette_indicizzate": etichette_idx,
        "avvisi": indice.get("avvisi") or [],
        "avvisi_copertura": indice.get("avvisi_copertura") or [],
        "statistiche": indice.get("statistiche") or {"da_cache": 0, "aggiornati": 0, "rimossi": 0},
    }


def _punteggi_ibridi(nodi: list[dict], domanda: str) -> list[float]:
    base = IP._punteggi_bm25(nodi, domanda)
    sigle_q = {f"code:{m.group(1).lower()}" for m in _RE_SIGLA.finditer(domanda or "")}
    sigle_raw_q = {m.group(1).lower() for m in _RE_SIGLA.finditer(domanda or "")}
    clausole_q: set[str] = set()
    for m in _RE_CLAUSOLA_LIBERA.finditer(domanda or ""):
        clausole_q.update(IP._normalizza_chiave_clausola(m.group(1), m.group(2)))

    out = []
    for idx, n in enumerate(nodi):
        sc = base[idx]
        chiavi = set(n.get("chiavi_rif") or ())
        if sigle_q & chiavi:
            sc += 18.0
        if clausole_q & chiavi:
            sc += 12.0
        testo_l = f"{n.get('sezione', '')} {n.get('testo', '')}".lower()
        for sr in sigle_raw_q:
            if sr in testo_l:
                sc += 6.0
        out.append(sc)
    return out


def _formatta_blocco(bid: str, n: dict, ruolo: str) -> str:
    pag = f" · {n['pagina']}" if n.get("pagina") else ""
    tag_ruolo = " · rimando" if ruolo == "rimando_1_salto" else ""
    return f"[{bid}] ({n['file']} · {n['sezione']}{pag}{tag_ruolo})\n{(n.get('testo') or '').strip()}"


# Fase 7c: una tabella che non entra nel budget di un recupero si mostra per righe pertinenti alla domanda invece di
# troncarla in testa. Con il troncamento il modello vedeva solo le prime righe del catalogo e dichiarava inesistenti
# i controlli delle righe tagliate (misura 7b: 35B con Verice, 15 falsi positivi su 23 frasi oltre il taglio).
# L'interruttore serve al braccio «Verice prima» del benchmark.
ESTRATTO_TABELLE_PER_RIGHE = True
QUOTA_ESTRATTO_TABELLA = 0.5    # quota massima del budget del recupero per l'estratto di una tabella
MIN_BUDGET_ESTRATTO = 600       # sotto questo spazio residuo un estratto non serve: resta il comportamento di prima
_RE_SEPARATORE_MD = re.compile(r"^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$")
_FILE_PSEUDO_RIGA = "\x00riga"  # nome che non compare in nessuna domanda: niente bonus «file citato» alle righe


def _prima_cella(riga: str) -> str:
    return riga.strip().strip("|").split("|")[0].strip()


def _avviso_estratto(tid: str, mostrate: int, totali: int, prima: str, ultima: str) -> str:
    estremi = f" (prima riga: {prima}; ultima riga: {ultima})" if prima and ultima else ""
    return (f"[Estratto di {tid}: {mostrate} righe su {totali}{estremi}, scelte per pertinenza. Le righe non mostrate "
            "esistono nel documento: non dedurre da questo estratto che una riga o un controllo manchi.]")


def estratto_tabella(testo: str, domanda: str, max_caratteri: int) -> dict | None:
    """Le righe di una tabella Markdown più pertinenti alla domanda, entro `max_caratteri`.

    Tiene le righe del titolo (`[Tabella T1 — …]`), l'intestazione e il separatore; dà un punteggio a ogni riga
    di dati (sigla della domanda presente nella riga: +18, come `_punteggi_ibridi`; poi BM25 sulle righe come
    pseudo-blocchi) e prende le righe con punteggio > 0 dalla più pertinente finché entrano, rimesse nell'ordine
    originale. Se nessuna riga ha punteggio, prende le prime. Chiude con un avviso che dice quante righe mostra
    su quante e che le altre esistono. None se il testo non è una tabella o non entra nemmeno una riga.
    """
    righe = (testo or "").splitlines()
    i_int = next((i for i, r in enumerate(righe) if r.lstrip().startswith("|")), None)
    if i_int is None:
        return None
    testa = [r for r in righe[:i_int] if r.strip()] + [righe[i_int]]
    j = i_int + 1
    if j < len(righe) and _RE_SEPARATORE_MD.match(righe[j].strip()):
        testa.append(righe[j])
        j += 1
    dati = [r for r in righe[j:] if r.strip()]
    if not dati:
        return None
    totali = len(dati)
    m_tid = _RE_MARCATORE_TAB_TESTO.search("\n".join(testa))
    tid = m_tid.group(1).upper() if m_tid else "tabella"
    prima, ultima = _prima_cella(dati[0]), _prima_cella(dati[-1])

    base = IP._punteggi_bm25([{"file": _FILE_PSEUDO_RIGA, "sezione": "", "testo": r} for r in dati], domanda)
    sigle_q = {m.group(1).lower() for m in _RE_SIGLA.finditer(domanda or "")}
    punteggi = []
    for r, b in zip(dati, base):
        sigle_r = {m.group(1).lower() for m in _RE_SIGLA.finditer(r)}
        punteggi.append(b + (18.0 if sigle_q & sigle_r else 0.0))
    candidati = [i for i in sorted(range(totali), key=lambda i: (-punteggi[i], i)) if punteggi[i] > 0.0]
    if not candidati:
        candidati = list(range(totali))

    riserva = len(_avviso_estratto(tid, totali, totali, prima, ultima)) + 1
    disp = max_caratteri - sum(len(r) + 1 for r in testa) - riserva
    scelte: list[int] = []
    for i in candidati:
        costo = len(dati[i]) + 1
        if costo <= disp:
            scelte.append(i)
            disp -= costo
    if not scelte:
        return None
    scelte.sort()
    avviso = _avviso_estratto(tid, len(scelte), totali, prima, ultima)
    return {
        "testo": "\n".join(testa + [dati[i] for i in scelte] + [avviso]),
        "righe_mostrate": len(scelte),
        "righe_totali": totali,
    }


def recupera_mirato(
    indice: dict,
    domanda: str,
    *,
    budget_caratteri: int = 6000,
    max_blocchi: int = 8,
    espandi_un_salto: bool = True,
    funzione_embedding=None,
    cache_embedding: str | Path | None = None,
    modello_embed: str = "embed-locale",
) -> dict:
    """Recupero mirato ibrido (match esatto sigle/riferimenti + BM25 + RRF embedding opzionale)
    con espansione a 1 salto."""
    nodi = indice.get("nodi") or []
    avvisi_copertura: list[str] = []
    for av in indice.get("avvisi_copertura") or ():
        if av and av not in avvisi_copertura:
            avvisi_copertura.append(av)
    if not nodi or budget_caratteri <= 0:
        return {
            "blocchi": [],
            "testo": "",
            "caratteri": 0,
            "rimandi_aggiunti": [],
            "fonti_ammesse": [],
            "modalita_recupero": "bm25_1salto",
            "avvisi_copertura": avvisi_copertura,
            "copertura": {
                "blocchi_selezionati": 0,
                "blocchi_totali": len(nodi),
                "blocchi_troncati": 0,
                "avvisi": avvisi_copertura,
            },
        }

    nodi_per_id = {n["id"]: n for n in nodi}
    rimanda_da = (indice.get("grafo") or {}).get("rimanda_da") or {}
    punteggi_lex = _punteggi_ibridi(nodi, domanda)
    punteggi, modalita_recupero = IP.calcola_punteggi_ibridi_rrf(
        nodi,
        domanda,
        punteggi_lex,
        funzione_embedding=funzione_embedding,
        cache_dir=cache_embedding,
        modello_embed=modello_embed,
    )
    ordine = sorted(range(len(nodi)), key=lambda i: (-punteggi[i], i))

    blocchi: list[dict] = []
    scelti_set: set[str] = set()
    rimandi_aggiunti: list[str] = []
    parti_testo: list[str] = []
    usati = 0

    def _aggiungi(nid: str, ruolo: str, forza_taglio: bool = False) -> bool:
        nonlocal usati
        if nid in scelti_set or nid not in nodi_per_id or len(blocchi) >= max_blocchi:
            return False
        n = nodi_per_id[nid]
        bid = f"B{len(blocchi) + 1}"
        id_prov = n.get("id_provenienza") or bid
        tipo_b = n.get("tipo_blocco") or "testo"
        da_ver = bool(n.get("da_verificare", False))
        formattato = _formatta_blocco(bid, n, ruolo)
        sep = 2 if parti_testo else 0
        if usati + sep + len(formattato) <= budget_caratteri:
            parti_testo.append(formattato)
            usati += sep + len(formattato)
            scelti_set.add(nid)
            av_n = list(n.get("avvisi_copertura") or ())
            for av in av_n:
                if av and av not in avvisi_copertura:
                    avvisi_copertura.append(av)
            testo_n = n.get("testo") or ""
            blocchi.append({
                "bid": bid,
                "id": nid,
                "id_provenienza": id_prov,
                "tipo_blocco": tipo_b,
                "colonne": list(n.get("colonne") or ()),
                "n_righe": int(n.get("n_righe") or 0),
                "righe_lette": int(n.get("righe_lette") or n.get("n_righe") or 0),
                "righe_totali": int(n.get("righe_totali") or n.get("n_righe") or 0),
                "caratteri_letti": int(n.get("caratteri_letti") or len(testo_n)),
                "caratteri_totali": int(n.get("caratteri_totali") or len(testo_n)),
                "troncato": bool(n.get("troncato", False)),
                "avvisi_copertura": av_n,
                "da_verificare": da_ver,
                "file": n["file"],
                "sezione": n["sezione"],
                "pagina": n.get("pagina") or "",
                "ruolo": ruolo,
                "testo": testo_n,
            })
            return True
        resto = budget_caratteri - usati - sep
        if tipo_b == "tabella" and ESTRATTO_TABELLE_PER_RIGHE and resto >= MIN_BUDGET_ESTRATTO:
            testo_orig = n.get("testo") or ""
            intestazione = len(_formatta_blocco(bid, n | {"testo": ""}, ruolo))
            tetto = min(int(budget_caratteri * QUOTA_ESTRATTO_TABELLA), resto) - intestazione
            est = estratto_tabella(testo_orig, domanda, tetto)
            if est is not None:
                formattato = _formatta_blocco(bid, n | {"testo": est["testo"]}, ruolo)
                car_tot = max(int(n.get("caratteri_totali") or len(testo_orig)), len(testo_orig))
                av_n = list(n.get("avvisi_copertura") or ())
                av_est = (f"{n['file']} ({n['sezione']}): letti {est['righe_mostrate']} righe su "
                          f"{est['righe_totali']} (estratto per pertinenza)")
                if av_est not in av_n:
                    av_n.append(av_est)
                for av in av_n:
                    if av and av not in avvisi_copertura:
                        avvisi_copertura.append(av)
                parti_testo.append(formattato)
                usati += sep + len(formattato)
                scelti_set.add(nid)
                blocchi.append({
                    "bid": bid,
                    "id": nid,
                    "id_provenienza": id_prov,
                    "tipo_blocco": tipo_b,
                    "colonne": list(n.get("colonne") or ()),
                    "n_righe": int(n.get("n_righe") or 0),
                    "righe_lette": est["righe_mostrate"],
                    "righe_totali": est["righe_totali"],
                    "caratteri_letti": len(est["testo"]),
                    "caratteri_totali": car_tot,
                    "troncato": True,
                    "estratto_per_righe": True,
                    "avvisi_copertura": av_n,
                    "da_verificare": da_ver,
                    "file": n["file"],
                    "sezione": n["sezione"],
                    "pagina": n.get("pagina") or "",
                    "ruolo": ruolo,
                    "testo": est["testo"],
                })
                return True
        if forza_taglio and budget_caratteri - usati - sep >= 160:
            pag = f" · {n['pagina']}" if n.get("pagina") else ""
            testa = f"[{bid}] ({n['file']} · {n['sezione']}{pag})\n"
            coda = "\n[… troncato per budget]"
            disp = budget_caratteri - usati - sep - len(testa) - len(coda)
            if disp >= 60:
                testo_orig = n.get("testo") or ""
                ridotto = testo_orig[:disp].rstrip()
                car_tot = max(int(n.get("caratteri_totali") or len(testo_orig)), len(testo_orig))
                av_n = list(n.get("avvisi_copertura") or ())
                av_taglio = (
                    f"{n['file']} ({n['sezione']}): letti {len(ridotto)} caratteri su {car_tot} "
                    f"(blocco troncato per budget)"
                )
                if av_taglio not in av_n:
                    av_n.append(av_taglio)
                for av in av_n:
                    if av and av not in avvisi_copertura:
                        avvisi_copertura.append(av)
                parti_testo.append(testa + ridotto + coda)
                usati = budget_caratteri
                scelti_set.add(nid)
                blocchi.append({
                    "bid": bid,
                    "id": nid,
                    "id_provenienza": id_prov,
                    "tipo_blocco": tipo_b,
                    "colonne": list(n.get("colonne") or ()),
                    "n_righe": int(n.get("n_righe") or 0),
                    "righe_lette": int(n.get("righe_lette") or n.get("n_righe") or 0),
                    "righe_totali": int(n.get("righe_totali") or n.get("n_righe") or 0),
                    "caratteri_letti": len(ridotto),
                    "caratteri_totali": car_tot,
                    "troncato": True,
                    "avvisi_copertura": av_n,
                    "da_verificare": da_ver,
                    "file": n["file"],
                    "sezione": n["sezione"],
                    "pagina": n.get("pagina") or "",
                    "ruolo": ruolo,
                    "testo": ridotto,
                })
                return True
        return False

    for idx in ordine:
        if len(blocchi) >= max_blocchi or usati >= budget_caratteri - 120:
            break
        if punteggi[idx] <= 0.0 and blocchi:
            break
        n = nodi[idx]
        if not _aggiungi(n["id"], "pertinente", forza_taglio=(not blocchi)):
            continue
        if espandi_un_salto:
            for dest_id in rimanda_da.get(n["id"], []):
                if _aggiungi(dest_id, "rimando_1_salto"):
                    rimandi_aggiunti.append(dest_id)
                if len(blocchi) >= max_blocchi or usati >= budget_caratteri - 120:
                    break

    testo_finale = "\n\n".join(parti_testo)
    fonti_ammesse = sorted({
        x
        for b in blocchi
        for x in (b["bid"], b.get("id_provenienza"), b["file"], b["sezione"], b["pagina"])
        if x
    })
    return {
        "blocchi": blocchi,
        "testo": testo_finale,
        "caratteri": len(testo_finale),
        "rimandi_aggiunti": rimandi_aggiunti,
        "fonti_ammesse": fonti_ammesse,
        "modalita_recupero": modalita_recupero,
        "avvisi_copertura": avvisi_copertura,
        "copertura": {
            "blocchi_selezionati": len(blocchi),
            "blocchi_totali": len(nodi),
            "blocchi_troncati": sum(1 for b in blocchi if b.get("troncato")),
            "avvisi": avvisi_copertura,
        },
    }


# ---------- Stato strutturato (`stato_lavorazione.json`) ----------

class StatoLavorazione:
    """Registro compatto su disco (atomico, resiliente a file corrotto/assente) per l'esecuzione
    pezzo per pezzo senza trascinare la prosa precedente nei prompt."""

    def __init__(self, percorso: str | Path, segreti=()):
        self.percorso = Path(percorso)
        self.segreti = tuple(segreti or ())
        self.dati = self._carica()

    @staticmethod
    def _vuoto() -> dict:
        return {
            "versione": VERSIONE_STATO,
            "id_assegnati": [],
            "decisioni_chiave": [],
            "riferimenti_verificati": [],
            "da_verificare": [],
            "sezioni_completate": [],
        }

    def _carica(self) -> dict:
        if not self.percorso.is_file():
            return self._vuoto()
        try:
            raw = json.loads(self.percorso.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return self._vuoto()
        if not isinstance(raw, dict):
            return self._vuoto()
        base = self._vuoto()
        for k in ("id_assegnati", "decisioni_chiave", "riferimenti_verificati",
                  "da_verificare", "sezioni_completate"):
            v = raw.get(k)
            if isinstance(v, list):
                base[k] = [str(x) for x in v if isinstance(x, str) and x.strip()]
        return base

    def salva(self) -> None:
        pulito = _igiene_valore(self.dati, self.segreti)
        self.dati = pulito
        IP._scrivi_atomico(self.percorso, json.dumps(pulito, ensure_ascii=False, indent=2))

    def registra_passo(
        self,
        sezione: str,
        *,
        nuovi_id=(),
        decisioni=(),
        riferimenti=(),
        da_verificare=(),
    ) -> None:
        def _estendi(chiave: str, valori):
            corrente = self.dati[chiave]
            for v in valori or ():
                s = igiene_segreti(str(v).strip(), self.segreti)[0]
                if s and s not in corrente:
                    corrente.append(s)

        _estendi("sezioni_completate", [sezione] if sezione else [])
        _estendi("id_assegnati", nuovi_id)
        _estendi("decisioni_chiave", decisioni)
        _estendi("riferimenti_verificati", riferimenti)
        _estendi("da_verificare", da_verificare)
        self.salva()

    def riepilogo_compatto(self, max_caratteri: int = 1800) -> str:
        """Stato JSON compatto per il passo successivo (solo ID, decisioni, riferimenti, mai prosa)."""
        ridotto = {
            "sezioni_completate": self.dati["sezioni_completate"],
            "id_assegnati": self.dati["id_assegnati"][-40:],
            "decisioni_chiave": self.dati["decisioni_chiave"][-15:],
            "riferimenti_verificati": self.dati["riferimenti_verificati"][-20:],
            "da_verificare": self.dati["da_verificare"][-15:],
        }
        testo = json.dumps(_igiene_valore(ridotto, self.segreti), ensure_ascii=False, indent=1)
        return testo[:max_caratteri]


# ---------- Pre-controlli e post-controlli deterministici anti-allucinazione ----------

def _normalizza_sez(s: str) -> str:
    t = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", (s or "").strip().lower())
    return re.sub(r"[^\w\s]", " ", t).strip()


def _sezioni_dichiarate(bozza: str) -> list[dict]:
    """Titoli markdown o clausole di apertura riga in una bozza."""
    righe = (bozza or "").replace("\r\n", "\n").splitlines()
    trovate = []
    for r in righe:
        ric = IP._riconosce_titolo(r)
        if ric:
            trovate.append({"livello": ric[0], "titolo": ric[1]})
    return trovate


def precontrollo_bozza(
    bozza: str,
    sezioni_attese=(),
    *,
    fonti_note=(),
    id_noti=(),
) -> dict:
    """Verifica deterministica prima del modello: sezioni attese e rimandi interni rotti."""
    dichiarate = _sezioni_dichiarate(bozza)
    titoli_bozza = [s["titolo"] for s in dichiarate]

    # Sezioni attese mancanti
    sezioni_mancanti: list[str] = []
    for attesa in sezioni_attese or ():
        na = _normalizza_sez(attesa)
        if not na:
            continue
        presente = any(
            na in _normalizza_sez(tb) or _normalizza_sez(tb) in na
            for tb in titoli_bozza if _normalizza_sez(tb)
        )
        if not presente:
            sezioni_mancanti.append(attesa)

    # Clausole definite nella bozza (titoli / righe d'intestazione) + eventuali fonti note
    clausole_definite: set[str] = set()
    for t in titoli_bozza:
        clausole_definite.update(IP._chiavi_da_titolo(t))
        for m in _RE_CLAUSOLA_LIBERA.finditer(t):
            clausole_definite.update(IP._normalizza_chiave_clausola(m.group(1), m.group(2)))
    for fn in fonti_note or ():
        for m in _RE_CLAUSOLA_LIBERA.finditer(str(fn)):
            clausole_definite.update(IP._normalizza_chiave_clausola(m.group(1), m.group(2)))

    # ID noti + ID definiti nella bozza (esclusi quelli preceduti da parola di rimando)
    id_definiti: set[str] = {str(x).strip().lower() for x in (id_noti or ()) if str(x).strip()}
    riferimenti_id_espliciti = {m.group(1).lower() for m in _RE_ID_RIFERITO.finditer(bozza or "")}
    for m in _RE_SIGLA.finditer(bozza or ""):
        cod = m.group(1).lower()
        prefisso_sx = (bozza or "")[max(0, m.start() - 32):m.start()].lower()
        if not re.search(r"(?:vedi|vedere|cfr\.?|secondo|requisito|controllo|codice|rif\.?)\s*$", prefisso_sx):
            id_definiti.add(cod)

    # Verifica dei rimandi interni nel testo
    rimandi_rotti: list[str] = []
    titoli_set = set(titoli_bozza)
    for riga in (bozza or "").splitlines():
        ric = IP._riconosce_titolo(riga)
        if ric and ric[1] in titoli_set:
            continue  # riga di intestazione: definisce, non rimanda
        for m in _RE_CLAUSOLA_LIBERA.finditer(riga):
            tipo, num = m.group(1), m.group(2)
            chiavi = IP._normalizza_chiave_clausola(tipo, num)
            if chiavi and not any(k in clausole_definite for k in chiavi):
                etichetta = f"{tipo} {num}"
                if etichetta not in rimandi_rotti:
                    rimandi_rotti.append(etichetta)
    for cod in sorted(riferimenti_id_espliciti):
        if cod not in id_definiti:
            u = cod.upper()
            if u not in rimandi_rotti:
                rimandi_rotti.append(u)

    problemi = []
    for sm in sezioni_mancanti:
        problemi.append({"tipo": "sezione_mancante", "gravita": "alta", "sezione": sm,
                         "messaggio": f"Manca la sezione attesa «{sm}»."})
    for rr in rimandi_rotti:
        problemi.append({"tipo": "rimando_interno_rotto", "gravita": "media", "sezione": rr,
                         "messaggio": f"Rimando interno a «{rr}» non trovato nella bozza."})

    return {
        "ok": not problemi,
        "sezioni_mancanti": sezioni_mancanti,
        "rimandi_rotti": rimandi_rotti,
        "problemi": problemi,
    }


def _fonte_presente_nei_blocchi(contenuto: str, blocchi: list[dict]) -> bool:
    """Verifica deterministica se file, pagina o sezione citati compaiono nei blocchi forniti."""
    if not blocchi:
        return False
    files = _RE_FILE_DOC.findall(contenuto)
    pags = _RE_PAG_CITATA.findall(contenuto)
    clausole = [IP._normalizza_chiave_clausola(m.group(1), m.group(2))
                for m in _RE_CLAUSOLA_LIBERA.finditer(contenuto)]
    sigle = [m.group(1).lower() for m in _RE_SIGLA.finditer(contenuto)]

    for b in blocchi:
        bf_l = (b.get("file") or "").lower()
        bf_base = Path(bf_l).name
        bpag = (b.get("pagina") or "").lower()
        bsez = (b.get("sezione") or "").lower()
        btot = f"{bsez} {(b.get('testo') or '').lower()}"
        if files and not any(f.lower() == bf_l or f.lower() == bf_base for f in files):
            continue
        if pags and not any(p in bpag or f"pagina {p}" in btot for p in pags):
            continue
        if clausole:
            ok_cl = all(
                any(k.split(":", 1)[1] in btot for k in cl)
                for cl in clausole if cl
            )
            if not ok_cl:
                continue
        if sigle and not all(s in btot for s in sigle):
            continue
        return True
    return False


def _mappa_blocchi_provenienza(blocchi_forniti: list[dict]) -> dict[str, dict]:
    """Indicizza i blocchi forniti per ``bid`` (``B#``) e ``id_provenienza`` (``T#``, ``IMG#``)."""
    mappa: dict[str, dict] = {}
    for b in blocchi_forniti or ():
        if not isinstance(b, dict):
            continue
        if b.get("bid"):
            mappa[str(b["bid"]).upper()] = b
        if b.get("id_provenienza"):
            mappa[str(b["id_provenienza"]).upper()] = b
        testo_b = b.get("testo") or ""
        for m in _RE_MARCATORE_TAB_TESTO.finditer(testo_b):
            mappa.setdefault(m.group(1).upper(), b)
        for m in _RE_MARCATORE_FIG_TESTO.finditer(testo_b):
            mappa.setdefault(m.group(1).upper(), b)
    return mappa


def _blocco_e_estratto_visivo(blocco: dict) -> bool:
    if blocco.get("da_verificare"):
        return True
    if blocco.get("tipo_blocco") == "figura" or blocco.get("origine") == "estratto_visivo":
        return True
    return "estratto visivo" in (blocco.get("testo") or "").lower()


def _numero_presente(val_num: str, raw: set[str], norm: set[str]) -> bool:
    return val_num in raw or bool(_normalizza_numeri_varianti(val_num) & norm)


def _numeri_di(testi) -> tuple[set[str], set[str]]:
    raw: set[str] = set()
    norm: set[str] = set()
    for t in testi:
        r, n = _numeri_nel_testo(t)
        raw |= r
        norm |= n
    return raw, norm


def verifica_riferimenti_strutturati(testo: str, blocchi_forniti: list[dict], testi_noti=()) -> dict:
    """Verifica deterministicamente tutte le citazioni ``[B#]``, ``[T#]`` e ``[IMG#]`` e gli
    eventuali valori numerici attribuiti a una tabella, distinguendo i blocchi certi da quelli
    provenienti da ``estratto_visivo (da verificare)``.

    Un numero di una frase che cita una sola tabella si cerca in quella tabella. Se lì non c'è, non si segnala
    in due casi soltanto: compare in un altro blocco citato nella stessa frase, oppure la frase è un confronto
    (contiene anche un valore che nella tabella c'è) e il numero compare in ``testi_noti``, cioè nella bozza in
    revisione. È la forma di ogni rilievo giusto in «Revisiona bozza»: «la bozza dice 24 ore, [T1] impone 4 ore»
    (21/12/2026: prima veniva marcato «non riscontrato»). Resta segnalato «[T1] impone 30 giorni» quando 30 è
    solo nella bozza: attribuire alla tabella il numero della bozza è l'errore da trovare. Se nella frase non c'è
    nessun valore vero della tabella, si segnalano anche i numeri della bozza (la frase è sbagliata comunque).
    Rischio residuo noto:
    in «[T1] impone 30 giorni invece di 180», con 180 nella tabella e 30 nella bozza, i numeri invertiti non si
    vedono."""
    mappa = _mappa_blocchi_provenienza(blocchi_forniti)
    noti_raw, noti_norm = _numeri_di(t for t in testi_noti or () if isinstance(t, str))
    citazioni_certe: list[str] = []
    citazioni_visive: list[str] = []
    citazioni_inesistenti: list[str] = []
    valori_tabella_non_riscontrati: list[dict] = []

    for m in _RE_TAG_STRUTT.finditer(testo or ""):
        tag = m.group(1).upper()
        etichetta = f"[{tag}]"
        blocco = mappa.get(tag)
        if blocco is None:
            if etichetta not in citazioni_inesistenti:
                citazioni_inesistenti.append(etichetta)
            continue
        if tag.startswith("IMG") or _blocco_e_estratto_visivo(blocco):
            if etichetta not in citazioni_visive:
                citazioni_visive.append(etichetta)
        else:
            if etichetta not in citazioni_certe:
                citazioni_certe.append(etichetta)

    # Verifica rigorosa sui valori numerici esplicitamente associati a una tabella citata nella frase
    for frase in re.split(r"(?<=[.!?])\s+|\n+", testo or ""):
        tags_tab = list(dict.fromkeys(
            m.group(1).upper()
            for m in _RE_TAG_STRUTT.finditer(frase)
            if m.group(1).upper().startswith("T") and m.group(1).upper() in mappa
        ))
        if len(tags_tab) != 1:
            continue
        tid = tags_tab[0]
        testo_tab = mappa[tid].get("testo") or ""
        raw_tab, norm_tab = _numeri_nel_testo(testo_tab)
        altri = {id(b): b for t in dict.fromkeys(m.group(1).upper() for m in _RE_TAG_STRUTT.finditer(frase))
                 if (b := mappa.get(t)) is not None and b is not mappa[tid]}
        raw_altri, norm_altri = _numeri_di((b.get("testo") or "") for b in altri.values())
        valori = [(mv, mv.group("num_pre") or mv.group("num") or "") for mv in _RE_VALORE_NUM_UNITA.finditer(frase)]
        confronto = any(_numero_presente(n, raw_tab, norm_tab) for _mv, n in valori)
        for mv, val_num in valori:
            if _numero_presente(val_num, raw_tab, norm_tab) or _numero_presente(val_num, raw_altri, norm_altri) \
                    or (confronto and _numero_presente(val_num, noti_raw, noti_norm)):
                continue
            voce = {"tabella": f"[{tid}]", "valore": mv.group(0).strip()}
            if voce not in valori_tabella_non_riscontrati:
                valori_tabella_non_riscontrati.append(voce)

    return {
        "ok": (not citazioni_inesistenti) and (not valori_tabella_non_riscontrati),
        "citazioni_certe": citazioni_certe,
        "citazioni_da_estratto_visivo": citazioni_visive,
        "citazioni_inesistenti": citazioni_inesistenti,
        "valori_tabella_non_riscontrati": valori_tabella_non_riscontrati,
    }


def postcontrollo_output(testo: str, blocchi: list[dict], *, segreti=(), testi_noti=()) -> dict:
    """Post-controllo deterministico su citazioni (`[fonte: ...]`, `[Bn]`, `[Tn]`, `[IMGn]`),
    provenienza visiva e igiene segreti. `testi_noti`: vedi verifica_riferimenti_strutturati."""
    pulito, n_segreti = igiene_segreti(testo, segreti)
    mappa = _mappa_blocchi_provenienza(blocchi)
    verificate: list[str] = []
    non_riscontrate: list[str] = []
    da_estratto_visivo: list[str] = []

    def _sost_fonte(m: re.Match) -> str:
        originale = m.group(0)
        interno = m.group(1).strip()
        if _fonte_presente_nei_blocchi(interno, blocchi):
            if originale not in verificate:
                verificate.append(originale)
            return originale
        if originale not in non_riscontrate:
            non_riscontrate.append(originale)
        return f"{originale} [NON RISCONTRATO NEGLI ESTRATTI]"

    def _sost_tag(m: re.Match) -> str:
        tag = m.group(1).upper()
        originale = m.group(0)
        blocco = mappa.get(tag)
        if blocco is not None:
            if originale not in verificate:
                verificate.append(originale)
            if (tag.startswith("IMG") or _blocco_e_estratto_visivo(blocco)) and originale not in da_estratto_visivo:
                da_estratto_visivo.append(originale)
            return originale
        if originale not in non_riscontrate:
            non_riscontrate.append(originale)
        return f"{originale} [NON RISCONTRATO NEGLI ESTRATTI]"

    out = _RE_FONTE_PARENTESI.sub(_sost_fonte, pulito)
    out = _RE_TAG_STRUTT.sub(_sost_tag, out)
    verifica_strutt = verifica_riferimenti_strutturati(pulito, blocchi, testi_noti)
    return {
        "testo": out,
        "ok": not non_riscontrate,
        "citazioni_verificate": verificate,
        "citazioni_non_riscontrate": non_riscontrate,
        "citazioni_da_estratto_visivo": da_estratto_visivo,
        "verifica_strutturata": verifica_strutt,
        "segreti_oscurati": n_segreti,
    }


def esegui_pezzo_per_pezzo(
    modalita: str,
    sezioni: list[dict],
    indice: dict,
    stato: StatoLavorazione,
    chiama,
    *,
    budget_blocchi: int = 5000,
    segreti=(),
    bozza_esistente: str = "",
) -> dict:
    """Esegue creazione o revisione sezione per sezione con recupero 1-salto e stato compatto."""
    precontrollo = None
    if modalita == "revisione":
        id_noti = [k.split(":", 1)[1] for k in (indice.get("sigle_indicizzate") or {})] + stato.dati["id_assegnati"]
        fonti_note = [n.get("sezione", "") for n in (indice.get("nodi") or [])]
        precontrollo = precontrollo_bozza(
            bozza_esistente,
            [s["titolo"] for s in sezioni],
            fonti_note=fonti_note,
            id_noti=id_noti,
        )

    out_sezioni: list[dict] = []
    parti_testo: list[str] = []
    for sez in sezioni:
        titolo = sez["titolo"]
        query = sez.get("query") or titolo
        recupero = recupera_mirato(indice, query, budget_caratteri=budget_blocchi, espandi_un_salto=True)
        stato_comp = stato.riepilogo_compatto()
        prompt = (
            f"Modalità: {modalita}\n"
            f"Sezione corrente: {titolo}\n"
            f"Stato compatto precedente (JSON):\n{stato_comp}\n\n"
            f"Estratti pertinenti (con provenienza e rimandi a 1 salto):\n{recupero['testo']}"
        )
        risposta = chiama(sez, prompt, {"recupero": recupero, "stato": stato.dati})
        if isinstance(risposta, dict):
            testo_sez = str(risposta.get("testo") or "")
            nuovi_id = risposta.get("nuovi_id") or ()
            decisioni = risposta.get("decisioni") or ()
            riferimenti = risposta.get("riferimenti") or ()
            da_verif = risposta.get("da_verificare") or ()
        else:
            testo_sez = str(risposta or "")
            nuovi_id = decisioni = riferimenti = da_verif = ()

        post = postcontrollo_output(testo_sez, recupero["blocchi"], segreti=segreti)
        stato.registra_passo(
            titolo,
            nuovi_id=nuovi_id,
            decisioni=decisioni,
            riferimenti=riferimenti,
            da_verificare=list(da_verif) + list(post["citazioni_non_riscontrate"]),
        )
        out_sezioni.append({
            "titolo": titolo,
            "testo": post["testo"],
            "postcontrollo": post,
            "blocchi_usati": len(recupero["blocchi"]),
        })
        parti_testo.append(f"## {titolo}\n\n{post['testo']}")

    return {
        "modalita": modalita,
        "precontrollo": precontrollo,
        "sezioni": out_sezioni,
        "testo": "\n\n".join(parti_testo),
        "stato": stato.dati,
    }
