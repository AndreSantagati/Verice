"""Blocco 4: modalità Rapida (default, 1 candidato verificato e riparato se serve) e
Approfondita (3 candidati a confronto) del Programmatore, e le scelte per messaggio
(«opzioni_messaggio» del manifest) passate dallo scheletro ai vestiti. Offline: modello finto,
Docker finto."""
import json

import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice import vestiti as V
from verice.server import crea_app
from verice.vestiti.codice import codice
from verice.vestiti.codice import plugin as plugin_codice

GIB = 2 ** 30
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})

RISPOSTA = """Somma due numeri.

```python file=soluzione.py
def somma(a, b):
    return a + b  # C{i}
```

```python file=test_soluzione.py
import unittest
from soluzione import *
class T(unittest.TestCase):
    def test_a(self):
        self.assertEqual(somma(1, 2), 3)
```
"""
PROCEDI = {"procedi": True, "premesse_errate": [], "dati_mancanti": [], "limiti_sandbox": [], "risposta_utente": ""}
BLOCCO = {"procedi": False, "premesse_errate": ["Il 730 non si ricava dalla sola RAL."], "dati_mancanti": [],
          "limiti_sandbox": [], "risposta_utente": "Vuoi il netto in busta paga?"}


class Modello:
    """chat_completa finta: il triage si riconosce dallo schema; ogni generazione ha un indice
    (# C1, # C2, …) che l'esecuzione finta legge per decidere gli esiti."""

    def __init__(self, triage=PROCEDI):
        self.triage, self.chiamate = triage, []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append(kw)
        if kw.get("schema") is not None:
            return json.dumps(self.triage), {"motivo": "stop"}
        return RISPOSTA.replace("{i}", str(len(self.generazioni))), {"motivo": "stop"}

    @property
    def generazioni(self):
        return [c for c in self.chiamate if c.get("schema") is None]


def esecuzione(passano=lambda i: True):
    eseguiti = []

    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("# C")[1].split()[0])
        eseguiti.append(i)
        return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "passato" if passano(i) else "fallito"}
                                                for m in moduli}}
    esegui.eseguiti = eseguiti
    return esegui


@pytest.fixture
def modello(monkeypatch):
    def fai(triage=PROCEDI):
        m = Modello(triage)
        monkeypatch.setattr(codice, "chat_completa", m)
        return m
    return fai


# ── codice.risolvi ────────────────────────────────────────────────────────────

def test_rapida_e_il_default_un_candidato_con_triage_e_artefatti(modello):
    m = modello()
    ev = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esecuzione()))
    fine = ev[-1]
    assert len(m.generazioni) == 1 and len(m.chiamate) == 2                   # triage + 1 candidato
    stati = [e for e in ev if e["tipo"] == "stato"]
    assert all(e["testo"].startswith("Rapida · ") for e in stati)
    assert [(e["passo"], e["passi"]) for e in stati] == [(1, 3), (2, 3), (3, 3)]   # triage, scrittura, verifica
    atteso = {"modalita": "rapida", "candidati": 1, "etichetta": "Rapida", "verificato": True}
    assert {k: fine["dettagli"][k] for k in atteso} == atteso
    assert "**Verifica (Rapida):** supera 1/1 test" in fine["testo"]
    assert "su 1" not in fine["testo"] and "di tutti i candidati" not in fine["testo"]
    assert [a["nome"] for a in fine["artefatti"]] == ["soluzione.py", "test_soluzione.py"]


def test_approfondita_tre_candidati_a_confronto(modello):
    m = modello()
    esegui = esecuzione(lambda i: i == 2)
    ev = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, modalita="approfondita"))
    fine = ev[-1]
    assert len(m.generazioni) == 3 and sorted(esegui.eseguiti) == [1, 2, 3]
    assert fine["dettagli"]["etichetta"] == "Approfondita · 3 candidati" and fine["dettagli"]["candidati"] == 3
    assert fine["dettagli"]["scelto"] == 2 and "# C2" in fine["artefatti"][0]["contenuto"]
    assert "**Verifica (Approfondita · 3 candidati):** scelto il candidato 2 su 3" in fine["testo"]
    stati = [e for e in ev if e["tipo"] == "stato"]
    assert all(e["testo"].startswith("Approfondita · 3 candidati · ") for e in stati)
    assert stati[0]["passi"] == 5 and "Scrivo la soluzione 2 di 3" in stati[2]["testo"]


@pytest.mark.parametrize("valore", [None, "", "turbo", "RAPIDA", 3, ["approfondita"], {"x": 1}])
def test_valori_sconosciuti_ricadono_su_rapida(modello, valore):
    m = modello()
    fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esecuzione(), modalita=valore))[-1]
    assert len(m.generazioni) == 1 and fine["dettagli"]["modalita"] == "rapida"
    assert codice.modalita_valida(valore) == "rapida"


def test_rapida_ripara_se_il_candidato_fallisce(modello):
    m = modello()
    esegui = esecuzione(lambda i: i == 2)                 # C1 fallisce, il riparato (C2) passa
    ev = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui))
    fine = ev[-1]
    assert len(m.generazioni) == 2 and esegui.eseguiti == [1, 2]
    stati = [e for e in ev if e["tipo"] == "stato"]
    assert stati[-1]["passo"] == stati[-1]["passi"] == 4 and "correggo" in stati[-1]["testo"]
    assert fine["dettagli"]["scelto"] == 10 and "dopo una correzione, supera 1/1 test" in fine["testo"]
    assert "# C2" in fine["artefatti"][0]["contenuto"]


def test_senza_docker_un_candidato_anche_in_approfondita(modello):
    m = modello()
    fine = list(codice.risolvi(None, "m", "somma", docker=False, modalita="approfondita"))[-1]
    assert len(m.generazioni) == 1
    assert fine["dettagli"]["etichetta"] == "Approfondita · 1 candidato"
    assert "Non verificato (Approfondita · 1 candidato)" in fine["testo"] and fine["artefatti"]


@pytest.mark.parametrize("modalita", ["rapida", "approfondita"])
def test_il_triage_blocca_in_entrambe_le_modalita(modello, modalita):
    m = modello(BLOCCO)
    fine = list(codice.risolvi(None, "m", "calcola il 730 dalla RAL", docker=True, esegui=esecuzione(),
                               modalita=modalita))[-1]
    assert m.generazioni == [] and fine["dettagli"]["chiarimento"] is True
    assert fine["dettagli"]["modalita"] == modalita and "artefatti" not in fine


def test_n_esplicito_vince_sulla_modalita(modello):
    m = modello()
    list(codice.risolvi(None, "m", "somma", docker=True, esegui=esecuzione(), n=2, triage=False))
    assert len(m.generazioni) == 2


def test_il_plugin_passa_la_modalita_dalle_opzioni(monkeypatch):
    visti = []

    def finto(*a, **kw):
        visti.append(kw.get("modalita"))
        yield {"tipo": "risultato", "testo": "ok", "dettagli": {}}
    monkeypatch.setattr(plugin_codice.codice, "risolvi", finto)
    p = plugin_codice.Programmatore()
    for opzioni in ({"modalita": "approfondita"}, {}):
        list(p.esegui(V.Contesto("c", "x", [], E4B, "m", 4096, opzioni=opzioni)))
    list(p.esegui(V.Contesto("c", "x", [], E4B, "m", 4096)))       # Contesto senza opzioni: retrocompatibile
    assert visti == ["approfondita", None, None]


# ── manifest e scheletro ──────────────────────────────────────────────────────

MANIFEST = {"id": "prova", "nome": "Prova", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
            "richiede_docker": False, "tipo_input": "chat", "compito_hardware": "chat"}
OPZIONE = {"id": "tono", "nome": "Tono", "predefinito": "breve",
           "valori": [{"id": "breve", "nome": "Breve", "aiuto": "Risposte corte"}, {"id": "lungo", "nome": "Lungo"}]}


def test_manifest_del_programmatore_dichiara_le_modalita():
    m = V.leggi_manifest(V.CARTELLA_INTERNI / "codice")
    (o,) = m["opzioni_messaggio"]
    assert o["id"] == "modalita" and o["predefinito"] == "rapida"
    assert [x["id"] for x in o["valori"]] == ["rapida", "approfondita", "analisi_repo"]
    assert all(x["aiuto"] for x in o["valori"])
    # manifest e codice allineati: le due modalità di scrittura in codice.py, l'analisi in repo.py
    from verice.vestiti.codice import repo
    assert set(codice.MODALITA) | {repo.MODALITA_REPO} == {x["id"] for x in o["valori"]}


@pytest.mark.parametrize("opzioni,parola", [
    ([], "opzioni_messaggio"),
    ("modalita", "opzioni_messaggio"),
    ([OPZIONE | {"id": "Tono"}], "id"),
    ([OPZIONE | {"id": "tono\n"}], "id"),
    ([OPZIONE, OPZIONE], "ripetuta"),
    ([OPZIONE | {"valori": OPZIONE["valori"][:1]}], "valori"),
    ([OPZIONE | {"predefinito": "medio"}], "predefinito"),
    ([OPZIONE | {"valori": [OPZIONE["valori"][0], OPZIONE["valori"][0]]}], "ripetuto"),
    ([OPZIONE | {"valori": [{"id": "a", "nome": ""}, {"id": "b", "nome": "B"}], "predefinito": "a"}], "nome"),
    ([OPZIONE] * 5, "opzioni_messaggio"),
])
def test_opzioni_messaggio_non_valide(opzioni, parola):
    with pytest.raises(V.ErroreManifest, match=parola):
        V.valida_manifest(MANIFEST | {"opzioni_messaggio": opzioni}, "prova")


def test_opzioni_messaggio_solo_per_i_vestiti_chat():
    m = MANIFEST | {"tipo_input": "lavoro", "modulo": {"campi": []}, "opzioni_messaggio": [OPZIONE]}
    with pytest.raises(V.ErroreManifest, match="chat"):
        V.valida_manifest(m, "prova")


@pytest.mark.parametrize("richieste,atteso", [
    ({"tono": "lungo"}, {"tono": "lungo"}),
    ({}, {"tono": "breve"}),
    (None, {"tono": "breve"}),
    ({"tono": "urlato"}, {"tono": "breve"}),
    ({"tono": ["lungo"]}, {"tono": "breve"}),
    ({"tono": "lungo", "intruso": "x", "__class__": "y"}, {"tono": "lungo"}),
])
def test_lo_scheletro_filtra_le_opzioni_sul_manifest(richieste, atteso):
    assert V.opzioni_messaggio(MANIFEST | {"opzioni_messaggio": [OPZIONE]}, richieste) == atteso
    assert V.opzioni_messaggio(MANIFEST, richieste) == {}                  # nessuna dichiarata: niente passa


PLUGIN_ECO = '''
import json
def esegui(contesto):
    yield {"tipo": "testo", "testo": json.dumps(contesto.opzioni, sort_keys=True)}
    yield {"tipo": "fine", "avvisi": []}
'''


def _app(tmp_path, vestiti=None, docker=False):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [E4B], docker=docker,
                   rileva_hardware=lambda: {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0,
                                            "ram_libera_gib": 16.0, "gpu": [], "memoria_unificata": False,
                                            "disco_libero_gib": 100.0},
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=vestiti if vestiti is not None else V.CARTELLA_INTERNI)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


def test_api_passa_al_vestito_solo_le_opzioni_dichiarate(tmp_path):
    d = tmp_path / "vestiti" / "prova"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(MANIFEST | {"opzioni_messaggio": [OPZIONE]}), encoding="utf-8")
    (d / "plugin.py").write_text(PLUGIN_ECO, encoding="utf-8")
    c = _app(tmp_path, tmp_path / "vestiti")
    voce = next(v for v in c.get("/api/vestiti").json()["vestiti"] if v["id"] == "prova")
    assert voce["opzioni_messaggio"] == [OPZIONE]
    cid = c.post("/api/conversazioni", json={"modo": "prova"}).json()["id"]
    for corpo, atteso in (({"opzioni": {"tono": "lungo", "intruso": 1}}, {"tono": "lungo"}),
                          ({"opzioni": {"tono": "urlato"}}, {"tono": "breve"}),
                          ({}, {"tono": "breve"})):                       # payload vecchio, senza opzioni
        ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": "prova", **corpo}))
        assert json.loads(ev[-2]["testo"]) == atteso
    assert c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": "prova",
                                     "opzioni": "approfondita"}).status_code == 422


@pytest.mark.parametrize("modalita,generazioni,etichetta", [(None, 1, "Rapida"), ("rapida", 1, "Rapida"),
                                                            ("approfondita", 3, "Approfondita · 3 candidati"),
                                                            ("turbo", 1, "Rapida")])
def test_programmatore_dal_server_nelle_due_modalita(tmp_path, monkeypatch, modello, modalita, generazioni, etichetta):
    m = modello()
    esegui = esecuzione()
    monkeypatch.setattr(codice, "stato_sandbox", lambda: (True, ""))
    monkeypatch.setattr(codice, "_esegui_docker", esegui)
    c = _app(tmp_path, docker=True)
    cid = c.post("/api/conversazioni", json={"modo": "codice"}).json()["id"]
    corpo = {"conversazione": cid, "testo": "somma", "modo": "codice"}
    if modalita is not None:
        corpo["opzioni"] = {"modalita": modalita}
    ev = _eventi(c.post("/api/chat", json=corpo))
    fine = ev[-1]
    assert len(m.generazioni) == generazioni and len(m.chiamate) == generazioni + 1     # + il triage
    assert len(esegui.eseguiti) == generazioni
    assert fine["dettagli"]["etichetta"] == etichetta
    assert {a["nome"] for a in fine["artefatti"]} == {"soluzione.py", "test_soluzione.py"}
    assert [e for e in ev if e["tipo"] == "stato"][0]["testo"].startswith(etichetta + " · ")
    salvato = c.get(f"/api/conversazioni/{cid}").json()["messaggi"][-1]
    assert salvato["dettagli"]["etichetta"] == etichetta and salvato["artefatti"] == fine["artefatti"]


# ── testi senza gergo per la Modalità standard ────────────────────────────────

def test_avvisi_di_taglio_senza_gergo():
    messaggi = [{"role": "user", "content": "x " * 2000}]
    avvisi = motori.avvisi_fine(messaggi, "length", 10, 500, 4096, finestra=8192)
    assert len(avvisi) == 2 and "troncata" in avvisi[0] and "tagliata" in avvisi[1]
    for a in avvisi:
        assert not any(p in a.lower() for p in ("token", "finestra", "num_ctx", "prompt"))


GERGO = ("vram", "gib", "num_ctx", " kv", "gguf", "mista", "sandbox", "container", "token")


def test_testi_dei_vestiti_interni_senza_gergo(tmp_path):
    c = _app(tmp_path)
    for v in c.get("/api/vestiti").json()["vestiti"]:
        testi = [v["nome"], v["descrizione"], v["nota"], v["segnaposto"]]
        testi += [x.get("aiuto", "") + x["nome"] for o in v["opzioni_messaggio"] for x in o["valori"]]
        for t in testi:
            assert not any(p in (t or "").lower() for p in GERGO), (v["id"], t)
