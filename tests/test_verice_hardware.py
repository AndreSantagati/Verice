"""Rilevamento del computer, fascia e consiglio dei modelli (src/verice/hardware.py)."""
import pytest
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


# ── invariante fisico della stima di memoria (15/12) ──────────────────────────

def _catalogo_info(tag):
    v = hardware.CATALOGO_DOWNLOAD[tag]
    return v["byte"], v["info"]


@pytest.mark.parametrize("finestra", [2048, 8192, 16384, 32768])
@pytest.mark.parametrize("kv_type", ["f16", "q8_0", "q4_0"])
@pytest.mark.parametrize("con_metadati", [True, False])
def test_la_stima_non_scende_mai_sotto_il_peso_del_file(finestra, kv_type, con_metadati):
    for tag in hardware.CATALOGO_DOWNLOAD:
        byte, info = _catalogo_info(tag)
        info = info if con_metadati else {}
        mem, _ = hardware.memoria_modello(tag, byte, info, finestra, kv_type)
        kv_min = hardware.kv_gib(info, finestra, kv_type) or 0.0
        assert mem >= byte / GIB + kv_min + 0.30 - 1e-9, (tag, finestra, kv_type)


@pytest.mark.parametrize("finestra", [8192, 16384, 32768])
@pytest.mark.parametrize("kv_type", ["f16", "q8_0"])
@pytest.mark.parametrize("con_metadati", [True, False])
def test_il_12b_occupa_sempre_piu_dell_e4b(finestra, kv_type, con_metadati):
    """Il caso segnalato: gemma4:12b (8,02 GB su disco) risultava stimato meno di gemma4:e4b (6,58 GB)
    perché la misura storica (7,6 GiB) è più bassa del peso attuale del file."""
    stime = {}
    for tag in ("gemma4:e4b", "gemma4:12b"):
        byte, info = _catalogo_info(tag)
        stime[tag] = hardware.memoria_modello(tag, byte, info if con_metadati else {}, finestra, kv_type)[0]
    assert stime["gemma4:12b"] > stime["gemma4:e4b"]
    assert stime["gemma4:12b"] >= 8.02e9 / GIB


def test_se_vince_il_pavimento_la_provenienza_non_dice_misurata():
    byte, info = _catalogo_info("gemma4:12b")
    assert hardware.memoria_modello("gemma4:12b", byte, info)[1] == "stimata dal peso del file"
    assert hardware.memoria_modello("gemma4:12b", byte, info, 8192, "q8_0")[1] == "stimata dal peso del file (KV q8_0)"
    # Dove la misura sta sopra il peso del file resta una misura.
    byte, info = _catalogo_info("gemma4:e4b")
    assert hardware.memoria_modello("gemma4:e4b", byte, info) == (8.5, "misurata")


# ── primo avvio: si guarda la RAM libera adesso, non solo quella montata (15/12) ─

# Il PC Windows della segnalazione: 16 GB montati, 6,32 GiB liberi con le solite applicazioni aperte.
OPTIPLEX = {"sistema": "Windows", "cpu": "Intel Core i5", "thread": 12, "ram_gib": 15.69, "ram_libera_gib": 6.32,
            "gpu": [], "memoria_unificata": False, "disco_libero_gib": 200.0}
PICCOLI = {"qwen3.5:4b", "qwen3.5:2b", "granite4.2:3b"}


def test_optiplex_non_propone_un_modello_che_non_sta_nella_ram_libera():
    d = hardware.suggerisci_primo_modello(OPTIPLEX, [])
    assert d["fascia"] == "T1" and d["da_scaricare"] is True
    assert d["modello"] in PICCOLI and d["modello"] != "gemma4:e4b"
    assert d["memoria_gib"] <= 6.32 * 0.90 and d["avviso"] == ""
    # È il primo di preferenze_cpu che entra, non uno a caso.
    cpu = hardware.PREFERENZE_CPU["chat"]
    prima = cpu[:next(i for i, p in enumerate(cpu) if d["modello"].startswith(p))]
    for tag, v in hardware.CATALOGO_DOWNLOAD.items():
        if any(tag.startswith(p) for p in prima):
            assert hardware.memoria_modello(tag, v["byte"], v["info"], 8192)[0] > 6.32 * 0.90


def test_consigliati_al_massimo_tre_ordinati_e_tutti_dentro_la_ram_libera():
    d = hardware.suggerisci_primo_modello(OPTIPLEX, [])
    voci = d["consigliati"]
    assert 2 <= len(voci) <= 3
    assert voci[0]["modello"] == d["modello"] and [v["consigliato"] for v in voci] == [True] + [False] * (len(voci) - 1)
    assert voci[0]["etichetta"].startswith("Consigliato")
    assert len({v["modello"] for v in voci}) == len(voci) == len({v["etichetta"] for v in voci})
    for v in voci:
        assert set(v) == {"modello", "nome", "etichetta", "byte", "memoria_gib", "consigliato"}
        assert v["memoria_gib"] <= 6.32 * 0.90 + 0.05 and v["byte"] > 0
    for gergo in ("T0", "T1", "Q4", "KV", "tok/s", "BFCL", "IFEval"):
        assert gergo not in d["motivo"] + "".join(v["etichetta"] + v["nome"] for v in voci)


def test_con_ram_libera_abbondante_resta_il_modello_della_fascia():
    d = hardware.suggerisci_primo_modello({**OPTIPLEX, "ram_libera_gib": 12.5}, [])
    assert d["modello"] == "gemma4:e4b" and d["avviso"] == ""
    assert hardware.suggerisci_primo_modello({**OPTIPLEX, "ram_libera_gib": None}, [])["modello"] == "gemma4:e4b"


def test_se_non_entra_niente_propone_il_piu_leggero_e_chiede_di_chiudere_qualcosa():
    d = hardware.suggerisci_primo_modello({**OPTIPLEX, "ram_libera_gib": 0.9}, [])
    stime = {t: hardware.memoria_modello(t, v["byte"], v["info"], 8192)[0] for t, v in hardware.CATALOGO_DOWNLOAD.items()}
    assert d["modello"] == min(stime, key=stime.get)
    assert d["avviso"] == "Chiudi qualche applicazione per liberare RAM prima di avviarlo."
    assert [v["modello"] for v in d["consigliati"]] == [d["modello"]]


def test_con_la_gpu_o_la_memoria_unificata_la_ram_libera_non_cambia_la_proposta():
    for hw in (_hw(64, _nvidia(16)), _hw(16, _nvidia(8)), _hw(24, unificata=True)):
        prima = hardware.modello_da_scaricare(hw, [])
        dopo = hardware.suggerisci_primo_modello({**hw, "ram_libera_gib": 1.0}, [])
        assert dopo["modello"] == prima["modello"] and dopo["avviso"] == ""
        assert 1 <= len(dopo["consigliati"]) <= 3 and dopo["consigliati"][0]["modello"] == prima["modello"]


def test_un_modello_piccolo_gia_installato_basta_anche_se_la_ram_libera_cambia():
    for libera in (6.32, 12.5, 0.9):
        hw = {**OPTIPLEX, "ram_libera_gib": libera}
        for installato in ("qwen3.5:2b", "granite4.2:3b", "gemma4:e4b-t1"):
            d = hardware.suggerisci_primo_modello(hw, [installato])
            assert d["installato"] == installato and d["da_scaricare"] is False
        # lfm3:1.7b è uscito dal catalogo dopo la misura Fase 1: averlo non basta più.
        for estraneo in ("llama3:8b", "lfm3:1.7b"):
            assert hardware.suggerisci_primo_modello(hw, [estraneo])["da_scaricare"] is True


# ── vetrina: i modelli del catalogo valutati per questo PC (15/12) ────────────

def test_vetrina_stima_alla_finestra_interattiva_e_dice_come_gira():
    voci = hardware.vetrina_catalogo(OPTIPLEX, ["granite4.2:3b"])
    per_tag = {v["tag"]: v for v in voci}
    assert set(per_tag) == set(hardware.CATALOGO_DOWNLOAD)
    for tag, v in per_tag.items():
        byte, info = _catalogo_info(tag)
        assert v["memoria_gib"] == round(hardware.memoria_modello(tag, byte, info, 8192)[0], 1)    # non 32768
        assert v["memoria_gib"] >= round(byte / GIB, 1)
    assert per_tag["gemma4:e4b"]["compatibilita"] == "poca_ram" and per_tag["gemma4:e4b"]["per_questo_pc"] is True
    assert per_tag["qwen3.5:2b"]["compatibilita"] == "cpu_veloce"
    assert per_tag["devstral-small-2:24b"]["compatibilita"] == "non_entra"
    assert per_tag["devstral-small-2:24b"]["per_questo_pc"] is False
    assert per_tag["granite4.2:3b"]["installato"] == "granite4.2:3b" and per_tag["qwen3.5:2b"]["installato"] is None
    # Un solo consigliato, il primo della lista, lo stesso della scheda di primo avvio.
    assert [v["tag"] for v in voci if v["consigliato"]] == [hardware.suggerisci_primo_modello(OPTIPLEX, [])["modello"]]
    assert voci[0]["consigliato"]
    # Prima quelli per questo PC, poi gli altri.
    ordine = [v["per_questo_pc"] for v in voci]
    assert ordine == sorted(ordine, reverse=True)


def test_vetrina_su_gpu_e_compiti():
    per_tag = {v["tag"]: v for v in hardware.vetrina_catalogo(_hw(64, _nvidia(16)), [])}
    assert per_tag["gemma4:12b"]["compatibilita"] == "gpu"
    assert per_tag["gemma4:26b-a4b-it-qat"]["compatibilita"] == "mista"
    assert "codice" in per_tag["devstral-small-2:24b"]["compiti"]
    assert {"chat", "documenti"} <= set(per_tag["gemma4:26b-a4b-it-qat"]["compiti"])
    for v in per_tag.values():
        assert v["compiti"] and set(v["compiti"]) <= {"chat", "codice", "sicurezza", "documenti"}


def test_ram_libera_adesso_rilegge_solo_la_memoria(monkeypatch):
    monkeypatch.setattr(hardware, "_ram_windows", lambda: (15.69, 6.32))
    assert hardware.ram_libera("Windows") == 6.32
    monkeypatch.setattr(hardware, "_leggi", lambda p: "MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\n")
    assert hardware.ram_libera("Linux") == 8.0
    monkeypatch.setattr(hardware, "_esegui", lambda *a, **k: "")
    assert hardware.ram_libera("Darwin") is None


# ---------- banco di riferimento (Fase 6b) ----------

def _per_compito(hw, *modelli):
    return {x["compito"]: x for x in hardware.consiglia(hw, list(modelli))["compiti"]}


def test_il_banco_non_fa_misurato_ma_compare_nella_nota():
    per = _per_compito(_hw(64, _nvidia(16)), {"nome": "qwen3.5:9b", "dimensione": int(6.0 * GIB)})
    r = per["rapporto"]
    assert r["modello"] == "qwen3.5:9b" and not r["misurato"] and r["evidenze"] == []
    assert (r["banco"]["prova_lunga"], r["banco"]["voto"], r["banco"]["minimo"], r["banco"]["massimo"]) == \
        ("documento_32k", 62.5, 29.5, 62.5)
    assert ("Sul banco di riferimento (GPU 16 GB, T3), documento lungo 32K: 62,5 su 100, da 29,5 a 62,5 in "
            "3 varianti. Sono prove, non un lavoro completo.") in r["nota"]
    assert per["codice"]["banco"]["prova_lunga"] == "strumenti" and per["chat"]["banco"]["prova_lunga"] == "documento_16k"
    assert not any(x["misurato"] for x in per.values())


def test_il_banco_si_aggiunge_alle_misure_vere_senza_contare_come_esecuzione():
    per = _per_compito(_hw(64, _nvidia(24)), {"nome": "gemma4:26b-a4b-it-qat", "dimensione": int(13 * GIB)})
    r = per["rapporto"]
    assert r["misurato"] and all(e.get("prova") != "banco" for e in r["evidenze"])
    assert r["nota"].startswith("Misurato sulla tua fascia (T3): 4 esecuzioni; anche su T1, T2. Sul banco")


def test_su_un_altra_fascia_il_banco_lo_dice():
    per = _per_compito(_hw(32, _nvidia(8)), {"nome": "qwen3.5:4b", "dimensione": int(3.4 * GIB)})
    assert per["chat"]["banco"] is not None
    assert "in 3 varianti, non sulla tua fascia (T2). Sono prove" in per["chat"]["nota"]


@pytest.mark.parametrize("nome,digest,trovato", [
    ("qwen3.5:9b", "", True),
    ("Gemma4:12B", "", True),
    ("qwen3.5:9b", "56671c2ab938" + "0" * 52, True),
    ("qwen3.5:9b", "ffffffffffff" + "0" * 52, False),       # pesi riscaricati diversi
    ("qwen4:35b-a3b", "", False),                           # stessa famiglia, altra quantizzazione
    ("qwen3.5:9b-t2", "", False),                           # Modelfile derivato
])
def test_il_banco_si_abbina_per_nome_esatto_e_pesi(nome, digest, trovato):
    m = {"nome": nome, "info": {"verice.digest": digest} if digest else None}
    assert (hardware._banco_di(m, "rapporto", [m]) is not None) is trovato
    assert hardware._nome_banco("Gemma4:Latest") == "gemma4"


def test_i_voti_del_banco_coincidono_con_il_file_pubblicato():
    import json
    import statistics
    from pathlib import Path
    radice = Path(__file__).resolve().parents[1]
    for banco in hardware.BANCO_RIFERIMENTO:
        assert (radice / banco["fonte"]).is_file()
        dati = json.loads((radice / banco["fonte"]).with_suffix(".json").read_text(encoding="utf-8"))
        assert dati["completo"] and banco["esecuzioni"] == dati["esecuzioni_chieste"] == 3
        for modello, voti in banco["modelli"].items():
            esecuzioni = dati["modelli"][modello]["esecuzioni"]
            assert len(esecuzioni) == 3 and not any(e["disturbi"] for e in esecuzioni), modello
            assert {e["impronta_pesi"] for e in esecuzioni} == {voti["impronta"]}
            for prova in ("documento_16k", "documento_32k", "strumenti"):
                x = [e["lunghe"][prova]["punteggio"] for e in esecuzioni]
                assert voti[prova] == (statistics.median(x), min(x), max(x)), (modello, prova)


def test_la_prova_del_banco_per_compito_segue_i_pesi_lunghi():
    from verice import calibrazione as C
    for compito in hardware.COMPITI_CATALOGO:
        famiglia = C.PESI_LUNGHI[compito][0]
        attesa = "strumenti" if famiglia == "strumenti" else \
            "documento_32k" if compito in C.COMPITI_32K else "documento_16k"
        assert hardware._PROVA_BANCO[compito] == attesa, compito
