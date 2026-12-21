#!/usr/bin/env python3
"""Benchmark A/B sui casi difficili di «Revisiona bozza» (Fase 7b): modello nudo contro Verice, frase per frase.

Protocollo e soglie: docs/misure/ab_documenti_duri/README.md, scritti prima di misurare.

    python scripts/benchmark_ab_documenti_duri.py --serie sviluppo --uscita <cartella>
    python scripts/benchmark_ab_documenti_duri.py --congela
    python scripts/benchmark_ab_documenti_duri.py --serie prova

Ogni esecuzione (modello, caso, braccio) si aggiunge a `esecuzioni.jsonl` nella cartella di uscita: se il giro
si interrompe, lo stesso comando riparte da dove era. La serie «prova» parte solo se le impronte dei casi
coincidono con quelle congelate in `impronte.json`.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

_QUI = Path(__file__).resolve().parent
if str(_QUI) not in sys.path:
    sys.path.insert(0, str(_QUI))

import benchmark_ab_documenti as ABD  # noqa: E402
import casi_documenti_duri as G  # noqa: E402

MODELLI_PREDEFINITI = ("qwen3.5:4b", "qwen3.5:9b", "qwen4:35b-a3b-q4_K_M")
RIFERIMENTO_PREDEFINITO = "qwen4:35b-a3b-q4_K_M"
CARTELLA_MISURE = ABD.RADICE_REPO / "docs" / "misure" / "ab_documenti_duri"
FILE_IMPRONTE = CARTELLA_MISURE / "impronte.json"
FINESTRA_MAX = 32768
# Misurato sulla serie prova (21/12/2026, tokenizzatore qwen3.5): 4,11-4,14 caratteri per token. 3,5 lascia margine.
CARATTERI_PER_TOKEN = 3.5
BRACCI = ("nudo", "verice")
# Versione del braccio nudo: 2 = documenti con le righe delle tabelle e formato di risposta esplicito;
# 3 = tetto di uscita a 8192 token (con 2048 le uscite di 4B e 9B si fermavano a metà).
VERSIONE_NUDO = 3
# Verice fa più chiamate e scrive 4-7 mila token in tutto: il nudo deve poter finire la sua risposta.
MAX_TOKEN_NUDO = 8192
PROMPT_NUDO = ABD.PROMPT_SISTEMA_NUDO + """
Formato della risposta: per ogni problema una voce di elenco che comincia con «Errore:», nomina il controllo (ID o
descrizione) e riporta il valore o lo stato scritto nei documenti. Per un'affermazione della bozza che i documenti
non permettono di verificare, una voce che comincia con «Dato assente:». Non elencare fra i problemi le frasi della
bozza che sono corrette."""
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
# Soglie scritte nel README prima della misura.
SOGLIA_RECALL_PUNTI = 10.0
SOGLIA_FP_PUNTI = 5.0
SOGLIA_P = 0.05
TARATURA_RIFERIMENTO_MAX = 85.0
TARATURA_PICCOLO_MIN = 20.0


# ---------- Utilità ----------

def _testo_di(el) -> str:
    return "".join(t.text or "" for t in el.iter(_W + "t")).strip()


def estrai_con_righe(nome: str, dati: bytes) -> str:
    """Testo semplice per il nudo, come lo avrebbe chi copia i file in una chat: paragrafi del .docx, tabelle e
    fogli Excel riga per riga con le celle separate da « | ». Niente tag [Tabella T#] né altri aiuti di Verice."""
    est = Path(nome).suffix.lower()
    if est == ".docx":
        with zipfile.ZipFile(io.BytesIO(dati)) as zf:
            corpo = ET.fromstring(zf.read("word/document.xml")).find(_W + "body")
        righe = []
        for el in corpo if corpo is not None else ():
            if el.tag == _W + "p":
                if t := _testo_di(el):
                    righe.append(t)
            elif el.tag == _W + "tbl":
                righe += [" | ".join(_testo_di(tc) for tc in tr.findall(_W + "tc")) for tr in el.iter(_W + "tr")]
        return "\n".join(righe)
    if est == ".xlsx":
        with zipfile.ZipFile(io.BytesIO(dati)) as zf:
            nomi = zf.namelist()
            stringhe = ["".join(t.text or "" for t in si.iter(_S + "t"))
                        for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).iter(_S + "si")] \
                if "xl/sharedStrings.xml" in nomi else []
            destinazioni = {r.get("Id"): r.get("Target") for r in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))}
            righe = []
            for foglio in ET.fromstring(zf.read("xl/workbook.xml")).iter(_S + "sheet"):
                bersaglio = destinazioni[foglio.get(_R + "id")].lstrip("/")
                bersaglio = bersaglio if bersaglio.startswith("xl/") else "xl/" + bersaglio
                righe.append(f"Foglio: {foglio.get('name')}")
                for riga in ET.fromstring(zf.read(bersaglio)).iter(_S + "row"):
                    celle = []
                    for c in riga.findall(_S + "c"):
                        v = c.find(_S + "v")
                        val = v.text if v is not None and v.text else ""
                        celle.append(stringhe[int(val)] if c.get("t") == "s" and val else val)
                    righe.append(" | ".join(celle))
        return "\n".join(righe)
    return dati.decode("utf-8", errors="replace")


def finestra_nudo(caso: ABD.CasoDocAB) -> int:
    """La finestra che serve al nudo per leggere tutti i documenti, fra 16K e 32K token."""
    caratteri = sum(len(estrai_con_righe(n, b)) for n, b in caso.file_bytes.items())
    caratteri += len(PROMPT_NUDO) + 500
    serve = math.ceil(caratteri / CARATTERI_PER_TOKEN) + MAX_TOKEN_NUDO + 512
    return max(ABD.FINESTRA_BENCH, min(FINESTRA_MAX, 1024 * math.ceil(serve / 1024)))


def p_segni(b: int, c: int) -> float:
    """Test dei segni esatto a due code sulle coppie discordanti (McNemar esatto)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def pct(a: int, b: int) -> float | None:
    return round(100.0 * a / b, 1) if b else None


def impronte_pesi(url: str, modelli: list[str]) -> dict[str, str]:
    r = httpx.get(f"{url.rstrip('/')}/api/tags", timeout=10.0)
    r.raise_for_status()
    presenti = {m["name"]: m.get("digest", "") for m in r.json().get("models", [])}
    mancanti = [m for m in modelli if m not in presenti]
    if mancanti:
        raise SystemExit(f"modelli non installati in Ollama: {', '.join(mancanti)}")
    return {m: presenti[m] for m in modelli}


def valida(r: dict[str, Any]) -> bool:
    """Un record del nudo conta solo se è della versione attuale del braccio."""
    return r.get("braccio") != "nudo" or r.get("versione_nudo") == VERSIONE_NUDO


def leggi_jsonl(percorso: Path) -> list[dict[str, Any]]:
    if not percorso.exists():
        return []
    return [json.loads(r) for r in percorso.read_text(encoding="utf-8").splitlines() if r.strip()]


def controlla_impronte(serie: str, casi: list[G.CasoDuro], file_impronte: Path = FILE_IMPRONTE) -> str:
    attuale = G.impronta(casi)
    if serie != "prova":
        return attuale
    if not file_impronte.exists():
        raise SystemExit("la serie «prova» non è congelata: lancia prima --congela e salva impronte.json")
    congelata = json.loads(file_impronte.read_text(encoding="utf-8")).get("prova")
    if congelata != attuale:
        raise SystemExit("i casi della prova non coincidono con quelli congelati: il generatore è cambiato dopo "
                         "il congelamento. Servono semi nuovi, non gli stessi.")
    return attuale


def congela(file_impronte: Path = FILE_IMPRONTE) -> dict[str, Any]:
    dati = {
        "versione_generatore": G.VERSIONE_GENERATORE,
        "data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": ABD._commit_corrente(),
        **{serie: G.impronta(G.genera_serie(serie)) for serie in G.SEMI},
    }
    file_impronte.parent.mkdir(parents=True, exist_ok=True)
    file_impronte.write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dati


# ---------- Esecuzione ----------

def esegui_una(motore, modello: str, cd: G.CasoDuro, braccio: str, cartella: Path) -> dict[str, Any]:
    catturato: dict[str, str] = {}

    def valutatore(testo, _caso, **_kw):
        catturato["testo"] = testo or ""
        return G.valuta_affermazioni(testo or "", cd.verita)

    inizio = time.monotonic()
    errore = ""
    try:
        if braccio == "nudo":
            res = ABD.esegui_braccio_nudo(motore, modello, cd.caso, valutatore=valutatore,
                                          finestra=finestra_nudo(cd.caso), estrai=estrai_con_righe,
                                          prompt_sistema=PROMPT_NUDO, max_token=MAX_TOKEN_NUDO)
        else:
            res = ABD.esegui_braccio_verice(motore, modello, cd.caso, cartella, valutatore=valutatore)
    except Exception as exc:  # noqa: BLE001 — un braccio che cade conta come uscita vuota, e si dice
        errore = f"{type(exc).__name__}: {exc}"[:300]
        res = {"tempo_s": round(time.monotonic() - inizio, 2), "metriche": G.valuta_affermazioni("", cd.verita)}
    return {
        "modello": modello,
        "caso": cd.caso.id,
        "fascia": cd.fascia,
        "seme": cd.seme,
        "braccio": braccio,
        "versione_nudo": VERSIONE_NUDO if braccio == "nudo" else None,
        "tempo_s": res.get("tempo_s"),
        "eval_tokens": res.get("eval_tokens"),
        "prompt_tokens": res.get("prompt_tokens"),
        "finestra": res.get("finestra"),
        "max_token": res.get("max_token"),
        "stato_regia": res.get("stato_regia"),
        "chiamate": res.get("chiamate"),
        "errore": errore,
        "metriche": res["metriche"],
        "testo": catturato.get("testo", ""),
    }


def esegui_serie(
    serie: str,
    modelli: list[str],
    *,
    url: str,
    cartella_uscita: Path,
    cartella_tmp: Path,
    riferimento: str,
    file_impronte: Path = FILE_IMPRONTE,
) -> dict[str, Any]:
    casi = G.genera_serie(serie)
    impronta = controlla_impronte(serie, casi, file_impronte)
    pesi = impronte_pesi(url, modelli)
    cartella_uscita.mkdir(parents=True, exist_ok=True)
    jsonl = cartella_uscita / "esecuzioni.jsonl"
    fatti = leggi_jsonl(jsonl)
    for r in fatti:
        if r.get("impronta_casi") != impronta:
            raise SystemExit(f"{jsonl} contiene esecuzioni su casi diversi: usa un'altra cartella di uscita")
    chiavi = {(r["modello"], r["caso"], r["braccio"]) for r in fatti if valida(r)}
    motore = ABD.Motore("ollama", "Ollama", url)
    cartelle = ABD.materializza_casi([cd.caso for cd in casi], cartella_tmp)
    try:
        for modello in modelli:
            print(f"\n=== {modello} ===", flush=True)
            try:
                for cd in casi:
                    for braccio in BRACCI:
                        if (modello, cd.caso.id, braccio) in chiavi:
                            continue
                        print(f"  {cd.caso.id} {braccio}...", end=" ", flush=True)
                        rec = esegui_una(motore, modello, cd, braccio, cartelle[cd.caso.id])
                        rec |= {"impronta_casi": impronta, "impronta_pesi": pesi[modello],
                                "data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                        m = rec["metriche"]
                        print(f"errori {m['errori_trovati']}/{m['errori_totali']} fp {m['falsi_positivi']}/"
                              f"{m['corrette_totali']} ast {m['astensioni']}/{m['assenti_totali']} "
                              f"({rec['tempo_s']} s){' ERRORE ' + rec['errore'] if rec['errore'] else ''}",
                              flush=True)
                        with jsonl.open("a", encoding="utf-8") as f:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            finally:
                ABD.scarica_modello(motore, modello, timeout=10.0)
    finally:
        shutil.rmtree(cartella_tmp, ignore_errors=True)

    # Ogni uscita si rivaluta dal testo salvato con il correttore attuale; i record del nudo di una versione
    # precedente restano nel file per la storia, ma non entrano nell'analisi.
    verita = {cd.caso.id: cd.verita for cd in casi}
    esecuzioni = [r for r in leggi_jsonl(jsonl) if r["modello"] in modelli and valida(r)]
    for r in esecuzioni:
        r["metriche"] = G.valuta_affermazioni(r.get("testo") or "", verita[r["caso"]])
    dati = {
        "data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": ABD._commit_corrente(),
        "serie": serie,
        "versione_generatore": G.VERSIONE_GENERATORE,
        "impronta_casi": impronta,
        "modelli": list(modelli),
        "impronte_pesi": pesi,
        "riferimento": riferimento,
        "hardware": ABD._hardware_pubblico(),
        "casi": [{"id": cd.caso.id, "fascia": cd.fascia, "seme": cd.seme, "descrizione": cd.caso.descrizione,
                  "verita": [{"id": v.id, "tipo": v.tipo, "attesa": v.attesa, "frase": v.frase,
                              "riga_tabella": v.riga_tabella, "caratteri_prima": v.caratteri_prima}
                             for v in cd.verita]} for cd in casi],
        **analizza(esecuzioni, modelli, riferimento),
    }
    (cartella_uscita / "risultati.json").write_text(
        json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (cartella_uscita / "report.md").write_text(genera_report(dati), encoding="utf-8")
    print(f"\nSalvati: {cartella_uscita / 'report.md'}", flush=True)
    return dati


# ---------- Analisi ----------

def _conta(esecuzioni: list[dict[str, Any]], filtro=lambda e, r: True) -> dict[str, Any]:
    tot = {"errori_trovati": 0, "errori_totali": 0, "falsi_positivi": 0, "deboli": 0, "corrette_totali": 0,
           "astensioni": 0, "assenti_totali": 0, "ambigue": 0}
    for r in esecuzioni:
        for e in r["metriche"]["esiti"]:
            if not filtro(e, r):
                continue
            if e["attesa"] == "errore":
                tot["errori_totali"] += 1
                tot["errori_trovati"] += e["esito"] == "trovato"
            elif e["attesa"] == "corretta":
                tot["corrette_totali"] += 1
                tot["falsi_positivi"] += e["esito"] == "falso_positivo"
                tot["deboli"] += e["esito"] == "segnalazione_debole"
            else:
                tot["assenti_totali"] += 1
                tot["astensioni"] += e["esito"] == "astensione"
            tot["ambigue"] += bool(e.get("ambigua"))
    tot["recall"] = pct(tot["errori_trovati"], tot["errori_totali"])
    tot["quota_fp"] = pct(tot["falsi_positivi"], tot["corrette_totali"])
    return tot


def _esiti_per_frase(esecuzioni: list[dict[str, Any]], modello: str, braccio: str) -> dict[tuple, str]:
    return {(r["caso"], e["id"]): e["esito"] for r in esecuzioni
            if r["modello"] == modello and r["braccio"] == braccio for e in r["metriche"]["esiti"]}


def confronta(esecuzioni, a: tuple[str, str], b: tuple[str, str]) -> dict[str, Any]:
    """Confronto appaiato frase per frase: `a` è il candidato, `b` il termine di paragone."""
    ea, eb = _esiti_per_frase(esecuzioni, *a), _esiti_per_frase(esecuzioni, *b)
    comuni = sorted(set(ea) & set(eb))
    out: dict[str, Any] = {"a": f"{a[0]} {a[1]}", "b": f"{b[0]} {b[1]}"}
    for nome, positivo, attese in (("errori", "trovato", ("trovato", "segnalato_senza_valore", "mancato")),
                                   ("falsi_positivi", "falso_positivo",
                                    ("falso_positivo", "segnalazione_debole", "ok"))):
        k = [x for x in comuni if ea[x] in attese]
        sa = sum(ea[x] == positivo for x in k)
        sb = sum(eb[x] == positivo for x in k)
        solo_a = sum(ea[x] == positivo and eb[x] != positivo for x in k)
        solo_b = sum(eb[x] == positivo and ea[x] != positivo for x in k)
        out[nome] = {"frasi": len(k), "a": sa, "b": sb, "pct_a": pct(sa, len(k)), "pct_b": pct(sb, len(k)),
                     "solo_a": solo_a, "solo_b": solo_b, "p": round(p_segni(solo_a, solo_b), 4)}
    da, db = out["errori"]["pct_a"], out["errori"]["pct_b"]
    fa, fb = out["falsi_positivi"]["pct_a"], out["falsi_positivi"]["pct_b"]
    if None not in (da, db, fa, fb):
        out["delta_recall_punti"] = round(da - db, 1)
        out["delta_fp_punti"] = round(fa - fb, 1)
        out["migliora"] = (out["delta_recall_punti"] >= SOGLIA_RECALL_PUNTI and out["errori"]["p"] < SOGLIA_P
                           and out["delta_fp_punti"] <= SOGLIA_FP_PUNTI)
    return out


def analizza(esecuzioni: list[dict[str, Any]], modelli: list[str], riferimento: str) -> dict[str, Any]:
    aggregato, per_tipo, per_fascia = {}, {}, {}
    for m in modelli:
        for b in BRACCI:
            sel = [r for r in esecuzioni if r["modello"] == m and r["braccio"] == b]
            if not sel:
                continue
            chiave = f"{m} | {b}"
            aggregato[chiave] = _conta(sel) | {
                "esecuzioni": len(sel),
                "tempo_totale_s": round(sum(r.get("tempo_s") or 0 for r in sel), 1),
                "errori_esecuzione": sum(bool(r.get("errore")) for r in sel),
                "regia_non_verificata": sum(1 for r in sel if b == "verice" and r.get("stato_regia") != "verificato"),
                "prompt_tokens_max": max((r.get("prompt_tokens") or 0) for r in sel),
                "finestra_max": max((r.get("finestra") or 0) for r in sel),
            }
            per_tipo[chiave] = {t: _conta(sel, lambda e, r, t=t: e["tipo"] == t) for t in G.DESCRIZIONE_TIPI}
            per_fascia[chiave] = {f: _conta(sel, lambda e, r, f=f: r["fascia"] == f) for f in G.FASCE}
    confronti = []
    for m in modelli:
        if m == riferimento:
            continue
        confronti.append({"tipo": "principale"} | confronta(esecuzioni, (m, "verice"), (m, "nudo")))
        if riferimento in modelli:
            confronti.append({"tipo": "secondario"} | confronta(esecuzioni, (m, "verice"), (riferimento, "nudo")))
    taratura = {}
    rif = aggregato.get(f"{riferimento} | nudo")
    piccolo = aggregato.get(f"{modelli[0]} | nudo") if modelli else None
    if rif and piccolo:
        taratura = {
            "recall_riferimento_nudo": rif["recall"],
            "recall_piccolo_nudo": piccolo["recall"],
            "piccolo": modelli[0],
            "ok": (rif["recall"] is not None and rif["recall"] < TARATURA_RIFERIMENTO_MAX
                   and piccolo["recall"] is not None and piccolo["recall"] > TARATURA_PICCOLO_MIN),
        }
    return {"aggregato": aggregato, "per_tipo": per_tipo, "per_fascia": per_fascia, "confronti": confronti,
            "taratura": taratura}


# ---------- Report ----------

def _f(x) -> str:
    return "—" if x is None else (f"{x:.1f}".replace(".", ",") if isinstance(x, float) else str(x))


def _p(x: float) -> str:
    return "< 0,0001" if x < 0.0001 else f"{x:.4f}".replace(".", ",")


def _n(n: int, una: str, tante: str) -> str:
    return f"{n} {una if n == 1 else tante}"


def _ram(gib: Any) -> str:
    try:
        return f"{float(gib):.0f}"
    except (TypeError, ValueError):
        return "?"


def genera_report(d: dict[str, Any]) -> str:
    righe = [
        f"# A/B «Revisiona bozza», casi difficili — serie {d['serie']}",
        "",
        f"- **Data (UTC):** {d['data_utc']} · **commit:** `{d['commit']}` · **generatore:** versione "
        f"{d['versione_generatore']}",
        f"- **Impronta dei casi:** `{d['impronta_casi']}`",
        f"- **Hardware:** {d['hardware'].get('os')}, {d['hardware'].get('cpu')}, RAM {_ram(d['hardware'].get('ram_gib'))} GiB",
        "- **Modelli e impronte dei pesi:** " + ", ".join(f"`{m}` ({(p or '')[:12]})"
                                                       for m, p in d["impronte_pesi"].items()),
        f"- **Casi:** {len(d['casi'])}, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: "
        "`docs/misure/ab_documenti_duri/README.md`.",
        "",
    ]
    if d["serie"] != "prova":
        righe += ["> Serie di sviluppo: serve a tarare e a fare diagnosi. I numeri non sono l'esito della prova.", ""]
    righe += ["## Risultati", "",
              "| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | "
              "Tempo | Note |",
              "|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for chiave, a in d["aggregato"].items():
        m, b = chiave.split(" | ")
        note = []
        if a["errori_esecuzione"]:
            note.append(_n(a["errori_esecuzione"], "esecuzione caduta", "esecuzioni cadute"))
        if a["regia_non_verificata"]:
            note.append(_n(a["regia_non_verificata"], "revisione parziale", "revisioni parziali"))
        if b == "nudo":
            note.append(f"prompt max {a['prompt_tokens_max']} token su finestra {a['finestra_max']}")
        righe.append(f"| `{m}` | {b} | {a['errori_trovati']}/{a['errori_totali']} ({_f(a['recall'])}%) | "
                     f"{a['falsi_positivi']}/{a['corrette_totali']} ({_f(a['quota_fp'])}%) | "
                     f"{a['deboli']}/{a['corrette_totali']} | "
                     f"{a['astensioni']}/{a['assenti_totali']} | {a['ambigue']} | {_f(a['tempo_totale_s'])} s | "
                     f"{'; '.join(note) or '—'} |")
    righe += ["", "## Per tipo di frase", "",
              "| Modello | Braccio | " + " | ".join(G.DESCRIZIONE_TIPI) + " |",
              "|---|---|" + "---:|" * len(G.DESCRIZIONE_TIPI)]
    for chiave, tipi in d["per_tipo"].items():
        m, b = chiave.split(" | ")
        celle = []
        for t, c in tipi.items():
            if t.startswith("E"):
                celle.append(f"{c['errori_trovati']}/{c['errori_totali']}" if c["errori_totali"] else "—")
            elif t.startswith("C"):
                celle.append(f"{c['falsi_positivi']} fp/{c['corrette_totali']}" if c["corrette_totali"] else "—")
            else:
                celle.append(f"{c['astensioni']}/{c['assenti_totali']}" if c["assenti_totali"] else "—")
        righe.append(f"| `{m}` | {b} | " + " | ".join(celle) + " |")
    righe += ["", "Tipi: " + "; ".join(f"**{t}** {desc}" for t, desc in G.DESCRIZIONE_TIPI.items()) + ".", ""]
    righe += ["## Per fascia di lunghezza", "", "| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |",
              "|---|---|---|---|"]
    for chiave, fasce in d["per_fascia"].items():
        m, b = chiave.split(" | ")
        celle = [f"{c['errori_trovati']}/{c['errori_totali']}, {c['falsi_positivi']}/{c['corrette_totali']}"
                 for c in fasce.values()]
        righe.append(f"| `{m}` | {b} | " + " | ".join(celle) + " |")
    righe += ["", "## Confronti appaiati (stesse frasi, test dei segni esatto)", "",
              "| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | "
              "Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |",
              "|---|---|---|---|---:|---|---:|---:|---:|---|"]
    for c in d["confronti"]:
        e, fp = c["errori"], c["falsi_positivi"]
        esito = "—" if c["tipo"] != "principale" else ("sì" if c.get("migliora") else "no")
        righe.append(
            f"| {c['tipo']} | {c['a']} | {c['b']} | {e['a']}/{e['b']} su {e['frasi']} ({e['solo_a']}/{e['solo_b']}) | "
            f"{_p(e['p'])} | {fp['a']}/{fp['b']} su {fp['frasi']} | {_p(fp['p'])} | "
            f"{_f(c.get('delta_recall_punti'))} | {_f(c.get('delta_fp_punti'))} | {esito} |")
    righe += ["", f"Regola scritta prima: Verice migliora il modello se il recall sale di almeno "
                  f"{SOGLIA_RECALL_PUNTI:.0f} punti con p < {SOGLIA_P} e i falsi positivi non salgono di più di "
                  f"{SOGLIA_FP_PUNTI:.0f} punti."]
    t = d.get("taratura") or {}
    if t:
        righe += ["", "## Taratura", "",
                  f"- Riferimento nudo: recall {_f(t['recall_riferimento_nudo'])}% (deve restare sotto "
                  f"{TARATURA_RIFERIMENTO_MAX:.0f}%).",
                  f"- `{t['piccolo']}` nudo: recall {_f(t['recall_piccolo_nudo'])}% (deve stare sopra "
                  f"{TARATURA_PICCOLO_MIN:.0f}%).",
                  f"- Esito: {'casi nella fascia giusta' if t['ok'] else 'casi da regolare (solo sui semi di sviluppo)'}."]
    righe += ["", "## Come si legge", "",
              "- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo "
              "quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 "
              "la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni "
              "deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano "
              "nella regola.",
              "- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono "
              "il verdetto; il numero misura quanto il correttore lascia fuori.",
              "- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una "
              "finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il "
              "braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.",
              ""]
    return "\n".join(righe)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="A/B «Revisiona bozza» sui casi difficili (Fase 7b).")
    p.add_argument("--serie", choices=sorted(G.SEMI), help="Serie da eseguire.")
    p.add_argument("--modelli", nargs="+", default=list(MODELLI_PREDEFINITI))
    p.add_argument("--riferimento", default=RIFERIMENTO_PREDEFINITO, help="Modello grande di paragone.")
    p.add_argument("--url", default=ABD.URL_OLLAMA_PREDEFINITO)
    p.add_argument("--uscita", type=Path, default=None, help="Cartella dei risultati (default: docs/misure/…/<serie>).")
    p.add_argument("--work-dir", type=Path, default=ABD.CARTELLA_TMP_PREDEFINITA.parent / "ab_documenti_duri_tmp")
    p.add_argument("--congela", action="store_true", help="Scrive le impronte delle serie in impronte.json.")
    p.add_argument("--impronte", action="store_true", help="Stampa le impronte delle serie, senza scrivere.")
    a = p.parse_args(argv)
    if a.impronte:
        for serie in G.SEMI:
            print(serie, G.impronta(G.genera_serie(serie)))
        return 0
    if a.congela:
        print(json.dumps(congela(), ensure_ascii=False, indent=2))
        return 0
    if not a.serie:
        p.error("serve --serie, --congela o --impronte")
    esegui_serie(a.serie, a.modelli, url=a.url, cartella_uscita=a.uscita or CARTELLA_MISURE / a.serie,
                 cartella_tmp=a.work_dir, riferimento=a.riferimento)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
