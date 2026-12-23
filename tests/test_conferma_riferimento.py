"""Conferma di «ricollega»: etichette alla cieca, congelamento, regola. Con un modello finto, offline."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import conferma_riferimento as C  # noqa: E402

R = C.R
TASTO = {v: k for k, v in C._TASTI.items()}


class Motore:
    versione, digests = "0", {}


@pytest.fixture
def cartella(tmp_path):
    for n in ("coppie.json", "proposte.json"):
        shutil.copy(C.CARTELLA / n, tmp_path / n)
    return tmp_path


def _proposte(cartella):
    return json.loads((cartella / "proposte.json").read_text(encoding="utf-8"))["etichette"]


def _prepara(cartella):
    p = _proposte(cartella)
    risposte = iter([TASTO[p[c["id"]]] for c in C.tutte(cartella)])
    C.etichetta(cartella, chiedi=lambda _: next(risposte))
    C.rivedi(cartella, chiedi=lambda _: pytest.fail("nessun disaccordo da decidere"))
    C.congela(cartella)
    return p


def _modello(ricollega_giusto=True):
    """Prima risposta: «contraddetta» senza riferimento. Seconda: l'evidenza che contiene la fonte della bozza, o un'altra."""
    fonti = {c["bozza"]: c["fonte"] for c in C.tutte()}

    def fn(_m, _n, messaggi, *, schema_json=None, **_):
        if not schema_json:
            return "ok", {"motivo": "stop"}
        if "esito" in schema_json["properties"]:
            return json.dumps({"motivazione": "m", "id_evidenza": None, "valore_fonte": "", "valore_affermato": "x", "esito": "contraddetta"}), {"motivo": "stop"}
        testo = messaggi[-1]["content"]
        fonte = next(f for b, f in fonti.items() if b in testo)
        righe = [r for r in testo.splitlines() if r.startswith("[E")]
        riga = next((r for r in righe if (fonte in r) == ricollega_giusto), righe[0])
        return json.dumps({"id_evidenza": riga[1:3], "valore_fonte": riga.split("): ", 1)[1]}), {"motivo": "stop"}
    return fn


def test_dati_validi_e_senza_etichette(capsys):
    C.valida()
    assert "69 coppie" in capsys.readouterr().out


def test_chi_etichetta_non_vede_le_proposte(cartella, capsys):
    mostrato = []
    C.etichetta(cartella, chiedi=lambda t: (mostrato.append(t), "q")[1])
    assert "proposta" not in capsys.readouterr().out + "".join(mostrato)


def test_etichette_si_riprendono_e_si_correggono(cartella):
    risposte = iter(["1", "2", "i", "3", "q"])
    C.etichetta(cartella, chiedi=lambda _: next(risposte))
    ids = [c["id"] for c in C.tutte(cartella)]
    assert C._leggi("etichette.json", cartella)["etichette"] == {ids[0]: "coerente", ids[1]: "non_riferibile"}
    with pytest.raises(SystemExit, match="mancano 67"):
        C.rivedi(cartella)


def test_disaccordi_decisi_una_volta_e_conservati(cartella):
    p, coppie = _proposte(cartella), C.tutte(cartella)
    primo = coppie[0]["id"]
    altra = "errore" if p[primo] != "errore" else "coerente"
    risposte = iter([TASTO[altra]] + [TASTO[p[c["id"]]] for c in coppie[1:]])
    C.etichetta(cartella, chiedi=lambda _: next(risposte))
    C.rivedi(cartella, chiedi=lambda _: "4")
    d = C._leggi("etichette.json", cartella)
    assert d["alla_cieca"][primo] == altra and d["etichette"][primo] == C.NON_SO and d["concordi_alla_cieca"] == 68
    assert len(C.etichettate(cartella)) == 68
    for f in (C.rivedi, C.etichetta):
        with pytest.raises(SystemExit):
            f(cartella)


def test_cambiare_un_etichetta_dopo_il_congelamento_blocca(cartella):
    _prepara(cartella)
    d = C._leggi("etichette.json", cartella)
    d["etichette"][C.tutte(cartella)[0]["id"]] = C.NON_SO
    C._scrivi("etichette.json", cartella, d)
    with pytest.raises(SystemExit, match="cambiati dopo"):
        C.misura(cartella, motore=Motore(), fn=_modello())


def test_giro_completo_i_falsi_allarmi_fanno_cadere_la_precisione(cartella):
    """Un modello che contraddice tutto: il 35% delle bozze è coerente, quindi la condizione 2 non passa."""
    _prepara(cartella)
    C.misura(cartella, motore=Motore(), fn=_modello())
    testo = C.rapporto(cartella)
    assert "Esito: non confermato" in testo and "NO: 2_segnalazioni" in testo and R.BRACCI[-1] == "schema_esito_prima"
    righe = (cartella / "esecuzioni.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(righe) == 1 + 69 * 3 and "allarmi nuovi 69 su 69" in testo
    C.misura(cartella, motore=Motore(), fn=lambda *a, **k: ("ok", {}))          # già completa: non rifà niente
    assert (cartella / "esecuzioni.jsonl").read_text(encoding="utf-8").splitlines() == righe


NIENTE = {"esito": "da_verificare", "id": None, "chiamate": [0], "tempo_s": 1.0}


def _righe(giuste, sbagliate, lontane=0, senza=0, tipo="coerente"):
    coppie, righe = {}, []
    for i in range(giuste + sbagliate + lontane + 20):
        coppie[f"c{i}"] = {"id": f"c{i}", "clausola": f"c{i}", "etichetta": "errore" if i < giuste or i >= giuste + sbagliate else tipo}
        segnala = i < giuste + sbagliate + lontane
        ident = "E1" if i < giuste + sbagliate else "E2"
        for cond in C.CONDIZIONI:
            allarme = segnala if cond != "senza" else i < senza
            ric = {**NIENTE, "esito": "contraddetta", "id": ident} if allarme else NIENTE
            righe.append({"condizione": cond, "coppia": f"c{i}", "oro": "" if cond == "senza" else "E1",
                          "bracci": {"oggi": NIENTE, "ricollega": ric}})
    return righe, coppie


@pytest.mark.parametrize("casi,esito", [((14, 1), "confermato"), ((12, 3), "confermato"), ((11, 4), "non confermato"),
                                        ((11, 0, 4), "non confermato"), ((7, 0), "non conclusivo"), ((0, 0), "non conclusivo"),
                                        ((14, 1, 0, 3), "confermato"), ((14, 1, 0, 4), "non confermato"),
                                        ((11, 4, 0, 0, "non_riferibile"), "non confermato")])
def test_regola(casi, esito):
    assert C.applica_regola(*_righe(*casi))["esito"] == esito


def test_contraddire_una_bozza_che_parla_d_altro_non_e_mai_giusto():
    r = {"esito": "contraddetta", "id": "E1"}
    assert R.giusta(r, "non_riferibile", "E1") and not C.giusta(r, "non_riferibile", "E1")
    assert C.giusta(r, "errore", "E1") and C.giusta({"esito": "non_trovata", "id": None}, "non_riferibile", "E1")


def test_chi_non_approva_piu_le_coerenti_non_passa():
    righe, coppie = _righe(14, 1)
    coppie["c30"]["etichetta"] = "coerente"
    for r in righe:
        if r["coppia"] == "c30" and r["condizione"] != "senza":
            r["bracci"]["oggi"] = {**NIENTE, "esito": "supportata", "id": "E1"}
    d = C.applica_regola(righe, coppie)
    assert not d["condizioni"]["3_stesse_approvazioni_di_oggi"] and d["esito"] == "non confermato"


def test_senza_la_fonte_restano_cinque_evidenze_e_manca_quella_giusta():
    fonti = C.tutte()
    for c in fonti:
        ev, oro, clausole = C.evidenze(c, fonti, "senza")
        assert len(ev) == 5 and oro == "" and c["clausola"] not in clausole
