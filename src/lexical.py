"""
Recupero lessicale (BM25) e fusione con il recupero denso.

Esiste per un motivo misurato, non per completezza. Sul gold set di domande
reali (gold set interno, non pubblicato), le domande che l'app **non recuperava affatto**
avevano il 100% dei chunk attesi dentro TABLE o FIGURE — 8 su 8, contro il 56%
delle domande che riuscivano.

Il perché è meccanico: il testo di una tabella non somiglia a una domanda, e
l'embedding denso confronta somiglianze. Ma una tabella contiene identificatori
ESATTI — "TABLE 2-2", "SAL 0", "§3.7" — e su quelli un indice lessicale è
imbattibile. Il numero che riassume tutto:

    q20, chunk corretto:   206-esimo su 422 nel denso
                             6-esimo         nel BM25

Fondendo i due, sulle stesse 19 domande vere:

    denso + reranker  (prima)   recall@5 63.2%   MRR 0.467
    ibrido + reranker (dopo)    recall@5 78.9%   MRR 0.588

Per un RAG conta il recall@5 più del recall@1: decide se il chunk giusto entra
nel contesto, non se è primo. Quattro domande che prima non recuperavano nulla
(q01, q06, q17, q18) tornano ai ranghi 2-3.

⚠ Restano fuori le domande le cui tabelle sono state APPIATTITE in fase di
  ingest (26% dei chunk di DO-356A, misurato): lì non c'è strategia di
  recupero che tenga, il contenuto strutturato è già andato perso prima
  dell'indicizzazione.

BM25 è scritto qui a mano invece di aggiungere una dipendenza: sono venti
righe, è deterministico e non serve altro.
"""
import math
import re
from collections import Counter

# Costante convenzionale della Reciprocal Rank Fusion. Smorza il peso dei primi
# posti, così che l'ACCORDO fra due liste conti più del primo posto di una sola.
K_RRF = 60


def tokenize(testo: str) -> list[str]:
    """Token alfanumerici, con punti e trattini interni: tiene insieme '2-2', '§3.7', 'DO-326A'."""
    return re.findall(r"[a-zà-ù0-9][a-zà-ù0-9\-.]*", testo.lower())


class BM25:
    """BM25 Okapi. `documenti` è una lista di liste di token (già tokenizzate)."""

    def __init__(self, documenti: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = documenti
        self.N = len(documenti) or 1
        self.avgdl = (sum(len(d) for d in documenti) / self.N) or 1.0
        self.tf = [Counter(d) for d in documenti]
        df: Counter = Counter()
        for d in documenti:
            df.update(set(d))
        # idf con smoothing: mai negativo, così i termini comunissimi pesano ~0
        self.idf = {t: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for t, n in df.items()}

    def _al_singolare(self, t: str) -> str:
        """
        Il singolare di `t`, ma SOLO se il corpus lo conosce e il plurale no.

        ⚠ NASCE DA q20, mai recuperata da nessuna strategia (6 settembre). Il
        documento dice «Security Assurance Levels are **additive**», e quella
        parola compare in UN chunk su 461 — è la chiave che porterebbe al gold
        al rango 1. La decomposizione traduce bene la domanda italiana ma
        scrive «**additives**», al plurale, e senza stemming i due token non si
        toccano: la chiave decisiva veniva buttata via da una `s`.

        Non è uno stemmer: è una NORMALIZZAZIONE GUIDATA DAL CORPUS. Si tenta
        il singolare solo quando il token non esiste nell'indice e il singolare
        sì, quindi non può mai far perdere una corrispondenza che c'era. Le
        regole sono inglesi perché i documenti lo sono; l'italiano resta
        intatto (e i suoi plurali non sono in indice comunque).
        """
        if t in self.idf:
            return t
        for candidato in (t[:-3] + "y" if t.endswith("ies") and len(t) > 4 else None,
                          t[:-2] if t.endswith("es") and len(t) > 3 else None,
                          t[:-1] if t.endswith("s") and len(t) > 2 else None):
            if candidato and candidato in self.idf:
                return candidato
        return t

    def punteggi(self, query: str) -> list[float]:
        q = [self._al_singolare(t) for t in tokenize(query)]
        out = []
        for tf, doc in zip(self.tf, self.docs):
            dl = len(doc) or 1
            s = 0.0
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(s)
        return out

    def top(self, query: str, n: int) -> list[tuple[int, float]]:
        """Indici dei migliori n documenti con punteggio > 0, dal più alto."""
        p = self.punteggi(query)
        ordinati = sorted(range(len(p)), key=lambda i: p[i], reverse=True)
        return [(i, p[i]) for i in ordinati[:n] if p[i] > 0]


def rrf_fuse(*classifiche: list, k: int = K_RRF) -> list:
    """
    Reciprocal Rank Fusion di più classifiche (liste di chiavi, dalla migliore).

    Ritorna le chiavi ordinate per punteggio decrescente. A parità di punteggio
    l'ordine è deterministico: vince chi compare prima nella prima classifica in
    cui appare, così due esecuzioni danno sempre lo stesso risultato.

    Si usa RRF invece del "rango migliore fra le liste" perché quest'ultimo
    lascia che il primo posto di UNA lista scavalchi l'accordo di tutte le
    altre — misurato mentre si costruiva il pool del gold set.
    """
    punti: dict = {}
    primo: dict = {}
    for n_lista, classifica in enumerate(classifiche):
        for rango, chiave in enumerate(classifica, 1):
            punti[chiave] = punti.get(chiave, 0.0) + 1.0 / (k + rango)
            if chiave not in primo:
                primo[chiave] = (n_lista, rango)
    return sorted(punti, key=lambda c: (-punti[c], primo[c]))
