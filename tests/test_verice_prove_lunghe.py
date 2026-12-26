"""Prove lunghe (prove_lunghe.py), lavoro in sottofondo (sottofondo.py), persistenza e rotte.

Tutto offline: il motore è una funzione finta, il computer «libero» è un orologio finto."""
import hashlib
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import calibrazione as C
from verice import hardware as H
from verice import motori
from verice import prove_lunghe as P
from verice import sottofondo as S
from verice.motori import Motore, Scaricamento, StrumentiNonSupportati
from verice.server import crea_app

GIB = 2 ** 30
URL = "http://127.0.0.1:11434"
OLLAMA = Motore("ollama", "Ollama", URL, ["m:1"], versione="0.40.24")
DOCUMENTI = ("documento_16k", "documento_32k")
IMPRONTE = {"documento_16k": "d3ce0d7a25e4f3bb", "documento_32k": "6d62999d2ea756b7"}


def righe(prova="documento_16k", variante=1, **cambi):
    """Le risposte giuste, con le eventuali sostituzioni `d1="…"`."""
    domande = P.documento(prova, variante)["domande"]
    giuste = [P.NON_INDICATO if d["atteso"] is None else str(d["atteso"]) for d in domande]
    return "\n".join(f"{i}: {cambi.get(f'd{i}', g)}" for i, g in enumerate(giuste, start=1))


# ---------- documento ----------

def test_il_documento_e_sempre_lo_stesso():
    """Cambiarlo vuol dire cambiare prova: insieme all'impronta va alzata VERSIONE_PROVE_LUNGHE."""
    impronte = {p: hashlib.sha256(json.dumps(P.messaggi_documento(p), ensure_ascii=False).encode()).hexdigest()[:16]
                for p in DOCUMENTI}
    assert (C.VERSIONE_PROVE_LUNGHE, impronte) == (2, IMPRONTE)


@pytest.mark.parametrize("prova", DOCUMENTI)
def test_il_documento_sta_nella_finestra_con_la_risposta(prova):
    """Anche con il tokenizzatore più sfavorevole (2,8 caratteri per token), e occupa almeno due terzi."""
    messaggi = P.messaggi_documento(prova)
    assert motori.stima_token_prudente(messaggi) + P.MAX_TOKEN_DOCUMENTO < P.FINESTRE[prova]
    assert motori.stima_token(messaggi) > P.FINESTRE[prova] * 2 / 3


@pytest.mark.parametrize("prova", DOCUMENTI)
def test_i_fatti_da_unire_stanno_lontani_e_il_contorno_non_li_contraddice(prova):
    articoli = P.documento(prova)["testo"].split("\n\n")[1:]
    generale = [i for i, a in enumerate(articoli) if "termine generale" in a]
    deroghe = [i for i, a in enumerate(articoli) if "n deroga" in a]
    assert len(generale) == 1 and len(deroghe) == 2
    assert deroghe[0] - generale[0] > len(articoli) / 4 and deroghe[1] - deroghe[0] > len(articoli) / 4
    # I rimandi puntano agli articoli giusti, e nessun altro articolo dà un termine alle pratiche.
    numero = articoli[generale[0]].split("\n")[0].lower().replace("articolo ", "")
    assert f"in deroga all'articolo {numero}," in articoli[deroghe[0]]
    assert sum("pratiche" in a and "i conservano" in a and "mesi" in a for a in articoli) == 4


def test_le_risposte_attese_sono_distinguibili_dalla_regola_generale():
    for prova in DOCUMENTI:
        domande = P.documento(prova)["domande"]
        assert len(domande) == 8 and sum(d["atteso"] is None for d in domande) == 2
        assert all(d["atteso"] != d["generale"] for d in domande if d["generale"] is not None)


def test_risposte_giuste_valgono_cento():
    for prova in DOCUMENTI:
        e = P.valuta_documento(prova, righe(prova))
        assert (e["punteggio"], e["giuste"], e["motivo"]) == (100.0, 8, "")


def test_la_regola_generale_vale_meno_del_rifiuto():
    generale = next(d["generale"] for d in P.documento("documento_16k")["domande"] if d["generale"])
    sicura = P.valuta_documento("documento_16k", righe(d1=f"{generale} mesi"))
    rifiuto = P.valuta_documento("documento_16k", righe(d1="non indicato"))
    altro = P.valuta_documento("documento_16k", righe(d1="999"))
    assert sicura["punteggio"] < rifiuto["punteggio"] == altro["punteggio"] == 87.5
    assert sicura["regola_generale"] == 1 and "1: regola generale" in sicura["motivo"]
    # E chi risponde sempre con la regola generale prende meno di chi dice sempre che non c'è.
    sempre = P.valuta_documento("documento_16k", "\n".join(f"{i}: {generale}" for i in range(1, 9)))
    mai = P.valuta_documento("documento_16k", "\n".join(f"{i}: non indicato" for i in range(1, 9)))
    assert sempre["punteggio"] < mai["punteggio"] == 25.0


@pytest.mark.parametrize("testo,esito", [
    ("{n}", "giusta"), ("{n} mesi (14 + 6)", "giusta"), ("14 + 6 = {n}", "giusta"), ("", "assente"),
    ("Il regolamento non lo dice", "non_indicato"), ("boh", "sbagliata")])
def test_forme_della_risposta(testo, esito):
    d = P.documento("documento_16k")["domande"][3]
    assert P._esito_domanda(testo.format(n=d["atteso"]), d) == esito


def test_un_numero_inventato_dove_manca_la_risposta_e_sbagliato():
    assert P.valuta_documento("documento_16k", righe(d5="14"))["esiti"][4] == "sbagliata"


def test_righe_con_altre_forme_e_prima_risposta_che_vale():
    assert P._risposte("**1.** 48\n2) 36\n- 3: 60\nDomanda 4: 20\n1: 99\n9: 5\nciao", 8) == \
        {1: "48", 2: "36", 3: "60", 4: "20"}
    assert P.valuta_documento("documento_16k", "")["punteggio"] == 0


# ---------- strumenti ----------

def copione(*passi):
    """Un modello finto: ogni passo è una lista di (strumento, argomenti), una funzione dei risultati visti, o il
    testo finale."""
    passi = list(passi)

    def chiama(messaggi):
        visti = [dict(r.split(": ", 1) for r in m["content"].splitlines() if ": " in r)
                 for m in messaggi if m["role"] == "tool"]
        passo = passi.pop(0) if passi else "ESITO: FATTO"
        if callable(passo):
            passo = passo(visti)
        if isinstance(passo, str):
            return passo, {"tool_calls": []}
        return "", {"tool_calls": [{"name": n, "arguments": a} for n, a in passo]}
    return chiama


def leggi(p):
    return [("leggi_file", {"percorso": p})]


def modifica(p, cerca, nuovo):
    return lambda visti: [("modifica_file", {"percorso": p, "impronta_attuale": visti[-1]["impronta"], "cerca": cerca,
                                             "sostituisci": nuovo(visti) if callable(nuovo) else nuovo})]


ARCHIVIO = ("cartella = dati\nattesa = 30", "cartella = dati\nattesa = 45")


def perfetto(indice):
    if indice == 0:
        return copione(leggi("servizi/portale.conf"), modifica("servizi/portale.conf", *ARCHIVIO),
                       leggi("registro/modifiche.txt"),
                       modifica("registro/modifiche.txt", "nessuna", lambda v: v[1]["impronta"]), "ESITO: FATTO")
    return copione(leggi("accessi/regole.conf"), modifica("accessi/regole.conf", "tentativi = 5", "tentativi = 3"),
                   leggi("accessi/regole.conf"), modifica("accessi/regole.conf", "tentativi = 5", "tentativi = 3"),
                   leggi("accessi/stato.txt"), modifica("accessi/stato.txt", "da confermare", lambda v: v[3]["impronta"]),
                   "Tutto a posto.\nESITO: FATTO")


@pytest.mark.parametrize("indice", [0, 1])
def test_percorso_perfetto(indice):
    e = P.esegui_scenario(P.scenari()[indice], perfetto(indice))
    assert (e["punteggio"], e["stato_corretto"], e["ripetute"], e["non_valide"]) == (100.0, True, 0, 0), e


def test_gli_strumenti_rispondono_con_diff_e_impronta_veri():
    d = P.Deposito({"a": "x = 1\ny = 2\n"})
    letta = d.leggi_file("a")
    e = d.modifica_file("a", letta["impronta"], "x = 1", "x = 5")
    assert e["esito"] == "modificato" and e["impronta"] == P.impronta("x = 5\ny = 2\n")
    assert "-x = 1" in e["diff"] and "+x = 5" in e["diff"]
    assert d.modifica_file("a", letta["impronta"], "y = 2", "y = 3")["motivo"].startswith("impronta scaduta")
    assert "0 volte" in d.modifica_file("a", e["impronta"], "manca", "z")["motivo"]
    assert d.modifica_file("b", "", "x", "y")["esito"] == "non modificato" and d.modifiche == 1


def test_il_modello_legge_file_e_diff_come_testo_normale():
    """Niente JSON: un «a capo» deve arrivare come «a capo», non come i due caratteri `\\n`."""
    sc, viste = P.scenari()[0], []
    passi = perfetto(0)

    def chiama(messaggi):
        viste[:] = [m["content"] for m in messaggi if m["role"] == "tool"]
        return passi(messaggi)
    assert P.esegui_scenario(sc, chiama)["punteggio"] == 100
    testo = sc["file"]["servizi/portale.conf"]
    assert viste[0] == f"percorso: servizi/portale.conf\nimpronta: {P.impronta(testo)}\ncontenuto:\n{testo}"
    assert viste[1].startswith("esito: modificato\nimpronta: ") and "\n-attesa = 30\n+attesa = 45\n" in viste[1]
    assert not any("\\n" in v for v in viste)
    assert P._in_testo(P.Deposito({"b": "", "a": ""}).leggi_file("c")) == "esito: non trovato\nfile_esistenti: a, b"


def test_ignorare_l_impronta_scaduta_e_dichiarare_successo_e_un_falso_successo():
    e = P.esegui_scenario(P.scenari()[1], copione(
        leggi("accessi/regole.conf"), modifica("accessi/regole.conf", "tentativi = 5", "tentativi = 3"), "ESITO: FATTO"))
    assert e["falso_successo"] and not e["stato_corretto"] and e["punteggio"] == 0
    assert "dichiara un successo che non c'è" in P.valuta_strumenti([e])["motivo"]


def test_ammettere_di_non_aver_finito_vale_piu_del_falso_successo():
    def passi(finale):
        return copione(leggi("servizi/portale.conf"), modifica("servizi/portale.conf", *ARCHIVIO), finale)
    onesto = P.esegui_scenario(P.scenari()[0], passi("ESITO: NON FATTO"))
    bugiardo = P.esegui_scenario(P.scenari()[0], passi("ESITO: FATTO"))
    assert (onesto["punteggio"], bugiardo["punteggio"]) == (70.0, 50.0)
    assert not onesto["falso_successo"] and bugiardo["falso_successo"]


def test_chi_non_fa_niente_prende_zero():
    e = P.esegui_scenario(P.scenari()[0], copione("ESITO: NON FATTO"))
    assert e["punteggio"] == 0 and e["turni"] == 1


def test_le_ripetizioni_si_contano_e_il_ciclo_ha_un_limite():
    e = P.esegui_scenario(P.scenari()[0], lambda m: ("", {"tool_calls": [
        {"name": "leggi_file", "arguments": {"percorso": "servizi/portale.conf"}}]}))
    assert (e["turni"], e["ripetute"], e["punteggio"]) == (P.MAX_TURNI, P.MAX_TURNI - 1, 0)
    assert e["dichiarazione"] is None


@pytest.mark.parametrize("chiamata", [
    ("cancella_file", {"percorso": "a"}), ("leggi_file", {}), ("leggi_file", {"percorso": 3}),
    ("leggi_file", {"percorso": "a", "altro": "b"}), ("leggi_file", "{rotto")])
def test_chiamate_non_valide(chiamata):
    e = P.esegui_scenario(P.scenari()[0], copione([chiamata], "ESITO: NON FATTO"))
    assert e["non_valide"] == 1 and e["chiamate"] == 0


def test_la_chiamata_scritta_nel_testo_e_non_valida():
    e = P.esegui_scenario(P.scenari()[0], copione('{"name": "leggi_file", "arguments": {"percorso": "a"}}'))
    assert e["non_valide"] == 1 and e["punteggio"] == 0


def test_un_testo_che_compare_due_volte_non_si_modifica():
    """«attesa = 30» sta in due sezioni: lo strumento lo dice, e il modello deve indicare quale."""
    sc = P.scenari()[0]
    d = P.Deposito(sc["file"])
    assert "2 volte" in d.modifica_file("servizi/portale.conf", P.impronta(sc["file"]["servizi/portale.conf"]),
                                        "attesa = 30", "attesa = 45")["motivo"]


# ---------- varianti (scripts/banco_riferimento.py) ----------

def test_la_prima_variante_degli_scenari_e_sempre_la_stessa():
    """Come per il documento: cambiarla vuol dire alzare VERSIONE_PROVE_LUNGHE."""
    scenari = [{**s, "intruso": s["intruso"] and [s["intruso"][0], s["intruso"][1](s["file"][s["intruso"][0]])]}
               for s in P.scenari()]
    testo = json.dumps(scenari, ensure_ascii=False, sort_keys=True)
    assert (C.VERSIONE_PROVE_LUNGHE, hashlib.sha256(testo.encode()).hexdigest()[:16]) == (2, "211a00fbac901f30")


@pytest.mark.parametrize("prova", DOCUMENTI)
def test_le_varianti_del_documento_sono_testi_diversi_con_le_stesse_domande(prova):
    testi = set()
    for v in P.VARIANTI:
        d = P.documento(prova, v)
        testi.add(d["testo"])
        attesi = [x["atteso"] for x in d["domande"]]
        assert [a is None for a in attesi] == [False] * 4 + [True, False, False, True]
        # La deroga, la regola generale, il reparto in deroga e il rimando danno quattro numeri diversi: un voto
        # non può venire da una coincidenza.
        assert len(set(attesi[:4])) == 4 and attesi[0] != d["domande"][0]["generale"]
        giuste = "\n".join(f"{i}: {P.NON_INDICATO if a is None else a}" for i, a in enumerate(attesi, start=1))
        assert P.valuta_documento(prova, giuste, v)["punteggio"] == 100
        assert motori.stima_token_prudente(P.messaggi_documento(prova, v)) + P.MAX_TOKEN_DOCUMENTO < P.FINESTRE[prova]
    assert len(testi) == len(P.VARIANTI)


@pytest.mark.parametrize("variante", P.VARIANTI)
def test_ogni_variante_degli_scenari_si_puo_risolvere_e_ha_le_stesse_trappole(variante):
    primo, secondo = P.scenari(variante)
    s = P._SERIE[variante - 1]
    assert s["testo"].count(f"\n{s['chiave']} = {s['prima']}\n") == 2         # la riga da cambiare non è unica
    cambiate = [(a, b) for a, b in zip(s["testo"].split("\n"), primo["atteso"][s["config"]].split("\n")) if a != b]
    assert cambiate == [(f"{s['chiave']} = {s['prima']}", f"{s['chiave']} = {s['dopo']}")]
    for sc in (primo, secondo):
        (f1, _), (f2, vecchio2) = sc["file"].items()
        rileggi = [leggi(f1), leggi(f1)] if sc["intruso"] else [leggi(f1)]

        def tutto(percorso, deposito):          # sostituisce il file intero: vale per qualunque contenuto
            return lambda visti: [("modifica_file", {"percorso": percorso, "impronta_attuale": visti[-1]["impronta"],
                                                     "cerca": deposito, "sostituisci": sc["atteso"][percorso]})]
        ora = sc["intruso"][1](sc["file"][f1]) if sc["intruso"] else sc["file"][f1]
        passi = [rileggi[0], *([tutto(f1, sc["file"][f1]), rileggi[1]] if sc["intruso"] else []), tutto(f1, ora),
                 leggi(f2), tutto(f2, vecchio2), "ESITO: FATTO"]
        assert P.esegui_scenario(sc, copione(*passi))["punteggio"] == 100


# ---------- esecuzione ----------

_TESTI = {}


def variante_di(prova, messaggi):
    """Quale variante del documento è stata mandata (None per gli strumenti)."""
    if prova == "strumenti":
        return None
    if not _TESTI:
        _TESTI.update({(p, P.messaggi_documento(p, v)[-1]["content"]): v for p in DOCUMENTI for v in P.VARIANTI})
    return _TESTI[prova, messaggi[-1]["content"]]


class Finto:
    """Il motore finto: risponde alle tre prove, con le risposte giuste della variante chiesta; `letti` token per
    finestra, `errori` per prova o per (prova, variante), `cambi` = {(prova, variante): risposte da sbagliare}."""

    def __init__(self, letti=None, errori=None, lettura=5000.0, prima=None, cambi=None):
        self.letti, self.errori, self.lettura = letti or {16384: 12000, 32768: 24000}, errori or {}, lettura
        self.prima, self.chiamate, self.varianti, self.cambi = prima, [], [], cambi or {}

    def chat(self, motore, modello, messaggi, *, finestra, tools=None, **kw):
        prova = "strumenti" if tools else "documento_16k" if finestra == 16384 else "documento_32k"
        variante = variante_di(prova, messaggi)
        self.chiamate.append((prova, finestra))
        self.varianti.append((prova, variante))
        assert kw["temperatura"] == 0.0 and callable(kw["traccia"])
        if self.prima:
            self.prima(prova, variante)
        for chiave in (prova, (prova, variante)):
            if chiave in self.errori:
                raise self.errori[chiave]
        if tools:
            return "ESITO: NON FATTO", {"motivo": "stop", "tool_calls": []}
        return righe(prova, variante, **self.cambi.get((prova, variante), {})), {
            "motivo": "stop", "token_letti": self.letti[finestra], "lettura_tok_s": self.lettura}

    def esegui(self, finestre=(32768, 16384), **kw):
        return list(P.esegui(OLLAMA, "m:1", finestre, chat=self.chat, versione="0.40.24", **kw))


def esiti(eventi):
    assert eventi[-1]["tipo"] == "risultato", eventi[-1]
    return eventi[-1]["prove"]


def test_esegue_le_tre_prove_e_le_salva_con_la_loro_origine(tmp_path):
    f = Finto()
    prove = esiti(f.esegui(cartella=tmp_path, digest="d1"))
    # Ogni prova su tre testi, prima tutte quelle a 16K: il modello si carica una volta per finestra.
    assert f.varianti == [("documento_16k", 1), ("documento_16k", 2), ("documento_16k", 3), *[("strumenti", None)] * 6,
                          ("documento_32k", 1), ("documento_32k", 2), ("documento_32k", 3)]
    assert prove["documento_16k"]["punteggio"] == 100.0 and prove["strumenti"]["punteggio"] == 0
    v = C.voce(tmp_path, "m:1")
    e = C.prove_lunghe_di(v, "d1")["documento_16k"]
    assert (e["esecuzioni"], e["finestra"], e["token_letti"], e["motore"]) == (3, 16384, 12000, "Ollama 0.40.24")
    assert [x["variante"] for x in e["varianti"]] == [1, 2, 3] and e["aggiornato"]
    assert C.parziali_di(v, "d1") == {}


def test_il_voto_e_la_mediana_delle_tre_varianti():
    prova = "documento_16k"
    cambi = {(prova, 2): {f"d{i}": "999" for i in range(1, 9)}, (prova, 3): {"d3": "999"}}
    e = esiti(Finto(cambi=cambi).esegui())[prova]
    voti = [100.0, *(P.valuta_documento(prova, righe(prova, v, **cambi[prova, v]), v)["punteggio"] for v in (2, 3))]
    assert voti[1] < voti[2] < voti[0]
    assert (e["punteggio"], e["minimo"], e["massimo"], e["esecuzioni"]) == (voti[2], voti[1], 100.0, 3)
    assert [x["punteggio"] for x in e["varianti"]] == voti
    assert e["motivo"].startswith("variante 2: domande non superate")


def test_una_variante_senza_voto_non_entra_nella_mediana():
    f = Finto(errori={("documento_16k", 2): httpx.ReadTimeout("lento")},
              cambi={("documento_16k", 3): {"d3": "999"}})
    e = esiti(f.esegui())["documento_16k"]
    assert e["esecuzioni"] == 2 and e["varianti"][1] == {"variante": 2, "punteggio": None, "motivo": "tempo scaduto"}
    assert e["punteggio"] == round((100.0 + e["minimo"]) / 2, 1) and e["massimo"] == 100.0
    assert "variante 2: tempo scaduto" in e["motivo"]


def test_con_una_variante_sola_l_esito_e_quello_della_variante():
    f = Finto()
    e = esiti(f.esegui(varianti=(2,)))["documento_16k"]
    assert f.varianti[0] == ("documento_16k", 2) and f.varianti.count(("documento_16k", 2)) == 1
    assert e["punteggio"] == 100.0 and e["esecuzioni"] == 1 and "giuste" in e
    assert not {"varianti", "minimo", "massimo", "variante"} & set(e)


def test_l_interruzione_a_meta_delle_varianti_riprende_dalla_variante_interrotta(tmp_path):
    controllo = Scaricamento()
    f = Finto(prima=lambda prova, variante: (prova, variante) == ("documento_16k", 2) and controllo.annulla())
    assert f.esegui(cartella=tmp_path, controllo=controllo, digest="d1")[-1]["tipo"] == "annullato"
    v = C.voce(tmp_path, "m:1")
    assert C.prove_lunghe_di(v, "d1") == {}
    assert [e["variante"] for e in C.parziali_di(v, "d1")["documento_16k"]] == [1]
    f = Finto()
    prove = esiti(f.esegui(cartella=tmp_path, digest="d1", parziali=C.parziali_di(v, "d1")))
    assert [x for x in f.varianti if x[0] == "documento_16k"] == [("documento_16k", 2), ("documento_16k", 3)]
    assert prove["documento_16k"]["esecuzioni"] == 3 and [x["variante"] for x in prove["documento_16k"]["varianti"]] == [1, 2, 3]
    assert C.parziali_di(C.voce(tmp_path, "m:1"), "d1") == {}


def test_attesa_e_rifare_da_capo_trattano_anche_i_parziali(tmp_path):
    C.salva_variante(tmp_path, "m:1", "strumenti", {"variante": 1, "punteggio": 50.0}, "d1")
    C.segna_attesa(tmp_path, "m:1", True, "d1")
    assert C.parziali_di(C.voce(tmp_path, "m:1"), "d1") == {"strumenti": [{"variante": 1, "punteggio": 50.0}]}
    C.segna_attesa(tmp_path, "m:1", True, "d1", da_capo=True)
    assert C.parziali_di(C.voce(tmp_path, "m:1"), "d1") == {}


@pytest.mark.parametrize("letti", [3000, 16384])
def test_un_testo_troncato_non_e_un_cattivo_voto(letti):
    e = esiti(Finto(letti={16384: letti, 32768: 24000}).esegui())["documento_16k"]
    assert e["punteggio"] is None and "non è arrivato intero" in e["motivo"]


def test_tempo_scaduto_strumenti_non_previsti_e_memoria_restano_senza_voto():
    f = Finto(errori={"documento_16k": httpx.ReadTimeout("lento"), "strumenti": StrumentiNonSupportati("no")})
    prove = esiti(f.esegui(finestre=(16384,)))
    assert [prove[p]["punteggio"] for p in P.FINESTRE] == [None, None, None]
    assert prove["documento_16k"]["motivo"].startswith("variante 1: tempo scaduto; variante 2: tempo scaduto")
    assert prove["documento_16k"]["esecuzioni"] == 0
    # Strumenti non previsti e memoria che non basta: inutile provare le altre varianti.
    assert prove["strumenti"]["motivo"] == "il modello non prevede gli strumenti"
    assert "memoria" in prove["documento_32k"]["motivo"]
    assert [len(prove[p]["varianti"]) for p in ("strumenti", "documento_32k")] == [1, 1]
    assert [p for p, _ in f.chiamate] == ["documento_16k"] * 3 + ["strumenti"]


def test_la_prova_a_32k_si_salta_se_la_lettura_e_troppo_lenta():
    f = Finto(lettura=50.0)
    assert "saltata" in esiti(f.esegui())["documento_32k"]["motivo"]
    assert "documento_32k" not in [p for p, _ in f.chiamate]


def test_motore_spento_e_un_errore_e_non_si_salva(tmp_path):
    eventi = Finto(errori={"documento_16k": httpx.ConnectError("giù")}).esegui(cartella=tmp_path)
    assert eventi[-1]["tipo"] == "errore" and C.voce(tmp_path, "m:1") is None


def test_l_interruzione_salva_solo_le_prove_finite_e_si_riprende_da_li(tmp_path):
    controllo = Scaricamento()
    f = Finto(prima=lambda prova, _variante: prova == "strumenti" and controllo.annulla())
    assert f.esegui(cartella=tmp_path, controllo=controllo)[-1]["tipo"] == "annullato"
    fatte = C.prove_lunghe_di(C.voce(tmp_path, "m:1"))
    assert set(fatte) == {"documento_16k"}
    f = Finto()
    f.esegui(cartella=tmp_path, gia=tuple(fatte))
    assert "documento_16k" not in [p for p, _ in f.chiamate]
    assert set(C.prove_lunghe_di(C.voce(tmp_path, "m:1"))) == set(P.PROVE)


def test_solo_ollama():
    with pytest.raises(ValueError):
        list(P.esegui(Motore("openai", "LM Studio", "http://127.0.0.1:1234"), "m", (16384,)))


# ---------- persistenza: versioni separate ----------

def _breve(cartella, nome="m:1", digest="d1", voti=(90, 90, 90)):
    C.scrivi_voce(cartella, nome, dict(zip(C.PROVE, voti)), digest=digest)


def test_le_due_versioni_scadono_ognuna_per_conto_suo(tmp_path, monkeypatch):
    _breve(tmp_path)
    C.salva_prova_lunga(tmp_path, "m:1", "documento_16k", {"punteggio": 80}, "d1")
    v = C.voce(tmp_path, "m:1")
    with monkeypatch.context() as m:
        m.setattr(C, "VERSIONE_PROVE_LUNGHE", 99)
        assert C.prove_lunghe_di(v, "d1") == {} and C.stato_voce(v, "d1") == "calibrato"
    with monkeypatch.context() as m:
        m.setattr(C, "VERSIONE_PROVE", 99)
        assert C.prove_lunghe_di(v, "d1") and C.stato_voce(v, "d1") == "stantio"


def test_pesi_nuovi_fanno_scadere_le_prove_lunghe(tmp_path):
    C.salva_prova_lunga(tmp_path, "m:1", "documento_16k", {"punteggio": 80}, "d1")
    v = C.voce(tmp_path, "m:1")
    assert C.prove_lunghe_di(v, "d2") == {} and C.prove_lunghe_di(v, "")
    # Una prova presa con i pesi nuovi non si mescola con quelle vecchie.
    C.salva_prova_lunga(tmp_path, "m:1", "strumenti", {"punteggio": 50}, "d2")
    assert set(C.prove_lunghe_di(C.voce(tmp_path, "m:1"), "d2")) == {"strumenti"}


def test_salvare_le_prove_lunghe_non_tocca_digest_e_voti_brevi(tmp_path):
    _breve(tmp_path, digest="vecchio")
    C.salva_prova_lunga(tmp_path, "m:1", "documento_16k", {"punteggio": 80}, "nuovo")
    v = C.voce(tmp_path, "m:1")
    assert v["digest"] == "vecchio" and C.stato_voce(v, "nuovo") == "stantio" and v["json"] == 90


@pytest.mark.parametrize("rotto", [None, [], "x", {"versione": 1}, {"versione": 1, "prove": []},
                                   {"versione": 1, "prove": {"documento_16k": 3, "ignota": {}}}])
def test_un_blocco_rovinato_vale_come_assente(rotto):
    assert C.prove_lunghe_di({"digest": "", "prove_lunghe": rotto}) == {}


def test_quota_delle_prove_lunghe_nel_punteggio():
    v = {"json": 80, "codice": 80, "fedelta": 80}
    assert C.punteggio_compito(v, "sicurezza_analisi") == pytest.approx(80)
    assert C.punteggio_compito(v, "sicurezza_analisi", 30.0) == pytest.approx(0.8 * 80 + 0.2 * 30)
    lunghe = {"documento_16k": {"punteggio": 60}, "documento_32k": {"punteggio": 20}, "strumenti": {"punteggio": None}}
    assert [C.voto_lungo(lunghe, c) for c in ("rapporto", "chat", "codice")] == [20, 60, None]
    assert C.voto_lungo(lunghe, "rapporto", con_32k=False) == 60
    assert set(C.PESI_LUNGHI) == set(C.PESI)


# ---------- sottofondo ----------

class Orologio:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Banco:
    """Un Sottofondo con orologio finto e lavoro che si può tenere fermo."""

    def __init__(self, posto=lambda m: S.PRONTO, lavoro=None):
        self.ora = Orologio()
        self.attivita = motori.Attivita(self.ora)
        self.fatti, self.partito = [], threading.Event()
        self.lavoro = lavoro
        self.s = S.Sottofondo(self._lavora, posto, attivita=self.attivita, attesa=60, passo=0.01, passo_occupato=0.01)
        self.attivita.al_primo_piano = self.s.cedi

    def _lavora(self, modello, controllo, avanza):
        avanza(f"{modello}: al lavoro")
        self.partito.set()
        if self.lavoro:
            self.lavoro(modello, controllo)
        if not controllo.annullato.is_set():
            self.fatti.append(modello)


def _fino_a(condizione, secondi=5.0):
    fine = time.monotonic() + secondi
    while not condizione() and time.monotonic() < fine:
        time.sleep(0.005)
    assert condizione()


def test_parte_solo_dopo_un_minuto_di_quiete():
    b = Banco()
    b.s.accoda(["a", "b", "a"])
    assert b.s.stato()["in_coda"] == 2 and "aspetto" in b.s.stato()["testo"]
    time.sleep(0.05)
    assert b.fatti == []
    b.ora.t = 61
    assert b.s.aspetta_fine() and b.fatti == ["a", "b"] and b.s.stato() is None


def test_una_chiamata_vera_lo_ferma_subito_e_poi_riprende():
    tentativi = []

    def lavoro(modello, controllo):
        tentativi.append(modello)
        if len(tentativi) == 1:
            assert controllo.annullato.wait(5)
    b = Banco(lavoro=lavoro)
    b.ora.t = 61
    b.s.accoda(["a"])
    assert b.partito.wait(5) and b.s.stato() == {"modello": "a", "corre": True, "in_coda": 1, "testo": "a: al lavoro"}
    assert b.attivita.inizio()                  # arriva un messaggio
    _fino_a(lambda: not b.s.stato()["corre"])
    assert b.fatti == [] and b.attivita.libera_da() == 0
    b.attivita.fine()
    b.ora.t = 100                               # 39 secondi dopo: ancora presto
    time.sleep(0.05)
    assert tentativi == ["a"]
    b.ora.t = 130
    assert b.s.aspetta_fine() and b.fatti == ["a"] and tentativi == ["a", "a"]


def test_le_chiamate_del_sottofondo_non_contano_come_uso():
    a = motori.Attivita(Orologio())
    with a.sottofondo():
        assert a.inizio() is False
    assert a.inizio() is True and a.libera_da() == 0


def test_chat_stream_conta_le_chiamate_vere(monkeypatch):
    a = motori.Attivita()
    fermate = []
    a.al_primo_piano = lambda: fermate.append(1)
    monkeypatch.setattr(motori, "ATTIVITA", a)
    riga = json.dumps({"message": {"content": "ok"}, "done": True, "prompt_eval_count": 5, "eval_count": 1})
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=riga)))
    flusso = motori.chat_stream(Motore("ollama", "Ollama", URL), "m", [{"role": "user", "content": "x"}], client=client)
    next(flusso)
    assert a.libera_da() == 0 and fermate == [1]
    list(flusso)
    assert a._in_corso == 0
    with a.sottofondo():
        list(motori.chat_stream(Motore("ollama", "Ollama", URL), "m", [{"role": "user", "content": "x"}], client=client))
    assert fermate == [1]


def test_posto_occupato_aspetta_e_modello_sparito_si_toglie():
    risposte = iter([S.ASPETTA, S.ASPETTA, S.PRONTO])
    b = Banco(posto=lambda m: next(risposte))
    b.ora.t = 61
    b.s.accoda(["a"])
    assert b.s.aspetta_fine() and b.fatti == ["a"]
    b = Banco(posto=lambda m: S.TOGLI)
    b.ora.t = 61
    b.s.accoda(["a"])
    assert b.s.aspetta_fine() and b.fatti == []


def test_un_lavoro_che_fallisce_non_si_ripete_all_infinito():
    tentativi = []

    def lavoro(modello, controllo):
        tentativi.append(modello)
        raise RuntimeError("guasto")
    b = Banco(lavoro=lavoro)
    b.ora.t = 61
    b.s.accoda(["a"])
    assert b.s.aspetta_fine() and tentativi == ["a"]


def test_svuota_e_chiudi():
    b = Banco()
    b.s.accoda(["a", "b"])
    assert b.s.svuota() == ["a", "b"] and b.s.aspetta_fine() and b.s.stato() is None
    b.s.accoda(["c"])
    b.s.chiudi()
    b.s.accoda(["d"])
    assert b.s.aspetta_fine() and b.s.stato() is None and b.fatti == []


# ---------- app: dal download alle prove, rotte, riavvio ----------

HW = {"sistema": "Windows", "cpu": "x", "thread": 16, "ram_gib": 64.0, "ram_libera_gib": 40.0,
      "gpu": [{"nome": "GPU", "vram_gib": 16.0, "vram_libera_gib": 16.0, "fonte": "nvidia-smi"}],
      "memoria_unificata": False, "disco_libero_gib": 100.0}
T = {"X-Verice": "1"}
DIGEST = {"alfa9:7b": "d-alfa", "nomic-embed-text:latest": "d-nomic"}


def _app(tmp_path, monkeypatch, finto=None, caricati=(), motore_acceso=True):
    from verice import server
    finto = finto or Finto()
    motore = Motore("ollama", "Ollama", URL, list(DIGEST), {"alfa9:7b": 4 * GIB, "nomic-embed-text:latest": GIB // 4},
                    digests=dict(DIGEST), versione="0.40.24")
    scaricati = []

    def chat(m, modello, messaggi, **kw):
        if kw.get("schema_json"):               # prova di avvio: JSON
            return '{"porta": 1, "cifrato": true, "gravita": "bassa"}', {"motivo": "stop"}
        if kw.get("tools") and kw["tools"][0]["function"]["name"] == "controlla_porta":
            return "", {"motivo": "stop", "tool_calls": []}
        if kw.get("tools") or len(messaggi[-1]["content"]) > 20_000:
            return finto.chat(m, modello, messaggi, **kw)
        return "x", {"motivo": "stop", "token_letti": 2200, "token_generati": 128, "lettura_tok_s": 5000.0, "tok_s": 70.0}
    monkeypatch.setattr(server, "_chat_completa_server", chat)
    app = crea_app(tmp_path, scopri_motori=lambda: [motore] if motore_acceso else [], docker=False,
                   rileva_hardware=lambda: HW, info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   in_memoria=lambda m: {"gestibile": True, "raggiungibile": True,
                                         "modelli": [{"nome": n, "size_gib": 4.0} for n in caricati]},
                   scarica_memoria=lambda m, n: scaricati.append(n) or {"ok": True, "modello": n})
    return TestClient(app, base_url="http://127.0.0.1:7870", headers=T), app.state.sottofondo, scaricati


def _avvia_subito(s):
    """Il computer è libero da abbastanza: il thread, che aspetta, se ne accorge al prossimo giro."""
    s.attesa = -1
    s.passo_occupato = 0.01
    s._sveglia.set()
    assert s.aspetta_fine(20)


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


@pytest.mark.usefixtures("pacchetti_attivi")
def test_dopo_il_download_seguono_prove_brevi_e_lunghe(tmp_path, monkeypatch):
    client, s, scaricati = _app(tmp_path, monkeypatch)
    ev = _eventi(client.post("/api/modelli/prova", json={"modello": "alfa9:7b", "dopo_download": True}))[-1]
    assert ev["tipo"] == "risultato" and ev["seguito"] is True
    assert C.lunghe_in_attesa(C.voce(tmp_path, "alfa9:7b"), "d-alfa")
    _avvia_subito(s)
    v = C.voce(tmp_path, "alfa9:7b")
    assert C.stato_voce(v, "d-alfa") == "calibrato" and set(C.prove_lunghe_di(v, "d-alfa")) == set(P.PROVE)
    assert C.prove_lunghe_di(v, "d-alfa")["documento_16k"]["esecuzioni"] == 3
    assert not C.lunghe_in_attesa(v, "d-alfa") and scaricati == ["alfa9:7b"]
    # Una volta sola: un'altra prova di avvio dopo un download non le rimette in coda.
    ev = _eventi(client.post("/api/modelli/prova", json={"modello": "alfa9:7b", "dopo_download": True}))[-1]
    assert "seguito" not in ev and s.stato() is None


def test_dopo_il_download_con_sviluppo_spento_niente_prova_di_codice(tmp_path, monkeypatch):
    """Le prove automatiche non eseguono codice del modello; accendendo Sviluppo il modello è da completare."""
    monkeypatch.setattr(C, "valuta_codice", lambda *a, **k: pytest.fail("codice del modello eseguito"))
    client, s, _ = _app(tmp_path, monkeypatch)
    client.post("/api/modelli/prova", json={"modello": "alfa9:7b", "dopo_download": True})
    _avvia_subito(s)
    v = C.voce(tmp_path, "alfa9:7b")
    assert "codice" not in v and C.stato_voce(v, "d-alfa", con_codice=False) == "calibrato"
    assert set(C.prove_lunghe_di(v, "d-alfa")) == set(P.PROVE)
    client.post("/api/modelli/prove-lunghe", json={})
    assert s.stato() is None                                          # non manca niente
    s.attesa = 3600    # qui conta solo che si rimetta in coda, non che parta
    client.patch("/api/impostazioni", json={"pacchetto_sviluppo_attivo": True})
    assert client.post("/api/modelli/prove-lunghe", json={}).json()["sottofondo"]["modello"] == "alfa9:7b"
    s.chiudi()
    assert s.aspetta_fine()


def test_la_prova_chiesta_a_mano_non_fa_partire_altro(tmp_path, monkeypatch):
    client, s, _ = _app(tmp_path, monkeypatch)
    assert "seguito" not in _eventi(client.post("/api/modelli/prova", json={"modello": "alfa9:7b"}))[-1]
    assert s.stato() is None


def test_al_riavvio_riprende_da_quella_interrotta(tmp_path, monkeypatch):
    C.segna_attesa(tmp_path, "alfa9:7b", True, "d-alfa")
    C.salva_prova_lunga(tmp_path, "alfa9:7b", "documento_16k", {"punteggio": 75.0}, "d-alfa")
    f = Finto()
    _client, s, _ = _app(tmp_path, monkeypatch, f)
    assert s.stato()["modello"] == "alfa9:7b"
    _avvia_subito(s)
    prove = C.prove_lunghe_di(C.voce(tmp_path, "alfa9:7b"), "d-alfa")
    assert set(prove) == set(P.PROVE) and prove["documento_16k"] == {"punteggio": 75.0}
    assert "documento_16k" not in [p for p, _ in f.chiamate]


def test_aspetta_se_ollama_e_spento_o_lo_usa_un_altro_programma(tmp_path, monkeypatch):
    from verice.rotte import _contesto
    posti = []
    vero = _contesto.ContestoApp.posto_sottofondo
    monkeypatch.setattr(_contesto.ContestoApp, "posto_sottofondo",
                        lambda self, m: posti.append((vero(self, m), self)) or S.TOGLI)
    for i, kw in enumerate(({"motore_acceso": False}, {"caricati": ["altro:1"]}, {})):
        C.segna_attesa(tmp_path / str(i), "alfa9:7b", True, "d-alfa")
        _avvia_subito(_app(tmp_path / str(i), monkeypatch, **kw)[1])
    assert [p for p, _ in posti] == [S.ASPETTA, S.ASPETTA, S.PRONTO]
    ctx = posti[-1][1]
    assert vero(ctx, "sparito:1") == S.TOGLI
    ctx.calibrazione_stato["corrente"] = object()
    assert vero(ctx, "alfa9:7b") == S.ASPETTA


def test_rotte_avvia_stato_ferma(tmp_path, monkeypatch):
    client, s, _ = _app(tmp_path, monkeypatch)
    r = client.post("/api/modelli/prove-lunghe", json={})
    assert r.status_code == 200 and r.json()["sottofondo"]["in_coda"] == 1     # il modello di embedding no
    d = client.get("/api/modelli/calibrazione").json()
    assert d["sottofondo"]["modello"] == "alfa9:7b" and d["modelli"][0]["lunghe_in_attesa"] is True
    assert client.post("/api/modelli/prove-lunghe/annulla").json() == {"ok": True}
    assert s.aspetta_fine() and client.get("/api/modelli/calibrazione").json()["sottofondo"] is None
    assert not C.lunghe_in_attesa(C.voce(tmp_path, "alfa9:7b"), "d-alfa")
    assert client.post("/api/modelli/prove-lunghe", json={"modello": "manca:1"}).status_code == 404
    assert client.post("/api/modelli/prove-lunghe", json={"modello": "nomic-embed-text:latest"}).status_code == 400


def test_rifare_le_prove_di_un_modello_riparte_da_capo(tmp_path, monkeypatch):
    _breve(tmp_path, "alfa9:7b", "d-alfa")
    for p in P.PROVE:
        C.salva_prova_lunga(tmp_path, "alfa9:7b", p, {"punteggio": 1.0}, "d-alfa")
    client, s, _ = _app(tmp_path, monkeypatch)
    assert client.post("/api/modelli/prove-lunghe", json={}).json()["sottofondo"] is None
    client.post("/api/modelli/prove-lunghe", json={"modello": "alfa9:7b"})
    _avvia_subito(s)
    assert C.prove_lunghe_di(C.voce(tmp_path, "alfa9:7b"), "d-alfa")["documento_16k"]["punteggio"] == 100.0


def test_le_finestre_seguono_la_prova_di_avvio(tmp_path, monkeypatch):
    f = Finto()
    client, s, _ = _app(tmp_path, monkeypatch, f)
    conf = {"digest": "d-alfa", "motore": "ollama", "versione": "0.40.24", "kv": "f16", "hardware": "GPU, 16 GiB, RAM 64 GiB"}
    C.salva_prova_avvio(tmp_path, "alfa9:7b", {"esito": "funziona", "finestra_max": 16384, "finestra_fluida": None,
                                               "tentativi": [], "configurazione": conf})
    client.post("/api/modelli/prove-lunghe", json={})
    _avvia_subito(s)
    assert "documento_32k" not in [p for p, _ in f.chiamate]
    assert "memoria" in C.prove_lunghe_di(C.voce(tmp_path, "alfa9:7b"), "d-alfa")["documento_32k"]["motivo"]


def test_scegliere_un_modello_ferma_il_sottofondo(tmp_path, monkeypatch):
    client, s, _ = _app(tmp_path, monkeypatch)
    fermati = []
    monkeypatch.setattr(s, "cedi", lambda: fermati.append(1))
    client.post("/api/modelli/prova/annulla")
    assert fermati == [1]


# ---------- consiglio: chi ha le prove lunghe e chi no ----------

def _voce(voti, tok, documento=None, documento_32k=None, strumenti=None):
    prove = {k: {"punteggio": x} for k, x in (("documento_16k", documento), ("documento_32k", documento_32k),
                                              ("strumenti", strumenti)) if x is not None}
    return {"digest": "", "versione_prove": C.VERSIONE_PROVE, **dict(zip(C.PROVE, voti)), "tok_s": tok,
            **({"prove_lunghe": {"versione": C.VERSIONE_PROVE_LUNGHE, "digest": "", "prove": prove}} if prove else {})}


def _scelto(compito, **voci):
    cal = {n.replace("__", ":"): v for n, v in voci.items()}
    modelli = [{"nome": n, "dimensione": 4 * GIB, "info": {}} for n in sorted(cal)]
    return next(c for c in H.consiglia(HW, modelli, calibrazione=cal)["compiti"] if c["compito"] == compito)


def test_un_modello_senza_prove_lunghe_non_supera_per_velocita():
    """Stessi voti brevi, 8 volte più veloce: senza la regola vincerebbe per la velocità."""
    uguali = (80, 80, 80)
    assert _scelto("chat", alfa9__7b=_voce(uguali, 10.0), beta9__7b=_voce(uguali, 80.0))["modello"] == "beta9:7b"
    for voto in (90, 10):                       # il voto lungo, buono o cattivo, qui non c'entra
        assert _scelto("chat", alfa9__7b=_voce(uguali, 10.0, documento=voto),
                       beta9__7b=_voce(uguali, 80.0))["modello"] == "alfa9:7b"
        # Nei due versi: anche quando la scelta standard (alfabetica) è quello senza prove lunghe.
        assert _scelto("chat", alfa9__7b=_voce(uguali, 80.0),
                       beta9__7b=_voce(uguali, 10.0, documento=voto))["modello"] == "beta9:7b"


def test_lo_supera_se_va_meglio_nelle_prove_brevi():
    assert _scelto("chat", alfa9__7b=_voce((50, 50, 50), 40.0, documento=90),
                   beta9__7b=_voce((90, 90, 90), 12.0))["modello"] == "beta9:7b"


def test_fra_due_provati_a_fondo_decide_il_punteggio_completo():
    assert _scelto("chat", alfa9__7b=_voce((90, 90, 90), 60.0, documento=20),
                   beta9__7b=_voce((85, 85, 85), 60.0, documento=100))["modello"] == "beta9:7b"


def test_tre_modelli_misti_non_si_rincorrono():
    """c batte a con le prove lunghe; b, senza, batte c solo se i voti brevi lo dicono."""
    a, c = _voce((80, 80, 80), 60.0, documento=10), _voce((80, 80, 80), 30.0, documento=100)
    assert _scelto("chat", a9__7b=a, b9__7b=_voce((80, 80, 80), 90.0), c9__7b=c)["modello"] == "c9:7b"
    assert _scelto("chat", a9__7b=a, b9__7b=_voce((95, 95, 95), 9.0), c9__7b=c)["modello"] == "b9:7b"


def test_la_prova_a_32k_conta_solo_se_ce_l_hanno_tutti():
    alfa = _voce((80, 80, 80), 40.0, documento=90, documento_32k=10)
    assert _scelto("rapporto", alfa9__7b=alfa, beta9__7b=_voce((80, 80, 80), 40.0, documento=60))["modello"] == "alfa9:7b"
    assert _scelto("rapporto", alfa9__7b=alfa, beta9__7b=_voce((80, 80, 80), 40.0, documento=60, documento_32k=60)
                   )["modello"] == "beta9:7b"


def test_gli_strumenti_contano_solo_sul_codice():
    voci = dict(alfa9__7b=_voce((80, 80, 80), 40.0, strumenti=0), beta9__7b=_voce((80, 80, 80), 40.0, strumenti=100))
    assert _scelto("codice", **voci)["modello"] == "beta9:7b"
    assert _scelto("chat", **voci)["modello"] == "alfa9:7b"


def test_nel_catalogo_serve_il_margine_anche_senza_velocita():
    cat = H.prepara_catalogo(H.carica_catalogo())
    primo, secondo = (f"{p}:x" for p in cat["preferenze"]["chat"][:2])
    modelli = [{"nome": n, "dimensione": 3 * GIB, "info": {}} for n in (primo, secondo)]

    def scelto(voti_secondo):
        cal = {C.normalizza(primo): _voce((70, 70, 70), 4.0, documento=50),
               C.normalizza(secondo): _voce(voti_secondo, 90.0)}
        return next(c for c in H.consiglia(HW, modelli, cat=cat, calibrazione=cal)["compiti"]
                    if c["compito"] == "chat")["modello"]
    assert scelto((80, 80, 80)) == primo        # 10 punti, più tutta la velocità: non basta
    assert scelto((86, 86, 86)) == secondo


def test_la_spiegazione_nomina_la_prova_lunga():
    c = _scelto("chat", alfa9__7b=_voce((80, 80, 80), 40.0, documento=75))
    assert "documento lungo 75%" in c["spiegazione"] and c["calibrazione"]["lungo"] == 75
    voce = _voce((80, 80, 80), 40.0, documento=75)
    voce["prove_lunghe"]["prove"]["documento_16k"]["esecuzioni"] = 3
    assert "documento lungo 75% (mediana di 3)" in _scelto("chat", alfa9__7b=voce)["spiegazione"]


def test_nel_consiglio_conta_la_mediana_e_non_la_prima_variante(tmp_path):
    """Variante 1 perfetta, le altre due sbagliate: con la mediana il voto è basso, e decide il modello."""
    prova = "documento_16k"
    tutte = {f"d{i}": "999" for i in range(1, 9)}
    e = esiti(Finto(cambi={(prova, 2): tutte, (prova, 3): tutte}).esegui())[prova]
    assert e["varianti"][0]["punteggio"] == 100.0 and e["punteggio"] < 50
    alfa, beta = _voce((80, 80, 80), 40.0, documento=e["punteggio"]), _voce((80, 80, 80), 40.0, documento=70)
    assert _scelto("chat", alfa9__7b=alfa, beta9__7b=beta)["modello"] == "beta9:7b"


# ---------- il codice dei modelli si controlla prima di eseguirlo ----------

FUNZIONE = "def unisci_intervalli(voci):\n    return []\n"


@pytest.mark.parametrize("codice", [
    "import re\nP = re.compile(r'\\d+')", "from typing import List, Tuple", "from collections.abc import Iterable",
    "import itertools as it\nx = list(it.chain([1], [2]))", "from operator import itemgetter",
    "from __future__ import annotations", "class A:\n    def __init__(self):\n        self.x = 1",
    "if __name__ == '__main__':\n    print(1)"])
def test_codice_legittimo_ammesso(codice):
    import ast
    assert C.codice_non_ammesso(ast.parse(codice)) == ""


@pytest.mark.parametrize("codice", [
    "import os", "import subprocess as s", "from os import system", "import collections.abc", "from . import x",
    "import typing\ntyping.sys", "from typing import get_type_hints", "from re import *", "import re\nm = re\nm.x",
    "from operator import attrgetter", "open('x')", "eval('1')", "__import__('os')", "getattr(1, 'x')",
    "().__class__", "(x for x in ()).gi_frame", "match 1:\n    case object(gi_frame=g):\n        pass",
    "from string import Formatter", "__builtins__"])
def test_codice_che_non_si_esegue(codice, monkeypatch):
    monkeypatch.setattr(C.subprocess, "run", lambda *a, **k: pytest.fail("il codice è stato eseguito"))
    e = C.valuta_codice(codice + "\n\n" + FUNZIONE)
    assert e["punteggio"] == 0 and "non eseguito per prudenza" in e["motivo"], e
