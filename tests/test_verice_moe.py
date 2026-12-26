"""MoE con gli esperti in RAM: ripartizione dei pesi, «moe_offload», motori che lo permettono.

Tutto offline: macchine finte, GGUF sintetici di pochi byte, Ollama è un httpx.MockTransport."""
import struct

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import gguf, motori
from verice import hardware as H
from verice.motori import Motore
from verice.server import crea_app

GIB = 2 ** 30
URL = "http://127.0.0.1:11434"


def _hw(ram, vram=None, unificata=False):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": unificata, "disco_libero_gib": 500.0}


# RAM e VRAM come le vede il sistema: un po' meno dei GB sulla scatola.
PC_16_64, PC_8_32, MAC_24, CPU_32 = _hw(62.0, 15.92), _hw(31.5, 8.0), _hw(24.0, unificata=True), _hw(31.5)


def _qwen_next():
    """80B-A3B con le dimensioni del config.json di Qwen/Qwen3-Coder-Next e il peso del tag Ollama (51,7 GB)."""
    a = "qwen3next"
    return int(51.7e9), {"general.architecture": a, "general.parameter_count": int(79.7e9), f"{a}.block_count": 48,
                         f"{a}.embedding_length": 2048, f"{a}.expert_count": 512, f"{a}.expert_used_count": 10,
                         f"{a}.expert_feed_forward_length": 512, f"{a}.attention.head_count": 16,
                         f"{a}.attention.head_count_kv": 2, f"{a}.attention.key_length": 256,
                         f"{a}.attention.value_length": 256, f"{a}.full_attention_interval": 4}


def _catalogo(tag):
    v = H.CATALOGO_DOWNLOAD[tag]
    return v["byte"], {**v["info"], "general.parameter_count": int(v["parametri_b"] * 1e9)}


MOE_35, MOE_80 = _catalogo("qwen3.6:35b"), _qwen_next()
DENSO_27, DENSO_12 = _catalogo("qwen3.8:27b"), _catalogo("gemma4:12b")


def _valuta(modello, hw, supporto=True, finestra=8192, kv="f16"):
    byte, info = modello
    mem, _ = H.memoria_modello("prova:x", byte, info, finestra, kv)
    return H.adattamento(mem, hw, H.ripartizione_moe(byte, info) if supporto else None)


# ---------- dove gira: macchine × modelli ----------

ATTESI = {          # (16+64, 8+32, Mac 24, solo CPU) con un motore che sa tenere gli esperti in RAM
    "moe_35b": (MOE_35, ("moe_offload", "moe_offload", "non_entra", "cpu")),
    "moe_80b": (MOE_80, ("moe_offload", "non_entra", "non_entra", "non_entra")),
    "denso_27b": (DENSO_27, ("mista", "mista", "mista", "cpu")),
    "denso_12b": (DENSO_12, ("gpu", "mista", "gpu", "cpu")),
}


@pytest.mark.parametrize("nome", ATTESI)
@pytest.mark.parametrize("finestra, kv", [(8192, "f16"), (8192, "q8_0"), (32768, "q8_0")])
def test_dove_gira_su_ogni_macchina(nome, finestra, kv):
    modello, attesi = ATTESI[nome]
    dove = tuple(_valuta(modello, hw, True, finestra, kv)["dove"] for hw in (PC_16_64, PC_8_32, MAC_24, CPU_32))
    assert dove == attesi


@pytest.mark.parametrize("nome", ATTESI)
def test_senza_un_motore_adatto_resta_tutto_come_prima(nome):
    modello, attesi = ATTESI[nome]
    for hw, con in zip((PC_16_64, PC_8_32, MAC_24, CPU_32), attesi):
        assert _valuta(modello, hw, False)["dove"] == ("mista" if con == "moe_offload" else con)


def test_il_limite_sulla_ram_vale_per_gli_esperti_che_restano_fuori():
    """Tutti gli esperti dell'80B superano il 70% della RAM utile, ma la VRAM libera ne prende una parte."""
    moe = H.ripartizione_moe(*MOE_80)
    limite = H.ram_utile(PC_16_64) * H.QUOTA_RAM_ESPERTI
    d = _valuta(MOE_80, PC_16_64)
    assert moe["esperti_gib"] > limite > d["esperti_in_ram_gib"] > 30
    assert _valuta(MOE_80, _hw(48.0, 15.92))["dove"] == "mista"      # meno RAM: il limite scatta


def test_se_i_fissi_non_stanno_in_vram_resta_mista():
    byte, info = MOE_35
    piccola = _hw(62.0, 4.5)                                         # 3 GiB utili, i fissi sono ~3,7
    assert _valuta((byte, info), piccola)["dove"] == "mista"


def test_la_velocita_e_solo_una_fascia_dichiarata_stimata():
    d = _valuta(MOE_35, PC_16_64)
    assert d["velocita_stimata"] == "scorrevole" and "stimata" in d["spiegazione"]
    assert "tok" not in d["spiegazione"].replace("token", "")
    byte, info = MOE_35
    senza = {k: v for k, v in info.items() if "expert_used_count" not in k}
    d = _valuta((byte, senza), PC_16_64)                             # esperti attivi ignoti: nessuna velocità
    assert d["dove"] == "moe_offload" and "velocita_stimata" not in d
    tutti = {**info, "qwen35moe.expert_used_count": 256}             # tutti attivi: legge troppi GB per token
    assert _valuta((byte, tutti), PC_16_64)["velocita_stimata"] == "lenta"


# ---------- ripartizione dei pesi ----------

def _info(arch, parametri, **chiavi):
    return {"general.architecture": arch, "general.parameter_count": parametri, **{f"{arch}.{k}": v for k, v in chiavi.items()}}


# Metadati da /api/show di Ollama 0.40.22 e parametri degli esperti contati sui tensori dei GGUF (18/12/2026).
VERI = [
    (_info("gemma4", 25233142046, block_count=30, embedding_length=2816, expert_count=128, expert_used_count=8,
           expert_feed_forward_length=704, feed_forward_length=2112), 22.84),
    (_info("gptoss", 20914757184, block_count=24, embedding_length=2880, expert_count=32, expert_used_count=4,
           feed_forward_length=2880), 19.11),
    (_info("inkling2_loop", 26070385152, block_count=24, embedding_length=2304, expert_count=128, expert_used_count=8,
           expert_feed_forward_length=1152, feed_forward_length=1152), 24.46),
    (_info("qwen4exp", 56376690560, block_count=41, embedding_length=2048, expert_count=256, expert_used_count=8,
           expert_feed_forward_length=512), 33.02),
    # Nemotron: 53 strati ma solo 24 con esperti (gli altri hanno 0), e due matrici per esperto invece di tre.
    (_info("nemotron_h_moe", 32913266240, block_count=53, embedding_length=2688, expert_count=128, expert_used_count=6,
           expert_feed_forward_length=1856, feed_forward_length=[0, 1856] * 24 + [0] * 5), 30.65),
]


@pytest.mark.parametrize("info, miliardi", VERI, ids=lambda x: x["general.architecture"] if isinstance(x, dict) else "")
def test_parametri_degli_esperti_dai_metadati_come_nei_tensori(info, miliardi):
    assert H._parametri_esperti(info, info["general.parameter_count"]) / 1e9 == pytest.approx(miliardi, abs=0.005)


def test_strati_densi_iniziali_non_hanno_esperti():
    info = _info("x", int(1e12), block_count=10, embedding_length=100, expert_count=4, expert_feed_forward_length=50)
    assert H._parametri_esperti({**info, "x.leading_dense_block_count": 3}, 1e12) == 7 * 4 * 3 * 100 * 50


def test_ripartizione_i_byte_veri_vincono_sulla_stima():
    byte, info = MOE_35
    stima = H.ripartizione_moe(byte, info)
    assert stima["provenienza"] == "stimata dai metadati" and stima["quota_attiva"] == 8 / 256
    assert stima["fissi_gib"] + stima["esperti_gib"] == pytest.approx(byte / GIB)
    vera = H.ripartizione_moe(byte, {**info, "verice.esperti_byte": 18 * GIB, "verice.ingresso_byte": GIB})
    assert vera["provenienza"] == "letta dal file" and (vera["esperti_gib"], vera["ingresso_gib"]) == (18, 1)
    assert vera["fissi_gib"] == pytest.approx(byte / GIB - 19)       # modulo delle immagini compreso


def test_ripartizione_dai_parametri_se_mancano_le_dimensioni():
    info = _info("ignota", None, expert_count=256, expert_used_count=8)
    r = H.ripartizione_moe(int(22e9), info, 36.0, 3.0)
    assert r["provenienza"] == "stimata dai parametri" and 17 < r["esperti_gib"] < 22e9 / GIB
    assert H.ripartizione_moe(int(22e9), info) is None               # senza parametri non si inventa


@pytest.mark.parametrize("tag", ["gemma4:e4b", "gemma4:e2b", "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB:Q4_K_M",
                                 "gemma4:12b", "qwen3.8:27b"])
def test_pochi_parametri_attivi_non_bastano_per_essere_un_moe(tag):
    v = H.CATALOGO_DOWNLOAD[tag]
    assert H.ripartizione_moe(v["byte"], v["info"], v["parametri_b"], v["parametri_attivi_b"]) is None


def test_i_moe_del_catalogo_dichiarano_gli_esperti():
    moe = {t for t, v in H.CATALOGO_DOWNLOAD.items()
           if H.ripartizione_moe(v["byte"], v["info"], v["parametri_b"], v["parametri_attivi_b"])}
    assert moe == {"gemma4:26b-a4b-it-qat", "gpt-oss:20b", "qwen3.6:35b", "qwen3-coder-next:q4_K_M"}


@pytest.mark.parametrize("vram,ram,atteso", [
    (12, 64, "moe_offload"), (15.92, 63, "moe_offload"), (24, 64, "moe_offload"),
    (8, 64, "mista"), (16, 48, "mista"), (12, 32, "non_entra"), (16, 32, "non_entra")])
def test_qwen3_coder_next_lo_decide_la_macchina_non_il_peso(vram, ram, atteso):
    """51,7 GB, ma nel GGUF gli esperti sono 46,7 GiB e il resto 1,5 (letto il 20/12/2026)."""
    tag = "qwen3-coder-next:q4_K_M"
    voce = H.CATALOGO_DOWNLOAD[tag]
    mem, _ = H.memoria_modello(tag, voce["byte"], voce["info"], 16384, "q8_0")
    assert H._adattamento_catalogo(voce, mem, _hw(ram, vram), True)["dove"] == atteso
    parti = H.ripartizione_moe(voce["byte"], voce["info"], voce["parametri_b"], voce["parametri_attivi_b"])
    assert parti["esperti_gib"] == pytest.approx(46.7, rel=0.05)           # la stima dai metadati contro il file vero


@pytest.mark.parametrize("guasto", [None, {}, {"general.architecture": 3}, {"general.architecture": "x", "x.expert_count": "8"},
                                    _info("x", 10, block_count=2, embedding_length=None, expert_count=8),
                                    _info("x", -5, block_count=10 ** 9, embedding_length=10, expert_count=8)])
def test_metadati_strani_non_fanno_cadere_niente(guasto):
    assert H.ripartizione_moe(int(5e9), guasto) is None
    assert H.ripartizione_moe(None, MOE_35[1]) is None


# ---------- consiglio ----------

def _installato(nome, modello, esperti=True):
    return {"nome": nome, "dimensione": modello[0], "info": modello[1], "esperti_in_ram": esperti}


def test_ordine_gpu_poi_esperti_in_ram_poi_mista():
    o = H._ORDINE_DOVE
    assert o["gpu"] < o["moe_offload"] < o["mista"] < o["cpu"] < o["sconosciuto"] < o["non_entra"]
    moe, misto = _installato("qwen3.6:35b", MOE_35), _installato("qwen3.8:27b", DENSO_27)
    piccolo = _installato("gemma4:12b", DENSO_12)

    def codice(*modelli):
        c = next(x for x in H.consiglia(PC_16_64, list(modelli), "q8_0")["compiti"] if x["compito"] == "codice")
        return c["modello"], c["dove"]
    prefissi = H.PREFERENZE["codice"]
    assert prefissi.index("qwen3.8:27b") < prefissi.index("qwen3.6:35b")       # l'ordine del catalogo direbbe l'altro
    assert codice(moe, misto) == ("qwen3.6:35b", "moe_offload")
    assert codice({**moe, "esperti_in_ram": False}, misto) == ("qwen3.8:27b", "mista")
    assert codice(moe, misto, piccolo) == ("gemma4:12b", "gpu")


def test_il_26b_non_arretra_rispetto_a_prima():
    """L'eccezione «misto_ammesso_interattivo» vale anche ora che il 26B risulta moe_offload."""
    m = _catalogo("gemma4:26b-a4b-it-qat")
    e4b = _catalogo("gemma4:e4b")
    for esperti, dove in ((True, "moe_offload"), (False, "mista")):
        c = H.consiglia(PC_16_64, [_installato("gemma4:26b-a4b-it-qat", m, esperti), _installato("gemma4:e4b", e4b)], "q8_0")
        per = {x["compito"]: (x["modello"], x["dove"]) for x in c["compiti"]}
        assert per["chat"] == per["rapporto"] == ("gemma4:26b-a4b-it-qat", dove)


def test_ripiego_fuori_dalle_preferenze_accetta_gli_esperti_in_ram():
    consiglio = {"compiti": [], "modelli": [{"nome": "x:1", "dove": "moe_offload"}]}
    assert H.modello_per_compito(consiglio, "chat")["dove"] == "moe_offload"


def test_vetrina_e_primo_avvio_seguono_il_motore():
    for hw in (PC_16_64, PC_8_32):
        per = {v["tag"]: v for v in H.vetrina_catalogo(hw, [], "q8_0", None, True)}
        assert per["qwen3.6:35b"]["compatibilita"] == "moe_offload" and per["qwen3.6:35b"]["per_questo_pc"]
        assert per["qwen3.8:27b"]["compatibilita"] == "mista"
        assert {v["tag"]: v for v in H.vetrina_catalogo(hw, [], "q8_0")}["qwen3.6:35b"]["compatibilita"] == "mista"
    d = H.suggerisci_primo_modello(PC_16_64, [], "q8_0", None, True)
    assert (d["modello"], d["dove"]) == ("gemma4:26b-a4b-it-qat", "moe_offload")
    assert not any(g in d["motivo"].lower() for g in ("vram", "gib", "moe", "esperti"))
    assert "qwen3.6:35b" in {v["tag"] for v in H.catalogo_compatibile(PC_8_32, [], "q8_0", None, True)}


# ---------- motore ----------

@pytest.mark.parametrize("versione, atteso", [("0.40.21", True), ("0.40.22", True), ("0.41.0-rc1", True), ("1.0.0", True),
                                              ("0.40.20", False), ("0.9.99", False), ("", False), ("strana", False)])
def test_versione_minima_di_ollama(versione, atteso):
    m = Motore("ollama", "Ollama", URL, ["x"], versione=versione)
    assert motori.esperti_in_ram(m) is motori.esperti_in_ram(m, "x", {}) is atteso


def test_casi_in_cui_il_motore_divide_per_strati():
    m = Motore("ollama", "Ollama", URL, ["a", "b"], versione="0.40.22", formati={"a": "gguf", "b": "safetensors"})
    assert motori.esperti_in_ram(m, "a", {}) and not motori.esperti_in_ram(m, "b", {})
    for strati in (0, 15):
        assert not motori.esperti_in_ram(m, "a", {"verice.num_gpu": strati})
    assert not motori.esperti_in_ram(Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["a"], versione="9.9.9"))


def _ollama(rotte):
    def gestore(r):
        voce = rotte.get(r.url.path)
        if voce is None or r.url.port != 11434:
            raise httpx.ConnectError("spento")
        return voce if isinstance(voce, httpx.Response) else httpx.Response(200, json=voce)
    return httpx.Client(transport=httpx.MockTransport(gestore))


TAGS = {"models": [{"name": "m:1", "size": 10, "details": {"format": "gguf", "runner": "ggml"}}, {"name": "m:2", "size": 5}]}


@pytest.mark.parametrize("risposta, versione", [({"version": "0.40.22"}, "0.40.22"), ({"version": 4}, ""), ([], ""), (None, ""),
                                                (httpx.Response(500), ""), (httpx.Response(200, text="<html>"), "")])
def test_scopri_legge_versione_e_formato_senza_mai_perdere_i_modelli(risposta, versione):
    m, = motori.scopri(_ollama({"/api/tags": TAGS, "/api/version": risposta}))
    assert m.modelli == ["m:1", "m:2"] and m.versione == versione and m.formati == {"m:1": "gguf"}
    assert "versione" not in m.a_dict()


# ---------- lettura del GGUF ----------

def _s(t):
    b = t.encode()
    return struct.pack("<Q", len(b)) + b


def _gguf(tensori, chiavi=(), dati=None, versione=3, n_tensori=None, n_chiavi=None):
    """Un GGUF minimo: tensori = [(nome, byte)], disposti uno dopo l'altro."""
    testa = b"GGUF" + struct.pack("<IQQ", versione, len(tensori) if n_tensori is None else n_tensori,
                                  len(chiavi) if n_chiavi is None else n_chiavi)
    testa += b"".join(chiavi)
    offset = 0
    for nome, byte in tensori:
        testa += _s(nome) + struct.pack("<I2QIQ", 2, 4, byte, 0, offset)
        offset += byte
    testa += b"\0" * (-len(testa) % 32)
    return testa + b"\0" * (offset if dati is None else dati)


VOCABOLARIO = _s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 3) + _s("a") + _s("bb") + _s("")
PUNTEGGI = _s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, 2) + struct.pack("<2f", 1, 2)
TENSORI = [("token_embd.weight", 64), ("blk.0.attn_q.weight", 32), ("blk.0.ffn_gate_up_exps.weight", 320),
           ("blk.0.ffn_down_exps.weight", 160), ("blk.0.ffn_up_shexp.weight", 32), ("output.weight", 96)]


def test_gguf_conta_i_byte_per_gruppo(tmp_path):
    f = tmp_path / "m.gguf"
    f.write_bytes(_gguf(TENSORI, [VOCABOLARIO, PUNTEGGI]))
    # L'esperto condiviso (shexp) lavora a ogni token: non è fra quelli che vanno in RAM.
    assert gguf.ripartizione(f) == {"esperti": 480, "ingresso": 64, "resto": 160}
    f.write_bytes(_gguf(TENSORI[:-1]))                               # uscita legata: la tabella serve in VRAM
    assert gguf.ripartizione(f) == {"esperti": 480, "ingresso": 0, "resto": 128}
    f.write_bytes(_gguf([("per_layer_token_embd.weight", 64), *TENSORI[:-1]]))
    assert gguf.ripartizione(f)["ingresso"] == 64
    f.write_bytes(_gguf([("engram.weight", 128), ("blk.0.ngram.weight", 64), *TENSORI[:-1]]))
    assert gguf.ripartizione(f) == {"esperti": 480, "ingresso": 192, "resto": 128}


@pytest.mark.parametrize("contenuto", [
    b"", b"GGUF", b"NONGGUF" * 20,
    _gguf(TENSORI, versione=99),
    _gguf(TENSORI)[:150],                                                              # troncato nell'intestazione
    _gguf(TENSORI, dati=100),                                                          # mancano i pesi
    _gguf(TENSORI, n_tensori=2 ** 60), _gguf(TENSORI, n_chiavi=2 ** 60), _gguf([]),
    _gguf(TENSORI, [_s("k") + struct.pack("<IIQ", 9, 8, 2 ** 60)]),                    # array assurdo
    _gguf(TENSORI, [_s("k") + struct.pack("<IIQ", 9, 9, 1)]),                          # array di array
    _gguf(TENSORI, [_s("k") + struct.pack("<I", 77)]),                                 # tipo sconosciuto
    _gguf(TENSORI, [struct.pack("<Q", 2 ** 62)]),                                      # nome lunghissimo
    _gguf(TENSORI, [_s("general.alignment") + struct.pack("<II", 4, 0)]),
    _gguf(TENSORI, [_s("split.count") + struct.pack("<IH", 2, 3)]),                    # uno di tre pezzi
])
def test_gguf_rotto_vale_non_si_sa(tmp_path, contenuto):
    f = tmp_path / "m.gguf"
    f.write_bytes(contenuto)
    assert gguf.ripartizione(f) is None


def test_gguf_assente_o_cartella(tmp_path):
    assert gguf.ripartizione(tmp_path / "no") is None and gguf.ripartizione(tmp_path) is None


def test_info_modello_aggiunge_byte_veri_e_num_gpu(tmp_path):
    blob = tmp_path / ("sha256-" + "a" * 64)
    blob.write_bytes(_gguf(TENSORI))
    corpo = {"model_info": {"general.architecture": "x", "x.expert_count": 8}, "parameters": "num_ctx 8192\nnum_gpu    15",
             "modelfile": f"# creato da ollama\nFROM {blob}\nTEMPLATE x"}
    m = Motore("ollama", "Ollama", URL, ["x"], versione="0.40.22")
    info = motori.info_modello(m, "x", client=_ollama({"/api/show": corpo}))
    assert (info["verice.esperti_byte"], info["verice.ingresso_byte"], info["verice.num_gpu"]) == (480, 64, 15)
    # Un modello denso non apre il file.
    denso = {**corpo, "model_info": {"general.architecture": "x"}, "parameters": "num_gpu -1"}
    assert motori.info_modello(m, "x", client=_ollama({"/api/show": denso})) == {"general.architecture": "x"}


@pytest.mark.parametrize("riga", [r"\\server\c\sha256-" + "a" * 64, "//server/c/sha256-" + "a" * 64, r"\/server\c\sha256-" + "a" * 64,
                                  "/etc/passwd", "gemma4:12b", "/x/sha256-corto"])
def test_si_aprono_solo_blob_locali_di_ollama(riga, monkeypatch):
    monkeypatch.setattr(gguf, "ripartizione", lambda p: pytest.fail(f"aperto {p}"))
    info = {"general.architecture": "x", "x.expert_count": 8}
    assert motori._dettagli_moe({"modelfile": f"FROM {riga}\n"}, info) == {}


# ---------- dalla scoperta del motore alla pagina ----------

@pytest.mark.parametrize("versione, dove", [("0.40.22", "moe_offload"), ("0.40.15", "mista"), ("", "mista")])
def test_api_hardware_dal_motore_alla_pagina(tmp_path, versione, dove):
    byte, info = MOE_35
    motore = Motore("ollama", "Ollama", URL, ["qwen3.6:35b"], {"qwen3.6:35b": byte}, versione=versione)
    app = crea_app(tmp_path / "c", scopri_motori=lambda: [motore], docker=False, rileva_hardware=lambda: PC_16_64,
                   info=lambda m, n: info, rileva_kv=lambda: {"tipo": "q8_0"})
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    d = c.get("/api/hardware").json()
    assert d["modelli"][0]["dove"] == dove
    assert {v["tag"]: v["compatibilita"] for v in d["vetrina"]}["gemma4:26b-a4b-it-qat"] == dove
    assert c.get("/api/stato").json()["avvio"]["suggerito"]["dove"] == dove
