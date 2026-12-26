#!/usr/bin/env python3
"""Benchmark A/B sui casi difficili di «Revisiona bozza» (Fase 7b): modello nudo contro Verice, frase per frase.

Protocollo e soglie: docs/misure/ab_documenti_duri/README.md, scritti prima di misurare.

    python scripts/benchmark_ab_documenti_duri.py --serie sviluppo --uscita <cartella>
    python scripts/benchmark_ab_documenti_duri.py --congela
    python scripts/benchmark_ab_documenti_duri.py --serie prova
    python scripts/benchmark_ab_documenti_duri.py --serie prova2          # Fase 7c, con il braccio «verice_prima»
    python scripts/benchmark_ab_documenti_duri.py --serie prova2_lunghi   # Fase 7c, solo verice e verice_prima
    python scripts/benchmark_ab_documenti_duri.py --correzione-7c prova2 prova2_lunghi
    python scripts/benchmark_ab_documenti_duri.py --serie prova3          # Fase 7d, con il braccio «verice_7c»
    python scripts/benchmark_ab_documenti_duri.py --serie prova3_extra    # Fase 7d, solo la coppia, 4B e 9B
    python scripts/benchmark_ab_documenti_duri.py --fase-7d prova3 prova3_extra

Ogni esecuzione (modello, caso, braccio) si aggiunge a `esecuzioni.jsonl` nella cartella di uscita: se il giro
si interrompe, lo stesso comando riparte da dove era, e rifà le esecuzioni cadute. Le serie «prova*» partono solo
se le impronte dei casi coincidono con quelle congelate in `impronte.json`.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

_QUI = Path(__file__).resolve().parent
if str(_QUI) not in sys.path:
    sys.path.insert(0, str(_QUI))

import benchmark_ab_documenti as ABD  # noqa: E402
import casi_documenti_duri as G  # noqa: E402
from verice import documenti_mirati as DM  # noqa: E402
from verice.vestiti.grc import verifica_affermazioni as VA  # noqa: E402

MODELLI_PREDEFINITI = ("qwen3.5:4b", "qwen3.5:9b", "qwen4:35b-a3b-q4_K_M")
RIFERIMENTO_PREDEFINITO = "qwen4:35b-a3b-q4_K_M"
CARTELLA_MISURE = ABD.RADICE_REPO / "docs" / "misure" / "ab_documenti_duri"
FILE_IMPRONTE = CARTELLA_MISURE / "impronte.json"
FINESTRA_MAX = 32768
# Misurato sulla serie prova (21/12/2026, tokenizzatore qwen3.5): 4,11-4,14 caratteri per token. 3,5 lascia margine.
CARATTERI_PER_TOKEN = 3.5
# verice_prima (Fase 7c): Verice senza l'estratto delle tabelle per righe e senza il controllo sulle assenze, solo
# sui casi lunghi, per il confronto appaiato «Verice dopo contro Verice prima» sulle stesse frasi.
# verice_7c (Fase 7d): Verice senza il giudice tabellare e senza l'arbitrato. Con «verice» forma una coppia: si
# eseguono e si rifanno insieme, e le chiamate identiche si fanno una volta sola (vedi `risposte_condivise`).
BRACCI = ("nudo", "verice", "verice_prima", "verice_7c")
COPPIA_7D = ("verice_7c", "verice")
BRACCI_SOLO_LUNGA = frozenset({"verice_prima"})
# Bracci di una serie quando non si sceglie con --bracci: la prova della 7b resta com'era. prova2_lunghi serve solo
# al confronto Verice dopo/prima della 7c.
BRACCI_PREDEFINITI = {"prova2": ("nudo", "verice", "verice_prima"), "prova2_lunghi": ("verice", "verice_prima"),
                      "prova3": ("nudo", *COPPIA_7D), "prova3_extra": COPPIA_7D}
BRACCI_BASE = ("nudo", "verice")
# Modelli di una serie quando non si sceglie con --modelli: la regola della 7c riguarda il 9B e il 35B.
MODELLI_PREDEFINITI_SERIE = {"prova2_lunghi": ("qwen3.5:9b", "qwen4:35b-a3b-q4_K_M"),
                             "prova3_extra": ("qwen3.5:4b", "qwen3.5:9b")}
# Un braccio che solleva un'eccezione (timeout del server, per esempio) si riprova una volta: dipende solo
# dall'eccezione, mai dall'esito. Se cade anche la seconda volta il caso esce dai confronti appaiati.
TENTATIVI = 2
# Il primo caricamento di un modello grande può superare il timeout di una chiamata (21/12/2026: 35B in timeout a
# 300 s alla prima chiamata della serie di sviluppo): si carica prima, con la finestra del braccio Verice.
TIMEOUT_PRECARICA_S = 900.0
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
# Fase 7c, scritte nel README prima della misura: la correzione funziona se, sulla fascia lunga, i falsi positivi di
# Verice dopo calano rispetto a Verice prima con p < SOGLIA_P e gli errori trovati non calano di più di 5 punti.
SOGLIA_CALO_RECALL_CORREZIONE = 5.0
# Fase 7d, scritte nel README prima della misura: falsi positivi, e falsi positivi più segnalazioni deboli, in calo con
# p < SOGLIA_P; errori trovati in calo di SOGLIA_CALO_RECALL_CORREZIONE punti al massimo; rilievi ritirati o declassati
# su frasi davvero sbagliate non più di così.
MAX_ARBITRATI_SBAGLIATI = 1
MODELLI_REGOLA_7D = ("qwen3.5:4b", "qwen3.5:9b")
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


def _chiave(r: dict[str, Any]) -> tuple[str, str, str]:
    return r["modello"], r["caso"], r["braccio"]


def ultimi_record(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Un record per (modello, caso, braccio): l'ultimo del file, ma uno riuscito vince su uno caduto. I record caduti
    restano nel jsonl per la storia; quando la stessa cella è stata rifatta, l'analisi usa quella rifatta."""
    scelti: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in records:
        prima = scelti.get(_chiave(r))
        if prima is None or not r.get("errore") or prima.get("errore"):
            scelti[_chiave(r)] = r
    return list(scelti.values())


def controlla_impronte(serie: str, casi: list[G.CasoDuro], file_impronte: Path = FILE_IMPRONTE) -> str:
    attuale = G.impronta(casi)
    if not serie.startswith("prova"):
        return attuale
    if not file_impronte.exists():
        raise SystemExit(f"la serie «{serie}» non è congelata: lancia prima --congela e salva impronte.json")
    congelata = json.loads(file_impronte.read_text(encoding="utf-8")).get(serie)
    if congelata is None:
        raise SystemExit(f"la serie «{serie}» non è congelata: lancia prima --congela e salva impronte.json")
    if congelata != attuale:
        raise SystemExit(f"i casi della serie «{serie}» non coincidono con quelli congelati: il generatore è "
                         "cambiato dopo il congelamento. Servono semi nuovi, non gli stessi.")
    return attuale


def congela(file_impronte: Path = FILE_IMPRONTE) -> dict[str, Any]:
    """Aggiunge a `impronte.json` le serie che mancano e non riscrive quelle già congelate: se un'impronta scritta non
    coincide con i casi di oggi, il generatore è cambiato e si ferma senza scrivere niente."""
    esistenti: dict[str, Any] = {}
    if file_impronte.exists():
        esistenti = json.loads(file_impronte.read_text(encoding="utf-8"))
    if esistenti and esistenti.get("versione_generatore") != G.VERSIONE_GENERATORE:
        raise SystemExit(f"impronte.json è della versione {esistenti.get('versione_generatore')} del generatore, "
                         f"non della {G.VERSIONE_GENERATORE}: servono semi nuovi e un file nuovo.")
    attuali = {serie: G.impronta(G.genera_serie(serie)) for serie in G.SEMI}
    diverse = [s for s, imp in attuali.items() if s in esistenti and esistenti[s] != imp]
    if diverse:
        raise SystemExit(f"impronte diverse da quelle congelate per {', '.join(diverse)}: il generatore è cambiato "
                         "dopo il congelamento. Niente è stato scritto.")
    nuove = [s for s in attuali if s not in esistenti]
    if esistenti and not nuove:
        return esistenti
    quando = {"data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "commit": ABD._commit_corrente()}
    if not esistenti:
        dati = {"versione_generatore": G.VERSIONE_GENERATORE, **quando, **attuali}
    else:
        dati = dict(esistenti)
        aggiunte = dict(dati.get("aggiunte") or {})
        for s in nuove:
            dati[s] = attuali[s]
            aggiunte[s] = quando
        dati["aggiunte"] = aggiunte
    file_impronte.parent.mkdir(parents=True, exist_ok=True)
    file_impronte.write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dati


# ---------- Esecuzione ----------

_RE_RITIRATI = re.compile(rf"^## {re.escape(ABD.RFA.TITOLO_RITIRATI)}[ \t]*\n.*?(?=^## |\Z)", re.MULTILINE | re.DOTALL)


def testo_valutabile(testo: str) -> str:
    """Il testo che il correttore legge: senza la sezione dei rilievi ritirati, che elenca ciò che Verice NON segnala
    più. I rapporti di prima della Fase 7d non hanno quella sezione e restano identici."""
    return _RE_RITIRATI.sub("", testo or "")


@contextmanager
def verice_senza_7d():
    """Il braccio «verice_7c»: niente giudice tabellare, niente arbitrato."""
    prima = (VA.GIUDICE_TABELLARE, ABD.RFA.RevisoreBozza.ARBITRATO)
    VA.GIUDICE_TABELLARE = False
    ABD.RFA.RevisoreBozza.ARBITRATO = False
    try:
        yield
    finally:
        VA.GIUDICE_TABELLARE, ABD.RFA.RevisoreBozza.ARBITRATO = prima


@contextmanager
def risposte_condivise(memoria: dict[str, dict[str, Any]], conto: dict[str, float]):
    """Le chiamate con lo stesso modello, prompt e schema ricevono la stessa risposta: il confronto fra i due bracci
    misura solo il codice, non le variazioni del modello. `conto["riusati_s"]` somma i secondi delle chiamate
    riusate, per dare a ogni braccio il tempo che avrebbe avuto da solo. Una chiamata caduta non si conserva."""
    originale = ABD.RP.chiamante

    def chiamante(motore, modello, annulla, **kw):
        vera = originale(motore, modello, annulla, **kw)

        def chiama(sistema, utente, schema=None):
            chiave = hashlib.sha256(json.dumps([modello, sistema, utente, schema], ensure_ascii=False,
                                               sort_keys=True).encode()).hexdigest()
            if chiave in memoria:
                conto["riusate"] = conto.get("riusate", 0) + 1
                conto["riusati_s"] = conto.get("riusati_s", 0.0) + float(memoria[chiave].get("secondi") or 0)
            else:
                memoria[chiave] = copy.deepcopy(vera(sistema, utente, schema=schema))
            return copy.deepcopy(memoria[chiave])
        return chiama

    ABD.RP.chiamante = chiamante
    try:
        yield
    finally:
        ABD.RP.chiamante = originale


@contextmanager
def pc_sveglio():
    """Su Windows chiede di non sospendere il PC finché dura la serie (il 21/12/2026 una sospensione ha fermato una
    misura). Vale solo per questo processo e non cambia le impostazioni di risparmio energetico."""
    if sys.platform != "win32":
        yield
        return
    import ctypes

    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


@contextmanager
def verice_senza_correzioni_7c():
    """Il braccio «Verice prima»: niente estratto delle tabelle per righe, niente controllo sulle assenze. Gli
    interruttori tornano come erano anche se l'esecuzione cade."""
    prima = (DM.ESTRATTO_TABELLE_PER_RIGHE, ABD.RFA.RevisoreBozza.CONTROLLO_ASSENZE)
    DM.ESTRATTO_TABELLE_PER_RIGHE = False
    ABD.RFA.RevisoreBozza.CONTROLLO_ASSENZE = False
    try:
        yield
    finally:
        DM.ESTRATTO_TABELLE_PER_RIGHE, ABD.RFA.RevisoreBozza.CONTROLLO_ASSENZE = prima


def esegui_una(motore, modello: str, cd: G.CasoDuro, braccio: str, cartella: Path,
               memoria: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """`memoria`: risposte del modello condivise fra i bracci della coppia 7d, per questo caso e questo modello."""
    catturato: dict[str, str] = {}
    conto: dict[str, float] = {}

    def valutatore(testo, _caso, **_kw):
        catturato["testo"] = testo or ""
        return G.valuta_affermazioni(testo_valutabile(testo), cd.verita)

    errori: list[str] = []
    res: dict[str, Any] = {}
    for _ in range(TENTATIVI):
        catturato.clear()
        conto.clear()
        inizio = time.monotonic()
        try:
            if braccio == "nudo":
                res = ABD.esegui_braccio_nudo(motore, modello, cd.caso, valutatore=valutatore,
                                              finestra=finestra_nudo(cd.caso), estrai=estrai_con_righe,
                                              prompt_sistema=PROMPT_NUDO, max_token=MAX_TOKEN_NUDO)
            elif braccio == "verice_prima":
                with verice_senza_correzioni_7c():
                    res = ABD.esegui_braccio_verice(motore, modello, cd.caso, cartella, valutatore=valutatore)
            elif memoria is not None:
                with risposte_condivise(memoria, conto), \
                        (verice_senza_7d() if braccio == "verice_7c" else nullcontext()):
                    res = ABD.esegui_braccio_verice(motore, modello, cd.caso, cartella, valutatore=valutatore)
            elif braccio == "verice_7c":
                with verice_senza_7d():
                    res = ABD.esegui_braccio_verice(motore, modello, cd.caso, cartella, valutatore=valutatore)
            else:
                res = ABD.esegui_braccio_verice(motore, modello, cd.caso, cartella, valutatore=valutatore)
            break
        except Exception as exc:  # noqa: BLE001 — un braccio che cade si riprova una volta, poi conta come caduto
            errori.append(f"{type(exc).__name__}: {exc}"[:300])
            res = {"tempo_s": round(time.monotonic() - inizio, 2), "metriche": G.valuta_affermazioni("", cd.verita)}
    riuscito = len(errori) < TENTATIVI
    errore = "" if riuscito else errori[-1]
    return {
        "modello": modello,
        "caso": cd.caso.id,
        "fascia": cd.fascia,
        "seme": cd.seme,
        "braccio": braccio,
        "versione_nudo": VERSIONE_NUDO if braccio == "nudo" else None,
        # Con risposte riusate: il tempo che il braccio avrebbe avuto da solo; quello d'orologio è a parte.
        "tempo_s": round((res.get("tempo_s") or 0) + conto.get("riusati_s", 0.0), 2),
        "tempo_orologio_s": res.get("tempo_s"),
        "chiamate_riusate": int(conto.get("riusate", 0)),
        "eval_tokens": res.get("eval_tokens"),
        "prompt_tokens": res.get("prompt_tokens"),
        "finestra": res.get("finestra"),
        "max_token": res.get("max_token"),
        "stato_regia": res.get("stato_regia"),
        "chiamate": res.get("chiamate"),
        "assenze_smentite": res.get("assenze_smentite"),
        "assenze_annotate": res.get("assenze_annotate"),
        "verificate_giudice": res.get("verificate_giudice"),
        "affermazioni_verificabili": res.get("affermazioni_verificabili"),
        "arbitrato": res.get("arbitrato"),
        "errore": errore,
        "tentativi": len(errori) + (1 if riuscito else 0),
        "errore_primo_tentativo": errori[0] if errori else "",
        "metriche": res["metriche"],
        "testo": catturato.get("testo", ""),
    }


def precarica(motore, modello: str) -> float | None:
    """Carica `modello` con la finestra del braccio Verice prima del primo caso, perché il caricamento non mangi il
    timeout di una chiamata. Secondi impiegati, o None se non ci è riuscito: non ferma mai la serie."""
    inizio = time.monotonic()
    try:
        ABD.chat_completa(motore, modello, [{"role": "user", "content": "Rispondi: ok"}], temperatura=0.0,
                          max_token=1, finestra=ABD.FINESTRA_BENCH, tetto_finestra=ABD.FINESTRA_BENCH,
                          timeout=TIMEOUT_PRECARICA_S, ragionamento=False)
    except Exception as exc:  # noqa: BLE001 — se il caricamento non riesce, ci provano le esecuzioni
        print(f"  caricamento di {modello} non riuscito: {type(exc).__name__}: {exc}"[:300], flush=True)
        return None
    secondi = round(time.monotonic() - inizio, 1)
    print(f"  {modello} caricato in {secondi} s", flush=True)
    return secondi


def esegui_serie(
    serie: str,
    modelli: list[str],
    *,
    url: str,
    cartella_uscita: Path,
    cartella_tmp: Path,
    riferimento: str,
    file_impronte: Path = FILE_IMPRONTE,
    bracci: list[str] | tuple[str, ...] | None = None,
    fasce: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """`bracci` e `fasce` restringono che cosa si esegue (sviluppo); l'impronta resta quella della serie intera."""
    bracci = tuple(bracci or BRACCI_PREDEFINITI.get(serie, BRACCI_BASE))
    casi = G.genera_serie(serie)
    impronta = controlla_impronte(serie, casi, file_impronte)
    pesi = impronte_pesi(url, modelli)
    cartella_uscita.mkdir(parents=True, exist_ok=True)
    jsonl = cartella_uscita / "esecuzioni.jsonl"
    fatti = leggi_jsonl(jsonl)
    for r in fatti:
        if r.get("impronta_casi") != impronta:
            raise SystemExit(f"{jsonl} contiene esecuzioni su casi diversi: usa un'altra cartella di uscita")
    chiavi = {_chiave(r) for r in fatti if valida(r) and not r.get("errore")}
    motore = ABD.Motore("ollama", "Ollama", url)
    cartelle = ABD.materializza_casi([cd.caso for cd in casi], cartella_tmp)
    try:
        for modello in modelli:
            print(f"\n=== {modello} ===", flush=True)
            da_fare = [(cd, braccio) for cd in casi if not fasce or cd.fascia in fasce for braccio in bracci
                       if (modello, cd.caso.id, braccio) not in chiavi
                       and not (braccio in BRACCI_SOLO_LUNGA and cd.fascia != "lunga")]
            if set(COPPIA_7D) <= set(bracci):
                # La coppia è una sola unità: se ne manca uno si rifanno tutti e due, con le stesse risposte.
                rifare = {cd.caso.id for cd, b in da_fare if b in COPPIA_7D}
                da_fare = [(cd, b) for cd in casi if not fasce or cd.fascia in fasce for b in bracci
                           if (cd.caso.id in rifare if b in COPPIA_7D else (cd, b) in da_fare)]
            if not da_fare:
                continue
            memoria: dict[str, dict[str, Any]] = {}
            caso_memoria = ""
            try:
                precarica(motore, modello)
                for cd, braccio in da_fare:
                    if cd.caso.id != caso_memoria:
                        memoria, caso_memoria = {}, cd.caso.id
                    print(f"  {cd.caso.id} {braccio}...", end=" ", flush=True)
                    in_coppia = braccio in COPPIA_7D and set(COPPIA_7D) <= set(bracci)
                    rec = esegui_una(motore, modello, cd, braccio, cartelle[cd.caso.id],
                                     memoria if in_coppia else None)
                    rec |= {"impronta_casi": impronta, "impronta_pesi": pesi[modello],
                            "data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                    m = rec["metriche"]
                    assenze = f"assenze smentite {rec['assenze_smentite']} " if rec["assenze_smentite"] else ""
                    print(f"errori {m['errori_trovati']}/{m['errori_totali']} fp {m['falsi_positivi']}/"
                          f"{m['corrette_totali']} ast {m['astensioni']}/{m['assenti_totali']} "
                          f"{assenze}"
                          f"({rec['tempo_s']} s){' al 2° tentativo' if rec['tentativi'] > 1 else ''}"
                          f"{' ERRORE ' + rec['errore'] if rec['errore'] else ''}",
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
    esecuzioni = ultimi_record([r for r in leggi_jsonl(jsonl) if r["modello"] in modelli and valida(r)])
    for r in esecuzioni:
        r["metriche"] = G.valuta_affermazioni(testo_valutabile(r.get("testo") or ""), verita[r["caso"]])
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
        **analizza(esecuzioni, modelli, riferimento, oltre_soglia=frasi_oltre_soglia(casi), verita=verita),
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
    """Esiti per (caso, frase) delle esecuzioni riuscite: una caduta non è un'uscita vuota del modello."""
    return {(r["caso"], e["id"]): e["esito"] for r in esecuzioni
            if r["modello"] == modello and r["braccio"] == braccio and not r.get("errore")
            for e in r["metriche"]["esiti"]}


def _casi_caduti(esecuzioni: list[dict[str, Any]], *lati: tuple[str, str]) -> list[str]:
    """«caso: modello braccio» per ogni esecuzione caduta di uno dei lati del confronto."""
    return sorted(f"{r['caso']}: {r['modello']} {r['braccio']}" for r in esecuzioni
                  if r.get("errore") and (r["modello"], r["braccio"]) in lati)


def confronta(esecuzioni, a: tuple[str, str], b: tuple[str, str]) -> dict[str, Any]:
    """Confronto appaiato frase per frase: `a` è il candidato, `b` il termine di paragone. Un caso in cui uno dei due
    bracci è caduto esce dal confronto e si elenca in `casi_esclusi`."""
    ea, eb = _esiti_per_frase(esecuzioni, *a), _esiti_per_frase(esecuzioni, *b)
    comuni = sorted(set(ea) & set(eb))
    out: dict[str, Any] = {"a": f"{a[0]} {a[1]}", "b": f"{b[0]} {b[1]}",
                           "casi_esclusi": _casi_caduti(esecuzioni, a, b)}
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


def frasi_oltre_soglia(casi: list[G.CasoDuro]) -> set[tuple[str, str]]:
    """(caso, frase) la cui riga sta oltre i caratteri della tabella che entravano nel budget di un passo."""
    return {(cd.caso.id, v.id) for cd in casi for v in cd.verita
            if v.caratteri_prima > G.SOGLIA_CARATTERI_TABELLA}


def confronta_correzione(esecuzioni: list[dict[str, Any]], modello: str,
                         oltre_soglia: set[tuple[str, str]] | frozenset = frozenset()) -> dict[str, Any]:
    """Fase 7c: Verice dopo contro Verice prima sulle stesse frasi (i casi lunghi, dove gira «verice_prima»).
    Regola scritta prima: falsi positivi in calo con p < SOGLIA_P, errori trovati in calo al massimo di
    SOGLIA_CALO_RECALL_CORREZIONE punti."""
    out = confronta(esecuzioni, (modello, "verice"), (modello, "verice_prima"))
    out.pop("migliora", None)
    ea = _esiti_per_frase(esecuzioni, modello, "verice")
    eb = _esiti_per_frase(esecuzioni, modello, "verice_prima")
    corrette = [k for k in sorted(set(ea) & set(eb)) if ea[k] in ("falso_positivo", "segnalazione_debole", "ok")]
    for nome, dentro in (("oltre_soglia", True), ("entro_soglia", False)):
        k = [x for x in corrette if (x in oltre_soglia) == dentro]
        out[f"fp_{nome}"] = {"frasi": len(k), "dopo": sum(ea[x] == "falso_positivo" for x in k),
                             "prima": sum(eb[x] == "falso_positivo" for x in k)}
    casi = {c for c, _ in set(ea) & set(eb)}
    for nome, braccio in (("dopo", "verice"), ("prima", "verice_prima")):
        sel = [r for r in esecuzioni if r["modello"] == modello and r["braccio"] == braccio and r["caso"] in casi]
        out[f"assenze_smentite_{nome}"] = sum(int(r.get("assenze_smentite") or 0) for r in sel)
        out[f"assenze_annotate_{nome}"] = sum(int(r.get("assenze_annotate") or 0) for r in sel)
    fp, e = out["falsi_positivi"], out["errori"]
    if e["frasi"] and fp["frasi"]:
        out["funziona"] = (fp["solo_b"] > fp["solo_a"] and fp["p"] < SOGLIA_P
                           and out["delta_recall_punti"] >= -SOGLIA_CALO_RECALL_CORREZIONE)
    return out


def arbitrati_sbagliati(record: dict[str, Any], verita: list[G.Affermazione]) -> list[dict[str, Any]]:
    """Rilievi ritirati o declassati che riguardavano una frase davvero sbagliata: per la frase a cui il programma li
    ha legati, o perché il testo del rilievo nomina il controllo di quella frase."""
    sbagliate = [v for v in verita if v.attesa == "errore"]
    arb = record.get("arbitrato") or {}
    return [r | {"azione": azione} for azione in ("ritirati", "declassati") for r in arb.get(azione) or ()
            if any(v.frase in f or f in v.frase for v in sbagliate for f in r["frasi"])
            or any(G.ancora(v, G._RE_FONTE.sub(" ", r["problema"])) for v in sbagliate)]


def confronta_7d(esecuzioni: list[dict[str, Any]], modello: str,
                 verita: dict[str, list[G.Affermazione]]) -> dict[str, Any]:
    """Fase 7d: Verice contro «verice_7c» sulle stesse frasi e con le stesse risposte del modello."""
    out = confronta(esecuzioni, (modello, "verice"), (modello, "verice_7c"))
    out.pop("migliora", None)
    ea = _esiti_per_frase(esecuzioni, modello, "verice")
    eb = _esiti_per_frase(esecuzioni, modello, "verice_7c")
    segnale = ("falso_positivo", "segnalazione_debole")
    k = [x for x in sorted(set(ea) & set(eb)) if ea[x] in (*segnale, "ok")]
    solo_a = sum(ea[x] in segnale and eb[x] not in segnale for x in k)
    solo_b = sum(eb[x] in segnale and ea[x] not in segnale for x in k)
    out["segnalazioni"] = {"frasi": len(k), "a": sum(ea[x] in segnale for x in k), "b": sum(eb[x] in segnale for x in k),
                           "solo_a": solo_a, "solo_b": solo_b, "p": round(p_segni(solo_a, solo_b), 4)}
    casi = {c for c, _ in set(ea) & set(eb)}
    dopo, prima = ([r for r in esecuzioni if r["modello"] == modello and r["braccio"] == b and r["caso"] in casi]
                   for b in ("verice", "verice_7c"))
    out["ritirati"] = sum(len((r.get("arbitrato") or {}).get("ritirati") or ()) for r in dopo)
    out["declassati"] = sum(len((r.get("arbitrato") or {}).get("declassati") or ()) for r in dopo)
    out["arbitrati_sbagliati"] = [x | {"caso": r["caso"]} for r in dopo
                                  for x in arbitrati_sbagliati(r, verita.get(r["caso"]) or [])]
    out["giudice"] = sum(int(r.get("verificate_giudice") or 0) for r in dopo)
    out["verificabili"] = sum(int(r.get("affermazioni_verificabili") or 0) for r in dopo)
    for nome, sel in (("dopo", dopo), ("prima", prima)):
        out[f"chiamate_{nome}"] = sum(int(r.get("chiamate") or 0) for r in sel)
        out[f"tempo_{nome}_s"] = round(sum(r.get("tempo_s") or 0 for r in sel), 1)
    fp, s = out["falsi_positivi"], out["segnalazioni"]
    if out["errori"]["frasi"] and fp["frasi"]:
        out["condizioni"] = {
            "falsi_positivi": fp["solo_b"] > fp["solo_a"] and fp["p"] < SOGLIA_P,
            "errori": out["delta_recall_punti"] >= -SOGLIA_CALO_RECALL_CORREZIONE,
            "segnalazioni": s["solo_b"] > s["solo_a"] and s["p"] < SOGLIA_P,
            "arbitrato": len(out["arbitrati_sbagliati"]) <= MAX_ARBITRATI_SBAGLIATI,
        }
        out["funziona"] = all(out["condizioni"].values())
    return out


def analizza(esecuzioni: list[dict[str, Any]], modelli: list[str], riferimento: str,
             oltre_soglia: set[tuple[str, str]] | frozenset = frozenset(),
             verita: dict[str, list[G.Affermazione]] | None = None) -> dict[str, Any]:
    aggregato, per_tipo, per_fascia = {}, {}, {}
    for m in modelli:
        for b in BRACCI:
            sel = [r for r in esecuzioni if r["modello"] == m and r["braccio"] == b]
            if not sel:
                continue
            chiave = f"{m} | {b}"
            riuscite = [r for r in sel if not r.get("errore")]  # le cadute si contano a parte, non come uscite vuote
            aggregato[chiave] = _conta(riuscite) | {
                "esecuzioni": len(sel),
                "tempo_totale_s": round(sum(r.get("tempo_s") or 0 for r in sel), 1),
                "errori_esecuzione": sum(bool(r.get("errore")) for r in sel),
                "regia_non_verificata": sum(1 for r in sel
                                            if b.startswith("verice") and r.get("stato_regia") != "verificato"),
                "prompt_tokens_max": max((r.get("prompt_tokens") or 0) for r in sel),
                "finestra_max": max((r.get("finestra") or 0) for r in sel),
            }
            per_tipo[chiave] = {t: _conta(riuscite, lambda e, r, t=t: e["tipo"] == t) for t in G.DESCRIZIONE_TIPI}
            per_fascia[chiave] = {f: _conta(riuscite, lambda e, r, f=f: r["fascia"] == f) for f in G.FASCE}
    confronti = []
    for m in modelli:
        if m == riferimento:
            continue
        if f"{m} | verice" in aggregato and f"{m} | nudo" in aggregato:
            confronti.append({"tipo": "principale"} | confronta(esecuzioni, (m, "verice"), (m, "nudo")))
        if f"{m} | verice" in aggregato and f"{riferimento} | nudo" in aggregato:
            confronti.append({"tipo": "secondario"} | confronta(esecuzioni, (m, "verice"), (riferimento, "nudo")))
    correzione = [{"modello": m} | confronta_correzione(esecuzioni, m, oltre_soglia) for m in modelli
                  if f"{m} | verice" in aggregato and f"{m} | verice_prima" in aggregato]
    fase_7d = [{"modello": m} | confronta_7d(esecuzioni, m, verita or {}) for m in modelli
               if f"{m} | verice" in aggregato and f"{m} | verice_7c" in aggregato]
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
            "correzione_7c": correzione, "fase_7d": fase_7d, "taratura": taratura}


def _cartella_pubblica(cartella: Path) -> str:
    """Il percorso da scrivere nei rapporti, che si pubblicano: relativo al repo, o il solo nome se sta fuori."""
    piena = cartella.resolve()
    radice = ABD.RADICE_REPO.resolve()
    return piena.relative_to(radice).as_posix() if piena.is_relative_to(radice) else piena.name


def _leggi_serie(serie: list[str], cartelle: list[Path] | None, file_impronte: Path,
                 bracci: tuple[str, ...]) -> tuple[list[dict[str, Any]], dict[str, G.CasoDuro], list[dict[str, Any]]]:
    """Esecuzioni salvate di più serie insieme: ogni serie dev'essere congelata, i record si prendono dalla sua
    cartella con l'impronta giusta e si rivalutano con il correttore attuale, come in `esegui_serie`."""
    cartelle = cartelle or [CARTELLA_MISURE / s for s in serie]
    if len(cartelle) != len(serie):
        raise SystemExit("servono tante cartelle quante serie, nello stesso ordine")
    if len(set(serie)) != len(serie):
        raise SystemExit("ogni serie si conta una volta sola")
    esecuzioni: list[dict[str, Any]] = []
    tutti: dict[str, G.CasoDuro] = {}
    fonti = []
    for nome, cartella in zip(serie, cartelle):
        casi = G.genera_serie(nome)
        impronta = controlla_impronte(nome, casi, file_impronte)
        record = ultimi_record([r for r in leggi_jsonl(cartella / "esecuzioni.jsonl")
                                if r.get("impronta_casi") == impronta and valida(r) and r["braccio"] in bracci])
        tutti |= {cd.caso.id: cd for cd in casi}
        for r in record:
            r["metriche"] = G.valuta_affermazioni(testo_valutabile(r.get("testo") or ""), tutti[r["caso"]].verita)
        esecuzioni += record
        fonti.append({"serie": nome, "impronta_casi": impronta, "cartella": _cartella_pubblica(cartella), "casi": len(casi),
                      "casi_lunghi": sum(cd.fascia == "lunga" for cd in casi), "esecuzioni": len(record)})
    return esecuzioni, tutti, fonti


def _modelli_con(esecuzioni: list[dict[str, Any]], *bracci: str) -> list[str]:
    return sorted(set.intersection(*({r["modello"] for r in esecuzioni if r["braccio"] == b} for b in bracci)))


def correzione_7c_unita(serie: list[str], cartelle: list[Path] | None = None,
                        file_impronte: Path = FILE_IMPRONTE) -> dict[str, Any]:
    """Regola della 7c sui casi lunghi di più serie insieme (prova2 e prova2_lunghi)."""
    esecuzioni, casi, fonti = _leggi_serie(serie, cartelle, file_impronte, ("verice", "verice_prima"))
    oltre = frasi_oltre_soglia(list(casi.values()))
    return {"data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "commit": ABD._commit_corrente(),
            "versione_generatore": G.VERSIONE_GENERATORE, "fonti": fonti,
            "correzione_7c": [{"modello": m} | confronta_correzione(esecuzioni, m, oltre)
                              for m in _modelli_con(esecuzioni, "verice", "verice_prima")]}


def fase_7d_unita(serie: list[str], cartelle: list[Path] | None = None,
                  file_impronte: Path = FILE_IMPRONTE) -> dict[str, Any]:
    """Regola della 7d su più serie insieme (prova3 e prova3_extra). Per ogni modello si contano i casi attesi, cioè
    quelli delle serie in cui quel modello è previsto: se ne manca uno il confronto si mostra, ma senza esito."""
    esecuzioni, casi, fonti = _leggi_serie(serie, cartelle, file_impronte, COPPIA_7D)
    verita = {c: cd.verita for c, cd in casi.items()}
    righe = []
    for m in _modelli_con(esecuzioni, *COPPIA_7D):
        attesi = sum(f["casi"] for f in fonti if m in MODELLI_PREDEFINITI_SERIE.get(f["serie"], MODELLI_PREDEFINITI))
        fatti = {b: {r["caso"] for r in esecuzioni if r["modello"] == m and r["braccio"] == b} for b in COPPIA_7D}
        r = {"modello": m} | confronta_7d(esecuzioni, m, verita)
        r |= {"casi_attesi": attesi, "casi": len(set.intersection(*fatti.values()))}
        if r["casi"] < attesi:
            r.pop("funziona", None)
        righe.append(r)
    return {"data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "commit": ABD._commit_corrente(),
            "versione_generatore": G.VERSIONE_GENERATORE, "fonti": fonti, "fase_7d": righe}


def scrivi_fase_7d(dati: dict[str, Any], cartella_uscita: Path) -> Path:
    cartella_uscita.mkdir(parents=True, exist_ok=True)
    (cartella_uscita / "fase_7d.json").write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n",
                                                   encoding="utf-8")
    righe = ["# Fase 7d: Verice contro verice_7c su più serie", "",
             f"- **Data (UTC):** {dati['data_utc']} · **commit:** `{dati['commit']}` · **generatore:** versione "
             f"{dati['versione_generatore']}"]
    righe += [f"- **{f['serie']}:** {f['casi']} casi ({f['casi_lunghi']} lunghi), {f['esecuzioni']} esecuzioni lette da "
              f"`{f['cartella']}`, impronta `{f['impronta_casi']}`" for f in dati["fonti"]]
    righe += [f"- **`{r['modello']}`:** {r['casi']} casi su {r['casi_attesi']}"
              + ("" if r["casi"] >= r["casi_attesi"] else " — incompleto, nessun esito") for r in dati["fase_7d"]]
    righe += ["- Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`, sezione «Fase 7d».", ""]
    righe += _righe_fase_7d(dati["fase_7d"], esito=True) + [""]
    md = cartella_uscita / "fase_7d.md"
    md.write_text("\n".join(righe), encoding="utf-8")
    return md


def scrivi_correzione_7c(dati: dict[str, Any], cartella_uscita: Path) -> Path:
    cartella_uscita.mkdir(parents=True, exist_ok=True)
    (cartella_uscita / "correzione_7c.json").write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n",
                                                         encoding="utf-8")
    righe = ["# Fase 7c: Verice dopo contro Verice prima, casi lunghi di più serie", "",
             f"- **Data (UTC):** {dati['data_utc']} · **commit:** `{dati['commit']}` · **generatore:** versione "
             f"{dati['versione_generatore']}"]
    righe += [f"- **{f['serie']}:** {f['casi_lunghi']} casi lunghi, {f['esecuzioni']} esecuzioni lette da "
              f"`{f['cartella']}`, impronta `{f['impronta_casi']}`" for f in dati["fonti"]]
    righe += ["- Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`, sezione «Fase 7c».", ""]
    righe += _righe_correzione_7c(dati["correzione_7c"]) + [""]
    md = cartella_uscita / "correzione_7c.md"
    md.write_text("\n".join(righe), encoding="utf-8")
    return md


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


def _nota_esclusi(confronti: list[dict[str, Any]]) -> list[str]:
    esclusi = sorted({x for c in confronti for x in c.get("casi_esclusi") or ()})
    if not esclusi:
        return []
    return ["", f"Esclusi dai confronti appaiati, perché il braccio è caduto anche al secondo tentativo: "
                f"{'; '.join(esclusi)}."]


def _righe_correzione_7c(lista: list[dict[str, Any]]) -> list[str]:
    righe = ["| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio: dopo/prima | "
             "Entro il taglio: dopo/prima | Errori: dopo/prima (solo dopo/solo prima) | p | Δ recall | "
             "Assenze smentite (annotate) | La correzione funziona? |",
             "|---|---|---:|---|---|---|---:|---:|---|---|"]
    for c in lista:
        e, fp, o, i = c["errori"], c["falsi_positivi"], c["fp_oltre_soglia"], c["fp_entro_soglia"]
        esito = "—" if "funziona" not in c else ("sì" if c["funziona"] else "no")
        righe.append(
            f"| `{c['modello']}` | {fp['a']}/{fp['b']} su {fp['frasi']} ({fp['solo_a']}/{fp['solo_b']}) | "
            f"{_p(fp['p'])} | {o['dopo']}/{o['prima']} su {o['frasi']} | "
            f"{i['dopo']}/{i['prima']} su {i['frasi']} | "
            f"{e['a']}/{e['b']} su {e['frasi']} ({e['solo_a']}/{e['solo_b']}) | {_p(e['p'])} | "
            f"{_f(c.get('delta_recall_punti'))} | {c['assenze_smentite_dopo']} ({c['assenze_annotate_dopo']}) | "
            f"{esito} |")
    righe += ["", f"Regola scritta prima: la correzione funziona se i falsi positivi calano con p < {SOGLIA_P} "
                  f"e gli errori trovati non calano di più di {SOGLIA_CALO_RECALL_CORREZIONE:.0f} punti. «Oltre "
                  f"il taglio»: frasi la cui riga sta oltre i primi {G.SOGLIA_CARATTERI_TABELLA} caratteri della "
                  "tabella. «Assenze smentite»: quante volte il controllo sulle assenze è scattato con Verice "
                  "dopo; fra parentesi quelle lasciate nel testo con un'annotazione dopo il primo rifiuto."]
    return righe + _nota_esclusi(lista)


def _righe_fase_7d(lista: list[dict[str, Any]], esito: bool = False) -> list[str]:
    """`esito`: solo per il confronto su tutte le serie della 7d. Il report di una serie sola è parziale."""
    def _coppia(x: dict[str, Any]) -> str:
        return f"{x['a']}/{x['b']} su {x['frasi']} ({x['solo_a']}/{x['solo_b']})"

    righe = ["| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Con le segnalazioni deboli | p | "
             "Errori trovati: dopo/prima | Δ recall | Ritirati, declassati (su frasi sbagliate) | Funziona? |",
             "|---|---|---:|---|---:|---|---:|---|---|"]
    for c in lista:
        no = [k for k, v in (c.get("condizioni") or {}).items() if not v]
        detto = "—" if "funziona" not in c else ("sì" if c["funziona"] else f"no ({', '.join(no).replace('_', ' ')})")
        righe.append(f"| `{c['modello']}` | {_coppia(c['falsi_positivi'])} | {_p(c['falsi_positivi']['p'])} | "
                     f"{_coppia(c['segnalazioni'])} | {_p(c['segnalazioni']['p'])} | {_coppia(c['errori'])} | "
                     f"{_f(c.get('delta_recall_punti'))} | {c['ritirati']}, {c['declassati']} "
                     f"({len(c['arbitrati_sbagliati'])}) | {detto} |")
    righe += ["", "| Modello | Affermazioni decise in codice | Chiamate al modello: dopo/prima | Tempo: dopo/prima |",
              "|---|---:|---:|---:|"]
    righe += [f"| `{c['modello']}` | {c['giudice']}/{c['verificabili']} | {c['chiamate_dopo']}/{c['chiamate_prima']} | "
              f"{_f(c['tempo_dopo_s'])}/{_f(c['tempo_prima_s'])} s |" for c in lista]
    righe += ["", f"Regola scritta prima: per un modello la 7d funziona se i falsi positivi calano con p < {SOGLIA_P}, "
                  f"calano con p < {SOGLIA_P} anche contando le segnalazioni deboli, gli errori trovati non calano di "
                  f"più di {SOGLIA_CALO_RECALL_CORREZIONE:.0f} punti e al massimo {MAX_ARBITRATI_SBAGLIATI} rilievo "
                  "ritirato o declassato riguarda una frase davvero sbagliata. «Dopo» = Verice con giudice e arbitrato, "
                  "«prima» = verice_7c. I due bracci usano le stesse risposte del modello; il tempo è quello che ogni "
                  "braccio avrebbe avuto da solo."]
    regola = {c["modello"]: c.get("funziona") for c in lista}
    if not esito:
        righe += ["", "Confronto di questa serie da sola: l'esito della 7d per 4B e 9B si calcola su prova3 e "
                      "prova3_extra insieme, con `--fase-7d prova3 prova3_extra`."]
    elif all(regola.get(m) is not None for m in MODELLI_REGOLA_7D):
        riuscita = all(regola[m] for m in MODELLI_REGOLA_7D)
        righe += ["", f"**Esito della 7d (4B e 9B insieme): {'riuscita' if riuscita else 'non riuscita'}.**"]
    for c in lista:
        righe += [f"- `{c['modello']}`, {x['caso']}, {x['azione']}: {' '.join(x['problema'].split())[:260]}"
                  for x in c["arbitrati_sbagliati"]]
    return righe + _nota_esclusi(lista)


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
    if not d["serie"].startswith("prova"):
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
                 if c["errori_totali"] or c["corrette_totali"] else "—" for c in fasce.values()]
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
    righe += _nota_esclusi(d["confronti"])
    if d.get("correzione_7c"):
        righe += ["", "## Fase 7c: Verice dopo contro Verice prima (casi lunghi, stesse frasi)", ""]
        righe += _righe_correzione_7c(d["correzione_7c"])
    if d.get("fase_7d"):
        righe += ["", "## Fase 7d: Verice contro verice_7c (stesse frasi, stesse risposte del modello)", ""]
        righe += _righe_fase_7d(d["fase_7d"])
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
              "- **verice_prima** (solo casi lunghi): lo stesso braccio senza le due correzioni della Fase 7c "
              "(estratto delle tabelle per righe, controllo sulle assenze dichiarate).",
              "- **verice_7c:** lo stesso braccio senza giudice tabellare e senza arbitrato (Fase 7d). La sezione "
              "«Rilievi ritirati dal programma» non è una segnalazione e il correttore non la legge.",
              ""]
    return "\n".join(righe)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="A/B «Revisiona bozza» sui casi difficili (Fasi 7b, 7c e 7d).")
    p.add_argument("--serie", choices=sorted(G.SEMI), help="Serie da eseguire.")
    p.add_argument("--modelli", nargs="+", default=None,
                   help="Default: i tre modelli; per prova2_lunghi il 9B e il 35B, per prova3_extra il 4B e il 9B.")
    p.add_argument("--riferimento", default=RIFERIMENTO_PREDEFINITO, help="Modello grande di paragone.")
    p.add_argument("--url", default=ABD.URL_OLLAMA_PREDEFINITO)
    p.add_argument("--uscita", type=Path, default=None, help="Cartella dei risultati (default: docs/misure/…/<serie>).")
    p.add_argument("--work-dir", type=Path, default=ABD.CARTELLA_TMP_PREDEFINITA.parent / "ab_documenti_duri_tmp")
    p.add_argument("--bracci", nargs="+", choices=BRACCI, default=None,
                   help="Bracci da eseguire (default: nudo e verice; per prova2 anche verice_prima, per prova3 anche verice_7c).")
    p.add_argument("--fasce", nargs="+", choices=sorted(G.FASCE), default=None,
                   help="Solo i casi di queste fasce (sviluppo e diagnosi).")
    p.add_argument("--congela", action="store_true",
                   help="Aggiunge a impronte.json le serie non ancora congelate, senza riscrivere le altre.")
    p.add_argument("--impronte", action="store_true", help="Stampa le impronte delle serie, senza scrivere.")
    p.add_argument("--correzione-7c", nargs="+", choices=sorted(G.SEMI), default=None, metavar="SERIE",
                   help="Regola della 7c sui casi lunghi di queste serie insieme (es. prova2 prova2_lunghi), dalle "
                        "esecuzioni già salvate; scrive correzione_7c.json e .md in --uscita.")
    p.add_argument("--fase-7d", nargs="+", choices=sorted(G.SEMI), default=None, metavar="SERIE",
                   help="Regola della 7d su queste serie insieme (prova3 prova3_extra), dalle esecuzioni già salvate; "
                        "scrive fase_7d.json e .md in --uscita.")
    p.add_argument("--cartelle", nargs="+", type=Path, default=None,
                   help="Con --correzione-7c o --fase-7d: le cartelle delle serie, nello stesso ordine (default: docs/misure/…).")
    a = p.parse_args(argv)
    if a.impronte:
        for serie in G.SEMI:
            print(serie, G.impronta(G.genera_serie(serie)))
        return 0
    if a.congela:
        print(json.dumps(congela(), ensure_ascii=False, indent=2))
        return 0
    if a.correzione_7c:
        dati = correzione_7c_unita(a.correzione_7c, a.cartelle)
        print(f"Salvati: {scrivi_correzione_7c(dati, a.uscita or CARTELLA_MISURE / 'correzione_7c')}")
        return 0
    if a.fase_7d:
        dati = fase_7d_unita(a.fase_7d, a.cartelle)
        print(f"Salvati: {scrivi_fase_7d(dati, a.uscita or CARTELLA_MISURE / 'fase_7d')}")
        return 0
    if not a.serie:
        p.error("serve --serie, --congela, --impronte, --correzione-7c o --fase-7d")
    modelli = a.modelli or list(MODELLI_PREDEFINITI_SERIE.get(a.serie, MODELLI_PREDEFINITI))
    with pc_sveglio():
        esegui_serie(a.serie, modelli, url=a.url, cartella_uscita=a.uscita or CARTELLA_MISURE / a.serie,
                     cartella_tmp=a.work_dir, riferimento=a.riferimento, bracci=a.bracci, fasce=a.fasce)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
