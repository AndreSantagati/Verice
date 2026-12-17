"""Verice, vestito grc: metodologie senza matrice numerica (protezione dei dati, intelligenza artificiale,
sicurezza delle reti...). Schema (`tipo_valutazione: conformita`), bozza dal modello che non inventa una matrice,
«Crea documento» e «Revisiona bozza» a fasi con verifiche a stati chiusi.

Offline: il modello è simulato. Tutti gli esempi sono di fantasia e generici: nessun documento né azienda reali."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verice_grc_metodologie as T  # noqa: E402
from verice.vestiti.grc import definizioni as D  # noqa: E402
from verice.vestiti.grc import generatore as G  # noqa: E402
from verice.vestiti.grc import regia_fasi as RFA  # noqa: E402

STATI = ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"]
CLASSI = ["Rischio minimo", "Rischio limitato", "Alto rischio", "Pratica vietata"]

# Stile valutazione d'impatto sulla protezione dei dati: requisiti, verifica a quattro stati, misure.
DATI = {
    "id": "verifica_dati_fittizia", "nome": "Verifica protezione dati (fittizia)", "tipo_valutazione": "conformita",
    "descrizione": "Verifica dei principi di protezione dei dati per un sistema di fantasia.",
    "istruzioni_dominio": "Ogni verifica nomina il principio che controlla.",
    "fasi": [
        {"id": "contesto", "titolo": "Contesto del trattamento", "tipo": "testo",
         "consegna": "Descrivi i dati trattati, le finalità e le parti coinvolte."},
        {"id": "principi", "titolo": "Principi applicabili", "tipo": "elenco", "prefisso": "P",
         "consegna": "Elenca i principi di protezione dei dati che si applicano al trattamento."},
        {"id": "verifica", "titolo": "Verifica dei principi", "tipo": "verifica", "prefisso": "V",
         "stati": STATI, "consegna": "Per ogni principio indica lo stato, motivato con i documenti."},
        {"id": "misure", "titolo": "Misure da adottare", "tipo": "testo",
         "consegna": "Proponi le misure per i principi non rispettati o rispettati in parte."}]}

# Stile classificazione normativa dei sistemi di intelligenza artificiale: le classi della norma come stati.
CLASSIFICAZIONE = {
    "id": "classi_ia_fittizie", "nome": "Classificazione sistemi IA (fittizia)", "tipo_valutazione": "conformita",
    "descrizione": "Classificazione di un sistema di fantasia nelle classi di una norma immaginaria.",
    "fasi": [
        {"id": "usi", "titolo": "Usi previsti", "tipo": "elenco", "prefisso": "U",
         "consegna": "Elenca gli usi previsti del sistema."},
        {"id": "classi", "titolo": "Classificazione", "tipo": "verifica", "prefisso": "C",
         "stati": [{"valore": c, "definizione": ""} for c in CLASSI],
         "consegna": "Assegna a ogni uso la sua classe."}]}


# ── schema ───────────────────────────────────────────────────────────────────

def test_metodologie_senza_matrice_valide_e_normalizzate():
    d = D.valida(copy.deepcopy(DATI))
    assert d["tipo_valutazione"] == "conformita" and not D.con_matrice(d)
    assert (d["fattori"], d["assi"], d["livelli_rischio"], d["matrice"], d["campi_extra"], d["sezioni_rapporto"]) == \
        ([], [], [], {}, [], [])
    assert [s["valore"] for s in d["fasi"][2]["stati"]] == STATI and d["fasi"][2]["prefisso"] == "V"
    assert D.titoli_attesi(d) == [f["titolo"] for f in DATI["fasi"]]
    assert D.valida(d) == d                                       # idempotente: si salva e si rilegge uguale
    c = D.valida(copy.deepcopy(CLASSIFICAZIONE))
    assert [s["valore"] for s in c["fasi"][1]["stati"]] == CLASSI
    # Scale e matrice vuote (non assenti) sono ammesse: un file esportato si reimporta così com'è.
    assert D.valida(copy.deepcopy(DATI) | {"assi": [], "matrice": {}, "livelli_rischio": []}) == d


def test_integrate_ed_esempio_restano_con_matrice_e_identiche():
    for mid, d in D.integrate().items():
        assert "tipo_valutazione" not in d and D.con_matrice(d) and len(d["assi"]) == 2, mid
    assert "tipo_valutazione" not in D.valida(D.ESEMPIO)
    assert D.valida(copy.deepcopy(D.ESEMPIO) | {"tipo_valutazione": "matrice"}) == D.valida(D.ESEMPIO)
    # Una verifica a stati vale anche in una metodologia con matrice.
    con = copy.deepcopy(D.ESEMPIO)
    con["fasi"].insert(3, {"id": "controlli", "titolo": "Controlli", "tipo": "verifica", "prefisso": "K",
                           "stati": ["Presente", "Assente"], "consegna": "Verifica i controlli."})
    assert D.valida(con)["fasi"][3]["stati"][1] == {"valore": "Assente", "definizione": ""}


@pytest.mark.parametrize("modifica,messaggio", [
    (lambda d: d.update(assi=copy.deepcopy(D.MODELLO_VUOTO["assi"])), "non ha assi"),
    (lambda d: d.update(matrice=D.MODELLO_VUOTO["matrice"]), "non ha matrice"),
    (lambda d: d["fasi"][2].update(tipo="valutazione"), "senza matrice non ha fasi «valutazione»"),
    (lambda d: d.pop("fasi"), "vuole le fasi"),
    (lambda d: d["fasi"][2].pop("stati"), "stati"),
    (lambda d: d["fasi"][2].update(stati=["Conforme", "conforme"]), "ripetuto"),
    (lambda d: d["fasi"][2].update(stati=["Unico"]), "da 2 a 12"),
    (lambda d: d["fasi"][2].update(stati=["Conforme | quasi", "No"]), "carattere |"),
    (lambda d: d["fasi"][1].update(stati=STATI), "solo una fase «verifica»"),
    (lambda d: d["fasi"][2].pop("prefisso"), "prefisso"),
    (lambda d: d.update(tipo_valutazione="punteggi"), "tipo_valutazione"),
    (lambda d: d.update(sezioni_rapporto=[{"titolo": "Ambito", "consegna": "x"}]), "tutte e sei o nessuna"),
])
def test_senza_matrice_non_valide_rifiutate_con_motivo(modifica, messaggio):
    d = copy.deepcopy(DATI)
    modifica(d)
    with pytest.raises(D.ErroreDefinizione, match=messaggio):
        D.valida(d)


def test_con_matrice_resta_obbligatoria_senza_il_tipo():
    d = copy.deepcopy(DATI)
    d.pop("tipo_valutazione")
    with pytest.raises(D.ErroreDefinizione, match="mancano assi, livelli_rischio, matrice, sezioni_rapporto"):
        D.valida(d)


def test_base_senza_matrice_nell_elenco_e_salvataggio(tmp_path):
    c = T._app(tmp_path)
    elenco = c.get("/api/grc/metodologie").json()
    base = elenco["modello_senza_matrice"]
    assert base["tipo_valutazione"] == "conformita" and base == D.MODELLO_CONFORMITA
    assert next(m for m in elenco["modelli"] if m["id"] == "conformita")["definizione"] == base
    r = c.post("/api/grc/metodologie", json=DATI)
    assert r.status_code == 200, r.text
    salvata = next(v for v in c.get("/api/grc/metodologie").json()["voci"] if v["id"] == DATI["id"])
    assert salvata["definizione"]["tipo_valutazione"] == "conformita"
    assert c.post("/api/grc/metodologie", json=DATI | {"id": "altra", "assi": D.MODELLO_VUOTO["assi"]}).status_code == 400


# ── bozza dal modello: niente matrice inventata ──────────────────────────────

RISPOSTA_DATI = {
    "nome": "Valutazione protezione dati PD-1 (fittizia)", "tipo_valutazione": "conformita",
    "descrizione": "Verifica dei principi di una norma immaginaria sulla protezione dei dati.",
    "standard": "Norma fittizia PD-1",
    "fasi": [{"titolo": "Contesto", "consegna": "Descrivi il trattamento.", "tipo": "testo", "prefisso": ""},
             {"titolo": "Principi", "consegna": "Elenca i principi.", "tipo": "elenco", "prefisso": "P"},
             {"titolo": "Valutazione dei principi", "consegna": "Valuta ogni principio.", "tipo": "valutazione",
              "prefisso": "V"},
             {"titolo": "Classi di uso", "consegna": "Classifica.", "tipo": "verifica", "prefisso": "C",
              "stati": CLASSI + ["alto rischio"]}],
    # Una matrice 1-5 «inventata» nonostante il tipo: il programma la scarta e lo dice.
    "scala_righe": {"nome": "Probabilità", "valori": [{"valore": str(i), "descrizione": ""} for i in range(1, 6)]},
    "matrice": [["1"] * 5] * 5,
    "istruzioni_dominio": "Cita il principio in ogni verifica.", "esempio_guida": "Valuta il portale fittizio «Demo».",
    "note": "La norma non definisce punteggi."}


def test_normalizza_senza_matrice_scarta_la_matrice_e_converte_le_valutazioni():
    d, note = G.normalizza(copy.deepcopy(RISPOSTA_DATI))
    assert d == D.valida(d) and d["tipo_valutazione"] == "conformita" and d["matrice"] == {} and d["assi"] == []
    assert [(f["titolo"], f["tipo"]) for f in d["fasi"]] == [
        ("Contesto", "testo"), ("Principi", "elenco"), ("Valutazione dei principi", "verifica"),
        ("Classi di uso", "verifica")]
    assert [s["valore"] for s in d["fasi"][2]["stati"]] == STATI          # stati predefiniti, dichiarati
    assert [s["valore"] for s in d["fasi"][3]["stati"]] == CLASSI         # le classi della norma, doppione tolto
    testo = " ".join(note)
    assert "scartate le voci scala_righe, matrice" in testo and "diventa una verifica" in testo
    assert "usati quelli predefiniti" in testo and "Dal modello: La norma non definisce punteggi." in testo


def test_tipo_assente_senza_scale_diventa_senza_matrice_e_senza_fasi_torna_al_modello():
    r = {k: v for k, v in RISPOSTA_DATI.items() if k not in ("tipo_valutazione", "scala_righe", "matrice")}
    d, _ = G.normalizza(copy.deepcopy(r))
    assert not D.con_matrice(d)
    with pytest.raises(ValueError, match="'fasi' è vuoto"):
        G.normalizza(copy.deepcopy(RISPOSTA_DATI) | {"fasi": []})
    # Con «matrice» ma senza scale: l'errore che torna al modello indica la via senza matrice.
    with pytest.raises(ValueError, match="conformita"):
        G.normalizza(copy.deepcopy(r) | {"tipo_valutazione": "matrice"})


def test_prompt_e_schema_non_impongono_una_matrice():
    assert {"scala_righe", "scala_colonne", "livelli", "matrice"}.isdisjoint(G.SCHEMA["required"])
    assert G.SCHEMA["properties"]["tipo_valutazione"]["enum"] == ["matrice", "conformita"]
    assert "verifica" in G.SCHEMA["properties"]["fasi"]["items"]["properties"]["tipo"]["enum"]
    compito, sistema = (" ".join(x.split()) for x in (G.COMPITO, G.SISTEMA))
    assert "NON scrivere scala_righe, scala_colonne, livelli né matrice: non inventare una scala da 1 a 5" in compito
    assert "JSON senza matrice" in compito and "Non inventare mai scale o matrici" in sistema


def test_bozza_stile_classificazione_ia_dal_modello_simulato(tmp_path):
    registro = []
    risposta = {"nome": "Classificazione IA (fittizia)", "tipo_valutazione": "conformita", "standard": "",
                "descrizione": "Classi di una norma immaginaria.", "istruzioni_dominio": "", "esempio_guida": "",
                "note": "", "fasi": CLASSIFICAZIONE["fasi"]}
    c = T._app(tmp_path, T._modello_bozza(registro, [risposta]))
    r = c.post("/api/grc/metodologie/genera", json={"descrizione": "Classifica i sistemi nelle quattro classi della "
                                                                   "norma, senza punteggi."} | T.MODELLO_HTTP)
    assert r.status_code == 200, r.text
    s = T._aspetta_bozza(c, r.json()["id"])
    assert s["stato"] == "completato", s
    b = s["bozza"]
    assert b["tipo_valutazione"] == "conformita" and b["matrice"] == {} and b["fasi"][1]["tipo"] == "verifica"
    assert [x["valore"] for x in b["fasi"][1]["stati"]] == CLASSI
    assert registro[0]["schema"] == G.SCHEMA and "JSON senza matrice" in registro[0]["messaggi"][1]["content"]
    assert c.post("/api/grc/metodologie", json=b).status_code == 200            # si salva così com'è


# ── Crea documento e Revisiona bozza senza matrice ──────────────────────────

def test_crea_documento_senza_matrice_con_verifiche_a_stati(tmp_path):
    registro, sbagli = [], []

    def risposta(utente, schema):
        r = T._risposta_fasi(utente, schema)
        if "Fase 3 di 4" in utente and not sbagli:          # uno stato fuori elenco torna al modello
            sbagli.append(1)
            r["voci"][0]["stato"] = "Quasi conforme"
        return r
    c = T._app(tmp_path, T._modello_fasi(registro, risposta))
    assert c.post("/api/grc/metodologie", json=DATI).status_code == 200
    lid, _, s = T._esegui_con(c, DATI["id"], T.DOC)
    assert s["stato"] == "completato" and s["esito"] == "verificato" and s["correzioni"] == 1, s
    sistemi = {x["messaggi"][0]["content"] for x in registro}
    assert len(sistemi) == 1 and "STATI delle verifiche" in sistemi.pop()
    assert not any("STIME" in x["messaggi"][0]["content"] or "livelli di rischio" in x["messaggi"][0]["content"]
                   for x in registro)
    voce = registro[2]["schema"]["properties"]["voci"]["items"]["properties"]
    assert set(voce) == {"nome", "collegati", "motivazione", "fonti_id", "stato"}
    assert list(voce).index("motivazione") < list(voce).index("stato")
    assert set(STATI) <= set(voce["stato"]["enum"])
    assert "Stati ammessi, uno per voce: Conforme; Parzialmente conforme;" in registro[2]["messaggi"][1]["content"]
    assert "'stato' = 'Quasi conforme' non è ammesso; stati ammessi: Conforme" in registro[3]["messaggi"][1]["content"]
    stato = json.loads(registro[-1]["messaggi"][1]["content"].split("(JSON compatto): ")[1].split("\n")[0])
    assert stato["fasi"][2]["voci"][0] | {"nome": ""} == {"id": "V-01", "nome": "", "collegati": ["P-01"],
                                                            "stato": STATI[-2]}
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert f"| V-01 | Software alterato | P-01 | {STATI[-2]} |" in testo
    assert f"Stato per voce: {STATI[-2]} 1. Stati scelti fra quelli ammessi dalla fase" in testo
    assert "matrice" not in testo.lower() and "stati delle verifiche li ha assegnati e controllati" in testo
    assert c.get(f"/api/vestiti/grc/lavori/{lid}").json()["attese"] == 5


BOZZA_DATI = """# Bozza di verifica (fittizia)

## 1. Contesto del trattamento
Il sistema riceve il software dalla porta di manutenzione [fonte: mx-demo.md].

## 2. Principi applicabili
- P-01 Limitazione della conservazione.

## 3. Verifica dei principi
| ID | Principio | Stato |
|---|---|---|
| V-01 | Conservazione | Non conforme |
| V-02 | Integrità | Quasi conforme |
"""


def test_controlli_deterministici_senza_matrice():
    d = D.valida(copy.deepcopy(DATI))
    esame = RFA.controlli_bozza(d, BOZZA_DATI, ["mx-demo.md"])
    tipi = [(c["tipo"], c.get("riga") or c.get("sezione")) for c in esame["controlli"]]
    assert tipi == [("sezione_mancante", "Misure da adottare"), ("stato_non_ammesso", "V-02")]
    assert "«Quasi conforme» non è uno stato di «Verifica dei principi»" in esame["controlli"][1]["messaggio"]
    assert esame["controlli"] == RFA.controlli_bozza(d, BOZZA_DATI, ["mx-demo.md"])["controlli"]   # ripetibile
    # Senza intestazione «Stato»: la colonna si riconosce dai valori. Senza tabella: non controllabili.
    altra = BOZZA_DATI.replace("| ID | Principio | Stato |", "| ID | Principio | Giudizio |")
    assert [c["tipo"] for c in RFA.controlli_bozza(d, altra)["controlli"]][1:] == ["stato_non_ammesso"]
    senza = BOZZA_DATI.split("| ID |")[0]
    assert [c["tipo"] for c in RFA.controlli_bozza(d, senza)["controlli"]] == ["sezione_mancante", "stati_non_trovati"]


def test_revisiona_bozza_senza_matrice(tmp_path):
    registro = []
    c = T._app(tmp_path, T._modello_fasi(registro))
    assert c.post("/api/grc/metodologie", json=DATI).status_code == 200
    lid, _, s = T._esegui_con(c, DATI["id"], T.DOC | {"bozza-verifica.md": BOZZA_DATI}, {"modalita": "revisiona"})
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    utenti = [x["messaggi"][1]["content"] for x in registro]
    assert len(utenti) == 4 and "Stati ammessi, uno per voce: Conforme" in utenti[2]
    md = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "Stato fuori elenco" in md and "### 4. Misure da adottare — **mancante**" in md
    assert "matrice" not in md.lower() and "(sezioni, stati delle verifiche, riferimenti)" in md
    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    assert rev["metodologia"]["con_matrice"] is False
    assert {x["tipo"] for x in rev["controlli"]} == {"sezione_mancante", "stato_non_ammesso"}
