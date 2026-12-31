"""Verice, vestito grc: metodologie di rischio dichiarative (grc/definizioni.py), regia per le
metodologie diverse dalla NIST (grc/regia_metodologia.py) e rotte /api/grc/metodologie.

Offline: il modello è simulato e risponde in base allo schema JSON imposto da ogni passo, così lo
stesso finto serve la regia NIST del banco e quella delle altre metodologie."""
import copy
import json
import re
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verice.motori import Motore  # noqa: E402
from verice.server import crea_app  # noqa: E402
from verice.vestiti.grc import definizioni as D  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402

RADICE = Path(__file__).resolve().parents[1]
MOTORE = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])
ISO = "iso_27005"


def _iso():
    return copy.deepcopy(D.integrate()[ISO])


def _personalizzata(mid="mia_iso", nome="La mia ISO"):
    d = _iso()
    d["id"], d["nome"] = mid, nome
    return d


# ── le quattro integrate ─────────────────────────────────────────────────────

def test_quattro_integrate_valide_in_ordine_con_nist_predefinita():
    m = D.integrate()
    assert list(m) == ["nist_800_30", "iso_27005", "owasp_risk", "do326a_356a_355a"] and D.PREDEFINITA == "nist_800_30"
    for mid, d in m.items():
        assert D.ID.fullmatch(mid) and len(mid) <= 48
        assert D.valida(json.loads((D.CARTELLA_INTEGRATE / f"{mid}.json").read_text(encoding="utf-8"))) == d
        assert len(d["sezioni_rapporto"]) == 6 and d["istruzioni_dominio"] and d["esempio_guida"]
    assert D.risolvi("nist-sp800-30r1") == "nist_800_30"


def test_nist_dichiarativa_uguale_alle_tabelle_della_regia_del_banco():
    """La definizione NIST non è una seconda verità: G-5, I-2, scale, colonne e sezioni coincidono con
    quelle della regia del banco A e della richiesta di rapporto.py."""
    from regia.rischio import G5, I2, RILEVANZA, SCALA
    d = D.integrate()["nist_800_30"]
    g5 = d["assi"][0]["derivato"]["matrice"]
    assert all(g5[r][c] == G5[r][SCALA.index(c)] for r in SCALA for c in SCALA)
    assert all(d["matrice"][r][c] == I2[r][SCALA.index(c)] for r in SCALA for c in SCALA)
    assert [v["valore"] for v in d["livelli_rischio"]] == SCALA
    assert next(c for c in d["campi_extra"] if c["id"] == "relevance")["valori"] == RILEVANZA
    banco, _ = RP.carica_metodologia(RP.METODOLOGIA_BANCO)
    colonne = banco["tabelle"]["rischio_avversario"]["colonne"]
    assert {D.colonne(d)[k] for k in ("evento", "minaccia", "vulnerabilita", "rischio")} <= set(colonne)
    assert {s["nome"] for s in D.scale_in_tabella(d)} | {c["etichetta"] for c in d["campi_extra"]} <= set(colonne)
    titoli = re.findall(r"^## \d\. (.+)$", RP.RICHIESTA, re.M)
    assert [s["titolo"] for s in d["sezioni_rapporto"]] == titoli


def test_esempi_solo_fittizi_e_carte_del_manifest_per_tutte_e_quattro():
    for d in D.integrate().values():
        assert re.search(r"fittizi[oa]", d["esempio_guida"]), d["id"]
    manifest = json.loads((RADICE / "src/verice/vestiti/grc/manifest.json").read_text(encoding="utf-8"))
    esempi = manifest["guida"]["esempi"]
    assert 3 <= len(esempi) <= 4
    assert {e["campi"]["metodologia"] for e in esempi} == set(D.INTEGRATE)
    assert all(re.search(r"fittizi[oa]", e["testo"]) for e in esempi)
    campo = next(c for c in manifest["modulo"]["campi"] if c["id"] == "metodologia")
    assert campo["gestione"]["api"] == "/api/grc/metodologie" and campo["gestione"]["tipo"] == "matrice_rischio"


# ── calcolo deterministico ───────────────────────────────────────────────────

@pytest.mark.parametrize("mid,stime,atteso", [
    ("nist_800_30", {"likelihood_initiation": "High", "likelihood_success": "Moderate", "impatto": "High"},
     ({"probabilita": "Moderate"}, "Moderate", {})),
    ("nist_800_30", {"likelihood_initiation": "Very High", "likelihood_success": "Very High", "impatto": "Very High"},
     ({"probabilita": "Very High"}, "Very High", {})),
    ("iso_27005", {"probabilita": "Probabile", "conseguenza": "Grave"}, ({}, "Alto", {})),
    ("iso_27005", {"probabilita": "Rara", "conseguenza": "Significativa"}, ({}, "Basso", {})),
    ("iso_27005", {"probabilita": "Quasi certa", "conseguenza": "Critica"}, ({}, "Molto alto", {})),
    ("owasp_risk", {"agente_minaccia": 7, "fattori_vulnerabilita": 5, "impatto_tecnico": 2, "impatto_business": 3},
     ({"probabilita": "Alto", "impatto": "Basso"}, "Medio", {})),
    ("owasp_risk", {"agente_minaccia": 3, "fattori_vulnerabilita": 2, "impatto_tecnico": 9, "impatto_business": 9},
     ({"probabilita": "Basso", "impatto": "Alto"}, "Medio", {})),
    ("owasp_risk", {"agente_minaccia": 9, "fattori_vulnerabilita": 9, "impatto_tecnico": "6", "impatto_business": 6},
     ({"probabilita": "Alto", "impatto": "Alto"}, "Critico", {})),
    ("do326a_356a_355a", {"fattibilita": "Remote", "severita": "Hazardous"}, ({}, "Unacceptable", {"sal": "SAL 2"})),
    ("do326a_356a_355a", {"fattibilita": "Extremely Improbable", "severita": "Catastrophic"},
     ({}, "Acceptable", {"sal": "SAL 3"})),
    ("do326a_356a_355a", {"fattibilita": "Frequent", "severita": "No Safety Effect"}, ({}, "Acceptable", {"sal": "SAL 0"})),
])
def test_calcolo_deterministico_delle_quattro(mid, stime, atteso):
    derivati, livello, extra = atteso
    c = D.calcola(D.integrate()[mid], stime)
    assert c["livello"] == livello and c["extra"] == extra
    assert {k: c["valori"][k] for k in derivati} == derivati


@pytest.mark.parametrize("mid", D.INTEGRATE)
def test_ogni_combinazione_dei_due_assi_dalla_matrice(mid):
    d = D.integrate()[mid]
    primo, secondo = d["assi"]
    for a in primo["valori"]:
        for b in secondo["valori"]:
            assert d["matrice"][a["valore"]][b["valore"]] in [v["valore"] for v in d["livelli_rischio"]]


@pytest.mark.parametrize("stime,messaggio", [
    ({"probabilita": "Altissima", "conseguenza": "Grave"}, "non è ammesso"),
    ({"probabilita": "Probabile"}, "non è ammesso"),
])
def test_valore_non_ammesso_torna_al_modello(stime, messaggio):
    with pytest.raises(ValueError, match=messaggio):
        D.calcola(_iso(), stime)


@pytest.mark.parametrize("v", [10, -1, True, "sette", 4.5])
def test_punteggio_fuori_scala(v):
    with pytest.raises(ValueError, match="intero da 0 a 9"):
        D.calcola(D.integrate()["owasp_risk"], {"agente_minaccia": v, "fattori_vulnerabilita": 1, "impatto_tecnico": 1,
                                                "impatto_business": 1})


# ── validazione ──────────────────────────────────────────────────────────────

def _cambia(f):
    d = _personalizzata()
    f(d)
    return d


@pytest.mark.parametrize("modifica,messaggio", [
    (lambda d: d.update(id="../segreto"), "«id»"),
    (lambda d: d.update(id="Maiuscole"), "«id»"),
    (lambda d: d.update(id="x" * 49), "«id»"),
    (lambda d: d.update(id="a/b"), "«id»"),
    (lambda d: d.update(id=""), "«id»"),
    (lambda d: d.update(formato=2), "formato"),
    (lambda d: d.update(segreta=1), "voci sconosciute: segreta"),
    (lambda d: d.pop("matrice"), "mancano matrice"),
    (lambda d: d["matrice"]["Rara"].pop("Critica"), "manca la casella «Rara» × «Critica»"),
    (lambda d: d["matrice"].pop("Rara"), "mancano: Rara"),
    (lambda d: d["matrice"]["Rara"].update(Critica="Altissimo"), "che non è fra"),
    (lambda d: d["matrice"]["Quasi certa"].update(Critica="Basso"), "salendo la scala il livello non può scendere"),
    # Solo lungo le righe: «Rara» × «Critica» sopra «Improbabile» × «Critica» (Alto); lungo la riga cresce.
    (lambda d: d["matrice"]["Rara"].update(Critica="Molto alto"), "più bassa di quella della riga prima"),
    (lambda d: d["assi"][0]["valori"].append({"valore": "rara"}), "ripetuto"),
    (lambda d: d["assi"][0]["valori"][0].update(valore="Ra|ra"), "carattere |"),
    (lambda d: d["assi"][0].update(valori=d["assi"][0]["valori"][:1]), "da 2 a 7"),
    (lambda d: d["assi"][0]["valori"].extend({"valore": f"V{i}"} for i in range(3)), "da 2 a 7"),
    (lambda d: d["assi"].pop(), "da 2 a 2"),
    (lambda d: d["sezioni_rapporto"].pop(), "da 6 a 6"),
    (lambda d: d["sezioni_rapporto"][0].update(titolo="## Ambito"), "non può contenere #"),
    (lambda d: d["sezioni_rapporto"][1].update(titolo="Riga\nspezzata"), "una riga sola"),
    (lambda d: d["sezioni_rapporto"][2].update(consegna=""), "vuoto"),
    (lambda d: d["campi_extra"][0].update(id="vulnerabilita"), "riservato"),
    (lambda d: d["campi_extra"][0].update(id="probabilita"), "già usato"),
    (lambda d: d["campi_extra"][0].update(tipo="numero"), "«tipo»"),
    (lambda d: d["campi_extra"][0].update(derivato={"da": "conseguenza", "mappa": {"Grave": "Ridurre"}}), "«mappa»"),
    (lambda d: d["assi"][0].update(derivato={"tipo": "matrice", "righe": "x", "colonne": "y", "matrice": {}}),
     "due fattori diversi"),
    (lambda d: d.update(istruzioni_dominio="x" * 4001), "supera 4000"),
    (lambda d: d.update(nome="\u0007 campanello"), "caratteri di controllo"),
    (lambda d: d.update(colonne={"rischio": "Ri|schio"}), "carattere |"),
])
def test_definizioni_non_valide_rifiutate_con_motivo(modifica, messaggio):
    with pytest.raises(D.ErroreDefinizione, match=re.escape(messaggio)):
        D.valida(_cambia(modifica))


@pytest.mark.parametrize("dati", [None, [], "testo", 3])
def test_definizione_che_non_e_un_oggetto(dati):
    with pytest.raises(D.ErroreDefinizione, match="oggetto"):
        D.valida(dati)


def test_media_con_soglie_in_ordine_e_dentro_la_scala():
    d = copy.deepcopy(D.integrate()["owasp_risk"])
    d["id"] = "owasp_mio"
    d["assi"][0]["derivato"]["soglie"][0]["sotto"] = 7          # 7 poi 6: non cresce
    with pytest.raises(D.ErroreDefinizione, match="cresce"):
        D.valida(d)
    d = copy.deepcopy(D.integrate()["owasp_risk"])
    d["assi"][0]["derivato"]["soglie"][0]["valore"] = "Medio"
    with pytest.raises(D.ErroreDefinizione, match="in ordine"):
        D.valida(d)


# ── testi per il modello ─────────────────────────────────────────────────────

@pytest.mark.parametrize("mid", D.INTEGRATE[1:])
def test_richiesta_ed_estratto_seguono_la_metodologia(mid):
    from regia.rischio import Regia
    d = D.integrate()[mid]
    r = D.richiesta(d, "Sistema fittizio", "ambito\n## 7. Sezione in più")
    finta = Regia.__new__(Regia)
    finta.richiesta = r
    assert finta.titoli() == [s["titolo"] for s in d["sezioni_rapporto"]]
    e = D.estratto(d)
    for s in D.scale_in_tabella(d):
        assert s["nome"] in e
        for v in s.get("valori", []):
            assert v["valore"] in e
    assert d["istruzioni_dominio"] in e and "Calcoli che fa il programma" in e
    for testo in (r, e):
        assert "NIST" not in testo and "Table I-5" not in testo and "G-5" not in testo


def test_estratto_avionico_nomina_sal_e_do_355a():
    e = D.estratto(D.integrate()["do326a_356a_355a"])
    assert "SAL: dal valore di Security Severity" in e and "Catastrophic -> SAL 3" in e and "Controllo DO-355A" in e


def test_richiesta_vuole_sistema_e_ambito():
    with pytest.raises(D.ErroreDefinizione):
        D.richiesta(_iso(), " ", "ambito")


# ── rotte /api/grc/metodologie ───────────────────────────────────────────────

def _app(tmp_path, stream=None, **opzioni):
    return TestClient(crea_app(tmp_path, scopri_motori=lambda: [MOTORE], docker=False,
                               opzioni_vestiti={"grc": {"stream": stream or (lambda *a, **k: iter(()))} | opzioni}),
                      base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def test_elenco_integrate_con_definizione_completa_e_modello_vuoto(tmp_path):
    c = _app(tmp_path)
    j = c.get("/api/grc/metodologie").json()
    assert [(v["id"], v["personalizzata"]) for v in j["voci"]] == [(m, False) for m in D.INTEGRATE]
    assert j["voci"][3]["definizione"] == D.integrate()["do326a_356a_355a"] and j["problemi"] == []
    assert j["predefinita"] == "nist_800_30" and j["limiti"] == {"byte": 50 * 1024, "personalizzate": 50}
    vuoto = j["modello_vuoto"] | {"id": "prova", "nome": "Prova"}
    assert D.valida(vuoto)["id"] == "prova"            # il modello vuoto si salva così com'è
    assert "metodologie" not in c.get("/api/stato").json()


def test_crud_completo_e_selettore_aggiornato(tmp_path):
    c = _app(tmp_path)
    r = c.post("/api/grc/metodologie", json=_personalizzata())
    assert r.status_code == 200, r.text
    assert r.json()["personalizzata"] is True and r.json()["definizione"]["nome"] == "La mia ISO"
    file = tmp_path / "metodologie_rischio" / "mia_iso.json"
    assert json.loads(file.read_text(encoding="utf-8"))["id"] == "mia_iso"
    assert not [p for p in file.parent.iterdir() if p.suffix == ".tmp"]           # scrittura atomica
    voci = c.get("/api/grc/metodologie").json()["voci"]
    assert voci[-1]["id"] == "mia_iso" and voci[-1]["personalizzata"]
    scelte = c.get("/api/vestiti/grc/opzioni").json()["scelte"]["metodologia"]
    assert (scelte[-1]["id"], scelte[-1]["gruppo"]) == ("mia_iso", "Personalizzate")
    # stesso id: si aggiorna con PUT, non si sovrascrive con POST
    assert c.post("/api/grc/metodologie", json=_personalizzata()).status_code == 409
    nuova = _personalizzata(nome="La mia ISO rivista")
    nuova.pop("id")                                    # nel PUT l'id viene dal percorso
    r = c.put("/api/grc/metodologie/mia_iso", json=nuova)
    assert r.status_code == 200 and r.json()["nome"] == "La mia ISO rivista"
    assert c.put("/api/grc/metodologie/mia_iso", json=_personalizzata("altro_id")).status_code == 400
    assert c.put("/api/grc/metodologie/non_ce", json=_personalizzata("non_ce")).status_code == 404
    assert c.delete("/api/grc/metodologie/mia_iso").json() == {"eliminata": "mia_iso"}
    assert c.delete("/api/grc/metodologie/mia_iso").status_code == 404
    assert not file.exists() and len(c.get("/api/grc/metodologie").json()["voci"]) == 4


@pytest.mark.parametrize("mid", ["nist_800_30", "iso_27005", "owasp_risk", "do326a_356a_355a", "nist-sp800-30r1"])
def test_integrate_e_alias_non_si_toccano(tmp_path, mid):
    c = _app(tmp_path)
    assert c.post("/api/grc/metodologie", json=_personalizzata(mid)).status_code == 403
    assert c.put(f"/api/grc/metodologie/{mid}", json=_personalizzata(mid)).status_code == 403
    assert c.delete(f"/api/grc/metodologie/{mid}").status_code == 403
    assert not (tmp_path / "metodologie_rischio").exists()


@pytest.mark.parametrize("mid", ["%2e%2e", "..%2f..%2fsegreto", "a.b", "MAIUSCOLE", "x" * 49, "%00"])
def test_percorsi_e_id_non_validi_rifiutati(tmp_path, mid):
    c = _app(tmp_path)
    for r in (c.put(f"/api/grc/metodologie/{mid}", json=_personalizzata()), c.delete(f"/api/grc/metodologie/{mid}")):
        assert r.status_code in (400, 404), (mid, r.status_code)
    assert c.post("/api/grc/metodologie", json=_personalizzata("../" + "segreto")).status_code == 400
    assert not (tmp_path / "segreto.json").exists() and not (tmp_path / "metodologie_rischio").exists()


def test_json_malformato_matrice_incompleta_e_header_mancante(tmp_path):
    c = _app(tmp_path)
    r = c.post("/api/grc/metodologie", content=b"{non json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert c.post("/api/grc/metodologie", json=["lista"]).status_code == 400
    d = _personalizzata()
    del d["matrice"]["Probabile"]["Grave"]
    r = c.post("/api/grc/metodologie", json=d)
    assert r.status_code == 400 and "manca la casella «Probabile» × «Grave»" in r.json()["detail"]
    senza = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert senza.get("/api/grc/metodologie").status_code == 403
    assert senza.post("/api/grc/metodologie", json=_personalizzata()).status_code == 403
    assert not (tmp_path / "metodologie_rischio").exists()


def test_tetti_su_dimensione_e_numero(tmp_path, monkeypatch):
    c = _app(tmp_path)
    assert c.post("/api/grc/metodologie", content=b"{" + b" " * (70 * 1024) + b"}",
                  headers={"Content-Type": "application/json"}).status_code == 413
    grande = _personalizzata("grande")
    for s in grande["assi"]:
        for v in s["valori"]:
            v["descrizione"] = "😀" * 300
    for v in grande["livelli_rischio"]:
        v["definizione"] = "😀" * 300
    for sezione in grande["sezioni_rapporto"]:
        sezione["consegna"] = "😀" * 600
    grande["istruzioni_dominio"] = "😀" * 3500
    grande["esempio_guida"] = "😀" * 1000
    corpo = json.dumps(grande, ensure_ascii=False).encode()
    # Passa il tetto di trasporto del server (64 KB) ma non quello del vestito sulla definizione (50 KB).
    assert len(corpo) < 64 * 1024 and len(D.serializza(grande).encode()) > 50 * 1024
    r = c.post("/api/grc/metodologie", content=corpo, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and "50 KB" in r.json()["detail"]
    monkeypatch.setattr(D, "MAX_PERSONALIZZATE", 2)
    for i in range(2):
        assert c.post("/api/grc/metodologie", json=_personalizzata(f"m{i}")).status_code == 200
    r = c.post("/api/grc/metodologie", json=_personalizzata("m2"))
    assert r.status_code == 409 and "al massimo 2" in r.json()["detail"]


def test_file_utente_corrotti_si_saltano_al_riavvio_senza_bloccare(tmp_path):
    cartella = tmp_path / "metodologie_rischio"
    cartella.mkdir()
    (cartella / "rotto.json").write_text("{non json", encoding="utf-8")
    (cartella / "binario.json").write_bytes(b"\xff\xfe\x00\x01")
    (cartella / "invalida.json").write_text(json.dumps({"id": "invalida"}), encoding="utf-8")
    (cartella / "nome_diverso.json").write_text(json.dumps(_personalizzata("altro")), encoding="utf-8")
    (cartella / "iso_27005.json").write_text(json.dumps(_personalizzata("iso_27005")), encoding="utf-8")
    (cartella / "enorme.json").write_text(json.dumps(_personalizzata("enorme")) + " " * (D.MAX_BYTE + 1),
                                          encoding="utf-8")
    (cartella / "buona.json").write_text(json.dumps(_personalizzata("buona", "Buona")), encoding="utf-8")
    c = _app(tmp_path)                                  # «riavvio»: un'app nuova sulla stessa cartella
    j = c.get("/api/grc/metodologie").json()
    assert [v["id"] for v in j["voci"]] == list(D.INTEGRATE) + ["buona"]
    problemi = {p["file"]: p["motivo"] for p in j["problemi"]}
    assert set(problemi) == {"rotto.json", "binario.json", "invalida.json", "nome_diverso.json", "iso_27005.json",
                             "enorme.json"}
    assert "non è leggibile" in problemi["rotto.json"] and "non coincide" in problemi["nome_diverso.json"]
    assert "integrata" in problemi["iso_27005.json"] and "50 KB" in problemi["enorme.json"]
    assert c.get("/api/vestiti/grc/opzioni").json()["scelte"]["metodologia"][-1]["id"] == "buona"
    assert c.get("/api/vestiti").status_code == 200
    _, r = _nuovo(c, metodologia="buona")
    assert r.status_code == 200, r.text
    _, r = _nuovo(c, metodologia="rotto")
    assert r.status_code == 400 and "non è valida" in r.json()["detail"]


def test_oltre_il_tetto_su_disco_non_si_legge_altro(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "MAX_PERSONALIZZATE", 2)
    cartella = tmp_path / "metodologie_rischio"
    cartella.mkdir()
    for i in range(3):
        (cartella / f"m{i}.json").write_text(json.dumps(_personalizzata(f"m{i}")), encoding="utf-8")
    voci, problemi = D.Archivio(tmp_path).personalizzate()
    assert [d["id"] for d in voci] == ["m0", "m1"] and problemi[0]["file"] == "m2.json"


# ── rapporto end-to-end con modello simulato ─────────────────────────────────

DOC = {"mx-demo.md": """# MX-Demo maintenance unit (fictional)

The MX-Demo unit accepts field loadable software through the ground maintenance port.

Each software part is checked with a CRC before installation.

The maintenance port is enabled only when the aircraft is on the ground with the engines off.

Maintenance logs are stored on the unit for ninety days.
"""}
FRASE_S2 = "The MX-Demo unit accepts field loadable software through the ground maintenance port."
FRASE_S5 = "Maintenance logs are stored on the unit for ninety days."
SEZIONE = ("Il documento descrive l'unità di manutenzione e le sue interfacce verso il velivolo (S2). La valutazione "
           "considera il caricamento del software e la porta di manutenzione, con le condizioni operative indicate "
           "nelle pagine esaminate (S4). Le stime seguono la metodologia scelta e sono motivate riga per riga, con "
           "riferimento alle frasi della documentazione e alle ipotesi dichiarate nel rapporto per ogni scenario "
           "considerato durante il lavoro (S3).")
TESTI = {"minaccia": "Individuo esterno: un tecnico di terra privo di autorizzazione",
         "threat_sources": "Individual (outsider): un tecnico di terra privo di autorizzazione",
         "vulnerabilita": "La porta accetta software caricabile dal suolo (S2).",
         "motivazione": "Valori scelti in base alle condizioni operative descritte (S4).",
         "assunzioni": ""}
TESTO_EXTRA = "Verifica periodica delle versioni installate e dei registri di manutenzione (S5)."


def _valore(chiave, schema):
    """La scelta fissa del modello simulato: il penultimo valore di ogni scala, 7 per i punteggi."""
    if "enum" in schema:
        return schema["enum"][-2]
    if schema.get("type") == "integer":
        return 7
    if schema.get("type") == "array":
        return []
    return TESTI.get(chiave, TESTO_EXTRA)


def _risposta(utente, schema):
    p = schema["properties"]
    if "elementi" in p:
        return {"elementi": ["caricamento del software di bordo", "porta di manutenzione a terra"], "esclusi": ["cabina"]}
    if "protezioni" in p:
        return {"protezioni": []}
    if "eventi" in p:
        elemento = re.search(r"Elemento dell'ambito: (.+)", utente).group(1)
        return {"eventi": [{"nome": f"Manomissione di {elemento}", "superficie": "interfaccia di manutenzione",
                            "perche": "Si appoggia alla porta descritta (S2)."}]}
    if "verdetti" in p:
        n = len(p["verdetti"]["items"]["properties"]["id"]["enum"])
        return {"verdetti": [{"id": f"R{i}", "esito": "dentro", "clausola": "", "perche": "dentro"} for i in range(1, n + 1)]}
    if "mancanti" in p:
        return {"mancanti": ["data della valutazione", "committente della valutazione", "tolleranza al rischio"]}
    if "esiti" in p:
        n = len(p["esiti"]["items"]["properties"]["id"]["enum"])
        esiti = [{"id": f"A{i}", "pertinenti": "", "esito": "non_determinabile", "prove": "", "nota": "-"}
                 for i in range(1, n + 1)]
        return {"esiti": esiti, "testo": SEZIONE} if "testo" in p else \
            {"esiti": esiti, "vulnerabilita": TESTI["vulnerabilita"], "motivazione": TESTI["motivazione"],
             "valori_cambiati": []}
    if "testo" in p:
        return {"testo": SEZIONE, "affermazioni_assenza": []}
    return {k: _valore(k, s) for k, s in p.items()}            # una riga della tabella


def _modello_simulato(registro):
    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"messaggi": messaggi, "schema": schema})
        testo = json.dumps(_risposta(messaggi[-1]["content"], schema), ensure_ascii=False)
        letti = sum(len(m["content"]) for m in messaggi) // 4
        yield {"tipo": "testo", "testo": testo}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": letti, "token_generati": 10, "avvisi": []}
    return stream


def _nuovo(c, metodologia=None, sistema="Unità MX-Demo (fittizia)"):
    conv = c.post("/api/conversazioni", json={"modo": "grc"}).json()["id"]
    campi = {"sistema": sistema} | ({"metodologia": metodologia} if metodologia else {})
    return conv, c.post("/api/vestiti/grc/lavori", json={
        "conversazione": conv, "campi": campi, "testo": "caricamento del software e porta di manutenzione",
        "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "gemma4:12b"})


def _esegui(c, metodologia):
    conv, r = _nuovo(c, metodologia)
    assert r.status_code == 200, r.text
    lid = r.json()["id"]
    for nome, testo in DOC.items():
        assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome}, content=testo.encode()).status_code == 200
    assert c.post(f"/api/vestiti/grc/lavori/{lid}/avvia").status_code == 200
    fine = time.monotonic() + 30
    while (s := c.get(f"/api/vestiti/grc/lavori/{lid}").json())["stato"] not in ("completato", "fallito", "annullato"):
        assert time.monotonic() < fine, s
        time.sleep(0.05)
    return lid, conv, s


def _attese(d):
    stime = {c["id"]: (7 if c.get("tipo") == "punteggio" else c["valori"][-2]["valore"]) for c in D.campi_stimati(d)}
    return D.calcola(d, stime)


@pytest.mark.parametrize("scelta", ["nist-sp800-30r1", "nist_800_30", "iso_27005", "owasp_risk", "do326a_356a_355a"])
def test_rapporto_end_to_end_segue_la_metodologia_scelta(tmp_path, scelta):
    registro = []
    c = _app(tmp_path, _modello_simulato(registro))
    lid, conv, s = _esegui(c, scelta)
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    mid = D.risolvi(scelta)
    d = D.integrate()[mid]
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert c.get(f"/api/conversazioni/{conv}").json()["messaggi"][1]["testo"] == testo
    assert testo.startswith(f"**Rapporto completo** — {d['nome']}, sistema «Unità MX-Demo (fittizia)»")
    for i, sezione in enumerate(d["sezioni_rapporto"], 1):
        assert f"\n## {i}. {sezione['titolo']}\n" in testo
    righe = [r for r in testo.splitlines() if r.startswith("| TE-0")]
    assert len(righe) == 2
    # Il livello di rischio è quello della matrice della definizione, calcolato dal programma.
    attese = _attese(d)
    assert all(r.endswith(f"| {attese['livello']} |") for r in righe), righe
    # Citazioni letterali inserite dal programma.
    assert f'[fonte: mx-demo.md "{FRASE_S2}"]' in testo
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert diario["metodologia"] == mid and diario["metodologia_definizione"]["id"] == mid
    prompt = "\n".join(m["content"] for x in registro for m in x["messaggi"])
    righe_schema = [x["schema"] for x in registro if "vulnerabilita" in x["schema"]["properties"]
                    and "esiti" not in x["schema"]["properties"]]
    if mid == "nist_800_30":
        # La NIST resta sulla regia del banco A: stessa richiesta, stesso estratto, stessa tabella.
        assert diario["regia"]["braccio"] == "regia2" and RP.richiesta("Unità MX-Demo (fittizia)", "x")[:200] in prompt
        assert "| Threat Event | Threat Sources | Capability |" in testo and "Table I-5" in prompt
        assert set(righe_schema[0]["properties"]) >= {"likelihood_initiation", "impact", "threat_sources"}
        return
    assert diario["regia"]["braccio"] == "regia2-metodologia"
    assert "| " + " | ".join(D.intestazioni(d)) + " |" in testo
    assert D.estratto(d) in prompt and "NIST" not in prompt and "Table I-5" not in prompt and "G-5" not in prompt
    schema = righe_schema[0]["properties"]
    for campo in D.campi_stimati(d):
        atteso = ({"type": "integer", "minimum": campo["min"], "maximum": campo["max"]} if campo.get("tipo") == "punteggio"
                  else {"type": "string", "enum": [v["valore"] for v in campo["valori"]]})
        assert schema[campo["id"]] == atteso
    derivati = [a["id"] for a in d["assi"] if "derivato" in a] + [x["id"] for x in d["campi_extra"] if "derivato" in x]
    assert not set(derivati) & set(schema)              # i valori calcolati non li chiede al modello
    if mid == "do326a_356a_355a":
        assert attese["extra"] == {"sal": "SAL 2"} and all("| SAL 2 |" in r for r in righe)
        assert "controllo_continuing_airworthiness" in schema and "SAL" in prompt and "DO-355A" in prompt
        assert all(f'[fonte: mx-demo.md "{FRASE_S5}"]' in r for r in righe)       # il controllo DO-355A cita
        assert "Accettabilità per livello: Unacceptable 2." in testo
    if mid == "owasp_risk":
        assert all("| 7 | 7 | 7 | 7 | Alto | Alto |" in r and r.endswith("| Critico |") for r in righe)
    if mid == "iso_27005":
        assert all("| Probabile | Grave | Evitare | Alto |" in r for r in righe)


def test_metodologia_personalizzata_con_asse_derivato_e_copia_presa_alla_creazione(tmp_path):
    """Una copia della NIST salvata dall'utente passa dalla regia generica (G-5 come asse derivato);
    modificarla o eliminarla dopo aver creato il lavoro non cambia il rapporto."""
    registro = []
    c = _app(tmp_path, _modello_simulato(registro))
    d = copy.deepcopy(D.integrate()["nist_800_30"]) | {"id": "nist_copia", "nome": "Copia della NIST di prova"}
    assert c.post("/api/grc/metodologie", json=d).status_code == 200
    conv, r = _nuovo(c, "nist_copia")
    lid = r.json()["id"]
    assert c.put("/api/grc/metodologie/nist_copia", json=d | {"nome": "Nome cambiato dopo"}).status_code == 200
    assert c.delete("/api/grc/metodologie/nist_copia").status_code == 200
    assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "mx-demo.md"},
                 content=DOC["mx-demo.md"].encode()).status_code == 200
    c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    fine = time.monotonic() + 30
    while (s := c.get(f"/api/vestiti/grc/lavori/{lid}").json())["stato"] not in ("completato", "fallito"):
        assert time.monotonic() < fine
        time.sleep(0.05)
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert testo.startswith("**Rapporto completo** — Copia della NIST di prova,")
    righe = [x for x in testo.splitlines() if x.startswith("| TE-0")]
    assert len(righe) == 2 and all("| High | High | High | High |" in x and x.endswith("| High |") for x in righe)
    schema = next(x["schema"] for x in registro if "likelihood_initiation" in x["schema"]["properties"])
    assert "probabilita" not in schema["properties"]             # Overall Likelihood la calcola G-5


def test_metodologia_sconosciuta_alla_creazione_del_lavoro(tmp_path):
    c = _app(tmp_path)
    for mid in ("inesistente", "../segreto", "NIST"):
        _, r = _nuovo(c, mid)
        assert r.status_code == 400, mid


@pytest.mark.parametrize("mid,cambio,livello", [
    # Extremely Remote × Hazardous: accettabile; la severità non cambia, quindi il SAL resta 2.
    ("do326a_356a_355a", {"campo": "fattibilita", "valore": "Extremely Remote"}, "Acceptable"),
    # Un punteggio arriva come testo («1»): media (1 + 7) / 2 = 4 → probabilità Medio, impatto Alto → Alto.
    ("owasp_risk", {"campo": "agente_minaccia", "valore": "1"}, "Alto"),
])
def test_verifica_delle_assenze_cambia_una_stima_e_il_livello_si_ricalcola(tmp_path, monkeypatch, mid, cambio, livello):
    """Un'affermazione di assenza nella riga passa dal revisore; se la correzione cambia una stima, il
    livello si ricalcola dalla matrice della definizione (mai dal testo del modello)."""
    monkeypatch.setitem(TESTI, "vulnerabilita", "La porta accetta software caricabile (S2); non è documentata una "
                                                "firma crittografica del software.")
    originale = _risposta

    def risposta(utente, schema):
        p = schema["properties"]
        if "esiti" in p and "valori_cambiati" in p:
            assert p["valori_cambiati"]["items"]["properties"]["campo"]["enum"][0] == D.campi_stimati(
                D.integrate()[mid])[0]["id"]
            n = len(p["esiti"]["items"]["properties"]["id"]["enum"])
            return {"esiti": [{"id": f"A{i}", "pertinenti": "S3 controlla il software", "esito": "in_parte",
                               "prove": "(S3)", "nota": "CRC"} for i in range(1, n + 1)],
                    "vulnerabilita": "La porta accetta software caricabile (S2); il CRC (S3) non protegge da un "
                                     "avversario.", "motivazione": TESTI["motivazione"], "valori_cambiati": [cambio]}
        return originale(utente, schema)
    monkeypatch.setattr(sys.modules[__name__], "_risposta", risposta)
    registro = []
    c = _app(tmp_path, _modello_simulato(registro))
    lid, _, s = _esegui(c, mid)
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    righe = [r for r in testo.splitlines() if r.startswith("| TE-0")]
    assert len(righe) == 2 and all(r.endswith(f"| {livello} |") for r in righe), righe
    assert all('il CRC ([fonte: mx-demo.md "Each software part is checked with a CRC before installation."])' in r
               for r in righe)
    if mid == "do326a_356a_355a":
        assert all("| Extremely Remote | Hazardous | SAL 2 |" in r for r in righe)
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert [a["esiti"] for a in diario["regia"]["diario"]["assenze"]] == [{"in_parte": 1}, {"in_parte": 1}]
    assert all(r["controlli"]["assenze"] == "eseguita" for r in diario["regia"]["righe"])


# ══ Assistente esperto di metodologia: fasi, bozza con il modello, riferimento, revisione ══════════════

import base64  # noqa: E402
import threading  # noqa: E402

from verice.vestiti.grc import generatore as G  # noqa: E402
from verice.vestiti.grc import regia_fasi as RFA  # noqa: E402
from verice.vestiti.grc import riferimento as RIF  # noqa: E402

MODELLO_HTTP = {"motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "gemma4:12b"}


def _pdf(pagine: list[str]) -> bytes:
    """Un PDF vero e minimo (una pagina per testo, solo ASCII), letto da pypdf come gli altri."""
    n = len(pagine)
    ogg = ["<< /Type /Catalog /Pages 2 0 R >>",
           f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>",
           "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, t in enumerate(pagine):
        ogg.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                   f"/Contents {5 + 2 * i} 0 R >>")
        flusso = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({r}) Tj T*" for r in t.split("\n")) + " ET"
        ogg.append(f"<< /Length {len(flusso)} >>\nstream\n{flusso}\nendstream")
    out, pos = b"%PDF-1.4\n", []
    for k, o in enumerate(ogg, 1):
        pos.append(len(out))
        out += f"{k} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    return out + (f"xref\n0 {len(ogg) + 1}\n0000000000 65535 f \n" + "".join(f"{p:010d} 00000 n \n" for p in pos)
                  + f"trailer\n<< /Size {len(ogg) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()


# ── schema: fasi, modelli pronti ed esempio ─────────────────────────────────

def test_definizione_con_fasi_valida_e_senza_fasi_identica_a_prima():
    d = D.valida(D.ESEMPIO)
    assert [(f["titolo"], f["tipo"], f.get("prefisso")) for f in d["fasi"]] == [
        ("Beni da proteggere", "elenco", "B"), ("Scenari di minaccia", "elenco", "S"),
        ("Valutazione dei rischi", "valutazione", "R"), ("Trattamento", "testo", None)]
    assert D.titoli_attesi(d) == [f["titolo"] for f in d["fasi"]]
    for mid in D.INTEGRATE:                   # le integrate non hanno fasi e non cambiano forma
        assert "fasi" not in D.integrate()[mid]
        assert D.titoli_attesi(D.integrate()[mid]) == [s["titolo"] for s in D.integrate()[mid]["sezioni_rapporto"]]
    assert re.search(r"fittizi[oa]", d["esempio_guida"]) and re.search(r"fittizi[oa]", d["nome"])


@pytest.mark.parametrize("modifica,messaggio", [
    (lambda f: f[1].update(prefisso="B"), "prefisso"),
    (lambda f: f[0].update(prefisso="b1"), "prefisso"),
    (lambda f: f[3].update(prefisso="T"), "solo testo"),
    (lambda f: f[0].update(tipo="tabella"), "tipo"),
    (lambda f: f[1].update(id="beni"), "id"),
    (lambda f: f[2].update(titolo="Valutazione # rischi"), "#"),
    (lambda f: f[0].pop("consegna"), "mancano consegna"),
    (lambda f: f.extend([copy.deepcopy(f[3]) | {"id": f"t{i}"} for i in range(10)]), "da 0 a 12"),
])
def test_fasi_non_valide_rifiutate_con_motivo(modifica, messaggio):
    d = copy.deepcopy(D.ESEMPIO)
    modifica(d["fasi"])
    with pytest.raises(D.ErroreDefinizione, match=messaggio):
        D.valida(d)


def test_modelli_pronti_validi_completi_e_monotoni():
    pronti = D.modelli_pronti()
    assert [m["id"] for m in pronti] == [*D.INTEGRATE, "matrice_3x3", "matrice_5x5", "conformita"]
    for m in pronti:
        d = D.valida(m["definizione"] | {"id": m["id"], "nome": m["nome"]})
        if D.con_matrice(d):
            assert len(d["matrice"]) == len(d["assi"][0]["valori"])
        else:                                  # la base senza matrice: fasi con una verifica, niente scale
            assert d["assi"] == [] and d["matrice"] == {} and any(f["tipo"] == "verifica" for f in d["fasi"])
    cinque = D.valida(D.MODELLO_5X5 | {"id": "x", "nome": "x"})
    assert [len(a["valori"]) for a in cinque["assi"]] == [5, 5] and len(cinque["livelli_rischio"]) == 4
    assert cinque["matrice"]["Rara"]["Trascurabile"] == "Basso" and cinque["matrice"]["Quasi certa"]["Critico"] == "Molto alto"
    assert cinque["matrice"]["Quasi certa"]["Trascurabile"] == "Medio"       # 5 × 1 = 5: non Alto


def test_esempio_json_scaricabile_valido_e_importabile(tmp_path):
    c = _app(tmp_path)
    r = c.get("/api/grc/metodologie/esempio")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert r.headers["content-disposition"] == 'attachment; filename="esempio-configurazione.json"'
    esempio = r.json()
    assert esempio == D.valida(D.ESEMPIO) and esempio["fasi"]
    assert c.post("/api/grc/metodologie", json=esempio).status_code == 200            # si importa così com'è
    elenco = c.get("/api/grc/metodologie").json()
    assert [m["id"] for m in elenco["modelli"]][-3:] == ["matrice_3x3", "matrice_5x5", "conformita"]
    assert elenco["voci"][-1]["riferimento"] is None
    senza = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert senza.get("/api/grc/metodologie/esempio").status_code == 403              # serve l'header dell'app


# ── normalizzazione deterministica della bozza ──────────────────────────────

BOZZA_MODELLO = {
    "nome": "Procedura fittizia PF-1 per l'analisi delle minacce",
    "descrizione": "Analisi delle minacce in quattro fasi per sistemi di fantasia.",
    "standard": "Procedura fittizia PF-1",
    "fasi": [{"titolo": "Identificazione dei beni", "consegna": "Elenca i beni da proteggere.", "tipo": "elenco",
              "prefisso": "b"},
             {"titolo": "Scenari di minaccia", "consegna": "Descrivi gli scenari collegati ai beni.", "tipo": "elenco",
              "prefisso": ""},
             {"titolo": "Valutazione", "consegna": "Valuta fattibilità e impatto di ogni scenario.",
              "tipo": "valutazione", "prefisso": "R"},
             {"titolo": "Trattamento | misure", "consegna": "", "tipo": "testo", "prefisso": "X"},
             {"titolo": "Scenari di minaccia", "consegna": "doppione", "tipo": "elenco", "prefisso": "Z"}],
    "scala_righe": {"nome": "Fattibilità", "valori": [{"valore": "Bassa", "descrizione": "difficile"},
                                                      {"valore": "Media", "descrizione": ""},
                                                      {"valore": "Alta", "descrizione": ""},
                                                      {"valore": "alta", "descrizione": "ripetuto"}]},
    "scala_colonne": {"nome": "Impatto", "valori": [{"valore": "Basso", "descrizione": ""},
                                                    {"valore": "Medio", "descrizione": ""},
                                                    {"valore": "Alto", "descrizione": ""}]},
    "livelli": [{"valore": "Basso", "definizione": "accettabile"}, {"valore": "Medio", "definizione": ""},
                {"valore": "Alto", "definizione": "da trattare"}],
    "matrice": [["basso", "Basso", "Medio"], ["Basso", "Medio", "Alto"], ["Medio", "Basso", "ALTO"]],
    "istruzioni_dominio": "Ogni scenario nomina il bene che colpisce.",
    "esempio_guida": "Valuta l'interfaccia di manutenzione del sistema fittizio «Demo-1».",
    "note": "Scale a tre valori: il documento non ne fissa il numero."}


def test_normalizza_ripara_le_piccole_deviazioni_e_le_dichiara():
    d, note = G.normalizza(copy.deepcopy(BOZZA_MODELLO))
    assert d == D.valida(d) and d["id"] == "procedura_fittizia_pf_1_per_l_analisi_de"
    assert [(f["titolo"], f.get("prefisso")) for f in d["fasi"]] == [
        ("Identificazione dei beni", "B"), ("Scenari di minaccia", "SDM"), ("Valutazione", "R"),
        ("Trattamento / misure", None)]                        # doppione tolto, | sostituito, testo senza prefisso
    assert d["fasi"][3]["consegna"].startswith("Compila la fase")
    assert [v["valore"] for v in d["assi"][0]["valori"]] == ["Bassa", "Media", "Alta"]
    assert d["matrice"]["Alta"] == {"Basso": "Medio", "Medio": "Medio", "Alto": "Alto"}    # Basso alzato a Medio
    testo = " ".join(note)
    assert "«alta»" in testo and "1 caselle alzate" in testo and "Dal modello: Scale a tre valori" in testo


@pytest.mark.parametrize("matrice", [[["Basso"]], "nessuna", [["x", "y", "z"]] * 3, {"Bassa": "Basso"}])
def test_matrice_di_forma_sbagliata_ricostruita_e_dichiarata(matrice):
    d, note = G.normalizza(copy.deepcopy(BOZZA_MODELLO) | {"matrice": matrice})
    assert d["matrice"] == D._matrice_per_somma(["Bassa", "Media", "Alta"], ["Basso", "Medio", "Alto"],
                                                ["Basso", "Medio", "Alto"])
    assert any("ricostruita" in n for n in note)


def test_matrice_come_oggetto_accettata():
    m = {"bassa": {"basso": "Basso", "medio": "Basso", "alto": "Medio"}, "Media": {"Basso": "Basso", "Medio": "Medio",
         "Alto": "Alto"}, "Alta": {"Basso": "Medio", "Medio": "Alto", "Alto": "Alto"}}
    d, note = G.normalizza(copy.deepcopy(BOZZA_MODELLO) | {"matrice": m})
    assert d["matrice"]["Alta"]["Medio"] == "Alto" and not any("matrice" in n.lower() for n in note)


@pytest.mark.parametrize("modifica,messaggio", [
    ({"nome": "  "}, "nome"),
    ({"scala_righe": {"nome": "X", "valori": [{"valore": "Una"}]}}, "almeno 2"),
    ({"livelli": "alto"}, "elenco"),
    ({"scala_colonne": None}, "scala_colonne"),
])
def test_bozza_irreparabile_torna_al_modello(modifica, messaggio):
    with pytest.raises(ValueError, match=messaggio):
        G.normalizza(copy.deepcopy(BOZZA_MODELLO) | modifica)


# ── generazione con il modello simulato (rotte /api/grc/metodologie/genera) ─

def _modello_bozza(registro, risposte):
    """Il modello simulato della bozza: le risposte in ordine (l'ultima si ripete)."""
    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"messaggi": messaggi, "schema": schema, "kw": kw, "keep_alive": motore.keep_alive})
        r = risposte[min(len(registro) - 1, len(risposte) - 1)]
        yield {"tipo": "testo", "testo": r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
               "token_generati": 10, "avvisi": []}
    return stream


def _aspetta_bozza(c, gid):
    fine = time.monotonic() + 20
    while not (s := c.get(f"/api/grc/metodologie/genera/{gid}").json())["finito"]:
        assert time.monotonic() < fine, s
        time.sleep(0.02)
    return s


NORMA_MD = """# Procedura fittizia PF-1

## 1 Scopo
La procedura fittizia PF-1 descrive come analizzare le minacce di un sistema immaginario.

## 2 Fasi del processo
La fase uno identifica i beni. La fase due descrive gli scenari di minaccia collegati ai beni.
La fase tre valuta ogni scenario con fattibilità e impatto. La fase quattro sceglie il trattamento.

## 3 Scale
La fattibilità vale Bassa, Media o Alta. Il vettore di attacco ZETA-9 conta sempre come fattibilità Alta.
"""


def test_bozza_da_descrizione_anteprima_senza_salvare_poi_conferma(tmp_path):
    registro = []
    c = _app(tmp_path, _modello_bozza(registro, [BOZZA_MODELLO]))
    r = c.post("/api/grc/metodologie/genera", json={"descrizione": "Analisi a quattro fasi con matrice 3×3",
                                                    "keep_alive": "10m"} | MODELLO_HTTP)
    assert r.status_code == 200, r.text
    s = _aspetta_bozza(c, r.json()["id"])
    assert s["stato"] == "completato" and s["progresso"] == 1.0 and s["riferimento"] is None, s
    assert s["bozza"] == D.valida(s["bozza"]) and len(s["bozza"]["fasi"]) == 4
    assert any("caselle alzate" in n for n in s["note"])
    # Niente è stato salvato: la bozza è solo un'anteprima.
    assert not (tmp_path / "metodologie_rischio").exists()
    assert [v["id"] for v in c.get("/api/grc/metodologie").json()["voci"]] == list(D.INTEGRATE)
    # Il modello: una chiamata a temperatura 0, schema imposto, finestra e keep_alive del Rapporto di rischio.
    (x,) = registro
    assert x["kw"]["temperatura"] == 0.0 and x["schema"] == G.SCHEMA and x["kw"]["finestra"] == RP.FINESTRA
    assert x["keep_alive"] == "10m"
    assert "Analisi a quattro fasi con matrice 3×3" in x["messaggi"][1]["content"]
    assert "Documento di riferimento" not in x["messaggi"][1]["content"]
    # Conferma: si salva come ogni altra metodologia e diventa sceglibile.
    v = c.post("/api/grc/metodologie", json=s["bozza"])
    assert v.status_code == 200 and v.json()["riferimento"] is None
    assert c.get("/api/vestiti/grc/opzioni").json()["scelte"]["metodologia"][-1]["id"] == s["bozza"]["id"]


@pytest.mark.parametrize("nome,dati", [("pf-1.md", NORMA_MD.encode()),
                                       ("pf-1.pdf", _pdf(["1 Scopo", "La procedura fittizia PF-1 descrive le fasi.",
                                                          "3 Scale\nIl vettore di attacco ZETA-9 conta sempre come "
                                                          "fattibilita Alta."]))])
def test_bozza_da_documento_con_riferimento_indicizzato_e_salvato(tmp_path, nome, dati):
    registro = []
    c = _app(tmp_path, _modello_bozza(registro, [BOZZA_MODELLO]))
    r = c.post("/api/grc/metodologie/genera", json={"descrizione": "", "file": {
        "nome": nome, "contenuto_b64": base64.b64encode(dati).decode()}} | MODELLO_HTTP)
    assert r.status_code == 200, r.text
    gid = r.json()["id"]
    s = _aspetta_bozza(c, gid)
    assert s["stato"] == "completato", s
    assert s["riferimento"]["nome"] == nome and s["riferimento"]["caratteri"] > 0
    if nome.endswith(".pdf"):
        assert s["riferimento"]["pagine"] == 3
    else:
        assert "2 Fasi del processo" in s["riferimento"]["titoli"]
    prompt = registro[0]["messaggi"][1]["content"]
    assert f"Documento di riferimento «{nome}»" in prompt and "ZETA-9" in prompt
    # Salvataggio con il riferimento: testo, indice e fonte accanto alla definizione.
    v = c.post("/api/grc/metodologie", json=s["bozza"] | {"riferimento": gid})
    assert v.status_code == 200, v.text
    mid = v.json()["id"]
    cartella = tmp_path / "metodologie_rischio" / f"{mid}_riferimento"
    assert sorted(p.name for p in cartella.iterdir()) == ["fonte.json", "indice.json", "testo.md"]
    assert "ZETA-9" in (cartella / "testo.md").read_text(encoding="utf-8")
    indice = RIF.carica(tmp_path, mid)
    assert indice["nodi"] and "ZETA-9" in RIF.passaggi(indice, "vettore di attacco fattibilità")
    voce = next(x for x in c.get("/api/grc/metodologie").json()["voci"] if x["id"] == mid)
    assert voce["riferimento"]["nome"] == nome and "riferimento" not in voce["definizione"]
    # La cartella non è una metodologia (niente «problemi»), e un PUT non tocca il riferimento.
    assert c.get("/api/grc/metodologie").json()["problemi"] == []
    assert c.put(f"/api/grc/metodologie/{mid}", json=s["bozza"] | {"nome": "Rinominata"}).status_code == 200
    assert (cartella / "indice.json").is_file()
    assert c.delete(f"/api/grc/metodologie/{mid}").status_code == 200 and not cartella.exists()


def test_risposta_malformata_corretta_al_secondo_tentativo(tmp_path):
    registro = []
    c = _app(tmp_path, _modello_bozza(registro, ["Ecco la metodologia: non è JSON", BOZZA_MODELLO]))
    gid = c.post("/api/grc/metodologie/genera", json={"descrizione": "matrice 3×3"} | MODELLO_HTTP).json()["id"]
    s = _aspetta_bozza(c, gid)
    assert s["stato"] == "completato" and s["chiamate"] == 2, s
    assert "La tua risposta precedente non è valida" in registro[1]["messaggi"][1]["content"]


def test_risposta_sempre_malformata_errore_in_parole_semplici(tmp_path):
    registro = []
    sbagliata = copy.deepcopy(BOZZA_MODELLO) | {"scala_righe": {"nome": "X", "valori": [{"valore": "Una"}]}}
    c = _app(tmp_path, _modello_bozza(registro, ["{rotto", sbagliata]))
    gid = c.post("/api/grc/metodologie/genera", json={"descrizione": "matrice 3×3"} | MODELLO_HTTP).json()["id"]
    s = _aspetta_bozza(c, gid)
    assert s["stato"] == "fallito" and s["bozza"] is None and len(registro) == G.TENTATIVI, s
    assert s["errore"].startswith("Il modello non ha preparato una bozza utilizzabile dopo 3 tentativi")
    assert "parti da un modello pronto" in s["errore"] and "almeno 2 valori" in s["errore"]
    assert not any(p in s["errore"].lower() for p in ("token", "traceback", "json"))
    # Una bozza fallita non porta un riferimento da salvare.
    r = c.post("/api/grc/metodologie", json=copy.deepcopy(D.ESEMPIO) | {"riferimento": gid})
    assert r.status_code == 409 and "non è più disponibile" in r.json()["detail"]


@pytest.mark.parametrize("corpo,stato,messaggio", [
    ({}, 400, "Scrivi una descrizione"),
    ({"descrizione": "x", "file": {"nome": "norma.exe", "contenuto_b64": "eA=="}}, 400, "non supportato"),
    ({"descrizione": "x", "file": {"nome": "vuoto.md", "contenuto_b64": ""}}, 400, "vuoto"),
    ({"descrizione": "x", "file": {"nome": "a.md", "contenuto_b64": "%%%"}}, 400, "base64"),
    ({"descrizione": "x" * (G.MAX_DESCRIZIONE + 1)}, 400, "supera"),
])
def test_richieste_di_bozza_non_valide(tmp_path, corpo, stato, messaggio):
    c = _app(tmp_path, _modello_bozza([], [BOZZA_MODELLO]))
    r = c.post("/api/grc/metodologie/genera", json=corpo | MODELLO_HTTP)
    assert r.status_code == stato and messaggio in r.json()["detail"], r.text


def test_una_bozza_alla_volta_annullabile_e_niente_rapporto_nel_frattempo(tmp_path):
    sblocca, registro = threading.Event(), []

    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append(1)
        while not sblocca.wait(0.01):
            pass
        yield {"tipo": "testo", "testo": json.dumps(BOZZA_MODELLO)}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": 9999, "token_generati": 10, "avvisi": []}
    c = _app(tmp_path, stream)
    gid = c.post("/api/grc/metodologie/genera", json={"descrizione": "x"} | MODELLO_HTTP).json()["id"]
    fine = time.monotonic() + 5
    while not registro:
        assert time.monotonic() < fine
        time.sleep(0.01)
    r = c.post("/api/grc/metodologie/genera", json={"descrizione": "y"} | MODELLO_HTTP)
    assert r.status_code == 409 and "già una bozza" in r.json()["detail"]
    conv, l = _nuovo(c, "iso_27005")
    lid = l.json()["id"]
    c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": "mx-demo.md"}, content=DOC["mx-demo.md"].encode())
    r = c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    assert r.status_code == 409 and "bozza di metodologia" in r.json()["detail"]
    assert c.post(f"/api/grc/metodologie/genera/{gid}/annulla").status_code == 200
    sblocca.set()
    s = _aspetta_bozza(c, gid)
    assert s["stato"] == "annullato" and s["bozza"] is None
    assert c.get("/api/grc/metodologie/genera/" + "0" * 32).status_code == 404


# ── Crea documento fase per fase ─────────────────────────────────────────────

def _risposta_fasi(utente, schema):
    p = schema["properties"]
    if "b_id_evidenza" in p:
        ev = next((x for x in p["b_id_evidenza"]["enum"] if isinstance(x, str)), None)
        return {"motivazione": "Coerente con la documentazione.", "id_evidenza": ev,
                "valore_fonte": "", "valore_affermato": "", "esito": "supportata"}
    if "rilievi" in p:
        return {"rilievi": [{"tipo": "lacuna", "problema": "La sezione non dice che il software arriva dalla porta di "
                                                           "manutenzione (S2).",
                             "correzione": "Aggiungere che ogni parte è controllata solo con un CRC (S3)."}],
                "giudizio": "Sezione da completare."}
    if "testo" in p:
        return {"testo": SEZIONE}
    stato = json.loads(re.search(r"Stato delle fasi già validate \(JSON compatto\): (\{.*\})", utente).group(1))
    ids = [v["id"] for f in stato["fasi"] for v in f.get("voci", [])]
    voce = p["voci"]["items"]["properties"]
    if "descrizione" in voce:
        return {"voci": [{"nome": f"Voce {len(ids) + 1}", "descrizione": "Il software arriva dalla porta (S2).",
                          "collegati": ids[-1:]}]}
    return {"voci": [{k: _valore(k, s) for k, s in voce.items()} | {
        "nome": "Software alterato", "collegati": ids[-1:], "motivazione": "Il controllo è solo un CRC (S3)."}]}


def _modello_fasi(registro, risposta=None):
    def stream(motore, modello, messaggi, schema=None, **kw):
        registro.append({"messaggi": messaggi, "schema": schema, "kw": kw})
        testo = json.dumps((risposta or _risposta_fasi)(messaggi[-1]["content"], schema), ensure_ascii=False)
        yield {"tipo": "testo", "testo": testo}
        yield {"tipo": "fine", "motivo": "stop", "token_letti": sum(len(m["content"]) for m in messaggi) // 4,
               "token_generati": 10, "avvisi": []}
    return stream


def _esegui_con(c, metodologia, documenti, campi=None):
    conv = c.post("/api/conversazioni", json={"modo": "grc"}).json()["id"]
    r = c.post("/api/vestiti/grc/lavori", json={
        "conversazione": conv, "campi": {"sistema": "Unità MX-Demo (fittizia)", "metodologia": metodologia}
        | (campi or {}), "testo": "caricamento del software e porta di manutenzione"} | MODELLO_HTTP)
    assert r.status_code == 200, r.text
    lid = r.json()["id"]
    for nome, testo in documenti.items():
        assert c.put(f"/api/vestiti/grc/lavori/{lid}/file", params={"nome": nome},
                     content=testo.encode()).status_code == 200
    r = c.post(f"/api/vestiti/grc/lavori/{lid}/avvia")
    if r.status_code != 200:
        return lid, conv, r
    fine = time.monotonic() + 30
    while (s := c.get(f"/api/vestiti/grc/lavori/{lid}").json())["stato"] not in ("completato", "fallito", "annullato"):
        assert time.monotonic() < fine, s
        time.sleep(0.05)
    return lid, conv, s


def _salva_esempio(c, tmp_path, con_riferimento: bool):
    assert c.post("/api/grc/metodologie", json=D.valida(D.ESEMPIO)).status_code == 200
    if con_riferimento:
        indice = RIF.indicizza("pf-1.md", NORMA_MD)
        RIF.salva(tmp_path, "esempio_fasi", NORMA_MD, indice, RIF.fonte(indice))


@pytest.mark.parametrize("con_riferimento", [True, False])
def test_crea_documento_fase_per_fase_con_stato_compatto_e_riferimento(tmp_path, con_riferimento):
    registro = []
    c = _app(tmp_path, _modello_fasi(registro))
    _salva_esempio(c, tmp_path, con_riferimento)
    lid, conv, s = _esegui_con(c, "esempio_fasi", DOC)
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    d = D.valida(D.ESEMPIO)
    # Una chiamata per fase, ognuna con la sola regola della sua fase (controllo inverso: niente regole delle altre).
    utenti = [x["messaggi"][1]["content"] for x in registro]
    assert len(utenti) == 4
    for k, (u, f) in enumerate(zip(utenti, d["fasi"])):
        assert f"Fase {k + 1} di 4: «{f['titolo']}»" in u and f"Regola della fase: {f['consegna']}" in u
        assert not [g for g in d["fasi"] if g is not f and g["consegna"] in u]
        assert d["istruzioni_dominio"] in u and "[fonte:" not in u
    # Stato compatto: identificativi e nomi delle fasi validate, mai le descrizioni.
    stati = [json.loads(re.search(r"\(JSON compatto\): (\{.*\})", u).group(1)) for u in utenti]
    assert stati[0] == {"fasi": []}
    assert stati[2] == {"fasi": [{"fase": "Beni da proteggere", "voci": [{"id": "B-01", "nome": "Voce 1"}]},
                                 {"fase": "Scenari di minaccia", "voci": [{"id": "S-01", "nome": "Voce 2",
                                                                          "collegati": ["B-01"]}]}]}
    assert "Il software arriva dalla porta" not in utenti[2].split("Frasi della documentazione")[0]
    atteso = _attese(d)["livello"]
    assert stati[3]["fasi"][2]["voci"] == [{"id": "R-01", "nome": "Software alterato", "collegati": ["S-01"],
                                             "livello": atteso}]
    # Passaggi del documento di riferimento in ogni fase, solo se la metodologia ne ha uno.
    assert all((RIF.NOTA_DATI in u and "ZETA-9" in u) == con_riferimento for u in utenti)
    # Schema della valutazione: motivazione + fonti_id (Valid-Set) prima delle stime, il livello no.
    voce = registro[2]["schema"]["properties"]["voci"]["items"]["properties"]
    assert set(voce) == {"nome", "collegati", "motivazione", "fonti_id", "probabilita", "impatto"}
    chiavi_voce = list(voce)
    assert chiavi_voce.index("motivazione") < chiavi_voce.index("probabilita")
    assert chiavi_voce.index("motivazione") < chiavi_voce.index("impatto")
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert testo.startswith("**Rapporto completo** — Esempio — analisi a fasi (fittizia)") and "fase per fase" in testo
    for k, f in enumerate(d["fasi"], 1):
        assert f"\n## {k}. {f['titolo']}\n" in testo
    assert f'| B-01 | Voce 1 | Il software arriva dalla porta ([fonte: mx-demo.md "{FRASE_S2}"]). | — |' in testo
    assert "| S-01 | Voce 2 |" in testo and "| B-01 |\n" in testo
    assert f"| R-01 | Software alterato | S-01 | {_attese(d)['valori']['probabilita']} | " in testo
    assert testo.count(f"| {atteso} |") == 1 and "calcolato dal programma con la matrice" in testo
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert diario["regia"]["braccio"] == "regia-fasi" and diario["regia"]["riferimento"] is con_riferimento
    assert c.get(f"/api/vestiti/grc/lavori/{lid}").json()["attese"] == 5


def test_collegamento_inesistente_torna_al_modello_e_si_corregge(tmp_path):
    """Coerenza degli identificativi: il programma rifiuta un collegamento a una voce che non esiste."""
    registro, sbagli = [], []

    def risposta(utente, schema):
        r = _risposta_fasi(utente, schema)
        if "Fase 2 di 4" in utente and not sbagli:
            sbagli.append(1)
            r["voci"][0]["collegati"] = ["B-07"]
        return r
    c = _app(tmp_path, _modello_fasi(registro, risposta))
    _salva_esempio(c, tmp_path, False)
    lid, _, s = _esegui_con(c, "esempio_fasi", DOC)
    assert s["stato"] == "completato" and s["esito"] == "verificato" and s["correzioni"] == 1, s
    correzione = registro[2]["messaggi"][1]["content"]
    assert "B-07, che non esiste: scegli fra B-01" in correzione


def test_fase_non_riuscita_resta_segnaposto_e_il_rapporto_e_parziale(tmp_path):
    registro = []

    def risposta(utente, schema):
        if "Fase 4 di 4" in utente:
            return {"testo": "troppo breve"}
        return _risposta_fasi(utente, schema)
    c = _app(tmp_path, _modello_fasi(registro, risposta))
    _salva_esempio(c, tmp_path, False)
    lid, _, s = _esegui_con(c, "esempio_fasi", DOC)
    assert s["stato"] == "completato" and s["esito"] == "parziale", s
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert testo.startswith("**Rapporto parziale**") and RFA.SEGNAPOSTO in testo and "⚠ fase «Trattamento»" in testo


# ── Revisiona bozza ──────────────────────────────────────────────────────────

BOZZA_UTENTE = """# Bozza di analisi (fittizia)

## 1. Beni da proteggere
- B-01 Software di bordo: arriva dalla porta di manutenzione [fonte: mx-demo.md].

## 3. Valutazione dei rischi
| ID | Scenario | Probabilità | Impatto | Livello di rischio |
|---|---|---|---|---|
| R-01 | Software alterato | Alta | Alto | Basso |
| R-02 | Registri cancellati | Bassa | Basso | Basso |

## 4. Trattamento
Si propone di aggiungere la firma del software e di limitare l'accesso alla porta di manutenzione ai soli tecnici
autorizzati, con un registro delle operazioni conservato e verificato periodicamente dal responsabile della
manutenzione del sistema descritto.
"""


def test_controlli_deterministici_della_bozza():
    d = D.valida(D.ESEMPIO)
    esame = RFA.controlli_bozza(d, BOZZA_UTENTE, ["mx-demo.md"])
    tipi = [(c["tipo"], c.get("sezione") or c.get("riga")) for c in esame["controlli"]]
    assert ("sezione_mancante", "Scenari di minaccia") in tipi
    assert ("valutazione_incoerente", "R-01") in tipi and ("valutazione_incoerente", "R-02") not in tipi
    assert ("riferimenti_assenti", "Trattamento") in tipi and ("riferimenti_assenti", "Beni da proteggere") not in tipi
    incoerente = next(c for c in esame["controlli"] if c["tipo"] == "valutazione_incoerente")
    assert (incoerente["dichiarato"], incoerente["atteso"]) == ("Basso", "Alto")
    assert esame["corrispondenze"]["Beni da proteggere"]["titolo"] == "1. Beni da proteggere"
    assert esame["controlli"] == RFA.controlli_bozza(d, BOZZA_UTENTE, ["mx-demo.md"])["controlli"]   # ripetibile
    # Valori fuori scala e nessuna tabella controllabile.
    fuori = RFA.controlli_bozza(d, BOZZA_UTENTE.replace("| Alta | Alto | Basso |", "| Altissima | Alto | Basso |"))
    assert any(c["tipo"] == "valore_non_ammesso" and "Altissima" in c["messaggio"] for c in fuori["controlli"])
    senza = RFA.controlli_bozza(d, "## Beni da proteggere\nNiente tabelle.")
    assert any(c["tipo"] == "valutazioni_non_trovate" for c in senza["controlli"])


def test_controlli_della_bozza_con_la_nist_e_le_sue_sezioni():
    """Anche la NIST (sei sezioni, matrice I-2 su Overall Likelihood × Level of Impact) si rivede."""
    d = D.integrate()["nist_800_30"]
    titoli = [s["titolo"] for s in d["sezioni_rapporto"]]
    bozza = "\n\n".join(f"## {i}. {t}\nTesto [fonte: a.md \"frase\"]." for i, t in enumerate(titoli[:5], 1))
    bozza += ("\n\n| Threat Event | Overall Likelihood | Level of Impact | Risk |\n|---|---|---|---|\n"
              "| TE-01 | High | Very High | Low |\n| TE-02 | Low | Low | Low |\n")
    c = RFA.controlli_bozza(d, bozza)["controlli"]
    assert [(x["tipo"], x.get("sezione") or x.get("riga")) for x in c] == [
        ("sezione_mancante", titoli[5]), ("valutazione_incoerente", "TE-01")]
    assert c[1]["atteso"] == d["matrice"]["High"]["Very High"]


# Abbinamento dei titoli (prova dal vivo «revisiona_gemma12b», 12/12): una bozza numerata 1..6
# come la metodologia era marcata «Sezione mancante» su «Ambito dell'applicazione» e
# «Valutazione dei rischi applicativi» perché i titoli scelti dall'autore (sinonimi ragionevoli)
# stavano sotto la soglia di somiglianza lessicale.

BOZZA_SINONIMI = """# Valutazione del portale clienti (fittizia)

## 1. Ambito della valutazione
Il perimetro è il portale clienti e la sua API.

## 2. Assunzioni e vincoli
Nessuna assunzione particolare oltre a quelle del contratto.

## 3. Metodo OWASP Risk Rating
Si usa il metodo OWASP Risk Rating con le sue due scale.

## 4. Registro dei rischi
Elenco dei rischi del portale, uno per riga.

## 5. Incertezze e priorità delle contromisure
Restano dubbi sul perimetro della API.

## 6. Informazioni da fornire
Manca il diagramma di rete aggiornato.
"""


def test_titoli_sinonimi_abbinati_dal_numero_quando_la_numerazione_e_completa():
    d = D.integrate()["owasp_risk"]
    esame = RFA.controlli_bozza(d, BOZZA_SINONIMI)
    assert [x["sezione"] for x in esame["controlli"] if x["tipo"] == "sezione_mancante"] == []
    c = esame["corrispondenze"]
    assert c["Ambito dell'applicazione"]["titolo"] == "1. Ambito della valutazione"
    assert c["Valutazione dei rischi applicativi"]["titolo"] == "4. Registro dei rischi"
    # Ogni sezione della bozza è usata una volta sola.
    assert len({s["titolo"] for s in c.values()}) == len(d["sezioni_rapporto"])
    assert esame["controlli"] == RFA.controlli_bozza(d, BOZZA_SINONIMI)["controlli"]      # ripetibile


def test_numerazione_incompleta_non_abbina_per_posizione():
    """Senza una numerazione 1..N completa il numero non è un segnale: la bozza dell'ESEMPIO
    (sezioni 1, 3, 4) contro la ISO resta con le sue cinque sezioni mancanti."""
    d = D.integrate()["iso_27005"]
    titoli = [s["titolo"] for s in d["sezioni_rapporto"]]
    esame = RFA.controlli_bozza(d, BOZZA_UTENTE)
    assert [x["sezione"] for x in esame["controlli"] if x["tipo"] == "sezione_mancante"] == \
        [t for t in titoli if t != "Incertezze e trattamento"]


def test_revisiona_bozza_sezione_per_sezione_con_rapporto_md_e_json(tmp_path):
    registro = []
    c = _app(tmp_path, _modello_fasi(registro))
    _salva_esempio(c, tmp_path, True)
    lid, conv, s = _esegui_con(c, "esempio_fasi", DOC | {"bozza-analisi.md": BOZZA_UTENTE}, {"modalita": "revisiona"})
    assert s["stato"] == "completato" and s["esito"] == "verificato" and s["modalita"] == "revisiona", s
    # Una chiamata per sezione attesa (oltre alla verifica per affermazione); la sezione mancante è dichiarata come tale; la bozza non è una fonte citabile.
    utenti = [x["messaggi"][1]["content"] for x in registro if "Revisione della sezione" in x["messaggi"][1]["content"]]
    assert len(utenti) == 4 and all("Revisione della sezione" in u for u in utenti)
    assert "La sezione MANCA nella bozza" in utenti[1] and "Manca la sezione «Scenari di minaccia»" in utenti[1]
    assert "| R-01 | Software alterato | Alta | Alto | Basso |" in utenti[2]
    assert all("[bozza-analisi.md]" not in u.split("Frasi della documentazione")[1] for u in utenti)
    assert all("ZETA-9" in u for u in utenti)
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica")
    assert 'filename="revisione-' in testo.headers["content-disposition"]
    md = testo.text
    assert md.startswith("**Revisione della bozza** «bozza-analisi.md» — Esempio — analisi a fasi (fittizia)")
    assert "## Controlli automatici" in md and "Valutazione incoerente con la matrice" in md
    assert "### 2. Scenari di minaccia — **mancante**" in md
    assert f'**Correzione:** Aggiungere che ogni parte è controllata solo con un CRC ([fonte: mx-demo.md "' in md
    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    assert rev["tipo"] == "revisione_bozza" and rev["bozza"] == "bozza-analisi.md" and rev["riferimento"] is True
    assert {(x["tipo"], x.get("sezione") or x.get("riga")) for x in rev["controlli"]} >= {
        ("sezione_mancante", "Scenari di minaccia"), ("valutazione_incoerente", "R-01")}
    assert [x["presente"] for x in rev["sezioni"]] == [True, False, True, True]
    assert rev["sezioni"][0]["rilievi"][0]["fonti"] == [
        {"file": "mx-demo.md", "frase": FRASE_S2},
        {"file": "mx-demo.md", "frase": "Each software part is checked with a CRC before installation."}]
    # Nel messaggio: il rapporto e i due file scaricabili.
    m = c.get(f"/api/conversazioni/{conv}").json()["messaggi"]
    assert m[0]["testo"].startswith("Revisione della bozza «bozza-analisi.md»") and m[1]["testo"] == md
    assert [a["nome"] for a in m[1]["artefatti"]] == [f"revisione-{lid[:8]}.md", f"revisione-{lid[:8]}.json"]
    scaricato = c.get(f"/api/artefatti/{conv}/{m[1]['artefatti'][1]['id']}")
    assert scaricato.status_code == 200 and scaricato.json()["controlli"] == rev["controlli"]


@pytest.mark.parametrize("documenti,campi,messaggio", [
    ({"bozza.md": BOZZA_UTENTE}, {}, "almeno un documento del prodotto"),
    ({"mia.md": BOZZA_UTENTE, "mx-demo.md": DOC["mx-demo.md"]}, {}, "indica quale documento è la tua bozza"),
    ({"mia.md": BOZZA_UTENTE, "mx-demo.md": DOC["mx-demo.md"]}, {"bozza": "altra.md"}, "non trovo la bozza"),
])
def test_revisiona_bozza_vuole_bozza_e_documenti(tmp_path, documenti, campi, messaggio):
    c = _app(tmp_path, _modello_fasi([]))
    _, _, r = _esegui_con(c, "iso_27005", documenti, {"modalita": "revisiona"} | campi)
    assert r.status_code == 409 and messaggio in r.json()["detail"], r.text


def test_revisiona_bozza_indicata_per_nome_anche_con_metodologia_integrata(tmp_path):
    registro = []
    c = _app(tmp_path, _modello_fasi(registro))
    lid, _, s = _esegui_con(c, "iso_27005", {"mia.md": BOZZA_UTENTE, "mx-demo.md": DOC["mx-demo.md"]},
                            {"modalita": "revisiona", "bozza": "MIA"})
    assert s["stato"] == "completato" and s["esito"] == "verificato", s
    sezioni_chiamate = [x for x in registro if "Revisione della sezione" in x["messaggi"][1]["content"]]
    assert len(sezioni_chiamate) == 6          # le sei sezioni della ISO, una chiamata ciascuna
    rev = json.loads((tmp_path / "rapporti" / lid / "revisione.json").read_text(encoding="utf-8"))
    titoli = [x["titolo"] for x in D.integrate()["iso_27005"]["sezioni_rapporto"]]
    # «4. Trattamento» della bozza vale per «Incertezze e trattamento»; le altre cinque mancano.
    assert rev["bozza"] == "mia.md" and [x["sezione"] for x in rev["controlli"] if x["tipo"] == "sezione_mancante"] \
        == [t for t in titoli if t != "Incertezze e trattamento"]


# ── modalità e NIST invariata ────────────────────────────────────────────────

def test_modalita_fra_le_scelte_e_valore_sconosciuto_rifiutato(tmp_path):
    c = _app(tmp_path)
    scelte = c.get("/api/vestiti/grc/opzioni").json()["scelte"]["modalita"]
    assert [(x["id"], x["nome"]) for x in scelte] == [("crea", "Crea documento"), ("revisiona", "Revisiona bozza")]
    manifest = json.loads((RADICE / "src/verice/vestiti/grc/manifest.json").read_text(encoding="utf-8"))
    campi = {x["id"]: x for x in manifest["modulo"]["campi"]}
    assert list(campi) == ["sistema", "metodologia", "modalita", "bozza"]
    assert campi["bozza"]["mostra_se"] == {"campo": "modalita", "valore": "revisiona"}


def test_modalita_sconosciuta_alla_creazione(tmp_path):
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={"modo": "grc"}).json()["id"]
    r = c.post("/api/vestiti/grc/lavori", json={"conversazione": conv, "testo": "x", "campi": {
        "sistema": "Demo", "metodologia": "iso_27005", "modalita": "riscrivi"}} | MODELLO_HTTP)
    assert r.status_code == 400 and "modalità sconosciuta" in r.json()["detail"]


@pytest.mark.parametrize("scelta", ["nist_800_30", "nist-sp800-30r1"])
def test_nist_in_crea_documento_resta_sulla_regia_21_invariata(tmp_path, scelta):
    registro, temperature = [], []
    simulato = _modello_simulato(registro)

    def stream(*a, **kw):
        temperature.append(kw["temperatura"])
        return simulato(*a, **kw)
    c = _app(tmp_path, stream)
    lid, _, s = _esegui_con(c, scelta, DOC, {"modalita": "crea"})
    assert s["stato"] == "completato" and s["esito"] == "verificato" and s["attese"] == 80, s
    diario = json.loads((tmp_path / "rapporti" / lid / "diario.json").read_text(encoding="utf-8"))
    assert diario["regia"]["braccio"] == "regia2" and diario["modalita"] == "crea"
    assert RP.MAX_CARATTERI_PER_TOKEN_GRC == 10.0
    import inspect
    assert inspect.signature(RP.chiamante).parameters["temperatura"].default == 0.2
    assert set(temperature) == {0.2} and len(temperature) == len(registro) > 10
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "| Threat Event | Threat Sources | Capability |" in testo and "fase per fase" not in testo


# ── QA dal vivo (14 dicembre 2026): owasp_risk stampava «[DA FORNIRE: [DA FORNIRE: ...]]» ───────

@pytest.mark.parametrize("scelta", ["owasp_risk", "nist_800_30"])
def test_mancanti_gia_marcati_dal_modello_un_solo_marcatore(tmp_path, monkeypatch, scelta):
    originale = _risposta

    def marcati(utente, schema):
        if "mancanti" in schema["properties"]:
            return {"mancanti": ["[DA FORNIRE: dati del committente]", "DA FORNIRE: data della valutazione",
                                 "[DA FORNIRE: [DA FORNIRE: tolleranza al rischio]]"]}
        return originale(utente, schema)
    monkeypatch.setitem(globals(), "_risposta", marcati)
    c = _app(tmp_path, _modello_simulato([]))
    lid, _, s = _esegui(c, scelta)
    assert s["stato"] == "completato", s
    testo = c.get(f"/api/vestiti/grc/lavori/{lid}/scarica").text
    assert "- [DA FORNIRE: dati del committente]" in testo
    assert "- [DA FORNIRE: data della valutazione]" in testo
    assert "- [DA FORNIRE: tolleranza al rischio]" in testo
    assert "[DA FORNIRE: [" not in testo and "DA FORNIRE: DA FORNIRE" not in testo
