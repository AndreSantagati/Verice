"""Blocco 1 della spina dorsale: finestra di contesto a gradini (num_ctx), cache KV e
priorità della VRAM nel consiglio dei modelli. Offline: server di modelli finti."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import hardware, motori, server
from verice import vestiti as V
from verice.conversazioni import Archivio
from verice.server import crea_app
from verice.vestiti.codice import codice
from verice.vestiti.codice import plugin as plugin_codice

GIB = 2 ** 30
OLLAMA = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})
LMSTUDIO = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen"])

# Architettura «llama» senza finestra scorrevole: 4 GiB di cache KV f16 a 32k, 1 GiB a 8k.
INFO_LLAMA = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count": 32,
              "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}


def _hw(ram=32.0, vram=None):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _client(gestore):
    return httpx.Client(transport=httpx.MockTransport(gestore))


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── gradini di num_ctx ────────────────────────────────────────────────────────

@pytest.mark.parametrize("stimati,margine,minimo,atteso", [
    (100, 2048, None, 8192),
    (4096, 2048, None, 8192),          # 6144 = esattamente il 75% di 8192
    (4097, 2048, None, 16384),
    (10240, 2048, None, 16384),        # 12288 = 75% di 16384
    (10241, 2048, None, 32768),
    (200_000, 2048, None, 32768),      # non ci sta in nessun gradino: il più grande
    (100, 2048, 16384, 16384),         # mai sotto la finestra già raggiunta
    (100, 2048, 32768, 32768),
    (100, 6144, 20000, 20000),         # un minimo fuori gradino resta com'è
    (20000, 2048, 20000, 32768),       # e sale al gradino successivo se serve
    (100, 2048, 65536, 65536),         # sopra l'ultimo gradino resta quello
])
def test_gradini_della_finestra(stimati, margine, minimo, atteso):
    assert motori.finestra_a_gradini(stimati, margine, minimo) == atteso


def test_i_gradini_non_scendono_mai():
    precedente = 0
    for stimati in (100, 9000, 100, 30000, 100):
        precedente = motori.finestra_a_gradini(stimati, 2048, precedente)
        assert precedente >= 8192
    assert precedente == 32768


# ── num_ctx inviato solo a Ollama ─────────────────────────────────────────────

def test_ollama_riceve_options_num_ctx_esplicito():
    corpi = []

    def g(req):
        corpi.append(json.loads(req.content))
        return httpx.Response(200, content=json.dumps(
            {"message": {"content": "ok"}, "done": True, "done_reason": "stop"}).encode())
    ev = list(motori.chat_stream(OLLAMA, "gemma4:e4b", [{"role": "user", "content": "ciao"}],
                                 client=_client(g), finestra=8192))
    assert corpi[0]["options"]["num_ctx"] == 8192
    assert ev[-1]["finestra"] == 8192


def test_lm_studio_e_llama_server_non_ricevono_campi_di_finestra():
    corpi = []

    def g(req):
        corpi.append(json.loads(req.content))
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                                           b"data: [DONE]\n\n")
    list(motori.chat_stream(LMSTUDIO, "qwen", [{"role": "user", "content": "ciao"}], client=_client(g), finestra=8192))
    testo = json.dumps(corpi[0])
    assert "num_ctx" not in testo and "options" not in corpi[0]


# ── server: gradini della chat e minimo dei vestiti ───────────────────────────

def _app(tmp_path, vestiti=None, motori_trovati=(OLLAMA,), **kw):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_trovati), docker=False,
                   rileva_hardware=lambda: _hw(32, 8), info=lambda m, n: {},
                   cartella_vestiti=vestiti if vestiti is not None else V.CARTELLA_INTERNI, **kw)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


@pytest.fixture
def finestre(monkeypatch):
    """chat_stream finto: registra la finestra chiesta e la restituisce come fa Ollama."""
    viste = []

    def finto(motore, modello, messaggi, **kw):
        viste.append(kw.get("finestra"))
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra") if motore.tipo == "ollama" else None,
               "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", finto)
    return viste


def test_chat_sceglie_il_gradino_e_lo_salva(tmp_path, finestre):
    c = _app(tmp_path)
    breve = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": breve, "testo": "ciao"})
    lunga = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": lunga, "testo": "x" * 30000})     # ~8.600 token stimati
    assert finestre == [8192, 16384]
    salvati = [m.get("num_ctx") for m in c.get(f"/api/conversazioni/{lunga}").json()["messaggi"]]
    assert salvati == [None, 16384]


def test_chat_non_scende_sotto_la_finestra_gia_raggiunta(tmp_path, finestre):
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    Archivio(tmp_path / "dati").aggiungi(cid, "assistente", "risposta lunga di prima", num_ctx=32768)
    c.post("/api/chat", json={"conversazione": cid, "testo": "ciao"})
    assert finestre == [32768]


def test_chat_su_lm_studio_non_dimensiona_la_finestra(tmp_path, finestre):
    c = _app(tmp_path, motori_trovati=(LMSTUDIO,))
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", "motore_tipo": "openai",
                              "motore_url": LMSTUDIO.url, "modello": "qwen"})
    assert finestre == [None]
    assert "num_ctx" not in c.get(f"/api/conversazioni/{cid}").json()["messaggi"][-1]


PLUGIN_FINESTRA = '''
def esegui(contesto):
    yield {"tipo": "testo", "testo": f"num_ctx={contesto.num_ctx}"}
    yield {"tipo": "fine", "avvisi": [], "num_ctx": contesto.num_ctx}
'''


def test_vestito_parte_dal_num_ctx_del_manifest_e_non_scende(tmp_path):
    base = tmp_path / "vestiti"
    d = base / "prova"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({
        "id": "prova", "nome": "Prova", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
        "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "codice", "num_ctx": 16384}),
        encoding="utf-8")
    (d / "plugin.py").write_text(PLUGIN_FINESTRA, encoding="utf-8")
    c = _app(tmp_path, vestiti=base)
    cid = c.post("/api/conversazioni", json={"modo": "prova"}).json()["id"]
    testi = lambda r: "".join(e["testo"] for e in _eventi(r) if e["tipo"] == "testo")
    assert testi(c.post("/api/chat", json={"conversazione": cid, "testo": "a", "modo": "prova"})) == "num_ctx=16384"
    Archivio(tmp_path / "dati").aggiungi(cid, "assistente", "dopo una riparazione lunga", num_ctx=32768)
    assert testi(c.post("/api/chat", json={"conversazione": cid, "testo": "b", "modo": "prova"})) == "num_ctx=32768"
    voce = next(v for v in c.get("/api/vestiti").json()["vestiti"] if v["id"] == "prova")
    assert voce["num_ctx"] == 16384


# ── manifest ──────────────────────────────────────────────────────────────────

BASE = {"id": "prova", "nome": "Prova", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
        "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat"}


@pytest.mark.parametrize("valore", [True, "16384", 1024, 200_000, 16384.0])
def test_num_ctx_non_valido_scarta_il_manifest(valore):
    with pytest.raises(V.ErroreManifest, match="num_ctx"):
        V.valida_manifest(BASE | {"num_ctx": valore}, "prova")


def test_num_ctx_dei_vestiti_interni():
    manifest = {vid: V.leggi_manifest(V.CARTELLA_INTERNI / vid) for vid in ("codice", "grc")}
    assert {vid: m.get("num_ctx") for vid, m in manifest.items()} == {"codice": 16384, "grc": 32768}
    from verice.vestiti.grc import rapporto
    assert manifest["grc"]["num_ctx"] == rapporto.FINESTRA      # il manifest dice il vero


# ── Programmatore: una finestra sola per triage e candidati ───────────────────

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
TRIAGE_OK = json.dumps({"procedi": True, "premesse_errate": [], "dati_mancanti": [], "limiti_sandbox": [],
                        "risposta_utente": ""})


def _modello_finto(monkeypatch, risposte=None):
    chiamate = []
    risposte = iter(risposte) if risposte else None

    def finto(motore, modello, messaggi, **kw):
        chiamate.append(kw)
        if kw.get("schema") is not None:
            return TRIAGE_OK, {"motivo": "stop"}
        return (next(risposte) if risposte else RISPOSTA), {"motivo": "stop"}
    monkeypatch.setattr(codice, "chat_completa", finto)
    return chiamate


def test_programmatore_usa_una_finestra_fissa(monkeypatch):
    chiamate = _modello_finto(monkeypatch)
    fine = list(codice.risolvi(OLLAMA, "m", "somma due numeri", docker=False, num_ctx=16384))[-1]
    assert [c.get("finestra") for c in chiamate] == [16384, 16384]           # triage + candidato
    assert fine["dettagli"]["num_ctx"] == 16384


def test_programmatore_senza_num_ctx_lascia_decidere_motori(monkeypatch):
    chiamate = _modello_finto(monkeypatch)
    fine = list(codice.risolvi(OLLAMA, "m", "somma", docker=False))[-1]
    assert all(c.get("finestra") is None for c in chiamate)
    assert fine["dettagli"]["num_ctx"] is None


def test_riparazione_sale_di_gradino_solo_se_serve(monkeypatch):
    lungo = "    # " + "x" * 60000 + "\n"           # ~17k token di codice da correggere
    candidati = [RISPOSTA.replace("return a + b", f"return a + b  # C{i} \n{lungo}") for i in (1, 2, 3)]
    chiamate = _modello_finto(monkeypatch, candidati + [RISPOSTA.replace("return a + b", "return a + b  # C9 ")])

    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("# C")[1].split()[0])
        return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "passato" if i == 9 else "fallito"}
                                                for m in moduli}}
    fine = list(codice.risolvi(OLLAMA, "m", "somma", docker=True, esegui=esegui, num_ctx=16384,
                               modalita="approfondita"))[-1]
    finestre = [c.get("finestra") for c in chiamate]
    assert finestre[:4] == [16384] * 4 and finestre[4] == 32768             # triage, 3 candidati, riparazione
    assert fine["dettagli"]["num_ctx"] == 32768


@pytest.mark.parametrize("motore,atteso", [(OLLAMA, 16384), (LMSTUDIO, None)])
def test_plugin_codice_passa_num_ctx_solo_a_ollama(monkeypatch, motore, atteso):
    visti = {}

    def finto(*a, **kw):
        visti.update(kw)
        yield {"tipo": "risultato", "testo": "ok", "dettagli": {"num_ctx": kw["num_ctx"]}}
    monkeypatch.setattr(plugin_codice.codice, "risolvi", finto)
    ev = list(plugin_codice.Programmatore().esegui(
        V.Contesto("c", "somma", [], motore, "m", 4096, num_ctx=16384)))
    assert visti["num_ctx"] == atteso and ev[-1]["num_ctx"] == atteso


# ── cache KV ──────────────────────────────────────────────────────────────────

def test_kv_gib_f16_q8_q4():
    f16 = hardware.kv_gib(INFO_LLAMA)
    assert abs(f16 - 4.0) < 1e-9                                          # 32 × 32768 × 8 × 256 × 2 byte
    assert abs(hardware.kv_gib(INFO_LLAMA, kv_type="q8_0") - 4.0 * 34 / 64) < 1e-9
    assert abs(hardware.kv_gib(INFO_LLAMA, kv_type="q4_0") - 4.0 * 18 / 64) < 1e-9
    assert abs(hardware.kv_gib(INFO_LLAMA, 8192, "q8_0") - 1.0 * 34 / 64) < 1e-9
    with pytest.raises(ValueError):
        hardware.kv_gib(INFO_LLAMA, kv_type="q5_1")


def test_memoria_misurata_solo_nella_configurazione_misurata():
    assert hardware.memoria_modello("gemma4:12b", 1, INFO_LLAMA) == (7.6, "misurata")
    mem, prov = hardware.memoria_modello("gemma4:12b", 1, INFO_LLAMA, 8192)
    assert prov == "stimata dalla misura" and abs(mem - (7.6 - 4.0 + 1.0)) < 1e-9
    mem, prov = hardware.memoria_modello("gemma4:12b", 1, INFO_LLAMA, kv_type="q8_0")
    assert prov == "stimata dalla misura (KV q8_0)" and abs(mem - (7.6 - 4.0 + 4.0 * 34 / 64)) < 1e-9
    assert hardware.memoria_modello("gemma4:12b", 1, None, 8192) == (7.6, "misurata a 32k, per eccesso")
    mem, prov = hardware.memoria_modello("ignoto", 5 * GIB, INFO_LLAMA, kv_type="q8_0")
    assert prov == "stimata (KV q8_0)" and abs(mem - (5 + 4.0 * 34 / 64 + 0.3)) < 1e-9


@pytest.mark.parametrize("env,tipo,parola", [
    ({}, "f16", "default"),
    ({"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}, "q8_0", "q8_0"),
    ({"OLLAMA_FLASH_ATTENTION": "true", "OLLAMA_KV_CACHE_TYPE": "Q4_0"}, "q4_0", "q4_0"),
    ({"OLLAMA_KV_CACHE_TYPE": "q8_0"}, "f16", "ignorata"),                   # senza flash attention
    ({"OLLAMA_FLASH_ATTENTION": "0", "OLLAMA_KV_CACHE_TYPE": "q8_0"}, "f16", "ignorata"),
    ({"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q5_1"}, "f16", "non riconosciuta"),
])
def test_kv_rilevata_dalle_variabili(env, tipo, parola):
    kv = hardware.kv_rilevata(env)
    assert kv["tipo"] == tipo and parola in kv["spiegazione"]


# ── consiglio: VRAM prima del misto per chat e codice ─────────────────────────

GRANDE = {"nome": "gemma4:26b-a4b-it-qat", "dimensione": int(14.6 * GIB)}     # misto su 8 GB a ogni finestra
PICCOLO = {"nome": "qwen3.5:9b", "dimensione": int(4.5 * GIB)}                # 5,95 GiB: tutto in VRAM
# Densi: su 7 GiB di VRAM (5,5 utili) il 12b (7,6 GiB) e devstral (14 GiB) girano misti, qwen (5,4) no.
DENSI = [{"nome": "gemma4:12b", "dimensione": int(7.0 * GIB)},
         {"nome": "devstral-small-2:24b", "dimensione": int(14.0 * GIB)},
         {"nome": "qwen3.5:9b", "dimensione": int(4.0 * GIB)}]


def test_gpu_prima_di_mista_su_chat_e_codice_non_sul_rapporto():
    # L'ordine è fissato qui: il test riguarda la regola della memoria, non le preferenze del catalogo.
    cat = hardware.prepara_catalogo(hardware.CATALOGO)
    cat["preferenze"]["rapporto"] = ["gemma4:12b", "qwen3.5:9b"]
    c = hardware.consiglia(_hw(32, 7), DENSI, cat=cat)
    per = {x["compito"]: x for x in c["compiti"]}
    assert (per["chat"]["modello"], per["chat"]["dove"]) == ("qwen3.5:9b", "gpu")
    assert (per["codice"]["modello"], per["codice"]["dove"]) == ("qwen3.5:9b", "gpu")
    assert (per["rapporto"]["modello"], per["rapporto"]["dove"]) == ("gemma4:12b", "mista")
    assert {x["compito"]: x["finestra"] for x in c["compiti"]} == {"chat": 8192, "codice": 16384, "rapporto": 32768,
                                                                  "sicurezza_analisi": 16384, "sicurezza_report": 16384}


def test_moe_con_pochi_attivi_vale_come_in_vram_anche_misto():
    # Decisione dell'autore del 7/12: il 26B-A4B misto vale come «in VRAM». Dall'11/12 conta solo
    # dove il profilo lo mette prima del modello in VRAM: in chat (senza il 12b) sì, nel codice
    # qwen3.5:9b lo precede e vince.
    c = hardware.consiglia(_hw(32, 8), [GRANDE, PICCOLO])
    per = {x["compito"]: (x["modello"], x["dove"]) for x in c["compiti"]}
    assert {k: per[k] for k in ("chat", "codice", "rapporto")} == {
        "chat": ("gemma4:26b-a4b-it-qat", "mista"), "codice": ("qwen3.5:9b", "gpu"),
        "rapporto": ("gemma4:26b-a4b-it-qat", "mista")}


def test_senza_modelli_in_vram_si_ripiega_sul_misto():
    c = hardware.consiglia(_hw(32, 8), [GRANDE])
    per = {x["compito"]: x for x in c["compiti"]}
    assert per["chat"]["dove"] == per["codice"]["dove"] == "mista"


def test_ogni_compito_si_valuta_alla_sua_finestra_e_con_la_sua_cache():
    # 5 GiB di file + KV llama: 6,3 GiB a 8k (VRAM), 7,3 a 16k e 9,3 a 32k (misto) su 6,5 GiB utili.
    m = {"nome": "qwen3.5:9b", "dimensione": 5 * GIB, "info": INFO_LLAMA}
    per = {x["compito"]: x["dove"] for x in hardware.consiglia(_hw(32, 8), [m])["compiti"]}
    assert per == {"chat": "gpu", "codice": "mista", "rapporto": "mista", "sicurezza_analisi": "mista",
                   "sicurezza_report": "mista"}
    # Con la cache q8_0 anche il codice a 16k entra in VRAM (5 + 1,06 + 0,3 GiB).
    per = {x["compito"]: x["dove"] for x in hardware.consiglia(_hw(32, 8), [m], "q8_0")["compiti"]}
    assert per == {"chat": "gpu", "codice": "gpu", "rapporto": "mista", "sicurezza_analisi": "gpu",
                   "sicurezza_report": "gpu"}


def test_suggerimento_kv_solo_con_f16_e_modelli_misti():
    m = {"nome": "qwen3.5:9b", "dimensione": int(3.8 * GIB), "info": INFO_LLAMA}   # 32k: 8,1 f16, 6,2 q8_0
    s = hardware.consiglia(_hw(32, 8), [m])["suggerimento_kv"]
    assert s["misti"] == ["qwen3.5:9b"] and s["in_vram_con_q8_0"] == ["qwen3.5:9b"]
    assert s["variabili"] == {"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}
    assert hardware.consiglia(_hw(32, 8), [m], "q8_0")["suggerimento_kv"] is None
    assert hardware.consiglia(_hw(32, 8), [PICCOLO])["suggerimento_kv"] is None


def test_api_hardware_riporta_la_cache_rilevata(tmp_path):
    kv = {"tipo": "q8_0", "flash_attention": True, "spiegazione": "prova"}
    d = _app(tmp_path, rileva_kv=lambda: kv).get("/api/hardware").json()
    assert d["kv"] == kv and d["kv_tipo"] == "q8_0" and d["suggerimento_kv"] is None
