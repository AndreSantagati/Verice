"""Blocco 3: artefatti scaricabili gestiti dallo scheletro (src/verice/artefatti.py), con il
Programmatore che emette soluzione.py e test_soluzione.py. Offline: modello finto, niente Docker."""
import json

import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice import vestiti as V
from verice.artefatti import MAX_ARTEFATTI, MAX_BYTE_ARTEFATTO, Artefatti, ErroreArtefatto, nome_sicuro
from verice.server import crea_app
from verice.vestiti.codice import codice
from verice.vestiti.codice import plugin as plugin_codice

GIB = 2 ** 30
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})
CID = "a" * 32


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path, vestiti=None):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [E4B], docker=False, rileva_hardware=_hw,
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=vestiti if vestiti is not None else V.CARTELLA_INTERNI)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"}), app


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── nomi ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("nome,atteso", [
    ("soluzione.py", "soluzione.py"),
    ("../../etc/passwd.txt", "passwd.txt"),
    ("C:\\Windows\\system32\\note.md", "note.md"),
    ("dati finali (v2).csv", "dati_finali__v2_.csv"),
    (".nascosto.txt", "nascosto.txt"),
    ("CON.txt", "_CON.txt"),
    ("nul.json", "_nul.json"),
    ("rapporto.MD", "rapporto.MD"),
])
def test_nomi_ripuliti(nome, atteso):
    assert nome_sicuro(nome) == atteso


@pytest.mark.parametrize("nome", ["", "   ", None, 3, "pagina.html", "virus.exe", "senza_estensione", "..py",
                                  "x" * 120 + ".txt", "archivio.tar.gz", "/", "../"])
def test_nomi_rifiutati(nome):
    with pytest.raises(ErroreArtefatto):
        nome_sicuro(nome)


# ── archivio degli artefatti ──────────────────────────────────────────────────

def test_salva_trova_elimina(tmp_path):
    a = Artefatti(tmp_path)
    rif, avvisi = a.salva(CID, [{"nome": "s.py", "contenuto": "print('è')\n", "mime": "text/html"}])
    assert avvisi == [] and len(rif) == 1
    r = rif[0]
    assert set(r) == {"id", "nome", "dimensione", "mime"}
    assert r["nome"] == "s.py" and r["dimensione"] == len("print('è')\n".encode()) and r["mime"].startswith("text/x-python")
    percorso, nome, mime = a.trova(CID, r["id"])
    assert percorso.read_text(encoding="utf-8") == "print('è')\n" and nome == "s.py"
    assert percorso.parent == (tmp_path / "artefatti" / CID / r["id"]).resolve()
    assert not list((tmp_path / "artefatti" / CID / r["id"]).glob("*.tmp"))
    a.elimina_conversazione(CID)
    assert not (tmp_path / "artefatti" / CID).exists()
    with pytest.raises(KeyError):
        a.trova(CID, r["id"])


def test_limiti_e_voci_non_valide(tmp_path):
    a = Artefatti(tmp_path)
    elenco = [{"nome": "grande.txt", "contenuto": "x" * (MAX_BYTE_ARTEFATTO + 1)},
              {"nome": "pagina.html", "contenuto": "<script>"},
              {"nome": "ok.md", "contenuto": "# ok"},
              {"nome": "binario.txt", "contenuto": b"\x00"},
              "non un oggetto"]
    rif, avvisi = a.salva(CID, elenco)
    assert [r["nome"] for r in rif] == ["ok.md"] and len(avvisi) == 4
    rif, avvisi = a.salva(CID, [{"nome": f"f{i}.txt", "contenuto": "x"} for i in range(MAX_ARTEFATTI + 5)])
    assert len(rif) == MAX_ARTEFATTI and "primi" in avvisi[0]
    assert a.salva(CID, "non una lista") == ([], ["Il vestito ha prodotto artefatti in un formato non valido: ignorati."])


@pytest.mark.parametrize("cid,aid", [("../" + "a" * 29, "b" * 32), ("a" * 32, "../../etc"), ("A" * 32, "b" * 32),
                                     ("a" * 32 + "\n", "b" * 32), ("a" * 31, "b" * 32), ("a" * 32, "b" * 32)])
def test_id_non_validi_o_inesistenti(tmp_path, cid, aid):
    a = Artefatti(tmp_path)
    with pytest.raises(KeyError):
        a.trova(cid, aid)


def test_id_conversazione_non_valido_non_tocca_il_disco(tmp_path):
    a = Artefatti(tmp_path)
    for cid in ("..", "../fuori", "a" * 32 + "\n"):
        with pytest.raises(KeyError):
            a.salva(cid, [{"nome": "x.txt", "contenuto": "x"}])
        with pytest.raises(KeyError):
            a.elimina_conversazione(cid)
    assert list((tmp_path / "artefatti").iterdir()) == []


# ── scheletro: un vestito qualsiasi produce file, la pagina li scarica ────────

PLUGIN_FILE = '''
def esegui(contesto):
    yield {"tipo": "testo", "testo": "ecco i file"}
    yield {"tipo": "fine", "avvisi": [], "artefatti": [
        {"nome": "tabella.csv", "contenuto": "a,b\\n1,2\\n", "mime": "text/csv"},
        {"nome": "../../evil.html", "contenuto": "<script>alert(1)</script>"}]}
'''


def _vestito_file(tmp_path):
    d = tmp_path / "vestiti" / "file"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({
        "id": "file", "nome": "File", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
        "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat"}), encoding="utf-8")
    (d / "plugin.py").write_text(PLUGIN_FILE, encoding="utf-8")
    return tmp_path / "vestiti"


def test_artefatti_di_un_vestito_salvati_e_scaricabili(tmp_path):
    c, _ = _app(tmp_path, _vestito_file(tmp_path))
    cid = c.post("/api/conversazioni", json={"modo": "file"}).json()["id"]
    fine = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": "file"}))[-1]
    assert [a["nome"] for a in fine["artefatti"]] == ["tabella.csv"]
    assert all("contenuto" not in a for a in fine["artefatti"])
    assert any("evil.html" in x for x in fine["avvisi"])                  # scartato con avviso
    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["messaggi"][-1]["artefatti"] == fine["artefatti"]
    assert "a,b" not in json.dumps(conv)                                   # il contenuto non è nell'archivio
    aid = fine["artefatti"][0]["id"]
    r = c.get(f"/api/artefatti/{cid}/{aid}")
    assert r.status_code == 200 and r.text == "a,b\n1,2\n"
    assert r.headers["content-disposition"] == 'attachment; filename="tabella.csv"'
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["content-type"].startswith("text/csv")
    assert c.get(f"/api/artefatti/{cid}/{aid}", headers={"X-Verice": ""}).status_code == 403
    assert c.delete(f"/api/conversazioni/{cid}").json() == {"ok": True}
    assert c.get(f"/api/artefatti/{cid}/{aid}").status_code == 404
    assert not (tmp_path / "dati" / "artefatti" / cid).exists()


@pytest.mark.parametrize("percorso", ["/api/artefatti/..%2F..%2Fconversazioni/" + "a" * 32,
                                      "/api/artefatti/" + "a" * 32 + "/..%2F..%2F..%2Fconversazioni",
                                      "/api/artefatti/" + "A" * 32 + "/" + "b" * 32,
                                      "/api/artefatti/" + "a" * 32 + "/" + "b" * 32])
def test_download_rifiuta_id_non_validi(tmp_path, percorso):
    c, _ = _app(tmp_path)
    assert c.get(percorso).status_code == 404


def test_la_chat_dello_scheletro_non_produce_artefatti(tmp_path, monkeypatch):
    from verice import server

    def finto(*a, **k):
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "avvisi": [], "artefatti": [{"nome": "x.txt", "contenuto": "x"}]}
    monkeypatch.setattr(server, "chat_stream", finto)
    c, _ = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x"}))
    assert not (tmp_path / "dati" / "artefatti" / cid).exists()


# ── Programmatore ─────────────────────────────────────────────────────────────

RISPOSTA = """Ecco.

```python file=soluzione.py
def somma(a, b):
    return a + b
```

```python file=test_soluzione.py
import unittest
from soluzione import *
class T(unittest.TestCase):
    def test_a(self):
        self.assertEqual(somma(1, 2), 3)
```
"""


def test_codice_emette_soluzione_e_test(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (RISPOSTA, {"motivo": "stop"}))
    fine = list(codice.risolvi(None, "m", "somma", docker=False, triage=False))[-1]
    assert [(a["nome"], a["mime"]) for a in fine["artefatti"]] == [("soluzione.py", "text/x-python"),
                                                                   ("test_soluzione.py", "text/x-python")]
    assert "return a + b" in fine["artefatti"][0]["contenuto"] and "assertEqual" in fine["artefatti"][1]["contenuto"]


def test_codice_verificato_emette_i_file_del_migliore(monkeypatch):
    risposte = iter([RISPOSTA.replace("return a + b", f"return a + b  # C{i} ") for i in (1, 2, 3)])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))

    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("# C")[1].split()[0])
        return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "passato" if i == 2 else "fallito"}
                                                for m in moduli}}
    fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False,
                               modalita="approfondita"))[-1]
    assert fine["dettagli"]["scelto"] == 2 and "# C2" in fine["artefatti"][0]["contenuto"]


def test_codice_senza_soluzione_valida_non_emette_file(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: ("non so", {"motivo": "stop"}))
    fine = list(codice.risolvi(None, "m", "somma", docker=False, triage=False))[-1]
    assert "artefatti" not in fine or not fine["artefatti"]
    assert codice.artefatti_di(codice.Candidato(1, "x", None)) == []


def test_plugin_codice_passa_gli_artefatti_allo_scheletro(monkeypatch):
    def finto(*a, **kw):
        yield {"tipo": "risultato", "testo": "ok", "dettagli": {}, "artefatti": [{"nome": "soluzione.py", "contenuto": "x"}]}
    monkeypatch.setattr(plugin_codice.codice, "risolvi", finto)
    ev = list(plugin_codice.Programmatore().esegui(V.Contesto("c", "somma", [], E4B, "m", 4096)))
    assert ev[-1]["artefatti"] == [{"nome": "soluzione.py", "contenuto": "x"}]


@pytest.mark.usefixtures("pacchetti_attivi")
def test_programmatore_dal_server_fino_al_download(tmp_path, monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (RISPOSTA, {"motivo": "stop"}))
    c, _ = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={"modo": "codice"}).json()["id"]
    fine = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "somma", "modo": "codice"}))[-1]
    nomi = {a["nome"]: a["id"] for a in fine["artefatti"]}
    assert set(nomi) == {"soluzione.py", "test_soluzione.py"}
    r = c.get(f"/api/artefatti/{cid}/{nomi['soluzione.py']}")
    assert r.status_code == 200 and "def somma" in r.text
    assert r.headers["content-disposition"] == 'attachment; filename="soluzione.py"'
