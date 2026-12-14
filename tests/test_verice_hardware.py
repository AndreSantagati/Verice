"""Rilevamento del computer, fascia e consiglio dei modelli (src/verice/hardware.py)."""
from fastapi.testclient import TestClient

from verice import hardware
from verice.motori import Motore
from verice.server import crea_app

GIB = 2 ** 30

# model_info di gemma4:12b come lo restituisce Ollama 0.40.15 (/api/show, 5/12/2026), ridotto.
INFO_GEMMA12 = {
    "general.architecture": "gemma4",
    "gemma4.block_count": 48,
    "gemma4.attention.head_count": 16,
    "gemma4.attention.head_count_kv": [8, 8, 8, 8, 8, 1],
    "gemma4.attention.key_length": 512, "gemma4.attention.value_length": 512,
    "gemma4.attention.key_length_swa": 256, "gemma4.attention.value_length_swa": 256,
    "gemma4.attention.sliding_window": 1024,
    "gemma4.attention.sliding_window_pattern": [True, True, True, True, True, False],
    "gemma4.embedding_length": 3840,
}


def _hw(ram=16.0, gpu=None, unificata=False):
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2,
            "gpu": gpu or [], "memoria_unificata": unificata, "disco_libero_gib": 100.0}


def _nvidia(vram):
    return [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}]


def test_kv_gemma_con_finestra_scorrevole_vicina_alla_misura():
    # 8 strati globali (1 testa, 1024 dim) a 32k + 40 a finestra (8 teste, 512 dim) a 1024 token.
    kv = hardware.kv_gib(INFO_GEMMA12)
    assert abs(kv - (8 * 32768 * 1024 * 2 + 40 * 1024 * 8 * 512 * 2) / GIB) < 1e-9
    mem, prov = hardware.memoria_modello("sconosciuto:12b", int(7.0 * GIB), INFO_GEMMA12)
    assert prov == "stimata" and 7.6 <= mem <= 8.3       # misurata: 7,6 GiB


def test_kv_senza_finestra_usa_tutto_il_contesto():
    info = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count": 32,
            "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}
    assert abs(hardware.kv_gib(info) - 32 * 32768 * 8 * 256 * 2 / GIB) < 1e-9     # 4 GiB


def test_memoria_misurata_vale_anche_per_le_varianti():
    assert hardware.memoria_modello("gemma4:e4b", 1) == (8.5, "misurata")
    assert hardware.memoria_modello("gemma4:e4b-t1", 1) == (8.5, "misurata")
    assert hardware.memoria_modello("ignoto", None) == (None, "sconosciuta")
    assert hardware.memoria_modello("ignoto", 4 * GIB)[1] == "stimata grossolanamente"


def test_fasce():
    assert hardware.fascia(_hw(16))["codice"] == "T1"
    assert hardware.fascia(_hw(8))["codice"] == "T0"
    assert hardware.fascia(_hw(16, _nvidia(8)))["codice"] == "T2"
    assert hardware.fascia(_hw(32, _nvidia(16)))["codice"] == "T3"
    assert hardware.fascia(_hw(24, unificata=True))["codice"] == "T3"
    integrata = [{"nome": "AMD Radeon(TM) Graphics", "vram_gib": 4.0, "vram_libera_gib": None, "fonte": "registro"}]
    assert hardware.fascia(_hw(16, integrata))["codice"] == "T1"      # l'integrata non conta


def test_adattamento():
    t2 = _hw(16, _nvidia(8))
    assert hardware.adattamento(6.0, t2)["dove"] == "gpu"
    assert hardware.adattamento(12.0, t2)["dove"] == "mista"
    assert hardware.adattamento(30.0, t2)["dove"] == "non_entra"
    # Misurato il 5/12 sulla RTX 5080 con lo schermo: il 26B-A4B a 32k (14,7 GiB) va 12,1 sulla GPU.
    assert hardware.adattamento(14.7, _hw(62, _nvidia(16)))["dove"] == "mista"
    assert hardware.adattamento(8.5, _hw(16))["dove"] == "cpu"
    assert hardware.adattamento(14.0, _hw(16))["dove"] == "non_entra"
    assert hardware.adattamento(14.0, _hw(24, unificata=True))["dove"] == "gpu"
    assert hardware.adattamento(None, t2)["dove"] == "sconosciuto"


def test_consiglio_su_t1_preferisce_e4b_e_cita_le_prove():
    modelli = [{"nome": "gemma4:12b", "dimensione": int(7.0 * GIB)},
               {"nome": "gemma4:e4b", "dimensione": int(8.9 * GIB)},
               {"nome": "gemma4:26b-a4b-it-qat", "dimensione": int(14.6 * GIB)}]
    c = hardware.consiglia(_hw(16), modelli)
    assert c["fascia"]["codice"] == "T1"
    per = {x["compito"]: x for x in c["compiti"]}
    assert per["rapporto"]["modello"] == "gemma4:e4b" and per["rapporto"]["dove"] == "cpu"
    # Le esecuzioni si contano sulla fascia dell'utente, non sommando T1 e T3.
    assert per["rapporto"]["misurato"]
    assert per["rapporto"]["nota"] == ("Misurato sulla tua fascia (T1): 1 esecuzione, che da sola non basta "
                                       "a concludere; anche su T3.")
    assert per["chat"]["modello"] == "gemma4:e4b" and not per["chat"]["misurato"]
    assert [m["nome"] for m in c["modelli"] if m["dove"] == "non_entra"] == ["gemma4:26b-a4b-it-qat"]


def test_consiglio_su_t3_preferisce_il_26b():
    modelli = [{"nome": "gemma4:e4b", "dimensione": int(8.9 * GIB)},
               {"nome": "gemma4:26b-a4b-it-qat", "dimensione": int(13 * GIB)}]
    c = hardware.consiglia(_hw(64, _nvidia(24)), modelli)
    per = {x["compito"]: x for x in c["compiti"]}
    assert per["rapporto"]["modello"] == "gemma4:26b-a4b-it-qat" and per["rapporto"]["dove"] == "gpu"
    assert per["rapporto"]["nota"].startswith("Misurato sulla tua fascia (T3): 4 esecuzioni")


def test_consiglio_misurato_solo_altrove_lo_dice():
    c = hardware.consiglia(_hw(32, _nvidia(8)), [{"nome": "gemma4:e4b", "dimensione": int(8.9 * GIB)}])
    per = {x["compito"]: x for x in c["compiti"]}
    assert c["fascia"]["codice"] == "T2"
    assert per["rapporto"]["nota"].startswith("Misurato solo su T1, T3, non sulla tua fascia (T2)")


def test_consiglio_senza_modelli():
    c = hardware.consiglia(_hw(16), [])
    assert all(x["modello"] is None for x in c["compiti"])


def test_parsing_sonde():
    g = hardware._gpu_nvidia("NVIDIA GeForce RTX 4060, 8188, 7400\nriga rotta\n")
    assert len(g) == 1 and abs(g[0]["vram_gib"] - 8188 / 1024) < 1e-9
    tot, lib = hardware._ram_linux("MemTotal:       16303000 kB\nMemAvailable:    9000000 kB\n")
    assert abs(tot - 16303000 * 1024 / GIB) < 1e-9 and lib < tot


def test_rileva_non_esplode_sulla_macchina_reale():
    hw = hardware.rileva()
    assert hw["sistema"] and hw["thread"] and isinstance(hw["gpu"], list)


def test_endpoint_hardware(tmp_path):
    chiamate = {"rileva": 0, "info": 0}

    def rileva():
        chiamate["rileva"] += 1
        return _hw(16, _nvidia(8))

    def info(motore, nome):
        chiamate["info"] += 1
        return INFO_GEMMA12 if nome == "gemma4:12b" else {}

    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"], {"gemma4:12b": int(7 * GIB)})
    app = crea_app(tmp_path / "c", scopri_motori=lambda: [motore], docker=False, rileva_hardware=rileva, info=info)
    c = TestClient(app, base_url="http://127.0.0.1:7870")
    assert c.get("/api/hardware").status_code == 403          # manca l'header dell'app
    for _ in range(2):
        r = c.get("/api/hardware", headers={"X-Verice": "1"})
        assert r.status_code == 200
    d = r.json()
    # 7,6 GiB misurati contro ~7,2 utili su 8 GiB: su T2 il 12b a 32k non entra tutto nella VRAM.
    assert d["fascia"]["codice"] == "T2" and d["modelli"][0]["dove"] == "mista"
    assert chiamate == {"rileva": 1, "info": 1}                # entrambi in cache
