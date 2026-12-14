"""Regia 2.0 (src/regia/intera.py, pagine.py): lettura intera, scheda delle
protezioni, verifiche di confine e di assenza, robustezza. Modello finto a copione."""
import pytest

from regia import intera as I
from regia.rischio import MAX_CORREZIONI, overall, simili
from regia.frasi import indicizza
from regia.pagine import rendi
from test_regia import GT, METODOLOGIA, RICHIESTA, Copione, riga_json

SEZ = "testo della sezione " * 25 + "(S1)"
RIGA_PIENA = riga_json(vulnerabilita="il failsafe reagisce tardi (S2)")


def regia(risposte):
    return I.RegiaIntera(Copione(risposte), GT, RICHIESTA, "estratto", METODOLOGIA)


def test_pagine_numerano_le_frasi_e_tolgono_codice_link_e_immagini():
    gt = {"p.md": "---\ntitle: x\n---\n# Pagina\n\nSee [the parameter docs](x.md) for the full list of values.\n\n"
                  "![figura](img.png)\n\n```\nThe data link loss failsafe is triggered in code.\n```\n\n"
                  "| a | b |\n|---|---|\n| riga | tabella |\n\nThe data link loss failsafe is triggered in code.\n"}
    fr = indicizza(gt)
    testo, visibili = rendi(gt, fr)["p.md"]
    assert visibili == {f.id for f in fr}
    assert "title:" not in testo and "img.png" not in testo and "x.md" not in testo and "```" not in testo
    assert "the parameter docs for the full list" in testo
    assert "| riga | tabella |" in testo  # le tabelle si leggono, anche se non si citano
    # la frase compare una volta sola, fuori dal codice, con il suo numero
    assert testo.count("The data link loss failsafe is triggered in code.") == 1
    f = next(f for f in fr if f.testo.startswith("The data link"))
    assert f"[{f.id}] The data link" in testo


def test_tutte_le_pagine_se_stanno_nel_tetto():
    rg = regia([])
    assert rg.scegli_pagine("qualsiasi") == list(GT)
    assert rg.visibili == {"S1", "S2", "S3"}


def test_oltre_il_tetto_sceglie_le_pagine_pertinenti(monkeypatch):
    rg = regia([])
    monkeypatch.setattr(I, "TETTO_PAGINE_TOKEN", rg.stima_token(rg.pagine["b.md"][0]) + 1)
    assert rg.scegli_pagine("RC receivers signal loss") == ["b.md"]
    assert rg.visibili == {"S3"}
    assert rg.diario["pagine"]["escluse"] == ["a.md"]


def test_prefisso_uguale_in_ogni_passo_dopo_l_ambito():
    """È la condizione perché il backend riusi la cache del prompt."""
    rg = regia([{"protezioni": []}, {"eventi": [{"nome": "Spoofing dei comandi MAVLink", "superficie": "radio",
                                                 "perche": "(S1)"}]}])
    rg.scegli_pagine("x")
    rg.protezioni("collegamento radio")
    rg.eventi("collegamento radio", esclusi=["bus interni"])
    a, b = rg.chiama.ricevuti
    p = rg.prefisso()
    assert a.startswith(p) and b.startswith(p) and "[S2] The data link" in p and RICHIESTA in p


def test_riconosce_le_affermazioni_di_assenza():
    assert I.frasi_di_assenza("Il controllo non è documentato (S1). Il failsafe reagisce (S2).") == \
        ["Il controllo non è documentato (S1)."]
    assert I.frasi_di_assenza("Nessuna autenticazione dei messaggi.")
    assert not I.frasi_di_assenza("Il failsafe reagisce entro 5 secondi (S2).")


@pytest.mark.parametrize("frase", [
    # falsi negativi della 2.0: cinque trovati dalla revisione del 16/11, uno nella sonda del 17/11
    "Il sistema si affida soltanto a un controllo.", "È l'unico controllo disponibile.",
    "Il collegamento non dispone di autenticazione.", "PX4 non implementa autenticazione.",
    "Il comportamento non è stato documentato.", "La documentazione non specifica test di coerenza."])
def test_la_regex_trova_i_limiti_impliciti(frase):
    assert I.frasi_di_assenza(frase)


def test_eventi_ne_accetta_uno_solo_e_vuole_la_superficie():
    rg = regia([{"eventi": [{"nome": "Jamming della radio di telemetria", "perche": "(S2)"}]},
                {"eventi": [{"nome": "Jamming della radio di telemetria", "superficie": "radio", "perche": "(S2)"}]}])
    rg.scegli_pagine("x")
    assert len(rg.eventi("radio", n_elementi=4)) == 1
    assert "superficie" in rg.tracce[0]["errore"]


EVENTO = {"nome": "Spoofing dei comandi", "superficie": "radio", "perche": "(S1)"}


def verifica(*esiti, vulnerabilita="il failsafe copre la perdita del collegamento ma non lo spoofing (S2)",
             motivazione="perché (S3)", **cambiati):
    return {"esiti": [{"id": f"A{i}", "pertinenti": "", "esito": e, "prove": "(S2)" if e != "non_determinabile" else "",
                       "nota": "."} for i, e in enumerate(esiti, 1)],
            "vulnerabilita": vulnerabilita, "motivazione": motivazione,
            "valori_cambiati": [{"campo": k, "valore": v} for k, v in cambiati.items()]}


def test_assenza_smentita_cambia_solo_i_campi_contestati():
    rg = regia([riga_json(vulnerabilita="non è documentato alcun failsafe (S1)", motivazione="perché (S3)"),
                verifica("smentita", likelihood_success="Low")])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert r["vulnerabilita"].startswith("il failsafe copre") and r["likelihood_success"] == "Low"
    assert r["intent"] == "High" and r["overall"] == overall("High", "Low")  # il resto invariato, matrici ricalcolate
    assert r["controlli"] == {"assenze": "eseguita"}
    a = rg.diario["assenze"][0]
    assert a["affermazioni"] == 1 and a["esiti"] == {"smentita": 1} and a["smentite"][0].endswith("(S2)")
    # le frasi citate restano fra quelle mostrate: una citazione può essere stata fraintesa
    assert "S1 [a.md]" in rg.chiama.ricevuti[1].split("cercate in tutto il corpus")[1]


def test_affermazione_dichiarata_attiva_la_verifica_senza_regex():
    """Il modello dichiara un limite che la regex non vede; i termini inglesi trovano la frase giusta."""
    riga = riga_json(vulnerabilita="il failsafe copre ogni guasto del collegamento (S1)", motivazione="perché (S3)",
                     affermazioni_assenza=[{"affermazione": "il failsafe copre ogni guasto del collegamento",
                                            "termini": "data link loss failsafe telemetry"}])
    rg = regia([riga, verifica("sostenuta")])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert r["controlli"]["assenze"] == "eseguita"
    assert "S2 [a.md] The data link loss failsafe" in rg.chiama.ricevuti[1]


def test_smentita_senza_prove_si_rifiuta_non_determinabile_no():
    rg = regia([riga_json(vulnerabilita="non è documentato alcun failsafe (S1)", motivazione="perché (S3)"),
                verifica("smentita") | {"esiti": [{"id": "A1", "pertinenti": "", "esito": "smentita", "prove": "", "nota": "."}]},
                verifica("non_determinabile", vulnerabilita="il failsafe non è descritto nelle pagine esaminate (S1)")])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert "prove" in rg.tracce[1]["errore"]
    assert r["vulnerabilita"].endswith("pagine esaminate (S1)")


def test_senza_assenze_nessuna_verifica():
    rg = regia([RIGA_PIENA])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert len(rg.tracce) == 1 and r["controlli"] == {"assenze": "non_necessaria"}


def test_verifica_fallita_tiene_la_riga_ma_la_segna():
    originale = riga_json(vulnerabilita="non è documentato alcun failsafe (S1)")
    rg = regia([originale] + [{"esiti": "no"}] * (MAX_CORREZIONI + 1))
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert r["vulnerabilita"] == originale["vulnerabilita"] and r["controlli"]["assenze"] == "non_riuscita"
    assert rg.diario["passi_falliti"][0]["fase"].startswith("assenze:")
    stato, motivi = rg.stato([r | {"evento": EVENTO["nome"]}])
    assert stato == "parziale" and "TE-01: verifica delle assenze non riuscita" in motivi[0]


def test_riferimento_attaccato_a_una_parola_si_rifiuta():
    rg = regia([RIGA_PIENA | {"motivazione": "i failsafe [S3raggiunti] non bastano"}, RIGA_PIENA])
    rg.scegli_pagine("x")
    rg.riga("collegamento", EVENTO)
    assert "S3r" in rg.tracce[0]["errore"] and rg.tracce[1]["esito"] == "ok"


def test_stime_senza_base_solo_campi_di_scala():
    rg = regia([RIGA_PIENA | {"stime_senza_base": ["avversario"]}, RIGA_PIENA | {"stime_senza_base": ["targeting"]}])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert "stime_senza_base" in rg.tracce[0]["errore"] and r["stime_senza_base"] == ["targeting"]


PROTEZIONE = {"nome": "failsafe", "tipo": "failsafe o reazione", "condizioni": "perdita del collegamento (S2)",
              "azione": "reagisce alla perdita (S2)", "limiti_documentati": "", "limiti_ipotizzati": "non vede lo spoofing"}
DENTRO = {"verdetti": [{"id": "R1", "esito": "dentro", "clausola": "", "perche": "."}]}


def _copione_completo(sezioni):
    return ([{"elementi": ["collegamento radio di telemetria", "ricevitore del radiocomando"], "esclusi": ["bus interni"]}]
            + [{"protezioni": [PROTEZIONE]},
               {"eventi": [{"nome": "Jamming della radio di telemetria", "superficie": "radio", "perche": "(S2)"}]},
               RIGA_PIENA, DENTRO]
            + [{"protezioni": []},
               {"eventi": [{"nome": "Binding abusivo del radiocomando", "superficie": "ricevitore", "perche": "(S3)"}]},
               RIGA_PIENA, DENTRO]
            + sezioni + [{"mancanti": ["data", "team", "missione"]}])


def test_esegui_monta_il_rapporto_con_due_elementi():
    rg = regia(_copione_completo([{"testo": SEZ}] * 4))
    md, info = rg.esegui()
    assert md.count("| TE-0") == 2 and "[DA FORNIRE: team]" in md
    assert info["esclusi"] == ["bus interni"] and info["diario"]["pagine"]["escluse"] == []
    assert info["speso"]["chiamate"] == 1 + 4 + 4 + 4 + 1
    assert info["stato"] == "verificato" and info["motivi_parziale"] == []
    assert "### Omissioni e controlli non riusciti\n\nNessuna" in md
    assert md.index("### Omissioni") < md.index("## 5. ")
    assert all(r["controlli"] == {"assenze": "non_necessaria", "confine": "eseguita"} for r in info["righe"])


def test_ogni_passo_della_2_1_vincola_la_decodifica():
    rg = regia(_copione_completo([{"testo": SEZ}] * 4))
    rg.esegui()
    assert all(rg.chiama.schemi)
    riga = rg.chiama.schemi[3]
    assert riga["properties"]["targeting"]["enum"] == ["Very Low", "Low", "Moderate", "High", "Very High"]
    assert "stime_senza_base" in riga["required"]


def test_le_stime_senza_base_si_vedono_nel_rapporto():
    copione = _copione_completo([{"testo": SEZ}] * 4)
    copione[3] = RIGA_PIENA | {"stime_senza_base": ["targeting", "intent"], "assunzioni": "avversario esterno",
                               "dati_mancanti": ["profilo dell'avversario", "missione"]}
    md, info = regia(copione).esegui()
    assert ("*(stime senza base sufficiente, ipotesi di lavoro: targeting, intent. assunzioni: avversario esterno. "
            "dati mancanti: profilo dell'avversario; missione.)*") in md
    assert info["stato"] == "verificato"  # una stima dichiarata non è un controllo mancato


def test_una_sezione_fallita_non_butta_via_il_rapporto():
    cattiva = [{"testo": "corto"}] * (MAX_CORREZIONI + 1)
    rg = regia(_copione_completo([{"testo": SEZ}] + cattiva + [{"testo": SEZ}] * 2))
    md, info = rg.esegui()
    assert "non prodotto dalla regia" in md and md.count("| TE-0") == 2
    assert info["diario"]["passi_falliti"][0]["fase"].startswith("sezione:")
    assert info["stato"] == "parziale" and "Passo non riuscito: sezione:" in md


def test_una_riga_persa_rende_parziale_il_rapporto():
    copione = _copione_completo([{"testo": SEZ}] * 4)
    copione[7:9] = [{"threat_sources": "x"}] * (MAX_CORREZIONI + 1)  # niente righe, niente confine
    md, info = regia(copione).esegui()
    assert md.count("| TE-0") == 1 and info["stato"] == "parziale"
    assert "Perso: evento «Binding abusivo del radiocomando»" in md


def test_budget_a_un_passo_dall_inizio_non_lascia_righe(monkeypatch):
    monkeypatch.setitem(I.BUDGET, "chiamate", 1)
    rg = regia(_copione_completo([{"testo": SEZ}] * 4))
    with pytest.raises(I.ErroreRegia, match="nessuna riga valida.*budget"):
        rg.esegui()


def test_budget_esaurito_dopo_le_righe_tiene_il_rapporto(monkeypatch):
    """Obiezione 3 della revisione: allo scadere del budget il rapporto non si perde e non partono altre chiamate."""
    monkeypatch.setitem(I.BUDGET, "chiamate", 6)
    rg = regia(_copione_completo([{"testo": SEZ}] * 4))
    md, info = rg.esegui()
    assert info["speso"]["chiamate"] == 6 and md.count("| TE-0") == 1
    assert info["stato"] == "parziale" and "Budget esaurito" in md and "non prodotto dalla regia" in md


def test_budget_per_istanza_cambia_solo_le_voci_date():
    """Studio alza solo i secondi; il banco A resta su BUDGET (5/12, T1 su CPU)."""
    rg = I.RegiaIntera(Copione([]), GT, RICHIESTA, "estratto", METODOLOGIA, budget={"secondi": 21600})
    assert rg.budget == {**I.BUDGET, "secondi": 21600}
    stretto = I.RegiaIntera(Copione(_copione_completo([{"testo": SEZ}] * 4)), GT, RICHIESTA, "estratto",
                            METODOLOGIA, budget={"chiamate": 6})
    md, info = stretto.esegui()
    assert info["speso"]["chiamate"] == 6 and "Budget esaurito" in md
    assert I.RegiaIntera(Copione([]), GT, RICHIESTA, "estratto", METODOLOGIA).budget == I.BUDGET


class BackendMorto(Copione):
    """Dopo il copione il backend risponde solo con errori HTTP, come LM Studio
    dopo una memoria GPU esaurita (16/11, a001: HTTP 400 fino al ricaricamento)."""

    def __call__(self, sistema, utente, schema=None):
        if not self.risposte:
            import urllib.error
            raise urllib.error.HTTPError("http://localhost:1234/v1/chat/completions", 400, "Bad Request", {}, None)
        return super().__call__(sistema, utente, schema)


def test_backend_morto_dopo_le_righe_non_butta_via_il_rapporto():
    copione = _copione_completo([])[:-1]  # righe complete, poi il backend muore
    rg = I.RegiaIntera(BackendMorto(copione), GT, RICHIESTA, "estratto", METODOLOGIA)
    md, info = rg.esegui()
    assert md.count("| TE-0") == 2 and "non prodotto dalla regia" in md
    fasi = [p["fase"] for p in info["diario"]["passi_falliti"]]
    assert any(f.startswith("sezione:") for f in fasi) and "da_fornire" in fasi
    assert all("backend" in p["errore"] for p in info["diario"]["passi_falliti"])


# ---------- incremento 2 della 2.1 (18/11) ----------

def test_scheda_strutturata_separa_limiti_documentati_e_ipotizzati():
    citato = PROTEZIONE | {"limiti_ipotizzati": "non copre lo spoofing (S1)"}
    rg = regia([{"protezioni": [PROTEZIONE | {"tipo": "magia"}]}, {"protezioni": [PROTEZIONE | {"azione": "reagisce"}]},
                {"protezioni": [citato]}])
    rg.scegli_pagine("x")
    assert rg.protezioni("radio") == [citato]  # un'ipotesi può citare: l'etichetta la tiene distinta
    assert "tipo" in rg.tracce[0]["errore"] and "azione" in rg.tracce[1]["errore"]
    testo = rg._testo_protezioni([PROTEZIONE])
    assert "failsafe [failsafe o reazione]: reagisce alla perdita (S2)" in testo
    assert "limiti ipotizzati, non documentati: non vede lo spoofing" in testo


def test_un_doppione_si_corregge_e_all_ultimo_tentativo_si_scarta():
    ev = {"nome": "Jamming della radio di telemetria", "superficie": "radio", "perche": "(S2)"}
    lista = {"eventi": [ev, ev | {"nome": "Spoofing dei comandi MAVLink"}]}
    rg = regia([lista] * (MAX_CORREZIONI + 1))
    rg.scegli_pagine("x")
    assert [e["nome"] for e in rg.eventi("radio", gia=["Jamming della radio di telemetria"])] == \
        ["Spoofing dei comandi MAVLink"]
    assert all("ripete" in x["errore"] for x in rg.tracce[:MAX_CORREZIONI])
    assert rg.diario["eventi_doppi"][0]["evento"] == "Jamming della radio di telemetria"


def test_nome_simile_di_un_altro_elemento_all_ultimo_tentativo_si_qualifica():
    """Ciclo 005: «… via MAVLink su Ethernet» non è «… via radio» di un altro elemento.
    Simile ma non uguale, all'ultimo tentativo: si tiene col nome qualificato dall'elemento.
    Uguale, o doppione nella stessa risposta: si scarta come prima."""
    gia = "Iniezione di comandi di volo falsificati via radio"
    simile = {"nome": "Iniezione di comandi di volo falsificati via MAVLink su Ethernet", "superficie": "link",
              "perche": "(S2)"}
    lista = {"eventi": [simile, simile | {"nome": gia}, simile]}
    rg = regia([lista] * (MAX_CORREZIONI + 1))
    rg.scegli_pagine("x")
    nomi = [e["nome"] for e in rg.eventi("collegamento con il computer di bordo", gia=[gia])]
    assert nomi == [simile["nome"] + " (collegamento con il computer di bordo)"]
    assert not simili(nomi[0], gia)
    assert rg.diario["eventi_qualificati"] == [{"elemento": "collegamento con il computer di bordo",
                                                "evento": simile["nome"], "simile_a": gia}]
    assert [d["evento"] for d in rg.diario["eventi_doppi"]] == [gia, simile["nome"]]


def test_prima_dell_ultimo_tentativo_un_nome_simile_si_fa_correggere():
    gia = "Iniezione di comandi di volo falsificati via radio"
    simile = {"nome": "Iniezione di comandi di volo falsificati via Ethernet", "superficie": "link", "perche": "(S2)"}
    rg = regia([{"eventi": [simile]}, {"eventi": [simile | {"nome": "Spoofing dei setpoint offboard"}]}])
    rg.scegli_pagine("x")
    assert [e["nome"] for e in rg.eventi("offboard", gia=[gia])] == ["Spoofing dei setpoint offboard"]
    assert "ripete" in rg.tracce[0]["errore"] and rg.diario["eventi_qualificati"] == []


@pytest.mark.parametrize("eventi", [{}, "", [None]])
def test_eventi_malformati_si_correggono_la_lista_vuota_no(eventi):
    """Revisione, rilievo 7: {} o "" non sono «nessun evento plausibile»."""
    rg = regia([{"eventi": eventi}, {"eventi": []}])
    rg.scegli_pagine("x")
    assert rg.eventi("radio") == [] and "lista di oggetti" in rg.tracce[0]["errore"]


def _righe_finte(*nomi):
    return [riga_json() | {"evento": n, "elemento": "radio", "controlli": {"assenze": "non_necessaria"}} for n in nomi]


def test_confine_sulle_righe_complete_scarta_fuori_e_segna_incerto():
    """Obiezione 7: verdetti per id, in qualsiasi ordine; 'incerto' resta visibile."""
    rg = regia([{"verdetti": [{"id": "R2", "esito": "fuori", "clausola": "bus interni esclusi", "perche": "."},
                              {"id": "R1", "esito": "incerto", "clausola": "companion computer", "perche": "non chiaro"}]}])
    rg.scegli_pagine("x")
    tenute = rg.confine("radio", _righe_finte("Jamming della radio", "Iniezione sul bus"), ["bus interni"])
    assert [r["evento"] for r in tenute] == ["Jamming della radio"]
    assert tenute[0]["controlli"]["confine"] == "incerto"
    assert rg.diario["fuori_confine"][0] | {"perche": None} == {"elemento": "radio", "evento": "Iniezione sul bus",
                                                               "clausola": "bus interni esclusi", "perche": None}
    assert "vulnerabilita: nessuna autenticazione" in rg.chiama.ricevuti[0]  # la riga intera, non solo l'evento
    s = rg.segnalazioni(tenute)
    assert s[0].startswith("TE-01: confine incerto (companion computer") and "Scartata fuori confine" in s[1]


def test_confine_vuole_ogni_id_e_la_clausola():
    rg = regia([{"verdetti": [{"id": "R1", "esito": "dentro", "clausola": "", "perche": "."}]},
                {"verdetti": [{"id": "R1", "esito": "fuori", "clausola": "", "perche": "."},
                              {"id": "R2", "esito": "dentro", "clausola": "", "perche": "."}]},
                {"verdetti": [{"id": "R1", "esito": "dentro", "clausola": "", "perche": "."},
                              {"id": "R2", "esito": "dentro", "clausola": "", "perche": "."}]}])
    rg.scegli_pagine("x")
    assert len(rg.confine("radio", _righe_finte("Jamming della radio", "Spoofing dei comandi"), [])) == 2
    assert "R1, R2" in rg.tracce[0]["errore"] and "clausola" in rg.tracce[1]["errore"]


def test_elemento_senza_eventi_e_un_risultato_dichiarato():
    copione = _copione_completo([{"testo": SEZ}] * 4)
    copione[6:9] = [{"eventi": []}]
    md, info = regia(copione).esegui()
    assert md.count("| TE-0") == 1 and info["stato"] == "verificato"
    assert info["diario"]["senza_eventi"] == [{"elemento": "ricevitore del radiocomando", "perche": "nessuno"}]
    assert "Elemento «ricevitore del radiocomando»: nessun evento avversario" in md


def test_esiti_per_id_in_qualsiasi_ordine_e_in_parte_con_prove():
    """Il 18/11 il modello ha invertito l'ordine degli esiti in 6 prove su 6."""
    riga = riga_json(vulnerabilita="non è documentato alcun failsafe (S1)", motivazione="perché (S3)",
                     affermazioni_assenza=[{"affermazione": "nessun controllo di integrità", "termini": "integrity CRC"}])
    al_contrario = verifica("in_parte", "non_determinabile")
    al_contrario["esiti"] = al_contrario["esiti"][::-1]
    senza_prove = verifica("in_parte", "non_determinabile")
    senza_prove["esiti"][0]["prove"] = ""
    rg = regia([riga, senza_prove, al_contrario])
    rg.scegli_pagine("x")
    r = rg.riga("collegamento", EVENTO)
    assert "prove" in rg.tracce[1]["errore"] and r["controlli"]["assenze"] == "eseguita"
    a = rg.diario["assenze"][0]
    assert a["esiti"] == {"in_parte": 1, "non_determinabile": 1}
    assert a["in_parte"][0].startswith("nessun controllo di integrità") and a["smentite"] == a["sostenute"] == []


def test_il_revisore_vede_le_frasi_della_scheda_una_volta_in_ordine_di_corpus():
    rg = regia([riga_json(vulnerabilita="manca una protezione (S1)", motivazione="perché (S1)",
                          affermazioni_assenza=[{"affermazione": "manca una protezione", "termini": "MAVLink protocol"}]),
                verifica("in_parte")])
    rg.scegli_pagine("x")
    rg.diario["protezioni"]["collegamento"] = [PROTEZIONE | {"azione": "segnala la perdita (S3)"}]
    rg.riga("collegamento", EVENTO)
    consegna = rg.chiama.ricevuti[1].split("in ordine di pagina:\n")[1]
    assert consegna.count("S3 [b.md]") == 1 and consegna.index("S1 [a.md]") < consegna.index("S3 [b.md]")


def test_elemento_con_soli_doppioni_e_un_evento_perso_dichiarato():
    """Revisione, rilievo 1: un nome simile non prova una copertura; su a002 il
    doppione era un evento diverso."""
    copione = _copione_completo([{"testo": SEZ}] * 4)
    doppio = {"eventi": [{"nome": "Jamming della radio di telemetria", "superficie": "ricevitore", "perche": "(S3)"}]}
    copione[6:9] = [doppio] * (MAX_CORREZIONI + 1)
    md, info = regia(copione).esegui()
    assert info["stato"] == "parziale" and info["diario"]["senza_eventi"] == []
    assert "Perso: evento «Jamming della radio di telemetria», elemento «ricevitore del radiocomando»" in md
    assert "criterio dei doppioni" in md


def test_zero_righe_con_ogni_elemento_valutato_e_un_rapporto():
    """Revisione, rilievo 2."""
    copione = _copione_completo([{"testo": SEZ}] * 4)
    copione[2:5] = [{"eventi": []}]
    copione[4:7] = [{"eventi": []}]  # dopo il primo taglio: scheda 2 all'indice 3, eventi 2 dal 4
    md, info = regia(copione).esegui()
    assert info["righe"] == [] and info["stato"] == "verificato"
    assert md.count("nessun evento avversario reso plausibile") == 2


def test_il_confine_vede_superficie_e_assunzioni():
    """Revisione, rilievo 3: un'esclusione che compare solo nella superficie o nelle assunzioni."""
    riga = riga_json() | {"evento": "Jamming", "elemento": "radio", "controlli": {"assenze": "non_necessaria"},
                          "superficie": "bus interno CAN", "assunzioni": "accesso fisico al bus", "dati_mancanti": []}
    rg = regia([{"verdetti": [{"id": "R1", "esito": "fuori", "clausola": "bus interni", "perche": "."}]}])
    rg.scegli_pagine("x")
    assert rg.confine("radio", [riga], ["bus interni"]) == []
    assert "superficie: bus interno CAN" in rg.chiama.ricevuti[0]
    assert "assunzioni: accesso fisico al bus" in rg.chiama.ricevuti[0]


def test_budget_fra_due_righe_nomina_gli_eventi_non_compilati(monkeypatch):
    """Revisione, rilievo 4."""
    copione = _copione_completo([{"testo": SEZ}] * 4)
    copione[2] = {"eventi": [{"nome": "Jamming della radio di telemetria", "superficie": "radio", "perche": "(S2)"},
                             {"nome": "Spoofing dei comandi MAVLink", "superficie": "radio", "perche": "(S1)"}]}
    monkeypatch.setitem(I.BUDGET, "chiamate", 4)
    md, info = regia(copione).esegui()
    assert len(info["righe"]) == 1 and info["righe"][0]["controlli"]["confine"] == "non_riuscita"
    assert info["righe_fallite"] == [{"elemento": "collegamento radio di telemetria",
                                      "evento": "Spoofing dei comandi MAVLink", "errore": "budget esaurito"}]
    assert "Perso: evento «Spoofing dei comandi MAVLink»" in md


def test_dalla_scheda_conta_le_frasi_distinte(monkeypatch):
    """Revisione, rilievo 5: due schede con gli stessi riferimenti non sprecano il tetto."""
    monkeypatch.setattr(I, "MAX_DALLA_SCHEDA", 2)
    rg = regia([])
    rg.scegli_pagine("x")
    scheda = [PROTEZIONE | {"condizioni": "", "azione": "(S1) (S2) (S3)"}]
    rg.diario["protezioni"] = {"a": scheda, "b": scheda}
    assert [f.id for f in rg.dalla_scheda(["a", "b"])] == ["S1", "S2"]


@pytest.mark.parametrize("voci", [[None], [{"id": "A1"}, {"id": "A1"}], [{"id": 1}]])
def test_per_id_rifiuta_voci_malformate_con_valueerror(voci):
    """Revisione, rilievo 6: un AttributeError attraversava _passo e faceva perdere il rapporto."""
    with pytest.raises(ValueError):
        I._per_id(voci, "A", len(voci), "esiti")


def test_prove_di_un_non_determinabile_si_validano():
    """Revisione, rilievo 9."""
    rg = regia([])
    o = {"esiti": [{"id": "A1", "pertinenti": "", "esito": "non_determinabile", "prove": "(S99)", "nota": "."}]}
    with pytest.raises(ValueError, match="S99"):
        rg._valida_esiti(o, 1, {"S1"})


def test_scheda_all_ultimo_tentativo_scarta_la_voce_e_tiene_le_altre():
    """a002, 18/11: due schede su 12 perse per una voce senza citazione."""
    senza = PROTEZIONE | {"nome": "protezione vaga", "azione": "protegge"}
    rg = regia([{"protezioni": [PROTEZIONE, senza]}] * (MAX_CORREZIONI + 1))
    rg.scegli_pagine("x")
    assert rg.protezioni("radio") == [PROTEZIONE]
    assert rg.diario["protezioni_scartate"][0]["elemento"] == "radio"


def test_un_messaggio_con_fonte_non_diventa_una_citazione_nel_rapporto():
    """a002, 18/11: il motivo copiava «[fonte: ...]» e il valutatore lo contava."""
    rg = regia([])
    rg.diario["passi_falliti"].append({"fase": "protezioni:x", "errore": "azione: non scrivere citazioni [fonte: ...] qui"})
    _, motivi = rg.stato([])
    assert "[fonte:" not in motivi[0]
