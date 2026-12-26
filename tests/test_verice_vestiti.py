"""Vestiti di Verice (src/verice/vestiti/__init__.py): manifest, caricamento, isolamento
degli errori, filtro per fascia, scelta automatica del modello e scheletro del server.
Offline: nessun server di modelli, nessun Docker, hardware finto."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from verice import hardware, motori
from verice import vestiti as V
from verice.conversazioni import Archivio
from verice.server import crea_app

GIB = 2 ** 30
MANIFEST = {"id": "prova", "nome": "Prova", "descrizione": "un vestito di prova", "versione": "0.1.0",
            "fascia_minima": "T1", "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat"}
PLUGIN_ECO = '''
def esegui(contesto):
    yield {"tipo": "stato", "testo": "penso"}
    yield {"tipo": "sconosciuto", "segreto": 1}
    yield {"tipo": "testo", "testo": "eco: " + contesto.testo + " / " + contesto.modello}
    yield {"tipo": "fine", "avvisi": []}
'''


def _vestito(base, vid="prova", plugin=PLUGIN_ECO, manifest=None, file=None, **extra):
    d = base / vid
    d.mkdir(parents=True)
    m = manifest if manifest is not None else MANIFEST | {"id": vid} | extra
    (d / "manifest.json").write_text(m if isinstance(m, str) else json.dumps(m), encoding="utf-8")
    if plugin is not None:
        (d / "plugin.py").write_text(plugin, encoding="utf-8")
    for nome, testo in (file or {}).items():
        (d / nome).write_text(testo, encoding="utf-8")
    return d


def _hw(ram=32.0, vram=None):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": False, "disco_libero_gib": 100.0}


E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})


def _app(tmp_path, vestiti=None, hw=None, motori_trovati=(E4B,), docker=False, **kw):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_trovati), docker=docker,
                   rileva_hardware=lambda: hw or _hw(32, 8), info=lambda m, n: {},
                   cartella_vestiti=vestiti if vestiti is not None else V.CARTELLA_INTERNI, **kw)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── manifest ──────────────────────────────────────────────────────────────────

def test_manifest_valido_passa_e_le_chiavi_sconosciute_si_ignorano():
    m = MANIFEST | {"futuro": {"qualsiasi": 1}}
    assert V.valida_manifest(m, "prova") is m


@pytest.mark.parametrize("modifica,parola", [
    ({"id": "Prova"}, "id"), ({"id": "../x"}, "id"), ({"id": "altro"}, "cartella"),
    ({"nome": ""}, "nome"), ({"nome": "x" * 41}, "nome"), ({"versione": "1.0"}, "versione"),
    ({"fascia_minima": "T9"}, "fascia_minima"), ({"richiede_docker": "no"}, "richiede_docker"),
    ({"tipo_input": "voce"}, "tipo_input"), ({"compito_hardware": "Volare!"}, "compito_hardware"), ({"compito_hardware": 3}, "compito_hardware"),
    ({"modello_secondario": "volare"}, "modello_secondario"),
    ({"ordine": True}, "ordine"), ({"alias": ["Ok", 3]}, "alias"),
    ({"tipo_input": "lavoro", "modulo": {"campi": [{"id": "a", "etichetta": "A", "tipo": "data"}]}}, "tipo"),
    ({"tipo_input": "lavoro", "modulo": {"campi": [{"id": "a", "etichetta": "A"}, {"id": "a", "etichetta": "B"}]}},
     "ripetuto"),
])
def test_manifest_non_validi_si_rifiutano_con_il_motivo(modifica, parola):
    with pytest.raises(V.ErroreManifest, match=parola):
        V.valida_manifest(MANIFEST | modifica, "prova")


@pytest.mark.parametrize("chiave", ["id", "nome", "descrizione", "versione", "fascia_minima", "richiede_docker",
                                    "tipo_input", "compito_hardware"])
def test_manifest_senza_un_campo_obbligatorio(chiave):
    with pytest.raises(V.ErroreManifest):
        V.valida_manifest({k: v for k, v in MANIFEST.items() if k != chiave}, "prova")


def test_chat_e_riservato_allo_scheletro():
    with pytest.raises(V.ErroreManifest, match="riservato"):
        V.valida_manifest(MANIFEST | {"id": "chat"}, "chat")


def test_compiti_del_manifest_sono_quelli_di_hardware():
    assert set(V.COMPITI) == set(hardware.PREFERENZE)


# ── caricamento e isolamento ──────────────────────────────────────────────────

def test_i_vestiti_interni_si_caricano_tutti(tmp_path):
    r = V.carica(ambiente_app=lambda vid: V.AmbienteApp(tmp_path, Archivio(tmp_path)))
    assert r.scartati == []
    assert list(r.vestiti) == ["codice", "grc", "ai_pentester", "vuln_scanner", "pentester"]          # «ordine» dei manifest
    assert r.alias() == {"rapporto": "grc"}
    assert {v.origine for v in r.vestiti.values()} == {"interno"}


def test_un_vestito_rotto_non_ferma_gli_altri(tmp_path):
    base = tmp_path / "v"
    _vestito(base, "buono")
    _vestito(base, "manifest_rotto", manifest="{ non è json")
    _vestito(base, "manifest_invalido", fascia_minima="T7")
    _vestito(base, "senza_plugin", plugin=None)
    _vestito(base, "import_rotto", plugin="raise RuntimeError('esploso all import')")
    _vestito(base, "esce", plugin="import sys\nsys.exit(3)")
    _vestito(base, "init_rotto", plugin="def inizializza(a):\n    raise ValueError('niente')\ndef esegui(c):\n    yield {}")
    _vestito(base, "senza_esegui", plugin="X = 1")
    _vestito(base, "lavoro_monco", tipo_input="lavoro", plugin="def crea_lavoro(*a): pass")
    (base / "__pycache__").mkdir()
    r = V.carica(base)
    assert list(r.vestiti) == ["buono"]
    motivi = {s["cartella"].replace("\\", "/").rsplit("/", 1)[-1]: s["motivo"] for s in r.scartati}
    assert set(motivi) == {"manifest_rotto", "manifest_invalido", "senza_plugin", "import_rotto", "esce",
                           "init_rotto", "senza_esegui", "lavoro_monco"}
    assert "JSON" in motivi["manifest_rotto"] and "fascia_minima" in motivi["manifest_invalido"]
    assert "esploso all import" in motivi["import_rotto"] and "SystemExit" in motivi["esce"]
    assert "esegui" in motivi["senza_esegui"] and "avvia" in motivi["lavoro_monco"]


def test_plugin_puo_importare_i_moduli_accanto(tmp_path):
    base = tmp_path / "v"
    _vestito(base, plugin="from . import aiuto\ndef esegui(c):\n    yield {'tipo': 'testo', 'testo': aiuto.X}",
             file={"aiuto.py": "X = 'dal modulo accanto'"})
    v = V.carica(base).vestiti["prova"]
    assert list(v.istanza.esegui(None)) == [{"tipo": "testo", "testo": "dal modulo accanto"}]


def test_inizializza_riceve_il_suo_ambiente_e_diventa_l_istanza(tmp_path):
    base = tmp_path / "v"
    _vestito(base, plugin="class I:\n    def __init__(s, a): s.a = a\n    def esegui(s, c): yield {}\n"
                          "def inizializza(a):\n    return I(a)")
    r = V.carica(base, ambiente_app=lambda vid: V.AmbienteApp(tmp_path, None, {"di": vid}))
    assert r.vestiti["prova"].istanza.a.opzioni == {"di": "prova"}


def test_vestiti_esterni_solo_con_consenso_esplicito(tmp_path, monkeypatch):
    interni, esterni = tmp_path / "i", tmp_path / "e"
    _vestito(interni, "prova")
    _vestito(esterni, "scaricato")
    _vestito(esterni, "prova")                                        # stesso id di un interno
    monkeypatch.delenv(V.VARIABILE_ESTERNI, raising=False)
    r = V.carica(interni, esterni)
    assert list(r.vestiti) == ["prova"] and all(V.VARIABILE_ESTERNI in s["motivo"] for s in r.scartati)
    monkeypatch.setenv(V.VARIABILE_ESTERNI, "1")
    r = V.carica(interni, esterni)
    assert set(r.vestiti) == {"prova", "scaricato"} and r.vestiti["scaricato"].origine == "esterno"
    assert r.vestiti["prova"].origine == "interno"                     # l'esterno non sostituisce l'interno
    assert [s["motivo"] for s in r.scartati] == ["id «prova» già usato da un altro vestito"]


def test_cartella_dei_vestiti_assente_non_e_un_errore(tmp_path):
    r = V.carica(tmp_path / "non_esiste", tmp_path / "neanche")
    assert r.vestiti == {} and r.scartati == []


# ── disponibilità: fascia, Docker, stato() del plugin ────────────────────────

@pytest.mark.parametrize("fascia,minima,atteso", [
    ("T0", "T1", "sotto_fascia"), ("T1", "T1", "pronto"), ("T1", "T2", "sotto_fascia"),
    ("T3", "T2", "pronto"), ("T2", "T3", "sotto_fascia"), (None, "T3", "pronto")])
def test_filtro_per_fascia(fascia, minima, atteso):
    d = V.disponibilita(MANIFEST | {"fascia_minima": minima}, fascia, docker=True)
    assert d["stato"] == atteso
    if atteso == "sotto_fascia":
        assert minima in d["motivo"] and fascia in d["motivo"]


def test_docker_mancante_blocca_e_vince_sulla_fascia():
    d = V.disponibilita(MANIFEST | {"richiede_docker": True, "fascia_minima": "T3"}, "T1", docker=False)
    assert d["stato"] == "bloccato" and "Docker" in d["motivo"] and "T3" in d["motivo"]
    assert V.disponibilita(MANIFEST | {"richiede_docker": True}, "T1", docker=True)["stato"] == "pronto"


def _con_stato(tmp_path, corpo, **extra):
    base = tmp_path / "v"
    _vestito(base, plugin=PLUGIN_ECO + "\ndef stato(ambiente):\n" + corpo, **extra)
    return V.carica(base).vestiti["prova"]


def test_stato_del_plugin_sostituisce_il_controllo_docker_ma_non_la_fascia(tmp_path):
    v = _con_stato(tmp_path, "    return {'stato': 'limitato', 'motivo': 'senza verifica'}",
                   richiede_docker=True, fascia_minima="T2")
    assert V.stato_vestito(v, {"docker": False, "fascia": "T2"}) == {"stato": "limitato", "motivo": "senza verifica"}
    s = V.stato_vestito(v, {"docker": False, "fascia": "T1"})
    assert s["stato"] == "sotto_fascia" and "senza verifica" in s["motivo"] and "T2" in s["motivo"]


@pytest.mark.parametrize("corpo", ["    raise OSError('sonda rotta')", "    return 'ok'", "    return {'stato': 'boh'}"])
def test_stato_rotto_del_plugin_blocca_senza_eccezioni(tmp_path, corpo):
    s = V.stato_vestito(_con_stato(tmp_path, corpo), {"docker": True, "fascia": "T3"})
    assert s["stato"] == "bloccato" and s["motivo"]


# ── modello automatico ───────────────────────────────────────────────────────

def test_modello_per_compito_e_i_suoi_ripieghi():
    hw = _hw(32, 8)
    c = hardware.consiglia(hw, [{"nome": "gemma4:e4b", "dimensione": int(8.9 * GIB)}])
    assert hardware.modello_per_compito(c, "codice")["nome"] == "gemma4:e4b"
    # Fuori dalle preferenze: il più grande che gira, dichiarato non misurato.
    c = hardware.consiglia(hw, [{"nome": "piccolo:1b", "dimensione": GIB}, {"nome": "medio:7b", "dimensione": 5 * GIB}])
    scelta = hardware.modello_per_compito(c, "chat")
    assert scelta["nome"] == "medio:7b" and not scelta["misurato"] and "Non misurato" in scelta["nota"]
    # LM Studio: dimensione ignota.
    c = hardware.consiglia(hw, [{"nome": "google/gemma-4", "dimensione": None}])
    assert hardware.modello_per_compito(c, "chat")["dove"] == "sconosciuto"
    # Varianti dello stesso modello (Ollama le elenca prima): vince il tag base. Misurato il 7/12
    # sul PC: senza questa regola la Modalità standard sceglieva gemma4:26b-a4b-it-qat-t2.
    varianti = [{"nome": "gemma4:26b-a4b-it-qat-t2", "dimensione": int(17 * GIB)},
                {"nome": "gemma4:26b-a4b-it-qat", "dimensione": int(17 * GIB)}]
    assert hardware.modello_per_compito(hardware.consiglia(_hw(64, 16), varianti), "chat")["nome"] == \
        "gemma4:26b-a4b-it-qat"
    # Fra più modelli, mai uno che non entra.
    c = hardware.consiglia(_hw(8), [{"nome": "enorme:70b", "dimensione": 40 * GIB},
                                    {"nome": "gigante:120b", "dimensione": 70 * GIB}])
    assert hardware.modello_per_compito(c, "chat") is None
    # Ma se è l'unico installato si usa comunque, avvisando (richiesta dell'autore, 8/12).
    c = hardware.consiglia(_hw(8), [{"nome": "enorme:70b", "dimensione": 40 * GIB}])
    unico = hardware.modello_per_compito(c, "chat")
    assert unico["nome"] == "enorme:70b" and unico["dove"] == "non_entra" and "unico" in unico["nota"]


# ── scheletro del server ─────────────────────────────────────────────────────

@pytest.mark.usefixtures("pacchetti_attivi")
def test_api_vestiti_elenca_chat_e_vestiti_interni_con_stato_e_modello(tmp_path):
    d = _app(tmp_path).get("/api/vestiti").json()
    per = {v["id"]: v for v in d["vestiti"]}
    assert list(per) == ["chat", "codice", "grc", "ai_pentester", "vuln_scanner", "pentester"]
    assert d["gruppi"] == [
        {"categoria": "Generale", "vestiti": ["chat"]},
        {"categoria": "Sviluppo", "vestiti": ["codice"]},
        {"categoria": "Compliance", "vestiti": ["grc"]},
        {"categoria": "Cybersecurity", "vestiti": ["ai_pentester", "vuln_scanner", "pentester"]},
    ]
    assert per["codice"]["stato"] == "limitato" and "Docker" in per["codice"]["motivo"]     # Docker spento
    assert per["grc"]["tipo_input"] == "lavoro" and per["grc"]["modulo"]["campi"][0]["id"] == "sistema"
    assert all(v["modello_auto"]["nome"] == "gemma4:e4b" for v in d["vestiti"])
    assert d["fascia"]["codice"] == "T2" and d["scartati"] == [] and d["alias"] == {"rapporto": "grc"}
    for v in d["vestiti"]:
        assert "istanza" not in v and "cartella" not in v                  # niente oggetti né percorsi


def test_chat_in_modalita_standard_sceglie_il_modello_sul_server(tmp_path, monkeypatch):
    from verice import server
    visti = []

    def finto(motore, modello, messaggi, **kw):
        visti.append((motore.url, modello))
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "motivo": "stop", "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={}).json()
    ev = _eventi(c.post("/api/chat", json={"conversazione": conv["id"], "testo": "ciao"}))
    assert ev[0]["tipo"] == "modello" and ev[0]["modello"] == "gemma4:e4b"
    assert visti == [("http://127.0.0.1:11434", "gemma4:e4b")]
    assert c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"][-1]["modello"] == "gemma4:e4b"


def test_senza_modelli_locali_la_modalita_standard_lo_dice(tmp_path):
    c = _app(tmp_path, motori_trovati=())
    conv = c.post("/api/conversazioni", json={}).json()
    r = c.post("/api/chat", json={"conversazione": conv["id"], "testo": "ciao"})
    assert r.status_code == 409 and "Nessun modello locale" in r.json()["detail"]
    assert c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"] == []


def test_modello_a_meta_si_rifiuta(tmp_path):
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={}).json()
    r = c.post("/api/chat", json={"conversazione": conv["id"], "testo": "x", "modello": "gemma4:e4b"})
    assert r.status_code == 400


def test_chat_passa_dal_vestito_e_filtra_gli_eventi_sconosciuti(tmp_path):
    base = tmp_path / "v"
    _vestito(base)
    c = _app(tmp_path, base)
    conv = c.post("/api/conversazioni", json={"modo": "prova"}).json()
    assert conv["modo"] == "prova"
    ev = _eventi(c.post("/api/chat", json={"conversazione": conv["id"], "testo": "ciao", "modo": "prova"}))
    assert [e["tipo"] for e in ev] == ["modello", "stato", "testo", "fine"]
    assert ev[2]["testo"] == "eco: ciao / gemma4:e4b"
    ultimo = c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"][-1]
    assert ultimo["testo"] == "eco: ciao / gemma4:e4b" and ultimo["modo"] == "prova"


def test_vestito_senza_fine_dichiarata_avvisa(tmp_path):
    base = tmp_path / "v"
    _vestito(base, plugin="def esegui(c):\n    yield {'tipo': 'testo', 'testo': 'mezza'}")
    c = _app(tmp_path, base)
    conv = c.post("/api/conversazioni", json={}).json()
    ev = _eventi(c.post("/api/chat", json={"conversazione": conv["id"], "testo": "x", "modo": "prova"}))
    assert ev[-1]["tipo"] == "fine" and "incompleta" in ev[-1]["avvisi"][0]
    assert c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"][-1]["avvisi"]


def test_errore_del_vestito_a_meta_risposta_mostrato_e_salvato(tmp_path):
    base = tmp_path / "v"
    _vestito(base, plugin="def esegui(c):\n    yield {'tipo': 'testo', 'testo': 'inizio'}\n"
                          "    raise RuntimeError('guasto del vestito')")
    c = _app(tmp_path, base)
    conv = c.post("/api/conversazioni", json={}).json()
    ev = _eventi(c.post("/api/chat", json={"conversazione": conv["id"], "testo": "x", "modo": "prova"}))
    assert ev[-1] == {"tipo": "errore", "testo": "RuntimeError: guasto del vestito"}
    ultimo = c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"][-1]
    assert ultimo["testo"] == "inizio" and "guasto del vestito" in ultimo["errore"]


def test_vestito_bloccato_o_sotto_fascia_rifiutato_con_motivo_umano(tmp_path):
    base = tmp_path / "v"
    _vestito(base, "pesante", fascia_minima="T3")
    _vestito(base, "sandbox", richiede_docker=True)
    c = _app(tmp_path, base, hw=_hw(32, 8))                               # T2, Docker spento
    conv = c.post("/api/conversazioni", json={}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": conv, "testo": "x", "modo": "sandbox"})
    assert r.status_code == 409 and "Docker" in r.json()["detail"]
    r = c.post("/api/chat", json={"conversazione": conv, "testo": "x", "modo": "pesante"})
    assert r.status_code == 409 and "T3" in r.json()["detail"] and "Modalità avanzata" in r.json()["detail"]
    # Modalità avanzata: il modello scelto a mano supera il consiglio di fascia, non il prerequisito.
    manuale = {"motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "gemma4:e4b"}
    assert c.post("/api/chat", json={"conversazione": conv, "testo": "x", "modo": "pesante", **manuale}).status_code == 200
    assert c.post("/api/chat", json={"conversazione": conv, "testo": "x", "modo": "sandbox", **manuale}).status_code == 409
    per = {v["id"]: v for v in c.get("/api/vestiti").json()["vestiti"]}
    assert per["pesante"]["stato"] == "sotto_fascia" and per["sandbox"]["stato"] == "bloccato"


def test_vestito_rotto_compare_fra_gli_scartati_e_l_app_parte(tmp_path):
    base = tmp_path / "v"
    _vestito(base, "buono")
    _vestito(base, "rotto", plugin="import modulo_che_non_esiste")
    d = _app(tmp_path, base).get("/api/vestiti").json()
    assert [v["id"] for v in d["vestiti"]] == ["chat", "buono"]
    assert "ModuleNotFoundError" in d["scartati"][0]["motivo"]


def test_opzioni_che_falliscono_diventano_non_disponibili(tmp_path):
    base = tmp_path / "v"
    _vestito(base, plugin=PLUGIN_ECO + "\ndef opzioni():\n    raise OSError('archivio illeggibile')")
    c = _app(tmp_path, base)
    assert c.get("/api/vestiti/prova/opzioni").json() == {"disponibile": False, "motivo": "OSError: archivio illeggibile"}
    assert c.get("/api/vestiti/nessuno/opzioni").status_code == 404


def test_vestiti_esterni_dalla_cartella_dati(tmp_path):
    _vestito(tmp_path / "dati" / "vestiti", "esterno")
    spento = _app(tmp_path, tmp_path / "vuota", vestiti_esterni=False).get("/api/vestiti").json()
    assert [v["id"] for v in spento["vestiti"]] == ["chat"] and spento["scartati"]
    acceso = _app(tmp_path, tmp_path / "vuota", vestiti_esterni=True).get("/api/vestiti").json()
    assert [(v["id"], v["origine"]) for v in acceso["vestiti"]] == [("chat", "scheletro"), ("esterno", "esterno")]


def test_conversazione_col_vecchio_modo_si_apre_col_vestito(tmp_path):
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={"modo": "rapporto"}).json()
    assert conv["modo"] == "grc"
    assert c.post("/api/conversazioni", json={"modo": "inventato"}).json()["modo"] == "chat"


def test_vecchia_conversazione_documenti_ripiega_su_chat(tmp_path):
    archivio = Archivio(tmp_path / "dati")
    conv = archivio.nuova(modo="documenti")
    archivio.aggiungi(conv["id"], "utente", "Cosa dice il manuale?", modo="documenti")
    archivio.aggiungi(conv["id"], "assistente", "Dice di procedere così.", modo="documenti")
    c = _app(tmp_path)
    elenco = c.get("/api/conversazioni")
    assert elenco.status_code == 200 and any(v["id"] == conv["id"] for v in elenco.json())
    letta = c.get(f"/api/conversazioni/{conv['id']}")
    assert letta.status_code == 200
    dati = letta.json()
    assert dati["modo"] == "chat"
    assert [m["testo"] for m in dati["messaggi"]] == ["Cosa dice il manuale?", "Dice di procedere così."]
    assert c.post("/api/conversazioni", json={"modo": "documenti"}).json()["modo"] == "chat"
    assert c.get("/api/vestiti/documenti/opzioni").status_code == 404


@pytest.mark.usefixtures("pacchetti_attivi")
def test_codice_senza_docker_scrive_ma_dichiara_non_verificato(tmp_path, monkeypatch):
    from verice.vestiti.codice import codice
    risposta = "```python file=soluzione.py\ndef f():\n    return 1\n```\n```python file=test_soluzione.py\nimport unittest\n```"
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (risposta, {"motivo": "stop"}))
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={"modo": "codice"}).json()
    tutti = _eventi(c.post("/api/chat", json={"conversazione": conv["id"], "testo": "f", "modo": "codice"}))
    # Blocco 1: al primo turno arriva anche il titolo deterministico, subito prima della fine.
    assert [e for e in tutti if e["tipo"] == "titolo"] == [
        {"tipo": "titolo", "titolo": "Programmatore · f", "conversazione": conv["id"]}]
    ev = [e for e in tutti if e["tipo"] != "titolo"]
    assert [e["tipo"] for e in ev][-2:] == ["testo", "fine"]
    assert "Non verificato" in ev[-2]["testo"] and ev[-1]["dettagli"]["verificato"] is False


def test_pagina_generata_dai_manifest_senza_logica_grc_ne_risorse_esterne(tmp_path):
    c = _app(tmp_path)
    pagina = c.get("/").text
    # Dal Blocco 1 CSS e JavaScript sono file a parte, serviti solo da /static/ (stessa macchina), come
    # icona e manifest della finestra dedicata.
    assert set(re.findall(r'(?:src|href)="([^"]*)"', pagina)) == {"/static/verice.css", "/static/verice.js",
                                                                   "/static/verice_audit_llm.js",
                                                                   "/static/verice_grafo_sicurezza.js",
                                                                   "/static/verice_markdown.js",
                                                                   "/static/icona.svg", "/static/manifest.webmanifest"}
    html = pagina + c.get("/static/verice.css").text + c.get("/static/verice.js").text
    for esterno in ("@import", "cdn.", "googleapis", "http://", "https://"):
        assert esterno not in html
    for grc in ("NIST", "metodologi", "r-sistema", "/api/rapporti", "800-30"):
        assert grc not in html
    assert 'id="avanzata"' in html and "verice.avanzata" in html
