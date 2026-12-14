"""
BM25 e Reciprocal Rank Fusion — il recupero lessicale.

Esistono per un guasto misurato sul gold set: le domande che l'app non
recuperava affatto avevano il 100% dei chunk attesi dentro TABLE o FIGURE.
Il testo di una tabella non somiglia a una domanda, quindi il denso lo manca,
ma contiene identificatori esatti ("TABLE 2-2", "SAL 0", "§3.7") su cui il
lessicale è imbattibile: il chunk giusto di q20 è 206-esimo su 422 nel denso e
6-esimo nel BM25.

Qui si coprono solo le funzioni pure: nessun backend, nessun db/.
"""
import pytest

from lexical import BM25, K_RRF, rrf_fuse, tokenize


# ── tokenize ─────────────────────────────────────────────────────────────────

def test_tokenize_tiene_insieme_gli_identificatori():
    """
    È il punto di tutto il modulo: se "2-2" o "3.7" si spezzano, l'unico
    vantaggio del lessicale sul denso svanisce.
    """
    t = tokenize("Secondo TABLE 2-2 e il §3.7 del DO-326A")
    assert "2-2" in t
    assert "3.7" in t
    assert "do-326a" in t


def test_tokenize_normalizza_a_minuscolo():
    assert tokenize("TABLE Table table") == ["table", "table", "table"]


def test_tokenize_su_stringa_vuota():
    assert tokenize("") == []


def test_tokenize_scarta_la_punteggiatura_isolata():
    assert "?" not in tokenize("che cos'è un asset ?")


# ── BM25 ─────────────────────────────────────────────────────────────────────

CORPUS = [
    "la matrice di accettabilita del rischio riporta valori acceptable e unacceptable",
    "table 2-2 airworthiness risk acceptability matrix",
    "security assurance levels are additive a higher sal includes all objectives",
    "foreword questo documento e il prodotto congiunto di due comitati",
]


def bm() -> BM25:
    return BM25([tokenize(t) for t in CORPUS])


def test_trova_il_documento_col_termine_raro():
    top = bm().top("table 2-2", 1)
    assert top and top[0][0] == 1


def test_identificatore_esatto_batte_la_somiglianza_generica():
    """Una query con l'identificatore deve preferire il documento che lo porta."""
    ordine = [i for i, _ in bm().top("2-2", 4)]
    assert ordine[0] == 1


def test_query_senza_termini_in_comune_non_produce_nulla():
    """top() scarta i punteggi a zero: nessuna corrispondenza, nessun candidato."""
    assert bm().top("quebec romeo sierra", 4) == []


def test_punteggi_uno_per_documento():
    p = bm().punteggi("acceptable")
    assert len(p) == len(CORPUS)
    assert all(x >= 0 for x in p)


def test_termine_comunissimo_pesa_quasi_zero():
    """
    L'idf con smoothing non deve mai andare negativo: un termine presente in
    ogni documento non deve penalizzare chi lo contiene.
    """
    corpus = [tokenize("comune alpha"), tokenize("comune bravo"), tokenize("comune charlie")]
    b = BM25(corpus)
    assert all(x >= 0 for x in b.punteggi("comune"))


def test_top_rispetta_il_limite():
    assert len(bm().top("acceptable risk matrix documento", 2)) <= 2


def test_corpus_vuoto_non_esplode():
    b = BM25([])
    assert b.punteggi("qualsiasi") == []
    assert b.top("qualsiasi", 5) == []


def test_documento_vuoto_non_divide_per_zero():
    b = BM25([[], tokenize("alpha bravo")])
    p = b.punteggi("alpha")
    assert len(p) == 2 and p[1] > 0


# ── Reciprocal Rank Fusion ───────────────────────────────────────────────────

def test_rrf_premia_l_accordo_fra_liste():
    """
    Il motivo per cui si usa RRF invece del rango migliore: un elemento su cui
    due liste concordano deve battere il primo posto di una lista sola.
    """
    a = ["solo_primo", "concorde", "x"]
    b = ["y", "concorde", "z"]
    assert rrf_fuse(a, b)[0] == "concorde"


def test_rrf_una_lista_sola_ne_conserva_l_ordine():
    assert rrf_fuse(["a", "b", "c"]) == ["a", "b", "c"]


def test_rrf_unisce_senza_duplicare():
    out = rrf_fuse(["a", "b"], ["b", "c"])
    assert sorted(out) == ["a", "b", "c"]
    assert len(out) == len(set(out))


def test_rrf_e_deterministico_a_parita_di_punteggio():
    """Due esecuzioni devono dare lo stesso ordine, altrimenti il banco oscilla."""
    a, b = ["p", "q"], ["r", "s"]
    assert rrf_fuse(a, b) == rrf_fuse(a, b)


def test_rrf_liste_vuote():
    assert rrf_fuse([], []) == []
    assert rrf_fuse([], ["a"]) == ["a"]


def test_rrf_k_grande_appiattisce_le_differenze():
    """Con k molto grande i contributi si somigliano: l'accordo pesa ancora di più."""
    a = ["primo", "concorde"]
    b = ["altro", "concorde"]
    assert rrf_fuse(a, b, k=10_000)[0] == "concorde"


def test_costante_k_rrf_e_quella_convenzionale():
    assert K_RRF == 60


# ── normalizzazione guidata dal corpus (6 settembre) ─────────────────────────
#
# STORIA. q20 non e' mai stata recuperata da nessuna strategia. Il documento
# dice «Security Assurance Levels are additive» e quella parola compare in UN
# chunk su 461: e' la chiave che porta al gold al rango 1. La decomposizione
# traduce bene la domanda italiana ma scrive «additives», al plurale, e senza
# stemming i due token non si toccano. La chiave decisiva la buttava via una s.
#
# Non e' uno stemmer: si tenta il singolare SOLO se il token non e' in indice e
# il singolare si'. Cosi' non puo' mai far perdere una corrispondenza che c'era.

def _indice(*parole):
    """Un BM25 il cui vocabolario e' esattamente `parole`."""
    return BM25([list(parole)])


def test_il_plurale_trova_il_singolare_che_il_corpus_conosce():
    """Il caso q20, in una riga."""
    b = _indice("security", "levels", "are", "additive")
    assert b._al_singolare("additives") == "additive"


def test_un_token_gia_in_indice_non_si_tocca():
    """'levels' esiste davvero nel documento: guai a trasformarlo in 'level'."""
    b = _indice("levels", "level")
    assert b._al_singolare("levels") == "levels"


def test_se_il_singolare_non_esiste_si_lascia_com_e():
    b = _indice("tabella", "rischio")
    assert b._al_singolare("assets") == "assets"


def test_regola_ies():
    b = _indice("vulnerability", "policy")
    assert b._al_singolare("vulnerabilities") == "vulnerability"


def test_regola_es():
    b = _indice("matrix", "process")
    assert b._al_singolare("matrixes") == "matrix"


def test_non_accorcia_parole_cortissime():
    """'is', 'as', 'sal' non devono diventare 'i', 'a', 'sa'."""
    b = _indice("i", "a", "sa", "is", "as", "sal")
    for t in ("is", "as", "sal"):
        assert b._al_singolare(t) == t


def test_l_italiano_resta_intatto():
    """I documenti sono inglesi: i plurali italiani non sono in indice."""
    b = _indice("additive", "security")
    assert b._al_singolare("additivi") == "additivi"


def test_non_puo_far_perdere_una_corrispondenza():
    """
    La proprieta' di sicurezza: la normalizzazione e' puramente additiva. Un
    token che gia' segnava punti continua a segnarli.
    """
    b = BM25([["additive", "levels"], ["altro", "testo"]])
    prima = b.punteggi("levels")
    assert prima[0] > 0 and prima[0] >= prima[1]
