"""Pacchetti: di base si vedono Chat, Progetti e Documenti; Sviluppo e Sicurezza si accendono dalle impostazioni.
Qui lo stato predefinito vero (nessuna fixture che accende i pacchetti). Offline: nessun modello, nessun Docker."""
import json
import os
import socket
import subprocess

import pytest
from fastapi.testclient import TestClient

from verice import motori, server
from verice import vestiti as V
from verice.artefatti import Artefatti
from verice.conversazioni import Archivio
from verice.impostazioni import Impostazioni
from verice.server import crea_app

GIB = 2 ** 30
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})
MANIFEST = {"descrizione": "un vestito di prova", "versione": "0.1.0", "fascia_minima": "T1", "richiede_docker": False,
            "tipo_input": "chat", "compito_hardware": "chat"}
OPZIONALI = {"codice": "sviluppo", "ai_pentester": "sicurezza", "vuln_scanner": "sicurezza", "pentester": "sicurezza"}
ECO = '''
def esegui(contesto):
    yield {"tipo": "testo", "testo": "eco"}
    yield {"tipo": "fine", "avvisi": []}
'''
LAVORO = '''
CHIAMATE = []
def _s(lid="l1"):
    return {"id": lid, "stato": "in corso", "finito": False, "testo_progresso": "", "progresso": None, "secondi": 0, "errore": ""}
def crea_lavoro(conversazione, testo, campi, motore, modello): CHIAMATE.append("crea"); return _s()
def aggiungi_file(lid, nome, dati): CHIAMATE.append("file"); return _s()
def avvia(lid): CHIAMATE.append("avvia"); return _s()
def stato_lavoro(lid): return _s()
def annulla(lid): return _s() | {"stato": "annullato", "finito": True}
def scarica(lid): return ("risultato", "r.md", "text/markdown")
'''


@pytest.fixture(autouse=True)
def rete_chiusa(monkeypatch):
    """Qualche prova qui passa da tutte le rotte, comprese quelle che chiamano i modelli: nessuna deve arrivare
    all'Ollama vero della macchina."""
    def rifiuta(*a, **kw):
        raise ConnectionRefusedError("rete chiusa nei test")

    monkeypatch.setattr(socket, "create_connection", rifiuta)


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0,
            "gpu": [{"nome": "NVIDIA GeForce RTX", "vram_gib": 8.0, "vram_libera_gib": 8.0, "fonte": "nvidia-smi"}],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path, **kw):
    argomenti = {"scopri_motori": lambda: [E4B], "docker": False, "rileva_hardware": _hw, "info": lambda m, n: {},
                 "rileva_kv": lambda: {"tipo": "f16"}} | kw
    return TestClient(crea_app(tmp_path / "dati", **argomenti), base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _vestito(base, vid, plugin=ECO, **cambi):
    d = base / vid
    d.mkdir(parents=True)
    m = MANIFEST | {"id": vid, "nome": vid.capitalize()} | cambi
    (d / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    (d / "plugin.py").write_text(plugin, encoding="utf-8")


def _accendi(c, pacchetto, acceso=True):
    r = c.patch("/api/impostazioni", json={f"pacchetto_{pacchetto}_attivo": acceso})
    assert r.status_code == 200, r.text


def _spento(r, nome, pacchetto):
    assert r.status_code == 409, (r.status_code, r.text)
    assert nome in r.json()["detail"] and V.PACCHETTI[pacchetto] in r.json()["detail"] and "«Pacchetti»" in r.json()["detail"]


def _conversazione(tmp_path, modo, *modi_messaggi, titolo="Vecchia"):
    a = Archivio(tmp_path / "dati")
    conv = a.nuova(modo)
    for m in modi_messaggi:
        a.aggiungi(conv["id"], "utente", "domanda", modo=m)
        a.aggiungi(conv["id"], "assistente", "risposta", modo=m, modello="gemma4:e4b")
    a.aggiorna(conv["id"], titolo=titolo)
    return conv["id"]


def _chat(c, cid, modo, testo="ciao"):
    return c.post("/api/chat", json={"conversazione": cid, "testo": testo, "modo": modo})


@pytest.fixture
def modello(monkeypatch):
    """Il modello finto; raccoglie i messaggi ricevuti."""
    visti = []

    def finto(motore, nome, messaggi, **kw):
        visti.append(messaggi)
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "motivo": "stop", "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    return visti


# ---------- manifest ----------

@pytest.mark.parametrize("valore", ["giochi", "", None, 3, ["sicurezza"], "Sviluppo"])
def test_pacchetto_sconosciuto_rifiutato(valore):
    m = MANIFEST | {"id": "prova", "nome": "Prova"}
    with pytest.raises(V.ErroreManifest, match="pacchetto"):
        V.valida_manifest(m | {"pacchetto": valore}, "prova")
    for buono in V.PACCHETTI:
        V.valida_manifest(m | {"pacchetto": buono}, "prova")


def test_pacchetti_dei_vestiti_interni():
    dichiarati = {p.parent.name: json.loads(p.read_text(encoding="utf-8"))["pacchetto"]
                  for p in V.CARTELLA_INTERNI.glob("*/manifest.json")}
    assert dichiarati == {"grc": "documenti"} | OPZIONALI


def test_interno_senza_pacchetto_scartato_esterno_visibile(tmp_path):
    _vestito(tmp_path / "interni", "dentro")
    _vestito(tmp_path / "dati" / "vestiti", "fuori")
    _vestito(tmp_path / "dati" / "vestiti", "fuori_sicurezza", pacchetto="sicurezza")
    c = _app(tmp_path, cartella_vestiti=tmp_path / "interni", vestiti_esterni=True)
    d = c.get("/api/vestiti").json()
    assert [v["id"] for v in d["vestiti"]] == ["chat", "fuori"]
    assert [x["id"] for x in d["spenti"]] == ["fuori_sicurezza"]      # se dichiara un pacchetto, ne segue l'interruttore
    assert len(d["scartati"]) == 1 and "pacchetto" in d["scartati"][0]["motivo"]


# ---------- stato predefinito ----------

def test_di_base_solo_chat_e_documenti(tmp_path):
    c = _app(tmp_path)
    d = c.get("/api/vestiti").json()
    assert [v["id"] for v in d["vestiti"]] == ["chat", "grc"]
    assert d["gruppi"] == [{"categoria": "Generale", "vestiti": ["chat"]}, {"categoria": "Compliance", "vestiti": ["grc"]}]
    assert {x["id"]: x["pacchetto"] for x in d["spenti"]} == OPZIONALI
    assert all(set(x) == {"id", "nome", "pacchetto"} and x["nome"] for x in d["spenti"])
    assert d["avviso_pacchetti"] is None                              # installazione nuova: niente da dire
    s = c.get("/api/stato").json()
    assert s["categorie"] == d["gruppi"] and s["docker_serve"] is False
    assert {x["compito"] for x in c.get("/api/hardware").json()["compiti"]} == {"chat", "rapporto"}


@pytest.mark.parametrize("vid", OPZIONALI)
def test_strumento_spento_409_su_conversazioni_messaggi_opzioni(tmp_path, modello, vid):
    c = _app(tmp_path)
    nome = next(x["nome"] for x in c.get("/api/vestiti").json()["spenti"] if x["id"] == vid)
    _spento(c.post("/api/conversazioni", json={"modo": vid}), nome, OPZIONALI[vid])
    cid = c.post("/api/conversazioni", json={"modo": "chat"}).json()["id"]
    _spento(_chat(c, cid, vid), nome, OPZIONALI[vid])
    _spento(c.get(f"/api/vestiti/{vid}/opzioni"), nome, OPZIONALI[vid])
    _spento(c.post(f"/api/vestiti/{vid}/lavori", json={"conversazione": cid, "testo": "x", "campi": {}}), nome, OPZIONALI[vid])
    assert len(c.get("/api/conversazioni").json()) == 1               # nessuna conversazione creata a metà
    assert c.get(f"/api/conversazioni/{cid}").json()["messaggi"] == [] and modello == []


def test_alias_di_uno_strumento_spento_non_aggira_il_blocco(tmp_path):
    _vestito(tmp_path / "v", "nuovo", pacchetto="sviluppo", alias=["vecchio"])
    c = _app(tmp_path, cartella_vestiti=tmp_path / "v")
    _spento(c.post("/api/conversazioni", json={"modo": "vecchio"}), "Nuovo", "sviluppo")


def test_motori_di_sicurezza_e_revisione_degli_ambigui_409(tmp_path):
    c = _app(tmp_path)
    _accendi(c, "sicurezza")
    assert c.get("/api/sicurezza/motori").status_code == 200          # ora la risposta è in cache
    _accendi(c, "sicurezza", False)
    _spento(c.get("/api/sicurezza/motori"), "Vulnerability Scanner", "sicurezza")
    cid = _conversazione(tmp_path, "ai_pentester", "ai_pentester")
    _spento(c.post("/api/ai_pentester/rivedi_ambigui", json={"conversazione": cid, "artefatto": "a" * 32}),
            "AI Pentester", "sicurezza")


def test_lavori_di_uno_strumento_spento_si_leggono_ma_non_partono(tmp_path):
    _vestito(tmp_path / "v", "lungo", LAVORO, pacchetto="sicurezza", tipo_input="lavoro")
    c = _app(tmp_path, cartella_vestiti=tmp_path / "v")
    chiamate = c.app.state.registro.vestiti["lungo"].istanza.CHIAMATE
    cid = c.post("/api/conversazioni", json={"modo": "chat"}).json()["id"]
    base, corpo = "/api/vestiti/lungo/lavori", {"conversazione": cid, "testo": "x", "campi": {}}

    def scritture():
        return [c.post(base, json=corpo), c.put(f"{base}/l1/file?nome=a.txt", content=b"x"), c.post(f"{base}/l1/avvia")]

    for r in scritture():
        _spento(r, "Lungo", "sicurezza")
    assert chiamate == []
    assert c.get(f"{base}/l1").status_code == 200
    assert c.post(f"{base}/l1/annulla").json()["stato"] == "annullato"
    assert c.get(f"{base}/l1/scarica").text == "risultato"
    _accendi(c, "sicurezza")
    assert [r.status_code for r in scritture()] == [200, 200, 200] and chiamate == ["crea", "file", "avvia"]


# ---------- conversazioni salvate ----------

def test_conversazione_nata_con_uno_strumento_spento_si_legge_e_non_continua(tmp_path, modello):
    cid = _conversazione(tmp_path, "vuln_scanner", "vuln_scanner")
    art = Artefatti(tmp_path / "dati").salva(cid, [{"nome": "r.md", "contenuto": "rapporto", "mime": "text/markdown"}])[0][0]
    c = _app(tmp_path)
    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["modo"] == "vuln_scanner" and len(conv["messaggi"]) == 2       # il nome vero, non «chat»
    for modo in ("vuln_scanner", "chat"):                                      # nemmeno passando dalla Chat
        _spento(_chat(c, cid, modo), "Vulnerability Scanner", "sicurezza")
    _spento(c.post("/api/vestiti/grc/lavori", json={"conversazione": cid, "testo": "x", "campi": {}}),
            "Vulnerability Scanner", "sicurezza")
    assert modello == [] and len(c.get(f"/api/conversazioni/{cid}").json()["messaggi"]) == 2
    # Rinominare, spostare, scaricare ed eliminare funzionano sempre.
    pid = c.post("/api/progetti", json={"nome": "P"}).json()["id"]
    r = c.patch(f"/api/conversazioni/{cid}", json={"titolo": "Nuovo nome", "progetto_id": pid})
    assert r.status_code == 200 and (r.json()["titolo"], r.json()["progetto_id"]) == ("Nuovo nome", pid)
    assert c.get(f"/api/artefatti/{cid}/{art['id']}").text == "rapporto"
    assert c.delete(f"/api/conversazioni/{cid}").status_code == 200


def test_conversazione_di_chat_con_messaggi_di_uno_strumento_spento_continua_in_chat(tmp_path, modello):
    cid = _conversazione(tmp_path, "chat", "chat", "ai_pentester")
    art = Artefatti(tmp_path / "dati").salva(cid, [{"nome": "r.json", "contenuto": "{}", "mime": "application/json"}])[0][0]
    c = _app(tmp_path)
    assert c.get(f"/api/conversazioni/{cid}").json()["modo"] == "chat"
    assert _chat(c, cid, "chat").status_code == 200 and len(modello) == 1
    assert len(c.get(f"/api/conversazioni/{cid}").json()["messaggi"]) == 6
    # Ma quei messaggi non si rifanno, un messaggio alla volta.
    _spento(_chat(c, cid, "ai_pentester"), "AI Pentester", "sicurezza")
    _spento(c.post("/api/ai_pentester/rivedi_ambigui", json={"conversazione": cid, "artefatto": art["id"]}),
            "AI Pentester", "sicurezza")
    assert c.get(f"/api/artefatti/{cid}/{art['id']}").text == "{}"
    assert c.patch(f"/api/conversazioni/{cid}", json={"titolo": "Altro"}).status_code == 200
    assert c.delete(f"/api/conversazioni/{cid}").status_code == 200


# ---------- interruttori ----------

def test_accendere_e_spegnere_vale_subito_senza_riavvio(tmp_path):
    c = _app(tmp_path)

    def visibili():
        return [v["id"] for v in c.get("/api/vestiti").json()["vestiti"]]

    _accendi(c, "sviluppo")
    assert visibili() == ["chat", "codice", "grc"]
    assert c.post("/api/conversazioni", json={"modo": "codice"}).json()["modo"] == "codice"
    assert "Sviluppo" in [g["categoria"] for g in c.get("/api/stato").json()["categorie"]]
    assert "codice" in {x["compito"] for x in c.get("/api/hardware").json()["compiti"]}
    _accendi(c, "sicurezza")
    assert visibili() == ["chat", "codice", "grc", "ai_pentester", "vuln_scanner", "pentester"]
    assert c.get("/api/vestiti").json()["spenti"] == []
    _accendi(c, "sviluppo", False)
    assert "codice" not in visibili()
    _spento(c.post("/api/conversazioni", json={"modo": "codice"}), "Programmatore", "sviluppo")
    assert Impostazioni(tmp_path / "dati").pacchetto_attivo("sicurezza")      # resta anche dopo un riavvio


def test_impostazioni_dei_pacchetti_solo_vero_o_falso(tmp_path):
    c = _app(tmp_path)
    assert c.patch("/api/impostazioni", json={"pacchetto_sviluppo_attivo": "true"}).status_code == 400
    assert c.patch("/api/impostazioni", json={"pacchetto_giochi_attivo": True}).status_code == 400
    assert c.get("/api/impostazioni").json()["pacchetto_sviluppo_attivo"] is False
    (tmp_path / "dati" / "impostazioni.json").write_text('{"pacchetto_sicurezza_attivo": 1}', encoding="utf-8")
    assert [v["id"] for v in c.get("/api/vestiti").json()["vestiti"]] == ["chat", "grc"]


# ---------- Docker ----------

@pytest.fixture
def comandi_docker(monkeypatch):
    """Ogni comando docker lanciato dal processo, da qualunque modulo."""
    visti = []
    vero = subprocess.run

    def spia(comando, *a, **kw):
        if "docker" in os.path.basename(str(comando[0])).lower():
            visti.append(list(comando))
            return subprocess.CompletedProcess(comando, 1, "", "")
        return vero(comando, *a, **kw)

    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))            # crea_app può aggiungerci la cartella di docker
    monkeypatch.setattr(server.hardware, "trova_docker", lambda *a, **k: "docker")
    monkeypatch.setattr(subprocess, "run", spia)
    return visti


def test_nessuna_rotta_chiama_docker_con_sviluppo_spento(tmp_path, modello, comandi_docker):
    c = _app(tmp_path, docker=None)
    _accendi(c, "sicurezza")                                          # nemmeno gli strumenti di sicurezza lo usano
    cid = c.post("/api/conversazioni", json={"modo": "chat"}).json()["id"]
    valori = {"cid": cid, "vid": "grc", "lid": "x", "aid": "a" * 32, "pid": "b" * 32, "mid": "iso_27005", "gid": "x", "nome": "verice.js"}
    rotte = [r for r in _tutte_le_rotte(c.app) if r.path.startswith(("/api/", "/static/")) or r.path == "/"]
    assert len(rotte) > 40
    for r in rotte:
        for metodo in r.methods - {"HEAD", "OPTIONS"}:
            if metodo == "GET":
                c.get(r.path.format(**valori))
            elif metodo == "POST" and "scarica" not in r.path and "sessione" not in r.path:
                c.post(r.path.format(**valori), json={})
    assert _chat(c, cid, "chat").status_code == 200
    assert _chat(c, cid, "pentester", "ciao").status_code == 200
    assert comandi_docker == []
    s = c.get("/api/stato").json()
    assert (s["docker"], s["docker_serve"]) == (False, False)
    _accendi(c, "sviluppo")                                           # controprova: la spia vede davvero le chiamate
    assert c.get("/api/stato").json()["docker_serve"] is True and comandi_docker


def _tutte_le_rotte(app):
    from fastapi.routing import APIRoute
    fuori, pila = [], list(app.routes)
    while pila:
        r = pila.pop()
        if isinstance(r, APIRoute):
            fuori.append(r)
        else:
            pila += list(getattr(r, "routes", None) or getattr(getattr(r, "original_router", None), "routes", None) or [])
    return fuori


def test_un_vestito_esterno_che_usa_docker_lo_fa_controllare(tmp_path, comandi_docker):
    _vestito(tmp_path / "dati" / "vestiti", "fuori", richiede_docker=True)
    c = _app(tmp_path, docker=None, vestiti_esterni=True)
    assert c.get("/api/stato").json()["docker_serve"] is True and comandi_docker


# ---------- avviso di passaggio dalla v0.1 ----------

@pytest.mark.parametrize("modo,messaggi,pacchetti", [
    ("codice", ["codice"], ["sviluppo"]),
    ("pentester", ["pentester"], ["sicurezza"]),
    ("chat", ["chat", "vuln_scanner"], ["sicurezza"]),                # nata in Chat, con messaggi dello Scanner
    ("codice", ["vuln_scanner"], ["sviluppo", "sicurezza"]),
])
def test_avviso_a_chi_ha_conversazioni_di_strumenti_spenti(tmp_path, modo, messaggi, pacchetti):
    _conversazione(tmp_path, "chat", "chat")
    _conversazione(tmp_path, "grc", "grc")
    _conversazione(tmp_path, modo, *messaggi)
    c = _app(tmp_path)
    assert c.get("/api/vestiti").json()["avviso_pacchetti"] == {"pacchetti": pacchetti, "conversazioni": 1}
    assert c.get("/api/vestiti").json()["avviso_pacchetti"]           # finché l'utente non risponde
    assert c.patch("/api/impostazioni", json={"avviso_pacchetti_visto": True}).status_code == 200
    assert c.get("/api/vestiti").json()["avviso_pacchetti"] is None
    assert _app(tmp_path).get("/api/vestiti").json()["avviso_pacchetti"] is None       # nemmeno dopo un riavvio


def test_nessun_avviso_senza_conversazioni_di_strumenti_spenti(tmp_path):
    _conversazione(tmp_path, "chat", "chat")
    _conversazione(tmp_path, "grc", "grc")
    assert _app(tmp_path).get("/api/vestiti").json()["avviso_pacchetti"] is None


def test_chi_spegne_un_pacchetto_a_mano_non_riceve_l_avviso(tmp_path):
    c = _app(tmp_path)
    _accendi(c, "sviluppo")
    c.post("/api/conversazioni", json={"modo": "codice"})
    _accendi(c, "sviluppo", False)
    assert c.get("/api/vestiti").json()["avviso_pacchetti"] is None


def test_avviso_regge_un_archivio_ritoccato_a_mano(tmp_path):
    cid = _conversazione(tmp_path, "chat", "chat")
    p = tmp_path / "dati" / "conversazioni" / f"{cid}.json"
    conv = json.loads(p.read_text(encoding="utf-8"))
    conv["modo"], conv["messaggi"] = ["x"], [{"modo": {"a": 1}}, 3, {"modo": "codice"}]
    p.write_text(json.dumps(conv), encoding="utf-8")
    assert _app(tmp_path).get("/api/vestiti").json()["avviso_pacchetti"]["pacchetti"] == ["sviluppo"]
