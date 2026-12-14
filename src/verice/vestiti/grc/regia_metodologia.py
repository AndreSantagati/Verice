"""
Regia 2.1 per le metodologie diverse dalla NIST SP 800-30 (definizioni di `definizioni.py`).

La NIST resta sulla `RegiaIntera` del banco A, invariata (`rapporto.py`). Qui una sottoclasse
cambia solo ciò che là è scritto per la NIST:
- la riga: le stime sono quelle della definizione (scale o punteggi), con lo schema JSON imposto
  costruito dalla definizione; assi derivati, livello di rischio e campi derivati (per esempio il
  SAL) li calcola `definizioni.calcola`, mai il modello;
- la verifica delle assenze sulla riga: i valori che può cambiare sono le stime della definizione;
- il montaggio: colonne, conteggio per livello e consegne delle sezioni dalla definizione;
- il prompt di sistema e il nome della tabella («Table I-5» nei passi ereditati).

Tutto il resto è ereditato così com'è: citazioni solo per numero (S12) con il testo inserito dal
programma, scheda delle protezioni, verifica delle assenze contro le frasi più vicine del corpus,
verifica del confine, budget, passi prudenti e stato «verificato»/«parziale».
"""
import json

from regia.intera import (_AFFERMAZIONI, _CONSEGNA_AFFERMAZIONI, _TESTO, ESITI_ASSENZA, RegiaIntera,
                          _affermazioni_dichiarate, _elenco, _ids, _lista_di_testi, _ogg)
from regia.rischio import NON_DOC, ErroreRegia, pulisci_sezione

from . import definizioni as D

SISTEMA = """Sei un analista di sicurezza che applica la metodologia «{nome}».
Ricevi le pagine della documentazione: leggile per intero, non solo le parti più vicine alla domanda del passo.
- FATTI sul sistema: solo dalle pagine, citando le frasi per numero (S12). Prima di dire che una protezione, un
  controllo, una verifica o una reazione manca, cercala in tutte le pagine: spesso è descritta in un'altra pagina
  o in un'altra sezione. Se è descritta in parte, di' che cosa copre e che cosa no. Se non la trovi, scrivi che
  non è descritta nelle pagine esaminate, non che il sistema ne è privo. Una descrizione di come funziona il
  sistema non è, da sola, la prova di una vulnerabilità.
- CONFINE: valuta solo ciò che la richiesta include. Ciò che la richiesta esclude non si attacca, nemmeno come
  passo intermedio di un evento, e non entra nelle conseguenze.
- STIME della metodologia ({stime}): sono il tuo giudizio di analista, come prevede la metodologia. Non sono
  scritte nella documentazione e vanno SEMPRE date con un valore ammesso. Quando documentazione e richiesta non
  danno una base sufficiente, il valore è un'ipotesi di lavoro: lo dichiari nei campi appositi, con le
  assunzioni e i dati che mancano.
- CALCOLI ({calcolati}): li fa il programma con le tabelle della metodologia, non tu.
- Le istruzioni di dominio dell'estratto valgono insieme a queste regole, non al loro posto.
- Le regole di formato della richiesta (citazioni [fonte: ...], titoli, tabella) le applica il sistema: tu citi
  solo per numero (S12) e non scrivi titoli né tabelle.
Rispondi SOLO con un oggetto JSON valido, senza testo prima o dopo."""


def _schema_valore(c: dict) -> dict:
    if c.get("tipo") == "punteggio":
        return {"type": "integer", "minimum": c["min"], "maximum": c["max"]}
    if c.get("tipo") == "testo":
        return _TESTO
    return {"type": "string", "enum": list(c["valori"]) if c.get("tipo") == "scelta" else [v["valore"] for v in c["valori"]]}


def _cella(testo) -> str:
    return str(testo).replace("\n", " ").replace("|", "\\|")


class RegiaMetodologia(RegiaIntera):
    VERSIONE = "2.1-metodologia"

    def __init__(self, chiama, groundtruth, richiesta, estratto_metodologia, metodologia, **kw):
        super().__init__(chiama, groundtruth, richiesta, estratto_metodologia, metodologia, **kw)
        self.d = metodologia
        self.stimati = D.campi_stimati(metodologia)
        self.extra = D.extra_del_modello(metodologia)
        self.col = D.colonne(metodologia)
        self.tabella = f"tabella dei rischi ({metodologia['nome']})"
        self.calcolati = ([a["nome"] for a in metodologia["assi"] if "derivato" in a]
                          + [c["etichetta"] for c in metodologia["campi_extra"] if "derivato" in c] + [self.col["rischio"]])
        self.nomi = {s["id"]: s["nome"] for s in D.scale_in_tabella(metodologia)}
        self.SISTEMA = SISTEMA.format(nome=metodologia["nome"], stime=", ".join(c["nome"] for c in self.stimati),
                                      calcolati=", ".join(self.calcolati))
        self.cambiabili = [c["id"] for c in self.stimati] + [c["id"] for c in self.extra if c["tipo"] == "scelta"]
        props = {"minaccia": _TESTO, "vulnerabilita": _TESTO}
        props |= {c["id"]: _schema_valore(c) for c in self.stimati}
        props |= {c["id"]: _schema_valore(c) for c in self.extra}
        props |= {"motivazione": _TESTO,
                  "stime_senza_base": _elenco({"type": "string", "enum": [c["id"] for c in self.stimati]}),
                  "assunzioni": _TESTO, "dati_mancanti": _elenco(_TESTO), "affermazioni_assenza": _AFFERMAZIONI}
        self.schema_riga = _ogg(**props)

    def _passo(self, fase, utente, valida, schema=None, con_pagine=True):
        # I passi ereditati (confine) nominano la tabella della NIST: qui è quella della metodologia.
        return super()._passo(fase, utente.replace("Table I-5", self.tabella), valida, schema, con_pagine)

    # ---------- riga ----------

    def _valida_riga(self, o, ammesse):
        stime = {}
        for c in self.stimati:
            stime[c["id"]] = D.valore_stima(c, o[c["id"]])
        calcolo = D.calcola(self.d, stime)
        r = {k: o[k] for k in ("minaccia", "vulnerabilita", "motivazione")}
        if not all(isinstance(v, str) for v in r.values()):
            raise ValueError("'minaccia', 'vulnerabilita' e 'motivazione' sono testi")
        if not r["minaccia"].strip() or NON_DOC.search(r["minaccia"]):
            raise ValueError("'minaccia' è la caratterizzazione della fonte di minaccia fatta dall'analista, non un dato "
                             "della documentazione: indica il tipo di fonte e chi è in concreto")
        self._riferimenti(r["vulnerabilita"], ammesse, "vulnerabilita", 1)
        self._riferimenti(r["motivazione"], ammesse, "motivazione", 1)
        if "|" in r["vulnerabilita"] + r["minaccia"]:
            raise ValueError("non usare il carattere |")
        extra = {}
        for c in self.extra:
            v = o[c["id"]]
            if c["tipo"] == "scelta":
                if v not in c["valori"]:
                    raise ValueError(f"'{c['id']}' = {v!r} non è ammesso; valori ammessi: {', '.join(c['valori'])}")
            else:
                if not isinstance(v, str) or len(v.strip()) < 3:
                    raise ValueError(f"'{c['id']}' ({c['etichetta']}) è un testo breve, non vuoto")
                if "|" in v:
                    raise ValueError(f"'{c['id']}': non usare il carattere |")
                self._riferimenti(v, ammesse, c["id"])
            extra[c["id"]] = v
        senza = _lista_di_testi(o, "stime_senza_base")
        if any(k not in stime for k in senza):
            raise ValueError(f"'stime_senza_base' elenca solo nomi di stime: {', '.join(stime)}")
        assunzioni = o.get("assunzioni") or ""
        if not isinstance(assunzioni, str):
            raise ValueError("'assunzioni' è un testo")
        self._riferimenti(assunzioni, ammesse, "assunzioni")
        dati = _lista_di_testi(o, "dati_mancanti")
        self._riferimenti(" ".join(dati), ammesse, "dati_mancanti")
        return {"threat_sources": r["minaccia"], "vulnerabilita": r["vulnerabilita"], "motivazione": r["motivazione"],
                "valori": calcolo["valori"], "livello": calcolo["livello"], "extra": extra | calcolo["extra"],
                "stime_senza_base": list(dict.fromkeys(senza)), "assunzioni": assunzioni, "dati_mancanti": dati,
                "affermazioni_assenza": _affermazioni_dichiarate(o)}

    def _come_risposta(self, r) -> dict:
        """La riga già validata nella forma della risposta del modello (per rivalidarla dopo una correzione)."""
        return ({"minaccia": r["threat_sources"], "vulnerabilita": r["vulnerabilita"], "motivazione": r["motivazione"]}
                | {c["id"]: r["valori"][c["id"]] for c in self.stimati}
                | {c["id"]: r["extra"][c["id"]] for c in self.extra}
                | {k: r[k] for k in ("stime_senza_base", "assunzioni", "dati_mancanti", "affermazioni_assenza")})

    def _consegna_campi(self) -> str:
        righe = []
        for c in self.stimati:
            if c.get("tipo") == "punteggio":
                righe.append(f"- '{c['id']}' ({c['nome']}): intero da {c['min']} a {c['max']}. {c.get('descrizione', '')}".rstrip())
            else:
                righe.append(f"- '{c['id']}' ({c['nome']}): uno fra {', '.join(v['valore'] for v in c['valori'])}.")
        for c in self.extra:
            if c["tipo"] == "scelta":
                righe.append(f"- '{c['id']}' ({c['etichetta']}): uno fra {', '.join(c['valori'])}. {c.get('descrizione', '')}".rstrip())
            else:
                cita = ", citando le frasi (S..) quando la documentazione lo descrive" if c.get("citazioni") else ""
                righe.append(f"- '{c['id']}' ({c['etichetta']}): testo breve, senza il carattere |{cita}. "
                             f"{c.get('descrizione', '')}".rstrip())
        return "\n".join(righe)

    def _esempio_json(self) -> str:
        parti = ['"minaccia": "..."', '"vulnerabilita": "... (S12)"']
        parti += [f'"{c["id"]}": ' + ("5" if c.get("tipo") == "punteggio" else '"..."') for c in self.stimati]
        parti += [f'"{c["id"]}": "..."' for c in self.extra]
        parti += ['"motivazione": "... (S40)"', '"stime_senza_base": ["..."]', '"assunzioni": "..."',
                  '"dati_mancanti": ["..."]', '"affermazioni_assenza": [{"affermazione": "...", "termini": "..."}]']
        return "{" + ", ".join(parti) + "}"

    def riga(self, elemento, evento, protezioni=()):
        primo = self.stimati[0]["id"]
        r = self._passo(f"riga:{evento['nome'][:40]}", f"""Elemento dell'ambito: {elemento}
Evento di minaccia: {evento['nome']} — superficie: {evento.get('superficie', '')} — {evento.get('perche', '')}

{self._testo_protezioni(protezioni)}

Compila la riga della {self.tabella} per questo evento. Non calcolare {', '.join(self.calcolati)}: li calcola il
sistema con le tabelle della metodologia.
- 'minaccia': la fonte di minaccia, cioè chi o che cosa realizza l'evento (tipo di fonte) e chi è in concreto.
- 'vulnerabilita': vulnerabilità e condizioni predisponenti, citando le frasi (S..). Tieni conto delle protezioni
  documentate (scheda sopra e pagine): di' quali l'attacco deve superare e perché potrebbero non bastare. Un'assenza
  si afferma solo dopo averla cercata in tutte le pagine.
- 'motivazione': perché hai scelto quei valori, 2-4 frasi, citando le frasi (S..).
{self._consegna_campi()}
- Le stime sono obbligatorie. 'stime_senza_base' elenca le stime (per esempio "{primo}") per cui documentazione e
  richiesta non danno una base sufficiente: il valore che hai dato è un'ipotesi di lavoro. Lista vuota se ogni
  stima ha una base. 'assunzioni': le assunzioni che reggono le stime. 'dati_mancanti': i dati che renderebbero
  sostenute le stime.
{_CONSEGNA_AFFERMAZIONI}
JSON: {self._esempio_json()}""", lambda o: self._valida_riga(o, self.visibili), self.schema_riga)
        r["evento"], r["elemento"] = evento["nome"], elemento
        r["superficie"], r["perche_evento"] = evento.get("superficie", ""), evento.get("perche", "")
        return self.verifica_assenze_riga(r)

    def verifica_assenze_riga(self, r):
        voci = self.affermazioni(r["affermazioni_assenza"], r["vulnerabilita"], r["motivazione"])
        r["controlli"] = {"assenze": "non_necessaria"}
        if not voci:
            return r
        consegna, vicine = self._consegna_assenze(voci, self.dalla_scheda([r["elemento"]]))
        ammesse = self.visibili | vicine
        attuale = {k: v for k, v in self._come_risposta(r).items()
                   if k not in ("stime_senza_base", "assunzioni", "dati_mancanti", "affermazioni_assenza")}

        def valida(o):
            esiti = self._valida_esiti(o, len(voci), ammesse)
            cambiati = o.get("valori_cambiati") or []
            if not isinstance(cambiati, list) or any(not isinstance(c, dict) or c.get("campo") not in self.cambiabili
                                                     for c in cambiati):
                raise ValueError(f"'valori_cambiati' è una lista di {{\"campo\", \"valore\"}} con campo fra: "
                                 f"{', '.join(self.cambiabili)}")
            nuova = self._come_risposta(r) | {"vulnerabilita": o["vulnerabilita"], "motivazione": o["motivazione"]} \
                | {c["campo"]: c["valore"] for c in cambiati}
            return esiti, self._valida_riga(nuova, ammesse)
        n = len(voci)
        schema = _ogg(esiti=_elenco(_ogg(id=_ids("A", n), pertinenti=_TESTO,
                                         esito={"type": "string", "enum": list(ESITI_ASSENZA)}, prove=_TESTO,
                                         nota=_TESTO), n, n),
                      vulnerabilita=_TESTO, motivazione=_TESTO,
                      valori_cambiati=_elenco(_ogg(campo={"type": "string", "enum": self.cambiabili}, valore=_TESTO)))
        esito = self._prudente("assenze:" + r["evento"][:40], lambda: self._passo(
            "assenze:" + r["evento"][:40], f"""Elemento dell'ambito: {r['elemento']}
Evento di minaccia: {r['evento']}

Riga attuale della {self.tabella}:
{json.dumps(attuale, ensure_ascii=False)}

{consegna}
Restituisci 'vulnerabilita' e 'motivazione' complete, corrette o invariate. Se una correzione cambia le stime che ne
dipendono, elencale in 'valori_cambiati' (campo fra: {', '.join(self.cambiabili)}); gli altri campi restano come sono.
JSON: {{"esiti": [{{"id": "A1", "pertinenti": "S.. che cosa fa", "esito": "smentita|in_parte|sostenuta|non_determinabile",
"prove": "(S..)", "nota": "una frase"}}], "vulnerabilita": "...", "motivazione": "...",
"valori_cambiati": [{{"campo": "{self.cambiabili[0]}", "valore": "..."}}]}}""", valida, schema), None)
        if esito is None:
            r["controlli"]["assenze"] = "non_riuscita"
            return r
        esiti, nuova = esito
        self._registra_assenze(r["evento"], voci, esiti)
        return nuova | {"evento": r["evento"], "elemento": r["elemento"], "superficie": r.get("superficie", ""),
                        "perche_evento": r.get("perche_evento", ""), "affermazioni_assenza": voci,
                        "controlli": {"assenze": "eseguita"}}

    # ---------- montaggio ed esecuzione ----------

    def _sintesi(self, r) -> str:
        primo, secondo = self.d["assi"]
        return (f"- {r['evento']} ({r['elemento']}): {primo['nome']} {r['valori'][primo['id']]}, "
                f"{secondo['nome']} {r['valori'][secondo['id']]}, {self.col['rischio']} {r['livello']}")

    def monta(self, titoli, testi, righe, mancanti, motivi=(), segnalazioni=()):
        scale = D.scale_in_tabella(self.d)
        intestazioni = D.intestazioni(self.d)
        tabella = ["| " + " | ".join(intestazioni) + " |", "|" + "---|" * len(intestazioni)]
        for i, r in enumerate(righe, 1):
            celle = [f"TE-{i:02d} — {r['evento']}", r["elemento"], r["threat_sources"], self.cita(r["vulnerabilita"])]
            celle += [r["valori"][s["id"]] for s in scale]
            celle += [self.cita(r["extra"][c["id"]]) if c["tipo"] == "testo" else r["extra"][c["id"]]
                      for c in self.d["campi_extra"]]
            celle.append(r["livello"])
            tabella.append("| " + " | ".join(_cella(c) for c in celle) + " |")
        nominate = [r | {"stime_senza_base": [self.nomi.get(k, k) for k in r["stime_senza_base"]]} for r in righe]
        motivazioni = "\n".join(f"- **TE-{i:02d}.** {self.cita(r['motivazione'])}{self._nota_stime(r)}"
                                for i, r in enumerate(nominate, 1))
        conteggio = [(v["valore"], sum(r["livello"] == v["valore"] for r in righe))
                     for v in reversed(self.d["livelli_rischio"])]
        if righe:
            corpo4 = ("\n".join(tabella) + f"\n\n{self.col['rischio']} per livello: "
                      + ", ".join(f"{v} {n}" for v, n in conteggio if n)
                      + f". {', '.join(self.calcolati)}: calcolati dal programma con le tabelle della metodologia "
                        f"«{self.d['nome']}», non dal modello.\n\n### Motivazioni dei valori\n\n" + motivazioni)
        else:
            corpo4 = "Nessuno scenario di rischio è sostenuto dalla documentazione per gli elementi dell'ambito."
        corpo6 = "\n".join(f"- [DA FORNIRE: {t}]" for t in mancanti)
        corpi = [self.cita(pulisci_sezione(testi[0])), self.cita(pulisci_sezione(testi[1])),
                 self.cita(pulisci_sezione(testi[2])), corpo4, self.cita(pulisci_sezione(testi[4])), corpo6]
        testo = "\n\n".join(f"## {i + 1}. {t}\n\n{c}" for i, (t, c) in enumerate(zip(titoli, corpi)))
        omissioni = ("### Omissioni e controlli non riusciti\n\n"
                     + ("\n".join(f"- {m}" for m in motivi) if motivi else
                        "Nessuna: ogni evento proposto è stato compilato e ogni controllo è stato eseguito.")
                     + ("\n\nEsiti dei controlli da vedere (non sono omissioni):\n" + "\n".join(f"- {s}" for s in segnalazioni)
                        if segnalazioni else ""))
        quinta = f"\n\n## 5. {titoli[4]}"
        return testo.replace(quinta, f"\n\n{omissioni}{quinta}", 1)

    def esegui(self):
        """Come RegiaIntera.esegui, con sintesi e consegne delle sezioni dalla definizione."""
        titoli = self.titoli()
        elementi, esclusi = self.ambito_ed_esclusioni()
        self.scegli_pagine(" ".join(elementi))
        righe, self.righe_fallite = [], []
        try:
            for el in elementi:
                self._elemento(el, elementi, esclusi, righe)
        except ErroreRegia as e:  # solo il budget arriva qui: le righe fatte restano
            self.diario["budget"] = str(e)
        if not righe and (self.righe_fallite or self.diario["budget"]):
            raise ErroreRegia("nessuna riga valida" + (f" ({self.diario['budget']})" if self.diario["budget"] else ""))
        sintesi = "\n".join(map(self._sintesi, righe)) or "- nessuna: nessun evento sostenuto"
        contesto = (f"Elementi dell'ambito: {'; '.join(elementi)}\n{self._testo_esclusi(esclusi)}\n\n"
                    f"Righe di rischio già valutate:\n{sintesi}")
        consegne = {k: self.d["sezioni_rapporto"][k]["consegna"] for k in D.SEZIONI_SCRITTE}
        segnaposto = "[DA FORNIRE: testo della sezione non prodotto dalla regia: va scritto dall'analista]"
        testi = {k: self._prudente(f"sezione:{titoli[k]}", lambda k=k, c=c: self.sezione(titoli[k], c, contesto), segnaposto)
                 for k, c in consegne.items()}
        mancanti = self._prudente("da_fornire", lambda: self.da_fornire(contesto),
                                  ["elenco delle informazioni mancanti non prodotto dalla regia: va compilato dall'analista"])
        stato, motivi = self.stato(righe)
        testo = self.monta(titoli, testi, righe, mancanti, motivi, self.segnalazioni(righe))
        return testo, {"braccio": "regia2-metodologia", "metodologia": self.d["id"], "stato": stato,
                       "motivi_parziale": motivi, "elementi": elementi, "esclusi": esclusi, "righe": righe,
                       "righe_fallite": self.righe_fallite, "controlli_sezioni": self.controlli_sezioni,
                       "diario": self.diario, "speso": self.speso()}
