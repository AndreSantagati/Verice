"""TDD Passo B — Verifica per affermazione (`verifica_affermazioni.py`), integrazione in
`RevisoreBozza` e harness prova cieca a 3 bracci (`scripts/prova_cieca_affermazioni.py`).

100% offline, zero chiamate reali a modelli, compatibilità stretta Python 3.11+.
"""
import ast
import json
import sys
from pathlib import Path

import pytest

from verice.vestiti.grc import definizioni as D
from verice.vestiti.grc import regia_fasi as RFA

RADICE = Path(__file__).resolve().parents[1]
if str(RADICE / "scripts") not in sys.path:
    sys.path.insert(0, str(RADICE / "scripts"))


METODOLOGIA_TEST = D.valida({
    "id": "met-verifica-aff",
    "nome": "Verifica Conformità Test",
    "descrizione": "Metodologia minima per testare RevisoreBozza con verifica per affermazione.",
    "standard": "Norma Test",
    "tipo_valutazione": "conformita",
    "fasi": [
        {
            "id": "controlli",
            "titolo": "Controlli Tecnici",
            "consegna": "Verifica i controlli tecnici descritti.",
            "tipo": "verifica",
            "prefisso": "CT",
            "stati": [{"valore": "Conforme"}, {"valore": "Non conforme"}],
        },
        {
            "id": "backup",
            "titolo": "Continuità e Backup",
            "consegna": "Verifica le soglie di backup e ripristino.",
            "tipo": "verifica",
            "prefisso": "BK",
            "stati": [{"valore": "Conforme"}, {"valore": "Non conforme"}],
        },
    ],
    "istruzioni_dominio": "Usa solo dati presenti nei documenti.",
    "esempio_guida": "Sistema Test.",
})


# ---------- 1. Scomposizione in unità atomiche + filtro verificabilità ----------

def test_estrai_affermazioni_righe_tabella_con_intestazioni_e_frasi_prosa_con_contesto():
    from verice.vestiti.grc import verifica_affermazioni as VA

    blocchi = [
        {
            "id_breve": "T1",
            "file": "matrice.xlsx",
            "pagina": "",
            "sezione": "Foglio Controlli",
            "tipo_blocco": "tabella",
            "testo": (
                "[Tabella T1 · Foglio Controlli]\n"
                "| Codice | Soglia | Frequenza |\n"
                "| --- | --- | --- |\n"
                "| CTL-19 | 60 giorni | mensile |\n"
                "| CTL-20 | 99,9% | continua |\n"
            ),
        },
        {
            "id_breve": "B1",
            "file": "policy.md",
            "pagina": "pag. 2",
            "sezione": "Sez. 4.2 Gestione Backup",
            "tipo_blocco": "testo",
            "testo": (
                "Il presente capitolo descrive in termini generali il contesto operativo dell'azienda.\n"
                "Di seguito sono riportati gli obiettivi del documento.\n"
                "Secondo la Sez. 4.2 il backup giornaliero deve essere cifrato e conservato per 90 giorni. "
                "Esso richiede inoltre la verifica di ripristino ogni 30 giorni."
            ),
        },
    ]

    estr = VA.estrai_affermazioni(blocchi, prefisso="AF")
    # 2 righe tabella + 2 frasi verificabili; 2 frasi puramente descrittive escluse
    assert estr["righe_lette"] == 2
    assert estr["affermazioni_verificabili"] == 4
    assert estr["frasi_descrittive_escluse"] == 2
    assert estr["totale_unita"] == 6

    affs = estr["affermazioni"]
    # Prima riga tabella preserva intestazioni e attributi strutturati
    af_tab = affs[0]
    assert af_tab["id"] == "AF1"
    assert af_tab["chiave_riga"] == "CTL-19"
    assert "CTL-19" in af_tab["testo"] and "Soglia: 60 giorni" in af_tab["testo"]
    assert "Frequenza: mensile" in af_tab["testo"]
    assert af_tab["attributi"]["Soglia"] == "60 giorni"
    assert af_tab["file"] == "matrice.xlsx" and af_tab["id_blocco"] == "T1"

    # Frasi di prosa: "Sez. 4.2" non spezzata male; la seconda frase con pronome "Esso" eredita contesto
    frasi_prosa = [a for a in affs if a["tipo_origine"] == "testo"]
    assert len(frasi_prosa) == 2
    assert "Sez. 4.2" in frasi_prosa[0]["testo"] and "90 giorni" in frasi_prosa[0]["testo"]
    assert frasi_prosa[0]["sezione"] == "Sez. 4.2 Gestione Backup"
    assert "30 giorni" in frasi_prosa[1]["testo"]
    assert "90 giorni" in frasi_prosa[1]["contesto"]


# ---------- 2. Livello 1 — Deterministico Python (0 chiamate LLM) ----------

def test_livello1_python_contraddizione_supporto_confini_numerici_valute_e_date():
    from verice.vestiti.grc import verifica_affermazioni as VA

    blocchi_a = [
        {
            "id_breve": "BZ1",
            "file": "bozza.md",
            "sezione": "Tabella Bozza",
            "tipo_blocco": "tabella",
            "testo": (
                "| Codice | Soglia | Scadenza | SLA | Penale |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| CTL-19 | 365 giorni | 2026-03-01 | 99,9% | 500 € |\n"
                "| CTL-20 | 60 giorni | 2026-03-01 | 99.9 % | € 500 |\n"
                "| CTL-21 | 4 ore | 2026-04-01 | 10% | 500 EUR |\n"
            ),
        },
    ]
    blocchi_b = [
        {
            "id_breve": "T1",
            "file": "soglie_ufficiali.xlsx",
            "sezione": "Foglio Controlli",
            "tipo_blocco": "tabella",
            "testo": (
                "[Tabella T1 · Foglio Controlli]\n"
                "| Codice | Soglia | Scadenza | SLA | Penale |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| CTL-19 | 60 giorni | 2026-03-01 | 99,9% | 500 € |\n"
                "| CTL-20 | 60 giorni | 2026-03-01 | 99,9% | 500 € |\n"
                "| CTL-21 | 24 ore | 2026-04-01 | 110% | 500 € |\n"
            ),
        },
    ]

    chiamate_llm = []

    def modello_mai_chiamato(*a, **kw):
        chiamate_llm.append((a, kw))
        raise AssertionError("Livello 1 Python doveva risolvere senza chiamare il modello!")

    res = VA.esegui_verifica_affermazioni(blocchi_a, blocchi_b, chiama_modello=modello_mai_chiamato)
    assert chiamate_llm == []
    cop = res["copertura"]
    assert cop["verificate_python"] == 3
    assert cop["verificate_modello"] == 0
    assert cop["contraddette"] == 2
    assert cop["supportate"] == 1

    per_chiave = {a["chiave_riga"]: a for a in res["affermazioni"]}
    # CTL-19: 365 giorni vs 60 giorni -> contraddetta deterministica
    assert per_chiave["CTL-19"]["esito"] == "contraddetta"
    assert per_chiave["CTL-19"]["metodo"] == "python"
    assert per_chiave["CTL-19"]["valore_affermato"] == "365 giorni"
    assert per_chiave["CTL-19"]["valore_fonte"] == "60 giorni"
    assert per_chiave["CTL-19"]["id_fonte"] == "T1"
    # CTL-20: 60 giorni == 60 giorni, 99.9 % == 99,9%, € 500 == 500 € -> supportata!
    assert per_chiave["CTL-20"]["esito"] == "supportata"
    assert per_chiave["CTL-20"]["metodo"] == "python"
    # CTL-21: "4 ore" NON matcha "24 ore" (e "10%" NON matcha "110%") -> contraddetta!
    assert per_chiave["CTL-21"]["esito"] == "contraddetta"
    assert per_chiave["CTL-21"]["metodo"] == "python"
    assert per_chiave["CTL-21"]["valore_affermato"] in ("4 ore", "10%")


# ---------- 3. Livello 2 LLM: schema ordine, anti-invenzione, errore parziale, budget ----------

def test_livello2_llm_schema_ordine_anti_invenzione_e_errore_parziale():
    from verice.vestiti.grc import verifica_affermazioni as VA

    blocchi_a = [
        {
            "id_breve": "BZ1",
            "file": "bozza.md",
            "sezione": "Accessi",
            "tipo_blocco": "testo",
            "testo": (
                "Il portale amministrativo richiede autenticazione con solo utente e credenziale fissa. "
                "I registri di audit devono essere archiviati sul server locale senza replica esterna. "
                "Il canale di amministrazione consente connessioni non protette sulla rete pubblica."
            ),
        },
    ]
    blocchi_b = [
        {
            "id_breve": "B1",
            "file": "policy_sicurezza.md",
            "sezione": "Accessi e Rete",
            "tipo_blocco": "testo",
            "testo": (
                "Il portale amministrativo richiede autenticazione a due fattori obbligatoria per tutti gli operatori. "
                "I registri di audit devono essere inviati in tempo reale al collettore SIEM centralizzato. "
                "Il canale di amministrazione impone tunnel cifrato VPN dedicato e blocca connessioni dirette."
            ),
        },
    ]

    chiamate = []

    def finto_llm(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate.append({"utente": utente, "schema": schema_json, "logprobs": logprobs})
        idx = len(chiamate)
        enum_ev = schema_json["properties"]["id_evidenza"]["enum"]
        prima_ev = next(x for x in enum_ev if isinstance(x, str))
        if idx == 1:
            # 1ª affermazione: contraddizione reale con valore_fonte realmente presente nell'evidenza
            return {
                "testo": json.dumps({
                    "motivazione": "La policy impone due fattori mentre la bozza indica credenziale fissa.",
                    "id_evidenza": prima_ev,
                    "valore_fonte": "autenticazione a due fattori obbligatoria",
                    "valore_affermato": "solo utente e credenziale fissa",
                    "esito": "contraddetta",
                }, ensure_ascii=False),
            }
        if idx == 2:
            # 2ª affermazione: valore_fonte INVENTATO -> deve degradare a da_verificare!
            return {
                "testo": json.dumps({
                    "motivazione": "Contraddizione presunta sui log.",
                    "id_evidenza": prima_ev,
                    "valore_fonte": "blockchain immutabile quantistica certificata",
                    "valore_affermato": "senza replica esterna",
                    "esito": "contraddetta",
                }, ensure_ascii=False),
            }
        # 3ª affermazione: eccezione -> deve preservare le prime due e segnare stato parziale
        raise RuntimeError("Timeout simulato su affermazione 3")

    res = VA.esegui_verifica_affermazioni(blocchi_a, blocchi_b, chiama_modello=finto_llm, max_chiamate_llm=10)
    assert len(chiamate) == 3

    # Verifica ordine schema: motivazione, id_evidenza, valore_fonte PRIMA di esito
    chiavi_schema = list(chiamate[0]["schema"]["properties"].keys())
    assert chiavi_schema.index("motivazione") < chiavi_schema.index("esito")
    assert chiavi_schema.index("id_evidenza") < chiavi_schema.index("esito")
    assert chiavi_schema.index("valore_fonte") < chiavi_schema.index("esito")
    assert None in chiamate[0]["schema"]["properties"]["id_evidenza"]["enum"]

    # Esiti delle 3 affermazioni: 1 contraddetta reale, 1 degradata a da_verificare, 1 errore
    esiti = [a["esito"] for a in res["affermazioni"]]
    assert esiti == ["contraddetta", "da_verificare", "errore"]
    assert res["stato"] == "parziale"
    assert res["copertura"]["contraddette"] == 1
    assert res["copertura"]["da_verificare"] == 1
    assert res["copertura"]["affermazioni_fallite"] == 1
    assert len(res["errori"]) == 1


def test_max_chiamate_llm_superato_marca_non_verificate_budget_senza_omissioni():
    from verice.vestiti.grc import verifica_affermazioni as VA

    blocchi_a = [{
        "id_breve": "BZ1",
        "file": "doc_a.md",
        "sezione": "Requisiti",
        "tipo_blocco": "testo",
        "testo": (
            "Il servizio deve registrare gli accessi amministrativi sul registro centrale. "
            "Il servizio deve bloccare gli account inattivi dopo un periodo di inattività. "
            "Il servizio deve cifrare i dati sensibili archiviati sui volumi locali."
        ),
    }]
    blocchi_b = [{
        "id_breve": "B1",
        "file": "doc_b.md",
        "sezione": "Requisiti",
        "tipo_blocco": "testo",
        "testo": (
            "Il servizio registra tutti gli accessi amministrativi sul registro centrale SIEM. "
            "Gli account inattivi vengono disattivati automaticamente dal gestore identità. "
            "I volumi locali applicano cifratura completa dei dati sensibili."
        ),
    }]

    chiamate = []

    def llm_ok(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate.append(1)
        ev = next(x for x in schema_json["properties"]["id_evidenza"]["enum"] if isinstance(x, str))
        return {
            "testo": json.dumps({
                "motivazione": "Coerente con l'evidenza.",
                "id_evidenza": ev,
                "valore_fonte": "accessi amministrativi",
                "valore_affermato": "accessi amministrativi",
                "esito": "supportata",
            }),
        }

    res = VA.esegui_verifica_affermazioni(blocchi_a, blocchi_b, chiama_modello=llm_ok, max_chiamate_llm=1)
    assert len(chiamate) == 1
    assert len(res["affermazioni"]) == 3
    assert res["copertura"]["verificate_modello"] == 1
    assert res["copertura"]["non_verificate_budget"] == 2
    assert res["stato"] == "parziale"
    assert [a["esito"] for a in res["affermazioni"]].count("non_verificata_budget") == 2


def test_documento_a_vs_documento_b_senza_bozza_e_modalita_solo_python():
    from verice.vestiti.grc import verifica_affermazioni as VA

    doc_a = [{
        "id_breve": "T1",
        "file": "contratto_fornitore.docx",
        "sezione": "Tabella SLA",
        "tipo_blocco": "tabella",
        "testo": (
            "[Tabella T1]\n"
            "| ID | Metrica | Valore |\n"
            "| --- | --- | --- |\n"
            "| SLA-01 | Disponibilità | 99,5% |\n"
        ),
    }, {
        "id_breve": "B1",
        "file": "contratto_fornitore.docx",
        "sezione": "Clausole",
        "tipo_blocco": "testo",
        "testo": "Il fornitore deve notificare ogni incidente critico al responsabile sicurezza.",
    }]
    doc_b = [{
        "id_breve": "T2",
        "file": "capitolato_tecnico.xlsx",
        "sezione": "Foglio SLA",
        "tipo_blocco": "tabella",
        "testo": (
            "[Tabella T2]\n"
            "| ID | Metrica | Valore |\n"
            "| --- | --- | --- |\n"
            "| SLA-01 | Disponibilità | 99,9% |\n"
        ),
    }, {
        "id_breve": "B2",
        "file": "capitolato_tecnico.xlsx",
        "sezione": "Clausole",
        "tipo_blocco": "testo",
        "testo": "Ogni incidente critico va notificato al responsabile sicurezza del committente.",
    }]

    res = VA.esegui_verifica_affermazioni(doc_a, doc_b, chiama_modello=None)
    assert res["copertura"]["verificate_python"] == 1
    assert res["copertura"]["contraddette"] == 1
    assert res["copertura"]["non_verificate_senza_modello"] == 1
    assert res["affermazioni"][0]["esito"] == "contraddetta"
    assert res["affermazioni"][0]["valore_affermato"] == "99,5%"
    assert res["affermazioni"][0]["valore_fonte"] == "99,9%"
    assert res["affermazioni"][1]["esito"] == "non_verificata_senza_modello"


# ---------- 4. Integrazione in RevisoreBozza (regia_fasi.py) ----------

def test_revisore_bozza_usa_verifica_affermazioni_copertura_md_json_e_id_globali():
    doc_ctrl = (
        "[Tabella T1]\n"
        "| Codice | Soglia |\n"
        "| --- | --- |\n"
        "| CTL-19 | 60 giorni |\n"
    )
    doc_bk = "## Politica Backup\nIl backup completo deve essere eseguito ogni 24 ore con cifratura attiva."
    bozza = (
        "# Bozza Audit\n\n"
        "## 1. Controlli Tecnici\n"
        "Questo paragrafo introduce la sezione dei controlli.\n"
        "| Codice | Soglia |\n"
        "| --- | --- |\n"
        "| CTL-19 | 365 giorni |\n\n"
        "## 2. Continuità e Backup\n"
        "Il backup completo viene eseguito ogni 24 ore con cifratura attiva.\n"
    )

    def chiama_rev(sistema, utente, schema=None):
        if "id_evidenza" in schema["properties"]:
            ev = next((x for x in schema["properties"]["id_evidenza"]["enum"] if isinstance(x, str)), None)
            return {
                "testo": json.dumps({
                    "motivazione": "Frequenza backup coerente (24 ore).",
                    "id_evidenza": ev,
                    "valore_fonte": "24 ore",
                    "valore_affermato": "24 ore",
                    "esito": "supportata",
                }),
                "token_in": 60, "token_out": 20, "tempo": 0.01,
            }
        id_validi = schema["properties"]["rilievi"]["items"]["properties"]["fonti_id"]["items"]["enum"]
        return {
            "testo": json.dumps({
                "rilievi": [{
                    "problema": f"Verifica della sezione rispetto a [{id_validi[0]}].",
                    "correzione": f"Allineare il documento a [{id_validi[0]}].",
                    "fonti_id": [id_validi[0]],
                    "tipo": "errore",
                }],
                "giudizio": f"Controllata rispetto a [{id_validi[0]}].",
            }),
            "token_in": 80, "token_out": 30, "tempo": 0.01,
        }

    rev = RFA.RevisoreBozza(
        chiama_rev,
        {"controlli.xlsx": doc_ctrl, "backup.md": doc_bk},
        "bozza.md",
        bozza,
        METODOLOGIA_TEST,
        "Sistema",
        "Ambito",
        documenti_testo={"controlli.xlsx": doc_ctrl, "backup.md": doc_bk},
    )
    md_out, info = rev.esegui()
    dati_rev = info["revisione"]

    # Tutte le affermazioni nel JSON, copertura esplicita nel MD e nel JSON
    assert "affermazioni" in dati_rev and len(dati_rev["affermazioni"]) >= 2
    assert "verifica_affermazioni" in dati_rev
    assert dati_rev["verifica_affermazioni"]["verificate_python"] >= 1
    assert dati_rev["verifica_affermazioni"]["contraddette"] >= 1
    assert "## Conflitti e verifiche per affermazione" in md_out
    assert "Copertura" in md_out
    assert "CTL-19" in md_out and "365 giorni" in md_out and "60 giorni" in md_out
    # ID globali univoci preservati
    assert "T1" in dati_rev["fonti_globali"]
    assert "B1" in dati_rev["fonti_globali"]
    assert dati_rev["fonti_globali"]["T1"]["file"] == "controlli.xlsx"
    assert dati_rev["fonti_globali"]["B1"]["file"] == "backup.md"


# ---------- 5. Harness prova cieca a 3 bracci (test offline) ----------

def test_prova_cieca_affermazioni_criterio_severo_tutti_e_tre_e_tre_bracci(tmp_path):
    import prova_cieca_affermazioni as PCA

    # 1. Criterio severo 3-su-3: chiave/riga + valore (con confini stretti!) + verdetto
    caso = {
        "id": "ERR-01",
        "doc_a": "bozza.csv",
        "doc_b": "policy.csv",
        "chiave_o_riga_attesa": "CTL-19",
        "valore_atteso": "4 ore",
        "verdetto_atteso": "contraddetta",
    }
    # Rilievo completo esatto -> 1
    ok = PCA.valuta_caso_severo(caso, [{
        "chiave_riga": "CTL-19",
        "testo": "CTL-19 · RTO: 4 ore",
        "riga_fonte": "| CTL-19 | 24 ore |",
        "valore_affermato": "4 ore",
        "valore_fonte": "24 ore",
        "esito": "contraddetta",
        "motivazione": "RTO 4 ore contro 24 ore.",
    }])
    assert ok["punteggio"] == 1 and ok["match_chiave"] and ok["match_valore"] and ok["match_verdetto"]

    # Valore sbagliato ("24 ore" NON deve matchare valore_atteso "4 ore"!) -> 0
    err_val = PCA.valuta_caso_severo(caso, [{
        "chiave_riga": "CTL-19",
        "testo": "CTL-19 · RTO: 24 ore",
        "riga_fonte": "| CTL-19 | 24 ore |",
        "valore_affermato": "24 ore",
        "valore_fonte": "24 ore",
        "esito": "contraddetta",
        "motivazione": "Soglia 24 ore.",
    }])
    assert err_val["punteggio"] == 0 and err_val["match_valore"] is False

    # Chiave sbagliata -> 0
    err_key = PCA.valuta_caso_severo(caso, [{
        "chiave_riga": "CTL-99",
        "testo": "CTL-99 · RTO: 4 ore",
        "riga_fonte": "| CTL-99 | 24 ore |",
        "valore_affermato": "4 ore",
        "valore_fonte": "24 ore",
        "esito": "contraddetta",
        "motivazione": "RTO 4 ore.",
    }])
    assert err_key["punteggio"] == 0 and err_key["match_chiave"] is False

    # Verdetto sbagliato -> 0
    err_verd = PCA.valuta_caso_severo(caso, [{
        "chiave_riga": "CTL-19",
        "testo": "CTL-19 · RTO: 4 ore",
        "riga_fonte": "| CTL-19 | 4 ore |",
        "valore_affermato": "4 ore",
        "valore_fonte": "4 ore",
        "esito": "supportata",
        "motivazione": "RTO 4 ore confermato.",
    }])
    assert err_verd["punteggio"] == 0 and err_verd["match_verdetto"] is False

    # 2. Esecuzione offline dei 3 bracci (nudo, verice_solo_regole, verice_completo)
    cartella_doc = tmp_path / "docs_reali"
    cartella_doc.mkdir()
    (cartella_doc / "bozza.csv").write_text(
        "Codice,Soglia\nCTL-19,365 giorni\nCTL-20,60 giorni\n", encoding="utf-8"
    )
    (cartella_doc / "policy.csv").write_text(
        "Codice,Soglia\nCTL-19,60 giorni\nCTL-20,60 giorni\n", encoding="utf-8"
    )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps([
        {
            "id": "C1",
            "doc_a": "bozza.csv",
            "doc_b": "policy.csv",
            "chiave_o_riga_attesa": "CTL-19",
            "valore_atteso": "60 giorni",
            "verdetto_atteso": "contraddetta",
        },
        {
            "id": "C2",
            "doc_a": "bozza.csv",
            "doc_b": "policy.csv",
            "chiave_o_riga_attesa": "CTL-20",
            "valore_atteso": "60 giorni",
            "verdetto_atteso": "supportata",
        },
    ]), encoding="utf-8")

    def finta_chiama(sistema, utente, *, schema_json=None, logprobs=False):
        return {
            "testo": json.dumps({
                "rilievi": [{
                    "chiave_o_riga": "CTL-19",
                    "valore_fonte": "60 giorni",
                    "valore_affermato": "365 giorni",
                    "esito": "contraddetta",
                    "motivazione": "365 vs 60 giorni.",
                }],
            }),
            "prompt_tokens": 120,
            "eval_tokens": 40,
        }

    uscita_dir = tmp_path / "out"
    rapporto = PCA.esegui_prova_cieca(
        cartella_doc,
        manifest_path,
        modello="modello-finto",
        uscita=uscita_dir,
        chiama_fn=finta_chiama,
    )
    assert set(rapporto["bracci"].keys()) == {"nudo", "verice_solo_regole", "verice_completo"}
    assert rapporto["bracci"]["verice_solo_regole"]["punteggio_totale"] == 2
    assert rapporto["bracci"]["verice_solo_regole"]["chiamate_llm"] == 0
    assert rapporto["bracci"]["verice_completo"]["punteggio_totale"] == 2
    assert rapporto["verdetto_onesto"]
    assert (uscita_dir / "prova_cieca_affermazioni.json").is_file()
    assert (uscita_dir / "prova_cieca_affermazioni.md").is_file()


# ---------- 6. Giudizio senza riferimento: una sola richiesta, e solo come indizio ----------

_MOTIVO_INDIZIO = "possibile conflitto segnalato dal modello: controlla il passaggio indicato"

_EV_RIF = [
    {"ev_id": "E1", "id_blocco": "B1", "file": "regolamento.md", "testo": "La sala resta aperta fino alle ore venti."},
    {"ev_id": "E2", "id_blocco": "B2", "file": "regolamento.md", "testo": "Il socio restituisce il libro dopo la lettura."},
]
_AFF_RIF = {"id": "AF1", "file": "bozza.md", "testo": "Il socio restituisce il libro prima della lettura.", "sigle": []}


def _giudizio(**cambi):
    return {"motivazione": "L'ordine è diverso.", "id_evidenza": None, "valore_fonte": "",
            "valore_affermato": "prima della lettura", "esito": "contraddetta"} | cambi


def _verifica_con(*risposte):
    from verice.vestiti.grc import verifica_affermazioni as VA

    chiamate = []

    def llm(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate.append({"sistema": sistema, "utente": utente, "schema": schema_json})
        r = risposte[len(chiamate) - 1]
        if isinstance(r, Exception):
            raise r
        return {"testo": r if isinstance(r, str) else json.dumps(r, ensure_ascii=False), "durata_ms": 1}

    return VA.verifica_affermazione(_AFF_RIF, _EV_RIF, llm), chiamate


@pytest.mark.parametrize("cambi", [{}, {"id_evidenza": "E9", "valore_fonte": "dopo la lettura"}, {"id_evidenza": "E2"}])
def test_contraddetta_senza_riferimento_lo_chiede_una_volta_e_resta_da_verificare(cambi):
    r, chiamate = _verifica_con(_giudizio(**cambi), {"id_evidenza": "E2", "valore_fonte": "dopo la lettura"})
    assert len(chiamate) == 2
    assert (r["esito"], r["confidenza"], r["motivo_degrado"]) == ("da_verificare", "da_verificare", _MOTIVO_INDIZIO)
    assert (r["id_fonte"], r["file_fonte"], r["riga_fonte"], r["valore_fonte"]) == (
        "B2", "regolamento.md", _EV_RIF[1]["testo"], "dopo la lettura")
    assert len(r["tracce"]) == 2
    schema = chiamate[1]["schema"]
    assert schema["properties"]["id_evidenza"]["enum"] == ["E1", "E2"]      # niente null
    assert "esito" not in schema["properties"]                              # il giudizio non si può cambiare
    assert "contraddetta: L'ordine è diverso." in chiamate[1]["utente"]
    assert "poi scegli 'esito'" not in chiamate[1]["utente"]


_SECONDE_NON_RISCONTRATE = [
    {"id_evidenza": "E2", "valore_fonte": "entro trenta giorni"},           # passo inventato
    {"id_evidenza": "E1", "valore_fonte": "dopo la lettura"},               # passo vero, evidenza sbagliata
    {"id_evidenza": "E2", "valore_fonte": ""},
    {"id_evidenza": "E9", "valore_fonte": "dopo la lettura"},
    "non è json",
    RuntimeError("guasto simulato"),
]


@pytest.mark.parametrize("seconda", _SECONDE_NON_RISCONTRATE)
@pytest.mark.parametrize("prima", [{}, {"id_evidenza": "E9", "valore_fonte": "dopo la lettura"}])
def test_riferimento_non_riscontrato_senza_id_iniziale_non_mostra_passaggi(prima, seconda):
    r, chiamate = _verifica_con(_giudizio(**prima), seconda)
    assert len(chiamate) == 2
    assert r["esito"] == "da_verificare" and r["motivo_degrado"] not in ("", _MOTIVO_INDIZIO)
    assert (r["id_fonte"], r["file_fonte"], r["riga_fonte"], r["valore_fonte"]) == ("", "", "", "")
    assert r["motivazione"] == "L'ordine è diverso."


@pytest.mark.parametrize("seconda", _SECONDE_NON_RISCONTRATE + [{"id_evidenza": "E1", "valore_fonte": "entro trenta giorni"}])
def test_riferimento_non_riscontrato_conserva_l_evidenza_valida_della_prima_chiamata(seconda):
    r, chiamate = _verifica_con(_giudizio(id_evidenza="E2"), seconda)
    assert len(chiamate) == 2
    assert r["esito"] == "da_verificare" and r["motivo_degrado"] not in ("", _MOTIVO_INDIZIO)
    assert (r["id_fonte"], r["file_fonte"], r["riga_fonte"], r["valore_fonte"]) == (
        "B2", "regolamento.md", _EV_RIF[1]["testo"], "")


@pytest.mark.parametrize("prima", [
    _giudizio(id_evidenza="E2", valore_fonte="dopo la lettura"),            # già completo
    _giudizio(id_evidenza="E2", valore_fonte="entro trenta giorni"),        # inventato: nessuna seconda occasione
    _giudizio(esito="non_trovata"),
    _giudizio(esito="supportata"),                                          # un'approvazione senza fonte non si recupera
    "non è json",
])
def test_nessuna_seconda_chiamata_quando_non_serve(prima):
    r, chiamate = _verifica_con(prima)
    assert len(chiamate) == 1
    if isinstance(prima, dict) and prima["esito"] == "supportata":
        assert r["esito"] == "da_verificare" and r["motivo_degrado"]


def test_contraddetta_con_riferimento_proprio_resta_contraddetta():
    r, chiamate = _verifica_con(_giudizio(id_evidenza="E2", valore_fonte="dopo la lettura"))
    assert len(chiamate) == 1
    assert (r["esito"], r["confidenza"], r["id_fonte"], r["valore_fonte"], r["motivo_degrado"]) == (
        "contraddetta", "verificata", "B2", "dopo la lettura", "")


@pytest.mark.parametrize("riferimento_proprio", [False, True])
def test_esecuzione_il_conflitto_ricollegato_e_da_verificare_e_non_conta_fra_le_contraddette(riferimento_proprio):
    """Stessa bozza e stessa fonte: cambia solo chi ha dato il riferimento, la prima chiamata o la seconda."""
    from verice.vestiti.grc import verifica_affermazioni as VA

    def blocco(id_, file, testo):
        return [{"id_breve": id_, "file": file, "pagina": "", "sezione": "Prestito", "tipo_blocco": "testo", "testo": testo}]

    frase_fonte = "Il socio deve restituire il libro dopo la lettura."
    rif = {"id_evidenza": "E1", "valore_fonte": "dopo la lettura"}
    chiamate = []

    def llm(sistema, utente, *, schema_json=None, logprobs=False):
        chiamate.append(schema_json)
        dato = rif if "esito" not in schema_json["properties"] else _giudizio(**(rif if riferimento_proprio else {}))
        return {"testo": json.dumps(dato, ensure_ascii=False), "durata_ms": 1}

    res = VA.esegui_verifica_affermazioni(
        blocco("A1", "bozza.md", "Il socio deve restituire il libro prima della lettura."),
        blocco("B1", "regolamento.md", frase_fonte), chiama_modello=llm)
    assert len(chiamate) == (1 if riferimento_proprio else 2)
    assert len(res["affermazioni"]) == 1 and len(res["conflitti"]) == 1
    cf, cop = res["conflitti"][0], res["copertura"]
    assert (cf["id_b"], cf["file_b"], cf["valore_fonte"]) == ("B1", "regolamento.md", "dopo la lettura")
    assert frase_fonte in cf["riga_fonte"]
    if riferimento_proprio:
        assert (cf["stato"], cf["esito"], cf["motivo_degrado"]) == ("confermata", "contraddetta", "")
        assert (cop["contraddette"], cop["da_verificare"]) == (1, 0)
    else:
        assert (cf["stato"], cf["esito"], cf["motivo_degrado"]) == ("da_verificare", "da_verificare", _MOTIVO_INDIZIO)
        assert cf["span_b_verificato"] is False
        assert (cop["contraddette"], cop["da_verificare"]) == (0, 1)


# ---------- 7. Guardia AST Python 3.11+ ----------

def test_compatibilita_ast_python_311_passo_b():
    for p in (
        RADICE / "src/verice/vestiti/grc/verifica_affermazioni.py",
        RADICE / "src/verice/vestiti/grc/regia_fasi.py",
        RADICE / "scripts/prova_cieca_affermazioni.py",
        Path(__file__).resolve(),
    ):
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))
