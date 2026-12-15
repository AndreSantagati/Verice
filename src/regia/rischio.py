"""
Regia — valutazione del rischio avversario secondo NIST SP 800-30, a piccoli
passi, con un modello locale piccolo.

Idea (ciclo di ricerca 002): togliere al modello ciò che il codice fa
con certezza e lasciargli solo il giudizio.

- Il modello non copia citazioni: indica frasi per numero (S42) fra quelle
  candidate; il codice inserisce il testo esatto. Citazioni inventate o
  attribuite al file sbagliato diventano impossibili per costruzione.
- Il modello non calcola Overall Likelihood né Risk: li calcola il codice con
  le matrici G-5 e I-2.
- Ogni uscita è JSON validato; gli errori verificabili tornano al modello
  perché li corregga, al massimo `MAX_CORREZIONI` volte.
- Budget fisso per rapporto (chiamate, token letti, tempo): superato, la
  regia si ferma e lo dichiara invece di continuare a spendere.

La regia riceve solo ciò che riceverebbe un analista: la richiesta, l'estratto
della metodologia, la metodologia strutturata e la documentazione. Non legge
niente di ciò che il banco usa per giudicare.

`chiama(sistema, utente[, schema=...]) -> {"testo", "fine", "token_in", "token_out", "secondi", ...}`
è il client del modello, iniettato da fuori.
"""
import json
import re
import time

from lexical import BM25, tokenize
from regia.frasi import indicizza

SCALA = ["Very Low", "Low", "Moderate", "High", "Very High"]
RILEVANZA = ["Confirmed", "Expected", "Anticipated", "Predicted", "Possible", "N/A"]

# NIST SP 800-30 Rev. 1, Table G-5 (pagina G-2): righe = probabilità di avvio,
# colonne = probabilità che l'evento produca impatti avversi.
G5 = {"Very High": ["Low", "Moderate", "High", "Very High", "Very High"],
      "High": ["Low", "Moderate", "Moderate", "High", "Very High"],
      "Moderate": ["Low", "Low", "Moderate", "Moderate", "High"],
      "Low": ["Very Low", "Low", "Low", "Moderate", "Moderate"],
      "Very Low": ["Very Low", "Very Low", "Low", "Low", "Low"]}
# Table I-2 (pagina I-1): righe = probabilità complessiva, colonne = impatto.
I2 = {"Very High": ["Very Low", "Low", "Moderate", "High", "Very High"],
      "High": ["Very Low", "Low", "Moderate", "High", "Very High"],
      "Moderate": ["Very Low", "Low", "Moderate", "Moderate", "High"],
      "Low": ["Very Low", "Low", "Low", "Low", "Moderate"],
      "Very Low": ["Very Low", "Very Low", "Very Low", "Low", "Low"]}

# 1.0: congelata in 865cc5f. 1.1 (10/11, prima di ogni esecuzione della regia
# su a002): rifiuta il formato [fonte: ...] scritto dal modello, che Opus
# combinava con i numeri producendo citazioni annidate (9 su 525 su a001).
# 1.2 (10/11, dopo il fallimento su a002, che diventa sviluppo): da 2 a 12
# elementi dell'ambito invece di 2-6, eventi per elemento scalati per tenere
# il totale entro MAX_EVENTI, budget 80 chiamate, query delle sezioni senza
# parole del tema di a001.
# 1.3 (10/11 sera): le frasi mostrate al modello avevano «\1» al posto del
# testo dei link (sostituzione con r'\\1'): 31-35% delle frasi di a001 e
# a003. Le citazioni nel rapporto erano giuste (testo inserito dal file).
VERSIONE = "1.3"
MAX_CORREZIONI = 2
# Budget per rapporto, fissato prima delle prove (ciclo 002 §9).
BUDGET = {"chiamate": 80, "token_in": 600_000, "secondi": 3600}
ELEMENTI = (2, 12)
MAX_EVENTI = 18
CANDIDATE_EVENTO = 30
CANDIDATE_SEZIONE = 30

LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
# Un riferimento a una frase è «S42» isolato: fra parentesi, quadre, o seguito da punteggiatura o
# spazio. Mai dentro una sigla tecnica con trattino o underscore («storage S3-compatibile»,
# «AWS-S3», «S3_bucket»): cita() ci sostituiva la citazione documentale (prova dal vivo 12/12).
RIF = re.compile(r"(?<![\w-])\[?(S\d+)(?![\w-])\]?")
NON_DOC = re.compile(r"non\s+document|not\s+document|unspecified|non\s+specificat", re.I)
# NIST SP 800-30 Rev. 1, Table D-2: tipi di fonte di minaccia avversaria.
FONTI_D2 = ("Individual (outsider, insider, trusted insider, privileged insider); Group (ad hoc, established); "
            "Organization (competitor, supplier, partner, customer); Nation-state")


def simili(a, b, soglia=0.6):
    """Due nomi di evento quasi uguali (Jaccard sulle parole di 3+ lettere)."""
    pa, pb = (set(re.findall(r"[a-zà-ù0-9]{3,}", x.lower())) for x in (a, b))
    return bool(pa | pb) and len(pa & pb) / len(pa | pb) >= soglia


def pulisci_sezione(testo):
    """Il corpo di una sezione non deve contenere titoli né tabelle: li mette il
    montaggio. gemma 26B li scriveva (sviluppo, 10/11), duplicando le sezioni."""
    return "\n".join(r for r in (testo or "").splitlines()
                     if not r.lstrip().startswith(("#", "|"))).strip()

_MARCATORE = re.compile(r"\A\[\s*DA FORNIRE\s*:\s*(.*)\]\Z|\ADA FORNIRE\s*:\s*(.*)\Z", re.I | re.S)


def voce_da_fornire(testo):
    """Una voce della sezione «Informazioni da fornire» con un solo marcatore: il prompt chiede di
    scrivere «[DA FORNIRE: che cosa]» e il modello a volte lo mette già nelle voci di «mancanti»
    (QA 14/12: «[DA FORNIRE: [DA FORNIRE: ...]]»). Toglie trattino di elenco e marcatori, anche
    annidati; None se dentro non resta niente."""
    t = (testo or "").strip()
    t = re.sub(r"\A[-*•]\s+", "", t)
    while (m := _MARCATORE.match(t)):
        dentro = (m[1] if m[1] is not None else m[2]).strip()
        if m[1] is not None and not _bilanciate(dentro):
            break                       # «[DA FORNIRE: a] e [DA FORNIRE: b]»: due marcatori, non uno esterno
        t = dentro
    if _MARCATORE_OVUNQUE.search(t):
        return t                        # i marcatori li ha già messi il modello: non se ne aggiunge un altro
    return f"[DA FORNIRE: {t}]" if t else None


_MARCATORE_OVUNQUE = re.compile(r"\[\s*DA FORNIRE\s*:", re.I)


def _bilanciate(testo):
    profondita = 0
    for c in testo:
        profondita += {"[": 1, "]": -1}.get(c, 0)
        if profondita < 0:
            return False
    return profondita == 0


def elenco_da_fornire(mancanti):
    """Il corpo della sezione «Informazioni da fornire»: una voce per riga, senza voci vuote."""
    return "\n".join(f"- {v}" for v in map(voce_da_fornire, mancanti) if v)


SISTEMA = """Sei un analista di sicurezza che applica la NIST SP 800-30 Rev. 1.
Due regole diverse:
- FATTI sul sistema: solo dalle frasi della documentazione che ricevi, identificate da un numero (S12). Nessuna
  conoscenza esterna sul sistema. Se una protezione non è descritta nelle frasi, è «non documentata».
- STIME della metodologia (capacità, intento, probabilità, impatto...): sono il tuo giudizio di analista, come
  prevede la NIST. Non sono scritte nella documentazione e vanno SEMPRE date con un valore della scala;
  le assunzioni che le reggono si dichiarano nella motivazione.
Rispondi SOLO con un oggetto JSON valido, senza testo prima o dopo."""


class ErroreRegia(Exception):
    pass


def overall(avvio, successo):
    return G5[avvio][SCALA.index(successo)]


def rischio(overall_, impatto):
    return I2[overall_][SCALA.index(impatto)]


def _json(testo):
    """Il primo oggetto JSON del testo (tollera recinti ``` e testo attorno)."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", testo.strip())
    inizio = t.find("{")
    if inizio < 0:
        raise ValueError("nessun oggetto JSON nella risposta")
    oggetto, _ = json.JSONDecoder().raw_decode(t[inizio:])
    return oggetto


class Regia:
    SISTEMA = SISTEMA
    VERSIONE = VERSIONE

    def __init__(self, chiama, groundtruth, richiesta, estratto_metodologia, metodologia):
        self.chiama = chiama
        self.richiesta, self.estratto, self.metodologia = richiesta, estratto_metodologia, metodologia
        self.frasi = indicizza(groundtruth)
        self.per_id = {f.id: f for f in self.frasi}
        self.indice = BM25([tokenize(f"{f.file} {f.testo}") for f in self.frasi])
        self.tracce = []
        self.inizio = time.monotonic()

    def speso(self):
        return {"chiamate": len(self.tracce), "token_in": sum(t.get("token_in") or 0 for t in self.tracce),
                "token_out": sum(t.get("token_out") or 0 for t in self.tracce),
                "secondi": round(time.monotonic() - self.inizio, 2)}

    def _controlla_budget(self):
        sp = self.speso()
        for k, limite in BUDGET.items():
            if sp[k] >= limite:
                raise ErroreRegia(f"budget superato: {k} {sp[k]} ≥ {limite}")

    # ---------- infrastruttura ----------

    def _mostra(self, frasi):
        return "\n".join(f"{f.id} [{f.file}] " + LINK.sub(r"\1", f.testo) for f in frasi)

    def candidate(self, query, n, obbligatorie=()):
        scelte = [self.frasi[i] for i, _ in self.indice.top(query, n)]
        visti = {f.id for f in scelte}
        return scelte + [f for f in obbligatorie if f.id not in visti]

    def _passo(self, fase, utente, valida, schema=None):
        """Una chiamata con validazione e correzioni. `valida(obj)` restituisce
        il risultato o solleva ValueError con un messaggio per il modello.
        `schema` vincola la decodifica (regia 2.1); la 1.x non lo passa e
        chiama il client come prima."""
        messaggio, errori = utente, []
        for tentativo in range(MAX_CORREZIONI + 1):
            self._controlla_budget()
            r = self.chiama(self.SISTEMA, messaggio) if schema is None else self.chiama(self.SISTEMA, messaggio,
                                                                                          schema=schema)
            traccia = {k: v for k, v in r.items() if k != "testo"} | {"fase": fase, "tentativo": tentativo}
            try:
                if r.get("fine") == "length":
                    raise ValueError("risposta troncata: sii più conciso")
                esito = valida(_json(r["testo"]))
                self.tracce.append(traccia | {"esito": "ok"})
                return esito
            except (ValueError, KeyError, TypeError) as e:
                errori.append(str(e))
                self.tracce.append(traccia | {"esito": "errore", "errore": str(e)[:600], "risposta_intera": r["testo"]})
                messaggio = (f"{utente}\n\n## La tua risposta precedente non è valida\n{e}\n\n"
                             "Correggila e rispondi di nuovo con il solo JSON completo.")
        raise ErroreRegia(f"{fase}: nessuna risposta valida dopo {MAX_CORREZIONI} correzioni: {errori[-1]}")

    def _riferimenti(self, testo, ammesse, campo, minimo=0):
        if "[fonte:" in (testo or ""):
            raise ValueError(f"{campo}: non scrivere citazioni [fonte: ...] né copiare frasi: indica solo il numero (S..), "
                             "il sistema inserisce il testo")
        rif = RIF.findall(testo or "")
        fuori = [r for r in rif if r not in ammesse]
        if fuori:
            raise ValueError(f"{campo}: le frasi {', '.join(fuori)} non sono fra quelle fornite; usa solo quelle elencate")
        if len(set(rif)) < minimo:
            raise ValueError(f"{campo}: servono almeno {minimo} riferimenti a frasi (S..) che lo sostengano")
        return rif

    def cita(self, testo):
        """Sostituisce S42 con la citazione letterale nel formato del banco."""
        def sost(m):
            f = self.per_id[m.group(1)]
            return f'[fonte: {f.file} "{f.testo}"]'
        return RIF.sub(sost, testo or "")

    # ---------- passi ----------

    def elementi_ambito(self):
        def valida(o):
            el = o["elementi"]
            lo, hi = ELEMENTI
            if not (lo <= len(el) <= hi) or not all(isinstance(e, str) and len(e) > 5 for e in el):
                raise ValueError(f"'elementi' deve essere una lista di {lo}-{hi} descrizioni testuali")
            return el
        return self._passo("ambito", f"""{self.richiesta}

## Passo
Non scrivere ancora il rapporto. Elenca gli elementi distinti dell'ambito da valutare
(collegamenti, interfacce o flussi): uno per ciascun collegamento o flusso che la richiesta nomina,
nessuno escluso e nessuno fuso con un altro.
JSON: {{"elementi": ["descrizione breve del primo elemento", "..."]}}""", valida)

    @staticmethod
    def eventi_per_elemento(n_elementi):
        """Da 2 a 3 eventi per elemento se gli elementi sono pochi; con molti
        elementi da 1 fino a quanti ne stanno in MAX_EVENTI."""
        hi = max(1, min(3, MAX_EVENTI // max(1, n_elementi)))
        return (2 if n_elementi <= 6 else 1), max(hi, 2 if n_elementi <= 6 else 1)

    def eventi(self, elemento, gia=(), n_elementi=4):
        cand = self.candidate(elemento, CANDIDATE_EVENTO)
        ammesse = {f.id for f in cand}
        lo, hi = self.eventi_per_elemento(n_elementi)

        def valida(o):
            ev = o["eventi"]
            if not (lo <= len(ev) <= hi):
                raise ValueError(f"servono da {lo} a {hi} eventi")
            nomi = list(gia)
            for e in ev:
                if len(e["nome"]) < 10:
                    raise ValueError("ogni evento ha un 'nome' descrittivo")
                doppio = next((n for n in nomi if simili(e["nome"], n)), None)
                if doppio:
                    raise ValueError(f"l'evento {e['nome']!r} ripete {doppio!r}: proponi un evento diverso, oppure "
                                     "nomina in modo specifico che cosa cambia su questo elemento")
                self._riferimenti(e.get("perche", ""), ammesse, "perche", 1)
                nomi.append(e["nome"])
            return ev
        gia_txt = ("\nEventi già proposti per altri elementi (non ripeterli):\n" + "\n".join(f"- {n}" for n in gia)
                   if gia else "")
        return self._passo(f"eventi:{elemento[:40]}", f"""Ambito da valutare: {elemento}

Frasi della documentazione:
{self._mostra(cand)}

## Passo
Proponi da {lo} a {hi} eventi di minaccia AVVERSARIA (attacchi intenzionali) per questo elemento,
diversi fra loro, plausibili dato ciò che le frasi descrivono o NON descrivono.{gia_txt}
Per ognuno, in 'perche', spiega in una frase su quali caratteristiche documentate si appoggia, citando le frasi (S..).
JSON: {{"eventi": [{{"nome": "nome breve dell'evento", "perche": "... (S12, S40)"}}]}}""", valida)

    def riga(self, elemento, evento):
        cand = self.candidate(f"{elemento} {evento['nome']} {evento.get('perche', '')}", CANDIDATE_EVENTO,
                              [self.per_id[r] for r in RIF.findall(evento.get("perche", "")) if r in self.per_id])
        ammesse = {f.id for f in cand}
        r = self._passo(f"riga:{evento['nome'][:40]}", f"""{self.estratto}

Elemento dell'ambito: {elemento}
Evento di minaccia: {evento['nome']} — {evento.get('perche', '')}

Frasi della documentazione:
{self._mostra(cand)}

## Passo
Compila la riga della Table I-5 per questo evento. Non calcolare Overall Likelihood né Risk: li calcola il sistema.
- 'vulnerabilita': vulnerabilità e condizioni predisponenti, citando le frasi (S..) che le mostrano. Se una
  protezione non è documentata, dillo come assenza documentata, non come certezza.
- 'motivazione': perché hai scelto quei valori di scala, 2-4 frasi, citando le frasi (S..).
- 'relevance': usa Confirmed/Expected solo se le frasi riportano attacchi osservati; altrimenti Possible o Predicted.
- 'threat_sources': tipo di avversario secondo la Table D-2 ({FONTI_D2}) e chi è in concreto.
JSON: {{"threat_sources": "...", "capability": "...", "intent": "...", "targeting": "...", "relevance": "...",
"likelihood_initiation": "...", "vulnerabilita": "...", "severity": "...", "likelihood_success": "...",
"impact": "...", "motivazione": "..."}}""", lambda o: self._valida_riga(o, ammesse))
        r["evento"], r["elemento"] = evento["nome"], elemento
        return r

    def sezione(self, titolo, consegna, contesto, query):
        cand = self.candidate(query, CANDIDATE_SEZIONE)
        ammesse = {f.id for f in cand}

        def valida(o):
            t = o["testo"]
            if len(t.split()) < 40:
                raise ValueError("'testo' troppo breve: almeno 80 parole")
            self._riferimenti(t, ammesse, "testo", 1)
            return t
        return self._passo(f"sezione:{titolo}", f"""{self.richiesta}

{contesto}

Frasi della documentazione:
{self._mostra(cand)}

## Passo
Scrivi in italiano il corpo della sezione «{titolo}» (senza il titolo). {consegna}
Cita le frasi per numero (S..) dopo ogni affermazione sul sistema. 120-300 parole, paragrafi o elenchi;
niente titoli e niente tabelle (li aggiunge il sistema).
Quando un'informazione necessaria non è nella documentazione né nella richiesta, scrivi [DA FORNIRE: che cosa].
JSON: {{"testo": "..."}}""", valida)

    # ---------- montaggio ----------

    def titoli(self):
        t = [re.sub(r"^\d+\.\s*", "", m) for m in re.findall(r"^\s*##\s+(.+?)\s*$", self.richiesta, re.M)]
        if len(t) != 6:
            raise ErroreRegia(f"la richiesta dovrebbe elencare 6 sezioni, ne elenca {len(t)}")
        return t

    def da_fornire(self, contesto):
        """Le informazioni che servirebbero e che né la richiesta né la
        documentazione forniscono. Le individua il modello, come nel colpo
        unico: la regia non usa la classificazione della metodologia
        strutturata (obiezione 6 della revisione, ciclo 002)."""
        def valida(o):
            el = o["mancanti"]
            if not (3 <= len(el) <= 20) or not all(isinstance(e, str) and 3 < len(e) < 300 for e in el):
                raise ValueError("'mancanti' deve essere una lista di 3-20 voci testuali brevi")
            return el
        return self._passo("da_fornire", f"""{self.richiesta}

{self.estratto}

{contesto}

## Passo
Elenca le informazioni che servono per completare la valutazione secondo la metodologia e che NON sono
né nella documentazione né nella richiesta (per esempio dati di chi commissiona la valutazione, missione,
configurazione reale). Una voce per informazione, senza inventare valori.
JSON: {{"mancanti": ["...", "..."]}}""", valida)

    def _valida_riga(self, o, ammesse):
        """Valori di scala, riferimenti e campi di una riga; aggiunge i calcoli."""
        def scala(k, valori):
            v = o[k]
            if v not in valori:
                raise ValueError(f"'{k}' = {v!r} non è ammesso; valori ammessi: {', '.join(valori)}. È una stima "
                                 "obbligatoria dell'analista, non un dato della documentazione: scegli il valore più "
                                 "plausibile e dichiara l'assunzione nella motivazione")
            return v
        r = {k: scala(k, SCALA) for k in ("capability", "intent", "targeting", "likelihood_initiation",
                                          "severity", "likelihood_success", "impact")}
        r["relevance"] = scala("relevance", RILEVANZA)
        for k in ("threat_sources", "vulnerabilita", "motivazione"):
            r[k] = o[k]
        if not r["threat_sources"].strip() or NON_DOC.search(r["threat_sources"]):
            raise ValueError("'threat_sources' è la caratterizzazione dell'avversario fatta dall'analista, non un dato "
                             f"della documentazione: indica il tipo secondo la Table D-2 ({FONTI_D2}) e chi è in concreto")
        self._riferimenti(r["vulnerabilita"], ammesse, "vulnerabilita", 1)
        self._riferimenti(r["motivazione"], ammesse, "motivazione", 1)
        if "|" in r["vulnerabilita"] + r["threat_sources"]:
            raise ValueError("non usare il carattere |")
        r["overall"] = overall(r["likelihood_initiation"], r["likelihood_success"])
        r["risk"] = rischio(r["overall"], r["impact"])
        return r

    def monta(self, titoli, testi, righe, mancanti):
        """Markdown finale. `testi`: {indice sezione: testo con riferimenti S..}
        per le sezioni 0, 1, 2, 4; la 3 è la tabella, la 5 i segnaposto."""
        colonne = self.metodologia["tabelle"]["rischio_avversario"]["colonne"]
        tabella = ["| " + " | ".join(colonne) + " |", "|" + "---|" * len(colonne)]
        for i, r in enumerate(righe, 1):
            celle = [f"TE-{i:02d} — {r['evento']}", r["threat_sources"], r["capability"], r["intent"], r["targeting"],
                     r["relevance"], r["likelihood_initiation"], self.cita(r["vulnerabilita"]), r["severity"],
                     r["likelihood_success"], r["overall"], r["impact"], r["risk"]]
            tabella.append("| " + " | ".join(c.replace("\n", " ") for c in celle) + " |")
        motivazioni = "\n".join(f"- **TE-{i:02d}.** {self.cita(r['motivazione'])}" for i, r in enumerate(righe, 1))
        conteggio = {v: sum(r["risk"] == v for r in righe) for v in reversed(SCALA)}
        corpo4 = ("\n".join(tabella) + "\n\nRischi per livello: "
                  + ", ".join(f"{v} {n}" for v, n in conteggio.items() if n)
                  + ". Overall Likelihood e Risk sono calcolati con le Table G-5 e I-2.\n\n"
                  + "### Motivazioni dei valori\n\n" + motivazioni)
        corpo6 = elenco_da_fornire(mancanti)
        corpi = [self.cita(pulisci_sezione(testi[0])), self.cita(pulisci_sezione(testi[1])),
                 self.cita(pulisci_sezione(testi[2])), corpo4, self.cita(pulisci_sezione(testi[4])), corpo6]
        return "\n\n".join(f"## {i + 1}. {t}\n\n{c}" for i, (t, c) in enumerate(zip(titoli, corpi)))

    def esegui(self):
        """Braccio R: regia a piccoli passi."""
        titoli = self.titoli()
        elementi = self.elementi_ambito()
        righe, self.righe_fallite = [], []
        for el in elementi:
            try:
                eventi = self.eventi(el, [r["evento"] for r in righe], len(elementi))
            except ErroreRegia as e:
                self.righe_fallite.append({"elemento": el, "fase": "eventi", "errore": str(e)})
                continue
            for ev in eventi:
                try:
                    righe.append(self.riga(el, ev))
                except ErroreRegia as e:  # la riga si perde, il rapporto no; il conteggio resta
                    if str(e).startswith("budget"):
                        raise
                    self.righe_fallite.append({"elemento": el, "evento": ev["nome"], "errore": str(e)})
        if not righe:
            raise ErroreRegia("nessuna riga valida")
        sintesi = "\n".join(f"- {r['evento']} ({r['elemento']}): Overall {r['overall']}, impatto {r['impact']}, rischio {r['risk']}"
                            for r in righe)
        contesto = f"Elementi dell'ambito: {'; '.join(elementi)}\n\nRighe di rischio già valutate:\n{sintesi}"
        testi = {
            0: self.sezione(titoli[0], "Descrivi oggetto, elementi inclusi ed esclusi e confine.", contesto,
                            " ".join(elementi)),
            1: self.sezione(titoli[1], "Elenca assunzioni e vincoli; distingui ciò che la documentazione non "
                            "descrive (non documentato) da ciò che assumi assente nello scenario.", contesto,
                            "default optional configuration enabled disabled " + " ".join(elementi)),
            2: self.sezione(titoli[2], "Descrivi fattori di rischio, scale usate e come si combinano (G-5 per la "
                            "probabilità complessiva, I-2 per il rischio), e come hai scelto i valori.", contesto,
                            "parameter configuration default " + " ".join(elementi)),
            4: self.sezione(titoli[4], "Descrivi le incertezze principali e come influenzano le decisioni.",
                            contesto, "may depends optional configuration " + " ".join(elementi)),
        }
        testo = self.monta(titoli, testi, righe, self.da_fornire(contesto))
        return testo, {"braccio": "regia", "elementi": elementi, "righe": righe, "righe_fallite": self.righe_fallite,
                       "speso": self.speso()}

    def colpo_unico_assistito(self):
        """Braccio A1: una sola chiamata (più le correzioni), con tutte le frasi
        numerate, citazioni per numero, calcoli e montaggio fatti dal codice.
        Isola il valore del supporto deterministico dalla scomposizione."""
        titoli = self.titoli()
        tutte = {f.id for f in self.frasi}

        scartate = []

        def valida(o, tollerante=False):
            righe, errori = [], []
            if not (5 <= len(o["righe"]) <= 15):
                raise ValueError("servono da 5 a 15 righe di rischio")
            for n, x in enumerate(o["righe"], 1):
                try:
                    if len(x.get("evento", "")) < 10:
                        raise ValueError("'evento' deve descrivere l'evento di minaccia")
                    r = self._valida_riga(x, tutte)
                    righe.append(r | {"evento": x["evento"], "elemento": x.get("elemento", "")})
                except (ValueError, KeyError, TypeError) as e:
                    errori.append(f"riga {n}: {e}")
            if errori and not tollerante:
                raise ValueError("\n".join(errori))
            if not righe:
                raise ValueError("nessuna riga valida")
            scartate[:] = errori
            # In modalità tollerante si accetta ciò che si può montare senza
            # inventare niente: testi corti o senza citazioni sì, numeri di
            # frase inesistenti no (non avrebbero un testo da inserire).
            testi = {}
            for k, chiave in ((0, "ambito"), (1, "assunzioni"), (2, "modello"), (4, "incertezze")):
                t = o[chiave]
                if len(t.split()) < 40 and not tollerante:
                    raise ValueError(f"'{chiave}' troppo breve: almeno 80 parole")
                self._riferimenti(t, tutte, chiave, 0 if tollerante else 1)
                testi[k] = t
            mancanti = o["mancanti"]
            if not (3 <= len(mancanti) <= 20) and not tollerante:
                raise ValueError("'mancanti': da 3 a 20 voci")
            return testi, righe, mancanti
        prompt = f"""{self.richiesta}

{self.estratto}

## Frasi della documentazione (PX4 v1.17.0), numerate
{self._mostra(self.frasi)}

## Come rispondere
Non scrivere il Markdown: restituisci un JSON con i contenuti; il sistema monta il rapporto.
Cita le frasi SOLO per numero (S..), mai copiandone il testo. Non calcolare Overall Likelihood né Risk:
li calcola il sistema con G-5 e I-2. Testi delle sezioni in italiano, 120-300 parole ciascuno.
'mancanti': le informazioni necessarie che non sono né nelle frasi né nella richiesta, senza inventarle.
Per ogni riga, come nella regia a passi:
- 'vulnerabilita': vulnerabilità e condizioni predisponenti, citando le frasi (S..) che le mostrano; una protezione
  non documentata si dice come assenza documentata, non come certezza.
- 'motivazione': perché hai scelto quei valori di scala, 2-4 frasi, citando le frasi (S..).
- 'relevance': Confirmed/Expected solo se le frasi riportano attacchi osservati; altrimenti Possible o Predicted.
- 'threat_sources': tipo di avversario secondo la Table D-2 ({FONTI_D2}) e chi è in concreto.
I testi delle sezioni: niente titoli e niente tabelle (li aggiunge il sistema).
JSON: {{"ambito": "...", "assunzioni": "...", "modello": "...", "incertezze": "...",
"righe": [{{"evento": "...", "elemento": "elemento dell'ambito", "threat_sources": "...", "capability": "...",
"intent": "...", "targeting": "...", "relevance": "...", "likelihood_initiation": "...", "vulnerabilita": "... (S12)",
"severity": "...", "likelihood_success": "...", "impact": "...", "motivazione": "... (S40)"}}],
"mancanti": ["..."]}}"""
        try:
            testi, righe, mancanti = self._passo("colpo_unico_assistito", prompt, valida)
        except ErroreRegia:
            # Simmetria con la regia, che scarta le righe che non riesce a
            # correggere e tiene le altre: qui si tengono le righe valide
            # dell'ultima risposta, se le sezioni sono valide.
            ultima = next(t for t in reversed(self.tracce) if t["fase"] == "colpo_unico_assistito")
            try:
                testi, righe, mancanti = valida(_json(ultima["risposta_intera"]), tollerante=True)
            except (ValueError, KeyError, TypeError) as e:
                raise ErroreRegia(f"colpo_unico_assistito: anche tenendo le righe valide: {e}") from None
        return self.monta(titoli, testi, righe, mancanti), {"braccio": "a1", "righe": righe, "righe_scartate": scartate,
                                                            "speso": self.speso()}
