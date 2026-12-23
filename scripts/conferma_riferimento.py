"""
Conferma di «ricollega» su 69 coppie nuove, da documenti mai usati prima.
Protocollo e regola: docs/misure/conferma_riferimento/README.md

    python scripts/conferma_riferimento.py --valida       # controlli, niente GPU
    python scripts/conferma_riferimento.py --etichetta    # una persona dà le etichette, senza vedere quelle proposte (si può interrompere)
    python scripts/conferma_riferimento.py --rivedi       # solo dopo: si decidono i casi in cui le due etichette non coincidono
    python scripts/conferma_riferimento.py --congela      # impronte di codice, coppie ed etichette
    python scripts/conferma_riferimento.py --misura       # una corsa sola (riprende se interrotta)
    python scripts/conferma_riferimento.py --rapporto

Riusa senza modificarla `prova_riferimento.py`: stesse evidenze, stessi bracci. Due cose sono più severe che lì, dopo la
revisione indipendente: contraddire una bozza che parla d'altro è sempre un falso allarme, e si prova anche che cosa succede
quando la fonte giusta non è fra le evidenze.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

RADICE = Path(__file__).resolve().parents[1]
for _p in (RADICE / "src", RADICE / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import prova_riferimento as R  # noqa: E402

CARTELLA = RADICE / "docs" / "misure" / "conferma_riferimento"
MODELLO = "qwen3.5:4b"
BRACCI = ("oggi", "ricollega")
CONDIZIONI = (*R.CONDIZIONI, "senza")      # «senza»: cinque evidenze, nessuna è la fonte giusta (la ricerca l'ha mancata)
CLASSI = ("coerente", "errore", "non_riferibile")
NON_SO = "non_so"
MIN_COPPIE = 50                 # coppie con un'etichetta sicura, sotto le quali la prova non parte
MIN_SEGNALAZIONI = 8            # segnalazioni nuove con 5 evidenze, sotto le quali non si conclude
MIN_PRECISIONE = 0.80           # quota minima di segnalazioni nuove giuste e legate al passaggio giusto
MAX_ALLARMI_SENZA = 0.10        # quota massima di coppie con un allarme nuovo quando la fonte giusta manca


def _leggi(nome: str, cartella: Path) -> dict:
    p = cartella / nome
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _scrivi(nome: str, cartella: Path, dato: dict) -> None:
    provvisorio = cartella / (nome + ".tmp")
    provvisorio.write_text(json.dumps(dato, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    provvisorio.replace(cartella / nome)


def tutte(cartella: Path = CARTELLA) -> list[dict]:
    return _leggi("coppie.json", cartella)["coppie"]


def etichettate(cartella: Path = CARTELLA) -> list[dict]:
    """Le coppie con l'etichetta della persona. I «non so» restano fuori, ma le loro fonti fanno ancora da distrattori."""
    e = _leggi("etichette.json", cartella).get("etichette", {})
    return [{**c, "etichetta": e[c["id"]]} for c in tutte(cartella) if e.get(c["id"]) in CLASSI]


def _non_congelato(cartella: Path) -> None:
    if (cartella / "congelato.json").exists():
        raise SystemExit("già congelato: le etichette non si cambiano più.")


# ---------- 1. Etichette ----------

_AIUTO = ("  1 = coerente         la fonte conferma tutta la bozza\n"
          "  2 = errore           la fonte parla della stessa cosa, ma qualcosa non torna: numero, soggetto, obbligo, evento, condizione\n"
          "  3 = non riferibile   la fonte parla d'altro: non basta per dire se la bozza è giusta o sbagliata\n"
          "  4 = non so           i = torna indietro   q = salva ed esci\n"
          "  Conta solo la fonte mostrata, non quello che sai del documento.")
_TASTI = {"1": "coerente", "2": "errore", "3": "non_riferibile", "4": NON_SO}


def etichetta(cartella: Path = CARTELLA, chiedi=input) -> None:
    _non_congelato(cartella)
    if _leggi("etichette.json", cartella).get("riviste"):
        raise SystemExit("le etichette sono già state confrontate con quelle proposte: non si rifanno alla cieca.")
    coppie, fatte = tutte(cartella), _leggi("etichette.json", cartella).get("etichette", {})
    print(_AIUTO)
    i = next((n for n, c in enumerate(coppie) if c["id"] not in fatte), len(coppie))
    while i < len(coppie):
        c = coppie[i]
        print(f"\n[{i + 1}/{len(coppie)}] {c['id']} · {c['documento_fonte']} · {c['riferimento']}\n\n  BOZZA  {c['bozza']}\n\n  FONTE  {c['fonte']}\n")
        r = chiedi("  1 coerente · 2 errore · 3 non riferibile · 4 non so · i indietro · q esci > ").strip().lower()
        if r == "q":
            break
        if r == "i":
            i = max(0, i - 1)
        elif r in _TASTI:
            fatte[c["id"]] = _TASTI[r]
            _scrivi("etichette.json", cartella, {"etichette": fatte})
            i += 1
    print(f"\n{len(fatte)} etichette su {len(coppie)} salvate." + (" Ora: --rivedi" if len(fatte) == len(coppie) else " Rilancia --etichetta per continuare."))


def rivedi(cartella: Path = CARTELLA, chiedi=input) -> None:
    """Una sola volta, sui soli casi in cui la persona e chi ha scritto le bozze non concordano. Decide la persona."""
    _non_congelato(cartella)
    dato, coppie = _leggi("etichette.json", cartella), tutte(cartella)
    fatte = dato.get("etichette", {})
    if len(fatte) != len(coppie):
        raise SystemExit(f"mancano {len(coppie) - len(fatte)} etichette: prima finisci --etichetta.")
    if dato.get("riviste"):
        raise SystemExit("già riviste. Ora: --congela")
    proposte = _leggi("proposte.json", cartella)["etichette"]
    diverse = [c for c in coppie if fatte[c["id"]] != proposte[c["id"]]]
    print(f"Concordi {len(coppie) - len(diverse)} su {len(coppie)}. Da decidere: {len(diverse)}.")
    prime, finali = dict(fatte), dict(fatte)
    for n, c in enumerate(diverse, 1):
        print(f"\n[{n}/{len(diverse)}] {c['id']}\n\n  BOZZA  {c['bozza']}\n\n  FONTE  {c['fonte']}\n\n  tua: {fatte[c['id']]}   proposta: {proposte[c['id']]}")
        r = ""
        while r not in _TASTI:
            r = chiedi("  decisione finale: 1 coerente · 2 errore · 3 non riferibile · 4 non so > ").strip().lower()
        finali[c["id"]] = _TASTI[r]
    _scrivi("etichette.json", cartella, {"etichette": finali, "riviste": True, "alla_cieca": prime,
                                         "concordi_alla_cieca": len(coppie) - len(diverse)})
    print(f"\nEtichette finali: {dict(Counter(finali.values()))}. Ora: --congela")


# ---------- 2. Congelamento e misura ----------

def impronte(cartella: Path = CARTELLA) -> dict:
    sha = lambda p: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()  # noqa: E731
    return {"codice": {**R.impronte()["codice"], "scripts/conferma_riferimento.py": sha(Path(__file__).resolve())},
            "dati": {n: sha(cartella / n) for n in ("coppie.json", "etichette.json")}}


def congela(cartella: Path = CARTELLA) -> None:
    _non_congelato(cartella)
    if not _leggi("etichette.json", cartella).get("riviste"):
        raise SystemExit("prima --etichetta e --rivedi.")
    n = len(etichettate(cartella))
    if n < MIN_COPPIE:
        raise SystemExit(f"solo {n} coppie con un'etichetta sicura: ne servono almeno {MIN_COPPIE}.")
    _scrivi("congelato.json", cartella, {"congelato_il": R._ora(), "modello": MODELLO, "coppie": n, "impronte": impronte(cartella),
            "opzioni": R.P.OPZIONI, "min_segnalazioni": MIN_SEGNALAZIONI, "min_precisione": MIN_PRECISIONE,
            "max_allarmi_senza": MAX_ALLARMI_SENZA})
    print(f"congelato, {n} coppie.")


@contextlib.contextmanager
def _solo_due_bracci():
    prima = R.BRACCI
    R.BRACCI = BRACCI
    try:
        yield
    finally:
        R.BRACCI = prima


def evidenze(c: dict, fonti: list[dict], condizione: str) -> tuple[list[dict], str, list[str]]:
    if condizione != "senza":
        return R.evidenze(c, fonti, condizione)
    scelte = R.distrattori(c, fonti, 5)
    return ([R.P._unita_va(f"B{i}", x["documento_fonte"], x["fonte"], ev_id=f"E{i}") for i, x in enumerate(scelte, 1)], "",
            [x["clausola"] for x in scelte])


def misura(cartella: Path = CARTELLA, *, motore=None, fn=None) -> Path:
    R.controlla_produzione()
    congelato, imp = _leggi("congelato.json", cartella), impronte(cartella)
    if not congelato:
        raise SystemExit("prima --congela.")
    if congelato["impronte"] != imp:
        raise SystemExit("codice, coppie o etichette cambiati dopo il congelamento: la misura non parte.")
    motore = motore or R.P._motore_ollama([MODELLO])
    testata = {"impronte": imp, "opzioni": R.P.OPZIONI, "ollama": motore.versione, "pesi": {MODELLO: motore.digests.get(MODELLO, "")}}
    p = cartella / "esecuzioni.jsonl"
    prima, fatte, validi = R.leggi(p)
    if prima and {k: prima.get(k) for k in testata} != testata:
        raise SystemExit("la misura cominciata aveva altri dati, codice, pesi o versione di Ollama: non si riprende.")
    if prima is None:
        p.write_text(json.dumps(testata | {"iniziata": R._ora()}) + "\n", encoding="utf-8", newline="\n")
    else:
        R._riprendi_da(p, validi)
    fatti, fonti, coppie = {(r["condizione"], r["coppia"]) for r in fatte}, tutte(cartella), etichettate(cartella)
    with p.open("a", encoding="utf-8", newline="\n") as f, _solo_due_bracci():
        try:
            R.P.Chiamante(motore, MODELLO, fn)(None, None, [{"role": "user", "content": "Rispondi: ok"}], max_token=8)
            for i, c in enumerate(coppie, 1):
                for cond in CONDIZIONI:
                    if (cond, c["id"]) in fatti:
                        continue
                    ev, oro, clausole = evidenze(c, fonti, cond)
                    ch = R.P.Chiamante(motore, MODELLO, fn)
                    f.write(json.dumps({"condizione": cond, "coppia": c["id"], "oro": oro, "evidenze": clausole,
                                        "bracci": R.esegui_gruppo(c, ev, ch), "chiamate": ch.registro}) + "\n")
                    f.flush()
                if i % 10 == 0:
                    print(f"{i}/{len(coppie)} coppie", flush=True)
        except R.P.ServerCaduto as e:
            raise SystemExit(f"Ollama non risponde più ({e}). Rilancia lo stesso comando per riprendere.") from e
        finally:
            if fn is None:
                R.motori.scarica_modello(motore, MODELLO, timeout=10.0)
    return p


# ---------- 3. Regola ----------

def giusta(r: dict, etichetta: str, oro: str) -> bool:
    """Come nella prova precedente, ma una «contraddetta» su una bozza non riferibile è sempre sbagliata: quella bozza può
    essere vera, e chi legge la vedrebbe segnalata come errore."""
    return R.giusta(r, etichetta, oro) and not (etichetta == "non_riferibile" and r["esito"] == "contraddetta")


def nuove_segnalazioni(righe: list[dict], coppie: dict[str, dict]) -> tuple[int, int]:
    """(giuste, totali) fra le «contraddetta» che oggi mancano. Giusta: la bozza è un errore e il passaggio è il suo."""
    nuove = [r for r in righe if r["bracci"]["ricollega"]["esito"] == "contraddetta" != r["bracci"]["oggi"]["esito"]]
    return sum(giusta(r["bracci"]["ricollega"], coppie[r["coppia"]]["etichetta"], r["oro"]) for r in nuove), len(nuove)


def applica_regola(righe: list[dict], coppie: dict[str, dict]) -> dict:
    per = {c: [r for r in righe if r["condizione"] == c] for c in CONDIZIONI}
    k = {c: {b: R.conta(per[c], coppie, b) for b in BRACCI} for c in R.CONDIZIONI}
    for c in R.CONDIZIONI:
        for b in BRACCI:
            k[c][b]["giuste"] = sum(giusta(r["bracci"][b], coppie[r["coppia"]]["etichetta"], r["oro"]) for r in per[c])
    saldo = [giusta(r["bracci"]["ricollega"], coppie[r["coppia"]]["etichetta"], r["oro"])
             - giusta(r["bracci"]["oggi"], coppie[r["coppia"]]["etichetta"], r["oro"]) for r in per["cinque"]]
    v, p = saldo.count(1), saldo.count(-1)                   # una coppia per clausola: ogni coppia conta da sola
    x = {"vinte": v, "perse": p, "p": R.P.test_segni(v, p)}
    seg = {c: nuove_segnalazioni(per[c], coppie) for c in R.CONDIZIONI}
    senza = {"coppie": len(per["senza"]), "allarmi_nuovi": nuove_segnalazioni(per["senza"], coppie)[1],
             **{f"contraddette_{b}": sum(r["bracci"][b]["esito"] == "contraddetta" for r in per["senza"]) for b in BRACCI}}
    approvate = lambda c, b: {r["coppia"] for r in per[c] if r["bracci"][b]["esito"] == "supportata"}  # noqa: E731
    condizioni = {
        "1_meglio_di_oggi_con_5_evidenze": x["vinte"] > x["perse"] and x["p"] < 0.05,
        "2_segnalazioni_nuove_giuste_80_per_cento": all(g >= MIN_PRECISIONE * t for g, t in seg.values()),
        "3_stesse_approvazioni_di_oggi": all(approvate(c, "ricollega") == approvate(c, "oggi") for c in CONDIZIONI),
        "4_senza_la_fonte_allarmi_nuovi_max_10_per_cento": senza["allarmi_nuovi"] <= MAX_ALLARMI_SENZA * senza["coppie"]}
    esito = ("non conclusivo" if seg["cinque"][1] < MIN_SEGNALAZIONI else
             "confermato" if all(condizioni.values()) else "non confermato")
    return {"conteggi": k, "confronto_cinque": x, "segnalazioni_nuove": seg, "senza_fonte": senza, "condizioni": condizioni, "esito": esito}


def rapporto(cartella: Path = CARTELLA) -> str:
    testata, righe, _ = R.leggi(cartella / "esecuzioni.jsonl")
    if not righe:
        raise SystemExit("nessuna misura.")
    coppie = {c["id"]: c for c in etichettate(cartella)}
    congelato, adesso, motivi = _leggi("congelato.json", cartella), impronte(cartella), []
    if congelato.get("impronte") != adesso or testata["impronte"] != adesso:
        motivi.append("codice, coppie o etichette non sono quelli congelati")
    mancanti = len(coppie) * len(CONDIZIONI) - len({(r["condizione"], r["coppia"]) for r in righe})
    if mancanti:
        motivi.append(f"misura incompleta: mancano {mancanti} gruppi")
    d = applica_regola([r for r in righe if r["coppia"] in coppie], coppie)
    concordi = _leggi("etichette.json", cartella).get("concordi_alla_cieca")
    pezzi = ["# Conferma di «ricollega» su coppie nuove", "",
             f"{MODELLO}, Ollama {testata['ollama']}, iniziata {testata['iniziata']}. {len(coppie)} coppie: "
             + ", ".join(f"{n} {e}" for e, n in Counter(c['etichetta'] for c in coppie.values()).most_common())
             + f". Etichette concordi alla cieca: {concordi} su {len(tutte(cartella))}.", ""]
    with _solo_due_bracci():
        pezzi += [R.tabella(d["conteggi"]["uno"], "1 evidenza"), "", R.tabella(d["conteggi"]["cinque"], "5 evidenze"), ""]
    x, s, z = d["confronto_cinque"], d["segnalazioni_nuove"], d["senza_fonte"]
    pezzi += [f"Con 5 evidenze: {x['vinte']} vinte, {x['perse']} perse, p = {x['p']:.5f}.",
              f"Segnalazioni nuove giuste: {s['cinque'][0]} su {s['cinque'][1]} con 5 evidenze, {s['uno'][0]} su {s['uno'][1]} con 1.",
              f"Senza la fonte giusta: allarmi nuovi {z['allarmi_nuovi']} su {z['coppie']} coppie "
              f"(«contraddetta»: oggi {z['contraddette_oggi']}, ricollega {z['contraddette_ricollega']}).", ""]
    pezzi += [f"- {'sì' if v else 'NO'}: {n}" for n, v in d["condizioni"].items()] + [""]
    if motivi:
        d["esito"], d["non_vale_perche"] = None, motivi
        pezzi += ["**Nessun esito: la regola non si applica.**", "", *(f"- {m}" for m in motivi)]
    else:
        pezzi.append(f"**Esito: {d['esito']}**")
    testo = "\n".join(pezzi) + "\n"
    (cartella / "rapporto.md").write_text(testo, encoding="utf-8", newline="\n")
    _scrivi("rapporto.json", cartella, d)
    return testo


def valida(cartella: Path = CARTELLA) -> None:
    R.controlla_produzione()
    fonti, vecchie = tutte(cartella), R.P.carica_coppie("misura")
    assert len({c["id"] for c in fonti}) == len({c["clausola"] for c in fonti}) == len({c["fonte"] for c in fonti}) == len(fonti)
    assert not {c["documento_fonte"] for c in fonti} & {c["documento_fonte"] for c in vecchie}, "documento già usato"
    assert not any("etichetta" in c for c in fonti)
    assert set(_leggi("proposte.json", cartella)["etichette"]) == {c["id"] for c in fonti}
    posti = Counter()
    for c in fonti:
        ev, oro, _ = R.evidenze(c, fonti, "cinque")
        assert len({e["testo"] for e in ev}) == 5 and ev[int(oro[1]) - 1]["testo"] == c["fonte"]
        posti[oro] += 1
        assert c["fonte"] not in {e["testo"] for e in evidenze(c, fonti, "senza")[0]}
    fatte = _leggi("etichette.json", cartella).get("etichette", {})
    print(f"{len(fonti)} coppie, {dict(Counter(c['documento_fonte'] for c in fonti))}")
    print(f"posizione dell'evidenza giusta {dict(sorted(posti.items()))}; etichette date: {len(fatte)}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    comandi = {"valida": valida, "etichetta": etichetta, "rivedi": rivedi, "congela": congela, "misura": misura, "rapporto": rapporto}
    for n in comandi:
        g.add_argument(f"--{n}", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    scelto = next(n for n in comandi if getattr(a, n))
    comandi[scelto]()
    if scelto in ("misura", "rapporto"):
        print(rapporto())


if __name__ == "__main__":
    main()
