#!/usr/bin/env python3
"""
Prova della memoria di casi: un modello piccolo che vede casi simili già risolti batte uno grande da solo?

    python docs/misure/memoria_casi/prova.py sviluppo --modelli gemma4:e4b gemma4:12b --grande gemma4:26b-a4b-it-qat
    python docs/misure/memoria_casi/prova.py scegli                  congela le scelte in scelte.json
    python docs/misure/memoria_casi/prova.py prova                   una volta sola, con le scelte congelate
    python docs/misure/memoria_casi/prova.py rapporto

Non fa parte di Verice: niente in src/ lo importa. Parla solo con Ollama su questa macchina; i casi li
scarica prima prepara.py. Ogni risposta si salva subito: lo stesso comando riprende da dove era.
Protocollo e soglie: README.md in questa cartella. Solo libreria standard.
"""
import argparse
import gc
import heapq
import json
import math
import re
import statistics
import sys
import time
import urllib.error
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

QUI = Path(__file__).resolve().parent
sys.path.insert(0, str(QUI.parents[2] / "scripts"))
import prova_fase1 as F1  # noqa: E402  (chiamata solo loopback, intervallo di Wilson, impronta, computer)

DATI = Path.home() / ".cache" / "verice_memoria_casi"
RISULTATI = QUI / "risultati"
SCELTE = QUI / "scelte.json"
COMPITI = ("debolezza", "gravita", "tecnica", "richiami")
CONTROLLO = "richiami"           # fuori dalla sicurezza: dice se il metodo è generale, non entra nel verdetto
SENZA_MODELLO = ("voto", "classificatore")
DA_SOLO = ("nudo", "elenco", "ragiona")
CON_MEMORIA = ("simili", "confine")
VICINI, CANDIDATI = 8, 400       # casi mostrati; casi fra cui si cercano i precedenti delle due risposte in gara
VOCI_ELENCO = 120                # le etichette più frequenti in memoria, con il loro nome
TESTO_CASO, TESTO_DOMANDA = 500, 1800
RAGIONA = {"sviluppo": 40, "prova": 100}   # casi a compito: 17 secondi l'uno, misurati prima di cominciare

# Soglie fissate prima di misurare (README.md).
P_MASSIMA = 0.05
VANTAGGIO_MINIMO = 5.0           # punti sul migliore fra voto e classificatore
PRECISIONE_MINIMA = 0.95
COPERTURA_MINIMA = 0.50
COMPITI_MINIMI = 2               # su tre


class Errore(Exception):
    """Messaggio per chi esegue il banco."""


# ---------- memoria: ricerca dei casi simili (BM25) ----------

def parole(t: str) -> list[str]:
    return re.findall(r"[^\W\d_][\w\-]+", t.lower())


class Memoria:
    def __init__(self, casi: list[dict]):
        self.casi, self.indice, self.lunghezze = casi, defaultdict(list), []
        for i, c in enumerate(casi):
            conto = Counter(parole(c["testo"]))
            self.lunghezze.append(sum(conto.values()))
            for p, n in conto.items():
                self.indice[p].append((i, n))
        self.media = sum(self.lunghezze) / max(1, len(casi))

    def cerca(self, testo: str, k: int) -> list[tuple[int, float]]:
        n, punti = len(self.casi), defaultdict(float)
        for p in sorted(set(parole(testo))):
            dove = self.indice.get(p)
            if not dove or len(dove) > max(50, 0.4 * n):
                continue
            idf = math.log(1 + (n - len(dove) + 0.5) / (len(dove) + 0.5))
            for i, q in dove:
                punti[i] += idf * q * 2.2 / (q + 1.2 * (0.25 + 0.75 * self.lunghezze[i] / self.media))
        return heapq.nsmallest(k, punti.items(), key=lambda x: (-x[1], x[0]))


def voti(memoria: Memoria, vicini) -> list[tuple[str, float]]:
    """Le etichette dei casi vicini, pesate per somiglianza, dalla più votata; le quote sommano a uno."""
    c = defaultdict(float)
    for i, s in vicini:
        c[memoria.casi[i]["etichette"][0]] += s
    totale = sum(c.values()) or 1.0
    return sorted(((e, s / totale) for e, s in c.items()), key=lambda x: (-x[1], x[0]))


def scegli_confine(memoria: Memoria, vicini, prime: list[str]) -> list[tuple[str, list[int]]]:
    """I precedenti più vicini delle due etichette proposte dal classificatore, metà e metà."""
    gruppi = [(e, [i for i, _ in vicini if memoria.casi[i]["etichette"][0] == e][:VICINI // 2]) for e in prime[:2]]
    return [g for g in gruppi if g[1]]


# ---------- rivale senza modello linguistico: classificatore lineare ----------

class Classificatore:
    """Parole e coppie di parole con peso TF-IDF, regola passivo-aggressiva con media dei pesi: il classico
    che su testi brevi è difficile da battere. Si addestra sulla stessa memoria."""

    def __init__(self, casi: list[dict], giri: int = 4, passo: float = 0.5):
        df = Counter()
        for c in casi:
            df.update(set(self._segni(c["testo"])))
        n = len(casi)
        self.idf = {s: math.log((1 + n) / (1 + d)) + 1 for s, d in df.items() if d >= 2}
        esempi = [(self._vettore(c["testo"]), c["etichette"]) for c in casi]
        self.classi = sorted({e[0] for _, e in esempi})
        self.pesi, somme, t = defaultdict(dict), defaultdict(dict), 1
        for g in range(giri):
            # Un ordine diverso a ogni giro, ma sempre lo stesso da un'esecuzione all'altra.
            for i in sorted(range(n), key=lambda i: (i * 2654435761 + g * 40503) % 4294967291):
                x, giuste = esempi[i]
                p = self._punti(x)
                buona = max(giuste, key=lambda e: p.get(e, 0.0))
                rivale = max((e for e in p if e not in giuste), key=lambda e: p[e], default=None)
                if rivale is None:
                    rivale = next(e for e in self.classi if e not in giuste)
                perdita = 1 - p.get(buona, 0.0) + p.get(rivale, 0.0)
                if perdita > 0 and x:
                    tau = min(passo, perdita / 2)
                    for s, v in x.items():
                        for e, d in ((buona, tau * v), (rivale, -tau * v)):
                            self.pesi[s][e] = self.pesi[s].get(e, 0.0) + d
                            somme[s][e] = somme[s].get(e, 0.0) + t * d
                t += 1
        for s, per_classe in self.pesi.items():
            for e in per_classe:
                per_classe[e] -= somme[s][e] / t

    @staticmethod
    def _segni(testo: str) -> list[str]:
        p = parole(testo)
        return p + [f"{a} {b}" for a, b in zip(p, p[1:])]

    def _vettore(self, testo: str) -> dict[str, float]:
        v = {s: (1 + math.log(q)) * self.idf[s] for s, q in Counter(self._segni(testo)).items() if s in self.idf}
        norma = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {s: x / norma for s, x in v.items()}

    def _punti(self, x: dict[str, float]) -> dict[str, float]:
        out = defaultdict(float)
        for s, v in x.items():
            for e, w in self.pesi.get(s, {}).items():
                out[e] += v * w
        return out

    def classifica(self, testo: str, quante: int = 2) -> list[tuple[str, float]]:
        """Le etichette più probabili con il loro punteggio, dalla migliore."""
        p = sorted(self._punti(self._vettore(testo)).items(), key=lambda x: (-x[1], x[0]))[:quante]
        return p or [(self.classi[0], 0.0)]


# ---------- le domande ----------

_FRASI = {
    "en": {"solo": "Reply with the label only ({forma}). No other text.", "elenco": "Possible labels:", "domanda": "Text:",
           "altre": "Rarer labels outside this list are also allowed.",
           "simili": "Similar past cases and their assigned label (they may or may not apply):",
           "confine": "A statistical classifier is unsure between two labels, most likely first. Here are the closest past cases of "
                      "each. Compare the two groups, then decide for the new text: one of the two, or another label if neither fits.",
           "gruppo": "Cases labelled"},
    "it": {"solo": "Rispondi solo con l'etichetta ({forma}). Nessun altro testo.", "elenco": "Etichette possibili:", "domanda": "Testo:",
           "altre": "Sono ammesse anche etichette più rare, fuori da questo elenco.",
           "simili": "Casi passati simili e l'etichetta assegnata (possono valere oppure no):",
           "confine": "Un classificatore statistico è in dubbio fra due etichette, la più probabile per prima. Ecco i casi passati più "
                      "vicini di ciascuna. Confronta i due gruppi, poi decidi per il nuovo testo: una delle due, o un'altra se nessuna va bene.",
           "gruppo": "Casi con etichetta"},
}


def elenco(c: dict) -> list[str]:
    if c["chiuso"]:
        return sorted(c["etichette"])
    conto = Counter(r["etichette"][0] for r in c["memoria"])
    return [e for e, _ in sorted(conto.items(), key=lambda x: (-x[1], x[0])) if e in c["etichette"]][:VOCI_ELENCO]


def bracci(chiuso: bool, grande: bool) -> tuple[str, ...]:
    """Con un elenco chiuso «nudo» non esiste: senza le etichette la domanda non ha senso. Il ragionamento
    costa minuti: lo riceve solo il modello grande, perché il confronto con lui sia onesto."""
    return tuple(b for b in (*DA_SOLO, *CON_MEMORIA) if not (b == "nudo" and chiuso) and not (b == "ragiona" and not grande))


def messaggi(c: dict, testo: str, braccio: str, memoria: Memoria, vicini, prime: list[str]) -> list[dict]:
    f = _FRASI[c["lingua"]]
    sistema = [c["domanda"], f["solo"].format(forma=c["forma"])]
    if c["chiuso"] or braccio in ("elenco", "ragiona"):
        sistema += [f["elenco"], *(f"- {e}: {c['etichette'][e]}" for e in elenco(c))]
        if not c["chiuso"]:
            sistema.append(f["altre"])
    utente = []

    def riga(i):
        return "- " + memoria.casi[i]["testo"][:TESTO_CASO]
    gruppi = scegli_confine(memoria, vicini, prime) if braccio == "confine" else []
    if len(gruppi) == 2:
        utente.append(f["confine"])
        for e, quali in gruppi:
            utente += [f"{f['gruppo']} {e}:", *map(riga, quali)]
    elif braccio in CON_MEMORIA:
        utente.append(f["simili"])
        utente += [f"{riga(i)} => {memoria.casi[i]['etichette'][0]}" for i, _ in reversed(vicini[:VICINI])]
    utente += [f["domanda"], testo[:TESTO_DOMANDA]]
    return [{"role": "system", "content": "\n".join(sistema)}, {"role": "user", "content": "\n".join(utente)}]


_FORMA = {"debolezza": r"CWE-\d+", "tecnica": r"\bT\d{4}\b", "gravita": r"\b(?:low|medium|high|critical)\b", "richiami": r"\bClass (?:III|II|I)\b"}


def leggi_etichetta(compito: str, testo: str) -> str | None:
    """L'ultima, perché chi ragiona ad alta voce conclude in fondo."""
    t = re.findall(_FORMA[compito], testo or "", re.I)
    if not t:
        return None
    return t[-1].lower() if compito == "gravita" else "Class " + t[-1].split()[1].upper() if compito == "richiami" else t[-1].upper()


def chiedi(url: str, modello: str, msg: list[dict], ragiona: bool) -> dict:
    corpo = {"model": modello, "messages": msg, "stream": False, "think": ragiona, "keep_alive": "10m", "logprobs": not ragiona,
             "options": {"temperature": 0, "seed": 0, "num_ctx": 8192, "num_predict": 3072 if ragiona else 24}}
    t = time.monotonic()
    try:
        r = F1.chiama(url, "/api/chat", corpo)
    except urllib.error.HTTPError as e:
        raise Errore(f"Ollama rifiuta la richiesta per {modello} ({e.code}): {e.read()[:300]!r}") from e
    p = r.get("logprobs")
    return {"testo": (r["message"].get("content") or "").strip()[:200], "secondi": round(time.monotonic() - t, 3),
            "p": round(math.exp(sum(x["logprob"] for x in p)), 5) if p else None, "letti": r.get("prompt_eval_count") or 0,
            "scritti": r.get("eval_count") or 0, "tagliata": r.get("done_reason") == "length"}


def pesi(url: str, modello: str) -> list[str]:
    """Le impronte dei file del modello. Il nome non basta: lo stesso tag, riscaricato, può avere pesi diversi."""
    m = F1.chiama(url, "/api/show", {"model": modello})["modelfile"]
    return re.findall(r"^(?:FROM|DRAFT|ADAPTER)\s.*sha256-([0-9a-f]{12})", m, re.M)


# ---------- esecuzione ----------

def carica(compito: str, dati: Path) -> dict:
    f = dati / f"{compito}.json"
    if not f.is_file():
        raise Errore(f"manca {f.name}: prima serve prepara.py")
    return json.loads(f.read_text(encoding="utf-8"))


def testata(compiti) -> dict:
    impronte = json.loads((QUI / "impronte.json").read_text(encoding="utf-8"))
    return {"banco": F1.impronta(Path(__file__)), "casi": {c: impronte[c] for c in compiti}}


def apri(percorso: Path, attesa: dict, url: str) -> list[dict]:
    """Le righe già scritte; si rifiuta di riprendere se banco o casi sono cambiati nel frattempo."""
    prima, righe = F1.leggi_righe(percorso)
    if prima is None:
        percorso.parent.mkdir(parents=True, exist_ok=True)
        nuova = attesa | {"quando": datetime.now(timezone.utc).isoformat(timespec="seconds"), "computer": F1.computer(),
                          "ollama": F1.chiama(url, "/api/version")["version"]}
        percorso.write_text(json.dumps(nuova, ensure_ascii=False) + "\n", encoding="utf-8")
        return []
    for k, v in attesa.items():
        if prima.get(k) != v:
            raise Errore(f"{percorso.name} è nato con un altro «{k}»: si conserva e se ne comincia uno nuovo con --uscita")
    return righe


def esegui(parte: str, compiti, modelli, grande: str | None, uscita: Path, dati: Path, url: str, limite: int | None,
           limite_ragiona: int, ragiona_su) -> None:
    righe = apri(uscita, testata(compiti), url)
    fatte = {(r["compito"], r["braccio"], r["modello"], r["caso"]) for r in righe if r.get("tipo") != "pesi"}
    noti = {r["modello"]: r["pesi"] for r in righe if r.get("tipo") == "pesi"}
    tutti = [*modelli, *([grande] if grande else [])]
    with uscita.open("a", encoding="utf-8") as f:
        def scrivi(r):
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
        for m in tutti:
            ora = pesi(url, m)
            if m not in noti:
                scrivi({"tipo": "pesi", "modello": m, "pesi": ora})
            elif noti[m] != ora:
                raise Errore(f"{m} ha pesi diversi da quelli della prima parte della misura")
        pronti, chiuso, clas = {}, {}, None
        for n in compiti:
            c = carica(n, dati)
            casi = c[parte][:limite]
            mem = Memoria(c["memoria"])
            vicini = {x["id"]: mem.cerca(x["testo"], CANDIDATI) for x in casi}
            # Il classificatore serve anche al braccio «confine»: le sue due proposte si salvano, così chi
            # riprende non lo addestra di nuovo.
            prime = {r["caso"]: r["prime"] for r in righe if r.get("braccio") == "classificatore" and r["compito"] == n}
            if any(x["id"] not in prime for x in casi):
                t, clas = time.monotonic(), Classificatore(c["memoria"])
                print(f"{n}: classificatore addestrato in {time.monotonic() - t:.0f} s", flush=True)
                for x in casi:
                    if x["id"] in prime:
                        continue
                    v, k = voti(mem, vicini[x["id"]][:VICINI]) or [(None, 0.0)], clas.classifica(x["testo"])
                    prime[x["id"]] = [e for e, _ in k]
                    distacco = k[0][1] - (k[1][1] if len(k) > 1 else 0.0)
                    scrivi({"compito": n, "braccio": "voto", "modello": "", "caso": x["id"], "risposta": v[0][0], "p": round(v[0][1], 5), "secondi": 0.0})
                    scrivi({"compito": n, "braccio": "classificatore", "modello": "", "caso": x["id"], "risposta": k[0][0],
                            "p": round(distacco, 5), "secondi": 0.0, "prime": prime[x["id"]]})
            # Le domande si scrivono tutte adesso: indici e classificatore occupano gigabyte, e un modello grande
            # che li trova ancora in memoria finisce a lavorare sul disco.
            pronti[n] = {b: [(x["id"], messaggi(c, x["testo"], b, mem, vicini[x["id"]], prime[x["id"]])) for x in casi]
                         for b in (*DA_SOLO, *CON_MEMORIA)}
            chiuso[n] = c["chiuso"]
            quanti = len(c["memoria"])
            del c, mem, vicini
            clas = None
            gc.collect()
            print(f"{n}: {len(casi)} casi, memoria {quanti}", flush=True)
        for m in tutti:                                  # un modello alla volta: caricarli costa più che usarli
            giri = [(b, n) for n in pronti for b in bracci(chiuso[n], m == grande) if b != "ragiona" or n in ragiona_su]
            for b, n in sorted(giri, key=lambda g: g[0] == "ragiona"):       # il ragionamento, lentissimo, per ultimo
                t = time.monotonic()
                for caso, msg in pronti[n][b][:limite_ragiona if b == "ragiona" else None]:
                    if (n, b, m, caso) in fatte:
                        continue
                    r = chiedi(url, m, msg, b == "ragiona")
                    scrivi({"compito": n, "braccio": b, "modello": m, "caso": caso, "risposta": leggi_etichetta(n, r["testo"]), **r})
                print(f"{m} · {n} · {b}: {time.monotonic() - t:.0f} s", flush=True)
            F1.chiama(url, "/api/generate", {"model": m, "keep_alive": 0})


# ---------- conti ----------

def test_segni(a: int, b: int) -> float:
    """Probabilità di un divario così, o più grande, se i due fossero pari. Contano solo i casi in cui differiscono."""
    n, k = a + b, min(a, b)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


class Voti:
    """Le risposte di una parte, già confrontate con quelle giuste."""

    def __init__(self, righe: list[dict], giuste: dict[str, dict[str, list[str]]]):
        self.r = defaultdict(dict)
        for x in righe:
            if x.get("tipo") != "pesi" and x["caso"] in giuste.get(x["compito"], {}):
                self.r[x["compito"], x["braccio"], x["modello"]][x["caso"]] = x | {"ok": x["risposta"] in giuste[x["compito"]][x["caso"]]}

    def giusti(self, k) -> tuple[int, int]:
        return sum(x["ok"] for x in self.r[k].values()), len(self.r[k])

    def quota(self, k) -> float:
        a, n = self.giusti(k)
        return a / n if n else 0.0

    def confronto(self, a, b) -> tuple[int, int, float]:
        """(solo a giusto, solo b giusto, p) sui casi che hanno entrambi."""
        comuni = self.r[a].keys() & self.r[b].keys()
        x = sum(self.r[a][i]["ok"] and not self.r[b][i]["ok"] for i in comuni)
        y = sum(self.r[b][i]["ok"] and not self.r[a][i]["ok"] for i in comuni)
        return x, y, test_segni(x, y)

    def fiducia(self, k, regola: str) -> dict[str, float]:
        """Probabilità data dal modello, più un punto per ogni rivale senza modello che dice la stessa cosa."""
        out = {}
        for i, x in self.r[k].items():
            d_accordo = sum(b in regola and self.r[k[0], b, ""].get(i, {}).get("risposta") == x["risposta"] for b in SENZA_MODELLO)
            out[i] = (x["p"] or 0.0) + d_accordo if x["risposta"] else -1.0
        return out

    def astensione(self, k, regola: str, soglia: float) -> tuple[int, int, int]:
        """(giusti, risposti, totale) rispondendo solo sopra la soglia."""
        f = self.fiducia(k, regola)
        si = [i for i in f if f[i] >= soglia]
        return sum(self.r[k][i]["ok"] for i in si), len(si), len(f)


# «Sa quando tacere» vale solo se lo fa meglio del classificatore da solo: il rapporto mostra anche quello.
REGOLE = ("sola probabilità", "probabilità e voto", "probabilità e classificatore", "probabilità, voto e classificatore")


def soglia_migliore(v: Voti, k, regole) -> tuple[str, float | None]:
    """(regola, soglia) che risponde a più casi restando sopra la precisione minima; almeno 40 risposte."""
    migliore = (0, 0.0, regole[0], None)
    for regola in regole:
        for s in sorted(set(v.fiducia(k, regola).values())):
            giusti, risposti, _ = v.astensione(k, regola, s)
            if risposti >= 40 and giusti / risposti >= PRECISIONE_MINIMA and (risposti, giusti / risposti) > migliore[:2]:
                migliore = (risposti, giusti / risposti, regola, s)
    return migliore[2], migliore[3]


def scegli(v: Voti, compiti, modelli, grande: str) -> dict:
    """Tutto ciò che si può decidere si decide sui casi di sviluppo e si congela."""
    out = {}
    for n in compiti:
        memoria = [(n, b, m) for m in modelli for b in CON_MEMORIA if v.r[n, b, m]]
        soli = [(n, b, grande) for b in DA_SOLO if v.r[n, b, grande]]
        if not memoria or not soli:
            raise Errore(f"{n}: sullo sviluppo mancano i bracci da confrontare")
        k = max(memoria, key=v.quota)                    # a parità vince il primo: i modelli si elencano dal più piccolo
        comuni = set.intersection(*(set(v.r[s]) for s in soli))
        g = max(soli, key=lambda s: sum(v.r[s][i]["ok"] for i in comuni))
        regola, soglia = soglia_migliore(v, k, REGOLE)
        out[n] = {"candidato": [k[1], k[2]], "grande": [g[1], g[2]], "regola": regola, "soglia": soglia,
                  "soglia_classificatore": soglia_migliore(v, (n, "classificatore", ""), REGOLE[:1])[1]}
    return out


def giudica(v: Voti, scelte: dict) -> dict:
    out = {}
    for n, s in scelte.items():
        k, g = (n, *s["candidato"]), (n, *s["grande"])
        a, b, p = v.confronto(k, g)
        base = max(SENZA_MODELLO, key=lambda x: v.quota((n, x, "")))
        vantaggio = 100 * (v.quota(k) - v.quota((n, base, "")))
        giusti, risposti, totale = v.astensione(k, s["regola"], s["soglia"]) if s["soglia"] is not None else (0, 0, len(v.r[k]))
        prove = {"batte il grande da solo": a > b and p < P_MASSIMA, "supera i rivali senza modello": vantaggio >= VANTAGGIO_MINIMO,
                 "sa quando tacere": bool(risposti) and giusti / risposti >= PRECISIONE_MINIMA and risposti / totale >= COPERTURA_MINIMA}
        out[n] = {"candidato": k, "grande": g, "contro_grande": (a, b, p), "base": base, "vantaggio": vantaggio,
                  "astensione": (giusti, risposti, totale), "prove": prove, "astensione_classificatore": (
                      v.astensione((n, "classificatore", ""), REGOLE[0], s["soglia_classificatore"]) if s.get("soglia_classificatore") is not None else (0, 0, totale)), "passa": all(prove.values())}
    return out


def _quota(a: int, n: int) -> str:
    if not n:
        return "–"
    x, y = F1.intervallo(a, n)
    return f"{100 * a / n:.0f}% ({100 * x:.0f}–{100 * y:.0f})"


def rapporto(parte: str, prima: dict, righe: list[dict], v: Voti, scelte: dict | None) -> str:
    c = prima["computer"]
    out = [f"# Memoria di casi: {'prova' if parte == 'prova' else 'sviluppo'}", "",
           f"Misura del {prima['quando'][:10]} · {c['sistema']}, {c['cpu']}, {c['ram_gib']} GiB di RAM · Ollama {prima['ollama']} · banco `{prima['banco']}`", ""]
    if parte != "prova":
        out += ["**Casi di sviluppo: servono a scegliere, non a dimostrare.** Le quote qui sono ottimiste.", ""]
    out += ["Pesi: " + "; ".join(f"`{r['modello']}` {' + '.join(r['pesi'])}" for r in righe if r.get("tipo") == "pesi"), ""]
    if scelte:
        esiti = giudica(v, scelte)
        sicurezza = [n for n in esiti if n != CONTROLLO]
        passati = sum(esiti[n]["passa"] for n in sicurezza)
        if parte == "prova" and len(sicurezza) == 3:
            out += [f"## Verdetto: {'passa' if passati >= COMPITI_MINIMI else 'non passa'} ({passati} compiti su 3, ne servono {COMPITI_MINIMI})", ""]
        out += ["| Compito | Candidato | Contro il grande da solo | Sui rivali senza modello | Quando risponde | Classificatore, quando risponde | Esito |", "|---|---|---|---|---|---|---|"]
        for n, e in esiti.items():
            a, b, p = e["contro_grande"]
            g, r, t = e["astensione"]
            gc, rc, _ = e["astensione_classificatore"]
            out.append(f"| {n}{' (controllo)' if n == CONTROLLO else ''} | {e['candidato'][2]}, {e['candidato'][1]} | {a} a {b} contro «{e['grande'][1]}», p = {p:.2g} "
                       f"| {e['vantaggio']:+.1f} punti su {e['base']} | {f'{g}/{r} giusti su {t} casi' if r else 'nessuna soglia utile'} "
                       f"| {f'{gc}/{rc} giusti' if rc else 'nessuna soglia utile'} | {'**passa**' if e['passa'] else 'non passa: ' + ', '.join(k for k, x in e['prove'].items() if not x)} |")
        a = b = 0
        for n, e in esiti.items():
            x, y, _ = v.confronto((n, "confine", e["candidato"][2]), (n, "simili", e["candidato"][2]))
            a, b = a + x, b + y
        out += ["", f"Memoria di confine contro casi simili, tutti i compiti insieme: {a} a {b}, p = {test_segni(a, b):.2g}. "
                f"{'Si tiene.' if a > b and test_segni(a, b) < P_MASSIMA else 'Non migliora: si resta sui casi simili.'}", ""]
    for n in dict.fromkeys(k[0] for k in v.r):
        out += [f"## {n}", "", "| Modello | Braccio | Giusti (95%) | Casi | Mediana |", "|---|---|---|---|---|"]
        for k in [k for k in v.r if k[0] == n and v.r[k]]:
            a, t = v.giusti(k)
            tagliate = sum(bool(x.get("tagliata")) for x in v.r[k].values())
            out.append(f"| {k[2] or 'nessuno'} | {k[1]}{f' ({tagliate} tagliate)' if tagliate else ''} | {_quota(a, t)} | {t} | "
                       f"{statistics.median(x['secondi'] for x in v.r[k].values()):.2f} s |")
        out.append("")
    return "\n".join(out)


def leggi_voti(parte: str, uscita: Path, dati: Path) -> tuple[dict, list[dict], Voti]:
    prima, righe = F1.leggi_righe(uscita)
    if prima is None:
        raise Errore(f"manca {uscita.name}: prima serve «{parte}»")
    giuste = {n: {x["id"]: x["etichette"] for x in carica(n, dati)[parte]} for n in prima["casi"]}
    return prima, righe, Voti(righe, giuste)


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    a.add_argument("passo", choices=("sviluppo", "scegli", "prova", "rapporto"))
    a.add_argument("--modelli", nargs="+", default=["gemma4:e4b", "gemma4:12b"], help="dal più piccolo; ricevono la memoria")
    a.add_argument("--grande", default="gemma4:26b-a4b-it-qat", help="il modello da battere da solo")
    a.add_argument("--senza-grande", action="store_true")
    a.add_argument("--compiti", nargs="+", choices=COMPITI, default=list(COMPITI))
    a.add_argument("--limite", type=int, help="solo i primi N casi: giro di controllo, da scrivere altrove con --uscita")
    a.add_argument("--ragiona", type=int, help="casi a compito per il braccio che ragiona, sullo sviluppo")
    a.add_argument("--uscita", type=Path)
    a.add_argument("--dati", type=Path, default=DATI)
    a.add_argument("--ollama", default=F1.OLLAMA)
    a = a.parse_args(argv)
    sviluppo, prova = (RISULTATI / f"{p}.jsonl" for p in ("sviluppo", "prova"))
    try:
        if a.passo == "sviluppo":
            if a.limite and not a.uscita:
                raise Errore("con --limite serve --uscita: un giro di controllo non si mescola alla misura")
            esegui("sviluppo", a.compiti, a.modelli, None if a.senza_grande else a.grande, a.uscita or sviluppo, a.dati, a.ollama, a.limite,
                   RAGIONA["sviluppo"] if a.ragiona is None else a.ragiona, a.compiti)
        elif a.passo == "scegli":
            if prova.is_file():
                raise Errore("la prova è già cominciata: le scelte non si toccano più")
            prima, _, v = leggi_voti("sviluppo", a.uscita or sviluppo, a.dati)
            s = {"banco": prima["banco"], "modelli": a.modelli, "grande": a.grande, "scelte": scegli(v, list(prima["casi"]), a.modelli, a.grande)}
            SCELTE.write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            print(json.dumps(s, ensure_ascii=False, indent=1))
        elif a.passo == "prova":
            if not SCELTE.is_file():
                raise Errore("mancano le scelte congelate: prima «sviluppo», poi «scegli»")
            if a.limite or a.uscita or a.ragiona is not None:
                raise Errore("la prova si fa intera e in un posto solo: niente --limite, --ragiona o --uscita")
            s = json.loads(SCELTE.read_text(encoding="utf-8"))
            if s["banco"] != F1.impronta(Path(__file__)):
                raise Errore("il banco è cambiato dopo le scelte: lo sviluppo va rifatto")
            # Il ragionamento si rifà solo dove, sullo sviluppo, era il modo migliore di usare il grande.
            esegui("prova", list(s["scelte"]), s["modelli"], s["grande"], prova, a.dati, a.ollama, None, RAGIONA["prova"],
                   [n for n, x in s["scelte"].items() if x["grande"][0] == "ragiona"])
        if a.passo in ("rapporto", "prova", "sviluppo"):
            scelte = json.loads(SCELTE.read_text(encoding="utf-8"))["scelte"] if SCELTE.is_file() else None
            for parte, f in (("sviluppo", a.uscita or sviluppo), ("prova", prova)):
                if f.is_file() and not (a.passo == "sviluppo" and parte == "prova"):
                    prima, righe, v = leggi_voti(parte, f, a.dati)
                    f.with_suffix(".md").write_text(rapporto(parte, prima, righe, v, scelte if not a.limite else None) + "\n", encoding="utf-8")
                    print(f"rapporto: {f.with_suffix('.md').name}")
    except (Errore, F1.ErroreCasi) as e:
        print(f"Errore: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
