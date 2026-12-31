"""Un giudizio umano vale per la fonte su cui è stato dato, non per tutta l'affermazione."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading

from fastapi.testclient import TestClient
import pytest

from verice import epistemic as EP, motori
from verice import server

FRASE = "Control CT-01: logs must be retained for 90 days."
A = b"Control CT-01: logs must be retained for 30 days."
B = b"Control CT-01: logs must be retained for 60 days."
UGUALE = b"Control CT-01: logs must be retained for 90 days."


@pytest.fixture
def store():
    with EP.EpistemicStore(":memory:") as s:
        yield s


def _giudica(store, esito, azione):
    store.record_human_judgment(fingerprint=esito["fingerprint"], action=azione, claim_preview=FRASE,
                                span_id=esito["evidence_span_id"])


def _scarta_tutto(store):
    """Scarta i conflitti finché ne restano; ritorna le fonti scartate."""
    scartate = []
    for _ in range(9):
        r = EP.verify_claim(store, FRASE)
        if r["verdict"] != EP.VERDICT_CONFLICT:
            return scartate, r
        scartate.append(r["evidence_filename"])
        _giudica(store, r, "dismiss_false_positive")
    raise AssertionError("i conflitti scartati continuano a tornare")


@pytest.mark.parametrize("prima,dopo", [("a.md", "z.md"), ("z.md", "a.md")])
def test_un_documento_nuovo_che_contraddice_riapre_il_conflitto(store, prima, dopo):
    EP.compile_tier0(store, filename=prima, data=A)
    assert _scarta_tutto(store)[0] == [prima]
    EP.compile_tier0(store, filename=dopo, data=B)
    r = EP.verify_claim(store, FRASE)
    assert (r["verdict"], r["evidence_filename"]) == (EP.VERDICT_CONFLICT, dopo)
    assert "earlier decision" in r["reasoning"]
    # scartato anche questo, non torna più
    assert _scarta_tutto(store)[0] == [dopo]
    assert EP.verify_claim(store, FRASE)["stage"] == "human_ledger"


def test_lo_scarto_resta_valido_se_le_altre_fonti_non_contraddicono(store):
    EP.compile_tier0(store, filename="a.md", data=A)
    _scarta_tutto(store)
    EP.compile_tier0(store, filename="b.md", data=UGUALE)
    EP.compile_tier0(store, filename="c.md", data=b"Control CT-02: keys must be rotated every 30 days.")
    r = EP.verify_claim(store, FRASE)
    assert (r["verdict"], r["stage"]) == (EP.VERDICT_VERIFIED, "human_ledger")


def test_due_fonti_contrarie_si_scartano_una_per_una(store):
    EP.compile_tier0(store, filename="a.md", data=A)
    EP.compile_tier0(store, filename="b.md", data=B)
    EP.compile_tier0(store, filename="c.md", data=UGUALE)
    prima = EP.verify_claim(store, FRASE)       # fonti discordi: decide il modello o una persona
    assert prima["verdict"] == EP.VERDICT_UNKNOWN
    store.record_human_judgment(fingerprint=EP.compute_ledger_fingerprint(FRASE, _sha(store, "a.md")),
                                action="dismiss_false_positive")
    assert _scarta_tutto(store)[0] == ["b.md"]


def _sha(store, nome):
    return store.db.execute("SELECT s.sha256_masked FROM spans s JOIN documents d ON d.doc_id = s.doc_id "
                            "WHERE d.filename = ?", (nome,)).fetchone()[0]


def test_se_la_fonte_scartata_cambia_il_conflitto_torna(store):
    EP.compile_tier0(store, filename="a.md", data=A, doc_id="d1")
    _scarta_tutto(store)
    EP.compile_tier0(store, filename="a.md", data=B, doc_id="d1")
    assert EP.verify_claim(store, FRASE)["verdict"] == EP.VERDICT_CONFLICT


def test_un_conflitto_confermato_resta_finche_la_fonte_e_in_vigore(store):
    EP.compile_tier0(store, filename="p_v1.md", data=A)
    _giudica(store, EP.verify_claim(store, FRASE), "confirm_conflict")
    for i in range(3):
        EP.compile_tier0(store, filename=f"altro{i}.md", data=UGUALE + f" Copy {i}.".encode())
    r = EP.verify_claim(store, FRASE)
    assert (r["verdict"], r["stage"], r["evidence_filename"]) == (EP.VERDICT_CONFLICT, "human_ledger", "p_v1.md")
    EP.compile_tier0(store, filename="p_v2.md", data=UGUALE)
    assert EP.verify_claim(store, FRASE)["verdict"] == EP.VERDICT_VERIFIED


# ---------- Con il modello ----------

PROSA = "Backups of the billing system are stored in the Milan data centre."


def _modello(visti, contrarie):
    """Finto modello: contraddice se tra le prove c'è una delle parole contrarie, altrimenti non trova nulla."""
    def chiama(messaggi, schema):
        testo = messaggi[-1]["content"]
        if "ruling" in json.dumps(schema):
            return json.dumps({"ruling": "TRUE_CONTRADICTION", "reasoning": "x", "explanation": "x"})
        visti.append(testo)
        blocchi = testo.split("COMPILED EVIDENCE SPANS:")[1].split("\n\n")
        for b in blocchi:
            if any(c in b for c in contrarie):
                return json.dumps({"verdict": "contradicted", "evidence_id": b.strip()[1:b.strip().index("]")],
                                   "source_value": "x", "reasoning": "x"})
        return json.dumps({"verdict": "not_found", "evidence_id": None, "reasoning": "x"})
    return chiama


def test_col_modello_la_fonte_scartata_non_si_rilegge_ma_le_altre_si(store):
    visti = []
    llm = _modello(visti, ("Rome", "Turin"))
    EP.compile_tier0(store, filename="a.md", data=b"Backups of the billing system are stored in the Rome data centre.")
    r = EP.verify_claim(store, PROSA, llm_call=llm)
    assert r["verdict"] == EP.VERDICT_CONFLICT
    _giudica(store, r, "dismiss_false_positive")
    visti.clear()
    assert EP.verify_claim(store, PROSA, llm_call=llm)["stage"] == "human_ledger" and visti == []   # nient'altro da leggere
    EP.compile_tier0(store, filename="b.md", data=b"Backups of the billing system are stored in the Turin data centre.")
    r = EP.verify_claim(store, PROSA, llm_call=llm)
    assert (r["verdict"], r["evidence_filename"]) == (EP.VERDICT_CONFLICT, "b.md")
    assert len(visti) == 1 and "Rome" not in visti[0]


def test_senza_modello_un_documento_nuovo_sullo_stesso_tema_lascia_in_sospeso(store):
    llm = _modello([], ("Rome",))
    EP.compile_tier0(store, filename="a.md", data=b"Backups of the billing system are stored in the Rome data centre.")
    _giudica(store, EP.verify_claim(store, PROSA, llm_call=llm), "dismiss_false_positive")
    assert EP.verify_claim(store, PROSA)["verdict"] == EP.VERDICT_VERIFIED
    EP.compile_tier0(store, filename="altro.md", data=b"Visitors of the billing office must sign the register.")
    assert EP.verify_claim(store, PROSA)["verdict"] == EP.VERDICT_VERIFIED       # altro tema: la decisione resta
    EP.compile_tier0(store, filename="b.md", data=b"Backups of the billing system are stored in the Turin data centre.")
    r = EP.verify_claim(store, PROSA)
    assert (r["verdict"], r["stage"], r["evidence_filename"]) == (EP.VERDICT_UNKNOWN, "newer_source_unread", "b.md")
    _giudica(store, r, "dismiss_false_positive")
    assert EP.verify_claim(store, PROSA)["verdict"] == EP.VERDICT_VERIFIED


def test_una_fonte_vecchia_mai_letta_non_riapre_la_decisione_ma_si_dice(store):
    llm = _modello([], ("Rome",))
    EP.compile_tier0(store, filename="a.md", data=b"Backups of the billing system are stored in the Rome data centre.")
    EP.compile_tier0(store, filename="b.md", data=b"Backups of the billing system are stored in the Turin data centre.")
    _giudica(store, EP.verify_claim(store, PROSA, llm_call=llm), "dismiss_false_positive")
    r = EP.verify_claim(store, PROSA)
    assert r["stage"] == "human_ledger" and "not read" in r["reasoning"]


def test_un_documento_nuovo_con_due_valori_non_lascia_verificato(store):
    """Il caso della revisione: il codice non può decidere, ma «verificato» sarebbe falso."""
    frase = "Control LG-02 logs are retained for 30 days."
    EP.compile_tier0(store, filename="c.md", data=b"Control LG-02: logs must be retained for 90 days.")
    _giudica(store, EP.verify_claim(store, frase), "dismiss_false_positive")
    EP.compile_tier0(store, filename="reg.md", data=b"Control LG-02: logs retained for 30 days are a violation; "
                                                    b"the mandatory minimum is now 365 days.")
    r = EP.verify_claim(store, frase)
    assert (r["verdict"], r["evidence_filename"]) == (EP.VERDICT_UNKNOWN, "reg.md")


def test_un_archivio_v2_si_aggiorna_senza_perdere_niente(tmp_path):
    percorso = tmp_path / "e.sqlite"
    with EP.EpistemicStore(percorso) as s:
        EP.compile_tier0(s, filename="a.md", data=A)
        _scarta_tutto(s)
    db = sqlite3.connect(percorso)
    db.execute("ALTER TABLE documents DROP COLUMN read_at")
    db.execute("PRAGMA user_version = 2")
    db.commit()
    db.close()
    for _ in range(2):
        with EP.EpistemicStore(percorso) as s:
            assert s.summary()["documents"] == 1
            assert EP.verify_claim(s, FRASE)["stage"] == "human_ledger"


def test_tornare_alla_versione_di_prima_e_riaggiornare_non_blocca_il_progetto(tmp_path):
    percorso = tmp_path / "e.sqlite"
    with EP.EpistemicStore(percorso) as s:
        EP.compile_tier0(s, filename="a.md", data=A)
        s.db.execute("PRAGMA user_version = 2")      # la versione di prima rimette il suo numero
    with EP.EpistemicStore(percorso) as s:
        assert s.summary()["documents"] == 1


def test_piu_richieste_insieme_aggiornano_l_archivio_una_volta_sola(tmp_path):
    for giro in range(8):
        percorso = tmp_path / f"e{giro}.sqlite"
        with EP.EpistemicStore(percorso) as s:
            EP.compile_tier0(s, filename="a.md", data=A)
            s.db.execute("ALTER TABLE documents DROP COLUMN read_at")
            s.db.execute("PRAGMA user_version = 2")
        via = threading.Barrier(8)

        def apri(_, percorso=percorso, via=via):
            via.wait()
            with EP.EpistemicStore(percorso) as s:
                return s.summary()["documents"]

        with ThreadPoolExecutor(8) as ex:
            assert list(ex.map(apri, range(8))) == [1] * 8


# ---------- Dalla pagina ----------

def test_dopo_lo_scarto_la_pagina_riceve_il_conflitto_con_l_altra_fonte(tmp_path):
    app = server.crea_app(tmp_path / "dati", scopri_motori=list, docker=False)
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})
    pid = client.post("/api/progetti", json={"nome": "P"}).json()["id"]
    for nome, dati in (("a.md", A), ("b.md", B)):
        assert client.post(f"/api/progetti/{pid}/file", content=dati, headers={
            "Content-Type": "application/octet-stream", "X-File-Name": nome}).status_code == 200

    def audit():
        testo = client.post(f"/api/epistemic/{pid}/audit", json={"draft_text": FRASE, "deterministic_only": True}).text
        return [json.loads(x[5:]) for x in testo.split("\n\n") if x.startswith("data:")][-1]["results"][0]

    def scarta(voce):
        return client.post(f"/api/epistemic/{pid}/ledger", json={
            "fingerprint": voce["fingerprint"], "action": "dismiss_false_positive", "claim": voce["claim"],
            "claim_preview": voce["claim"], "span_id": voce["evidence_span_id"]}).json()["item"]

    primo = audit()
    secondo = scarta(primo)
    assert secondo["verdict"] == EP.VERDICT_CONFLICT and secondo["evidence_filename"] != primo["evidence_filename"]
    assert audit()["evidence_filename"] == secondo["evidence_filename"]
    assert scarta(secondo)["verdict"] == EP.VERDICT_VERIFIED


@pytest.mark.parametrize("bloccata", ["prima lettura", "seconda lettura"])
@pytest.mark.parametrize("interrotta", [True, False])
def test_una_risposta_non_finita_su_una_fonte_nuova_non_lascia_verificato(store, bloccata, interrotta):
    llm = _modello([], ("Rome", "Turin"))
    EP.compile_tier0(store, filename="a.md", data=b"Backups of the billing system are stored in the Rome data centre.")
    _giudica(store, EP.verify_claim(store, PROSA, llm_call=llm), "dismiss_false_positive")
    EP.compile_tier0(store, filename="b.md", data=b"Backups of the billing system are stored in the Turin data centre.")

    def si_blocca(messaggi, schema):
        if ("b_ruling" in schema["properties"]) == (bloccata == "seconda lettura"):
            if interrotta:
                raise motori.RispostaInterrotta("Ollama: prediction aborted, token repeat limit reached")
            return '{"reasoning": "the the the'
        return llm(messaggi, schema)
    r = EP.verify_claim(store, PROSA, llm_call=si_blocca)
    assert r["verdict"] == EP.VERDICT_UNKNOWN and "did not finish" in r["reasoning"] and "earlier decision" in r["reasoning"]
    assert EP.verify_claim(store, PROSA, llm_call=llm)["verdict"] == EP.VERDICT_CONFLICT
