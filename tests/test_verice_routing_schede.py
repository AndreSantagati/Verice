"""
Scelta automatica del modello per scheda (11/12/2026) e classificazione del 26B-A4B su 16 GiB.

Misura dal vivo (RTX 5080 16 GB, `ollama ps`): gemma4:26b-a4b-it-qat a CONTEXT 8192, cache KV
q8_0, occupa 15 GB e gira 15%/85% CPU/GPU. La stima di hardware.py lo dava già «mista»
(15,05 GiB contro 14,4 utili): vinceva su tutte le schede interattive perché apriva le
PREFERENZE di chat e codice e, come MoE di MOE_POCHI_ATTIVI, passava la soglia «gpu» anche
misto. Questi test fissano la classificazione e i profili per scheda.
"""
import json
from pathlib import Path

import pytest

from verice import hardware as H

GIB = 2 ** 30
VESTITI = Path(H.__file__).with_name("vestiti")
# nvidia-smi sulla RTX 5080 dell'autore: memory.total 16303 MiB.
RTX_5080 = {"sistema": "Windows", "cpu": "AMD Ryzen 9 9950X3D", "thread": 32, "ram_gib": 64.0,
            "ram_libera_gib": 40.0, "memoria_unificata": False, "disco_libero_gib": 500.0,
            "gpu": [{"nome": "NVIDIA GeForce RTX 5080", "vram_gib": 16303 / 1024, "vram_libera_gib": 14.6,
                     "fonte": "nvidia-smi"}]}
MAC_24 = {"sistema": "Darwin", "cpu": "Apple M5 Pro", "thread": 12, "ram_gib": 24.0, "ram_libera_gib": 12.0,
          "memoria_unificata": True, "memoria_gpu_gib": H.budget_unificata(24.0), "disco_libero_gib": 500.0,
          "gpu": [{"nome": "GPU Apple M5 Pro (memoria unificata, Metal)", "vram_gib": None,
                   "vram_libera_gib": None, "fonte": "sysctl"}]}
G26, G12, Q9, DEV = "gemma4:26b-a4b-it-qat", "gemma4:12b", "qwen3.5:9b", "devstral-small-2:24b"


def _dal_catalogo(tag, gib=None):
    v = H.CATALOGO_DOWNLOAD[tag]
    return {"nome": tag, "dimensione": int(gib * GIB) if gib else v["byte"], "info": v["info"]}


def _dove(tag, hw, finestra=8192, kv="q8_0"):
    v = H.CATALOGO_DOWNLOAD[tag]
    mem, _ = H.memoria_modello(tag, v["byte"], v["info"], finestra, kv)
    return H.adattamento(mem, hw)["dove"], mem


def _scelte(hw, modelli, kv="q8_0"):
    c = H.consiglia(hw, modelli, kv)
    return {k: H.modello_per_compito(c, k)["nome"] for k in H.COMPITI_CATALOGO}


# ---------- classificazione della memoria ----------

def test_26b_a4b_misto_su_16_gib_a_8k_q8_0():
    dove, mem = _dove(G26, RTX_5080)
    assert dove == "mista", f"{mem:.2f} GiB contro {H.vram_utile(RTX_5080):.2f} utili"
    assert mem == pytest.approx(15.05, abs=0.05)      # ollama ps: 15 GB, 15%/85% CPU/GPU


@pytest.mark.parametrize("tag, finestra", [(G12, 8192), (Q9, 8192), (G12, 16384), (Q9, 16384)])
def test_specialisti_piccoli_tutti_in_vram_su_16_gib(tag, finestra):
    assert _dove(tag, RTX_5080, finestra)[0] == "gpu"


def test_devstral_a_12_6_gib_in_vram_su_16_gib_alla_finestra_del_codice():
    m = _dal_catalogo(DEV, 12.6)
    mem, _ = H.memoria_modello(DEV, m["dimensione"], m["info"], H.CONTESTO_COMPITO["codice"], "q8_0")
    assert H.adattamento(mem, RTX_5080)["dove"] == "gpu"


def test_devstral_del_catalogo_misto_su_16_gib():
    """Il tag della libreria (15,18 GB, 14,1 GiB di file) non entra in 14,4 GiB con la cache."""
    assert _dove(DEV, RTX_5080, H.CONTESTO_COMPITO["codice"])[0] == "mista"


@pytest.mark.parametrize("kv", ["q8_0", "f16"])
def test_26b_a4b_sulla_gpu_del_mac_24_gib_a_8k(kv):
    assert 16.0 <= H.memoria_gpu(MAC_24) <= 17.8
    assert _dove(G26, MAC_24, 8192, kv)[0] == "gpu"


# ---------- profili per compito ----------

def test_profili_del_catalogo():
    # L'ordine relativo dei modelli indicati dall'autore. Dal 20/12 i benchmark possono superare
    # un'indicazione che nessuna misura ripetuta sostiene (_supera in scripts/genera_catalogo.py): in
    # rapporto e sicurezza_report il 12B è sceso, e la chat si apre con un modello che l'autore non nominava.
    attesi = {
        "chat": ("gemma4:31b", ["gemma4:12b", "gemma4:26b-a4b", "qwen3.5:9b", "gemma4:e4b", "qwen3.5:4b"]),
        "codice": ("devstral-small-2", ["devstral-small-2", "qwen3.5:9b", "gemma4:26b-a4b", "gemma4:12b", "qwen3.5:4b"]),
        "sicurezza_analisi": ("qwen3.5:9b", ["qwen3.5:9b", "gemma4:26b-a4b", "gemma4:12b", "qwen3.5:4b"]),
        "sicurezza_report": ("gemma4:26b-a4b", ["gemma4:26b-a4b", "qwen3.5:9b", "gemma4:12b", "gemma4:e4b", "qwen3.5:4b"]),
        "rapporto": ("gemma4:26b-a4b", ["gemma4:26b-a4b", "qwen3.5:9b", "gemma4:12b", "gemma4:e4b", "qwen3.5:4b"]),
    }
    for compito, (testa, ordine) in attesi.items():
        assert [p for p in H.PREFERENZE[compito] if p in ordine] == ordine and H.PREFERENZE[compito][0] == testa
    # Ogni profilo arriva ai modelli T0/T1 e contiene il 26B (unico modello installato: vedi sotto).
    for compito, elenco in H.PREFERENZE.items():
        assert "qwen3.5:4b" in elenco and "gemma4:26b-a4b" in elenco, compito


def test_pc_16_gib_ogni_compito_sceglie_il_suo_specialista():
    modelli = [_dal_catalogo(G26), _dal_catalogo(G12), _dal_catalogo(DEV, 12.6), _dal_catalogo(Q9)]
    assert _scelte(RTX_5080, modelli) == {"chat": G12, "codice": DEV, "sicurezza_analisi": Q9,
                                          "sicurezza_report": G26, "rapporto": G26}


def test_pc_16_gib_senza_devstral_il_codice_va_a_qwen_non_al_26b():
    modelli = [_dal_catalogo(G26), _dal_catalogo(G12), _dal_catalogo(Q9)]
    assert _scelte(RTX_5080, modelli)["codice"] == Q9


def test_pc_16_gib_devstral_della_libreria_misto_cede_a_qwen():
    """Con la dimensione reale devstral gira misto a 16k: nei compiti interattivi vince il primo
    tutto in VRAM (qwen3.5:9b). Lo specialista resta primo dove entra (GPU da 20-24 GB)."""
    modelli = [_dal_catalogo(G26), _dal_catalogo(G12), _dal_catalogo(DEV), _dal_catalogo(Q9)]
    assert _scelte(RTX_5080, modelli)["codice"] == Q9
    grande = {**RTX_5080, "gpu": [{**RTX_5080["gpu"][0], "vram_gib": 24.0}]}
    assert _scelte(grande, modelli)["codice"] == DEV


def test_solo_il_26b_installato_lo_sceglie_per_ogni_compito():
    for hw in (RTX_5080, MAC_24):
        c = H.consiglia(hw, [_dal_catalogo(G26)], "q8_0")
        for compito in H.COMPITI_CATALOGO:
            scelta = H.modello_per_compito(c, compito)
            assert scelta and scelta["nome"] == G26, (hw["sistema"], compito)


# ---------- ripiego: modelli in catalogo fuori dalle preferenze del compito (A1) ----------

GPT_OSS = "gpt-oss:20b"


def _per_compito(c):
    return {x["compito"]: x for x in c["compiti"]}


def test_solo_gpt_oss_installato_ogni_compito_lo_instrada():
    """`gpt-oss:20b` è in catalogo ma in nessuna lista di preferenze: installato da solo deve
    comunque essere instradato come ripiego, non dare `modello: None`."""
    for hw in (RTX_5080, MAC_24):
        s = _per_compito(H.consiglia(hw, [_dal_catalogo(GPT_OSS)], "q8_0"))
        for compito in H.COMPITI_CATALOGO:
            assert s[compito]["modello"] == GPT_OSS, (hw["sistema"], compito)
            # È in catalogo: non va spacciato per un modello «fuori catalogo».
            assert s[compito]["fuori_catalogo"] is False, (hw["sistema"], compito)


def test_solo_devstral_installato_instradato_anche_fuori_dal_codice():
    s = _per_compito(H.consiglia(RTX_5080, [_dal_catalogo(DEV, 12.6)], "q8_0"))
    for compito in H.COMPITI_CATALOGO:
        assert s[compito]["modello"] == DEV, compito
    assert s["codice"]["fuori_catalogo"] is False
    assert "specializzato per il codice" in s["chat"]["spiegazione"]


def test_il_ripiego_non_scavalca_mai_un_generalista_installato():
    """Lo specialista del codice e il modello fuori preferenze restano in fondo: con un
    generalista installato le schede scelgono fra i generalisti."""
    modelli = [_dal_catalogo(DEV, 12.6), _dal_catalogo(GPT_OSS), _dal_catalogo(G12), _dal_catalogo(Q9)]
    assert _scelte(RTX_5080, modelli) == {"chat": G12, "codice": DEV, "sicurezza_analisi": Q9,
                                          "sicurezza_report": Q9, "rapporto": Q9}


def test_schede_dichiarano_il_compito_atteso():
    """Il compito di ogni scheda viene dal manifest: qui si fissa la mappa che il routing usa."""
    compiti = {p.parent.name: json.loads(p.read_text(encoding="utf-8"))["compito_hardware"]
               for p in VESTITI.glob("*/manifest.json")}
    assert compiti == {"ai_pentester": "chat", "codice": "codice", "grc": "rapporto",
                       "pentester": "sicurezza_report", "vuln_scanner": "sicurezza_analisi",
                       "recon_attivo": "sicurezza_report"}
    giudice = json.loads((VESTITI / "ai_pentester" / "manifest.json").read_text(encoding="utf-8"))
    assert giudice["modello_secondario"] == "sicurezza_analisi"
