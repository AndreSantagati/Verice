"""Regia (src/regia): logica deterministica, con un modello finto che risponde da copione."""
import json

import pytest

from regia import rischio as R
from regia.frasi import indicizza

GT = {"a.md": "# Titolo\n\nMAVLink is a very lightweight messaging protocol for drones.\n\n"
              "The data link loss failsafe is triggered if the telemetry link is lost.\n\n"
              "| tabella | da | scartare |\n\n```\ncodice da scartare\n```\n",
      "b.md": "RC receivers have different ways of indicating signal loss to the flight controller."}
METODOLOGIA = {"tabelle": {"rischio_avversario": {"colonne": [
    "Threat Event", "Threat Sources", "Capability", "Intent", "Targeting", "Relevance",
    "Likelihood of Attack Initiation", "Vulnerabilities and Predisposing Conditions", "Severity and Pervasiveness",
    "Likelihood Initiated Attack Succeeds", "Overall Likelihood", "Level of Impact", "Risk"]}}}
RICHIESTA = "Richiesta.\n\n" + "\n".join(f"## {i}. Sezione {i}" for i in range(1, 7))


class Copione:
    def __init__(self, risposte):
        self.risposte, self.ricevuti, self.schemi = list(risposte), [], []

    def __call__(self, sistema, utente, schema=None):
        self.ricevuti.append(utente)
        self.schemi.append(schema)
        r = self.risposte.pop(0)
        return {"testo": r if isinstance(r, str) else json.dumps(r), "fine": "stop", "token_in": 100,
                "token_out": 10, "secondi": 0.1}


def regia(risposte):
    return R.Regia(Copione(risposte), GT, RICHIESTA, "estratto", METODOLOGIA)


def riga_json(**k):
    base = {"threat_sources": "avversario esterno", "capability": "Moderate", "intent": "High", "targeting": "Low",
            "relevance": "Possible", "likelihood_initiation": "High", "vulnerabilita": "nessuna autenticazione documentata (S2)",
            "severity": "High", "likelihood_success": "Moderate", "impact": "High", "motivazione": "perché (S3)"}
    return base | k


def test_frasi_sono_sottostringhe_e_scartano_tabelle_e_codice():
    f = indicizza(GT)
    assert [x.testo for x in f] == ["MAVLink is a very lightweight messaging protocol for drones.",
                                    "The data link loss failsafe is triggered if the telemetry link is lost.",
                                    "RC receivers have different ways of indicating signal loss to the flight controller."]
    assert all(x.testo in GT[x.file] for x in f)


def test_calcoli_g5_i2():
    assert R.overall("High", "Moderate") == "Moderate"
    assert R.rischio("Moderate", "High") == "Moderate"
    assert R.overall("Very Low", "Very High") == "Low"


def test_riga_corregge_valore_fuori_scala_e_frase_inesistente():
    rg = regia([riga_json(impact="Severe"), riga_json(vulnerabilita="vedi (S99)"), riga_json()])
    r = rg.riga("collegamento", {"nome": "Spoofing dei comandi", "perche": "(S1, S2, S3)"})
    assert (r["overall"], r["risk"]) == ("Moderate", "Moderate")
    assert [t["esito"] for t in rg.tracce] == ["errore", "errore", "ok"]
    assert "Severe" in rg.chiama.ricevuti[1] and "S99" in rg.chiama.ricevuti[2]


def test_riga_si_arrende_dopo_le_correzioni():
    rg = regia([riga_json(impact="Severe")] * (R.MAX_CORREZIONI + 1))
    with pytest.raises(R.ErroreRegia):
        rg.riga("collegamento", {"nome": "Spoofing dei comandi", "perche": "(S1, S2, S3)"})


def test_cita_inserisce_il_testo_esatto():
    rg = regia([])
    assert rg.cita("assenza (S2)") == 'assenza ([fonte: a.md "The data link loss failsafe is triggered if the telemetry link is lost."])'


@pytest.mark.parametrize("testo", [
    "storage S3-compatibile", "bucket AWS-S3", "la variabile S3_bucket", "terminazione TLS-S3",
    "durante la S1-phase", "il profilo S3-IA del provider",
])
def test_cita_non_tocca_le_sigle_tecniche_con_trattino_o_underscore(testo):
    """Prova dal vivo «revisiona_gemma12b» (12/12): «storage S3-compatibile» diventava
    «storage [fonte: ...]-compatibile» perché RIF faceva match su S3 dentro la sigla."""
    rg = regia([])
    assert rg.cita(testo) == testo
    assert R.RIF.findall(testo) == []


@pytest.mark.parametrize("testo, atteso", [
    ("assenza (S2)", "assenza ([fonte: X])"),
    ("assenza [S2]", "assenza [fonte: X]"),
    ("assenza S2.", "assenza [fonte: X]."),
    ("assenza S2, poi", "assenza [fonte: X], poi"),
    ("assenza S2 poi", "assenza [fonte: X] poi"),
    ("assenza S2) poi", "assenza [fonte: X]) poi"),
])
def test_cita_continua_a_sostituire_i_riferimenti_veri(testo, atteso):
    rg = regia([])
    fonte = '[fonte: a.md "The data link loss failsafe is triggered if the telemetry link is lost."]'
    assert rg.cita(testo) == atteso.replace("[fonte: X]", fonte)


def test_json_tollera_recinti_e_testo_attorno():
    assert R._json('Ecco:\n```json\n{"a": 1}\n```') == {"a": 1}


def test_budget_ferma_la_regia(monkeypatch):
    monkeypatch.setitem(R.BUDGET, "chiamate", 1)
    rg = regia([riga_json(impact="Severe"), riga_json()])
    with pytest.raises(R.ErroreRegia, match="budget"):
        rg.riga("collegamento", {"nome": "Spoofing dei comandi", "perche": "(S1, S2, S3)"})


def test_colpo_unico_assistito_monta_il_rapporto():
    testo_sez = "testo della sezione " * 25 + "(S1)"
    risposta = {"ambito": testo_sez, "assunzioni": testo_sez, "modello": testo_sez, "incertezze": testo_sez,
                "righe": [riga_json() | {"evento": f"Evento di minaccia {i}", "elemento": "x"} for i in range(5)],
                "mancanti": ["data", "team", "missione"]}
    md, info = regia([risposta]).colpo_unico_assistito()
    assert md.count("| TE-0") == 5
    assert "[DA FORNIRE: team]" in md
    assert '[fonte: a.md "MAVLink is a very lightweight messaging protocol for drones."]' in md
    assert info["speso"]["chiamate"] == 1


def test_eventi_rifiuta_doppioni_di_altri_elementi():
    gia = ["Intercettazione e sniffing dei dati MAVLink"]
    rg = regia([{"eventi": [{"nome": "Intercettazione e sniffing dei dati MAVLink", "perche": "(S1)"},
                            {"nome": "Jamming della radio di telemetria", "perche": "(S2)"}]},
                {"eventi": [{"nome": "Intercettazione della telemetria sul Wi-Fi aperto", "perche": "(S1)"},
                            {"nome": "Jamming della radio di telemetria", "perche": "(S2)"}]}])
    rg.candidate = lambda q, n, obbligatorie=(): rg.frasi
    ev = rg.eventi("telemetria Wi-Fi", gia)
    assert ev[0]["nome"].startswith("Intercettazione della telemetria sul Wi-Fi")
    assert "ripete" in rg.tracce[0]["errore"]


def test_a1_tiene_le_righe_valide_dopo_le_correzioni():
    testo_sez = "testo della sezione " * 25 + "(S1)"
    righe = [riga_json() | {"evento": f"Evento di minaccia {i}", "elemento": "x"} for i in range(5)]
    righe[2]["targeting"] = "Possible"
    risposta = {"ambito": testo_sez, "assunzioni": testo_sez, "modello": testo_sez, "incertezze": testo_sez,
                "righe": righe, "mancanti": ["data", "team", "missione"]}
    md, info = regia([risposta] * (R.MAX_CORREZIONI + 1)).colpo_unico_assistito()
    assert md.count("| TE-0") == 4
    assert len(info["righe_scartate"]) == 1 and "riga 3" in info["righe_scartate"][0]


def test_rifiuta_citazioni_scritte_dal_modello():
    """1.1: Opus scriveva [fonte: file "frase" (S12)] e la sostituzione annidava le citazioni."""
    rg = regia([riga_json(vulnerabilita='[fonte: a.md "The data link loss failsafe" (S2)]'), riga_json()])
    rg.riga("collegamento", {"nome": "Spoofing dei comandi", "perche": "(S1, S2, S3)"})
    assert "solo il numero" in rg.tracce[0]["errore"]


def test_frasi_di_soli_link_scartate():
    f = indicizza({"c.md": "[Telemetry Radios](../telemetry/index.md) and [X](y.md)\n\n"
                           "This sentence is long enough to be a real sentence about links."})
    assert [x.testo for x in f] == ["This sentence is long enough to be a real sentence about links."]


def test_eventi_per_elemento_scala_con_molti_elementi():
    assert R.Regia.eventi_per_elemento(4) == (2, 3)
    assert R.Regia.eventi_per_elemento(6) == (2, 3)
    assert R.Regia.eventi_per_elemento(9) == (1, 2)
    assert R.Regia.eventi_per_elemento(12) == (1, 1)


def test_ambito_accetta_fino_a_dodici_elementi():
    rg = regia([{"elementi": [f"elemento numero {i}" for i in range(11)]}])
    assert len(rg.elementi_ambito()) == 11


def test_frasi_mostrate_al_modello_tengono_il_testo_dei_link():
    """1.3: prima il modello leggeva «See \\1 and \\1» invece del testo dei link."""
    from regia.frasi import Frase
    out = R.Regia._mostra(None, [Frase("S1", "a.md", "See [the parameter](x.md) and [EKF2](y.md) docs for details.")])
    assert out == "S1 [a.md] See the parameter and EKF2 docs for details."


# ── QA dal vivo (14 dicembre 2026): «[DA FORNIRE: [DA FORNIRE: ...]]» nella sezione 6 ─────────
# Il prompt chiede di scrivere «[DA FORNIRE: che cosa]»: il modello a volte mette il marcatore
# già nelle voci di «mancanti», e il montaggio lo avvolgeva una seconda volta.

@pytest.mark.parametrize("voce,attesa", [
    ("team", "team"), ("[DA FORNIRE: team]", "team"), ("  [da fornire:team]  ", "team"),
    ("DA FORNIRE: team", "team"), ("[DA FORNIRE: [DA FORNIRE: team]]", "team"), ("- [DA FORNIRE: team]", "team"),
    ("[DA FORNIRE: elenco [con parentesi] interne]", "elenco [con parentesi] interne"),
    ("[nota] team", "[nota] team"),
])
def test_voce_da_fornire_ha_un_solo_marcatore(voce, attesa):
    assert R.voce_da_fornire(voce) == f"[DA FORNIRE: {attesa}]"


def test_voce_con_piu_marcatori_resta_com_e():
    assert R.voce_da_fornire("[DA FORNIRE: a] e [DA FORNIRE: b]") == "[DA FORNIRE: a] e [DA FORNIRE: b]"


def test_mancanti_gia_marcati_dal_modello_non_si_raddoppiano():
    testo_sez = "testo della sezione " * 25 + "(S1)"
    risposta = {"ambito": testo_sez, "assunzioni": testo_sez, "modello": testo_sez, "incertezze": testo_sez,
                "righe": [riga_json() | {"evento": f"Evento di minaccia {i}", "elemento": "x"} for i in range(5)],
                "mancanti": ["[DA FORNIRE: data]", "DA FORNIRE: team", "missione", "[DA FORNIRE: ]"]}
    md, _ = regia([risposta]).colpo_unico_assistito()
    sezione6 = md.split("## 6. ", 1)[1]
    assert "- [DA FORNIRE: data]\n- [DA FORNIRE: team]\n- [DA FORNIRE: missione]" in sezione6
    assert "[DA FORNIRE: [" not in md and "DA FORNIRE: DA FORNIRE" not in md
    assert "- [DA FORNIRE: ]" not in sezione6
