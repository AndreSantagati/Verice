#!/usr/bin/env python3
"""
Scarica e prepara i casi per la prova della memoria (README.md in questa cartella).

    python docs/misure/memoria_casi/prepara.py                 scarica tutto e scrive i casi
    python docs/misure/memoria_casi/prepara.py --compiti richiami

È l'unico passo che usa internet, e solo in lettura da tre archivi pubblici: NVD, MITRE (ATT&CK e
CWE) e openFDA (richiami di prodotti). Non manda nessun dato.

I testi restano fuori dalla repository, in ~/.cache/verice_memoria_casi (si cambia con --dati): sono
grandi e contengono indirizzi e percorsi altrui. Nella repository va solo impronte.json, che dice
con quali casi si è misurato. Solo libreria standard.
"""
import argparse
import hashlib
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

QUI = Path(__file__).resolve().parent
DATI = Path.home() / ".cache" / "verice_memoria_casi"
COMPITI = ("debolezza", "gravita", "tecnica", "richiami")
# I confini si fissano qui, prima di misurare: la memoria finisce dove comincia lo sviluppo, e lo
# sviluppo dove comincia la prova. [inizio, fine) per data di pubblicazione.
PERIODI = {
    "cve": {"memoria": ("2026-01-01", "2026-11-01"), "sviluppo": ("2026-11-01", "2026-11-15"),
            "prova": ("2026-11-15", "2026-12-15")},
    "tecnica": {"memoria": ("2015-01-01", "2026-07-01"), "sviluppo": ("2026-07-01", "2026-09-01"),
                "prova": ("2026-09-01", "2026-12-15")},
    "richiami": {"memoria": ("2019-01-01", "2026-08-01"), "sviluppo": ("2026-08-01", "2026-09-20"),
                 "prova": ("2026-09-20", "2026-12-15")},
}
CASI_PER_PARTE = 300
TESTO_MINIMO = 40

NVD = "https://services.nvd.nist.gov/rest/json/cves/2.0"
CWE = "https://cwe.mitre.org/data/xml/cwec_latest.xml.zip"
ATTACK = ("https://attack-taxii.mitre.org/api/v21/collections/x-mitre-collection--1f5f1533-f617-4ca8-9ab4-6a02367fa019/"
          "objects/?match%5Btype%5D={}")
FDA = "https://api.fda.gov/{}/enforcement.json?search=report_date:[{}+TO+{}]&limit=1000&skip={}"

CLASSI_RICHIAMO = {
    "Class I": "reasonable probability of serious adverse health consequences or death",
    "Class II": "temporary or medically reversible adverse consequences, or remote probability of serious ones",
    "Class III": "not likely to cause adverse health consequences",
}
GRAVITA = {"LOW": "low", "MEDIUM": "medium", "HIGH": "high", "CRITICAL": "critical"}


def scarica(url: str, dati: bytes | None = None, testate: dict | None = None, *, tentativi: int = 6) -> bytes:
    for n in range(tentativi):
        try:
            r = urllib.request.Request(url, dati, {"User-Agent": "banco-memoria-casi", **(testate or {})})
            with urllib.request.urlopen(r, timeout=240) as f:
                return f.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if n == tentativi - 1:
                raise
            print(f"  riprovo ({e})", flush=True)
            time.sleep(8 * (n + 1))
    raise AssertionError


# ---------- la risposta non deve stare già scritta nel testo ----------

_SPIE = (
    re.compile(r"\(?\bCWE[- ]?\d+\b(?:\s*:\s*[^).;]{0,80})?\)?", re.I),
    re.compile(r"\((?:\w+ )?security severity:[^)]*\)", re.I),
    re.compile(r"[^.]*\bCVSS\b[^.]*(?:\.\d[^.]*)*\.?", re.I),
    re.compile(r"\b(?:critical|high|medium|moderate|low)[- ]severity\b", re.I),
    re.compile(r"\bseverity\s*(?:is|of|:|rating)?\s*(?:critical|high|medium|moderate|low)\b", re.I),
    re.compile(r"\(Citation:[^)]*\)"),
    re.compile(r"\bT1\d{3}(?:\.\d{3})?\b"),
)


def senza_spie(t: str) -> str:
    t = re.sub(r"\[([^\]]+)\]\(https?://[^)]*\)", r"\1", t)
    for r in _SPIE:
        t = r.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def quasi_uguale(t: str) -> str:
    """Due testi che differiscono solo per numeri e versioni sono lo stesso caso."""
    return re.sub(r"[\W\d_]+", " ", t.lower()).strip()


# ---------- le fonti: ogni riga è {id, data, testo, etichette} ----------

def leggi_nvd(cartella: Path) -> tuple[list[dict], list[dict]]:
    grezzi = cartella / "nvd"
    grezzi.mkdir(parents=True, exist_ok=True)
    tratti = [("2026-01-01", "2026-04-01"), ("2026-04-01", "2026-07-01"), ("2026-07-01", "2026-09-01"),
              ("2026-09-01", "2026-11-01"), ("2026-11-01", "2026-11-15"), ("2026-11-15", "2026-12-15")]
    debolezza, gravita = [], []
    for a, b in tratti:
        i, totale = 0, 1
        while i < totale:
            f = grezzi / f"{a}_{i:06}.json"
            if not f.is_file():
                # La fine è esclusa: un millesimo prima di mezzanotte.
                fine = time.strftime("%Y-%m-%d", time.gmtime(_secondi(b) - 1))
                q = urllib.parse.urlencode({"pubStartDate": f"{a}T00:00:00.000", "pubEndDate": f"{fine}T23:59:59.999",
                                            "resultsPerPage": 2000, "startIndex": i})
                f.write_bytes(scarica(f"{NVD}?{q}"))
                time.sleep(6.2)          # senza chiave NVD accetta 5 richieste ogni 30 secondi
            d = json.loads(f.read_bytes())
            totale = d["totalResults"]
            i += 2000
            for v in d["vulnerabilities"]:
                riga = _cve(v["cve"])
                if riga is None:
                    continue
                cwe, gr = riga.pop("cwe"), riga.pop("gravita")
                if cwe:
                    debolezza.append(riga | {"etichette": cwe})
                if gr:
                    gravita.append(riga | {"etichette": [gr]})
        print(f"  NVD {a} → {b}: {totale}", flush=True)
    return debolezza, gravita


def _secondi(giorno: str) -> int:
    import calendar
    return calendar.timegm(time.strptime(giorno, "%Y-%m-%d"))


def _cve(v: dict) -> dict | None:
    testo = next((x["value"] for x in v.get("descriptions", []) if x["lang"] == "en"), "")
    if v.get("vulnStatus") == "Rejected" or testo.startswith("Rejected"):
        return None
    cwe = list(dict.fromkeys(y["value"] for x in v.get("weaknesses", []) for y in x["description"]
                             if re.fullmatch(r"CWE-\d+", y["value"])))
    gr = None
    for versione in ("cvssMetricV31", "cvssMetricV40", "cvssMetricV30"):
        for m in v.get("metrics", {}).get(versione, []):
            gr = gr or GRAVITA.get(m["cvssData"].get("baseSeverity"))
    return {"id": v["id"], "data": v["published"][:10], "testo": testo, "cwe": cwe, "gravita": gr}


def nomi_cwe() -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(scarica(CWE))) as z:
        albero = ET.fromstring(z.read(z.namelist()[0]))
    return {f"CWE-{e.get('ID')}": e.get("Name") for e in albero.iter() if e.tag.rsplit("}", 1)[-1] == "Weakness"}


def leggi_attack(cartella: Path) -> tuple[list[dict], dict[str, str]]:
    f = cartella / "attack.json"
    if not f.is_file():
        oggetti = []
        for tipo in ("attack-pattern", "relationship"):
            segue = ""
            while segue is not None:
                d = json.loads(scarica(ATTACK.format(tipo) + segue, None, {"Accept": "application/taxii+json;version=2.1"}))
                oggetti += d["objects"]
                segue = f"&next={urllib.parse.quote(str(d['next']))}" if d.get("more") else None
            print(f"  ATT&CK {tipo}: {len(oggetti)} oggetti finora", flush=True)
        f.write_text(json.dumps(oggetti), encoding="utf-8")
    oggetti = json.loads(f.read_text(encoding="utf-8"))
    codice, nomi = {}, {}
    for o in oggetti:
        if o["type"] == "attack-pattern":
            c = next(r["external_id"] for r in o["external_references"] if r.get("source_name") == "mitre-attack")
            codice[o["id"]] = c.split(".")[0]                # la tecnica, non la sotto-tecnica
            if "." not in c and not o.get("revoked") and not o.get("x_mitre_deprecated"):
                nomi[c] = o["name"]
    righe = [{"id": o["id"].removeprefix("relationship--"), "data": o["created"][:10], "testo": o["description"],
              "etichette": [codice[o["target_ref"]]]}
             for o in oggetti if o["type"] == "relationship" and o["relationship_type"] == "uses"
             and o["target_ref"] in codice and o.get("description") and not o.get("revoked")
             and not o.get("x_mitre_deprecated") and codice[o["target_ref"]] in nomi]
    return righe, nomi


def leggi_richiami(cartella: Path) -> list[dict]:
    """Un richiamo per evento: lo stesso evento elenca decine di prodotti con lo stesso motivo."""
    f = cartella / "fda.json"
    if not f.is_file():
        grezzi = []
        for tipo in ("food", "drug", "device"):
            for anno in range(2019, 2027):
                for a, b in (("0101", "0630"), ("0701", "1231")):
                    salta, totale = 0, 1
                    while salta < totale:
                        d = json.loads(scarica(FDA.format(tipo, f"{anno}{a}", f"{anno}{b}", salta)))
                        totale = d["meta"]["results"]["total"]
                        salta += 1000
                        grezzi += [{"tipo": tipo} | {k: x.get(k) or "" for k in ("event_id", "recall_number", "report_date",
                                    "classification", "reason_for_recall", "product_description")} for x in d["results"]]
                        time.sleep(0.4)
            print(f"  richiami {tipo}: {len(grezzi)} righe finora", flush=True)
        f.write_text(json.dumps(grezzi, ensure_ascii=False), encoding="utf-8")
    eventi = {}
    for x in sorted(json.loads(f.read_text(encoding="utf-8")), key=lambda x: (x["report_date"], x["recall_number"])):
        if x["classification"] in CLASSI_RICHIAMO and x["event_id"]:
            eventi.setdefault(x["event_id"], x)
    # Il motivo davanti: se un caso si accorcia, si perde la descrizione del prodotto e non la sostanza.
    return [{"id": f"FDA-{k}", "data": f"{x['report_date'][:4]}-{x['report_date'][4:6]}-{x['report_date'][6:]}",
             "testo": f"{x['tipo'].capitalize()} recall. Reason: {x['reason_for_recall'].strip()} "
                      f"Product: {x['product_description'].strip()[:250]}",
             "etichette": [x["classification"]]} for k, x in eventi.items()]


# ---------- divisione in memoria, sviluppo e prova ----------

def ordine(id_: str) -> str:
    """Un sorteggio uguale per tutti: dipende solo dall'identificativo."""
    return hashlib.sha256(f"memoria_casi:{id_}".encode()).hexdigest()


def dividi(righe: list[dict], periodi: dict, gia_visti: frozenset = frozenset(), n: int = CASI_PER_PARTE) -> dict:
    """Memoria tutta precedente; sviluppo e prova senza testi che, numeri a parte, stanno già altrove."""
    puliti = {}
    for r in righe:
        t = senza_spie(r["testo"])
        if len(t) >= TESTO_MINIMO and r["etichette"]:
            puliti.setdefault(r["id"], r | {"testo": t})
    out, visti = {}, set()
    for parte in ("memoria", "sviluppo", "prova"):
        a, b = periodi[parte]
        scelti = []
        for r in sorted((r for r in puliti.values() if a <= r["data"] < b), key=lambda r: ordine(r["id"])):
            q = quasi_uguale(r["testo"])
            if parte != "memoria" and (q in visti or r["id"] in gia_visti or len(scelti) >= n):
                continue
            visti.add(q)
            scelti.append(r)
        out[parte] = scelti
    return out


def compito(nome: str, righe: list[dict], nomi: dict, lingua: str, domanda: str, forma: str, chiuso: bool,
            gia_visti: frozenset = frozenset()) -> dict:
    parti = dividi(righe, PERIODI["cve" if nome in ("debolezza", "gravita") else nome], gia_visti)
    return {"nome": nome, "lingua": lingua, "domanda": domanda, "forma": forma, "chiuso": chiuso,
            "etichette": nomi, **parti}


def impronta_compito(c: dict) -> dict:
    out = {}
    for parte in ("memoria", "sviluppo", "prova"):
        h = hashlib.sha256(json.dumps([[r["id"], r["testo"], r["etichette"]] for r in c[parte]], ensure_ascii=False).encode())
        out[parte] = {"casi": len(c[parte]), "sha256": h.hexdigest()[:16],
                      "dal": min(r["data"] for r in c[parte]), "al": max(r["data"] for r in c[parte])}
    return out


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--dati", type=Path, default=DATI)
    a.add_argument("--compiti", nargs="+", choices=COMPITI, default=list(COMPITI))
    a = a.parse_args(argv)
    a.dati.mkdir(parents=True, exist_ok=True)
    pronti = []
    if {"debolezza", "gravita"} & set(a.compiti):
        visti = frozenset(json.loads((QUI / "gia_visti.json").read_text(encoding="utf-8"))["cve"])
        deb, gra = leggi_nvd(a.dati)
        if "debolezza" in a.compiti:
            pronti.append(compito("debolezza", deb, nomi_cwe(), "en",
                                  "Map the vulnerability description to its root-cause weakness in the Common Weakness "
                                  "Enumeration (CWE). Choose the most specific one that fits.", "CWE-<number>", False, visti))
        if "gravita" in a.compiti:
            pronti.append(compito("gravita", gra, {k: f"CVSS {v} severity" for k, v in
                                                   (("low", "0.1-3.9"), ("medium", "4.0-6.9"), ("high", "7.0-8.9"), ("critical", "9.0-10.0"))},
                                  "en", "Rate the severity of the vulnerability described, on the CVSS base scale.",
                                  "one word among low, medium, high, critical", True, visti))
    if "tecnica" in a.compiti:
        righe, nomi = leggi_attack(a.dati)
        pronti.append(compito("tecnica", righe, nomi, "en",
                              "Map the observed attacker or malware behaviour to its MITRE ATT&CK Enterprise technique "
                              "(the parent technique, never a sub-technique).", "T<four digits>", False))
    if "richiami" in a.compiti:
        pronti.append(compito("richiami", leggi_richiami(a.dati), CLASSI_RICHIAMO, "en",
                              "Assess the health risk of the recalled product described and assign the recall class.",
                              "Class I, Class II or Class III", True))
    f = QUI / "impronte.json"
    impronte = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    for c in pronti:
        (a.dati / f"{c['nome']}.json").write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
        impronte[c["nome"]] = impronta_compito(c)
        print(c["nome"], json.dumps(impronte[c["nome"]], ensure_ascii=False))
    f.write_text(json.dumps(impronte, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
