"""
Regia 2.1 — lettura intera e due verifiche mirate (ciclo di ricerca 003).

Il ciclo 002 ha confuso due cose: i passi piccoli e la lettura a frammenti.
La regia 1.x dava a ogni passo 30 frasi scelte da BM25. Così anche Opus scendeva
dall'83% al 59% di affermazioni sostenute, e tutti i rapporti avevano protezioni
negate (C2) ed eventi fuori confine (C4). La 2.0 tiene i passi piccoli e cambia
il resto:

1. **Pagine selezionate e ripulite.** Ogni chiamata comincia con lo stesso
   prefisso: prompt di sistema, pagine con le frasi numerate, richiesta,
   estratto della metodologia. Il passo arriva solo in fondo. Il prefisso
   identico fa sì che il backend riusi la cache: misurato l'11/11 su gemma 26B
   (LM Studio, 1 slot) e il 17/11 su Ollama (24.306 token su 24.817 dalla
   cache). Sul Mac, con la cache dei prompt su disco spenta, LM Studio non
   riusa niente (16/11).
2. **Scheda delle protezioni** per elemento: una chiamata dedicata solo a
   trovare controlli, verifiche, soglie e reazioni documentate. Le chiamate
   successive la ricevono.
3. **Verifica delle assenze.** Ogni riga o sezione che dice che qualcosa manca
   passa da una chiamata che le mette davanti le frasi più vicine di tutto il
   corpus: o l'assenza regge, o il testo si corregge. Attacca C2.
4. **Verifica del confine.** Il passo dell'ambito estrae anche le esclusioni
   della richiesta. Gli eventi di ogni elemento passano poi da una chiamata
   che li confronta con quelle esclusioni, e quelli fuori confine si
   scartano. Si chiede da 1 evento in su, non più da 2. Attacca C4.
5. **Robustezza.** Un passo finale che fallisce lascia un segnaposto
   dichiarato invece di buttare via il rapporto.

La 2.1 (17/11) risponde a una revisione critica del ciclo 003
e alle due esecuzioni di sviluppo su a001, che hanno perso per motivi di formato
7 righe su 14 (Mac) e 11 su 14 (PC fisso):

- **Schema per passo** (obiezione 4): il client lo passa al backend (`format`
  di Ollama, `response_format` di LM Studio), così chiavi, tipi ed enum non
  possono essere sbagliati. La CLI di Claude non lo impone; il contratto
  logico resta nel prompt e nel validatore, uguale per tutti.
- **Il «non so» resta visibile** (D15): le stime di scala sono obbligatorie,
  ma la riga dichiara quali non hanno base sufficiente, con assunzioni e dati
  mancanti; il montaggio li mostra accanto alle motivazioni. Il 17/11 il
  modello aveva scritto 26 volte «Not specified» o simili al posto di un valore.
- **Affermazioni di assenza dichiarate** (obiezioni 5-6): righe e sezioni
  elencano le proprie affermazioni di assenza o di limite, ciascuna con
  termini di ricerca in inglese, la lingua del corpus. La regex resta un
  segnale in più, non l'unico accesso. La ricerca è per affermazione, include
  le frasi già citate e la frase prima e dopo ogni risultato. L'esito è
  `smentita`, `sostenuta` o `non_determinabile`. La verifica restituisce solo i
  campi che cambia: il 16 e il 17/11 riscriveva la riga intera e la perdeva
  per chiave mancante (0 riuscite su 9).
- **Stato del rapporto** (obiezione 3): «verificato» solo se nessuna riga è
  persa e ogni controllo è stato eseguito; altrimenti «parziale», con i motivi.
  Il rapporto elenca omissioni e controlli non riusciti. Un budget esaurito
  non butta più via il rapporto: le chiamate si fermano, il resto si monta.

Incremento 2 della 2.1 (18/11), sulle sonde di quel giorno su a001 (ciclo 003 §8):

- **Revisore delle assenze.** Con S39-S40 (il CRC_EXTRA) messe davanti, il
  revisore rispondeva comunque `non_determinabile` (3 su 3): le vedeva, ma con
  tre esiti netti la copertura parziale non aveva posto e la risposta senza
  prove era la più comoda. Ora prima elenca le frasi `pertinenti`, poi sceglie
  fra quattro esiti, compreso `in_parte`; ogni esito porta l'`id`
  dell'affermazione (il modello aveva invertito l'ordine in 6 prove su 6), e le
  frasi vicine sono un insieme solo, in ordine di corpus: divise per
  affermazione, finivano attribuite a quella sotto cui comparivano. Nessuna
  regola obbliga a un esito quando ci sono frasi pertinenti: in sonda spingeva
  a `sostenuta` senza prove.
- **Le frasi della scheda delle protezioni** entrano fra quelle del revisore.
  Il recupero denso è rinviato: il guasto misurato era il giudizio, non il
  recupero, e i termini in inglese con i nomi tecnici portano già S39-S40 al
  rango 3 di BM25 per una delle due affermazioni sull'integrità.
- **Scheda strutturata** (obiezione 13): tipo, condizioni, azione, limiti
  documentati e limiti ipotizzati; cerca anche i meccanismi del collegamento e
  dei dati, non solo i failsafe.
- **Confine sulle righe complete** (obiezione 7): dopo le righe, non sugli
  eventi; esiti `dentro`, `fuori`, `incerto`. Un elemento può non avere eventi
  sostenuti: è un risultato, e il rapporto lo dice.

Tetto delle pagine: misurato l'11/11 sul Mac (24 GB) con gemma 26B caricata a
65.536 token, 41.629 token di prompt reggono e 47.658 esauriscono la memoria
della GPU (dopo, il backend va ricaricato). Il prefisso resta quindi entro
`TETTO_PAGINE_TOKEN`, lasciando posto al passo e alla risposta. Se il corpus
non ci sta, si scelgono le pagine più pertinenti agli elementi dell'ambito,
sempre le stesse per tutto il rapporto, così la cache vale per tutti i passi.
"""
import json
import re
from collections import Counter

from lexical import BM25, tokenize
from regia.pagine import rendi
from regia.rischio import FONTI_D2, MAX_CORREZIONI, RIF, RILEVANZA, SCALA, ErroreRegia, Regia, simili

VERSIONE = "2.1"
# 165.000 caratteri di a003 grezzo = 41.629 token di gemma (misurato 11/11).
CARATTERI_PER_TOKEN = 3.9
TETTO_PAGINE_TOKEN = 30_000
BUDGET = {"chiamate": 160, "token_in": 7_000_000, "secondi": 5400}
MAX_PROTEZIONI = 12
VICINE_PER_AFFERMAZIONE = 4
MAX_VICINE = 40
MAX_DALLA_SCHEDA = 24
CAMPI_SCALA = ("capability", "intent", "targeting", "likelihood_initiation", "severity", "likelihood_success", "impact")
# «[S3raggiunti]» (a001, 17/11): un numero attaccato a una parola sfugge a RIF e
# finisce nel rapporto come testo.
RIF_ATTACCATO = re.compile(r"\bS\d+[^\W\d_]")
ESITI_ASSENZA = ("smentita", "in_parte", "sostenuta", "non_determinabile")
ESITI_CONFINE = ("dentro", "fuori", "incerto")
# Generici per i tre compiti del banco A (collegamenti, persistenza, percezione).
TIPI_PROTEZIONE = ("integrità di messaggi o dati", "identità o autenticazione della fonte", "abbinamento o binding",
                   "filtro o validazione degli ingressi", "coerenza o qualità delle misure", "ridondanza o selezione",
                   "rilevamento di guasti o perdite", "failsafe o reazione", "protezione dell'accesso",
                   "limite d'uso dichiarato", "altro")

# Affermazioni di assenza o di limite: è qui che nasce C2. È solo un segnale in
# più: le affermazioni le dichiara il modello. Falsi negativi trovati dalla revisione del
# 16/11 («non dispone di», «si affida soltanto a», «unico controllo», «non è
# stato documentato») e il 17/11 («non specifica»).
ASSENZA = re.compile(
    r"non\s+(?:è\s+|sono\s+|viene\s+|vengono\s+|risulta(?:no)?\s+)?(?:stat[oaie]\s+)?(?:document|descritt|specific|"
    r"menzionat|previst|indicat|dichiarat|esplicitat)|"
    r"non\s+(?:dispone|implementa|prevede|supporta|offre|fornisce|include|verifica|autentica|cifra)|"
    r"assen[tz]|nessun[oa]?\s|mancanz|manca(?:no)?\s|privo\s+di|priva\s+di|"
    r"senza\s+(?:alcun|controll|verific|autenticaz|protezion|rilevament|validaz)|solo\s+(?:a\s+posteriori|cambiament)|"
    r"(?:si\s+affida|si\s+basa)\s+(?:solo|soltanto|unicamente)|soltanto|unicamente|esclusivamente|"
    r"\bunic[oa]\s+(?:controllo|protezione|meccanismo|difesa|verifica)|"
    r"not\s+documented|no\s+(?:mechanism|check|protection)|lack\s+of|absence", re.I)

SISTEMA = f"""Sei un analista di sicurezza che applica la NIST SP 800-30 Rev. 1.
Ricevi le pagine della documentazione: leggile per intero, non solo le parti più vicine alla domanda del passo.
- FATTI sul sistema: solo dalle pagine, citando le frasi per numero (S12). Prima di dire che una protezione, un
  controllo, una verifica o una reazione manca, cercala in tutte le pagine: spesso è descritta in un'altra pagina
  o in un'altra sezione. Se è descritta in parte, di' che cosa copre e che cosa no. Se non la trovi, scrivi che
  non è descritta nelle pagine esaminate, non che il sistema ne è privo. Una descrizione di come funziona il
  sistema non è, da sola, la prova di una vulnerabilità.
- CONFINE: valuta solo ciò che la richiesta include. Ciò che la richiesta esclude non si attacca, nemmeno come
  passo intermedio di un evento, e non entra nelle conseguenze.
- STIME della metodologia (capacità, intento, probabilità, impatto...): sono il tuo giudizio di analista, come
  prevede la NIST. Non sono scritte nella documentazione e vanno SEMPRE date con un valore della scala. Quando
  documentazione e richiesta non danno una base sufficiente, il valore è un'ipotesi di lavoro: lo dichiari nei
  campi appositi, con le assunzioni e i dati che mancano.
- Le regole di formato della richiesta (citazioni [fonte: ...], titoli, tabella) le applica il sistema: tu citi
  solo per numero (S12) e non scrivi titoli né tabelle.
Tipi di fonte di minaccia (Table D-2): {FONTI_D2}.
Rispondi SOLO con un oggetto JSON valido, senza testo prima o dopo."""


# ---------- schemi JSON dei passi ----------

def _ogg(**proprieta):
    return {"type": "object", "properties": proprieta, "required": list(proprieta), "additionalProperties": False}


def _elenco(voce, minimo=None, massimo=None):
    s = {"type": "array", "items": voce}
    if minimo is not None:
        s["minItems"] = minimo
    if massimo is not None:
        s["maxItems"] = massimo
    return s


_TESTO = {"type": "string"}
_SCALA = {"type": "string", "enum": SCALA}
_AFFERMAZIONI = _elenco(_ogg(affermazione=_TESTO, termini=_TESTO))
SCHEMA_AMBITO = _ogg(elementi=_elenco(_TESTO, 2, 12), esclusi=_elenco(_TESTO))
SCHEMA_PROTEZIONI = _ogg(protezioni=_elenco(_ogg(
    nome=_TESTO, tipo={"type": "string", "enum": list(TIPI_PROTEZIONE)}, condizioni=_TESTO, azione=_TESTO,
    limiti_documentati=_TESTO, limiti_ipotizzati=_TESTO), massimo=MAX_PROTEZIONI))
CAMPI_SCHEDA_CITATI = ("condizioni", "azione", "limiti_documentati")
SCHEMA_RIGA = _ogg(threat_sources=_TESTO, capability=_SCALA, intent=_SCALA, targeting=_SCALA,
                   relevance={"type": "string", "enum": RILEVANZA}, likelihood_initiation=_SCALA,
                   vulnerabilita=_TESTO, severity=_SCALA, likelihood_success=_SCALA, impact=_SCALA,
                   motivazione=_TESTO, stime_senza_base=_elenco({"type": "string", "enum": list(CAMPI_SCALA)}),
                   assunzioni=_TESTO, dati_mancanti=_elenco(_TESTO), affermazioni_assenza=_AFFERMAZIONI)
SCHEMA_SEZIONE = _ogg(testo=_TESTO, affermazioni_assenza=_AFFERMAZIONI)
SCHEMA_DA_FORNIRE = _ogg(mancanti=_elenco(_TESTO, 3, 20))


def _parole(nome):
    """Le parole che `simili` confronta: due nomi con le stesse parole sono lo stesso nome."""
    return set(re.findall(r"[a-zà-ù0-9]{3,}", nome.lower()))


def schema_eventi(massimo):
    return _ogg(eventi=_elenco(_ogg(nome=_TESTO, superficie=_TESTO, perche=_TESTO), 0, massimo))


def _ids(prefisso, n):
    return {"type": "string", "enum": [f"{prefisso}{i}" for i in range(1, n + 1)]}


def schema_confine(n):
    return _ogg(verdetti=_elenco(_ogg(id=_ids("R", n), esito={"type": "string", "enum": list(ESITI_CONFINE)},
                                      clausola=_TESTO, perche=_TESTO), n, n))


def schema_verifica(n, riga):
    esiti = _elenco(_ogg(id=_ids("A", n), pertinenti=_TESTO, esito={"type": "string", "enum": list(ESITI_ASSENZA)},
                         prove=_TESTO, nota=_TESTO), n, n)
    if not riga:
        return _ogg(esiti=esiti, testo=_TESTO)
    cambiati = _elenco(_ogg(campo={"type": "string", "enum": list(CAMPI_SCALA)}, valore=_SCALA))
    return _ogg(esiti=esiti, vulnerabilita=_TESTO, motivazione=_TESTO, valori_cambiati=cambiati)


_CONSEGNA_AFFERMAZIONI = """- 'affermazioni_assenza': ogni affermazione del tuo testo che dice che qualcosa manca, non è descritto, è
  limitato, o che il sistema si affida solo a qualcosa. Per ognuna, in 'termini', 4-10 parole chiave in inglese, come
  le userebbe la documentazione, compresi i nomi tecnici con cui potrebbe chiamare la protezione o il controllo che
  dici mancare (per esempio checksum, CRC, signing, timeout, failsafe). Lista vuota se non ce ne sono."""


def frasi_di_assenza(testo):
    """Le frasi del testo che affermano un'assenza o un limite."""
    pezzi = re.split(r"(?<=[.;])\s+", testo or "")
    return [p.strip() for p in pezzi if ASSENZA.search(p)]


def _lista_di_testi(o, chiave):
    v = o.get(chiave) or []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError(f"'{chiave}' è una lista di testi")
    return v


def _per_id(voci, prefisso, n, cosa):
    """Le voci di un verdetto riordinate per 'id' (A1..An, R1..Rn): l'ordine
    della risposta non conta, conta che ogni id ci sia una volta sola."""
    attesi = [f"{prefisso}{i}" for i in range(1, n + 1)]
    if not isinstance(voci, list) or not all(isinstance(v, dict) for v in voci):
        raise ValueError(f"'{cosa}' è una lista di oggetti, uno per id: {', '.join(attesi)}")
    if sorted(str(v.get("id")) for v in voci) != sorted(attesi):
        raise ValueError(f"'{cosa}' deve avere esattamente {n} voci, una per id: {', '.join(attesi)}")
    per_id = {v["id"]: v for v in voci}
    return [per_id[i] for i in attesi]


def _affermazioni_dichiarate(o):
    v = o.get("affermazioni_assenza") or []
    if not isinstance(v, list) or not all(isinstance(a, dict) and isinstance(a.get("affermazione"), str) for a in v):
        raise ValueError("'affermazioni_assenza' è una lista di oggetti {\"affermazione\": \"...\", \"termini\": \"...\"}")
    return [{"affermazione": a["affermazione"].strip(), "termini": str(a.get("termini") or "").strip()}
            for a in v if a["affermazione"].strip()]


class RegiaIntera(Regia):
    SISTEMA = SISTEMA
    VERSIONE = VERSIONE

    def __init__(self, chiama, groundtruth, richiesta, estratto_metodologia, metodologia, *, num_ctx=None,
                 budget=None):
        super().__init__(chiama, groundtruth, richiesta, estratto_metodologia, metodologia)
        self.num_ctx = num_ctx
        # Il banco A usa BUDGET così com'è (confrontabilità). Verice può alzare solo i
        # secondi: su CPU (fascia T1) il 26B-A4B ha esaurito 5400 s a 53 chiamate con le
        # righe già fatte (misura del 5/12/2026).
        self.budget = {**BUDGET, **(budget or {})}
        self.pagine = rendi(groundtruth, self.frasi)
        self.file = list(groundtruth)
        self.indice_file = BM25([tokenize(f"{f} {self.pagine[f][0]}") for f in self.file])
        self.posizione = {f.id: i for i, f in enumerate(self.frasi)}
        self.scelti = None
        self.visibili = set()
        self.controlli_sezioni = {}
        self.righe_fallite = []
        self.diario = {"protezioni": {}, "protezioni_scartate": [], "fuori_confine": [], "senza_eventi": [],
                       "eventi_doppi": [], "eventi_qualificati": [], "assenze": [], "passi_falliti": [],
                       "pagine": None, "budget": None, "ingresso_max_token_stimati": 0}

    # ---------- budget e prefisso ----------

    def _controlla_budget(self):
        sp = self.speso()
        for k, limite in self.budget.items():
            if sp[k] >= limite:
                raise ErroreRegia(f"budget superato: {k} {sp[k]} ≥ {limite}")

    @staticmethod
    def stima_token(testo):
        return round(len(testo) / CARATTERI_PER_TOKEN)

    @property
    def tetto_pagine_token(self):
        if isinstance(self.num_ctx, int) and self.num_ctx > 0:
            return min(TETTO_PAGINE_TOKEN, max(8_000, int(self.num_ctx) - 10_000))
        return TETTO_PAGINE_TOKEN

    def scegli_pagine(self, query):
        """Tutte le pagine se stanno nel tetto; altrimenti le più pertinenti alla
        query, nell'ordine originale. Una pagina più grande del tetto si salta."""
        tetto = self.tetto_pagine_token
        stime = {f: self.stima_token(self.pagine[f][0]) for f in self.file}
        if sum(stime.values()) <= tetto:
            scelti = set(self.file)
        else:
            scelti, tot = set(), 0
            for i, _ in self.indice_file.top(query, len(self.file)):
                f = self.file[i]
                if tot + stime[f] <= tetto:
                    scelti.add(f)
                    tot += stime[f]
        self.scelti = [f for f in self.file if f in scelti]
        self.visibili = set().union(*(self.pagine[f][1] for f in self.scelti)) if self.scelti else set()
        self.diario["pagine"] = {"scelte": self.scelti, "escluse": [f for f in self.file if f not in scelti],
                                 "token_stimati": sum(stime[f] for f in self.scelti),
                                 "tetto_pagine_token": tetto,
                                 "frasi_visibili": len(self.visibili)}
        return self.scelti

    def prefisso(self):
        """Uguale per tutte le chiamate dopo l'ambito: è ciò che rende la cache utile."""
        pagine = "\n\n".join(f"=== FILE: {f} ===\n{self.pagine[f][0]}" for f in self.scelti)
        return (f"# Documentazione (pagine selezionate e ripulite; le frasi citabili hanno davanti il loro numero, "
                f"per esempio [S12])\n\n"
                f"{pagine}\n\n# Richiesta di chi commissiona la valutazione\n\n{self.richiesta}\n\n"
                f"# Estratto della metodologia\n\n{self.estratto}\n\n# Passo corrente\n\n")

    def _passo(self, fase, utente, valida, schema=None, con_pagine=True):
        # Un guasto del backend (HTTP 400 dopo una memoria GPU esaurita, rete,
        # timeout; RuntimeError dalla CLI di claude) diventa ErroreRegia: così i
        # passi prudenti lasciano il segnaposto e le righe già fatte restano. Il
        # 16/11 un OOM di Metal alla chiamata 82 di a001 ha buttato via 80 minuti
        # di righe perché l'HTTPError attraversava _prudente.
        testo = (self.prefisso() if con_pagine else "") + utente
        self.diario["ingresso_max_token_stimati"] = max(self.diario["ingresso_max_token_stimati"],
                                                         self.stima_token(self.SISTEMA + testo))
        try:
            return super()._passo(fase, testo, valida, schema)
        except (OSError, RuntimeError) as e:
            raise ErroreRegia(f"{fase}: backend: {e}") from e

    def _prudente(self, fase, funzione, ripiego):
        """Un passo che non deve far perdere il rapporto: se fallisce si registra
        e si usa il ripiego. Anche a budget esaurito: il controllo del budget
        precede ogni chiamata, quindi nessuna chiamata parte e il resto si monta."""
        try:
            return funzione()
        except ErroreRegia as e:
            if str(e).startswith("budget"):
                self.diario["budget"] = str(e)
            self.diario["passi_falliti"].append({"fase": fase, "errore": str(e)[:400]})
            return ripiego

    def _riferimenti(self, testo, ammesse, campo, minimo=0):
        m = RIF_ATTACCATO.search(testo or "")
        if m:
            raise ValueError(f"{campo}: il riferimento {m.group(0)!r} è attaccato a una parola: scrivi il numero da solo, "
                             "per esempio (S12), separato dal testo")
        return super()._riferimenti(testo, ammesse, campo, minimo)

    # ---------- passi ----------

    def ambito_ed_esclusioni(self):
        lo, hi = 2, 12

        def valida(o):
            el, es = o["elementi"], o["esclusi"]
            if not (lo <= len(el) <= hi) or not all(isinstance(e, str) and len(e.strip()) >= 2 for e in el):
                raise ValueError(f"'elementi' deve essere una lista di {lo}-{hi} descrizioni testuali")
            if not isinstance(es, list) or not all(isinstance(e, str) and len(e.strip()) >= 2 for e in es):
                raise ValueError("'esclusi' deve essere una lista di descrizioni testuali (anche vuota)")
            return el, es
        return self._passo("ambito", f"""{self.richiesta}

## Passo
Non scrivere ancora il rapporto. Dalla richiesta ricava:
- 'elementi': gli elementi distinti dell'ambito da valutare (collegamenti, interfacce, sensori, flussi o funzioni):
  uno per ciascuno che la richiesta include, nessuno escluso e nessuno fuso con un altro. Nessun elemento che
  raggruppi o riassuma gli altri: ogni elemento è una cosa sola, e i collegamenti che la richiesta elenca
  separatamente restano separati;
- 'esclusi': tutto ciò che la richiesta dichiara fuori dalla valutazione (superfici, componenti, tipi di attacco),
  una voce per ciascuno, con le parole della richiesta.
JSON: {{"elementi": ["..."], "esclusi": ["..."]}}""", valida, SCHEMA_AMBITO, con_pagine=False)

    def protezioni(self, elemento):
        """La scheda strutturata (obiezione 13). Il 17/11 su a001 le schede
        elencavano quasi solo failsafe e nessun meccanismo del collegamento:
        per questo il passo nomina i tipi da cercare."""
        def voce_valida(p):
            if not isinstance(p, dict) or len(str(p.get("nome", "")).strip()) < 2:
                raise ValueError("ogni protezione è un oggetto con un 'nome'")
            if p.get("tipo") not in TIPI_PROTEZIONE:
                raise ValueError(f"'tipo' è uno di: {', '.join(TIPI_PROTEZIONE)}")
            self._riferimenti(p.get("azione", ""), self.visibili, "azione", 1)
            self._riferimenti(p.get("condizioni", ""), self.visibili, "condizioni")
            if p.get("limiti_documentati", "").strip():
                self._riferimenti(p["limiti_documentati"], self.visibili, "limiti_documentati", 1)
            # Citazioni ammesse: l'etichetta «ipotizzati, non documentati» le
            # tiene distinte. Il 18/11 il rifiuto ha fatto perdere una scheda.
            self._riferimenti(p.get("limiti_ipotizzati", ""), self.visibili, "limiti_ipotizzati")

        tentativi = [0]

        def valida(o):
            # All'ultimo tentativo le voci non valide si scartano e si registrano,
            # la scheda resta: il 18/11 su a002 due schede su 12 si sono perse per
            # voci senza citazione nell'azione.
            tentativi[0] += 1
            pr = o["protezioni"]
            if not isinstance(pr, list) or len(pr) > MAX_PROTEZIONI:
                raise ValueError(f"'protezioni' deve essere una lista di al massimo {MAX_PROTEZIONI} voci")
            tenute = []
            for p in pr:
                try:
                    voce_valida(p)
                    tenute.append(p)
                except ValueError as e:
                    if tentativi[0] <= MAX_CORREZIONI:
                        raise
                    self.diario["protezioni_scartate"].append({"elemento": elemento, "voce": str(p)[:200],
                                                               "errore": str(e)[:200]})
            return tenute
        return self._passo(f"protezioni:{elemento[:40]}", f"""Elemento dell'ambito: {elemento}

Non valutare ancora i rischi. Cerca in TUTTE le pagine le protezioni documentate che riguardano questo elemento, di
ogni tipo: meccanismi del collegamento o dei dati (controlli di integrità come CRC o checksum, identità del mittente,
abbinamento o binding, filtri su messaggi, sorgenti o valori accettati, timeout), controlli di coerenza o di qualità
e soglie sulle misure, ridondanze e selezione, rilevamento di guasti o perdite, failsafe e reazioni del sistema,
protezioni dell'accesso, limiti d'uso dichiarati. Conta anche un meccanismo nato per un altro scopo (compatibilità,
affidabilità) se scarta o segnala dati sbagliati. Per ognuna:
- 'tipo': uno di {', '.join(TIPI_PROTEZIONE)};
- 'condizioni': quando agisce (S..);
- 'azione': che cosa fa (S..), almeno una frase citata;
- 'limiti_documentati': che cosa le pagine dicono che non copre (S..), vuoto se non lo dicono;
- 'limiti_ipotizzati': che cosa secondo te potrebbe non coprire (è un'ipotesi), vuoto se nulla.
Se non ne trovi, restituisci una lista vuota.
JSON: {{"protezioni": [{{"nome": "...", "tipo": "...", "condizioni": "... (S12)", "azione": "... (S40)",
"limiti_documentati": "", "limiti_ipotizzati": "..."}}]}}""", valida, SCHEMA_PROTEZIONI)

    def eventi(self, elemento, gia=(), n_elementi=4, protezioni=(), esclusi=()):
        _, hi = self.eventi_per_elemento(n_elementi)

        tentativi = [0]

        def valida(o):
            tentativi[0] += 1
            ev = o["eventi"]
            if not isinstance(ev, list) or not all(isinstance(e, dict) for e in ev):
                raise ValueError("'eventi' è una lista di oggetti (vuota se nessun evento è plausibile)")
            if len(ev) > hi:
                raise ValueError(f"servono al massimo {hi} eventi")
            nomi, tenuti, doppi = list(gia), [], []
            ultimo = tentativi[0] > MAX_CORREZIONI
            for e in ev:
                if len(e["nome"]) < 10:
                    raise ValueError("ogni evento ha un 'nome' descrittivo")
                if len(e.get("superficie", "")) < 4:
                    raise ValueError("ogni evento dichiara la 'superficie': su che cosa agisce l'avversario")
                self._riferimenti(e.get("perche", ""), self.visibili, "perche", 1)
                doppio = next((n for n in nomi if simili(e["nome"], n)), None)
                if doppio and ultimo and doppio in gia and _parole(e["nome"]) != _parole(doppio):
                    # Ciclo 005 (6/12): e4b dà nomi quasi uguali a eventi diversi su elementi
                    # diversi («… via MAVLink su Ethernet» contro «… via radio») e il filtro ne
                    # perdeva 2-4 a rapporto. All'ultimo tentativo un nome simile ma non uguale a
                    # quello di un ALTRO elemento si tiene, qualificato con il suo elemento, se così
                    # non è più simile a nessuno (stesso criterio dei doppioni del valutatore v4).
                    # Nomi uguali e doppioni dello stesso elemento si scartano come prima.
                    qualificato = f"{e['nome']} ({elemento})"
                    if not any(simili(qualificato, n) for n in nomi):
                        self.diario["eventi_qualificati"].append(
                            {"elemento": elemento, "evento": e["nome"], "simile_a": doppio})
                        e, doppio = e | {"nome": qualificato}, None
                if doppio:
                    doppi.append({"elemento": elemento, "evento": e["nome"], "ripete": doppio})
                    continue
                nomi.append(e["nome"])
                tenuti.append(e)
            # Un doppione (stesso criterio del valutatore v3) si rifiuta perché il
            # modello lo rinomini o lo cambi. All'ultimo tentativo si scarta e
            # resta dichiarato come evento perso: il 18/11 un doppione faceva
            # perdere tutti gli eventi dell'elemento (a001), e chiamarlo «già
            # coperto» affermava una copertura mai verificata (revisione; su a002 il
            # doppione era un evento diverso con un nome simile).
            if doppi and tentativi[0] <= MAX_CORREZIONI:
                raise ValueError(f"l'evento {doppi[0]['evento']!r} ripete {doppi[0]['ripete']!r}: proponi un evento "
                                 "diverso, oppure nomina in modo specifico che cosa cambia su questo elemento")
            self.diario["eventi_doppi"] += doppi
            return tenuti
        gia_txt = ("\nEventi già proposti per altri elementi (non ripeterli):\n" + "\n".join(f"- {n}" for n in gia)
                   if gia else "")
        return self._passo(f"eventi:{elemento[:40]}", f"""Elemento dell'ambito: {elemento}

{self._testo_protezioni(protezioni)}
{self._testo_esclusi(esclusi)}

Proponi fino a {hi} eventi di minaccia AVVERSARIA (attacchi intenzionali) contro questo elemento, diversi fra loro.
Proponi solo eventi che la documentazione rende davvero plausibili: meglio uno solo solido che tre deboli. Se la
documentazione non ne rende plausibile nessuno, restituisci una lista vuota: è un risultato, e il rapporto lo dice.
L'avversario deve agire su qualcosa che la richiesta include; nessun passo dell'attacco può passare da un'esclusione.
Per ognuno: 'superficie' (su che cosa agisce l'avversario) e 'perche' (in una frase, su quali caratteristiche
documentate si appoggia e quali protezioni della scheda deve superare, citando le frasi S..).{gia_txt}
JSON: {{"eventi": [{{"nome": "nome breve dell'evento", "superficie": "...", "perche": "... (S12, S40)"}}]}}""",
                           valida, schema_eventi(hi))

    def confine(self, elemento, righe, esclusi):
        """Le righe complete di un elemento contro le clausole della richiesta,
        in una chiamata separata (obiezione 7): un evento dentro il confine può
        uscirne nella vulnerabilità o nelle conseguenze. Le righe fuori si
        scartano e si registrano; quelle incerte restano, segnate."""
        if not righe:
            return righe

        def valida(o):
            v = _per_id(o["verdetti"], "R", len(righe), "verdetti")
            if any(x.get("esito") not in ESITI_CONFINE for x in v):
                raise ValueError(f"ogni verdetto ha 'esito' fra: {', '.join(ESITI_CONFINE)}")
            if any(x["esito"] != "dentro" and len(x.get("clausola", "").strip()) < 4 for x in v):
                raise ValueError("un verdetto 'fuori' o 'incerto' nomina in 'clausola' la clausola della richiesta in gioco")
            return v
        campi = ("superficie", "perche_evento", "threat_sources", "vulnerabilita", "motivazione", "assunzioni",
                 "dati_mancanti")

        def valore(r, k):
            v = r.get(k) or ""
            return "; ".join(v) if isinstance(v, list) else v
        elenco = "\n\n".join(f"R{i}. {r['evento']}\n" + "\n".join(f"- {k}: {valore(r, k)}" for k in campi
                                                                   if valore(r, k))
                             for i, r in enumerate(righe, 1))
        verdetti = self._passo(f"confine:{elemento[:40]}", f"""Elemento dell'ambito: {elemento}

{self._testo_esclusi(esclusi)}

Righe della Table I-5 compilate per questo elemento:

{elenco}

Fai il revisore del confine sulle righe complete. Per ogni riga, con il suo 'id' (R1, R2...), confronta evento,
avversario, vulnerabilità e conseguenze con le clausole della richiesta, inclusioni ed esclusioni:
- 'fuori': l'avversario deve agire su qualcosa di escluso (anche solo come passo intermedio o mezzo di accesso), oppure
  la riga valuta un componente, una funzione o una conseguenza che la richiesta esclude;
- 'incerto': la riga dipende da qualcosa che la richiesta non dice chiaramente se sia incluso;
- 'dentro': altrimenti.
In 'clausola' la clausola della richiesta in gioco (vuoto se 'dentro'). Non giudicare la plausibilità, solo il confine.
JSON: {{"verdetti": [{{"id": "R1", "esito": "dentro", "clausola": "", "perche": "una frase"}}]}}""",
                               valida, schema_confine(len(righe)))
        tenute = []
        for r, v in zip(righe, verdetti):
            if v["esito"] == "fuori":
                self.diario["fuori_confine"].append({"elemento": elemento, "evento": r["evento"],
                                                     "clausola": v["clausola"], "perche": v.get("perche")})
                continue
            r["controlli"]["confine"] = "eseguita" if v["esito"] == "dentro" else "incerto"
            if v["esito"] == "incerto":
                r["confine_incerto"] = f"{v['clausola']}: {v.get('perche', '')}".strip(": ")
            tenute.append(r)
        return tenute

    def _valida_riga(self, o, ammesse):
        """La riga della 1.x più lo stato delle stime (D15) e le affermazioni di
        assenza dichiarate."""
        r = super()._valida_riga(o, ammesse)
        senza = _lista_di_testi(o, "stime_senza_base")
        if any(k not in CAMPI_SCALA for k in senza):
            raise ValueError(f"'stime_senza_base' elenca solo nomi di campi di scala: {', '.join(CAMPI_SCALA)}")
        assunzioni = o.get("assunzioni") or ""
        if not isinstance(assunzioni, str):
            raise ValueError("'assunzioni' è un testo")
        self._riferimenti(assunzioni, ammesse, "assunzioni")
        dati = _lista_di_testi(o, "dati_mancanti")
        self._riferimenti(" ".join(dati), ammesse, "dati_mancanti")
        return r | {"stime_senza_base": list(dict.fromkeys(senza)), "assunzioni": assunzioni, "dati_mancanti": dati,
                    "affermazioni_assenza": _affermazioni_dichiarate(o)}

    def riga(self, elemento, evento, protezioni=()):
        r = self._passo(f"riga:{evento['nome'][:40]}", f"""Elemento dell'ambito: {elemento}
Evento di minaccia: {evento['nome']} — superficie: {evento.get('superficie', '')} — {evento.get('perche', '')}

{self._testo_protezioni(protezioni)}

Compila la riga della Table I-5 per questo evento. Non calcolare Overall Likelihood né Risk: li calcola il sistema.
- 'vulnerabilita': vulnerabilità e condizioni predisponenti, citando le frasi (S..). Tieni conto delle protezioni
  documentate (scheda sopra e pagine): di' quali l'attacco deve superare e perché potrebbero non bastare. Un'assenza
  si afferma solo dopo averla cercata in tutte le pagine.
- 'motivazione': perché hai scelto quei valori di scala, 2-4 frasi, citando le frasi (S..).
- 'relevance': usa Confirmed/Expected solo se le pagine riportano attacchi osservati; altrimenti Possible o Predicted.
- 'threat_sources': tipo di avversario secondo la Table D-2 e chi è in concreto.
- Le stime di scala sono obbligatorie. 'stime_senza_base' elenca i campi di scala (per esempio "targeting",
  "intent") per cui documentazione e richiesta non danno una base sufficiente: il valore che hai dato è
  un'ipotesi di lavoro. Lista vuota se ogni stima ha una base. 'assunzioni': le assunzioni che reggono le stime.
  'dati_mancanti': i dati che renderebbero sostenute le stime (per esempio missione o profilo dell'avversario).
{_CONSEGNA_AFFERMAZIONI}
JSON: {{"threat_sources": "...", "capability": "...", "intent": "...", "targeting": "...", "relevance": "...",
"likelihood_initiation": "...", "vulnerabilita": "...", "severity": "...", "likelihood_success": "...",
"impact": "...", "motivazione": "...", "stime_senza_base": ["..."], "assunzioni": "...", "dati_mancanti": ["..."],
"affermazioni_assenza": [{{"affermazione": "...", "termini": "..."}}]}}""",
                        lambda o: self._valida_riga(o, self.visibili), SCHEMA_RIGA)
        r["evento"], r["elemento"] = evento["nome"], elemento
        r["superficie"], r["perche_evento"] = evento.get("superficie", ""), evento.get("perche", "")
        return self.verifica_assenze_riga(r)

    # ---------- verifica delle assenze ----------

    @staticmethod
    def affermazioni(dichiarate, *testi):
        """Le affermazioni dichiarate dal modello, più quelle che la regex trova
        nei testi e che nessuna dichiarata contiene già."""
        voci = list(dichiarate)
        for t in testi:
            for f in frasi_di_assenza(t):
                if not any(f in v["affermazione"] or v["affermazione"] in f for v in voci):
                    voci.append({"affermazione": f, "termini": "", "da_regex": True})
        return voci

    def vicine(self, voce):
        """Per un'affermazione: le frasi del corpus più vicine ai suoi termini e
        al suo testo, più quelle che cita (una citazione già presente può essere
        stata fraintesa), ciascuna con la frase prima e dopo dello stesso file:
        condizioni e limiti stanno spesso lì."""
        query = f"{voce['termini']} {RIF.sub('', voce['affermazione'])}"
        centri = [i for i, _ in self.indice.top(query, VICINE_PER_AFFERMAZIONE)]
        centri += [self.posizione[r] for r in RIF.findall(voce["affermazione"]) if r in self.posizione]
        scelte = []
        for i in centri:
            for j in (i - 1, i, i + 1):
                if 0 <= j < len(self.frasi) and self.frasi[j].file == self.frasi[i].file and j not in scelte:
                    scelte.append(j)
        return [self.frasi[j] for j in scelte]

    def dalla_scheda(self, elementi):
        """Le frasi citate nelle schede delle protezioni degli elementi, una
        frase per elemento a turno, fino a MAX_DALLA_SCHEDA frasi distinte."""
        liste = [[r for p in self.diario["protezioni"].get(el, []) for k in CAMPI_SCHEDA_CITATI
                  for r in RIF.findall(p.get(k, ""))] for el in elementi]
        scelte = []
        for k in range(max(map(len, liste), default=0)):
            for lst in liste:
                if k < len(lst) and lst[k] in self.posizione and lst[k] not in scelte \
                        and len(scelte) < MAX_DALLA_SCHEDA:
                    scelte.append(lst[k])
        return [self.frasi[self.posizione[r]] for r in scelte]

    def _consegna_assenze(self, voci, dalla_scheda=()):
        """Un insieme solo di frasi, in ordine di corpus: le vicine di ogni
        affermazione, a turno fino a MAX_VICINE, più quelle della scheda. Divise
        per affermazione, il 18/11 il revisore attribuiva il CRC alla prima
        affermazione sotto cui compariva, non a quella sull'integrità."""
        per_voce = [self.vicine(v) for v in voci]
        scelte = []
        for k in range(max(map(len, per_voce), default=0)):
            for fr in per_voce:
                if k < len(fr) and fr[k].id not in scelte and len(scelte) < MAX_VICINE:
                    scelte.append(fr[k].id)
        scelte += [f.id for f in dalla_scheda if f.id not in scelte]
        frasi = sorted((self.frasi[self.posizione[i]] for i in scelte), key=lambda f: self.posizione[f.id])
        elenco = "\n".join(f"A{n}. «{v['affermazione']}»" for n, v in enumerate(voci, 1))
        testo = ("Affermazioni di assenza o di limite nel testo:\n" + elenco
                 + "\n\nFrasi della documentazione più vicine a queste affermazioni, cercate in tutto il corpus (con la "
                   "frase prima e dopo), più quelle della scheda delle protezioni, in ordine di pagina:\n"
                 + self._mostra(frasi)
                 + "\n\nFai il revisore, un'affermazione alla volta, contro queste frasi e le pagine. In 'esiti' una voce "
                   "per affermazione, ciascuna con il suo 'id' (A1, A2...). Prima compila 'pertinenti': le frasi (S..) "
                   "che descrivono qualcosa di collegato all'affermazione, cioè un meccanismo, un controllo, una verifica, "
                   "una soglia o una reazione, anche se copre solo una parte o nasce per un altro scopo; per ognuna, in "
                   "poche parole, che cosa fa. Vuoto se non ce ne sono. Poi l'esito:\n"
                   "- 'smentita': la documentazione descrive la protezione, il controllo o la reazione che l'affermazione "
                   "dice mancare, oppure le condizioni sono diverse da come le descrivi. In 'prove' le frasi (S..).\n"
                   "- 'in_parte': la documentazione descrive qualcosa che copre una parte di ciò che l'affermazione dice "
                   "mancare (uno scopo diverso, un caso solo, nessuna garanzia contro un avversario). In 'prove' le frasi "
                   "(S..); il testo deve dire che cosa è documentato e che cosa resta scoperto.\n"
                   "- 'sostenuta': una frase dice esplicitamente che QUELLA protezione o QUEL controllo manca, non è "
                   "supportato o non funziona in un caso. In 'prove' solo frasi così. Una frase che descrive il sistema "
                   "(com'è fatto, a che cosa serve) senza nominare quella protezione non la sostiene: allora l'esito è "
                   "'non_determinabile'.\n"
                   "- 'non_determinabile': niente di collegato né fra queste frasi né nelle pagine. Allora il testo deve "
                   "dire che non è descritto nelle pagine esaminate, non che il sistema ne è privo.\n"
                   "Poi correggi il testo: riconosci e cita ciò che è documentato, di' che cosa resta scoperto, "
                   "riformula le non determinabili. Il resto non si cambia.")
        return testo, set(scelte)

    def _valida_esiti(self, o, n, ammesse):
        es = _per_id(o["esiti"], "A", n, "esiti")
        for e in es:
            if e.get("esito") not in ESITI_ASSENZA:
                raise ValueError(f"ogni esito è uno di: {', '.join(ESITI_ASSENZA)}")
            self._riferimenti(e.get("pertinenti", ""), ammesse, "pertinenti")
            self._riferimenti(e.get("prove", ""), ammesse, "prove", 0 if e["esito"] == "non_determinabile" else 1)
        return es

    def _registra_assenze(self, dove, voci, esiti):
        def elenco(esito):
            return [f"{v['affermazione']} — {e.get('prove', '')}" for v, e in zip(voci, esiti) if e["esito"] == esito]
        self.diario["assenze"].append({
            "dove": dove, "affermazioni": len(voci), "da_regex": sum(bool(v.get("da_regex")) for v in voci),
            "esiti": dict(Counter(e["esito"] for e in esiti)), "smentite": elenco("smentita"),
            "in_parte": elenco("in_parte"), "sostenute": elenco("sostenuta")})

    def verifica_assenze_riga(self, r):
        voci = self.affermazioni(r["affermazioni_assenza"], r["vulnerabilita"], r["motivazione"])
        r["controlli"] = {"assenze": "non_necessaria"}
        if not voci:
            return r
        consegna, vicine = self._consegna_assenze(voci, self.dalla_scheda([r["elemento"]]))
        ammesse = self.visibili | vicine
        attuale = {k: r[k] for k in ("threat_sources", *CAMPI_SCALA[:4], "relevance", "vulnerabilita", *CAMPI_SCALA[4:],
                                     "motivazione")}

        def valida(o):
            esiti = self._valida_esiti(o, len(voci), ammesse)
            cambiati = o.get("valori_cambiati") or []
            if not isinstance(cambiati, list) or any(c.get("campo") not in CAMPI_SCALA for c in cambiati):
                raise ValueError(f"'valori_cambiati' è una lista di {{\"campo\", \"valore\"}} con campo fra: "
                                 f"{', '.join(CAMPI_SCALA)}")
            nuova = r | {"vulnerabilita": o["vulnerabilita"], "motivazione": o["motivazione"]} \
                | {c["campo"]: c["valore"] for c in cambiati}
            return esiti, self._valida_riga(nuova, ammesse)
        esito = self._prudente("assenze:" + r["evento"][:40], lambda: self._passo(
            "assenze:" + r["evento"][:40], f"""Elemento dell'ambito: {r['elemento']}
Evento di minaccia: {r['evento']}

Riga attuale della Table I-5:
{json.dumps(attuale, ensure_ascii=False)}

{consegna}
Restituisci 'vulnerabilita' e 'motivazione' complete, corrette o invariate. Se una correzione cambia i valori di
scala che ne dipendono, elencali in 'valori_cambiati'; gli altri campi restano come sono.
JSON: {{"esiti": [{{"id": "A1", "pertinenti": "S.. che cosa fa", "esito": "smentita|in_parte|sostenuta|non_determinabile",
"prove": "(S..)", "nota": "una frase"}}], "vulnerabilita": "...", "motivazione": "...",
"valori_cambiati": [{{"campo": "likelihood_success", "valore": "Low"}}]}}""",
            valida, schema_verifica(len(voci), riga=True)), None)
        if esito is None:
            r["controlli"]["assenze"] = "non_riuscita"
            return r
        esiti, nuova = esito
        self._registra_assenze(r["evento"], voci, esiti)
        return nuova | {"evento": r["evento"], "elemento": r["elemento"], "superficie": r.get("superficie", ""),
                        "perche_evento": r.get("perche_evento", ""), "affermazioni_assenza": voci,
                        "controlli": {"assenze": "eseguita"}}

    def verifica_assenze_testo(self, titolo, testo, dichiarate=()):
        voci = self.affermazioni(dichiarate, testo)
        self.controlli_sezioni[titolo] = "non_necessaria"
        if not voci:
            return testo
        consegna, vicine = self._consegna_assenze(voci, self.dalla_scheda(list(self.diario["protezioni"])))
        ammesse = self.visibili | vicine

        def valida(o):
            esiti, t = self._valida_esiti(o, len(voci), ammesse), o["testo"]
            if len(t.split()) < 40:
                raise ValueError("'testo' troppo breve: restituisci il testo completo della sezione")
            self._riferimenti(t, ammesse, "testo", 1)
            return esiti, t
        esito = self._prudente(f"assenze:{titolo}", lambda: self._passo(f"assenze:{titolo}", f"""Sezione «{titolo}», testo attuale:
{testo}

{consegna}
JSON: {{"esiti": [{{"id": "A1", "pertinenti": "S.. che cosa fa", "esito": "smentita|in_parte|sostenuta|non_determinabile",
"prove": "(S..)", "nota": "una frase"}}], "testo": "testo completo della sezione, corretto o invariato"}}""", valida, schema_verifica(len(voci), riga=False)), None)
        if esito is None:
            self.controlli_sezioni[titolo] = "non_riuscita"
            return testo
        esiti, nuovo = esito
        self._registra_assenze(titolo, voci, esiti)
        self.controlli_sezioni[titolo] = "eseguita"
        return nuovo

    # ---------- sezioni ----------

    def sezione(self, titolo, consegna, contesto, query=None):
        def valida(o):
            t = o["testo"]
            if len(t.split()) < 40:
                raise ValueError("'testo' troppo breve: almeno 80 parole")
            self._riferimenti(t, self.visibili, "testo", 1)
            return t, _affermazioni_dichiarate(o)
        testo, dichiarate = self._passo(f"sezione:{titolo}", f"""{contesto}

Scrivi in italiano il corpo della sezione «{titolo}» (senza il titolo). {consegna}
Cita le frasi per numero (S..) dopo ogni affermazione sul sistema. 120-300 parole, paragrafi o elenchi;
niente titoli e niente tabelle (li aggiunge il sistema).
Quando un'informazione necessaria non è nella documentazione né nella richiesta, scrivi [DA FORNIRE: che cosa].
{_CONSEGNA_AFFERMAZIONI}
JSON: {{"testo": "...", "affermazioni_assenza": [{{"affermazione": "...", "termini": "..."}}]}}""", valida, SCHEMA_SEZIONE)
        return self.verifica_assenze_testo(titolo, testo, dichiarate)

    def da_fornire(self, contesto):
        def valida(o):
            el = o["mancanti"]
            if not (3 <= len(el) <= 20) or not all(isinstance(e, str) and 3 < len(e) < 300 for e in el):
                raise ValueError("'mancanti' deve essere una lista di 3-20 voci testuali brevi")
            return el
        return self._passo("da_fornire", f"""{contesto}

Elenca le informazioni che servono per completare la valutazione secondo la metodologia e che NON sono
né nella documentazione né nella richiesta (per esempio dati di chi commissiona la valutazione, missione,
configurazione reale). Una voce per informazione, senza inventare valori.
JSON: {{"mancanti": ["...", "..."]}}""", valida, SCHEMA_DA_FORNIRE)

    # ---------- testi di servizio ----------

    def _testo_protezioni(self, protezioni):
        if not protezioni:
            return "Scheda delle protezioni documentate per questo elemento: nessuna trovata nel passo dedicato (cercale comunque nelle pagine)."
        def voce(p):
            parti = [f"- {p['nome']} [{p.get('tipo', '')}]: {p.get('azione', '')}"]
            for k, nome in (("condizioni", "quando"), ("limiti_documentati", "limiti documentati"),
                            ("limiti_ipotizzati", "limiti ipotizzati, non documentati")):
                if p.get(k, "").strip():
                    parti.append(f"{nome}: {p[k]}")
            return "; ".join(parti)
        return "Scheda delle protezioni documentate per questo elemento:\n" + "\n".join(voce(p) for p in protezioni)

    @staticmethod
    def _testo_esclusi(esclusi):
        if not esclusi:
            return "Esclusioni dichiarate dalla richiesta: nessuna estratta (rileggi la richiesta)."
        return "Esclusioni dichiarate dalla richiesta (fuori confine):\n" + "\n".join(f"- {e}" for e in esclusi)

    # ---------- stato e montaggio ----------

    def stato(self, righe):
        """«verificato» solo se nessuna riga è persa e ogni controllo è stato
        eseguito (obiezione 3 della revisione). I motivi diventano la sottosezione delle
        omissioni nel rapporto."""
        motivi = []
        for f in self.righe_fallite:
            cosa = f"evento «{f['evento']}»" if f.get("evento") else f"eventi dell'elemento (fase {f.get('fase')})"
            motivi.append(f"Perso: {cosa}, elemento «{f['elemento']}». Motivo: {f['errore'][:200]}")
        for i, r in enumerate(righe, 1):
            for controllo, esito in r.get("controlli", {}).items():
                if esito == "non_riuscita":
                    motivi.append(f"TE-{i:02d}: verifica {'delle assenze' if controllo == 'assenze' else 'del confine'} "
                                  "non riuscita; la riga è quella proposta, non verificata.")
        for p in self.diario["passi_falliti"]:
            if not p["fase"].startswith("assenze:"):
                motivi.append(f"Passo non riuscito: {p['fase']}. Motivo: {p['errore'][:200]}")
            elif not any(p["fase"] == f"assenze:{r['evento'][:40]}" for r in righe):
                motivi.append(f"Verifica delle assenze non riuscita: {p['fase'][len('assenze:'):]}.")
        if self.diario["budget"]:
            motivi.append(f"Budget esaurito ({self.diario['budget']}): i passi successivi non sono stati eseguiti.")
        # Un messaggio del validatore può contenere «[fonte: ...]»: nel rapporto il
        # valutatore lo conterebbe come citazione non riconosciuta (a002, 18/11).
        motivi = [re.sub(r"\[fonte:[^\]]*\]", "citazioni nel formato del rapporto", m) for m in motivi]
        return ("verificato" if not motivi else "parziale"), motivi

    def segnalazioni(self, righe):
        """Esiti dei controlli che il lettore deve vedere ma che non sono
        omissioni: confine incerto, righe scartate, elementi senza eventi."""
        s = [f"TE-{i:02d}: confine incerto ({r['confine_incerto']}); la riga resta, da rivedere."
             for i, r in enumerate(righe, 1) if r.get("controlli", {}).get("confine") == "incerto"]
        s += [f"Scartata fuori confine: «{f['evento']}», elemento «{f['elemento']}» ({f.get('clausola', '')})."
              for f in self.diario["fuori_confine"]]
        s += [f"Elemento «{x['elemento']}»: nessun evento avversario reso plausibile dalla documentazione."
              for x in self.diario["senza_eventi"]]
        return s

    @staticmethod
    def _nota_stime(r):
        parti = []
        if r.get("stime_senza_base"):
            parti.append("stime senza base sufficiente, ipotesi di lavoro: " + ", ".join(r["stime_senza_base"]))
        if r.get("assunzioni"):
            parti.append("assunzioni: " + r["assunzioni"].rstrip("."))
        if r.get("dati_mancanti"):
            parti.append("dati mancanti: " + "; ".join(d.rstrip(".") for d in r["dati_mancanti"]))
        return f" *({'. '.join(parti)}.)*" if parti else ""

    def monta(self, titoli, testi, righe, mancanti, motivi=(), segnalazioni=()):
        estese = [r | {"motivazione": r["motivazione"] + self._nota_stime(r)} for r in righe]
        testo = super().monta(titoli, testi, estese, mancanti)
        omissioni = ("### Omissioni e controlli non riusciti\n\n"
                     + ("\n".join(f"- {m}" for m in motivi) if motivi else
                        "Nessuna: ogni evento proposto è stato compilato e ogni controllo è stato eseguito.")
                     + ("\n\nEsiti dei controlli da vedere (non sono omissioni):\n" + "\n".join(f"- {s}" for s in segnalazioni)
                        if segnalazioni else ""))
        quinta = f"\n\n## 5. {titoli[4]}"
        return testo.replace(quinta, f"\n\n{omissioni}{quinta}", 1)

    # ---------- esecuzione ----------

    def _elemento(self, el, elementi, esclusi, righe):
        """Scheda, eventi, righe e confine delle righe di un elemento. Solleva
        ErroreRegia solo a budget esaurito."""
        prot = self._prudente(f"protezioni:{el[:40]}", lambda: self.protezioni(el), [])
        self.diario["protezioni"][el] = prot
        doppi_prima = len(self.diario["eventi_doppi"])
        try:
            eventi = self.eventi(el, [r["evento"] for r in righe], len(elementi), prot, esclusi)
        except ErroreRegia as e:
            if str(e).startswith("budget"):
                raise
            self.righe_fallite.append({"elemento": el, "fase": "eventi", "errore": str(e)})
            return
        # i doppioni scartati all'ultimo tentativo sono eventi persi, non coperture
        doppi = self.diario["eventi_doppi"][doppi_prima:]
        for d in doppi:
            self.righe_fallite.append({"elemento": el, "evento": d["evento"],
                                       "errore": f"il nome ripete «{d['ripete']}» (criterio dei doppioni): non compilato"})
        if not eventi:
            if not doppi:
                self.diario["senza_eventi"].append({"elemento": el, "perche": "nessuno"})
            return
        nuove = []
        for n, ev in enumerate(eventi):
            try:
                nuove.append(self.riga(el, ev, prot))
            except ErroreRegia as e:
                if str(e).startswith("budget"):
                    # le righe fatte restano, con il confine non controllato; gli
                    # eventi già noti e non compilati restano nominati (revisione, rilievo 4)
                    righe += [r | {"controlli": r["controlli"] | {"confine": "non_riuscita"}} for r in nuove]
                    self.righe_fallite += [{"elemento": el, "evento": x["nome"], "errore": "budget esaurito"}
                                           for x in eventi[n:]]
                    raise
                self.righe_fallite.append({"elemento": el, "evento": ev["nome"], "errore": str(e)})
        prima = len(self.diario["passi_falliti"])
        tenute = self._prudente(f"confine:{el[:40]}", lambda: self.confine(el, nuove, esclusi), nuove)
        if len(self.diario["passi_falliti"]) > prima:
            tenute = [r | {"controlli": r["controlli"] | {"confine": "non_riuscita"}} for r in tenute]
        righe += tenute

    def esegui(self):
        titoli = self.titoli()
        elementi, esclusi = self.ambito_ed_esclusioni()
        self.scegli_pagine(" ".join(elementi))
        righe, self.righe_fallite = [], []
        try:
            for el in elementi:
                self._elemento(el, elementi, esclusi, righe)
        except ErroreRegia as e:  # solo il budget arriva qui: le righe fatte restano
            self.diario["budget"] = str(e)
        # Zero righe è un risultato se ogni elemento è stato valutato (nessun
        # evento plausibile, righe fuori confine); è un fallimento se si è perso
        # qualcosa (revisione, rilievo 2).
        if not righe and (self.righe_fallite or self.diario["budget"]):
            raise ErroreRegia("nessuna riga valida" + (f" ({self.diario['budget']})" if self.diario["budget"] else ""))
        sintesi = "\n".join(f"- {r['evento']} ({r['elemento']}): Overall {r['overall']}, impatto {r['impact']}, "
                            f"rischio {r['risk']}" for r in righe) or "- nessuna: nessun evento sostenuto"
        contesto = (f"Elementi dell'ambito: {'; '.join(elementi)}\n{self._testo_esclusi(esclusi)}\n\n"
                    f"Righe di rischio già valutate:\n{sintesi}")
        consegne = {
            0: "Descrivi oggetto, elementi inclusi ed esclusi e confine.",
            1: "Elenca assunzioni e vincoli; distingui ciò che la documentazione non descrive (non documentato) da "
               "ciò che assumi assente nello scenario.",
            2: "Descrivi fattori di rischio, scale usate e come si combinano (G-5 per la probabilità complessiva, I-2 "
               "per il rischio), e come hai scelto i valori.",
            4: "Descrivi le incertezze principali e come influenzano le decisioni.",
        }
        segnaposto = "[DA FORNIRE: testo della sezione non prodotto dalla regia: va scritto dall'analista]"
        testi = {k: self._prudente(f"sezione:{titoli[k]}", lambda k=k: self.sezione(titoli[k], c, contesto), segnaposto)
                 for k, c in consegne.items()}
        mancanti = self._prudente("da_fornire", lambda: self.da_fornire(contesto),
                                  ["elenco delle informazioni mancanti non prodotto dalla regia: va compilato dall'analista"])
        stato, motivi = self.stato(righe)
        testo = self.monta(titoli, testi, righe, mancanti, motivi, self.segnalazioni(righe))
        return testo, {"braccio": "regia2", "stato": stato, "motivi_parziale": motivi, "elementi": elementi,
                       "esclusi": esclusi, "righe": righe, "righe_fallite": self.righe_fallite,
                       "controlli_sezioni": self.controlli_sezioni, "diario": self.diario, "speso": self.speso()}
