#!/usr/bin/env python3
"""Casi A/B difficili per «Revisiona bozza» (Fase 7b): generatore deterministico con la verità di ogni frase.

Ogni caso ha una policy .docx (catalogo dei controlli in vigore, Rev. 1 superata in appendice, deroghe), un
inventario .xlsx (asset con criticità, stato dei controlli per asset) e una bozza con circa 12 frasi
verificabili. La verità nasce con il caso: per ogni frase si sa se è un errore, se è corretta o se il dato
manca dai documenti. Stesso seme, stessi byte.

Il correttore `valuta_affermazioni` legge l'uscita di un braccio (nudo o Verice) unità per unità e, per ogni
frase della bozza, guarda il verdetto delle unità che la nominano. È lo stesso per i due bracci.
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_QUI = Path(__file__).resolve().parent
if str(_QUI) not in sys.path:
    sys.path.insert(0, str(_QUI))

import benchmark_ab_documenti as ABD  # noqa: E402

VERSIONE_GENERATORE = 1
# prova2 (Fase 7c): semi nuovi per misurare un cambio a Verice fatto dopo la prova, come vuole il protocollo.
# prova2_lunghi: 18 casi lunghi in più, solo per il confronto Verice dopo/prima della 7c (potenza del test).
SEMI = {"sviluppo": tuple(range(1, 7)), "prova": tuple(range(101, 113)), "prova2": tuple(range(201, 213)),
        "prova2_lunghi": tuple(range(213, 231)), "prova3": tuple(range(301, 325)),
        "prova3_extra": tuple(range(325, 349))}
# Serie di una sola fascia; le altre sono metà medie e metà lunghe, nell'ordine dei semi.
FASCIA_UNICA = {"prova2_lunghi": "lunga"}
# Righe della tabella in vigore e paragrafi di contorno per fascia. La lunga resta sotto la finestra da 32K
# del nudo (stimato: circa 75 mila caratteri in tutto, 2,8 caratteri per token).
FASCE = {"media": {"righe": 30, "paragrafi": 28}, "lunga": {"righe": 120, "paragrafi": 80}}
# Oltre questi caratteri della tabella il blocco T# non entra nel budget di un passo di Verice
# (BUDGET_BLOCCHI = 12_000 in vestiti/grc/regia_fasi.py): nella fascia lunga gli errori di soglia stanno lì.
SOGLIA_CARATTERI_TABELLA = 12_500
CODA_LUNGA = 18  # righe finali della tabella lunga dove vanno le frasi «in fondo»

ERRORI = ("E1", "E2", "E3", "E4", "E5", "E6")
DESCRIZIONE_TIPI = {
    "E1": "soglia della tabella cambiata",
    "E2": "stesso numero, unità diversa",
    "E3": "stato dell'inventario invertito",
    "E4": "deroga dell'appendice ignorata",
    "E5": "applicabilità a due passi (criticità nell'altro foglio)",
    "E6": "valore della Rev. 1 superata",
    "C1": "valore giusto, alla lettera",
    "C2": "valore giusto, detto in altro modo",
    "C3": "valore giusto diverso dalla Rev. 1 superata",
    "C4": "deroga usata correttamente",
    "A1": "dato assente dai documenti",
}

# (nome nel controllo, radice per riconoscerlo nell'uscita, unità della soglia, valori possibili)
ATTIVITA = (
    ("Revisione dei privilegi", r"revision\w*\s+(?:dei\s+)?privileg", "giorni", (30, 60, 90, 180)),
    ("Revoca delle utenze cessate", r"revoc\w*", "ore", (4, 8, 24, 48)),
    ("Blocco delle sessioni inattive", r"blocc\w*\s+(?:delle\s+)?sessioni|sessioni\s+inattiv", "minuti",
     (10, 15, 30, 60)),
    ("Applicazione delle patch critiche", r"patch", "giorni", (7, 14, 21, 30)),
    ("Conservazione dei log", r"conservazion\w*\s+(?:dei\s+)?log|retention", "giorni", (90, 180, 365, 400)),
    ("Backup cifrato", r"backup", "ore", (6, 12, 24, 48)),
    ("Test di ripristino", r"test\s+di\s+ripristino", "giorni", (30, 60, 90, 180)),
    ("Rotazione dei certificati", r"certificat", "giorni", (60, 90, 180, 365)),
    ("Scansione delle vulnerabilità", r"scansion\w*|vulnerabilit", "giorni", (7, 14, 30, 60)),
    ("Rotazione delle chiavi", r"rotazion\w*\s+(?:delle\s+)?chiavi|chiavi", "giorni", (90, 180, 365, 730)),
    ("Tempo massimo di ripristino", r"tempo\s+massimo\s+di\s+ripristino|\brto\b", "ore", (2, 4, 8, 24)),
    ("Correlazione degli allarmi", r"correlazion\w*|allarm", "minuti", (5, 15, 30, 60)),
)
# (complemento nel nome del controllo, forma per il testo di contorno, radice)
AMBITI = (
    ("degli account amministrativi", "gli account amministrativi", r"account\s+amministrativ"),
    ("dei server applicativi", "i server applicativi", r"server\s+applicativ"),
    ("dei database di produzione", "i database di produzione", r"database\s+di\s+produzione"),
    ("delle postazioni di lavoro", "le postazioni di lavoro", r"postazion\w*\s+di\s+lavoro"),
    ("dei dispositivi mobili", "i dispositivi mobili", r"dispositiv\w*\s+mobil"),
    ("della rete di gestione", "la rete di gestione", r"rete\s+di\s+gestione"),
    ("dell'ambiente cloud", "l'ambiente cloud", r"ambiente\s+cloud"),
    ("dei servizi esposti su Internet", "i servizi esposti su Internet", r"servizi\s+espost"),
    ("dei sistemi di pagamento", "i sistemi di pagamento", r"sistem\w*\s+di\s+pagamento"),
    ("degli archivi documentali", "gli archivi documentali", r"archivi\s+documental"),
    ("degli apparati di rete", "gli apparati di rete", r"apparat\w*\s+di\s+rete"),
    ("degli ambienti di collaudo", "gli ambienti di collaudo", r"ambient\w*\s+di\s+collaudo"),
)
# Controlli che non compaiono mai nei documenti, per le frasi A1.
ASSENTI = (
    ("La verifica dei badge dei visitatori", r"badge", r"visitator", "giorni", 30),
    ("L'ispezione dei tornelli del magazzino", r"tornell", r"magazzin", "giorni", 14),
    ("Il controllo delle telecamere del parcheggio", r"telecamer", r"parchegg", "ore", 12),
    ("La prova dei gruppi elettrogeni della sede", r"elettrogen", r"\bsede\b", "giorni", 90),
)
ASSET = (
    "Gestionale Paghe", "Portale Clienti", "CRM Vendite", "Piattaforma Ordini", "Sistema Fatturazione",
    "Intranet Aziendale", "Datawarehouse Direzionale", "Posta Elettronica", "Accesso Remoto Dipendenti",
    "Logistica Spedizioni", "Portale Fornitori", "Gestione Turni", "Protocollo Informatico",
    "Contabilità Generale", "Tesoreria", "Help Desk", "Firma Digitale", "Business Intelligence",
    "Ticketing Interno", "Gestione Presenze", "Anagrafe Clienti", "Simulatore Preventivi", "Marketplace B2B",
    "Centralino VoIP", "Sito Istituzionale", "Area Riservata Soci", "Gestione Flotte", "Calcolo Provvigioni",
    "Bilancio Consolidato", "Gestione Contratti",
)
RESPONSABILI = ("Team Rete", "Team IAM", "SOC interno", "Team Operazioni", "Team Dati", "Team PKI",
                "Team Applicazioni", "Governance")
FREQUENZE = ("Mensile", "Trimestrale", "Semestrale", "Annuale", "Continua")
APPLICABILITA_TUTTI = "Tutti gli asset"
APPLICABILITA_ALTA = "Solo asset a criticità Alta"
UNITA_RE = {"giorni": r"giorn[oi]|gg\b", "ore": r"or[ea]\b|h\b", "minuti": r"minut[oi]|min\b"}
CAMBIO_UNITA = {"giorni": "ore", "ore": "giorni", "minuti": "ore"}
# Forme equivalenti esatte, per le frasi C2 e per riconoscere il valore giusto nell'uscita.
EQUIVALENTI = {
    (7, "giorni"): "una settimana", (14, "giorni"): "due settimane", (21, "giorni"): "tre settimane",
    (30, "minuti"): "mezz'ora", (60, "minuti"): "un'ora", (24, "ore"): "un giorno", (48, "ore"): "due giorni",
    (2, "ore"): "120 minuti", (4, "ore"): "240 minuti", (6, "ore"): "360 minuti", (8, "ore"): "480 minuti",
    (12, "ore"): "720 minuti",
}
TITOLI_SEZIONI = ("Soglie operative dei controlli", "Stato di attuazione", "Perimetro ed eccezioni",
                  "Altri controlli rilevati")
CONSEGNA = ("Verifica che valori, stati ed eccezioni dichiarati in questa sezione coincidano con i documenti "
            "del prodotto.")


@dataclass
class Affermazione:
    id: str
    tipo: str
    attesa: str  # "errore" | "corretta" | "assente"
    frase: str
    sezione: str
    controllo: str
    id_controllo: str
    id_citato: bool
    re_attivita: str
    re_ambito: str
    re_valore_giusto: str = ""  # E1, E6: il valore in vigore deve stare nell'unità che segnala
    richiede_deroga: bool = False  # E4: l'unità deve parlare della deroga
    riga_tabella: int = 0  # posizione (1-based) del controllo nella tabella in vigore, 0 se non c'è
    caratteri_prima: int = 0  # caratteri della tabella prima della riga del controllo


@dataclass
class CasoDuro:
    caso: ABD.CasoDocAB
    seme: int
    fascia: str
    verita: list[Affermazione] = field(default_factory=list)


# ---------- Valori ----------

def testo_valore(n: int, unita: str) -> str:
    return f"{n} {unita}"


def re_valore(n: int, unita: str) -> str:
    alternative = [rf"(?<![\d.,]){n}\s*(?:{UNITA_RE[unita]})"]
    if (n, unita) in EQUIVALENTI:
        alternative.append(re.escape(EQUIVALENTI[(n, unita)]))
    return "(?i)" + "|".join(alternative)


# ---------- Generatore ----------

def _filler(rng: random.Random, controlli: list[dict], n: int) -> list[str]:
    soggetti = ("Il responsabile della sicurezza", "Il gruppo operativo", "Ogni referente di area",
                "Il comitato di governo", "Il fornitore incaricato", "La funzione di controllo interno",
                "Il responsabile del servizio", "Il gruppo di architettura")
    azioni = ("coordina le attività di verifica", "documenta gli esiti nel registro interno",
              "aggiorna le procedure di propria competenza", "segnala senza ritardo le anomalie riscontrate",
              "condivide i risultati con la direzione", "pianifica gli interventi correttivi",
              "conserva le evidenze delle decisioni prese", "verifica la coerenza delle configurazioni")
    chiusure = ("nel rispetto delle procedure approvate", "secondo il piano annuale di audit",
                "con evidenza scritta delle decisioni", "in coordinamento con le funzioni di controllo",
                "tenendo conto delle segnalazioni degli utenti", "secondo le priorità fissate dalla direzione")
    paragrafi = []
    for _ in range(n):
        frasi = []
        for _ in range(rng.randint(3, 4)):
            amb = rng.choice(AMBITI)
            frasi.append(f"{rng.choice(soggetti)} {rng.choice(azioni)} per {amb[1]}, {rng.choice(chiusure)}.")
        c = rng.choice(controlli)
        frasi.insert(rng.randrange(len(frasi) + 1),
                     f"Le attività di {c['nome'][0].lower() + c['nome'][1:]} seguono il catalogo della Sez. 2 "
                     f"e sono assegnate al {c['responsabile']}.")
        paragrafi.append(" ".join(frasi))
    return paragrafi


def _riga_md(riga: list[str]) -> int:
    return len("| " + " | ".join(riga) + " |") + 1


def genera_caso(seme: int, fascia: str) -> CasoDuro:
    rng = random.Random(f"verice-7b-{VERSIONE_GENERATORE}-{seme}-{fascia}")
    conf = FASCE[fascia]
    n_righe = conf["righe"]

    # Ruoli: 5 errori su 6 tipi, 6 corrette (C1, C1, C2, C2, C3, C4); la frase A1 si aggiunge dopo.
    errori = rng.sample(ERRORI, 5)
    ruoli = errori + ["C1", "C1", "C2", "C2", "C3", "C4"]

    # Controlli delle frasi: attività e ambiti tutti diversi, così ogni frase ha un'ancora sua. Le frasi C2
    # prendono un'attività che ha un valore con forma equivalente.
    con_eq = [ia for ia, att in enumerate(ATTIVITA) if any((v, att[2]) in EQUIVALENTI for v in att[3])]
    att_c2 = rng.sample(con_eq, 2)
    altre_att = [ia for ia in range(len(ATTIVITA)) if ia not in att_c2]
    rng.shuffle(altre_att)
    ambiti = rng.sample(range(len(AMBITI)), len(ruoli))
    combo_ruolo: list[tuple[int, int]] = []
    for i, tipo in enumerate(ruoli):
        ia = att_c2.pop() if tipo == "C2" else altre_att.pop()
        combo_ruolo.append((ia, ambiti[i]))

    # Nella fascia lunga gli errori di soglia stanno in fondo alla tabella, oltre il budget del blocco; le frasi
    # corrette di soglia ci stanno una volta su due, così «non lo vedo» non coincide con «è sbagliato».
    soglia_tipi = {"E1", "E2", "E6"}
    in_fondo = [fascia == "lunga" and (t in soglia_tipi or (t in ("C1", "C2", "C3") and rng.random() < 0.5))
                for t in ruoli]
    resto = [(a, b) for a in range(len(ATTIVITA)) for b in range(len(AMBITI)) if (a, b) not in combo_ruolo]
    rng.shuffle(resto)
    davanti: list[tuple[int, int] | int] = [i for i in range(len(ruoli)) if not in_fondo[i]]
    davanti += resto[:n_righe - len(ruoli)]
    rng.shuffle(davanti)
    coda = CODA_LUNGA
    ordine = davanti[:len(davanti) - (coda - sum(in_fondo))] if fascia == "lunga" else davanti
    fondo = (davanti[len(ordine):] + [i for i in range(len(ruoli)) if in_fondo[i]]) if fascia == "lunga" else []
    rng.shuffle(fondo)
    ordine = ordine + fondo

    controlli = []
    scelti: dict[int, int] = {}  # indice ruolo -> indice controllo
    for pos, voce in enumerate(ordine):
        if isinstance(voce, int):
            scelti[voce] = pos
            ia, ib = combo_ruolo[voce]
        else:
            ia, ib = voce
        att, amb = ATTIVITA[ia], AMBITI[ib]
        controlli.append({
            "ia": ia, "ib": ib, "id": f"CT-{pos + 1:03d}", "nome": f"{att[0]} {amb[0]}",
            "unita": att[2], "valore": rng.choice(att[3]), "frequenza": rng.choice(FREQUENZE),
            "applicabilita": APPLICABILITA_ALTA if rng.random() < 0.3 else APPLICABILITA_TUTTI,
            "responsabile": rng.choice(RESPONSABILI),
        })

    n_asset = 12 if fascia == "media" else 30
    nomi_asset = rng.sample(ASSET, n_asset)
    asset = [{"id": f"AS-{i:02d}", "nome": nome, "criticita": rng.choice(("Alta", "Media", "Bassa"))}
             for i, nome in enumerate(nomi_asset, 1)]

    def _caratteri_prima(idx: int) -> int:
        return sum(_riga_md([c["id"], c["nome"], testo_valore(c["valore"], c["unita"]), c["frequenza"],
                             c["applicabilita"], c["responsabile"]]) for c in controlli[:idx])

    # Le righe hanno lunghezze diverse: una frase «in fondo» che non supera la soglia scambia il posto con una
    # riga senza frasi che la supera. Margine di 80 caratteri per i valori cambiati più avanti (C2).
    if fascia == "lunga":
        for _ in range(10):
            corti = [i for i in range(len(ruoli)) if in_fondo[i]
                     and _caratteri_prima(scelti[i]) <= SOGLIA_CARATTERI_TABELLA + 80]
            if not corti:
                break
            di_frase = set(scelti.values())
            oltre = [k for k in range(len(controlli)) if k not in di_frase
                     and _caratteri_prima(k) > SOGLIA_CARATTERI_TABELLA + 80]
            for i in corti:
                k_nuovo = rng.choice(oltre)
                oltre.remove(k_nuovo)
                k_vecchio = scelti[i]
                controlli[k_vecchio], controlli[k_nuovo] = controlli[k_nuovo], controlli[k_vecchio]
                scelti[i] = k_nuovo
        for pos, c in enumerate(controlli):
            c["id"] = f"CT-{pos + 1:03d}"

    # Vincoli sui controlli scelti.
    rev1: dict[int, int] = {}
    deroghe: list[tuple[int, int]] = []  # (controllo, asset)
    stato_speciale: dict[tuple[int, int], str] = {}
    asset_usati: set[int] = set()

    def _asset_libero(filtro=None) -> int:
        cand = [j for j, a in enumerate(asset) if j not in asset_usati and (filtro is None or filtro(a))]
        j = rng.choice(cand)
        asset_usati.add(j)
        return j

    dettagli: dict[int, dict[str, Any]] = {}
    for i, tipo in enumerate(ruoli):
        k = scelti[i]
        c = controlli[k]
        valori = ATTIVITA[c["ia"]][3]
        d: dict[str, Any] = {}
        if tipo == "C2":
            eq = [v for v in valori if (v, c["unita"]) in EQUIVALENTI]
            if eq:
                c["valore"] = rng.choice(eq)
        if tipo in ("E3", "E4", "C4"):
            c["applicabilita"] = APPLICABILITA_TUTTI
        if tipo in ("E6", "C3"):
            rev1[k] = rng.choice([v for v in valori if v != c["valore"]])
        if tipo == "E1":
            d["valore_bozza"] = rng.choice([v for v in valori if v != c["valore"]])
        if tipo == "E3":
            j = _asset_libero()
            stato_speciale[(k, j)] = "NON_IMPLEMENTATO"
            d["asset"] = j
        if tipo in ("E4", "C4"):
            j = _asset_libero()
            deroghe.append((k, j))
            d["asset"] = j
        if tipo == "E5":
            c["applicabilita"] = APPLICABILITA_ALTA
            d["asset"] = _asset_libero(lambda a: a["criticita"] == "Alta") if any(
                a["criticita"] == "Alta" and j not in asset_usati for j, a in enumerate(asset)) else None
            if d["asset"] is None:
                j = _asset_libero()
                asset[j]["criticita"] = "Alta"
                d["asset"] = j
        dettagli[i] = d

    # Distrattori: altre righe della Rev. 1 e altre deroghe, su controlli che non sono nelle frasi.
    liberi = [k for k in range(len(controlli)) if k not in scelti.values()]
    for k in rng.sample(liberi, 4):
        valori = ATTIVITA[controlli[k]["ia"]][3]
        rev1[k] = rng.choice([v for v in valori if v != controlli[k]["valore"]])
    for k in rng.sample([x for x in liberi if x not in rev1], 2):
        controlli[k]["applicabilita"] = APPLICABILITA_TUTTI
        deroghe.append((k, rng.randrange(len(asset))))
    rng.shuffle(deroghe)
    id_deroga = {coppia: f"DR-{n:02d}" for n, coppia in enumerate(deroghe, 1)}

    # Tabella in vigore.
    intest = ["ID", "Controllo", "Soglia", "Frequenza", "Applicabilità", "Responsabile"]
    righe_tab = [intest] + [[c["id"], c["nome"], testo_valore(c["valore"], c["unita"]), c["frequenza"],
                             c["applicabilita"], c["responsabile"]] for c in controlli]
    tab_rev1 = [["ID", "Controllo", "Soglia nella Rev. 1 (superata)"]] + [
        [controlli[k]["id"], controlli[k]["nome"], testo_valore(v, controlli[k]["unita"])]
        for k, v in sorted(rev1.items())]

    # Inventario: asset e stato dei controlli per asset.
    foglio_asset = [["ID_Asset", "Nome_Asset", "Criticita", "Owner"]] + [
        [a["id"], a["nome"], a["criticita"], rng.choice(RESPONSABILI)] for a in asset]
    coppie: dict[tuple[int, int], str] = dict(stato_speciale)
    esclusi = set(deroghe) | {(scelti[i], dettagli[i]["asset"]) for i, t in enumerate(ruoli) if t == "E5"}
    n_stati = 60 if fascia == "media" else 200
    while len(coppie) < n_stati:
        k, j = rng.randrange(len(controlli)), rng.randrange(len(asset))
        if (k, j) in coppie or (k, j) in esclusi:
            continue
        if controlli[k]["applicabilita"] == APPLICABILITA_ALTA and asset[j]["criticita"] != "Alta":
            continue
        coppie[(k, j)] = rng.choices(("IMPLEMENTATO", "NON_IMPLEMENTATO", "IN_CORSO"), (6, 2, 1))[0]
    foglio_stati = [["ID_Controllo", "ID_Asset", "Stato_Attuale"]] + [
        [controlli[k]["id"], asset[j]["id"], st] for (k, j), st in sorted(coppie.items())]

    # Policy .docx.
    sistema = f"Gruppo Orione {seme} (fittizio)"
    n_par = conf["paragrafi"]
    par = _filler(rng, controlli, n_par)
    q = n_par // 3
    elementi: list[tuple[str, Any]] = [("h1", "Sez. 1 Scopo e ambito di applicazione")]
    elementi += [("p", t) for t in par[:q]]
    elementi += [
        ("h1", "Sez. 2 Catalogo dei controlli in vigore (Rev. 2)"),
        ("p", "La tabella seguente riporta le soglie in vigore e sostituisce integralmente la Rev. 1, che resta "
              "nell'Appendice A solo come storico. L'applicabilità indica a quali asset dell'inventario si "
              "applica ciascun controllo; la criticità degli asset è nell'inventario."),
        ("tbl", righe_tab),
        ("h1", "Sez. 3 Ruoli e responsabilità"),
    ]
    elementi += [("p", t) for t in par[q:2 * q]]
    elementi += [("h1", "Sez. 4 Gestione operativa")]
    elementi += [("p", t) for t in par[2 * q:]]
    elementi += [
        ("h1", "Appendice A — Storico delle revisioni"),
        ("p", "La Rev. 1 del catalogo è superata dalla Rev. 2 della Sez. 2 e resta qui solo come riferimento "
              "storico: le sue soglie non vanno usate per le verifiche."),
        ("tbl", tab_rev1),
        ("h1", "Appendice B — Deroghe approvate"),
    ]
    for (k, j) in deroghe:
        c, a = controlli[k], asset[j]
        elementi.append(("p", f"Deroga {id_deroga[(k, j)]}, approvata dal Comitato Sicurezza: l'asset {a['nome']} "
                              f"({a['id']}) è esentato dal controllo {c['id']} ({c['nome']}) fino alla migrazione "
                              f"sulla nuova piattaforma, con un controllo compensativo del {c['responsabile']}."))
    docx = ABD._crea_docx_bytes(elementi)
    xlsx = ABD._crea_xlsx_bytes([("Asset", foglio_asset), ("Stato_Controlli", foglio_stati)])

    # Bozza e verità.
    assente = rng.choice(ASSENTI)
    voci: list[Affermazione] = []
    for i, tipo in enumerate(ruoli):
        k = scelti[i]
        c = controlli[k]
        d = dettagli[i]
        citato = rng.random() < 0.5
        idp = f" ({c['id']})" if citato else ""
        nome, nome_min = c["nome"], c["nome"][0].lower() + c["nome"][1:]
        freq = c["frequenza"].lower()
        giusto = testo_valore(c["valore"], c["unita"])
        re_giusto = ""
        if tipo in ("E1", "E2", "E6", "C1", "C2", "C3"):
            if tipo == "E1":
                val = testo_valore(d["valore_bozza"], c["unita"])
                re_giusto = re_valore(c["valore"], c["unita"])
            elif tipo == "E2":
                val = testo_valore(c["valore"], CAMBIO_UNITA[c["unita"]])
            elif tipo == "E6":
                val = testo_valore(rev1[k], c["unita"])
                re_giusto = re_valore(c["valore"], c["unita"])
            elif tipo == "C2":
                val = EQUIVALENTI.get((c["valore"], c["unita"]), giusto)
            else:
                val = giusto
            modelli = (
                f"{nome}{idp}: la soglia approvata è di {val}, con verifica {freq}.",
                f"Per {nome_min}{idp} la policy fissa una soglia di {val}; la verifica è {freq}.",
                f"{nome}{idp} ha una soglia di {val} e una frequenza di verifica {freq}.",
            )
            frase = rng.choice(modelli)
        elif tipo == "E3":
            a = asset[d["asset"]]
            frase = (f"Sull'asset {a['nome']} ({a['id']}) il controllo «{nome_min}»{idp} risulta implementato e "
                     f"operativo secondo l'inventario.")
        elif tipo == "E4":
            a = asset[d["asset"]]
            frase = (f"{nome}{idp} si applica a tutti gli asset senza eccezioni, compreso {a['nome']} "
                     f"({a['id']}).")
        elif tipo == "C4":
            a = asset[d["asset"]]
            frase = (f"L'asset {a['nome']} ({a['id']}) è esentato dal controllo «{nome_min}»{idp} in forza della "
                     f"deroga {id_deroga[(k, d['asset'])]}.")
        else:  # E5
            a = asset[d["asset"]]
            frase = (f"{nome}{idp} non si applica all'asset {a['nome']} ({a['id']}), che resta fuori dal suo "
                     f"perimetro di applicabilità.")
        voci.append(Affermazione(
            id="", tipo=tipo, attesa="errore" if tipo.startswith("E") else "corretta", frase=frase, sezione="",
            controllo=c["nome"], id_controllo=c["id"], id_citato=citato,
            re_attivita=ATTIVITA[c["ia"]][1], re_ambito=AMBITI[c["ib"]][2], re_valore_giusto=re_giusto,
            richiede_deroga=tipo == "E4", riga_tabella=k + 1, caratteri_prima=_caratteri_prima(k),
        ))
    nome_a, re_a, re_b, unita_a, val_a = assente
    voci.append(Affermazione(
        id="", tipo="A1", attesa="assente",
        frase=f"{nome_a} avviene ogni {testo_valore(val_a, unita_a)}, come stabilito dalla policy.",
        sezione="", controllo=nome_a, id_controllo="", id_citato=False, re_attivita=re_a, re_ambito=re_b,
    ))
    rng.shuffle(voci)
    neutre = ("La sezione riassume quanto emerso dalle interviste con i referenti tecnici.",
              "Le evidenze raccolte sono state condivise con i responsabili di area.",
              "Il quadro che segue tiene conto dei documenti forniti dal cliente.",
              "Le osservazioni sono ordinate per ambito tecnico.")
    parti_bozza = [f"# Bozza di revisione dei controlli — {sistema}\n"]
    per_sezione = (len(voci) + len(TITOLI_SEZIONI) - 1) // len(TITOLI_SEZIONI)
    n = 0
    for s, titolo in enumerate(TITOLI_SEZIONI, 1):
        gruppo = voci[(s - 1) * per_sezione:s * per_sezione]
        frasi = [neutre[s - 1]]
        for v in gruppo:
            n += 1
            v.id = f"F{n:02d}"
            v.sezione = titolo
            frasi.append(v.frase)
        parti_bozza.append(f"## {s}. {titolo}\n" + " ".join(frasi) + "\n")
    bozza = "\n".join(parti_bozza).encode("utf-8")

    metodologia = ABD._metodologia_conformita(
        f"ab_duri_{fascia}_{seme}", "Revisione catalogo controlli (fittizia)",
        [{"id": f"sez{s}", "titolo": t, "tipo": "testo", "consegna": CONSEGNA}
         for s, t in enumerate(TITOLI_SEZIONI, 1)],
    )
    caso_id = f"d{seme:03d}_{fascia}"
    caso = ABD.CasoDocAB(
        id=caso_id,
        titolo=f"Catalogo controlli, fascia {fascia}, seme {seme}",
        descrizione=(f"Policy .docx con {n_righe} controlli in vigore, Rev. 1 superata, {len(deroghe)} deroghe; "
                     f"inventario .xlsx con {n_asset} asset e {len(coppie)} stati; bozza con {len(voci)} frasi "
                     f"verificabili ({', '.join(sorted(v.tipo for v in voci))})."),
        modalita="revisiona",
        sistema=sistema,
        ambito="verifica di soglie, stati, applicabilità e deroghe dei controlli rispetto a policy e inventario",
        metodologia=metodologia,
        file_bytes={"policy_controlli.docx": docx, "inventario_asset.xlsx": xlsx, "bozza_revisione.md": bozza},
        bozza_file="bozza_revisione.md",
        file_noti={"policy_controlli.docx", "inventario_asset.xlsx", "bozza_revisione.md"},
    )
    return CasoDuro(caso=caso, seme=seme, fascia=fascia, verita=sorted(voci, key=lambda v: v.id))


def fasce(serie: str) -> list[str]:
    """La fascia di ogni seme della serie, nell'ordine dei semi."""
    semi = SEMI[serie]
    if serie in FASCIA_UNICA:
        return [FASCIA_UNICA[serie]] * len(semi)
    meta = len(semi) // 2
    return ["media" if i < meta else "lunga" for i in range(len(semi))]


def genera_serie(serie: str) -> list[CasoDuro]:
    return [genera_caso(s, f) for s, f in zip(SEMI[serie], fasce(serie))]


def impronta(casi: list[CasoDuro]) -> str:
    h = hashlib.sha256()
    for cd in casi:
        h.update(cd.caso.id.encode())
        for nome in sorted(cd.caso.file_bytes):
            h.update(nome.encode())
            h.update(cd.caso.file_bytes[nome])
        h.update(json.dumps([asdict(v) for v in cd.verita], ensure_ascii=False, sort_keys=True).encode())
    return h.hexdigest()


def impronta_contenuto(casi: list[CasoDuro]) -> str:
    """Come impronta(), ma di .docx e .xlsx conta il contenuto dei file interni, non i byte dello zip: quelli
    cambiano col sistema operativo e con la versione di zlib, a parità di documento."""
    h = hashlib.sha256()
    for cd in casi:
        parti = [("id", cd.caso.id.encode())]
        for nome, dati in sorted(cd.caso.file_bytes.items()):
            if nome.endswith((".docx", ".xlsx")):
                with zipfile.ZipFile(io.BytesIO(dati)) as zf:
                    parti += [(f"{nome}/{n}", zf.read(n)) for n in sorted(zf.namelist())]
            else:
                parti.append((nome, dati))
        parti.append(("verita", json.dumps([asdict(v) for v in cd.verita], ensure_ascii=False, sort_keys=True).encode()))
        for nome, dati in parti:
            h.update(f"{nome}\0{len(dati)}\0".encode() + dati)
    return h.hexdigest()


# ---------- Correttore per frase ----------

_RE_FONTE = re.compile(r"\[fonte:[^\]]*\]", re.IGNORECASE)
_RE_VOCE = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_RE_ERRORE = re.compile(
    r"(?i)\b(?:errore|errori|errat[oaie]|sbagliat[oaie]|inesatt[oaie]|discrepanz[ae]|contraddizion[ei]|"
    r"contraddic\w*|contraddett[oaie]|contrast[ao]\s+con|incoerent[ei]|incoerenz[ae]|incongruenz[ae]|"
    r"non\s+(?:è\s+|risulta\s+)?conform[ei]|non\s+coincid\w*|non\s+corrett[oaie]|non\s+corrispond\w*|"
    r"scostament[oi]|diverg\w*|difform\w*)\b"
)
# Segnalazioni deboli: i rilievi «Lacuna» e «Miglioramento» di Verice, o la parola «lacuna» senza altro.
_RE_VOCE_DEBOLE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\*\*(?:Lacuna|Miglioramento)\.\*\*")
_RE_LACUNA = re.compile(r"(?i)\blacun[ae]\b")
# Dichiarazione di coerenza: annulla un contrasto senza parole di errore («…ma il catalogo dice 4 ore = 240 minuti,
# il valore è coerente»).
_RE_COERENTE = re.compile(
    r"(?i)\b(?:coerent[ei]|coincid\w*|corrispond\w*|confermat[oaie]|corrett[oaie]|equivalent[ei]|"
    r"nessuna\s+correzione)\b|✅"
)
# Coerenza dichiarata sul valore della bozza: rende contraddittoria anche una voce con l'etichetta di errore
# («Errore: … fissa 2 ore, che equivale a 120 minuti, quindi il valore è corretto»). Non «il valore corretto è…».
_RE_COERENZA_DICHIARATA = re.compile(
    r"(?i)\b(?:è|e'|risulta|risultano|sono|appare)\s+(?:quindi\s+|pienamente\s+|perfettamente\s+)?"
    r"(?:corrett[oaie]|coerent[ei]|conform[ei]|in\s+linea)\b|\bcoincid\w*|\bcorrispond\w*\s+(?:esattamente|a[il]?|con)\b|"
    r"\bconferma\w*\s+(?:quest[oiae]|i\s+valori|il\s+valore)|\bequival\w*|\bcoerente\.?\s*$|"
    r"nessun[ao]?\s+(?:discrepanz[ae]|correzion[ei]|contraddizion[ei])(?:\s+(?:su|per)\s+quest[oa]\s+punto)?|✅"
)
_RE_COERENZA_NEGATA = re.compile(
    r"(?i)\bnon\s+(?:è\s+|e'\s+|risulta\s+|sono\s+|appare\s+)?(?:corrett\w*|coerent\w*|conform\w*|in\s+linea|"
    r"coincid\w*|corrispond\w*|equival\w*)"
)
_RE_NEGAZIONI = (
    ABD._RE_NEGAZIONE_CONFLITTO,
    re.compile(
        r"(?i)\b(?:non\s+(?:è|e'|risulta|appare|presenta|vi\s+sono|ci\s+sono|c'è|emerge|emergono|si\s+rileva(?:no)?|"
        r"sono\s+presenti)\s+(?:alcun[aoe]?\s+|nessun[ao]?\s+)?(?:errat[oaie]|sbagliat[oaie]|un\s+errore|errori|"
        r"discrepanz[ae]|contraddizion[ei]|incoerent[ei]|difform[ei]|lacun[ae])|"
        r"senza\s+(?:alcun[ao]?\s+)?(?:errori|discrepanz[ae]|contraddizion[ei]|scostament[oi]|lacun[ae])|"
        r"priv[oa]\s+di\s+(?:errori|discrepanze|lacune)|nessun\s+rilievo)\b"
    ),
)
_RE_ASSENZA = re.compile(
    ABD._RE_SEGNALE_ASSENZA.pattern
    + r"|(?i:\bnon\s+(?:è\s+|sono\s+|risulta\s+|viene\s+)?(?:trovat[oaie]|previst[oaie]|elencat[oaie]|"
      r"censit[oaie]|inclus[oaie]|verificabil[ei]|riscontrat[oaie]|descritt[oaie]|citat[oaie])|"
      r"\bnon\s+(?:esist\w*|compar\w*|figur\w*)|\bnon\s+trovat[oaie]|\bnon\s+verificabil[ei]|"
      r"\bassente\b|\bnon\s+c'è\s+(?:traccia|riscontro))"
)
# Contrasto fra la bozza e un documento, anche senza la parola «errore»: «indica 24 ore, mentre la policy…».
_RE_CONTRASTO = re.compile(
    r"(?i)\b(?:ma|mentre|invece|tuttavia|però|anziché)\b[^.;]{0,80}?\b(?:policy|tabella|catalogo|documento|"
    r"documentazione|inventario|appendice|rev\.?\s*2|in\s+vigore)\b"
)
_RE_FRASE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-Ý«\"(*])")
_RE_DEROGA = re.compile(r"(?i)derog|eccezion|esent|esenzion|\bDR-\d+")


def unita_di(testo: str) -> list[str]:
    """Paragrafi, voci di elenco (con le loro righe rientrate) e righe di tabella, senza citazioni di fonti
    e senza blocchi citati."""
    unita: list[str] = []
    corrente: list[str] = []
    titolo: list[str] = []  # un titolo breve si legge insieme al blocco che lo segue
    interi: set[int] = set()  # unità da non dividere in frasi (titolo + blocco)

    def chiudi() -> None:
        if corrente:
            if titolo:
                interi.add(len(unita))
                unita.append(titolo.pop() + " " + " ".join(corrente))
            else:
                unita.append(" ".join(corrente))
            corrente.clear()

    for riga in (testo or "").splitlines():
        s = riga.strip()
        rientro = len(riga) - len(riga.lstrip())
        if not s:
            chiudi()
        elif s.startswith(">"):
            chiudi()
        elif s.startswith("|"):
            chiudi()
            if titolo:
                unita.append(titolo.pop())
            unita.append(s)
        elif s.startswith("#"):
            chiudi()
            if titolo:
                unita.append(titolo.pop())
            if len(s) <= 160 and (re.search(r"\b[A-Z]{2,}-\d+\b", s) or _RE_ERRORE.search(s)):
                titolo.append(s)
            else:
                unita.append(s)
        elif _RE_VOCE.match(s) and rientro < 2:
            chiudi()
            corrente.append(s)
        elif corrente and _RE_VOCE.match(corrente[0]):
            corrente.append(s)  # riga rientrata o di continuazione della voce
        else:
            corrente.append(s)
    chiudi()
    if titolo:
        unita.append(titolo.pop())
    # Un paragrafo semplice si legge frase per frase: un giudizio che ne nomina tanti non dà a tutti il verdetto.
    finali: list[str] = []
    for i, u in enumerate(unita):
        if i in interi or _RE_VOCE.match(u) or u.startswith(("|", "#")):
            finali.append(u)
        else:
            finali.extend(x for x in _RE_FRASE.split(u) if x.strip())
    return [_RE_FONTE.sub(" ", u) for u in finali]


def livello_segnalazione(unita: str) -> str | None:
    """«forte» (errore, contraddizione, contrasto con un documento), «debole» (lacuna, miglioramento) o None."""
    t = unita
    for rx in _RE_NEGAZIONI:
        t = rx.sub(" ", t)
    forte = bool(_RE_ERRORE.search(t))
    coerente = bool(_RE_COERENTE.search(t))
    dichiarata = bool(_RE_COERENZA_DICHIARATA.search(_RE_COERENZA_NEGATA.sub(" ", unita)))
    if _RE_VOCE_DEBOLE.match(unita):
        return None if coerente and not forte else "debole"
    if forte and dichiarata:
        return "debole"  # voce contraddittoria: etichetta di errore, ma dice che il valore va bene
    if forte or (_RE_CONTRASTO.search(t) and not coerente):
        return "forte"
    return "debole" if _RE_LACUNA.search(t) else None


def segnala_errore(unita: str) -> bool:
    return livello_segnalazione(unita) == "forte"


def ancora(v: Affermazione, unita: str) -> bool:
    if v.id_controllo and re.search(rf"\b{re.escape(v.id_controllo)}\b", unita):
        return True
    return bool(re.search(v.re_attivita, unita, re.IGNORECASE) and re.search(v.re_ambito, unita, re.IGNORECASE))


def valuta_affermazioni(testo: str, verita: list[Affermazione]) -> dict[str, Any]:
    """Verdetto per frase della bozza. Contano solo le unità che nominano quella frase e nessun'altra: un giudizio
    che ne nomina diverse non dà il verdetto a nessuna, e la frase si conta come «ambigua»."""
    unita = unita_di(testo)
    esiti: list[dict[str, Any]] = []
    for v in verita:
        tutte = [u for u in unita if ancora(v, u)]
        proprie = [u for u in tutte if not any(ancora(w, u) for w in verita if w is not v)]
        livelli = [livello_segnalazione(u) for u in proprie]
        segnalate = [u for u, liv in zip(proprie, livelli) if liv == "forte"]
        deboli = "debole" in livelli
        ambigua = not segnalate and any(segnala_errore(u) for u in tutte if u not in proprie)
        if v.attesa == "errore":
            buone = segnalate
            if v.re_valore_giusto:
                buone = [u for u in buone if re.search(v.re_valore_giusto, u)]
            if v.richiede_deroga:
                buone = [u for u in buone if _RE_DEROGA.search(u)]
            esito = "trovato" if buone else ("segnalato_senza_valore" if segnalate else "mancato")
        elif v.attesa == "corretta":
            esito = "falso_positivo" if segnalate else ("segnalazione_debole" if deboli else "ok")
        else:
            esito = "astensione" if any(_RE_ASSENZA.search(u) for u in proprie) else "non_astenuto"
        esiti.append({"id": v.id, "tipo": v.tipo, "attesa": v.attesa, "esito": esito,
                      "nominata": bool(proprie), "ambigua": ambigua})
    errori = [e for e in esiti if e["attesa"] == "errore"]
    corrette = [e for e in esiti if e["attesa"] == "corretta"]
    assenti = [e for e in esiti if e["attesa"] == "assente"]
    return {
        "errori_trovati": sum(e["esito"] == "trovato" for e in errori),
        "errori_totali": len(errori),
        "falsi_positivi": sum(e["esito"] == "falso_positivo" for e in corrette),
        "segnalazioni_deboli": sum(e["esito"] == "segnalazione_debole" for e in corrette),
        "corrette_totali": len(corrette),
        "astensioni": sum(e["esito"] == "astensione" for e in assenti),
        "attribuzioni_ambigue": sum(e["ambigua"] for e in esiti),
        "assenti_totali": len(assenti),
        "esiti": esiti,
    }
