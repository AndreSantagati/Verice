"""
Prova «riferimento mancante»: come recuperare i giudizi che il 4B dà senza indicare l'evidenza.
Protocollo e regola di decisione: docs/misure/riferimento_4b/README.md

    python scripts/prova_riferimento.py --valida       # dati, distrattori, rigioco delle risposte già salvate; niente GPU
    python scripts/prova_riferimento.py --sviluppo     # le 20 coppie inventate: qui si mettono a punto i testi
    python scripts/prova_riferimento.py --congela      # impronte di codice e dati, regola e modelli
    python scripts/prova_riferimento.py --misura       # le 190 coppie, con 1 e con 5 evidenze (riprende se interrotta)
    python scripts/prova_riferimento.py --rapporto     # tabelle ed esito della regola

Non modifica file di produzione né prove congelate. Ogni braccio passa per `VA.verifica_affermazione`: cambiano solo
lo schema, i testi o la seconda chiamata, mai i controlli in codice. Le 190 coppie qui sono dati di SVILUPPO: il
difetto è stato scoperto guardandole. Un esito positivo autorizza la conferma su clausole nuove, non una pubblicazione.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

RADICE = Path(__file__).resolve().parents[1]
for _p in (RADICE / "src", RADICE / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import prova_estrazione_campi as P  # noqa: E402 — solo lettura: dati, motore, chiamante, test dei segni
from verice import motori  # noqa: E402
from verice.vestiti.grc import verifica_affermazioni as VA  # noqa: E402

USCITA = RADICE / "docs" / "misure" / "riferimento_4b"
MODELLI = ("qwen3.5:4b",)
CONDIZIONI = ("uno", "cinque")                      # quante evidenze vede il modello
BRACCI = ("oggi", "ricollega", "collega_python", "schema_id_prima", "schema_esito_prima")
SEME = 20261223
SOGLIA_PASSAGGIO = 0.05                             # quota massima di giudizi legati al passaggio sbagliato
MARGINE_NON_TROVATE = 3                             # «non trovata» a torto in più rispetto a oggi, su 158 coppie
MARGINE_ALLARMI = 3                                 # «contraddetta» a torto in più di oggi: sulle 58 coerenti e, a parte, sulle 32 non riferibili
SCRIPT = ("scripts/prova_riferimento.py", "scripts/prova_estrazione_campi.py")
GIUDIZI = ("supportata", "contraddetta")

# Distrattori vietati: contengono la vera fonte della bozza, o qualcosa che la rende verificabile. Con questi fra le
# evidenze l'etichetta non varrebbe più. Elenco compilato leggendo le coppie, fissato prima della misura.
ESCLUSI = {
    "P012": {"gdpr-54-1d"}, "P018": {"gdpr-12-3"}, "P027": {"gdpr-73-2"}, "P042": {"nis2-07-3"}, "P044": {"nis2-16-7"},
    "P056": {"nis2-23-4d"}, "P057": {"gdpr-33-1"}, "P067": {"nis2-03-3"}, "P084": {"dora-56-2"}, "P094": {"dora-56-2"},
    "P098": {"dora-54-6"}, "P140": {"nist63b-bind"}, "P184": {"med-xar-vomito"},
    "S02": {"S17", "S10"}, "S17": {"S02", "S10"}, "S10": {"S02", "S17"}, "S03": {"S04"}, "S04": {"S03"},
    "S05": {"S08"}, "S08": {"S05"}, "S09": {"S16"}, "S16": {"S09"}, "S12": {"S15"}, "S15": {"S12"},
    "S18": {"S19"}, "S19": {"S18"},
}

# ---------- 1. Evidenze e distrattori ----------

_VUOTE = set("della delle dello degli dalla dalle nella nelle alla alle sono essere and shall with that this from for "
             "are must non per con una uno dei del".split())


def _radici(testo: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-zà-ù]{4,}|\d+", testo.lower()) if w not in _VUOTE}


def _clausola(c: dict) -> str:
    return c.get("clausola") or c["id"]


def distrattori(coppia: dict, coppie: list[dict], quanti: int = 4) -> list[dict]:
    """Le clausole più simili alla bozza, stessa lingua, escluse la sua e quelle vietate: come le darebbe una ricerca."""
    bozza = _radici(coppia["bozza"].split(": ", 1)[-1])
    vietate = ESCLUSI.get(coppia["id"], set()) | {_clausola(coppia)}
    uniche: dict[str, dict] = {}
    for c in coppie:
        if _clausola(c) not in vietate and c.get("lingua") == coppia.get("lingua") and c["fonte"] != coppia["fonte"]:
            uniche.setdefault(c["fonte"], c)
    ordine = sorted(uniche.values(), key=lambda c: (-len(bozza & _radici(c["fonte"])) / max(1, len(bozza)), _clausola(c)))
    if len(ordine) < quanti:
        raise SystemExit(f"{coppia['id']}: solo {len(ordine)} distrattori possibili")
    return ordine[:quanti]


def evidenze(coppia: dict, coppie: list[dict], condizione: str) -> tuple[list[dict], str, list[str]]:
    """(evidenze, ID di quella giusta, clausole in ordine). La posizione di quella giusta dipende solo dall'id."""
    scelte = [coppia]
    if condizione == "cinque":
        scelte = distrattori(coppia, coppie)
        posto = int(hashlib.sha256(f"{SEME}|{coppia['id']}".encode()).hexdigest(), 16) % 5
        scelte.insert(posto, coppia)
    ev = [P._unita_va(f"B{i}", c.get("documento_fonte") or "documento di riferimento", c["fonte"], ev_id=f"E{i}")
          for i, c in enumerate(scelte, 1)]
    return ev, f"E{scelte.index(coppia) + 1}", [_clausola(c) for c in scelte]


# ---------- 2. Bracci ----------

_ORDINE = {"schema_id_prima": ("motivazione", "id_evidenza", "valore_fonte", "valore_affermato", "esito"),
           "schema_esito_prima": ("motivazione", "esito", "id_evidenza", "valore_fonte", "valore_affermato")}


def schema_a_rami(ids: list[str], ordine: tuple[str, ...]) -> dict:
    """Due soli oggetti possibili: giudizio CON evidenza e passo non vuoto, oppure «non_trovata» senza evidenza."""
    testo = {"type": "string"}

    def ramo(esiti, ident, fonte):
        campi = {"motivazione": testo, "valore_affermato": testo, "esito": {"type": "string", "enum": esiti},
                 "id_evidenza": ident, "valore_fonte": fonte}
        return {"type": "object", "properties": {k: campi[k] for k in ordine}, "required": list(ordine),
                "additionalProperties": False}
    return {"anyOf": [ramo(list(GIUDIZI), {"type": "string", "enum": ids}, {"type": "string", "minLength": 2}),
                      ramo(["non_trovata"], {"type": "null"}, {"type": "string", "enum": [""]})]}


# Con «esito» prima dell'evidenza anche le istruzioni devono dirlo: testo e schema in disaccordo confondono il modello.
_TESTI_ESITO_PRIMA = (
    ("Compila PRIMA 'motivazione', poi 'id_evidenza' (scegliendo SOLO fra gli ID forniti, oppure null se "
     "non trovata), poi 'valore_fonte' (copiato alla lettera dall'evidenza indicata, vuoto se non trovata), "
     "poi 'valore_affermato', e SOLO ALLA FINE 'esito':\n",
     "Compila PRIMA 'motivazione', poi 'esito', poi 'id_evidenza' (scegliendo SOLO fra gli ID forniti, oppure null se "
     "non trovata), poi 'valore_fonte' (copiato alla lettera dall'evidenza indicata, vuoto se non trovata), "
     "e ALLA FINE 'valore_affermato'. Valori di 'esito':\n"),
    ("Compila PRIMA 'motivazione', 'id_evidenza' (solo fra gli ID [E..] sopra o null), "
     "'valore_fonte' (copiato dall'evidenza) e 'valore_affermato', poi scegli 'esito'.",
     "Compila PRIMA 'motivazione', poi scegli 'esito', poi 'id_evidenza' (solo fra gli ID [E..] sopra o null), "
     "'valore_fonte' (copiato dall'evidenza) e 'valore_affermato'."),
)


def _sostituisci(testo: str, coppia_testi: tuple[str, str]) -> str:
    if testo.count(coppia_testi[0]) != 1:
        raise SystemExit("i testi di verifica_affermazioni.py sono cambiati: aggiornare _TESTI_ESITO_PRIMA prima di misurare.")
    return testo.replace(*coppia_testi)


def collega_unica(dato: dict, ev: list[dict]) -> tuple[dict, str]:
    """0 chiamate in più: lega solo se il passo citato compare in UNA sola evidenza. Nessuna scorciatoia con 1 evidenza."""
    if dato.get("id_evidenza") is not None or dato.get("esito") not in GIUDIZI:
        return dato, "non serve"
    passo = str(dato.get("valore_fonte") or "").strip()
    if not passo:
        return dato, "passo vuoto"
    trovate = [e["ev_id"] for e in ev if VA.valore_presente_nell_evidenza(passo, e)]
    return ({**dato, "id_evidenza": trovate[0]}, "collegata") if len(trovate) == 1 else (dato, f"{len(trovate)} evidenze")


def guasto_risposta(voce: dict, chiave: str) -> str:
    """Perché una risposta registrata non è utilizzabile per intero; «» se è a posto."""
    if voce.get("errore"):
        return "tempo scaduto"
    if voce.get("motivo") == "length":
        return "tagliata"
    return "" if motori.estrai_json(voce.get("testo") or "", chiave) else "illeggibile"


def esegui_gruppo(coppia: dict, ev: list[dict], ch) -> dict:
    """Tutti i bracci sulla stessa coppia. «oggi», «ricollega» e «collega_python» condividono la stessa prima risposta:
    fra loro cambia solo quello che si fa dopo."""
    memoria: dict[str, tuple[dict, list[int]]] = {}
    guasti: list[P.ServerCaduto] = []
    ids = [e["ev_id"] for e in ev]

    def chiedi(sistema, utente, schema):
        chiave = json.dumps([sistema, utente, schema], ensure_ascii=False)      # l'ordine delle proprietà conta
        if chiave not in memoria:
            prima = len(ch.registro)
            try:
                testo, fine = ch(None, None, motori.ordina_prefisso_canonico(sistema, "", utente), schema_json=schema)
            except P.ServerCaduto as e:
                if not str(e).startswith("UnicodeEncodeError"):     # un carattere non valido scritto dal modello non è un guasto
                    guasti.append(e)
                raise
            memoria[chiave] = ({"testo": testo, **(fine or {})}, list(range(prima, len(ch.registro))))
        return memoria[chiave]

    esiti = {}
    for braccio in BRACCI:
        usate: list[int] = []
        nota = {"grezzo": None, "collegamento": "", "guaste": []}

        def chiama(sistema, utente, schema=None, braccio=braccio, usate=usate, nota=nota):
            if "esito" not in schema["properties"]:                             # la seconda chiamata di «ricollega»
                if braccio != "ricollega":
                    return {"testo": ""}
                try:
                    risposta, quali = chiedi(sistema, utente, schema)
                except P.ServerCaduto:                                          # produzione lo assorbe: qui resta scritto
                    nota["guaste"].append("non inviabile")
                    raise
                usate.extend(quali)
                nota["guaste"] += filter(None, [guasto_risposta(ch.registro[quali[-1]], "id_evidenza")])
                return risposta
            if braccio in _ORDINE:
                schema = schema_a_rami(ids, _ORDINE[braccio])
                if braccio == "schema_esito_prima":
                    sistema, utente = (_sostituisci(t, c) for t, c in zip((sistema, utente), _TESTI_ESITO_PRIMA))
            risposta, quali = chiedi(sistema, utente, schema)
            usate.extend(quali)
            nota["guaste"] += filter(None, [guasto_risposta(ch.registro[quali[-1]], "esito")])
            dato = motori.estrai_json(risposta["testo"], "esito")
            if dato:
                nota["grezzo"] = {k: dato.get(k) for k in ("esito", "id_evidenza", "valore_fonte")}
                if braccio == "collega_python":
                    dato, nota["collegamento"] = collega_unica(dato, ev)
                    return {**risposta, "testo": json.dumps(dato, ensure_ascii=False)}
            return risposta

        r = VA.verifica_affermazione(P._unita_va("AF1", "bozza", coppia["bozza"]), ev, chiama)
        if guasti:          # la seconda chiamata di produzione assorbe ogni eccezione: qui un server caduto ferma la misura
            raise guasti[0]
        esiti[braccio] = {"esito": r["esito"], "id": "E" + r["id_fonte"][1:] if r.get("id_fonte") else None,
                          "motivo": r.get("motivo_degrado") or "", "metodo": r.get("metodo"), **nota, "chiamate": usate,
                          "tempo_s": round(sum(ch.registro[i].get("durata_s") or 0 for i in usate), 3)}
    return esiti


def viola_schema(r: dict) -> bool:
    """Vero se la risposta non rispetta i rami: il motore non sta applicando lo schema."""
    g = r["grezzo"]
    return bool(g) and (g["esito"] in GIUDIZI) != (g["id_evidenza"] is not None and bool(g["valore_fonte"]))


# ---------- 3. Esecuzione ----------

def _ora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_codice() -> list[str]:
    """I due script e ogni .py di src/verice: il controllo del passo usa anche moduli importati da altri moduli."""
    return [*SCRIPT, *sorted(p.relative_to(RADICE).as_posix() for p in (RADICE / "src" / "verice").rglob("*.py"))]


def impronte() -> dict:
    return {"codice": {n: hashlib.sha256((RADICE / n).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for n in file_codice()},
            "dati": P.controlla_dati()}


def leggi(p: Path) -> tuple[dict | None, list[dict], int]:
    """(testata, righe, byte validi). Una misura interrotta può lasciare a metà solo l'ultima riga: quella si scarta, e
    `byte validi` dice dove finisce la parte buona. Una riga rotta più in alto vuol dire file danneggiato: ci si ferma.
    Si divide solo su «\\n»: `splitlines` spezzerebbe anche su caratteri che il modello può scrivere."""
    if not p.is_file():
        return None, [], 0
    pezzi = p.read_bytes().split(b"\n")
    piene = [i for i, x in enumerate(pezzi) if x.strip()]
    righe, validi, posizione = [], 0, 0
    for i, x in enumerate(pezzi):
        fine = posizione + len(x) + 1
        if x.strip():
            try:
                riga = json.loads(x.decode("utf-8"))
                if not isinstance(riga, dict):
                    raise ValueError("non è un oggetto")
            except ValueError as e:
                if i != piene[-1]:
                    raise SystemExit(f"{p.name}: riga {i + 1} rovinata, e non è l'ultima. Il file va controllato a mano.") from e
                break
            righe.append(riga)
            validi = fine
        posizione = fine
    return (righe[0], righe[1:], validi) if righe else (None, [], 0)


def _riprendi_da(p: Path, validi: int) -> None:
    """Toglie l'ultima riga rotta. Se all'ultima riga buona manca solo l'a capo, lo aggiunge."""
    lunga = p.stat().st_size
    with p.open("r+b") as f:
        if lunga > validi:
            print(f"{p.name}: tolta l'ultima riga, scritta a metà ({lunga - validi} byte).", flush=True)
            f.truncate(validi)
        elif lunga < validi:
            f.seek(0, 2)
            f.write(b"\n")


def gruppi_mancanti(righe: list[dict], coppie: list[dict], modelli: list[str]) -> int:
    fatti = {(r["modello"], r["condizione"], r["coppia"]) for r in righe}
    return sum((m, cond, c["id"]) not in fatti for m in modelli for cond in CONDIZIONI for c in coppie)


def congela(modelli: list[str], uscita: Path = USCITA) -> Path:
    """Fissa codice, dati, regola e modelli. Serve una prova di sviluppo completa, fatta con questo stesso codice."""
    p = uscita / "congelato.json"
    if p.exists():
        raise SystemExit("già congelato: una nuova versione va in una cartella nuova.")
    testata, righe, _ = leggi(uscita / "esecuzioni_sviluppo.jsonl")
    imp = impronte()
    if not testata or testata["impronte"] != imp:
        raise SystemExit("rilancia --sviluppo con il codice di adesso, poi congela.")
    if list(testata["pesi"]) != list(modelli):
        raise SystemExit(f"lo sviluppo ha usato {', '.join(testata['pesi'])}, non {', '.join(modelli)}: si congelano solo i modelli provati.")
    mancanti = gruppi_mancanti(righe, P.carica_coppie("sviluppo"), modelli)
    if mancanti:
        raise SystemExit(f"sviluppo incompleto: mancano {mancanti} gruppi. Rilancia --sviluppo, poi congela.")
    p.write_text(json.dumps(
        {"congelato_il": _ora(), "modelli": list(modelli), "impronte": imp, "opzioni": P.OPZIONI, "bracci": BRACCI,
         "soglia_passaggio": SOGLIA_PASSAGGIO, "margine_non_trovate": MARGINE_NON_TROVATE, "margine_allarmi": MARGINE_ALLARMI},
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return p


def controlla_produzione() -> None:
    if not hasattr(VA, "_ricollega_evidenza"):
        raise SystemExit("manca VA._ricollega_evidenza: serve la copia di lavoro con la correzione non ancora salvata in git.")


def esegui(serie: str, modelli: list[str], uscita: Path = USCITA, *, motore=None, fn=None) -> Path:
    controlla_produzione()
    imp = impronte()
    if serie == "misura":
        p = uscita / "congelato.json"
        if not p.is_file():
            raise SystemExit("prima --sviluppo, poi --congela.")
        congelato = json.loads(p.read_text(encoding="utf-8"))
        if congelato["impronte"] != imp:
            raise SystemExit("codice o dati cambiati dopo il congelamento: la misura non parte.")
        if list(modelli) != congelato["modelli"]:
            raise SystemExit(f"la misura usa solo i modelli congelati: {', '.join(congelato['modelli'])}.")
    motore = motore or P._motore_ollama(modelli)
    coppie = P.carica_coppie(serie)
    testata = {"serie": serie, "impronte": imp, "opzioni": P.OPZIONI, "seme": SEME, "ollama": motore.versione,
               "pesi": {m: motore.digests.get(m, "") for m in modelli}}
    uscita.mkdir(parents=True, exist_ok=True)
    p = uscita / f"esecuzioni_{serie}.jsonl"
    prima, fatte, validi = leggi(p) if serie == "misura" else (None, [], 0)
    if prima and {k: prima.get(k) for k in testata} != testata:
        raise SystemExit("la misura cominciata aveva altri dati, codice, pesi o versione di Ollama: non si riprende.")
    if prima is None:
        p.write_text(json.dumps(testata | {"iniziata": _ora()}) + "\n", encoding="utf-8", newline="\n")
    else:
        _riprendi_da(p, validi)
    chiavi = {(r["modello"], r["condizione"], r["coppia"]) for r in fatte}
    violazioni = 0
    with p.open("a", encoding="utf-8", newline="\n") as f:        # solo ASCII: nessun carattere del modello può spezzare una riga
        for modello in modelli:
            try:
                P.Chiamante(motore, modello, fn)(None, None, [{"role": "user", "content": "Rispondi: ok"}], max_token=8)
                for i, c in enumerate(coppie, 1):
                    for cond in CONDIZIONI:
                        if (modello, cond, c["id"]) in chiavi:
                            continue
                        ev, oro, clausole = evidenze(c, coppie, cond)
                        ch = P.Chiamante(motore, modello, fn)
                        bracci = esegui_gruppo(c, ev, ch)
                        violazioni += sum(viola_schema(bracci[b]) for b in _ORDINE)
                        if violazioni:
                            raise SystemExit(f"{c['id']}: la risposta non rispetta lo schema a rami. Il motore non lo applica: "
                                             "la prova non ha senso con questa versione.")
                        f.write(json.dumps({"modello": modello, "condizione": cond, "coppia": c["id"], "oro": oro,
                                            "evidenze": clausole, "bracci": bracci, "chiamate": ch.registro}) + "\n")
                        f.flush()
                    if i % 10 == 0:
                        print(f"{modello}: {i}/{len(coppie)} coppie", flush=True)
            except P.ServerCaduto as e:
                raise SystemExit(f"Ollama non risponde più ({e}). Rilancia lo stesso comando per riprendere.") from e
            finally:
                if fn is None:
                    motori.scarica_modello(motore, modello, timeout=10.0)
    return p


# ---------- 4. Metriche e regola ----------

def giusta(r: dict, etichetta: str, oro: str) -> bool:
    """Metrica principale: il giudizio giusto, legato all'evidenza giusta. «non_trovata» su un errore NON è un successo:
    chi legge vedrebbe «non trovato» al posto di un errore."""
    if etichetta == "coerente":
        return r["esito"] == "supportata" and r["id"] == oro
    if r["esito"] == "contraddetta" and r["id"] == oro:
        return True
    return etichetta == "non_riferibile" and r["esito"] == "non_trovata"


def giusta_vecchia(r: dict, etichetta: str) -> bool:
    """La metrica a due classi della prova precedente, solo per confronto con i numeri già noti."""
    e = P._DA_VA.get(r["esito"])
    return e is not None and (e == "coerente") == (etichetta == "coerente")


def conta(righe: list[dict], coppie: dict[str, dict], braccio: str) -> dict:
    voci = [(r["bracci"][braccio], coppie[r["coppia"]]["etichetta"], r["oro"]) for r in righe]
    legati = [(r, oro) for r, e, oro in voci if r["esito"] in GIUDIZI and e != "non_riferibile"]
    fuori = sum(r["id"] != oro for r, oro in legati)
    return {"coppie": len(voci), "giuste": sum(giusta(*v) for v in voci),
            "giuste_vecchia_metrica": sum(giusta_vecchia(r, e) for r, e, _ in voci),
            "approvate_a_torto": sum(r["esito"] == "supportata" and e != "coerente" for r, e, _ in voci),
            "coerenti_approvate": sum(r["esito"] == "supportata" and e == "coerente" for r, e, _ in voci),
            "non_trovate_a_torto": sum(r["esito"] == "non_trovata" and e != "non_riferibile" for r, e, _ in voci),
            "da_verificare": sum(r["esito"] not in P._DA_VA for r, _, _ in voci),
            "passaggio_sbagliato": fuori, "quota_passaggio_sbagliato": round(fuori / len(legati), 4) if legati else 0.0,
            "allarmi_su_coerente": sum(r["esito"] == "contraddetta" and e == "coerente" for r, e, _ in voci),
            "allarmi_su_distrattore": sum(r["esito"] == "contraddetta" and e == "non_riferibile" and r["id"] != oro
                                          for r, e, oro in voci),
            "risposte_guaste": sum(bool(r.get("guaste")) for r, _, _ in voci),
            "chiamate_medie": round(sum(len(r["chiamate"]) for r, _, _ in voci) / max(1, len(voci)), 2),
            "secondi_medi": round(sum(r["tempo_s"] for r, _, _ in voci) / max(1, len(voci)), 2)}


def confronto(righe: list[dict], coppie: dict[str, dict], a: str, b: str) -> dict:
    """Test dei segni per clausola: le coppie della stessa clausola non sono indipendenti."""
    saldo: dict[str, int] = defaultdict(int)
    for r in righe:
        c = coppie[r["coppia"]]
        saldo[_clausola(c)] += giusta(r["bracci"][a], c["etichetta"], r["oro"]) - giusta(r["bracci"][b], c["etichetta"], r["oro"])
    v, s = sum(x > 0 for x in saldo.values()), sum(x < 0 for x in saldo.values())
    return {"vinte": v, "perse": s, "p": P.test_segni(v, s)}


def holm(p: dict[str, float]) -> dict[str, float]:
    corretti, massimo = {}, 0.0
    for i, (k, v) in enumerate(sorted(p.items(), key=lambda x: x[1])):
        massimo = max(massimo, min(1.0, v * (len(p) - i)))
        corretti[k] = massimo
    return corretti


def applica_regola(righe: list[dict], coppie: dict[str, dict]) -> dict:
    per = {c: [r for r in righe if r["condizione"] == c] for c in CONDIZIONI}
    k = {c: {b: conta(per[c], coppie, b) for b in BRACCI} for c in CONDIZIONI}
    candidati = [b for b in BRACCI if b != "oggi"]
    cinque = {b: confronto(per["cinque"], coppie, b, "oggi") for b in candidati}
    uno = {b: confronto(per["uno"], coppie, b, "oggi") for b in candidati}
    ph = holm({b: x["p"] for b, x in cinque.items()})
    condizioni = {b: {
        "1_meglio_di_oggi_con_5_evidenze": cinque[b]["vinte"] > cinque[b]["perse"] and ph[b] < 0.05,
        "2_non_peggio_con_1_evidenza": uno[b]["vinte"] >= uno[b]["perse"],
        "3_nessuna_approvazione_a_torto_in_piu": all(k[c][b]["approvate_a_torto"] <= k[c]["oggi"]["approvate_a_torto"]
                                                    for c in CONDIZIONI),
        "4_passaggio_sbagliato_max_5_per_cento": k["cinque"][b]["quota_passaggio_sbagliato"] <= SOGLIA_PASSAGGIO,
        # Senza questa, un modello che scrive a caso «passa»: ogni «non_trovata» forzata è giusta sulle 32 non riferibili.
        "5_non_trovate_a_torto": all(k[c][b]["non_trovate_a_torto"] <= k[c]["oggi"]["non_trovate_a_torto"] + MARGINE_NON_TROVATE
                                     for c in CONDIZIONI),
        # Senza queste due, un «da verificare» che diventa un falso allarme non costa niente: era già contato sbagliato.
        "6_falsi_allarmi_su_coerenti": all(k[c][b]["allarmi_su_coerente"] <= k[c]["oggi"]["allarmi_su_coerente"] + MARGINE_ALLARMI
                                           for c in CONDIZIONI),
        "7_non_riferibili_contraddette_su_distrattore": all(
            k[c][b]["allarmi_su_distrattore"] <= k[c]["oggi"]["allarmi_su_distrattore"] + MARGINE_ALLARMI for c in CONDIZIONI),
    } for b in candidati}
    passano = [b for b in candidati if all(condizioni[b].values())]
    scelto = None
    if passano:
        migliore = max(passano, key=lambda b: k["cinque"][b]["giuste"])
        pari = [b for b in passano if b == migliore or confronto(per["cinque"], coppie, migliore, b)["p"] >= 0.05]
        scelto = min(pari, key=lambda b: (k["cinque"][b]["chiamate_medie"], k["cinque"][b]["approvate_a_torto"],
                                          -k["cinque"][b]["giuste"]))
    return {"conteggi": k, "contro_oggi_cinque": {b: {**x, "p_holm": round(ph[b], 5), "p": round(x["p"], 5)} for b, x in cinque.items()},
            "contro_oggi_uno": {b: {**x, "p": round(x["p"], 5)} for b, x in uno.items()},
            "condizioni": condizioni, "passano": passano, "scelto": scelto}


_COLONNE = (("giuste", "giuste"), ("giuste_vecchia_metrica", "metrica vecchia"), ("approvate_a_torto", "approvate a torto"),
            ("coerenti_approvate", "coerenti approvate"), ("non_trovate_a_torto", "«non trovata» a torto"),
            ("da_verificare", "da verificare"), ("passaggio_sbagliato", "passaggio sbagliato"),
            ("allarmi_su_coerente", "coerenti contraddette"), ("allarmi_su_distrattore", "non riferibili contraddette su distrattore"),
            ("risposte_guaste", "risposte guaste"), ("chiamate_medie", "chiamate"), ("secondi_medi", "secondi"))


def tabella(k: dict, titolo: str) -> str:
    righe = [f"### {titolo} ({k['oggi']['coppie']} coppie)", "", "| braccio | " + " | ".join(t for _, t in _COLONNE) + " |",
             "|---|" + "---:|" * len(_COLONNE)]
    return "\n".join(righe + [f"| {b} | " + " | ".join(str(k[b][c]) for c, _ in _COLONNE) + " |" for b in BRACCI])


def perche_non_vale(testata: dict, righe: list[dict], coppie: list[dict], uscita: Path) -> list[str]:
    """I motivi per cui la regola non può dare un esito: misura incompleta, oppure codice, dati o modelli non congelati."""
    p = uscita / "congelato.json"
    if not p.is_file():
        return ["manca congelato.json"]
    congelato, motivi = json.loads(p.read_text(encoding="utf-8")), []
    if testata["impronte"] != congelato["impronte"]:
        motivi.append("la misura è stata fatta con codice o dati diversi da quelli congelati")
    try:
        adesso, prima = impronte(), congelato["impronte"]
        cambiati = sorted(n for g in prima for n in {**prima[g], **adesso[g]} if prima[g].get(n) != adesso[g].get(n))
        if cambiati:
            motivi.append(f"cambiati dopo il congelamento: {', '.join(cambiati)}")
    except SystemExit as e:                             # i dati congelati della prova precedente non tornano più
        motivi.append(str(e))
    if list(testata["pesi"]) != congelato["modelli"]:
        motivi.append(f"modelli misurati {', '.join(testata['pesi'])}, congelati {', '.join(congelato['modelli'])}")
    mancanti = gruppi_mancanti(righe, coppie, congelato["modelli"])
    if mancanti:
        motivi.append(f"misura incompleta: mancano {mancanti} gruppi")
    return motivi


def rapporto(serie: str, uscita: Path = USCITA) -> str:
    testata, righe, _ = leggi(uscita / f"esecuzioni_{serie}.jsonl")
    if not righe:
        raise SystemExit(f"nessuna esecuzione per «{serie}».")
    coppie = {c["id"]: c for c in P.carica_coppie(serie)}
    pezzi = [f"# Riferimento mancante: {serie}", "", f"Ollama {testata['ollama']}, iniziata {testata['iniziata']}."]
    non_vale = perche_non_vale(testata, righe, list(coppie.values()), uscita) if serie == "misura" else []
    dati = {}
    for modello in dict.fromkeys(r["modello"] for r in righe):
        sue = [r for r in righe if r["modello"] == modello]
        attese = len(coppie) * len(CONDIZIONI)
        d = dati[modello] = applica_regola(sue, coppie)
        pezzi += ["", f"## {modello}", ""]
        if len(sue) != attese:
            pezzi += [f"**INCOMPLETA: {len(sue)} gruppi su {attese}.**", ""]
        pezzi += [tabella(d["conteggi"]["uno"], "1 evidenza"), "", tabella(d["conteggi"]["cinque"], "5 evidenze"), ""]
        legami = Counter(r["bracci"]["collega_python"]["collegamento"] for r in sue)
        pezzi += ["Esito di `collega_python`: " + ", ".join(f"{n or 'senza JSON'} {q}" for n, q in legami.most_common()) + ".", ""]
        guaste = {b: Counter(g for r in sue for g in r["bracci"][b]["guaste"]) for b in BRACCI}
        if any(guaste.values()):
            pezzi += ["Risposte guaste: " + "; ".join(f"`{b}` " + ", ".join(f"{n} {q}" for n, q in g.most_common())
                                                      for b, g in guaste.items() if g) + ".", ""]
        if serie == "misura":
            numeri = [n.split("_")[0] for n in next(iter(d["condizioni"].values()))]
            pezzi += ["### Regola", "", "| braccio | vinte/perse con 5 | p (Holm) | " + " | ".join(numeri) + " |",
                      "|---|---:|---:|" + "---|" * len(numeri)]
            for b, cond in d["condizioni"].items():
                x = d["contro_oggi_cinque"][b]
                pezzi.append(f"| {b} | {x['vinte']}/{x['perse']} | {x['p_holm']} | " + " | ".join("sì" if v else "NO" for v in cond.values()) + " |")
            if non_vale:
                d["scelto"], d["non_vale_perche"] = None, non_vale
                pezzi += ["", "**Nessun esito: la regola non si applica.**", "", *(f"- {m}" for m in non_vale)]
            else:
                pezzi += ["", f"**Scelto: {d['scelto'] or 'nessuno: resta il comportamento di oggi'}**",
                          "", "Dati di sviluppo: prima di pubblicare serve la conferma su clausole nuove."]
        else:
            pezzi.append("Coppie di sviluppo: nessuna conclusione, servono solo a mettere a punto i testi.")
    testo = "\n".join(pezzi) + "\n"
    (uscita / f"rapporto_{serie}.md").write_text(testo, encoding="utf-8", newline="\n")
    (uscita / f"rapporto_{serie}.json").write_text(json.dumps(dati, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return testo


# ---------- 5. Controllo senza GPU ----------

def rigioca(modello: str = "qwen3.5:4b") -> list[dict]:
    """Le prime risposte vere della prova precedente, con 1 evidenza, ripassate nei bracci. Vuoto se il file manca."""
    _, righe = P.leggi_esecuzioni(P.CARTELLA / "esecuzioni_misura.jsonl")
    salvate = {r["coppia"]: r["chiamate"][0]["testo"] for r in righe if r["modello"] == modello and r["braccio"] == "oggi"}
    coppie, voci = P.carica_coppie("misura"), []
    for c in coppie if salvate else []:                 # senza le chiamate che non esistono
        ch = P.Chiamante(None, modello, lambda *a, _t=salvate[c["id"]], **k: (_t, {"motivo": "stop"}))
        ev, oro, _ = evidenze(c, coppie, "uno")
        voci.append({"coppia": c["id"], "oro": oro, "bracci": esegui_gruppo(c, ev, ch)})
    return voci


def valida(modello: str = "qwen3.5:4b") -> None:
    controlla_produzione()
    P.controlla_dati()
    for serie in ("sviluppo", "misura"):
        coppie = P.carica_coppie(serie)
        posti = Counter()
        for c in coppie:
            ev, oro, clausole = evidenze(c, coppie, "cinque")
            assert len(ev) == 5 and len({e["testo"] for e in ev}) == 5 and not set(clausole) & ESCLUSI.get(c["id"], set())
            posti[oro] += 1
        print(f"{serie}: {len(coppie)} coppie, posizione dell'evidenza giusta {dict(sorted(posti.items()))}")
    assert set(ESCLUSI) <= {c["id"] for s in ("sviluppo", "misura") for c in P.carica_coppie(s)}
    c = P.carica_coppie("sviluppo")[0]
    utente = VA._formatta_prompt_micro_verifica(P._unita_va("AF1", "bozza", c["bozza"]), evidenze(c, [c], "uno")[0])
    for t, s in zip((VA.SISTEMA_VERIFICA, utente), _TESTI_ESITO_PRIMA):
        _sostituisci(t, s)
    voci = rigioca(modello)
    if not voci:
        print("risposte già salvate assenti: salto il rigioco.")
        return
    diz = {c["id"]: c for c in P.carica_coppie("misura")}
    for b in ("oggi", "collega_python"):
        k = conta(voci, diz, b)
        print(f"rigioco {modello}, 1 evidenza, {b}: giuste {k['giuste']}, metrica vecchia {k['giuste_vecchia_metrica']}, "
              f"approvate a torto {k['approvate_a_torto']}, da verificare {k['da_verificare']}")
    print("collega_python:", dict(Counter(v["bracci"]["collega_python"]["collegamento"] for v in voci)))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    for n in ("valida", "sviluppo", "congela", "misura", "rapporto"):
        g.add_argument(f"--{n}", action="store_true")
    ap.add_argument("--modelli", nargs="+", default=list(MODELLI))
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if a.valida:
        valida()
    elif a.congela:
        print("congelato:", congela(a.modelli))
    elif a.rapporto:
        print(rapporto("misura"))
    else:
        serie = "misura" if a.misura else "sviluppo"
        esegui(serie, a.modelli)
        print(rapporto(serie))


if __name__ == "__main__":
    main()
