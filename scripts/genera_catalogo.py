#!/usr/bin/env python3
"""
Rigenera src/verice/catalogo_modelli.json dai benchmark pubblici e dai pesi reali dei modelli.

Gira in GitHub Actions (.github/workflows/aggiorna-catalogo.yml) o a mano da chi sviluppa Verice.
Non fa parte del programma: niente in src/ lo importa, e Verice in uso non contatta questi siti.

    python scripts/genera_catalogo.py                       legge le sorgenti e aggiorna il catalogo
    python scripts/genera_catalogo.py --dry-run             dice che cosa cambierebbe, non scrive
    python scripts/genera_catalogo.py --offline             senza rete: manifesto + ultimi valori validi
    python scripts/genera_catalogo.py --offline --campioni DIR   risposte salvate al posto della rete

Il manifesto (sorgenti_catalogo.json) è la lista bianca: quali tag si possono proporre, con quali
metadati e da quali valori si parte. Le sorgenti in rete aggiornano solo punteggi e pesi; una che
non risponde, o risponde male, lascia gli ultimi valori validi. Solo libreria standard.
"""
import argparse
import csv
import io
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "src"))
from verice import hardware  # noqa: E402  (la validazione e le stime sono quelle del programma)

SORGENTI = Path(__file__).with_name("sorgenti_catalogo.json")
COMPITI = hardware.COMPITI_CATALOGO
FASCE = hardware.FASCE_CATALOGO
FASCE_CPU = ("T0", "T1")

HOST_AMMESSI = frozenset({"livebench.ai", "evalplus.github.io", "livecodebench.github.io", "gorilla.cs.berkeley.edu",
                          "registry.ollama.ai", "huggingface.co"})
MASSIMO_BYTE = 32 * 1024 * 1024         # LiveCodeBench pesa 7 MB: oltre 32 non è più quel file
ATTESA_S = 30
TENTATIVI = 2

GB_LIBERI_CPU = 2.2                     # fino a qui un portatile legge la RAM senza farsi notare
PENALITA_PER_GB = 4.5                   # punti in meno per ogni GB in più letto a ogni token
CONFIDENZA_UNA_FONTE, CONFIDENZA_PIU_FONTI = 0.95, 1.00
NEUTRO = 50.0                           # una prova che manca non vale mai più di così

MASSIMO_KB = 40
CALO_MASSIMO = 0.25
PRIMI_CAMBIATI_MASSIMO = 0.40
MINIMO_PER_FASCIA = 2


class SorgenteGiu(Exception):
    """Sorgente irraggiungibile o risposta non interpretabile: si tengono gli ultimi valori validi."""


class NonTrovato(SorgenteGiu):
    """404: la sorgente risponde, ma quella cosa non c'è più."""


# ---------- rete ----------

def _url_ammesso(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and p.hostname in HOST_AMMESSI and not p.username and p.port in (None, 443)


class _SoloHostAmmessi(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_ammesso(newurl):
            raise SorgenteGiu(f"rinvio verso un indirizzo non previsto: {urllib.parse.urlsplit(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def leggi_rete(url: str) -> bytes:
    """Il corpo di `url`, solo in https e solo dagli host previsti, con un tetto alla dimensione."""
    if not _url_ammesso(url):
        raise SorgenteGiu(f"indirizzo non previsto: {url}")
    apri = urllib.request.build_opener(_SoloHostAmmessi())
    richiesta = urllib.request.Request(url, headers={"User-Agent": "verice-catalogo", "Accept": "*/*"})
    errore = None
    for _ in range(TENTATIVI):
        try:
            with apri.open(richiesta, timeout=ATTESA_S) as r:
                corpo = r.read(MASSIMO_BYTE + 1)
            if len(corpo) > MASSIMO_BYTE:
                raise SorgenteGiu(f"{url}: risposta oltre {MASSIMO_BYTE // 2**20} MB")
            return corpo
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NonTrovato(f"{url}: 404") from e
            errore = e
        except (OSError, ValueError) as e:       # URLError, timeout e TLS sono OSError
            errore = e
    raise SorgenteGiu(f"{url}: {errore}")


def nome_campione(url: str) -> str:
    """Il nome di file con cui `--campioni` cerca la risposta salvata di un indirizzo."""
    return re.sub(r"[^A-Za-z0-9.]+", "_", url.split("://", 1)[-1])


def leggi_campioni(cartella: Path):
    def leggi(url: str) -> bytes:
        try:
            return (Path(cartella) / nome_campione(url)).read_bytes()
        except OSError as e:
            raise SorgenteGiu(f"{url}: nessun campione") from e
    return leggi


# ---------- manifesto ----------

def carica_sorgenti(percorso: Path = SORGENTI) -> dict:
    return json.loads(Path(percorso).read_text(encoding="utf-8"))


def url_classifiche(sorgenti: dict) -> list[str]:
    return [u for f in sorgenti["fonti"].values() for u in f["url"]]


# ---------- lettura dei dati pubblici ----------
# Ogni funzione riceve la risposta già decodificata e restituisce {nome del modello: {metrica: valore}}.
# Una cella vuota o illeggibile non diventa zero: la metrica manca.

def _numero(v) -> float | None:
    try:
        n = float(str(v).strip().rstrip("%"))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def _media(valori) -> float | None:
    buoni = [n for n in map(_numero, valori) if n is not None]
    return sum(buoni) / len(buoni) if buoni else None


def leggi_livebench(testo: str, categorie: dict) -> dict:
    """Una riga per modello e una colonna per prova; le categorie dicono quali prove mediare."""
    gruppi = {"livebench_code": categorie["Coding"], "livebench_if": categorie["IF"]}
    out = {}
    for riga in csv.DictReader(io.StringIO(testo)):
        voti = {m: _media(riga.get(c) for c in colonne) for m, colonne in gruppi.items()}
        voti = {m: v for m, v in voti.items() if v is not None}
        if riga.get("model") and voti:
            out[riga["model"]] = voti
    return out


def leggi_evalplus(dati: dict) -> dict:
    out = {}
    for nome, voce in dati.items():
        voti = (voce or {}).get("pass@1") or {}
        media = _media(voti.get(k) for k in ("humaneval+", "mbpp+"))
        if media is not None:
            out[nome] = {"evalplus": media}
    return out


def leggi_livecodebench(dati: dict, dal: str | None = None) -> dict:
    """Media di pass@1 sulle domande pubblicate da `dal` in poi: le più vecchie possono essere
    finite nei dati di addestramento."""
    da_ms = datetime.fromisoformat(dal).replace(tzinfo=timezone.utc).timestamp() * 1000 if dal else 0
    voti: dict[str, list] = {}
    for p in dati["performances"]:
        if p.get("date", 0) >= da_ms and _numero(p.get("pass@1")) is not None:
            voti.setdefault(p["model"], []).append(p["pass@1"])
    return {nome: {"livecodebench": _media(v)} for nome, v in voti.items()}


def leggi_bfcl(testo: str) -> dict:
    righe = csv.DictReader(io.StringIO(testo))
    return {r["Model"]: {"bfcl": _numero(r["Overall Acc"])} for r in righe
            if r.get("Model") and _numero(r.get("Overall Acc")) is not None}


def leggi_hf(dati: dict, metriche: dict) -> dict:
    """{metrica: valore} dagli evalResults di un repo. `metriche`: {metrica: [dataset, prova]}.

    Contano solo quelli pubblicati da chi possiede il repo: le voci con «pullRequest» le può aprire
    chiunque, e un numero inventato sposterebbe il catalogo. Se per una prova ci sono valori diversi
    (sforzo basso e alto, con e senza strumenti) non si sceglie: la metrica manca."""
    trovati: dict[str, set] = {}
    for voce in dati.get("evalResults") or []:
        d = voce.get("data") or {}
        if voce.get("pullRequest") or not d:
            continue
        prova = [(d.get("dataset") or {}).get("id"), (d.get("dataset") or {}).get("task_id")]
        for metrica, attesa in metriche.items():
            if prova == list(attesa) and _numero(d.get("value")) is not None:
                trovati.setdefault(metrica, set()).add(_numero(d["value"]))
    return {m: next(iter(v)) for m, v in trovati.items() if len(v) == 1}


def peso_ollama(manifest: dict) -> float | None:
    """GB che `ollama pull` scarica: la somma di tutti i layer. None se non c'è un modello locale
    (i tag «cloud» hanno un manifest senza layer)."""
    strati = manifest.get("layers") or []
    if not any(str(s.get("mediaType", "")).endswith("image.model") for s in strati):
        return None
    return sum(int(s.get("size") or 0) for s in strati) / 1e9


def scegli_file_hf(file: list[dict], quant: str) -> list[dict]:
    """I .gguf del modello in quella quantizzazione (più d'uno se è diviso in parti), mai i file di
    contorno: mmproj (immagini), imatrix (calibrazione), mtp (bozza per la decodifica speculativa)."""
    return [f for f in file if f["path"].lower().endswith(".gguf")
            and not re.search(r"mmproj|imatrix|(?<![a-z])mtp(?![a-z])", f["path"], re.I)
            and re.search(rf"(?<![A-Za-z0-9]){re.escape(quant)}(?![A-Za-z0-9_])", f["path"], re.I)]


# ---------- raccolta ----------

def _norma(nome: str) -> str:
    """«Qwen3.5-9B (FC)» e «qwen3.5-9b» sono lo stesso modello."""
    return re.sub(r"[\s_]+", "-", re.sub(r"\s*\(.*?\)", "", nome).strip()).lower()


def _classifica(fonte: str, voce: dict, leggi) -> dict:
    """{nome normalizzato: {metrica: valore}} di una classifica; SorgenteGiu se non si capisce."""
    try:
        corpi = [leggi(u).decode("utf-8") for u in voce["url"]]
        if fonte == "livebench":
            grezzi = leggi_livebench(corpi[0], json.loads(corpi[1]))
        elif fonte == "evalplus":
            grezzi = leggi_evalplus(json.loads(corpi[0]))
        elif fonte == "livecodebench":
            grezzi = leggi_livecodebench(json.loads(corpi[0]), voce.get("dal"))
        else:
            grezzi = leggi_bfcl(corpi[0])
    except SorgenteGiu:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
        raise SorgenteGiu(f"risposta non interpretabile ({type(e).__name__})") from e
    if not grezzi:
        raise SorgenteGiu("risposta senza modelli")
    out: dict[str, dict] = {}
    for nome, voti in grezzi.items():
        qui = out.setdefault(_norma(nome), {})
        for m, v in voti.items():             # lo stesso modello provato in due modi: il migliore
            qui[m] = max(v, qui.get(m, v))
    return out


def _leggi_json(leggi, url: str):
    try:
        return json.loads(leggi(url).decode("utf-8"))
    except ValueError as e:
        raise SorgenteGiu(f"{url}: risposta non interpretabile") from e


def _peso(tag: str, leggi) -> float | None:
    """GB su disco del tag, dalla libreria di Ollama o dal repo Hugging Face che nomina."""
    if tag.startswith("hf.co/"):
        repo, quant = tag[len("hf.co/"):].rsplit(":", 1)
        elenco = _leggi_json(leggi, f"https://huggingface.co/api/models/{repo}/tree/main?recursive=true")
        if not isinstance(elenco, list):
            raise SorgenteGiu(f"{repo}: elenco dei file non interpretabile")
        scelti = scegli_file_hf([f for f in elenco if isinstance(f, dict) and isinstance(f.get("path"), str)], quant)
        return sum(int(f.get("size") or 0) for f in scelti) / 1e9 or None
    nome, versione = tag.split(":", 1)
    manifest = _leggi_json(leggi, f"https://registry.ollama.ai/v2/library/{nome}/manifests/{versione}")
    return peso_ollama(manifest) if isinstance(manifest, dict) else None


def raccogli(sorgenti: dict, leggi, precedente: dict | None, oggi: str) -> dict:
    """Misure e pesi di ogni modello del manifesto. `leggi` è url → byte, o None senza rete.

    Per ogni metrica vale, nell'ordine: il valore letto adesso; l'ultimo letto da una sorgente viva
    (nel catalogo precedente ha «letta_il»); il seme del manifesto. Così una sorgente che cade non
    fa tornare indietro il catalogo.
    {"misure": {tag: {metrica: {valore, fonte, letta_il?}}}, "pesi": {tag: GB}, "contesti": {tag: n},
     "assenti": [tag spariti], "stato": {fonte: "ok" | motivo}}"""
    stato, classifiche = {}, {}
    for fonte, voce in sorgenti["fonti"].items():
        if not voce["url"]:
            continue
        try:
            if leggi is None:
                raise SorgenteGiu("non interrogata (offline)")
            classifiche[fonte] = _classifica(fonte, voce, leggi)
            stato[fonte] = "ok"
        except SorgenteGiu as e:
            stato[fonte] = str(e)
    metriche_hf = {m: v["hf"] for m, v in sorgenti["metriche"].items() if v.get("hf")}
    prima = {m["tag"]: m for m in (precedente or {}).get("modelli", [])}
    misure, pesi, contesti, assenti = {}, {}, {}, []
    guasti = {"ollama": 0, "huggingface": 0}
    for m in sorgenti["modelli"]:
        tag, vive = m["tag"], {}
        if leggi is not None:
            try:
                d = _leggi_json(leggi, f"https://huggingface.co/api/models/{m['id']['hf']}?expand[]=evalResults&expand[]=gguf")
                vive = {k: (v, sorgenti["fonti"]["huggingface"]["nome"]) for k, v in leggi_hf(d, metriche_hf).items()}
                contesto = (d.get("gguf") or {}).get("context_length")
                if tag.startswith("hf.co/") and isinstance(contesto, int) and contesto > 0:
                    contesti[tag] = contesto
            except (SorgenteGiu, AttributeError, TypeError):
                guasti["huggingface"] += 1
            try:
                peso = _peso(tag, leggi)
                if peso:
                    pesi[tag] = round(peso, 2)
                else:
                    assenti.append(tag)
            except NonTrovato:
                assenti.append(tag)
            except (SorgenteGiu, ValueError, TypeError, AttributeError):
                guasti["huggingface" if tag.startswith("hf.co/") else "ollama"] += 1
        alias = {_norma(x) for x in (*m["id"]["classifiche"], m["id"]["hf"].split("/")[-1])}
        for fonte, righe in classifiche.items():   # le classifiche indipendenti battono la scheda
            for nome in sorted(alias & set(righe)):
                vive.update({k: (v, sorgenti["fonti"][fonte]["nome"]) for k, v in righe[nome].items()})
        vecchie = (prima.get(tag, {}).get("benchmark") or {}).get("misure") or {}
        qui = {}
        for metrica in sorgenti["metriche"]:
            vecchia, seme = vecchie.get(metrica), m["semi"].get(metrica)
            if metrica in vive:
                valore, fonte = round(vive[metrica][0], 2), vive[metrica][1]
                invariata = vecchia and (vecchia["valore"], vecchia["fonte"]) == (valore, fonte) and vecchia.get("letta_il")
                qui[metrica] = {"valore": valore, "fonte": fonte, "letta_il": invariata or oggi}
            elif vecchia and vecchia.get("letta_il"):
                qui[metrica] = dict(vecchia)
            elif seme:
                qui[metrica] = {"valore": seme["valore"], "fonte": seme.get("fonte", "scheda ufficiale")}
        misure[tag] = qui
        if tag not in pesi:
            pesi[tag] = prima.get(tag, m)["dimensione_gb"]
        if tag.startswith("hf.co/") and tag not in contesti:
            info = prima.get(tag, m).get("info_kv") or {}
            contesto = info.get(f"{info.get('general.architecture')}.context_length")
            if contesto:
                contesti[tag] = contesto
    for fonte, n in guasti.items():
        stato[fonte] = ("non interrogata (offline)" if leggi is None else
                        "ok" if not n else f"{n} richieste su {len(sorgenti['modelli'])} senza risposta")
    return {"misure": misure, "pesi": pesi, "contesti": contesti, "assenti": assenti, "stato": stato}


# ---------- punteggi ----------

def score_cpu(score_compito: float, gb_attivi: float) -> float:
    """Il punteggio su una macchina senza GPU: lì la velocità la decide quanta RAM si legge per token."""
    return score_compito - PENALITA_PER_GB * max(0.0, gb_attivi - GB_LIBERI_CPU)


def punteggi(misure: dict, sorgenti: dict) -> tuple[dict, float]:
    """({compito: 0-100}, confidenza) dalle misure di un modello.

    Ogni prova si porta su 0-100 con la sua scala fissa (non sul migliore della settimana: il
    punteggio di un modello non deve cambiare perché ne esce un altro). Una prova del compito che
    manca vale la media delle altre del modello, ma al massimo NEUTRO: pubblicare solo il numero
    migliore non deve convenire."""
    norma = {}
    for m, v in misure.items():
        basso, alto = sorgenti["metriche"][m]["scala"]
        norma[m] = min(100.0, max(0.0, (v["valore"] - basso) / (alto - basso) * 100))
    confidenza = CONFIDENZA_PIU_FONTI if len(norma) >= 2 else CONFIDENZA_UNA_FONTE
    assente = min(NEUTRO, sum(norma.values()) / len(norma)) if norma else 0.0
    return {c: round(confidenza * sum(p * norma.get(m, assente) for m, p in sorgenti["pesi"][c].items()), 1)
            for c in COMPITI}, confidenza


# ---------- generazione ----------

def _con_ancore(ancore: list[str], altri: list[dict], compito: str, per_prefisso: dict) -> list[str]:
    """L'ordine provato dall'autore, con gli altri modelli inseriti dove li mette il punteggio.

    La testa resta quella provata. Fra i modelli per scheda video decide il punteggio; un modello da
    portatile non scavalca mai un'ancora di fascia più alta: un 1,7B con buoni numeri dichiarati non
    passa davanti a un 12B, e nemmeno all'e4b, su un computer che li regge."""
    elenco = [p for p in ancore if p in per_prefisso]
    voto = lambda p: per_prefisso[p]["benchmark"]["punteggi"][compito]

    def cede(q, p):                            # q, già in elenco, lascia il posto a p
        fq, fp = per_prefisso[q]["fascia_minima"], per_prefisso[p]["fascia_minima"]
        stessa_classe = fq == fp or (fq not in FASCE_CPU and fp not in FASCE_CPU)
        return voto(q) < voto(p) if stessa_classe else fq < fp

    for m in altri:
        p = m["prefisso"]
        elenco.insert(next((i for i, q in enumerate(elenco) if i and cede(q, p)), len(elenco)), p)
    return elenco


def genera(sorgenti: dict, raccolta: dict, precedente: dict | None, oggi: str) -> dict:
    """Il catalogo nuovo. Deterministico: stesse misure e stesso manifesto, stesso risultato."""
    fuori = set(raccolta["assenti"]) | {e["tag"] for e in sorgenti["esclusi"]}
    schede = []
    for m in sorgenti["modelli"]:
        if m["tag"] in fuori:
            continue
        misure = raccolta["misure"][m["tag"]]
        voti, confidenza = punteggi(misure, sorgenti)
        info = dict(m["info_kv"])
        if m["tag"] in raccolta["contesti"]:
            info[f"{info['general.architecture']}.context_length"] = raccolta["contesti"][m["tag"]]
        schede.append({
            "tag": m["tag"], "motivo": m["motivo"], "prefisso": m["prefisso"], "famiglia": m["famiglia"],
            "nome": m["nome"], "dimensione_gb": raccolta["pesi"][m["tag"]], "descrizione": m["descrizione"],
            "ruoli": m["ruoli"], "misto_ammesso_interattivo": m["misto_ammesso_interattivo"],
            "fascia_minima": m["fascia_minima"], "parametri_b": m["parametri_b"],
            "parametri_attivi_b": m["parametri_attivi_b"], "info_kv": info,
            "benchmark": {"punteggi": voti, "confidenza": confidenza, "misure": misure}})
    per_tag = {s["tag"]: s for s in schede}
    per_prefisso = {s["prefisso"]: s for s in schede}

    def voto(s, compito, cpu):
        v = s["benchmark"]["punteggi"][compito]
        return score_cpu(v, hardware.gb_attivi(s["dimensione_gb"], s["parametri_b"], s["parametri_attivi_b"])) if cpu else v

    def classifica(voci, compito, cpu):       # a parità di punteggio l'ordine del manifesto (sort è stabile)
        return sorted(voci, key=lambda s: -voto(s, compito, cpu))

    n = sorgenti["per_fascia"]
    primi = {(f, c): classifica([s for s in schede if s["fascia_minima"] <= f and s["benchmark"]["misure"]],
                                c, f in FASCE_CPU)[:n] for f in FASCE for c in COMPITI}
    tenuti = {s["tag"] for v in primi.values() for s in v} | {m["tag"] for m in sorgenti["modelli"] if m["mantieni"]}
    schede = [s for s in schede if s["tag"] in tenuti]

    preferenze, preferenze_cpu = {}, {}
    for c in COMPITI:
        ancore = sorgenti["ancore"]["preferenze"][c]
        scelti = {s["tag"] for f in FASCE for s in primi[f, c]}
        altri = [s for s in classifica(schede, c, False) if s["tag"] in scelti and s["prefisso"] not in ancore]
        preferenze[c] = _con_ancore(ancore, altri, c, per_prefisso)
        scelti = {s["tag"] for f in FASCE_CPU for s in primi[f, c]}
        cpu = [s["prefisso"] for s in classifica(schede, c, True)
               if s["tag"] in scelti or s["prefisso"] in sorgenti["sempre_in_cpu"]]
        for prima, dopo in sorgenti["precedenze_cpu"]:
            if prima in cpu and dopo in cpu and cpu.index(dopo) < cpu.index(prima):
                cpu.remove(dopo)
                cpu.insert(cpu.index(prima) + 1, dopo)
        testa = sorgenti["testa_misurata_cpu"].get(c)
        cpu = [testa] + [p for p in cpu if p != testa] if testa in cpu else cpu
        # In coda, dal più veloce: chi ha installato solo modelli per scheda video non deve finire
        # sul più lento perché l'ordine delle preferenze GPU guarda la qualità.
        coda = [p for p in sorgenti["coda_cpu"].get(c, []) if p in per_prefisso and p not in cpu]
        preferenze_cpu[c] = cpu + coda
    scarica = {}
    for f in FASCE:
        ancore = [t for t in sorgenti["ancore"]["download_per_fascia"][f] if t in per_tag]
        scarica[f] = (ancore + [s["tag"] for s in primi[f, "chat"] if s["tag"] not in ancore])[:max(n, len(ancore))]
    usate = {v["fonte"] for s in schede for v in s["benchmark"]["misure"].values()}
    nuovo = {"versione": 1, "aggiornato_il": oggi, "nota": sorgenti["nota_catalogo"],
             "fonti_benchmark": [{"nome": f["nome"], "url": f["pagina"]} for f in sorgenti["fonti"].values()
                                 if f["nome"] in usate]
             + [{"nome": x} for x in sorted(usate - {f["nome"] for f in sorgenti["fonti"].values()})],
             "modelli": schede, "preferenze": preferenze, "preferenze_cpu": preferenze_cpu,
             "download_per_fascia": scarica}
    hardware.valida_catalogo_esteso(nuovo)
    return nuovo


def formatta(x, rientro: int = 0, largo: int = 118) -> str:
    """JSON leggibile e compatto: ciò che sta in una riga resta su una riga."""
    piatto = json.dumps(x, ensure_ascii=False)
    if not isinstance(x, (dict, list)) or not x or len(piatto) + rientro <= largo:
        return piatto
    righe = ([formatta(y, rientro + 2) for y in x] if isinstance(x, list) else
             [f"{json.dumps(k, ensure_ascii=False)}: {formatta(y, rientro + 2)}" for k, y in x.items()])
    apri, chiudi = "[]" if isinstance(x, list) else "{}"
    dentro = ",\n".join(" " * (rientro + 2) + r for r in righe)
    return f"{apri}\n{dentro}\n{' ' * rientro}{chiudi}"


# ---------- confronto e gate ----------

def cambi_sostanziali(vecchio: dict | None, nuovo: dict) -> bool:
    """Vero se cambia qualcosa oltre alla data: solo allora vale la pena di una PR."""
    senza_data = lambda d: {k: v for k, v in (d or {}).items() if k != "aggiornato_il"}
    return senza_data(vecchio) != senza_data(nuovo)


def _primi_posti(d: dict) -> dict:
    return {f"{chiave}.{k}": elenco[0] for chiave in ("preferenze", "preferenze_cpu", "download_per_fascia")
            for k, elenco in d[chiave].items()}


def verifica_anti_degrado(vecchio: dict, nuovo: dict) -> dict:
    """{"auto_merge_sicuro": bool, "motivi_blocco": [testi]}: se l'aggiornamento può entrare senza
    che una persona lo guardi. Un motivo qualsiasi basta a chiedere la revisione."""
    motivi = []
    try:
        hardware.valida_catalogo_esteso(nuovo)
    except hardware.ErroreCatalogo as e:
        return {"auto_merge_sicuro": False, "motivi_blocco": [f"catalogo non valido: {e}"]}
    for f in FASCE:
        n = len(set(nuovo["download_per_fascia"][f]))
        if n < MINIMO_PER_FASCIA:
            motivi.append(f"fascia {f}: {n} modello proposto, ne servono almeno {MINIMO_PER_FASCIA}")
    prima, dopo = len(vecchio["modelli"]), len(nuovo["modelli"])
    if dopo < prima * (1 - CALO_MASSIMO):
        motivi.append(f"modelli totali da {prima} a {dopo}: calo oltre il {CALO_MASSIMO:.0%}")
    a, b = _primi_posti(vecchio), _primi_posti(nuovo)
    cambiati = sorted(k for k in b if a.get(k) != b[k])
    if len(cambiati) >= PRIMI_CAMBIATI_MASSIMO * len(b):
        motivi.append(f"primi posti cambiati in blocco: {len(cambiati)} su {len(b)} ({', '.join(cambiati)})")
    for m in nuovo["modelli"]:
        byte = int(round(m["dimensione_gb"] * 1e9))
        for finestra in sorted(set(hardware.CONTESTO_COMPITO.values())):
            stima, _ = hardware.memoria_modello(m["tag"], byte, m.get("info_kv"), finestra)
            if stima is None or stima * hardware.GIB < byte:
                motivi.append(f"{m['tag']}: memoria stimata a {finestra} token sotto il peso del file")
                break
    return {"auto_merge_sicuro": not motivi, "motivi_blocco": motivi}


def report_markdown(vecchio: dict, nuovo: dict, esito: dict, stato: dict, assenti=()) -> str:
    """Il corpo della PR: esito del gate, modelli, primi posti, sorgenti."""
    a, b = ({m["tag"]: m for m in d["modelli"]} for d in (vecchio, nuovo))
    chat = lambda m: ((m.get("benchmark") or {}).get("punteggi") or {}).get("chat", "–")
    righe = ["## Aggiornamento del catalogo dei modelli", "",
             ("**Controlli superati**: può entrare da solo quando i test sono verdi." if esito["auto_merge_sicuro"] else
              "**Serve una revisione manuale**:"), *[f"- {x}" for x in esito["motivi_blocco"]], "",
             "### Modelli", "", "| Modello | Fascia | Peso (GB) | Punteggio chat | Cambio |", "|---|---|---|---|---|"]
    for tag in [*b, *[t for t in a if t not in b]]:
        x, y = a.get(tag), b.get(tag)
        m = y or x
        cambio = "nuovo" if not x else "**tolto**" if not y else "invariato" if x == y else "aggiornato"
        diff = lambda p, q: f"{p} → {q}" if x and y and p != q else f"{q if y else p}"
        righe.append(f"| `{tag}` | {m.get('fascia_minima', '–')} | "
                     f"{diff(x and x['dimensione_gb'], y and y['dimensione_gb'])} | "
                     f"{diff(x and chat(x), y and chat(y))} | {cambio} |")
    pa, pb = _primi_posti(vecchio), _primi_posti(nuovo)
    righe += ["", "### Primi posti", "", "| Elenco | Prima | Dopo |", "|---|---|---|"]
    righe += [f"| {k} | `{pa.get(k, '–')}` | {'=' if pa.get(k) == v else f'`{v}`'} |" for k, v in pb.items()]
    righe += ["", "### Sorgenti", "", "| Sorgente | Stato |", "|---|---|"]
    righe += [f"| {k} | {v.replace('|', '/')[:160]} |" for k, v in stato.items()]
    if assenti:
        righe += ["", "Tag non più disponibili: " + ", ".join(f"`{t}`" for t in assenti) + "."]
    return "\n".join(righe) + "\n"


# ---------- riga di comando ----------

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rigenera il catalogo dei modelli di Verice dai benchmark pubblici.")
    p.add_argument("--offline", action="store_true", help="nessuna connessione: manifesto e ultimi valori validi")
    p.add_argument("--campioni", type=Path, help="con --offline: cartella con le risposte salvate (vedi nome_campione)")
    p.add_argument("--dry-run", action="store_true", help="non scrive il catalogo")
    p.add_argument("--catalogo", type=Path, default=hardware.PERCORSO_CATALOGO)
    p.add_argument("--sorgenti", type=Path, default=SORGENTI)
    p.add_argument("--report-md", type=Path, help="scrive qui il riepilogo in Markdown")
    p.add_argument("--esito-json", type=Path, help="scrive qui cambiato, auto_merge_sicuro e motivi_blocco")
    p.add_argument("--oggi", default=date.today().isoformat(), help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    leggi = (leggi_campioni(a.campioni) if a.campioni else None) if a.offline else leggi_rete
    try:
        sorgenti = carica_sorgenti(a.sorgenti)
        vecchio = json.loads(a.catalogo.read_text(encoding="utf-8"))
        raccolta = raccogli(sorgenti, leggi, vecchio, a.oggi)
        nuovo = genera(sorgenti, raccolta, vecchio, a.oggi)
        testo = formatta(nuovo) + "\n"
        if len(testo.encode("utf-8")) >= MASSIMO_KB * 1024:
            raise ValueError(f"catalogo oltre {MASSIMO_KB} KB")
    except (OSError, ValueError, KeyError) as e:     # ErroreCatalogo è un ValueError
        print(f"Catalogo non generato: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    cambiato = cambi_sostanziali(vecchio, nuovo)
    esito = verifica_anti_degrado(vecchio, nuovo)
    if a.report_md:
        a.report_md.write_text(report_markdown(vecchio, nuovo, esito, raccolta["stato"], raccolta["assenti"]),
                               encoding="utf-8")
    if a.esito_json:
        a.esito_json.write_text(json.dumps({"cambiato": cambiato, **esito}, ensure_ascii=False), encoding="utf-8")
    if cambiato and not a.dry_run:
        provvisorio = a.catalogo.with_name(a.catalogo.name + ".tmp")
        provvisorio.write_text(testo, encoding="utf-8", newline="\n")
        os.replace(provvisorio, a.catalogo)
    print(f"{len(nuovo['modelli'])} modelli; " + ("nessun cambiamento" if not cambiato else
          "cambierebbe (dry run)" if a.dry_run else "catalogo aggiornato")
          + "; auto-merge " + ("sicuro" if esito["auto_merge_sicuro"] else "bloccato: " + "; ".join(esito["motivi_blocco"])))
    for fonte, s in raccolta["stato"].items():
        print(f"  {fonte}: {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
