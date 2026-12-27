"""Blocco 3: catalogo dichiarativo dei modelli (catalogo_modelli.json), stima della cache KV
per le architetture ibride (qwen35) e categorie dei vestiti. Offline."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from verice import hardware, motori
from verice import vestiti as V
from verice.server import crea_app

GIB = 2 ** 30

# model_info di qwen3.8:27b-q4_K_M (architettura qwen35) da /api/show, Ollama locale, 8/12/2026, ridotto.
INFO_QWEN35 = {
    "general.architecture": "qwen35", "qwen35.block_count": 65, "qwen35.attention.head_count": 24,
    "qwen35.attention.head_count_kv": 4, "qwen35.attention.key_length": 256, "qwen35.attention.value_length": 256,
    "qwen35.embedding_length": 5120, "qwen35.full_attention_interval": 4, "qwen35.ssm.conv_kernel": 4,
    "qwen35.ssm.group_count": 16, "qwen35.ssm.inner_size": 6144, "qwen35.ssm.state_size": 128,
    "qwen35.ssm.time_step_rank": 48,
}


def _hw(ram=32.0, vram=None):
    gpu = [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}] if vram else []
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": ram, "ram_libera_gib": ram / 2, "gpu": gpu,
            "memoria_unificata": False, "disco_libero_gib": 100.0}


# ── catalogo ──────────────────────────────────────────────────────────────────

def test_catalogo_del_repo_valido_e_multi_famiglia():
    dati = json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))
    assert hardware.valida_catalogo(dati) is dati
    tag = [m["tag"] for m in dati["modelli"]]
    assert {"qwen3.5:4b", "qwen3.5:9b", "gemma4:e4b", "gemma4:12b", "gemma4:26b-a4b-it-qat", "gpt-oss:20b",
            "devstral-small-2:24b"} <= set(tag)
    assert len({m["famiglia"] for m in dati["modelli"]}) >= 4
    assert hardware.PREFERENZE == dati["preferenze"] and hardware.PREFERENZE_CPU == dati["preferenze_cpu"]
    assert hardware.CONSIGLIATI_FASCIA == dati["download_per_fascia"]
    assert hardware.MOE_POCHI_ATTIVI == ("gemma4:26b-a4b",)               # decisione dell'autore, dal flag
    assert hardware.CATALOGO_DOWNLOAD["gemma4:e4b"]["byte"] == 6_580_000_000
    for m in dati["modelli"]:
        assert m["tag"].startswith(m["prefisso"]) and motori.nome_modello_valido(m["tag"])
    # Ogni prefisso delle preferenze corrisponde a un modello del catalogo: nessun consiglio orfano.
    prefissi = {m["prefisso"] for m in dati["modelli"]}
    for elenco in [*dati["preferenze"].values(), *dati["preferenze_cpu"].values()]:
        assert set(elenco) <= prefissi


def _rompi(modifica):
    dati = json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))
    dati = copy.deepcopy(dati)
    modifica(dati)
    return dati


@pytest.mark.parametrize("modifica,parola", [
    (lambda d: d.update(versione=2), "versione"),
    (lambda d: d.update(modelli=[]), "modelli"),
    (lambda d: d["modelli"][0].update(tag="gemma4:e4b; rm -rf /"), "tag"),
    (lambda d: d["modelli"][0].update(prefisso="qwen"), "prefisso"),
    (lambda d: d["modelli"].append(dict(d["modelli"][0])), "ripetuto"),
    (lambda d: d["modelli"][0].update(dimensione_gb="6"), "dimensione_gb"),
    (lambda d: d["modelli"][0].update(info_kv={"x": 1}), "info_kv"),
    (lambda d: d["modelli"][0].update(misto_ammesso_interattivo="sì"), "misto_ammesso"),
    (lambda d: d["preferenze"].pop("chat"), "preferenze"),
    (lambda d: d["download_per_fascia"].update(T2=["inesistente:1b"]), "download_per_fascia"),
    (lambda d: d["download_per_fascia"].pop("T0"), "download_per_fascia"),
    (lambda d: d["modelli"][0].pop("motivo"), "motivo"),                  # e4b è proposto al download
])
def test_catalogo_non_valido(modifica, parola):
    with pytest.raises(hardware.ErroreCatalogo, match=parola):
        hardware.valida_catalogo(_rompi(modifica))


def test_carica_catalogo_file_rotto(tmp_path):
    with pytest.raises(hardware.ErroreCatalogo):
        hardware.carica_catalogo(tmp_path / "manca.json")
    (tmp_path / "rotto.json").write_text("{ non json", encoding="utf-8")
    with pytest.raises(hardware.ErroreCatalogo):
        hardware.carica_catalogo(tmp_path / "rotto.json")


def test_catalogo_compatibile_esclude_installati_e_chi_non_entra():
    tutti = [m["tag"] for m in hardware.catalogo_compatibile(_hw(64, 16), [])]
    assert tutti == list(hardware.CATALOGO_DOWNLOAD)                     # T3: girano tutti
    voci = hardware.catalogo_compatibile(_hw(64, 16), ["gemma4:e4b-t1", "gpt-oss:latest"])
    assert "gemma4:e4b" not in [v["tag"] for v in voci] and "gpt-oss:20b" not in [v["tag"] for v in voci]
    piccolo = [v["tag"] for v in hardware.catalogo_compatibile(_hw(8), [])]   # 4 GiB di RAM utile
    assert "gpt-oss:20b" not in piccolo and "devstral-small-2:24b" not in piccolo
    assert all(v["dove"] in ("gpu", "mista", "cpu") for v in voci)


def test_api_hardware_espone_il_catalogo(tmp_path):
    e4b = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [e4b], docker=False, rileva_hardware=lambda: _hw(64, 16),
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"})
    d = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"}).get("/api/hardware").json()
    assert d["catalogo_scaricabile"] is True
    assert "gemma4:e4b" not in [v["tag"] for v in d["catalogo"]] and "qwen3.5:9b" in [v["tag"] for v in d["catalogo"]]


# ── cache KV delle architetture ibride ────────────────────────────────────────

def test_kv_ibrida_qwen35_conta_solo_gli_strati_di_attenzione_completa():
    kv, nota = hardware.kv_stima(INFO_QWEN35, 32768)
    piene = sum(1 for i in range(65) if (i + 1) % 4 == 0)                 # 16 strati
    stato = (128 * 6144 + 3 * (6144 + 2 * 16 * 128)) * 4                   # f32, per strato ricorrente
    atteso = (piene * 32768 * 4 * (256 + 256) * 2 + (65 - piene) * stato) / GIB
    assert piene == 16 and nota == "ibrida" and abs(kv - atteso) < 1e-9
    # La cache per token si quantizza, lo stato ricorrente no.
    kv8, _ = hardware.kv_stima(INFO_QWEN35, 32768, "q8_0")
    assert abs(kv8 - (piene * 32768 * 4 * 512 * 2 * 34 / 64 + 49 * stato) / GIB) < 1e-9
    # Contro la stima di prima (tutti i 65 strati con la cache): quattro volte meno.
    senza = dict(INFO_QWEN35)
    senza.pop("qwen35.full_attention_interval")
    kv_tutti, nota_tutti = hardware.kv_stima(senza, 32768)
    assert nota_tutti == "ibrida per eccesso" and abs(kv_tutti - 65 * 32768 * 4 * 512 * 2 / GIB) < 1e-9
    assert kv_tutti > 3.5 * kv


def test_provenienza_dichiara_la_stima_per_eccesso():
    senza = {k: v for k, v in INFO_QWEN35.items() if k != "qwen35.full_attention_interval"}
    assert hardware.memoria_modello("qwen3.8:27b", 17 * GIB, INFO_QWEN35)[1] == "stimata"
    assert hardware.memoria_modello("qwen3.8:27b", 17 * GIB, senza)[1] == "stimata per eccesso (architettura ibrida)"
    assert hardware.memoria_modello("qwen3.8:27b", 17 * GIB, senza, kv_type="q8_0")[1] == \
        "stimata per eccesso (architettura ibrida) (KV q8_0)"


# model_info di qwen3.5:9b su Ollama/Apple Silicon (MLX), /api/show del 12/12/2026: l'architettura
# è «qwen3_5» e i metadati non dichiarano né head_count né head_count_kv.
INFO_QWEN3_5_MLX = {"general.architecture": "qwen3_5", "qwen3_5.block_count": 32,
                    "qwen3_5.embedding_length": 4096, "qwen3_5.context_length": 262144}


def test_catalogo_porta_i_metadati_mlx_dei_qwen3_5():
    dati = json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))
    per_tag = {m["tag"]: m for m in dati["modelli"]}
    for tag, emb in (("qwen3.5:9b", 4096), ("qwen3.5:4b", 2560)):
        info = per_tag[tag]["info_kv"]
        assert info["general.architecture"] == "qwen3_5", tag
        assert info["qwen3_5.block_count"] == 32 and info["qwen3_5.embedding_length"] == emb, tag
        assert info["qwen3_5.context_length"] == 262144, tag
    assert "MLX" in dati["nota"]
    assert hardware.valida_catalogo_esteso(dati) is dati


def test_metadati_mlx_senza_teste_kv_non_cambiano_la_stima_di_memoria():
    """Senza head_count né head_count_kv la cache KV non si stima: resta il ripiego «stimata
    grossolanamente» (1,1 × file + 1 GiB), lo stesso di quando info_kv era null. I budget di
    memoria del routing non si muovono."""
    assert hardware.kv_stima(INFO_QWEN3_5_MLX, 32768) == (None, "")
    v = hardware.CATALOGO_DOWNLOAD["qwen3.5:9b"]
    mem, provenienza = hardware.memoria_modello("qwen3.5:9b", v["byte"], v["info"],
                                                hardware.CONTESTO_COMPITO["codice"], "q8_0")
    assert provenienza == "stimata grossolanamente"
    assert mem == pytest.approx(v["byte"] / GIB * 1.1 + 1.0)
    assert hardware.adattamento(mem, _hw(64, 16))["dove"] == "gpu"


def test_kv_stima_legge_il_prefisso_qwen3_5_quando_le_teste_ci_sono():
    """Se un giorno il tag GGUF le dichiara, il prefisso «qwen3_5.» va letto come gli altri."""
    info = INFO_QWEN3_5_MLX | {"qwen3_5.attention.head_count": 32, "qwen3_5.attention.head_count_kv": 8}
    assert hardware.kv_stima(info) == (4.0, "")


def test_le_architetture_non_ibride_non_cambiano():
    info = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count": 32,
            "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}
    assert hardware.kv_stima(info) == (4.0, "")


# ── categorie dei vestiti ─────────────────────────────────────────────────────

BASE = {"id": "prova", "nome": "Prova", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
        "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat"}


@pytest.mark.parametrize("valore", ["", "  ", " Spazi", 3, None, "x" * 25])
def test_categoria_non_valida(valore):
    with pytest.raises(V.ErroreManifest, match="categoria"):
        V.valida_manifest(BASE | {"categoria": valore}, "prova")


def test_categorie_dei_vestiti_interni():
    cat = {vid: V.leggi_manifest(V.CARTELLA_INTERNI / vid)["categoria"] for vid in ("grc", "vuln_scanner")}
    assert cat == {"grc": "Compliance", "vuln_scanner": "Cybersecurity"}


def test_raggruppa_bottoni_singoli_e_menu():
    voci = [{"id": "chat", "categoria": "Generale"}, {"id": "a", "categoria": "Cybersecurity"},
            {"id": "b"}, {"id": "c", "categoria": "cybersecurity"}, {"id": "d", "categoria": "Sviluppo"}]
    assert V.raggruppa(voci) == [{"categoria": "Generale", "vestiti": ["chat"]},
                                 {"categoria": "Cybersecurity", "vestiti": ["a", "c"]},
                                 {"categoria": "Altro", "vestiti": ["b"]},
                                 {"categoria": "Sviluppo", "vestiti": ["d"]}]


PLUGIN = "def esegui(contesto):\n    yield {'tipo': 'fine', 'avvisi': []}\n"


def test_api_espone_categorie_e_gruppi(tmp_path):
    base = tmp_path / "vestiti"
    for vid, ordine, cat in (("rete", 10, "Cybersecurity"), ("log", 20, "Cybersecurity"), ("vario", 30, None)):
        d = base / vid
        d.mkdir(parents=True)
        m = BASE | {"id": vid, "nome": vid.title(), "ordine": ordine} | ({"categoria": cat} if cat else {})
        (d / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        (d / "plugin.py").write_text(PLUGIN, encoding="utf-8")
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [], docker=False, rileva_hardware=lambda: _hw(32),
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"}, cartella_vestiti=base)
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    v = c.get("/api/vestiti").json()
    assert {x["id"]: x["categoria"] for x in v["vestiti"]} == {"chat": "Generale", "rete": "Cybersecurity",
                                                               "log": "Cybersecurity", "vario": "Altro"}
    attesi = [{"categoria": "Generale", "vestiti": ["chat"]}, {"categoria": "Cybersecurity", "vestiti": ["rete", "log"]},
              {"categoria": "Altro", "vestiti": ["vario"]}]
    assert v["gruppi"] == attesi
    assert c.get("/api/stato").json()["categorie"] == attesi


# ── campi opzionali del catalogo generato (15/12) ─────────────────────────────

def _con_campi(d):
    d.update(aggiornato_il="2026-12-14", fonti_benchmark=[
        {"id": "livecodebench", "nome": "LiveCodeBench", "url": "https://livecodebench.github.io/", "stato": "ok"}])
    d["modelli"][0].update(fascia_minima="T1", parametri_b=8.0, parametri_attivi_b=4.0, benchmark={
        "punteggi": {"chat": 61.2, "codice": 48}, "confidenza": 0.95,
        "misure": {"livecodebench": {"valore": 52.0, "fonte": "scheda ufficiale", "url": "https://huggingface.co/x/y",
                                     "letta_il": "2026-12-14"}}})


def test_campi_opzionali_del_catalogo_accettati_e_facoltativi():
    d = _rompi(_con_campi)
    assert hardware.valida_catalogo_esteso(d) is d
    voce = hardware.prepara_catalogo(d)["download"][d["modelli"][0]["tag"]]
    assert (voce["fascia_minima"], voce["parametri_b"], voce["parametri_attivi_b"]) == ("T1", 8.0, 4.0)
    assert voce["benchmark"]["punteggi"]["chat"] == 61.2

    def vecchio(x):
        for k in ("aggiornato_il", "fonti_benchmark"):
            x.pop(k, None)
        for m in x["modelli"]:
            for k in ("fascia_minima", "parametri_b", "parametri_attivi_b", "benchmark"):
                m.pop(k, None)
    d = _rompi(vecchio)                                                    # catalogo com'era prima: resta valido
    assert hardware.valida_catalogo_esteso(d) is d
    voce = hardware.prepara_catalogo(d)["download"][d["modelli"][0]["tag"]]
    assert voce["fascia_minima"] is None and voce["benchmark"] is None
    # Anche la vetrina e il suggerimento reggono un catalogo senza i campi nuovi.
    cat = hardware.prepara_catalogo(d)
    assert hardware.vetrina_catalogo(_hw(16), [], cat=cat) and hardware.suggerisci_primo_modello(_hw(16), [], cat=cat)


def _mod0(**campi):
    return lambda d: (_con_campi(d), d["modelli"][0].update(campi))


def _bench0(**campi):
    return lambda d: (_con_campi(d), d["modelli"][0]["benchmark"].update(campi))


@pytest.mark.parametrize("modifica,parola", [
    (lambda d: d.update(versione=1.0), "versione"),
    (lambda d: d.update(versione=True), "versione"),
    (lambda d: d.update(versione="1"), "versione"),
    (lambda d: d.update(aggiornato_il="ieri"), "aggiornato_il"),
    (lambda d: d.update(aggiornato_il=20261214), "aggiornato_il"),
    (lambda d: d.update(fonti_benchmark="LiveBench"), "fonti_benchmark"),
    (lambda d: d.update(fonti_benchmark=[{"url": "https://x"}]), "fonti_benchmark"),
    (lambda d: d.update(fonti_benchmark=[{"nome": "x", "url": "javascript:alert(1)"}]), "fonti_benchmark"),
    (lambda d: d.update(fonti_benchmark=[{"nome": "x"}] * 41), "fonti_benchmark"),
    (_mod0(fascia_minima="T9"), "fascia_minima"),
    (_mod0(parametri_b=0), "parametri_b"),
    (_mod0(parametri_b=True), "parametri_b"),
    (_mod0(parametri_b=float("nan")), "parametri_b"),
    (_mod0(parametri_attivi_b=9.0), "parametri_attivi_b"),
    (_mod0(benchmark=[1]), "benchmark"),
    (_bench0(punteggi={"chat": 101}), "benchmark"),
    (_bench0(punteggi={"poesia": 10}), "benchmark"),
    (_bench0(confidenza=1.2), "benchmark"),
    (_bench0(misure={"x": {"valore": "alto", "fonte": "y"}}), "benchmark"),
    (_bench0(misure={"x": {"valore": 1.0}}), "benchmark"),
])
def test_campi_opzionali_sbagliati_si_rifiutano(modifica, parola):
    with pytest.raises(hardware.ErroreCatalogo) as e:
        hardware.valida_catalogo_esteso(_rompi(modifica))
    assert parola in str(e.value)


def test_block_count_oltre_il_tetto_resta_rifiutato():
    def strati(n):
        return lambda d: d["modelli"][0]["info_kv"].update({"gemma4.block_count": n})
    assert hardware.valida_catalogo_esteso(_rompi(strati(1024)))
    with pytest.raises(hardware.ErroreCatalogo, match="block_count"):
        hardware.valida_catalogo_esteso(_rompi(strati(1025)))
