"""scripts/prova_estrazione_campi.py: lettore di quantità, regole di verdetto, impronte, ripresa e condizioni.
Offline: il modello è una funzione finta. Le frasi sono inventate: le 190 coppie non si usano per provare il codice."""
import importlib.util
import json
import sys
from fractions import Fraction
from pathlib import Path

import httpx
import pytest

RADICE = Path(__file__).resolve().parents[1]


def _carica():
    spec = importlib.util.spec_from_file_location("prova_estrazione_campi", RADICE / "scripts" / "prova_estrazione_campi.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["prova_estrazione_campi"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


P = _carica()


# ── quantità e operatori ────────────────────────────────────────────────────

@pytest.mark.parametrize("testo,famiglia,valore,operatore", [
    ("Il libro si rende entro 20 giorni", "giorni", 20, "<="),
    ("almeno tre settimane", "giorni", 21, ">="),
    ("non inferiore a 8 caratteri", "caratteri", 8, ">="),
    ("la multa non è superiore a 1.500 EUR", "eur", 1500, "<="),
    ("fino a 5 milioni di euro", "eur", 5_000_000, "<="),
    ("un'ora e mezza", "ore", 5400, ""),
    ("entro mezz'ora", "ore", 1800, "<="),
    ("più di 2,5 ore", "ore", 9000, ">"),
    ("no more than 1,200 seconds", "ore", 1200, "<="),
    ("within five business days", "giorni_lavorativi", 5, "<="),
    ("16 characters or longer", "caratteri", 16, ">="),
    ("Le chiavi non possono avere meno di 12 caratteri", "caratteri", 12, ">="),
    ("È vietato tenere il libro oltre 40 giorni", "giorni", 40, "<="),
    ("Do not borrow more than 6 books", "generica", 6, "<="),
    ("un anno", "mesi", 12, ""),
])
def test_quantita(testo, famiglia, valore, operatore):
    (q,) = P.quantita(testo)
    assert (q["famiglia"], q["valore"], q["operatore"]) == (famiglia, Fraction(valore), operatore)


@pytest.mark.parametrize("testo", ["ai sensi degli articoli da 7 a 12", "the rules in paragraph 4", "Regolamento (UE) 2031/77",
                                   "un socio presenta una richiesta", "once the loan is closed"])
def test_riferimenti_e_articoli_non_sono_quantita(testo):
    assert P.quantita(testo) == []


def test_intervallo_eredita_unita():
    a, b = P.quantita("da 5 a 9 giorni")
    assert (a["valore"], a["operatore"], b["valore"], b["operatore"]) == (5, ">=", 9, "<=")
    assert a["famiglia"] == b["famiglia"] == "giorni"


@pytest.mark.parametrize("bozza,fonte,valore,operatore", [
    ("entro 90 minuti", "entro un'ora e mezza", "uguale", "uguale"),
    ("entro 28 giorni", "non oltre quattro settimane", "uguale", "uguale"),
    ("entro 30 giorni", "entro un mese", "diverso", "uguale"),
    ("entro 48 ore", "entro 2 giorni", "incerto", "uguale"),
    ("entro 5 giorni", "entro 5 giorni lavorativi", "diverso", "uguale"),
    ("almeno 10 libri", "al massimo 10 libri", "uguale", "diverso"),
    ("dopo 10 avvisi", "dopo al massimo 10 avvisi", "uguale", "incerto"),
    ("almeno una volta al mese", "almeno ogni mese", "uguale", "uguale"),
    ("tre volte al giorno", "ogni 8 ore", "diverso", "uguale"),
    ("entro il 3 maggio 2031", "entro il 3 maggio 2032", "diverso", "uguale"),
    ("il socio paga", "il socio versa la quota", "assente", "assente"),
])
def test_confronto_quantita(bozza, fonte, valore, operatore):
    r = P.confronta_quantita(bozza, fonte)
    assert (r["valore"], r["operatore"]) == (valore, operatore)


def test_quantita_della_fonte_non_ripresa():
    assert P.confronta_quantita("entro 5 giorni", "entro 5 giorni e almeno 2 copie")["fonte_non_ripresa"] == ["2"]


@pytest.mark.parametrize("bozza,fonte,atteso", [
    ("Il socio restituisce il libro.", "Il socio deve restituire il libro.", "uguale"),
    ("Il socio può restituire il libro.", "Il socio restituisce il libro.", "diverso"),
    ("The member should return it.", "The member shall return it.", "diverso"),
    ("Il socio non può prestare il libro.", "Il socio può prestare il libro.", "diverso"),
])
def test_obbligo(bozza, fonte, atteso):
    assert P.confronta_obbligo(bozza, fonte, "", "", P.confronta_quantita(bozza, fonte)) == atteso


# ── verdetto ────────────────────────────────────────────────────────────────

COPPIA = {"id": "X1", "clausola": "k1", "bozza": "Regolamento: Il socio rende il libro entro 20 giorni dal prestito.",
          "fonte": "Il libro è reso dal socio entro 20 giorni dal prestito.", "documento_bozza": "Regolamento",
          "documento_fonte": "Regolamento", "etichetta": "coerente", "tipo": "C3", "riferimento": "art. SEGRETO",
          "campo_alterato": "SEGRETO", "span_fonte": "SEGRETO", "span_bozza": "SEGRETO"}


def risposta(**cambi):
    base = {"soggetto": ("Il socio", "dal socio"), "azione": ("rende", "è reso"), "oggetto": ("il libro", "Il libro"),
            "destinatario": ("", ""), "obbligo": ("rende", "è reso"), "operatore": ("entro", "entro"), "valore": ("20", "20"),
            "unita": ("giorni", "giorni"), "evento": ("dal prestito", "dal prestito"), "condizioni": ("", "")}
    d = {c: {"passo_bozza": b, "passo_fonte": f, "relazione": "uguale"} for c, (b, f) in base.items()}
    for c, (b, f, r) in cambi.items():
        d[c] = {"passo_bozza": b, "passo_fonte": f, "relazione": r}
    return d


def esito(d, **c):
    return P.verdetto_campi(d, COPPIA | c)["esito"]


def test_verdetto_coerente():
    assert esito(risposta()) == "coerente"


def test_passo_inventato_si_astiene():
    v = P.verdetto_campi(risposta(evento=("dal prestito", "dalla restituzione", "diverso")), COPPIA)
    assert v["esito"] == P.NON_DECISO and v["motivo"] == "passo non letterale: evento"


def test_numero_diverso_vince_sul_modello():
    assert esito(risposta(), fonte=COPPIA["fonte"].replace("20", "15")) == P.NON_DECISO     # «20» non è nella fonte
    d = risposta(valore=("20", "15", "uguale"))
    assert esito(d, fonte=COPPIA["fonte"].replace("20", "15")) == "errore"


def test_conversione_esatta_vince_sul_modello():
    d = risposta(valore=("20", "480", "diverso"), unita=("giorni", "minuti", "diverso"))
    assert esito(d, bozza="Il socio rende il libro entro 8 ore dal prestito.".replace("8 ore", "20 giorni"),
                 fonte="Il libro è reso dal socio entro 480 minuti dal prestito.") == "errore"
    d = risposta(valore=("8", "480", "diverso"), unita=("ore", "minuti", "diverso"))
    assert esito(d, bozza="Il socio rende il libro entro 8 ore dal prestito.",
                 fonte="Il libro è reso dal socio entro 480 minuti dal prestito.") == "coerente"


def test_un_campo_errore_due_non_riferibile():
    f = "Il libro è reso dal tutore entro 20 giorni dal rinnovo."
    assert esito(risposta(soggetto=("Il socio", "dal tutore", "diverso")), fonte=f.replace("rinnovo", "prestito")) == "errore"
    assert esito(risposta(soggetto=("Il socio", "dal tutore", "diverso"), evento=("dal prestito", "dal rinnovo", "diverso")),
                 fonte=f) == "non_riferibile"


def test_condizione_tolta_e_risposte_contraddittorie():
    f = "Il libro è reso dal socio entro 20 giorni dal prestito, salvo proroga."
    assert esito(risposta(condizioni=("", "salvo proroga", "assente_in_bozza")), fonte=f) == "errore"
    assert esito(risposta(condizioni=("", "salvo proroga", "uguale")), fonte=f) == P.NON_DECISO
    assert esito(risposta(evento=("dal prestito", "dal prestito", "diverso"))) == P.NON_DECISO


def test_azione_generica_o_stesso_verbo():
    b, f = "La consegna avviene entro 20 giorni.", "Consegna entro 20 giorni."
    vuoti = {c: ("", "", "uguale") for c in ("soggetto", "obbligo", "evento")}
    d = risposta(**vuoti, oggetto=("La consegna", "Consegna", "uguale"), azione=("avviene", "", "assente_in_fonte"))
    assert esito(d, bozza=b, fonte=f) == "coerente"
    senza_obbligo = ("", "", "uguale")
    d = risposta(obbligo=senza_obbligo, azione=("rende", "è reso", "diverso"))
    assert P.verdetto_campi(d, COPPIA)["diversi"] == ["azione"]                         # radici diverse: decide il modello
    d = risposta(obbligo=senza_obbligo, azione=("consegna", "è consegnato", "diverso"))
    v = P.verdetto_campi(d, COPPIA | {"bozza": COPPIA["bozza"].replace("rende", "consegna"),
                                      "fonte": COPPIA["fonte"].replace("reso", "consegnato")})
    assert v["esito"] == P.NON_DECISO and v["dubbi"] == ["azione: stesso verbo dichiarato diverso"]


def test_quantita_o_negazione_taciute_non_passano():
    assert esito(risposta(), fonte=COPPIA["fonte"][:-1] + " e dopo 2 avvisi.") == P.NON_DECISO
    assert esito(risposta(azione=("rende", "è reso", "uguale")), fonte="Il libro non è reso dal socio entro 20 giorni dal prestito.") \
        == P.NON_DECISO


@pytest.mark.parametrize("dato", [None, {}, {"soggetto": 1}, risposta(azione=("rende", "è reso", "forse"))])
def test_json_non_valido_si_astiene(dato):
    assert P.verdetto_campi(dato, COPPIA)["esito"] == P.NON_DECISO


# ── bracci ──────────────────────────────────────────────────────────────────

class Finto:
    def __init__(self, *risposte):
        self.risposte, self.viste = list(risposte), []

    def __call__(self, motore, modello, messaggi, **kw):
        self.viste.append((messaggi, kw))
        r = self.risposte.pop(0) if len(self.risposte) > 1 else self.risposte[0]
        if isinstance(r, Exception):
            raise r
        return r, {"motivo": "stop", "token_letti": 1, "token_generati": 1}


VA_OK = json.dumps({"motivazione": "x", "id_evidenza": "E1", "valore_fonte": "20 giorni", "valore_affermato": "20 giorni", "esito": "supportata"})


@pytest.mark.parametrize("braccio,risposte,chiamate", [("oggi", [VA_OK], 1), ("campi", [json.dumps(risposta())], 1),
                                                       ("campi_libero", ["analisi", json.dumps(risposta())], 2)])
def test_bracci_stesse_opzioni_e_nessuna_fuga(braccio, risposte, chiamate):
    f = Finto(*risposte)
    ch = P.Chiamante(None, "m", f)
    assert P.esegui_braccio(braccio, COPPIA, ch)["esito"] == "coerente"
    assert len(ch.registro) == len(f.viste) == chiamate
    for messaggi, kw in f.viste:
        assert "SEGRETO" not in json.dumps(messaggi) and "C3" not in json.dumps(messaggi)
        assert (kw["temperatura"], kw["seed"], kw["finestra"]) == (0.0, P.OPZIONI["seed"], P.OPZIONI["finestra"])


def test_tempo_scaduto_non_deciso_rete_ripetuta_una_volta():
    ch = P.Chiamante(None, "m", Finto(httpx.ReadTimeout("x")))
    assert P.esegui_braccio("campi", COPPIA, ch)["esito"] == P.NON_DECISO and len(ch.registro) == 1
    ch = P.Chiamante(None, "m", Finto(httpx.ConnectError("x"), json.dumps(risposta())))
    assert P.esegui_braccio("campi", COPPIA, ch)["esito"] == "coerente" and ch.registro[0]["ripetuta"]
    for braccio in P.BRACCI:
        with pytest.raises(P.ServerCaduto):
            P.esegui_braccio(braccio, COPPIA, P.Chiamante(None, "m", Finto(httpx.ConnectError("x"))))


# ── impronte, ripresa, rapporto ─────────────────────────────────────────────

class MotoreFinto:
    tipo, url, versione = "ollama", "http://127.0.0.1:1", "0"
    digests = {m: "d" for m in P.MODELLI}


@pytest.fixture
def cartella(tmp_path):
    coppie = [COPPIA | {"id": f"X{i}", "clausola": f"k{i}", "lingua": "it", "dominio": "norme"} for i in range(4)]
    for n in ("coppie.json", "sviluppo.json"):
        (tmp_path / n).write_text(json.dumps({"coppie": coppie}), encoding="utf-8")
    P._scrivi(tmp_path / "impronte.json", {"file": {n: P._sha(tmp_path / n) for n in ("coppie.json", "sviluppo.json")}})
    return tmp_path


def _fn(motore, modello, messaggi, *, schema_json=None, **kw):
    testo = "analisi" if schema_json is None else VA_OK if "esito" in schema_json["properties"] else json.dumps(risposta())
    return testo, {"motivo": "stop"}


def _misura(cartella, fn=_fn):
    return P.esegui("misura", list(P.MODELLI), cartella, motore=MotoreFinto(), fn=fn, cartella=cartella)


def test_misura_rifiuta_impronte_sbagliate(cartella):
    with pytest.raises(SystemExit, match="non è congelato"):
        _misura(cartella)
    P.congela_codice(cartella)
    imp = json.loads((cartella / "impronte_codice.json").read_text(encoding="utf-8"))
    imp["file"][P.FILE_CODICE[0]] = "0"
    P._scrivi(cartella / "impronte_codice.json", imp)
    with pytest.raises(SystemExit, match="codice cambiato"):
        _misura(cartella)
    (cartella / "coppie.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="impronte dei dati"):
        _misura(cartella)
    assert not (cartella / "esecuzioni_misura.jsonl").exists()


def test_misura_riprende_e_non_ripete(cartella):
    P.congela_codice(cartella)
    n = 0

    def cade(*a, **k):
        nonlocal n
        n += 1
        if n > 9:
            raise httpx.ConnectError("giù")
        return _fn(*a, **k)

    with pytest.raises(SystemExit, match="riprendere"):
        _misura(cartella, cade)
    with pytest.raises(SystemExit, match="incompleta"):
        P.riepiloga("misura", cartella, cartella)
    prima = P.leggi_esecuzioni(cartella / "esecuzioni_misura.jsonl")[1]
    _misura(cartella)
    dopo = P.leggi_esecuzioni(cartella / "esecuzioni_misura.jsonl")[1]
    assert dopo[:len(prima)] == prima and len(dopo) == 2 * 3 * 4
    assert len({(r["modello"], r["braccio"], r["coppia"]) for r in dopo}) == 24
    with pytest.raises(SystemExit, match="già cominciata"):
        P.congela_codice(cartella)
    r = P.riepiloga("misura", cartella, cartella)
    assert r["decisione"].startswith("non passa")
    assert "non passa" in P.rapporto_md(r)


def test_ripresa_rifiuta_pesi_diversi(cartella):
    P.congela_codice(cartella)
    _misura(cartella)
    altro = MotoreFinto()
    altro.digests = {m: "altro" for m in P.MODELLI}
    with pytest.raises(SystemExit, match="non si riprende"):
        P.esegui("misura", list(P.MODELLI), cartella, motore=altro, fn=_fn, cartella=cartella)


def test_condizioni_e_decisione():
    buono = {"falsi_coerenti": 0, "sbagliate": 9, "decise": 114, "coerenti_riconosciute": 35, "errori_segnalati": 60}
    vince = {"vinte": 18, "perse": 7, "p": round(P.test_segni(18, 7), 4)}
    assert all(P.condizioni(buono, vince).values())
    for k, v in (("falsi_coerenti", 1), ("sbagliate", 10), ("decise", 113), ("coerenti_riconosciute", 34), ("errori_segnalati", 59)):
        assert not all(P.condizioni(buono | {k: v}, vince).values())
    assert not all(P.condizioni(buono, {"vinte": 7, "perse": 18, "p": vince["p"]}).values())
    assert not all(P.condizioni(buono, {"vinte": 17, "perse": 8, "p": round(P.test_segni(17, 8), 4)}).values())
    assert [P.decisione({"qwen3.5:4b": a, "qwen3.5:9b": b}).split(":")[0] for a, b in ((1, 1), (0, 1), (1, 0), (0, 0))] == \
        ["passa su entrambi i modelli", "passa solo sul 9B", "passa solo sul 4B", "non passa"]


def test_due_classi():
    assert P._giusta("non_riferibile", "errore") and P._giusta("errore", "non_riferibile") and P._giusta("coerente", "coerente")
    assert not P._giusta("coerente", "errore") and not P._giusta(P.NON_DECISO, "errore")


def test_dati_congelati_del_repo():
    P.controlla_dati()
    assert len(P.carica_coppie("misura")) == 190 and len(P.carica_coppie("sviluppo")) == 20
