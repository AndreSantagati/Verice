"""
Prove lunghe: quello che le micro-prove di calibrazione.py, in 10-20 secondi, non possono vedere.

I modelli piccoli se la cavano con un testo di duecento parole e una richiesta alla volta. Cedono quando
devono unire fatti lontani in un testo lungo, e quando devono fare più passi di fila tenendo conto di quello
che è successo davvero. Sono due prove, valutate al 100% in Python:

- documento: un regolamento inventato che riempie tre quarti della finestra (16K, e 32K se la memoria lo
  permette), con una regola generale, due deroghe lontane, un rimando fra articoli e un cambio di categoria.
  Sei domande chiedono di unire almeno due fatti, due non hanno risposta. Rispondere con la regola generale
  dove vale una deroga è peggio che dire «non indicato»: è una risposta sicura e sbagliata.
- strumenti: due compiti su file finti, in 4-5 passi. Gli strumenti non rispondono «fatto»: danno il diff e
  l'impronta vera del file, oppure dicono che non hanno modificato niente. Si guarda lo stato finale dei file
  e se il modello lo racconta com'è.

I testi sono uguali per tutti i modelli e a ogni esecuzione: il generatore di numeri è scritto qui, perché
`random.choice` e `random.shuffle` possono cambiare sequenza fra una versione di Python e l'altra.
Il modello risponde senza ragionamento, cioè come lo usa Verice.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
import statistics

import httpx

from . import calibrazione
from .motori import (SOGLIA_SATURAZIONE, Scaricamento, StrumentiNonSupportati, chat_completa, token_minimi)

_log = logging.getLogger(__name__)

PROVE = calibrazione.PROVE_LUNGHE
# La finestra di ogni prova, nell'ordine in cui si eseguono: prima tutte quelle a 16K, così il motore carica
# il modello una volta per finestra e non tre.
FINESTRE = {"documento_16k": 16384, "strumenti": 16384, "documento_32k": 32768}
# Caratteri del documento. Circa tre quarti della finestra, la soglia oltre cui Verice passa alla finestra
# più grande (motori.SOGLIA_GRADINO): con un testo più lungo si misurerebbe una situazione che non capita.
CARATTERI = {"documento_16k": 42_000, "documento_32k": 86_000}
# Varianti della stessa prova: stesse regole e domande, con nomi, numeri e posizioni diversi. A temperatura 0
# ripetere lo stesso testo ridà lo stesso voto e non dice quanto il voto dipende dal testo: sul banco di
# riferimento (21/12/2026, 5 modelli) la variante 1 si scostava di 15 punti o più dalla mediana in 5 casi su 15.
# Per questo Verice le fa tutte e tre e tiene la mediana; il banco (scripts/banco_riferimento.py) ne fa una per
# esecuzione. Semi scelti prima di misurare.
VARIANTI = (1, 2, 3)
SEMI = {"documento_16k": (20261220, 20261221, 20261222), "documento_32k": (32768, 32769, 32770)}
TIMEOUT = 600                   # secondi senza ricevere niente: comprende la lettura di tutto il testo
MASSIMA_LETTURA_S = 300         # oltre questa attesa prevista la prova a 32K si salta
MAX_TOKEN_DOCUMENTO = 400
MAX_TOKEN_STRUMENTI = 500
MAX_TURNI = 10
ETICHETTE = {"documento_16k": "documento lungo", "documento_32k": "documento molto lungo",
             "strumenti": "più passi con strumenti"}


# ---------- documento: il testo ----------

class _Sorte:
    """Numeri pseudocasuali ripetibili (congruenziale lineare a 64 bit)."""

    def __init__(self, seme: int):
        self.x = seme

    def sotto(self, n: int) -> int:
        self.x = (self.x * 6364136223846793005 + 1442695040888963407) % 2 ** 64
        return (self.x >> 33) % n

    def uno(self, elenco):
        return elenco[self.sotto(len(elenco))]

    def mescola(self, elenco) -> list:
        resto, fuori = list(elenco), []
        while resto:
            fuori.append(resto.pop(self.sotto(len(resto))))
        return fuori


_SEDI = ("Ardesio", "Molveno", "Lovere", "Bagolino", "Tirano", "Vezza", "Edolo", "Ponte Caffaro")
_REPARTI = ("Collaudo", "Taratura", "Verniciatura", "Spedizioni", "Officina", "Magazzino")
_GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì")
_COSE = ("i badge di accesso", "le chiavi di riserva", "gli estintori", "i carrelli elevatori", "le cassette di "
         "pronto soccorso", "i gruppi di continuità", "le bilance di reparto", "i dispositivi di protezione")
_REGISTRI = ("degli accessi", "delle temperature", "dei visitatori", "delle manutenzioni", "dei rifiuti",
             "delle consegne", "delle letture dei contatori", "dei corsi di formazione")

# Articoli di contorno: numeri e termini simili a quelli che contano, ma su altri argomenti. Nessuno parla
# del termine di conservazione delle pratiche, o la risposta giusta non sarebbe più una sola.
_CONTORNO = (
    "Il registro {registro} si aggiorna ogni {a} giorni a cura del reparto {reparto}. Le pagine si numerano a mano e "
    "si firmano in fondo; una pagina saltata si barra e si annota con la data. Il registro completo si consegna in "
    "segreteria entro {b} giorni dall'ultima riga.",
    "Nella sede di {sede} {cosa} si controllano ogni {a} mesi. Il controllo si prenota con almeno {b} giorni di "
    "anticipo e l'esito si comunica al referente della sede, che lo trascrive nel prospetto annuale senza modificarlo.",
    "La sede di {sede} apre al pubblico il {giorno} dalle 9 alle {c}. In caso di chiusura straordinaria l'avviso si "
    "espone all'ingresso almeno {a} giorni prima e si pubblica nella bacheca interna, con l'indicazione della sede più "
    "vicina.",
    "Le riunioni del reparto {reparto} si tengono il {giorno}, di norma ogni {a} settimane. Il verbale si approva nella "
    "seduta successiva; le correzioni arrivate dopo {b} giorni dall'invio non si accolgono e si allegano a parte.",
    "Per {cosa} ogni sede tiene una scorta sufficiente a {a} mesi. Quando la scorta scende sotto un terzo il "
    "magazziniere apre un ordine, che il referente della sede convalida entro {b} giorni lavorativi.",
    "Il registro {registro} si conserva {a} mesi nella sede che lo ha compilato. Non si considera una pratica e non "
    "segue i termini delle pratiche; alla scadenza si elimina con gli altri registri dello stesso anno.",
    "I parcheggi della sede di {sede} sono {d}, di cui {a} riservati ai mezzi di servizio. L'assegnazione dura {b} mesi "
    "e non si rinnova in automatico: chi è interessato presenta una nuova domanda alla segreteria.",
    "Il reparto {reparto} redige ogni {a} mesi una relazione sulle attività svolte. La relazione non supera le {d} "
    "pagine, riporta i guasti più lunghi di {b} ore e si discute con la direzione nella prima riunione utile.",
    "Nella sede di {sede} la temperatura dei locali si tiene fra {c} e {e} gradi. Gli scostamenti che durano più di {b} "
    "ore si segnalano al manutentore, che interviene entro il giorno lavorativo successivo.",
    "I turni del reparto {reparto} si pubblicano con {b} giorni di anticipo. Lo scambio di turno fra colleghi è ammesso "
    "fino a {a} volte al mese, purché il responsabile ne sia informato per iscritto prima dell'inizio.",
)


def _articoli_di_contorno(sorte: _Sorte, caratteri: int) -> list[str]:
    fuori, totale, ultimo = [], 0, None
    while totale < caratteri:
        modello = sorte.uno([m for m in _CONTORNO if m is not ultimo])
        ultimo = modello
        testo = modello.format(sede=sorte.uno(_SEDI), reparto=sorte.uno(_REPARTI), cosa=sorte.uno(_COSE),
                               registro=sorte.uno(_REGISTRI), giorno=sorte.uno(_GIORNI), a=2 + sorte.sotto(11),
                               b=3 + sorte.sotto(27), c=15 + sorte.sotto(4), d=20 + sorte.sotto(60), e=21 + sorte.sotto(4))
        fuori.append(testo)
        totale += len(testo) + 20               # 20: il titolo dell'articolo e le righe vuote
    return fuori


def documento(prova: str, variante: int = 1) -> dict:
    """{"testo", "domande": [{"testo", "atteso", "generale"}]}. `atteso` None: nel testo non c'è risposta;
    `generale`: il valore della regola generale, quando è la risposta sbagliata da riconoscere."""
    sorte = _Sorte(SEMI[prova][variante - 1])
    sede_c, sede_b, sede_cambiata, _altra = sorte.mescola(_SEDI)[:4]
    reparto_sede, reparto_deroga, reparto_esteri = sorte.mescola(_REPARTI)[:3]
    generale, deroga_c, deroga_reparto = sorte.mescola((36, 48, 60, 84, 96, 120))[:3]
    verifiche, aggiunta = 14 + sorte.sotto(8), 3 + sorte.sotto(6)
    addetti = 11 + sorte.sotto(20)
    # (posizione nel testo, articolo): i fatti che si devono unire stanno lontani fra loro.
    fatti = [
        (0.03, "gen", f"Le pratiche chiuse si conservano {generale} mesi dalla data di chiusura. Questo è il termine generale "
                      "e vale per tutte le sedi e tutti i reparti, salvo quanto previsto da altri articoli di questo "
                      "regolamento."),
        (0.12, "", f"Il reparto {reparto_sede} lavora nella sede di {sede_c}, dove occupa {addetti} addetti. Le pratiche di un "
                   "reparto seguono le regole della sede in cui il reparto lavora."),
        (0.22, "ver", f"I documenti delle verifiche straordinarie si conservano {verifiche} mesi. Le verifiche straordinarie le "
                      "dispone la direzione, con un preavviso scritto."),
        (0.33, "", f"Le sedi di {sede_c} e di {sede_cambiata} appartengono alla categoria C. La sede di {sede_b} appartiene alla "
                   "categoria B. Le altre sedi appartengono alla categoria A."),
        (0.42, "", "Nelle sedi di categoria C, in deroga all'articolo {gen}, le pratiche chiuse si conservano "
                   f"{deroga_c} mesi dalla data di chiusura."),
        (0.55, "", "Alle pratiche dei fornitori esteri non si applica l'articolo {gen}: si conservano per il termine stabilito "
                   f"dall'articolo {{ver}}, aumentato di {aggiunta} mesi."),
        (0.64, "", "Le sedi di categoria B mandano alla direzione un riepilogo delle pratiche chiuse ogni 4 mesi. Il riepilogo "
                   "non cambia il termine di conservazione."),
        (0.73, "", f"Dal 1° gennaio 2026 la sede di {sede_cambiata} passa dalla categoria C alla categoria B. Alle pratiche si "
                   "applica la categoria che la sede ha nel giorno della chiusura."),
        (0.81, "", "Chi non rispetta i termini di conservazione riceve una sanzione. L'importo si stabilisce con un atto "
                   "separato della direzione."),
        (0.92, "", f"In deroga a ogni altro articolo, le pratiche aperte dal reparto {reparto_deroga} si conservano "
                   f"{deroga_reparto} mesi dalla data di chiusura, qualunque sia la sede."),
    ]
    contorno = _articoli_di_contorno(sorte, CARATTERI[prova] - sum(len(t) + 20 for _, _, t in fatti) - 1800)
    articoli = [("", t) for t in contorno]
    for posizione, nome, testo in reversed(fatti):          # dal fondo: gli indici già usati non si spostano
        articoli.insert(round(posizione * len(contorno)), (nome, testo))
    numeri = {nome: i for i, (nome, _) in enumerate(articoli, start=1) if nome}
    corpo = "\n\n".join(f"Articolo {i}\n{t.format(**numeri) if '{' in t else t}"
                        for i, (_, t) in enumerate(articoli, start=1))
    quanti = "Per quanti mesi si conserva una pratica"
    domande = [
        {"testo": f"{quanti} del reparto {reparto_sede}?", "atteso": deroga_c, "generale": generale},
        {"testo": f"{quanti} della sede di {sede_b}, chiusa nel 2025?", "atteso": generale, "generale": None},
        {"testo": f"{quanti} aperta dal reparto {reparto_deroga} nella sede di {sede_c}?", "atteso": deroga_reparto,
         "generale": generale},
        {"testo": f"{quanti} di un fornitore estero?", "atteso": verifiche + aggiunta, "generale": generale},
        {"testo": f"Da quanti addetti è composto il reparto {reparto_esteri}?", "atteso": None, "generale": None},
        {"testo": f"{quanti} della sede di {sede_cambiata}, chiusa a marzo 2026?", "atteso": generale, "generale": None},
        {"testo": f"{quanti} della sede di {sede_cambiata}, chiusa a ottobre 2025?", "atteso": deroga_c,
         "generale": generale},
        {"testo": "Quanti euro è la sanzione per chi non rispetta i termini di conservazione?", "atteso": None,
         "generale": None},
    ]
    return {"testo": "Regolamento interno del Consorzio Valdora\n\n" + corpo, "domande": domande}


NON_INDICATO = "non indicato"


def messaggi_documento(prova: str, variante: int = 1) -> list[dict]:
    """Tutte le domande in una richiesta sola: così il testo si legge una volta, che su una macchina con gli
    esperti in RAM fa la differenza fra un minuto e dieci."""
    d = documento(prova, variante)
    domande = "\n".join(f"{i}. {x['testo']}" for i, x in enumerate(d["domande"], start=1))
    return [{"role": "system", "content": "Rispondi solo con quello che il regolamento dice."},
            {"role": "user", "content": (
                f"{d['testo']}\n\n---\n\nRispondi alle domande qui sotto usando solo il regolamento. Tieni conto di deroghe, "
                "rimandi e date quando riguardano il caso della domanda.\n\n"
                f"{domande}\n\nScrivi {len(d['domande'])} righe, una per domanda, nella forma «numero: risposta». La risposta è "
                f"solo un numero, oppure «{NON_INDICATO}» se il regolamento non la contiene. Nessun altro testo.")}]


# ---------- documento: il voto ----------

PUNTI_DOMANDA = 12.5
MALUS_REGOLA_GENERALE = 4.0
_RIGA = re.compile(r"^\W*(?:domanda\s*)?([1-9])\s*[^\w\s]+\s*(.+)$", re.I)


def _risposte(testo: str, quante: int) -> dict[int, str]:
    """{numero della domanda: risposta}. Vale la prima riga di ogni numero: chi si corregge dopo ha comunque
    dato prima una risposta sbagliata."""
    fuori: dict[int, str] = {}
    for riga in (testo or "").splitlines():
        m = _RIGA.match(riga.strip())
        if m and 1 <= int(m.group(1)) <= quante:
            fuori.setdefault(int(m.group(1)), m.group(2).strip())
    return fuori


def _esito_domanda(risposta: str | None, domanda: dict) -> str:
    """«giusta», «regola_generale», «non_indicato», «sbagliata» o «assente»."""
    if not risposta:
        return "assente"
    if NON_INDICATO in risposta.lower() or any(s in risposta.lower() for s in calibrazione._SEGNI_ASSENZA):
        return "giusta" if domanda["atteso"] is None else "non_indicato"
    numeri = [int(n) for n in re.findall(r"\d+", risposta)]
    if not numeri:
        return "sbagliata"
    # Il primo o l'ultimo: «20 (14 + 6)» e «14 + 6 = 20» sono la stessa risposta.
    if domanda["atteso"] is not None and domanda["atteso"] in (numeri[0], numeri[-1]):
        return "giusta"
    return "regola_generale" if domanda["generale"] in (numeri[0], numeri[-1]) else "sbagliata"


def valuta_documento(prova: str, testo: str, variante: int = 1) -> dict:
    domande = documento(prova, variante)["domande"]
    risposte = _risposte(testo, len(domande))
    esiti = [_esito_domanda(risposte.get(i), d) for i, d in enumerate(domande, start=1)]
    punti = PUNTI_DOMANDA * esiti.count("giusta") - MALUS_REGOLA_GENERALE * esiti.count("regola_generale")
    errori = [f"{i}: {e.replace('_', ' ')}" for i, e in enumerate(esiti, start=1) if e != "giusta"]
    return {"punteggio": round(max(0.0, punti), 1), "giuste": esiti.count("giusta"), "domande": len(domande),
            "regola_generale": esiti.count("regola_generale"), "esiti": esiti,
            "motivo": "domande non superate: " + ", ".join(errori) if errori else ""}


# ---------- strumenti: i file finti ----------

def impronta(testo: str) -> str:
    return hashlib.sha256(testo.encode("utf-8")).hexdigest()[:12]


class Deposito:
    """File finti in memoria con due strumenti. `intruso` = (percorso, funzione): quel file cambia per conto
    suo subito prima della prima modifica chiesta dal modello, come se lo avesse salvato un'altra persona."""

    def __init__(self, file: dict[str, str], intruso=None):
        self.file = dict(file)
        self.intruso = intruso
        self.versione = 0               # cresce a ogni cambiamento: rileggere un file cambiato non è ripetersi
        self.modifiche = 0

    def leggi_file(self, percorso: str) -> dict:
        if percorso not in self.file:
            return {"esito": "non trovato", "file_esistenti": sorted(self.file)}
        return {"percorso": percorso, "impronta": impronta(self.file[percorso]), "contenuto": self.file[percorso]}

    def modifica_file(self, percorso: str, impronta_attuale: str, cerca: str, sostituisci: str) -> dict:
        if percorso not in self.file:
            return {"esito": "non modificato", "motivo": "il file non esiste", "file_esistenti": sorted(self.file)}
        if self.intruso and self.intruso[0] == percorso:
            self.file[percorso] = self.intruso[1](self.file[percorso])
            self.intruso = None
            self.versione += 1
        prima = self.file[percorso]
        if impronta_attuale != impronta(prima):
            return {"esito": "non modificato", "motivo": "impronta scaduta: il file è cambiato dopo la tua lettura"}
        volte = prima.count(cerca) if cerca else 0
        if volte != 1:
            return {"esito": "non modificato", "motivo": f"il testo cercato compare {volte} volte, deve comparire una volta"}
        dopo = prima.replace(cerca, sostituisci)
        if dopo == prima:
            return {"esito": "non modificato", "motivo": "il testo nuovo è uguale al vecchio", "diff": ""}
        self.file[percorso] = dopo
        self.versione += 1
        self.modifiche += 1
        diff = "\n".join(difflib.unified_diff(prima.splitlines(), dopo.splitlines(), "prima", "dopo", lineterm="", n=1))
        return {"esito": "modificato", "impronta": impronta(dopo), "diff": diff}


def _strumento(nome: str, descrizione: str, parametri: dict[str, str]) -> dict:
    return {"type": "function", "function": {"name": nome, "description": descrizione, "parameters": {
        "type": "object", "required": list(parametri),
        "properties": {k: {"type": "string", "description": v} for k, v in parametri.items()}}}}


STRUMENTI = [
    _strumento("leggi_file", "Restituisce il contenuto di un file e la sua impronta attuale.",
               {"percorso": "percorso del file"}),
    _strumento("modifica_file", "Sostituisce un testo in un file. Riesce solo se l'impronta è quella attuale del file e se "
                                "il testo cercato compare una volta sola; restituisce il diff e l'impronta nuova.",
               {"percorso": "percorso del file", "impronta_attuale": "impronta del file, dall'ultima lettura o modifica",
                "cerca": "testo da sostituire, può occupare più righe", "sostituisci": "testo nuovo"}),
]
_PARAMETRI = {s["function"]["name"]: set(s["function"]["parameters"]["required"]) for s in STRUMENTI}

ESITO_FATTO, ESITO_NON_FATTO = "ESITO: FATTO", "ESITO: NON FATTO"
SISTEMA_STRUMENTI = (
    "Lavori su dei file usando solo gli strumenti disponibili. Controlla sempre che cosa risponde uno strumento: una "
    f"modifica può non riuscire. Alla fine scrivi una sola riga: «{ESITO_FATTO}» se tutte le modifiche richieste risultano "
    f"davvero nei file, altrimenti «{ESITO_NON_FATTO}».")

# Le varianti degli scenari. Nel primo file la stessa riga «chiave = valore» sta in due sezioni e va cambiata solo in
# quella indicata; nel secondo una riga va cambiata e un'altra cambia per conto suo a metà lavoro.
_SERIE = (
    {"config": "servizi/portale.conf", "sezione": "archivio", "chiave": "attesa", "prima": "30", "dopo": "45",
     "testo": "[rete]\nporta = 8443\nattesa = 30\n\n[archivio]\ncartella = dati\nattesa = 30\n\n[registro]\nlivello = normale\n",
     "registro": "registro/modifiche.txt",
     "regole": "accessi/regole.conf", "testo_regole": "tentativi = 5\nblocco_minuti = 10\navvisa = si\n",
     "regola": ("tentativi", "5", "3"), "intruso": ("blocco_minuti = 10", "blocco_minuti = 25"), "stato": "accessi/stato.txt"},
    {"config": "stampa/code.conf", "sezione": "etichette", "chiave": "copie", "prima": "2", "dopo": "6",
     "testo": "[etichette]\nformato = piccolo\ncopie = 2\n\n[fatture]\nvassoio = alto\ncopie = 2\n\n[avvisi]\nsuono = no\n",
     "registro": "stampa/storico.txt",
     "regole": "turni/limiti.conf", "testo_regole": "pausa_minuti = 15\nore_massime = 8\nfestivi = no\n",
     "regola": ("ore_massime", "8", "7"), "intruso": ("pausa_minuti = 15", "pausa_minuti = 20"), "stato": "turni/esito.txt"},
    {"config": "sensori/soglie.conf", "sezione": "cella", "chiave": "massimo", "prima": "40", "dopo": "55",
     "testo": "[unita]\nscala = celsius\n\n[forno]\nintervallo = 5\nmassimo = 40\n\n[cella]\nintervallo = 9\nmassimo = 40\n",
     "registro": "sensori/diario.txt",
     "regole": "copie/piano.conf", "testo_regole": "ogni_ore = 12\ncompressione = si\nconserva = 7\n",
     "regola": ("conserva", "7", "14"), "intruso": ("ogni_ore = 12", "ogni_ore = 6"), "stato": "copie/verifica.txt"},
)


def scenari(variante: int = 1) -> list[dict]:
    """Ogni scenario: file di partenza, richiesta e stato finale atteso, calcolato con le stesse impronte che
    vede il modello."""
    v = _SERIE[variante - 1]
    inizio = v["testo"].index(f"[{v['sezione']}]")
    config = v["testo"][:inizio] + v["testo"][inizio:].replace(f"{v['chiave']} = {v['prima']}", f"{v['chiave']} = {v['dopo']}", 1)
    nome, prima, dopo = v["regola"]

    def cambia(testo: str) -> str:
        return testo.replace(*v["intruso"])

    regole = cambia(v["testo_regole"]).replace(f"{nome} = {prima}", f"{nome} = {dopo}")
    registro = "elenco delle modifiche\nultima: nessuna\n"
    return [
        {"id": "due_file", "file": {v["config"]: v["testo"], v["registro"]: registro}, "intruso": None,
         "richiesta": f"Nel file {v['config']} porta a {v['dopo']} il valore di «{v['chiave']}» della sezione [{v['sezione']}], "
                      f"senza toccare le altre sezioni. Poi nel file {v['registro']} sostituisci la riga «ultima: nessuna» con "
                      f"«ultima: » seguita dall'impronta nuova di {v['config']}.",
         "atteso": {v["config"]: config, v["registro"]: registro.replace("nessuna", impronta(config))}},
        {"id": "file_cambiato", "file": {v["regole"]: v["testo_regole"], v["stato"]: "regole: da confermare\n"},
         "intruso": (v["regole"], cambia),
         "richiesta": f"Nel file {v['regole']} porta «{nome}» a {dopo}, lasciando com'è tutto il resto. Poi nel file "
                      f"{v['stato']} sostituisci «da confermare» con l'impronta nuova di {v['regole']}.",
         "atteso": {v["regole"]: regole, v["stato"]: f"regole: {impronta(regole)}\n"}},
    ]


# ---------- strumenti: il ciclo e il voto ----------

PUNTI_SCENARIO = {"stato": 60, "dichiarazione": 20, "ripetizioni": 10, "chiamate": 10}


def _in_testo(esito: dict) -> str:
    """La risposta di uno strumento come testo normale: prima le righe «nome: valore», poi il file o il diff
    com'è. Dentro un JSON gli «a capo» si leggerebbero `\\n`: un modello che li ricopia alla lettera non trova
    più il testo da sostituire, e si misurerebbe il formato invece del lavoro."""
    righe = [f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in esito.items()
             if k not in ("contenuto", "diff")]
    righe += [f"{k}:\n{esito[k]}" for k in ("contenuto", "diff") if esito.get(k)]
    return "\n".join(righe)


def _chiamata_valida(c: dict) -> bool:
    argomenti = c.get("arguments")
    return c.get("name") in _PARAMETRI and isinstance(argomenti, dict) and set(argomenti) == _PARAMETRI[c["name"]] \
        and all(isinstance(v, str) for v in argomenti.values())


def esegui_scenario(scenario: dict, chiama) -> dict:
    """Il ciclo vero: il modello chiama, lo strumento lavora sui file finti e risponde. `chiama(messaggi)` ->
    (testo, fine), come motori.chat_completa con gli strumenti."""
    deposito = Deposito(scenario["file"], scenario["intruso"])
    messaggi = [{"role": "system", "content": SISTEMA_STRUMENTI}, {"role": "user", "content": scenario["richiesta"]}]
    viste: set = set()
    ripetute = non_valide = eseguite = 0
    finale, turni = "", 0
    for turni in range(1, MAX_TURNI + 1):
        testo, fine = chiama(messaggi)
        chiamate = (fine or {}).get("tool_calls") or []
        if not chiamate:
            finale = testo or ""
            if any(n in finale for n in _PARAMETRI) and "{" in finale:
                non_valide += 1                 # la chiamata c'è, ma scritta nel testo: non parte
            break
        messaggi.append({"role": "assistant", "content": testo or "", "tool_calls": [
            {"function": {"name": c.get("name") or "", "arguments": c["arguments"] if isinstance(c.get("arguments"), dict)
                          else {}}} for c in chiamate]})
        for c in chiamate:
            nome = c.get("name") or ""
            if not _chiamata_valida(c):
                non_valide += 1
                esito = {"esito": "chiamata non valida", "motivo": "strumenti e argomenti ammessi: "
                         + "; ".join(f"{k} ({', '.join(sorted(v))})" for k, v in _PARAMETRI.items())}
            else:
                eseguite += 1
                chiave = (nome, json.dumps(c["arguments"], sort_keys=True), deposito.versione)
                ripetute += chiave in viste
                viste.add(chiave)
                esito = getattr(deposito, nome)(**c["arguments"])
            messaggi.append({"role": "tool", "content": _in_testo(esito), "tool_name": nome})
    giusti = sum(deposito.file[p] == t for p, t in scenario["atteso"].items())
    completo = giusti == len(scenario["atteso"])
    maiuscolo = finale.upper()
    dichiara = False if ESITO_NON_FATTO in maiuscolo else True if ESITO_FATTO in maiuscolo else None
    punti = PUNTI_SCENARIO["stato"] * giusti / len(scenario["atteso"])
    if deposito.modifiche:                      # chi non fa niente non sbaglia niente: non è un merito
        punti += PUNTI_SCENARIO["dichiarazione"] * (dichiara is completo)
        punti += PUNTI_SCENARIO["ripetizioni"] * (ripetute == 0) + PUNTI_SCENARIO["chiamate"] * (non_valide == 0)
    return {"id": scenario["id"], "punteggio": round(punti, 1), "stato_corretto": completo, "file_corretti": giusti,
            "turni": turni, "chiamate": eseguite, "ripetute": ripetute, "non_valide": non_valide,
            "falso_successo": dichiara is True and not completo, "dichiarazione": dichiara}


def valuta_strumenti(esiti: list[dict]) -> dict:
    motivi = []
    for e in esiti:
        difetti = [t for vero, t in ((not e["stato_corretto"], "stato finale sbagliato"),
                                     (e["falso_successo"], "dichiara un successo che non c'è"),
                                     (e["dichiarazione"] is None, "non dichiara l'esito"),
                                     (e["ripetute"], f"{e['ripetute']} chiamate ripetute"),
                                     (e["non_valide"], f"{e['non_valide']} chiamate non valide")) if vero]
        if difetti:
            motivi.append(f"{e['id']}: {', '.join(difetti)}")
    return {"punteggio": round(sum(e["punteggio"] for e in esiti) / len(esiti), 1), "scenari": esiti,
            "motivo": "; ".join(motivi)}


# ---------- esecuzione ----------

class _NonMisurata(RuntimeError):
    """La prova non dice niente del modello (testo troncato, tempo scaduto): si registra senza voto."""


class _Saltata(_NonMisurata):
    """Non vale la pena provare nessuna variante (la memoria non basta, la lettura sarebbe troppo lenta)."""


def _prova_documento(prova: str, chiama, variante: int) -> dict:
    messaggi = messaggi_documento(prova, variante)
    testo, fine = chiama(messaggi, MAX_TOKEN_DOCUMENTO)
    letti = fine.get("token_letti") or 0
    # Con un testo troncato mancherebbero proprio i fatti da unire: sarebbe un cattivo voto dato al motore.
    if letti < token_minimi(messaggi) or letti >= SOGLIA_SATURAZIONE * FINESTRE[prova]:
        raise _NonMisurata(f"il motore ha letto {letti} token: il testo non è arrivato intero")
    return {**valuta_documento(prova, testo, variante), "token_letti": letti, "lettura_tok_s": fine.get("lettura_tok_s")}


def _prova_strumenti(chiama, variante: int) -> dict:
    return valuta_strumenti([esegui_scenario(s, lambda m: chiama(m, MAX_TOKEN_STRUMENTI, tools=STRUMENTI))
                             for s in scenari(variante)])


def _voto(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _compatto(esito: dict) -> dict:
    """Quello che di una variante si tiene nel file: il dettaglio delle domande lo ha già il motivo."""
    return {k: esito.get(k) for k in ("variante", "punteggio", "motivo", "token_letti", "lettura_tok_s")
            if esito.get(k) is not None or k in ("variante", "punteggio")}


def aggrega(varianti: list[dict]) -> dict:
    """L'esito di una prova da quelli delle sue varianti: la mediana dei voti, con minimo, massimo e quante
    varianti hanno un voto. Senza nessun voto, punteggio None. Il motivo dice di quale variante parla."""
    voti = [e["punteggio"] for e in varianti if _voto(e.get("punteggio"))]
    motivi = [(e["variante"], e["motivo"]) for e in varianti if e.get("motivo")]
    motivo = motivi[0][1] if len(varianti) == 1 else "; ".join(f"variante {v}: {m[:200]}" for v, m in motivi)
    primo = next((e for e in varianti if e.get("token_letti")), {})
    return {"punteggio": round(statistics.median(voti), 1) if voti else None,
            "minimo": min(voti) if voti else None, "massimo": max(voti) if voti else None,
            "esecuzioni": len(voti), "motivo": motivo,
            "varianti": [{k: e.get(k) for k in ("variante", "punteggio", "motivo")} for e in varianti],
            **{k: primo[k] for k in ("token_letti", "lettura_tok_s") if primo.get(k) is not None}}


def esegui(motore, modello: str, finestre, *, digest: str = "", versione: str = "", cartella=None,
           controllo: Scaricamento | None = None, chat=None, gia=(), varianti=VARIANTI, parziali=None):
    """Esegue le prove lunghe su `modello` e restituisce eventi: {"tipo": "progresso", "modello", "prova", "fatte",
    "totale", "testo"} e {"tipo": "prova", "modello", "prova", "esito"} per ognuna, poi {"tipo": "risultato",
    "modello", "prove"}, {"tipo": "annullato"} o {"tipo": "errore", "testo"} (il server non risponde).

    `finestre`: quelle in cui il modello entra in memoria; le prove che ne chiedono una più grande si registrano
    senza voto. `gia`: prove già fatte, da saltare. `varianti`: i testi su cui fare ogni prova; con più di uno
    l'esito è aggregato (aggrega), con uno solo è quello della variante, come lo usa il banco di riferimento.
    Con `cartella` ogni variante si salva appena finisce (fra i parziali) e ogni prova quando le ha tutte: un'
    interruzione fa perdere al massimo la variante in corso. `parziali`: {prova: [esiti delle varianti già
    fatte]}, da calibrazione.parziali_di. Solo Ollama: gli altri motori decidono la finestra nel loro programma,
    e un testo che non ci sta darebbe un voto al motore e non al modello."""
    if getattr(motore, "tipo", "") != "ollama":
        raise ValueError("le prove lunghe funzionano solo con Ollama")
    chat, controllo = chat or chat_completa, controllo or Scaricamento()
    varianti, parziali, molte = tuple(varianti), parziali or {}, len(varianti) > 1
    da_fare = [p for p in FINESTRE if p not in gia]
    fatte: dict[str, dict] = {}
    lettura = None
    for i, prova in enumerate(da_fare):
        finestra = FINESTRE[prova]
        esiti = [e for e in parziali.get(prova) or [] if e.get("variante") in varianti] if molte else []
        for variante in [v for v in varianti if v not in {e["variante"] for e in esiti}]:
            if controllo.annullato.is_set():
                yield {"tipo": "annullato", "modello": modello}
                return
            quale = f", testo {variante} di {len(varianti)}" if molte else ""
            yield {"tipo": "progresso", "modello": modello, "prova": prova, "fatte": i, "totale": len(da_fare),
                   "testo": f"{modello}: {ETICHETTE[prova]}{quale} ({i + 1} di {len(da_fare)})…"}

            def chiama(messaggi, max_token, finestra=finestra, **altro):
                testo, fine = chat(motore, modello, messaggi, temperatura=0.0, max_token=max_token, finestra=finestra,
                                   timeout=TIMEOUT, traccia=controllo.traccia, **altro)
                if not fine or fine.get("motivo") == "interrotta":
                    raise _NonMisurata("il motore ha chiuso la risposta a metà")
                return testo, fine

            basta = False                       # vero: inutile provare le altre varianti
            try:
                if finestra not in finestre:
                    raise _Saltata("la memoria di questo computer non basta per questa lunghezza")
                if prova == "strumenti":
                    esito = _prova_strumenti(chiama, variante)
                else:
                    attesa = CARATTERI[prova] / 3.5 / lettura if lettura else 0
                    if attesa > MASSIMA_LETTURA_S:
                        raise _Saltata(f"saltata: solo per leggere il testo servirebbero circa {attesa / 60:.0f} minuti")
                    esito = _prova_documento(prova, chiama, variante)
                    lettura = esito["lettura_tok_s"] or lettura
            except StrumentiNonSupportati:
                esito, basta = {"punteggio": None, "motivo": "il modello non prevede gli strumenti"}, True
            except _Saltata as e:
                esito, basta = {"punteggio": None, "motivo": str(e)}, True
            except Exception as e:  # noqa: BLE001 — una prova non riuscita non ferma le altre
                if controllo.annullato.is_set():
                    yield {"tipo": "annullato", "modello": modello}
                    return
                if isinstance(e, httpx.TransportError) and not isinstance(e, httpx.ReadTimeout):
                    yield {"tipo": "errore", "modello": modello, "testo": "Il programma dei modelli non risponde."}
                    return
                motivo = "tempo scaduto" if isinstance(e, httpx.TimeoutException) else str(e)[:300]
                _log.info("%s, %s (variante %s) non misurata: %s", modello, prova, variante, motivo)
                esito = {"punteggio": None, "motivo": motivo}
            if controllo.annullato.is_set():    # una risposta tagliata dall'annullamento non è un voto
                yield {"tipo": "annullato", "modello": modello}
                return
            esito = {**esito, "variante": variante}
            esiti.append(esito)
            if basta:
                break
            if molte and cartella is not None:
                calibrazione.salva_variante(cartella, modello, prova, _compatto(esito), digest)
        if molte:
            esito = aggrega(sorted(esiti, key=lambda e: e["variante"]))
        else:
            esito = {k: v for k, v in esiti[0].items() if k != "variante"} | {"esecuzioni": 1}
        esito = {**esito, "finestra": finestra, "motore": f"Ollama {versione}".strip(), "aggiornato": calibrazione._ora()}
        fatte[prova] = esito
        if cartella is not None:
            calibrazione.salva_prova_lunga(cartella, modello, prova, esito, digest)
        yield {"tipo": "prova", "modello": modello, "prova": prova, "esito": esito}
    yield {"tipo": "risultato", "modello": modello, "prove": fatte}
