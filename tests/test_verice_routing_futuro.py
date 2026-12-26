"""Blocco 2 — routing a prova di futuro («il caso del modello nuovo»).

1. Euristica per i modelli installati fuori catalogo (hardware.analizza_tag / ordine_compito):
   famiglia e versione, specializzazione per compito, taglia utile, esclusione degli embedding,
   spiegazione per la Modalità avanzata.
2. catalogo_utente.json: override locale, valido e malformato.
3. catalogo_remoto: opt-in spento di default (403, zero chiamate di rete), allowlist, rimandi,
   tetto di dimensione, catalogo corrotto che non tocca la cache, ricerca GGUF con stima locale.

Tutto offline: la rete è un httpx.MockTransport che conta le richieste.
"""
import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import catalogo_remoto as R
from verice import hardware, motori
from verice.impostazioni import Impostazioni
from verice.server import crea_app

GIB = 2 ** 30
GB = 10 ** 9
URL_OLLAMA = "http://127.0.0.1:11434"


def _hw(ram=32.0, vram=None):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _info(parametri=None, contesto=None, capacita=None, architettura="qwen4"):
    info = {"general.architecture": architettura}
    if parametri:
        info["general.parameter_count"] = parametri
    if contesto:
        info[f"{architettura}.context_length"] = contesto
    if capacita is not None:
        info["verice.capabilities"] = capacita
    return info


def _m(nome, gb, info=None):
    return {"nome": nome, "dimensione": int(gb * GB), "info": info or {}}


def _scelte(c):
    return {x["compito"]: x for x in c["compiti"]}


QWEN4_14B = _m("qwen4:14b", 9.3, _info(14.8e9, 262144, ["completion", "tools"]))
QWEN35_9B = _m("qwen3.5:9b", 6.6)
QWEN4_CODER_14B = _m("qwen4-coder:14b", 9.3, _info(14.8e9, 262144, ["completion", "tools"]))


# ── 1. lettura del tag ───────────────────────────────────────────────────────

@pytest.mark.parametrize("nome, famiglia, versione, taglia, codice, escluso", [
    ("qwen4:14b", "qwen", (4,), 14, False, False),
    ("qwen4-coder:32b", "qwen", (4,), 32, True, False),
    ("gemma5:12b", "gemma", (5,), 12, False, False),
    ("qwen3.5:9b", "qwen", (3, 5), 9, False, False),
    ("llama4:17b", "llama", (4,), 17, False, False),
    ("llama3.3:70b", "llama", (3, 3), 70, False, False),
    ("mistral4:24b", "mistral", (4,), 24, False, False),
    ("gemma4:26b-a4b-it-qat", "gemma", (4,), 26, False, False),      # 26 totali, non i 4 attivi
    ("gemma4:e4b", "gemma", (4,), 4, False, False),
    ("devstral-small-2:24b", "devstral", (2,), 24, True, False),
    ("codestral:22b", "codestral", (), 22, True, False),
    ("starcoder2:15b", "starcoder", (2,), 15, True, False),
    ("mixtral:8x7b", "mixtral", (), 56, False, False),
    ("smollm2:135m", "smollm", (2,), 0.135, False, False),
    ("hf.co/unsloth/Qwen4-14B-GGUF:Q4_K_M", "qwen", (4,), 14, False, False),
    ("nomic-embed-text:latest", "nomic", (), None, False, True),
    ("mxbai-embed-large", "mxbai", (), None, False, True),
    ("bge-m3:567m", "bge", (3,), 0.567, False, True),
    ("qllama/bge-reranker-v2-m3", "bge", (2,), None, False, True),
    ("dengcao/qwen3-reranker-4b", "qwen", (3,), 4, False, True),
    ("whisper:large", "whisper", (), None, False, True),
    ("llava:7b", "llava", (), 7, False, True),
])
def test_analizza_tag(nome, famiglia, versione, taglia, codice, escluso):
    a = hardware.analizza_tag(nome)
    assert a["famiglia"] == famiglia and a["versione"] == versione and a["codice"] is codice
    assert a["non_generativo"] is escluso
    assert (a["taglia"] is None) if taglia is None else a["taglia"] == pytest.approx(taglia)


def test_analizza_tag_legge_metadati_di_ollama():
    a = hardware.analizza_tag("qwen4:latest", _info(14.8e9, 262144, ["completion", "tools"]))
    assert a["taglia"] == pytest.approx(14.8) and a["contesto"] == 262144 and a["strumenti"] is True
    assert hardware.analizza_tag("x:1b", _info(capacita=["completion"]))["strumenti"] is False
    assert hardware.analizza_tag("x:1b")["strumenti"] is None                   # non dichiarato
    # Architettura o capacità da embedding: escluso anche se il nome non lo dice.
    assert hardware.analizza_tag("strano:1b", {"general.architecture": "nomic-bert"})["non_generativo"]
    assert hardware.analizza_tag("strano:1b", _info(capacita=["embedding"]))["non_generativo"]
    assert not hardware.analizza_tag("strano:1b", _info(capacita=["completion", "embedding"]))["non_generativo"]


def test_info_modello_porta_le_capabilities_di_api_show():
    def risposta(req):
        assert req.url.host == "127.0.0.1" and req.url.path == "/api/show"
        return httpx.Response(200, json={"model_info": {"general.architecture": "qwen4"},
                                         "capabilities": ["completion", "tools", "thinking"]})
    with httpx.Client(transport=httpx.MockTransport(risposta)) as client:
        info = motori.info_modello(motori.Motore("ollama", "Ollama", URL_OLLAMA), "qwen4:14b", client=client)
    assert info == {"general.architecture": "qwen4", "verice.capabilities": ["completion", "tools", "thinking"]}


# ── 1. il caso del modello nuovo ───────────────────────────────────────────────────────

def test_fuori_catalogo_qwen4_batte_qwen35_su_chat_e_codice_se_entra_in_gpu():
    c = hardware.consiglia(_hw(32, 16), [QWEN35_9B, QWEN4_14B])
    s = _scelte(c)
    for compito in ("chat", "codice", "sicurezza_analisi", "sicurezza_report", "rapporto"):
        assert s[compito]["modello"] == "qwen4:14b", compito
    assert s["chat"]["dove"] == "gpu" and s["codice"]["dove"] == "gpu"
    assert s["chat"]["fuori_catalogo"] and not s["chat"]["misurato"] and "Non misurato" in s["chat"]["nota"]
    assert s["chat"]["spiegazione"].startswith("Scelto `qwen4:14b` (versione più recente della famiglia Qwen")
    assert "100% GPU" in s["chat"]["spiegazione"]
    # Senza il nuovo, lo stesso PC sceglie il vecchio del catalogo, e lo dice.
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B]))
    assert s["chat"]["modello"] == "qwen3.5:9b" and not s["chat"]["fuori_catalogo"]
    assert "primo del catalogo" in s["chat"]["spiegazione"]


def test_fuori_catalogo_se_il_nuovo_non_entra_in_gpu_vince_il_vecchio_che_entra():
    # 10 GiB di VRAM (8,5 utili): qwen3.5:9b ci sta, qwen4:14b no. Chat e codice sono interattivi:
    # prima tutto in VRAM, a qualunque posto dell'ordine.
    s = _scelte(hardware.consiglia(_hw(32, 10), [QWEN35_9B, QWEN4_14B]))
    assert s["chat"]["modello"] == "qwen3.5:9b" and s["chat"]["dove"] == "gpu"
    assert s["codice"]["modello"] == "qwen3.5:9b"
    # Il rapporto (lavoro lungo) accetta il misto: lì il più recente vince anche in parte sulla CPU.
    assert s["rapporto"]["modello"] == "qwen4:14b" and s["rapporto"]["dove"] == "mista"
    assert "GPU + CPU" in s["rapporto"]["spiegazione"]


def test_coder_batte_generalista_sul_codice_ma_non_in_chat():
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, QWEN4_14B, QWEN4_CODER_14B]))
    assert s["codice"]["modello"] == "qwen4-coder:14b"
    assert "specializzato per il codice" in s["codice"]["spiegazione"]
    assert s["chat"]["modello"] == "qwen4:14b" and s["sicurezza_report"]["modello"] == "qwen4:14b"


def test_coder_vecchia_generazione_non_scavalca_il_catalogo():
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, _m("qwen2.5-coder:7b", 4.7)]))
    assert s["codice"]["modello"] == "qwen3.5:9b"


def test_versione_nuova_troppo_piccola_non_scavalca():
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, _m("qwen4:0.6b", 0.5)]))
    assert s["chat"]["modello"] == "qwen3.5:9b" and s["codice"]["modello"] == "qwen3.5:9b"


def test_gemma5_sopra_gemma4_e_taglia_maggiore_stessa_versione():
    s = _scelte(hardware.consiglia(_hw(32, 16), [_m("gemma4:12b", 7.6), _m("gemma5:12b", 7.6)]))
    assert s["chat"]["modello"] == "gemma5:12b" and "famiglia Gemma" in s["chat"]["spiegazione"]
    ordine = [v for _, v, _ in hardware.ordine_compito("chat", [hardware.analizza_tag("qwen3.5:14b")])]
    assert ordine.index("qwen3.5:14b") == ordine.index("qwen3.5:9b") - 1


def test_fuori_catalogo_senza_parenti_il_piu_capace_che_entra():
    # Nessun modello del catalogo installato: fra gli ignoti vince il più grande che sta in VRAM.
    s = _scelte(hardware.consiglia(_hw(32, 16), [_m("phi5:3b", 2.2), _m("granite5:8b", 5.0), _m("enorme:70b", 42)]))
    assert s["chat"]["modello"] == "granite5:8b" and s["chat"]["dove"] == "gpu"
    assert "non in catalogo" in s["chat"]["spiegazione"]


def test_sicurezza_preferisce_tools_e_rapporto_preferisce_contesto_lungo():
    con_tools = _m("aaa1:8b", 5.0, _info(8e9, 8192, ["completion", "tools"], "aaa"))
    senza_tools = _m("bbb1:12b", 7.0, _info(12e9, 131072, ["completion"], "bbb"))
    s = _scelte(hardware.consiglia(_hw(32, 16), [con_tools, senza_tools]))
    assert s["sicurezza_analisi"]["modello"] == "aaa1:8b"           # strumenti, anche se più piccolo
    assert "supporta gli strumenti" in s["sicurezza_analisi"]["spiegazione"]
    assert s["rapporto"]["modello"] == "bbb1:12b"                   # 128k contro 8k dichiarati
    assert s["chat"]["modello"] == "bbb1:12b"                       # in chat conta la taglia


def test_embedding_e_reranker_esclusi_dal_routing():
    embed = [_m("nomic-embed-text:latest", 0.3), _m("qllama/bge-reranker-v2-m3", 1.2),
             _m("mxbai-embed-large:latest", 0.7, {"general.architecture": "bert"}), _m("whisper:large", 3.0)]
    c = hardware.consiglia(_hw(32, 16), embed + [_m("gemma4:e4b", 9.6)])
    assert all(x["modello"] == "gemma4:e4b" for x in c["compiti"])
    esclusi = {v["nome"] for v in c["modelli"] if v["escluso_dal_routing"]}
    assert esclusi == {m["nome"] for m in embed}
    # Solo embedding installati: nessun compito, e il ripiego non ne prende uno.
    c = hardware.consiglia(_hw(32, 16), embed)
    assert all(x["modello"] is None for x in c["compiti"])
    assert hardware.modello_per_compito(c, "chat") is None
    # Nemmeno come secondo modello.
    memoria = {"gemma4:e4b": 8.0, "nomic-embed-text:latest": 0.5}
    assert hardware.secondo_modello({}, "chat", "gemma4:e4b", list(memoria), _hw(32, 16), memoria) is None


def test_varianti_dello_stesso_modello_fuori_catalogo():
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, _m("qwen4:14b-t2", 9.3), QWEN4_14B]))
    assert s["chat"]["modello"] == "qwen4:14b"                     # il tag base batte il derivato


# ── 2. catalogo_utente.json ──────────────────────────────────────────────────

def _scrivi(p, dati):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dati if isinstance(dati, str) else json.dumps(dati), encoding="utf-8")


def test_catalogo_utente_assente_non_cambia_nulla(tmp_path):
    e = hardware.catalogo_effettivo(tmp_path)
    assert e["origine"] == "incluso" and not e["utente"] and not e["avvisi"]
    assert e["cat"]["preferenze"] == hardware.PREFERENZE and e["cat"]["moe"] == hardware.MOE_POCHI_ATTIVI


def test_catalogo_utente_valido_ordine_e_modelli(tmp_path):
    nuovo = {"tag": "qwen4:14b", "prefisso": "qwen4:14b", "famiglia": "Qwen 4", "nome": "Qwen 4 14B",
             "descrizione": "Aggiunto dall'utente.", "dimensione_gb": 9.3, "ruoli": ["chat"], "info_kv": None}
    _scrivi(tmp_path / "catalogo_utente.json", {
        "versione": 1, "commento": "le mie preferenze", "modelli": [nuovo],
        "preferenze": {"codice": ["qwen3.5:9b", "devstral-small-2"]}})
    e = hardware.catalogo_effettivo(tmp_path)
    assert e["utente"] and e["compiti_personalizzati"] == ["codice"] and not e["avvisi"]
    cat = e["cat"]
    assert cat["preferenze"]["codice"] == ["qwen3.5:9b", "devstral-small-2"]
    assert cat["preferenze"]["chat"] == hardware.PREFERENZE["chat"]           # gli altri compiti restano
    s = _scelte(hardware.consiglia(_hw(32, 24), [QWEN35_9B, _m("devstral-small-2:24b", 15.2)], cat=cat))
    assert s["codice"]["modello"] == "qwen3.5:9b" and "catalogo_utente.json" in s["codice"]["spiegazione"]
    assert s["chat"]["modello"] == "qwen3.5:9b"
    # Il modello aggiunto è nel catalogo: compare fra gli scaricabili e non è più «fuori catalogo».
    assert "qwen4:14b" in [v["tag"] for v in hardware.catalogo_compatibile(_hw(32, 16), [], cat=cat)]
    assert "qwen4:14b" not in [v["tag"] for v in hardware.catalogo_compatibile(_hw(32, 16), [])]


@pytest.mark.parametrize("contenuto, parola", [
    ("{ non è json", "ignorato"),
    ({"versione": 2}, "versione"),
    ({"versione": 1, "preferenze": {"inventato": ["x"]}}, "preferenze"),
    ({"versione": 1, "preferenze": {"chat": []}}, "chat"),
    ({"versione": 1, "modelli": [{"tag": "Rotto!"}]}, "tag"),
    ({"versione": 1, "segreto": 1}, "chiavi non previste"),
    ("[1, 2, 3]", "versione"),
])
def test_catalogo_utente_malformato_ignorato_con_avviso(tmp_path, contenuto, parola):
    _scrivi(tmp_path / "catalogo_utente.json", contenuto)
    e = hardware.catalogo_effettivo(tmp_path)
    assert not e["utente"] and len(e["avvisi"]) == 1
    assert "catalogo_utente.json ignorato" in e["avvisi"][0] and parola in e["avvisi"][0]
    assert e["cat"]["preferenze"] == hardware.PREFERENZE


def test_catalogo_utente_malformato_non_rompe_studio(tmp_path):
    _scrivi(tmp_path / "dati" / "catalogo_utente.json", "{ rotto")
    c, rete = _app(tmp_path)
    d = c.get("/api/hardware")
    assert d.status_code == 200
    assert d.json()["catalogo_stato"]["avvisi"] and not d.json()["catalogo_stato"]["utente"]
    assert c.get("/api/stato").status_code == 200 and c.get("/api/vestiti").status_code == 200
    assert rete == []


@pytest.mark.usefixtures("pacchetti_attivi")
def test_catalogo_utente_letto_dal_server_e_riletto_se_cambia(tmp_path):
    c, _ = _app(tmp_path, installati={"qwen3.5:9b": 6.6, "devstral-small-2:24b": 15.2}, hw=_hw(32, 24))
    assert _scelte(c.get("/api/hardware").json())["codice"]["modello"] == "devstral-small-2:24b"
    _scrivi(tmp_path / "dati" / "catalogo_utente.json", {"versione": 1, "preferenze": {"codice": ["qwen3.5:9b"]}})
    d = c.get("/api/hardware").json()
    assert _scelte(d)["codice"]["modello"] == "qwen3.5:9b" and d["catalogo_stato"]["compiti_personalizzati"] == ["codice"]


# ── 3. server: opt-in, 403 e zero rete di default ────────────────────────────

class Rete:
    """Transport finto: registra ogni richiesta e risponde con `risposte[url senza query]`."""

    def __init__(self, risposte=None):
        self.richieste: list[httpx.Request] = []
        self.risposte = risposte or {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.richieste.append(req)
        r = self.risposte.get(str(req.url.copy_with(query=None)))
        if r is None:
            return httpx.Response(404)
        return r(req) if callable(r) else r


def _app(tmp_path, rete=None, installati=None, hw=None):
    rete = rete if rete is not None else Rete()
    installati = installati if installati is not None else {"gemma4:e4b": 9.6}
    ollama = motori.Motore("ollama", "Ollama", URL_OLLAMA, list(installati),
                           {n: int(g * GB) for n, g in installati.items()})
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [ollama], docker=False,
                   rileva_hardware=lambda: hw or _hw(32, 16), info=lambda m, n: {},
                   rileva_kv=lambda: {"tipo": "f16"}, transport_remoto=httpx.MockTransport(rete))
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"}), rete.richieste


TUTTE_SPENTE = {"aggiornamenti_catalogo_attivi": False, "pacchetto_sviluppo_attivo": False,
                "pacchetto_sicurezza_attivo": False, "avviso_pacchetti_visto": False}


def test_opt_in_spento_di_default(tmp_path):
    assert Impostazioni(tmp_path).leggi() == TUTTE_SPENTE
    assert hardware.catalogo_effettivo(tmp_path)["origine"] == "incluso"
    c, rete = _app(tmp_path)
    assert c.get("/api/impostazioni").json() == TUTTE_SPENTE
    assert c.get("/api/catalogo/stato").json()["online_attivo"] is False


def test_opt_in_spento_aggiorna_e_cerca_403_senza_rete(tmp_path):
    c, rete = _app(tmp_path)
    r = c.post("/api/catalogo/aggiorna")
    assert r.status_code == 403 and "spento" in r.json()["detail"] and "opt-in" in r.json()["detail"]
    r = c.get("/api/catalogo/cerca", params={"q": "qwen"})
    assert r.status_code == 403
    # Tutta la pagina, aperta e usata: nessuna richiesta esce.
    for url in ("/api/stato", "/api/hardware", "/api/vestiti", "/api/catalogo/stato", "/api/impostazioni",
                "/api/modelli/in_memoria", "/"):
        assert c.get(url).status_code == 200, url
    assert rete == []
    assert not (tmp_path / "dati" / "catalogo_cache.json").exists()


def test_impostazioni_file_rotto_vale_spento(tmp_path):
    _scrivi(tmp_path / "dati" / "impostazioni.json", "{ rotto")
    c, rete = _app(tmp_path)
    assert c.post("/api/catalogo/aggiorna").status_code == 403 and rete == []
    _scrivi(tmp_path / "dati" / "impostazioni.json", {"aggiornamenti_catalogo_attivi": "sì"})   # non un booleano
    assert c.post("/api/catalogo/aggiorna").status_code == 403 and rete == []


def test_impostazioni_patch_valida_e_protetta(tmp_path):
    c, _ = _app(tmp_path)
    assert c.patch("/api/impostazioni", json={"aggiornamenti_catalogo_attivi": "true"}).status_code == 400
    assert c.patch("/api/impostazioni", json={"altro": True}).status_code == 400
    # Senza l'header dell'app (una pagina di un altro sito) la mutazione è rifiutata.
    assert c.patch("/api/impostazioni", json={"aggiornamenti_catalogo_attivi": True},
                   headers={"X-Verice": ""}).status_code == 403
    assert c.post("/api/catalogo/aggiorna", headers={"X-Verice": ""}).status_code == 403
    assert c.get("/api/impostazioni").json()["aggiornamenti_catalogo_attivi"] is False
    r = c.patch("/api/impostazioni", json={"aggiornamenti_catalogo_attivi": True})
    assert r.status_code == 200 and r.json() == TUTTE_SPENTE | {"aggiornamenti_catalogo_attivi": True}
    assert json.loads((tmp_path / "dati" / "impostazioni.json").read_text(encoding="utf-8")) == r.json()
    assert c.get("/api/catalogo/stato").json()["online_attivo"] is True


# ── 3. opt-in acceso: aggiornamento del catalogo ─────────────────────────────

def _catalogo_remoto():
    dati = json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))
    dati["modelli"].append({"tag": "qwen4:14b", "prefisso": "qwen4:14b", "famiglia": "Qwen 4", "nome": "Qwen 4 14B",
                            "descrizione": "Dal catalogo pubblico.", "dimensione_gb": 9.3, "ruoli": ["chat"],
                            "info_kv": None})
    dati["preferenze"]["chat"] = ["qwen4:14b"] + dati["preferenze"]["chat"]
    return dati


def _acceso(tmp_path, rete):
    c, richieste = _app(tmp_path, rete)
    assert c.patch("/api/impostazioni", json={"aggiornamenti_catalogo_attivi": True}).status_code == 200
    return c, richieste


def test_aggiornamento_valido_salva_la_cache_e_cambia_il_routing(tmp_path):
    rete = Rete({R.URL_CATALOGO_PREDEFINITO: httpx.Response(200, json=_catalogo_remoto())})
    c, richieste = _acceso(tmp_path, rete)
    r = c.post("/api/catalogo/aggiorna")
    assert r.status_code == 200, r.text
    assert r.json()["modelli"] == len(_catalogo_remoto()["modelli"]) and r.json()["stato"]["origine"] == "aggiornato"
    assert len(richieste) == 1 and richieste[0].method == "GET"
    assert richieste[0].url.host == "raw.githubusercontent.com" and richieste[0].url.scheme == "https"
    # Zero telemetria: niente corpo, niente query, nessun header oltre a quelli generici.
    assert richieste[0].content == b"" and richieste[0].url.query == b""
    assert richieste[0].headers["user-agent"] == "Verice"
    assert set(richieste[0].headers) <= {"host", "user-agent", "accept", "accept-encoding", "connection"}
    cache = json.loads((tmp_path / "dati" / "catalogo_cache.json").read_text(encoding="utf-8"))
    assert cache["url"] == R.URL_CATALOGO_PREDEFINITO and cache["catalogo"] == _catalogo_remoto()
    d = c.get("/api/hardware").json()
    assert d["catalogo_stato"]["origine"] == "aggiornato" and d["catalogo_stato"]["aggiornato_il"] == cache["scaricato"]
    assert "qwen4:14b" in [v["tag"] for v in d["catalogo"]]                  # ora è nel catalogo scaricabile


def test_aggiornamento_dice_se_ci_sono_novita_data_e_modelli_adatti(tmp_path):
    rete = Rete({R.URL_CATALOGO_PREDEFINITO: httpx.Response(200, json=_catalogo_remoto())})
    c, _ = _acceso(tmp_path, rete)
    adatti = sum(v["per_questo_pc"] for v in c.get("/api/hardware").json()["vetrina"])
    d = c.post("/api/catalogo/aggiorna").json()
    assert d["novita"] is True and d["nuovi"] == ["Qwen 4 14B"]
    assert d["catalogo_del"] == _catalogo_remoto()["aggiornato_il"] and d["ollama_attivo"] is True
    assert d["adatti"] == adatti + 1
    # Rifatto subito: stesso contenuto, nessuna novità (cambia solo l'ora del controllo).
    d = c.post("/api/catalogo/aggiorna").json()
    assert d["novita"] is False and d["nuovi"] == [] and d["adatti"] == adatti + 1
    # Cambia solo la data del catalogo: non è una novità per chi lo usa.
    rete.risposte[R.URL_CATALOGO_PREDEFINITO] = httpx.Response(200, json={**_catalogo_remoto(), "aggiornato_il": "2099-01-04"})
    d = c.post("/api/catalogo/aggiorna").json()
    assert d["novita"] is False and d["catalogo_del"] == "2099-01-04"


def test_catalogo_pubblico_piu_vecchio_di_quello_incluso_non_lo_sostituisce(tmp_path):
    """Una copia di Verice più avanti del ramo pubblico non deve perdere modelli premendo il pulsante."""
    vecchio = _catalogo_remoto()
    vecchio["aggiornato_il"] = "2020-01-01"
    senza_data = {k: v for k, v in vecchio.items() if k != "aggiornato_il"}
    for remoto in (vecchio, senza_data):
        c, _ = _acceso(tmp_path, Rete({R.URL_CATALOGO_PREDEFINITO: httpx.Response(200, json=remoto)}))
        r = c.post("/api/catalogo/aggiorna")
        assert r.status_code == 200 and r.json()["novita"] is False and r.json()["stato"]["origine"] == "incluso"
        assert r.json()["catalogo_del"] == hardware.CATALOGO["aggiornato_il"]
        assert not (tmp_path / "dati" / "catalogo_cache.json").exists()


def _cache_iniziale(tmp_path):
    p = tmp_path / "dati" / "catalogo_cache.json"
    _scrivi(p, {"scaricato": "2026-12-01T00:00:00+00:00", "url": "x",
                "catalogo": json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))})
    return p, p.read_bytes()


@pytest.mark.parametrize("risposta", [
    httpx.Response(200, json={"versione": 1, "modelli": []}),                         # schema non valido
    httpx.Response(200, json={**_catalogo_remoto(), "preferenze": {"chat": ["x"]}}),  # compiti mancanti
    httpx.Response(200, content=b"<html>non json</html>"),
    httpx.Response(200, content=b"\xff\xfe\x00"),
    httpx.Response(500, json={}),
    httpx.Response(200, content=b"[" + b"1," * (R.MASSIMO_BYTE // 2) + b"1]"),          # oltre 512 KB
    httpx.Response(200, headers={"content-length": str(R.MASSIMO_BYTE + 1)}, content=b"{}"),
])
def test_catalogo_corrotto_rifiutato_senza_toccare_la_cache(tmp_path, risposta):
    p, prima = _cache_iniziale(tmp_path)
    c, richieste = _acceso(tmp_path, Rete({R.URL_CATALOGO_PREDEFINITO: risposta}))
    r = c.post("/api/catalogo/aggiorna")
    assert r.status_code == 502 and "Resta in uso il catalogo di prima" in r.json()["detail"]
    assert p.read_bytes() == prima and len(richieste) == 1
    assert not [f for f in p.parent.iterdir() if f.name.startswith(".catalogo-")]      # niente temporanei


def test_cache_corrotta_su_disco_ignorata_con_avviso(tmp_path):
    _scrivi(tmp_path / "catalogo_cache.json", {"scaricato": "x", "catalogo": {"versione": 1}})
    e = hardware.catalogo_effettivo(tmp_path)
    assert e["origine"] == "incluso" and "catalogo_cache.json ignorato" in e["avvisi"][0]


def test_cache_piu_vecchia_del_catalogo_incluso_ignorata(tmp_path):
    p = tmp_path / "catalogo_cache.json"
    _scrivi(p, {"scaricato": "2020-01-01T00:00:00+00:00", "url": "x", "catalogo": _catalogo_remoto()})
    vecchio = hardware.PERCORSO_CATALOGO.stat().st_mtime - 3600
    os.utime(p, (vecchio, vecchio))
    e = hardware.catalogo_effettivo(tmp_path)
    assert e["origine"] == "incluso" and "più vecchio" in e["avvisi"][0]
    os.utime(p, (time.time(), time.time()))
    assert hardware.catalogo_effettivo(tmp_path)["origine"] == "aggiornato"


# ── 3. allowlist, https, rimandi ─────────────────────────────────────────────

@pytest.mark.parametrize("url, ok", [
    ("https://raw.githubusercontent.com/a/b/main/c.json", True),
    ("https://huggingface.co/api/models", True),
    ("https://huggingface.co:443/api/models", True),
    ("http://raw.githubusercontent.com/a.json", False),                   # solo https
    ("https://raw.githubusercontent.com:8443/a.json", False),
    ("https://evil.example/a.json", False),
    ("https://raw.githubusercontent.com.evil.example/a.json", False),
    ("https://user:pw@huggingface.co/api/models", False),                 # niente credenziali nell'URL
    ("https://huggingface.co@evil.example/", False),
    ("https://127.0.0.1/a.json", False),
    ("file:///etc/passwd", False),
    ("https://huggingface.co\\@evil.example/", False),
    ("", False),
])
def test_url_ammesso(url, ok):
    assert R.url_ammesso(url) is ok


def test_url_dall_ambiente_resta_nell_allowlist(tmp_path, monkeypatch):
    rete = Rete()
    c, richieste = _acceso(tmp_path, rete)
    for url in ("https://evil.example/catalogo.json", "http://raw.githubusercontent.com/x.json"):
        monkeypatch.setenv(R.VARIABILE_URL_CATALOGO, url)
        r = c.post("/api/catalogo/aggiorna")
        assert r.status_code == 502 and "non ammesso" in r.json()["detail"]
    assert richieste == []
    url = "https://raw.githubusercontent.com/fork/verice/prova/catalogo.json"
    monkeypatch.setenv(R.VARIABILE_URL_CATALOGO, url)
    rete.risposte[url] = httpx.Response(200, json=_catalogo_remoto())
    assert c.post("/api/catalogo/aggiorna").status_code == 200 and str(richieste[0].url) == url


def test_rimandi_solo_dentro_l_allowlist(tmp_path):
    fuori = R.URL_CATALOGO_PREDEFINITO
    rete = Rete({fuori: httpx.Response(302, headers={"location": "https://evil.example/c.json"})})
    c, richieste = _acceso(tmp_path, rete)
    r = c.post("/api/catalogo/aggiorna")
    assert r.status_code == 502 and "rimando" in r.json()["detail"] and len(richieste) == 1
    # Dentro l'allowlist il rimando si segue (a mano, contato).
    dentro = f"https://raw.githubusercontent.com/{R.REPO_PUBBLICO}/main/altro.json"
    rete.risposte[fuori] = httpx.Response(301, headers={"location": dentro})
    rete.risposte[dentro] = httpx.Response(200, json=_catalogo_remoto())
    assert c.post("/api/catalogo/aggiorna").status_code == 200
    assert [str(x.url) for x in richieste[1:]] == [fuori, dentro]
    # Un giro di rimandi si ferma.
    rete.risposte[fuori] = httpx.Response(302, headers={"location": fuori})
    n = len(richieste)
    assert c.post("/api/catalogo/aggiorna").status_code == 502
    assert len(richieste) - n == R.MASSIMO_RIMANDI + 1


def test_client_remoto_ignora_l_ambiente_e_non_segue_rimandi_da_solo():
    with R.Remoto()._client() as client:
        assert client.trust_env is False and client.follow_redirects is False
        assert client.timeout.read == R.TIMEOUT


def test_errori_di_rete_diventano_messaggi(tmp_path):
    def cade(req):
        raise httpx.ConnectError("offline", request=req)
    c, _ = _acceso(tmp_path, Rete({R.URL_CATALOGO_PREDEFINITO: cade}))
    r = c.post("/api/catalogo/aggiorna")
    assert r.status_code == 502 and "connessione non riuscita" in r.json()["detail"]
    assert c.get("/api/hardware").json()["catalogo_stato"]["origine"] == "incluso"    # offline: catalogo incluso


# ── 3. ricerca GGUF su Hugging Face, stima locale ────────────────────────────

def _repo(rid, file, pipeline="text-generation", download=1000):
    return {"id": rid, "downloads": download, "pipeline_tag": pipeline,
            "siblings": [{"rfilename": "README.md"}] + [{"rfilename": f} for f in file]}


RISPOSTA_HF = [
    _repo("unsloth/Qwen4-8B-GGUF", ["Qwen4-8B-Q4_K_M.gguf", "Qwen4-8B-Q8_0.gguf"], download=900),
    _repo("bartowski/Qwen4-32B-GGUF", ["Qwen4-32B-Q4_K_M.gguf", "Qwen4-32B-Q2_K.gguf"], download=5000),
    _repo("unsloth/Qwen4-14B-GGUF", ["Qwen4-14B-UD-Q4_K_XL.gguf", "mmproj-F16.gguf"], download=100),
    _repo("x/Qwen4-Embedding-4B-GGUF", ["Qwen4-Embedding-4B-Q4_K_M.gguf"], pipeline="feature-extraction"),
    _repo("x/Grande-200B-GGUF", ["Grande-200B-Q4_K_M-00001-of-00004.gguf"]),      # solo file in parti
    _repo("x/Senza-Taglia-GGUF", ["modello-Q4_K_M.gguf"]),
    {"id": "../../evil", "siblings": [{"rfilename": "a-Q4_K_M.gguf"}]},
    "non un oggetto",
]


def test_ricerca_hf_stima_locale_gpu_mista_cpu(tmp_path):
    rete = Rete({R.URL_RICERCA_HF: httpx.Response(200, json=RISPOSTA_HF)})
    c, richieste = _acceso(tmp_path, rete)
    r = c.get("/api/catalogo/cerca", params={"q": "qwen4"})
    assert r.status_code == 200, r.text
    per_repo = {v["repo"]: v for v in r.json()["risultati"]}
    assert set(per_repo) == {"unsloth/Qwen4-8B-GGUF", "bartowski/Qwen4-32B-GGUF", "unsloth/Qwen4-14B-GGUF",
                             "x/Senza-Taglia-GGUF"}
    assert per_repo["unsloth/Qwen4-8B-GGUF"]["tag"] == "hf.co/unsloth/Qwen4-8B-GGUF:Q4_K_M"
    assert per_repo["unsloth/Qwen4-8B-GGUF"]["dove"] == "gpu"
    assert per_repo["bartowski/Qwen4-32B-GGUF"]["dove"] == "mista"
    assert per_repo["unsloth/Qwen4-14B-GGUF"]["tag"].endswith(":UD-Q4_K_XL")
    assert per_repo["x/Senza-Taglia-GGUF"]["dove"] == "sconosciuto"
    assert all(motori.nome_modello_valido(v["tag"]) for v in per_repo.values())
    assert [v["dove"] for v in r.json()["risultati"]] == ["gpu", "gpu", "mista", "sconosciuto"]
    # La richiesta: una GET a huggingface.co con il solo testo cercato e i filtri fissi.
    (req,) = richieste
    assert req.method == "GET" and req.url.host == "huggingface.co" and req.url.path == "/api/models"
    q = dict(req.url.params.multi_items())
    assert q.pop("search") == "qwen4" and set(q) == {"filter", "sort", "direction", "limit", "expand[]"}
    assert req.url.params.get_list("expand[]") == ["downloads", "siblings", "pipeline_tag"]
    assert req.content == b""
    # Stesso elenco su un PC senza GPU: tutto «cpu» (o non entra), calcolato qui.
    assert {v["dove"] for v in R.cerca_gguf("qwen4", _hw(64), R.Remoto(httpx.MockTransport(rete)))} <= {"cpu", "non_entra", "sconosciuto"}


def test_ricerca_non_valida_400_senza_rete(tmp_path):
    c, richieste = _acceso(tmp_path, Rete())
    for q in ("", "a" * 81, "qwen&author=x", "../x", "<script>", "qwen\nx"):
        assert c.get("/api/catalogo/cerca", params={"q": q}).status_code == 400, q
    assert richieste == []


def test_ricerca_risposta_inattesa(tmp_path):
    c, _ = _acceso(tmp_path, Rete({R.URL_RICERCA_HF: httpx.Response(200, json={"errore": 1})}))
    r = c.get("/api/catalogo/cerca", params={"q": "qwen"})
    assert r.status_code == 502 and "Hugging Face" in r.json()["detail"]


def test_tag_hf_scaricabile_con_ollama_locale(tmp_path):
    # Il tag proposto passa la validazione di /api/modelli/scarica: il download lo fa Ollama, su loopback.
    assert motori.nome_modello_valido("hf.co/unsloth/Qwen4-8B-GGUF:Q4_K_M")
    assert not motori.nome_modello_valido("hf.co/unsloth/../x:Q4_K_M")


@pytest.mark.parametrize("nome, quant", [
    ("Qwen4-8B-Q4_K_M.gguf", "Q4_K_M"), ("a/b/Qwen4-8B-UD-Q4_K_XL.gguf", "UD-Q4_K_XL"), ("x.Q8_0.gguf", "Q8_0"),
    ("x-IQ4_XS.gguf", "IQ4_XS"), ("x-BF16.gguf", "BF16"), ("x-Q4_K_M-00001-of-00002.gguf", None),
    ("mmproj-F16.gguf", None), ("README.md", None), ("x.safetensors", None),
])
def test_quantizzazione_dal_nome_del_file(nome, quant):
    assert R._quant(nome) == quant


# ── Regressioni Giro 1 audit Blocco 2 ────────────────────────────────────────

def test_valida_catalogo_rifiuta_elementi_non_hashable_in_download_per_fascia(tmp_path):
    bad = _catalogo_remoto()
    bad["download_per_fascia"]["T3"] = [{}]
    with pytest.raises(hardware.ErroreCatalogo):
        hardware.valida_catalogo_esteso(bad)

    _scrivi(tmp_path / hardware.NOME_CATALOGO_UTENTE, bad)
    e = hardware.catalogo_effettivo(tmp_path)
    assert not e["utente"] and e["avvisi"] and "catalogo_utente.json ignorato" in e["avvisi"][0]

    _scrivi(tmp_path / hardware.NOME_CATALOGO_CACHE, {"scaricato": "2026-12-11T00:00:00+00:00", "url": "x", "catalogo": bad})
    e_cache = hardware.catalogo_effettivo(tmp_path)
    assert e_cache["origine"] == "incluso" and "catalogo_cache.json ignorato" in e_cache["avvisi"][0]

    (tmp_path / hardware.NOME_CATALOGO_UTENTE).unlink()
    (tmp_path / hardware.NOME_CATALOGO_CACHE).unlink()
    c, _ = _acceso(tmp_path, Rete({R.URL_CATALOGO_PREDEFINITO: httpx.Response(200, json=bad)}))
    assert c.post("/api/catalogo/aggiorna").status_code == 502


def test_valida_catalogo_e_kv_stima_limitano_block_count():
    bad = _catalogo_remoto()
    bad["modelli"][0]["info_kv"] = {"general.architecture": "llama", "llama.block_count": 10 ** 9}
    with pytest.raises(hardware.ErroreCatalogo, match="block_count"):
        hardware.valida_catalogo_esteso(bad)
    assert hardware.kv_stima({
        "general.architecture": "llama", "llama.block_count": 10 ** 9,
        "llama.attention.head_count_kv": 8, "llama.attention.key_length": 128,
    }, 8192) == (None, "")


def test_catalogo_remoto_resilienza_tipi_hf_e_mmproj_nel_nome():
    assert R.stima_voce({"id": "user/repo", "siblings": 123}, _hw(32, 16)) is None
    voce_pip = R.stima_voce({"id": "user/repo", "pipeline_tag": ["text-generation"],
                             "siblings": [{"rfilename": "m-Q4_K_M.gguf"}]}, _hw(32, 16))
    assert voce_pip is not None and voce_pip["tag"] == "hf.co/user/repo:Q4_K_M"
    assert R._quant("Qwen3-VL-8B-mmproj-F16.gguf") is None
    assert R._quant("gemma-3-12b-it-mmproj-bf16.gguf") is None
    assert R._quant("model-imatrix-Q4_K_M.gguf") is None
    assert R._quant("model-mtp-Q8_0.gguf") is None


def test_valida_catalogo_rifiuta_versione_booleana_e_prefissi_corti_o_spazi():
    bad_ver = _catalogo_remoto()
    bad_ver["versione"] = True
    with pytest.raises(hardware.ErroreCatalogo, match="versione"):
        hardware.valida_catalogo_esteso(bad_ver)
    with pytest.raises(hardware.ErroreCatalogo, match="versione"):
        hardware.unisci_catalogo_utente(hardware.CATALOGO, {"versione": True})

    for cattivo in ("   ", "g", "qwen3.5\n", " gemma4:12b"):
        bad_pref = _catalogo_remoto()
        bad_pref["preferenze"]["chat"] = [cattivo]
        with pytest.raises(hardware.ErroreCatalogo):
            hardware.valida_catalogo_esteso(bad_pref)

    bad_mod = _catalogo_remoto()
    bad_mod["modelli"][0]["tag"] = "g:latest"
    bad_mod["modelli"][0]["prefisso"] = "g"
    with pytest.raises(hardware.ErroreCatalogo):
        hardware.valida_catalogo_esteso(bad_mod)


def test_fuori_catalogo_date_yymm_meta_llama_e_confine_prefisso():
    assert hardware.analizza_tag("hf.co/mistralai/Devstral-Small-2505-GGUF:Q4_K_M")["versione"] == ()
    assert hardware.analizza_tag("hf.co/mistralai/Mistral-Small-24B-Instruct-2501-GGUF:Q4_K_M")["versione"] == ()
    meta = hardware.analizza_tag("hf.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF:Q4_K_M")
    assert meta["famiglia"] == "llama" and meta["versione"] == (3, 1)

    c = hardware.consiglia(_hw(32, 32), [_m("devstral-small-2505:24b", 14.0)])
    s = _scelte(c)
    assert s["chat"]["modello"] == "devstral-small-2505:24b" and s["chat"]["fuori_catalogo"] is True


def test_fuori_catalogo_variante_hf_stessa_taglia_del_catalogo_non_scivola_sotto_altri():
    hf_gemma12 = _m("hf.co/unsloth/gemma-4-12b-it-GGUF:Q4_K_M", 7.6)
    s = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, hf_gemma12]))
    assert s["chat"]["modello"] == hf_gemma12["nome"]
    # La variante prende il posto di gemma4:12b: dal 20/12 in rapporto e sicurezza_report qwen3.5:9b gli
    # sta davanti (benchmark, scripts/genera_catalogo.py), e quindi sta davanti anche a lei.
    assert s["rapporto"]["modello"] == s["sicurezza_report"]["modello"] == "qwen3.5:9b"
    assert s["codice"]["modello"] == "qwen3.5:9b"
    assert s["sicurezza_analisi"]["modello"] == "qwen3.5:9b"

    ufficiale = _m("gemma4:12b", 7.6)
    s2 = _scelte(hardware.consiglia(_hw(32, 16), [QWEN35_9B, hf_gemma12, ufficiale]))
    assert s2["chat"]["modello"] == "gemma4:12b"


def test_secondo_modello_esclude_embedding_da_metadati_e_famiglie_gte_e5():
    assert hardware.escluso_dal_routing("hf.co/user/gte-Qwen2-7B-instruct-GGUF:Q4_K_M") is True
    assert hardware.escluso_dal_routing("hf.co/intfloat/e5-mistral-7b-instruct-GGUF:Q4_K_M") is True

    modelli = [_m("gemma4:e4b", 5.0), _m("alias-opaco:7b", 4.0, _info(capacita=["embedding"]))]
    c = hardware.consiglia(_hw(32, 16), modelli)
    memoria = {"gemma4:e4b": 5.0, "alias-opaco:7b": 4.0}
    assert hardware.secondo_modello(c, "chat", "gemma4:e4b", list(memoria), _hw(32, 16), memoria) is None
