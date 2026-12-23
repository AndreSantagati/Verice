"""Test offline per Phase 2: Windows WDDM Guard, biforcazione regime, cache_prompt, DCCD e fan-out parallelo."""
import json
import platform
import time

import httpx
import pytest

from verice import hardware as H
from verice import motori
from verice.motori import Motore

GIB = 2 ** 30


# ---------- WDDM Shared-GPU-Memory Guard ----------

def test_memoria_gpu_condivisa_windows_sceglie_adattatore_primario():
    def finta_pdh(percorso):
        if "Shared" in percorso:
            return {"luid_igpu": int(0.4 * GIB), "luid_dgpu": int(0.8 * GIB)}
        return {"luid_igpu": int(0.1 * GIB), "luid_dgpu": int(11.5 * GIB)}

    snap = H.memoria_gpu_condivisa_windows(interroga=finta_pdh)
    assert snap is not None and snap["fonte"] == "pdh_wddm"
    assert snap["primario"] == "luid_dgpu"
    assert snap["shared_gib"] == pytest.approx(0.8, abs=0.01)
    assert snap["dedicated_gib"] == pytest.approx(11.5, abs=0.01)
    assert snap["shared_totale_gib"] == pytest.approx(1.2, abs=0.01)


def test_memoria_gpu_condivisa_windows_none_se_pdh_assente():
    assert H.memoria_gpu_condivisa_windows(interroga=lambda _: None) is None


def test_controlla_spill_wddm_rileva_delta_e_saturazione():
    prima = {"primario": "luid_0", "shared_gib": 0.3, "dedicated_gib": 1.2,
             "per_adattatore": {"luid_0": {"shared_gib": 0.3, "dedicated_gib": 1.2}}}
    dopo_ok = {"primario": "luid_0", "shared_gib": 0.5, "dedicated_gib": 9.8,
               "per_adattatore": {"luid_0": {"shared_gib": 0.5, "dedicated_gib": 9.8}}}
    dopo_spill = {"primario": "luid_0", "shared_gib": 1.4, "dedicated_gib": 14.9,
                  "per_adattatore": {"luid_0": {"shared_gib": 1.4, "dedicated_gib": 14.9}}}
    dopo_abs = {"primario": "luid_0", "shared_gib": 2.4, "dedicated_gib": 14.8,
                "per_adattatore": {"luid_0": {"shared_gib": 2.4, "dedicated_gib": 14.8}}}

    r_ok = H.controlla_spill_wddm(prima, dopo_ok, vram_totale_gib=16.0)
    assert r_ok["rilevato"] and not r_ok["spill"] and r_ok["avviso"] is None

    r_spill = H.controlla_spill_wddm(prima, dopo_spill, vram_totale_gib=16.0)
    assert r_spill["spill"] and r_spill["delta_shared_gib"] == pytest.approx(1.1, abs=0.01)
    assert "WDDM" in r_spill["avviso"]

    r_abs = H.controlla_spill_wddm(None, dopo_abs, vram_totale_gib=16.0)
    assert r_abs["spill"] and r_abs["delta_shared_gib"] is None

    r_none = H.controlla_spill_wddm(prima, None)
    assert not r_none["rilevato"] and not r_none["spill"]


@pytest.mark.skipif(platform.system() != "Windows", reason="Test contatori PDH solo su Windows")
def test_pdh_windows_reale_non_solleva():
    snap = H.memoria_gpu_condivisa_windows()
    # Su Windows con GPU WDDM risponde con un dict valido (o None in sandbox senza PDH).
    if snap is not None:
        assert snap["shared_gib"] >= 0 and snap["dedicated_gib"] >= 0


# ---------- Biforcazione topologica ----------

def test_regime_esecuzione_separa_dgpu_unificata_e_cpu():
    hw_t3 = {"ram_gib": 64.0, "memoria_unificata": False,
             "gpu": [{"nome": "NVIDIA GeForce RTX 5080", "vram_gib": 15.92}]}
    hw_t2 = {"ram_gib": 32.0, "memoria_unificata": False,
             "gpu": [{"nome": "NVIDIA GeForce RTX 4060", "vram_gib": 8.0}]}
    hw_mac = {"ram_gib": 24.0, "memoria_unificata": True, "memoria_gpu_gib": 18.0, "gpu": []}
    hw_cpu = {"ram_gib": 16.0, "memoria_unificata": False, "gpu": []}

    r3 = H.regime_esecuzione(hw_t3)
    assert r3["regime"] == "dgpu" and r3["parallelo_consigliato"] == 8 and r3["dccd_consigliato"]
    r2 = H.regime_esecuzione(hw_t2)
    assert r2["regime"] == "dgpu" and r2["parallelo_consigliato"] == 4
    rm = H.regime_esecuzione(hw_mac)
    assert rm["regime"] == "unificata" and rm["parallelo_consigliato"] == 2
    rc = H.regime_esecuzione(hw_cpu)
    assert rc["regime"] == "cpu" and rc["parallelo_consigliato"] == 1
    assert rc["max_chiamate_atomiche"] == 3 and not rc["dccd_consigliato"]


# ---------- cache_prompt, seed, prefisso canonico ----------

def _sse_openai(testo="ok"):
    chunk = {"choices": [{"delta": {"content": testo}, "finish_reason": None}]}
    fine = {"choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            "timings": {"cache_n": 10, "predicted_per_second": 120.0}}
    return f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(fine)}\n\ndata: [DONE]\n\n"


def test_stream_openai_invia_cache_prompt_per_llamacpp_con_fallback_400():
    corpi = []

    def gestore(req):
        corpo = json.loads(req.content)
        corpi.append(corpo)
        if len(corpi) == 1:
            return httpx.Response(400, json={"error": {"message": "unknown field: cache_prompt"}})
        return httpx.Response(200, text=_sse_openai("risposta"))

    m = Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["m"])
    with httpx.Client(transport=httpx.MockTransport(gestore)) as client:
        testo, fine = motori.chat_completa(m, "m", [{"role": "user", "content": "ciao"}],
                                           client=client, seed=42)
    assert testo == "risposta" and fine["prompt_cache_hit"] is True
    assert corpi[0]["cache_prompt"] is True and corpi[0]["seed"] == 42
    assert "cache_prompt" not in corpi[1] and corpi[1]["seed"] == 42


def test_stream_ollama_invia_seed():
    catturato = {}

    def gestore(req):
        catturato.update(json.loads(req.content))
        riga = json.dumps({"message": {"content": "ok"}, "done": True, "done_reason": "stop",
                           "prompt_eval_count": 5, "eval_count": 2}) + "\n"
        return httpx.Response(200, text=riga)

    m = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["m"])
    with httpx.Client(transport=httpx.MockTransport(gestore)) as client:
        testo, _ = motori.chat_completa(m, "m", [{"role": "user", "content": "ciao"}], client=client, seed=77)
    assert testo == "ok" and catturato["options"]["seed"] == 77


def test_prefisso_canonico_mantiene_impronta_stabile():
    m1 = motori.ordina_prefisso_canonico("Regole fisse", "Documento statico", "Domanda 1")
    m2 = motori.ordina_prefisso_canonico("Regole fisse", "Documento statico", "Domanda 2")
    assert len(m1) == 2 and m1[0]["role"] == "system" and m1[1]["role"] == "user"
    assert motori.impronta_prefisso(m1, escludi_ultimo=True) == motori.impronta_prefisso(m2, escludi_ultimo=True)
    assert motori.impronta_prefisso(m1) != motori.impronta_prefisso(m2)


# ---------- DCCD ("Reason Free, Constrain Late") ----------

def test_chat_dccd_due_passi_preserva_prefisso_e_proietta_json():
    chiamate = []

    def finta_chat(motore, modello, messaggi, **kw):
        chiamate.append((messaggi, kw))
        if kw.get("schema_json") is None:
            return "Analisi: CT-01 ha soglia 90 giorni, la bozza dice 30 giorni → errore.", {"token_letti": 50, "token_generati": 20, "durata_ms": 100.0}
        return '{"esito": "errore", "valore": 90}', {"token_letti": 75, "token_generati": 12, "durata_ms": 60.0}

    m = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["m"])
    base = motori.ordina_prefisso_canonico("Sistema", "Doc", "Verifica frase")
    schema = {"type": "object", "properties": {"esito": {"type": "string"}, "valore": {"type": "integer"}},
              "required": ["esito", "valore"]}
    testo, fine = motori.chat_dccd(m, "m", base, schema, chiama=finta_chat)

    assert json.loads(testo) == {"esito": "errore", "valore": 90}
    assert fine["dccd"] is True and fine["dccd_fallback"] is False
    assert fine["token_generati_tot"] == 32 and fine["durata_ms_tot"] == 160.0
    # Entrambe le chiamate condividono esattamente lo stesso prefisso iniziale (append-only).
    assert chiamate[0][0][:len(base)] == base and chiamate[1][0][:len(base)] == base
    assert chiamate[0][1]["schema_json"] is None and chiamate[1][1]["schema_json"] == schema


def test_chat_dccd_ripiega_su_chiamata_diretta_se_bozza_fallisce():
    def finta_chat(motore, modello, messaggi, **kw):
        if kw.get("schema_json") is None:
            raise RuntimeError("errore bozza")
        return '{"ok": true}', {"token_generati": 5}

    m = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["m"])
    testo, fine = motori.chat_dccd(m, "m", [{"role": "user", "content": "x"}], {"type": "object"}, chiama=finta_chat)
    assert json.loads(testo) == {"ok": True}
    assert fine["dccd"] is False and fine["dccd_fallback"] is True


# ---------- Fan-out parallelo su prefisso condiviso ----------

def test_chat_parallela_ordine_deterministico_semi_e_isolamento_errori():
    def finta_chat(motore, modello, messaggi, **kw):
        seed = kw.get("seed")
        if seed == 1002:
            raise TimeoutError("ramo 2 scaduto")
        time.sleep(0.01 * (4 - (seed - 1000)))  # ordine di arrivo invertito
        return f"risposta-{seed}", {"token_generati": 10}

    m = Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["m"])
    prefisso = motori.ordina_prefisso_canonico("Sistema", "Contesto")
    ris = motori.chat_parallela(m, "m", prefisso, n=4, max_concorrenza=4,
                                temperature=[0.2, 0.5, 0.7, 0.9], chiama=finta_chat)
    assert [r["indice"] for r in ris] == [0, 1, 2, 3]
    assert [r["seed"] for r in ris] == [1000, 1001, 1002, 1003]
    assert ris[0]["testo"] == "risposta-1000" and ris[3]["testo"] == "risposta-1003"
    assert ris[2]["errore"] and "TimeoutError" in ris[2]["errore"]
    assert len({r["impronta_prefisso"] for r in ris}) == 1
