"""scripts/genera_catalogo.py: il catalogo rigenerato ogni settimana dai benchmark pubblici. Offline:
le risposte delle sorgenti sono campioni ridotti, la rete è una funzione finta."""
import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from verice import hardware

RADICE = Path(__file__).resolve().parents[1]
GIB = 2 ** 30


def _carica():
    spec = importlib.util.spec_from_file_location("genera_catalogo", RADICE / "scripts" / "genera_catalogo.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["genera_catalogo"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


G = _carica()
SORGENTI = G.carica_sorgenti()
OGGI = "2026-12-21"


@pytest.fixture
def precedente():
    return json.loads(hardware.PERCORSO_CATALOGO.read_text(encoding="utf-8"))


# ── campioni delle sorgenti, nella forma vera letta il 15/12/2026 ─────────────

LIVEBENCH_CSV = """model,code_completion,code_generation,javascript,paraphrase,simplify,story_generation,summarize,tablejoin
qwen3.6-27b,71.739,71.831,54.545,49.433,50.733,60.133,52.617,42.846
modello-cloud,90,90,90,90,90,90,90,90
qwen3.8-27b,73.913,77.465,,74.9,66.7,73.1,75.933,n/d
"""
LIVEBENCH_CATEGORIE = {"Coding": ["code_generation", "code_completion"], "Agentic Coding": ["javascript"],
                       "Data Analysis": ["tablejoin"], "IF": ["paraphrase", "simplify", "story_generation", "summarize"]}
EVALPLUS = {"Qwen3.5-9B": {"link": "x", "pass@1": {"humaneval": 90.0, "humaneval+": 84.0, "mbpp": 82.0, "mbpp+": 74.0}},
            "Vuoto": {"pass@1": {"humaneval": None, "humaneval+": None, "mbpp+": None}}, "Rotto": None}
LIVECODEBENCH = {"models": [], "date_marks": [], "performances": [
    {"question_id": "a", "model": "Qwen3.5-9B", "date": 1735689600000, "pass@1": 100.0},
    {"question_id": "b", "model": "Qwen3.5-9B", "date": 1735689600000, "pass@1": 40.0},
    {"question_id": "vecchia", "model": "Qwen3.5-9B", "date": 1682899200000, "pass@1": 0.0},
    {"question_id": "c", "model": "Altro", "date": 1735689600000, "pass@1": None}]}
BFCL_CSV = """Rank,Overall Acc,Model,Model Link,Organization
1,77.47%,Claude-Opus-4-5-20251101 (FC),https://x,Anthropic
2,61.20%,Qwen3.5-9B (FC),https://x,Qwen
3,55.00%,Qwen3.5-9B (Prompt),https://x,Qwen
4,N/A,Senza voto,https://x,y
"""


def _hf(*voci):
    """evalResults come li restituisce Hugging Face: (dataset, task, valore, numero della pull request o None)."""
    return {"id": "x/y", "evalResults": [
        {"filename": "a.yaml", "verified": False}, *[
            {"filename": "a.yaml", "verified": False, **({"pullRequest": pr} if pr else {}),
             "data": {"dataset": {"id": d, "task_id": t}, "value": v, "date": "2026-11-01"}} for d, t, v, pr in voci]]}


def _manifest(*strati):
    return {"schemaVersion": 2, "layers": [{"mediaType": f"application/vnd.ollama.image.{t}", "size": s} for t, s in strati]}


def _rete(risposte: dict, giu=(), assenti=()):
    """`leggi` finta: url → byte. Ogni altro url risulta irraggiungibile."""
    chiesti = []

    def leggi(url):
        chiesti.append(url)
        if any(x in url for x in assenti):
            raise G.NonTrovato(url)
        for pezzo, corpo in risposte.items():
            if pezzo in url and not any(x in url for x in giu):
                return corpo.encode() if isinstance(corpo, str) else json.dumps(corpo).encode()
        raise G.SorgenteGiu(f"{url}: irraggiungibile")
    leggi.chiesti = chiesti
    return leggi


RISPOSTE = {"livebench.ai/v1/table_": LIVEBENCH_CSV, "livebench.ai/v1/categories_": LIVEBENCH_CATEGORIE,
            "evalplus.github.io/results.json": EVALPLUS, "performances_generation.json": LIVECODEBENCH,
            "data_overall.csv": BFCL_CSV}


# ── manifesto ─────────────────────────────────────────────────────────────────

def test_manifesto_copre_i_modelli_richiesti_e_ha_metadati_coerenti(precedente):
    tag = {m["tag"]: m for m in SORGENTI["modelli"]}
    assert {"qwen3.5:4b", "qwen3.5:9b", "gemma4:e4b", "gemma4:12b", "gemma4:26b-a4b-it-qat", "gpt-oss:20b",
            "devstral-small-2:24b", "qwen3.5:2b", "granite4.2:3b", "gemma4:e2b",
            "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB:Q4_K_M"} <= set(tag)
    for m in SORGENTI["modelli"]:
        arch = m["info_kv"]["general.architecture"]
        assert 1 <= m["info_kv"][f"{arch}.block_count"] <= hardware.MAX_STRATI_KV
        assert m["fascia_minima"] in hardware.FASCE_CATALOGO
        assert 0 < m["parametri_attivi_b"] <= m["parametri_b"]
        assert m["motivo"] and m["id"]["hf"]
        for metrica, seme in m["semi"].items():                      # nessun numero senza la sua fonte
            assert metrica in SORGENTI["metriche"] and seme["url"].startswith("https://")
            assert isinstance(seme["valore"], (int, float))
    assert SORGENTI["esclusi"] and all(e["tag"] and e["motivo"] for e in SORGENTI["esclusi"])
    assert not {e["tag"] for e in SORGENTI["esclusi"]} & set(tag)
    for compito, pesi in SORGENTI["pesi"].items():
        assert compito in hardware.COMPITI_CATALOGO and abs(sum(pesi.values()) - 1) < 1e-9
        assert set(pesi) <= set(SORGENTI["metriche"])


# ── lettura dei dati pubblici ─────────────────────────────────────────────────

def test_livebench_media_le_prove_di_ogni_categoria():
    d = G.leggi_livebench(LIVEBENCH_CSV, LIVEBENCH_CATEGORIE)
    assert d["qwen3.6-27b"]["livebench_code"] == pytest.approx((71.739 + 71.831) / 2)
    assert d["qwen3.6-27b"]["livebench_if"] == pytest.approx((49.433 + 50.733 + 60.133 + 52.617) / 4)
    assert set(d["qwen3.8-27b"]) == {"livebench_code", "livebench_if"}    # celle vuote o n/d: nessun numero inventato


def test_evalplus_livecodebench_e_bfcl():
    assert G.leggi_evalplus(EVALPLUS) == {"Qwen3.5-9B": {"evalplus": 79.0}}
    d = G.leggi_livecodebench(LIVECODEBENCH, dal="2025-01-01")
    assert d == {"Qwen3.5-9B": {"livecodebench": 70.0}}                  # la domanda del 2023 è fuori finestra
    d = G.leggi_bfcl(BFCL_CSV)
    assert d["Qwen3.5-9B (FC)"] == {"bfcl": 61.2} and "Senza voto" not in d


def test_hugging_face_conta_solo_i_risultati_pubblicati_da_chi_possiede_il_modello():
    """Chiunque può aprire una pull request con un numero sul repo di un altro: non deve spostare il catalogo."""
    metriche = {m: v["hf"] for m, v in SORGENTI["metriche"].items() if v.get("hf")}
    gpqa, ifb = ("Idavidrein/gpqa", "diamond"), ("allenai/IFBench_test", "prompt_level_loose")
    assert G.leggi_hf(_hf((*gpqa, 99.9, 12), (*ifb, 60.0, None)), metriche) == {"ifbench": 60.0}
    # Due valori diversi per la stessa prova (sforzo basso, alto): ambigui, non si sceglie a caso.
    assert G.leggi_hf(_hf((*gpqa, 56.8, None), (*gpqa, 71.5, None)), metriche) == {}
    assert G.leggi_hf({"id": "x"}, metriche) == {} and G.leggi_hf({"evalResults": None}, metriche) == {}


def test_peso_dal_registry_di_ollama():
    m = _manifest(("model", 5_493_439_296), ("projector", 991_552_256), ("draft", 98_653_280), ("template", 13))
    assert G.peso_ollama(m) == pytest.approx(6.583, abs=0.001)            # ollama pull scarica tutti i layer
    assert G.peso_ollama(_manifest()) is None                             # tag «cloud»: nessun file locale
    assert G.peso_ollama({"errors": []}) is None


def test_file_hugging_face_scarta_mmproj_imatrix_e_mtp():
    file = [{"path": "README.md", "size": 1}, {"path": "mmproj-Modello-Q4_K_M.gguf", "size": 10},
            {"path": "Modello.imatrix-Q4_K_M.gguf", "size": 20}, {"path": "Modello-mtp-Q4_K_M.gguf", "size": 30},
            {"path": "Modello-Q8_0.gguf", "size": 900}, {"path": "Modello-Q4_K_M.gguf", "size": 500}]
    assert G.scegli_file_hf(file, "Q4_K_M") == [file[-1]]
    parti = [{"path": f"M-Q4_K_M-0000{i}-of-00002.gguf", "size": 7} for i in (1, 2)]
    assert G.scegli_file_hf(parti, "Q4_K_M") == parti
    assert G.scegli_file_hf(file[:4], "Q4_K_M") == []


# ── punteggi ──────────────────────────────────────────────────────────────────

def test_score_cpu_penalizza_i_gb_letti_per_token():
    assert G.score_cpu(60.0, 2.2) == 60.0 and G.score_cpu(60.0, 1.1) == 60.0
    assert G.score_cpu(60.0, 3.2) == pytest.approx(60.0 - 4.5)
    assert G.score_cpu(60.0, 8.02) == pytest.approx(60.0 - 4.5 * 5.82)
    # Densi: tutto il file. MoE ed E4B: la quota dei parametri attivi.
    assert hardware.gb_attivi(8.02, 12.0, 12.0) == 8.02
    assert hardware.gb_attivi(6.58, 8.0, 4.0) == pytest.approx(3.29)
    assert hardware.gb_attivi(15.63, 25.8, 4.0) == pytest.approx(15.63 * 4 / 25.8)


def test_punteggi_fra_0_e_100_e_confidenza_secondo_le_fonti():
    estremi = {m: {"valore": v["scala"][1] + 50, "fonte": "x"} for m, v in SORGENTI["metriche"].items()}
    alti, conf = G.punteggi(estremi, SORGENTI)
    assert set(alti) == set(hardware.COMPITI_CATALOGO) and all(v == 100 for v in alti.values()) and conf == 1.0
    bassi, _ = G.punteggi({m: {"valore": -10, "fonte": "x"} for m in SORGENTI["metriche"]}, SORGENTI)
    assert all(v == 0 for v in bassi.values())
    una, conf = G.punteggi({"ifbench": {"valore": 50.0, "fonte": "x"}}, SORGENTI)
    assert conf == 0.95
    due, conf = G.punteggi({"ifbench": {"valore": 50.0, "fonte": "x"}, "mmlu_pro": {"valore": 60.0, "fonte": "x"},
                            "gpqa": {"valore": 55.0, "fonte": "x"}}, SORGENTI)
    assert due["sicurezza_report"] > una["sicurezza_report"] > 0


def test_una_prova_mancante_non_premia():
    """Pubblicare solo il numero migliore non deve valere più che pubblicarli tutti."""
    ottimo = {"valore": 80.0, "fonte": "x"}
    solo_uno, _ = G.punteggi({"ifbench": ottimo}, SORGENTI)
    completo, _ = G.punteggi({"ifbench": ottimo, "mmlu_pro": {"valore": 75.0, "fonte": "x"},
                              "extractbench": {"valore": 70.0, "fonte": "x"}}, SORGENTI)
    assert completo["sicurezza_report"] > solo_uno["sicurezza_report"]


# ── generazione ───────────────────────────────────────────────────────────────

def _genera(precedente, leggi=None, oggi=OGGI, sorgenti=SORGENTI):
    raccolta = G.raccogli(sorgenti, leggi, precedente, oggi)
    return G.genera(sorgenti, raccolta, precedente, oggi), raccolta


def test_catalogo_generato_valido_compatto_e_completo(precedente):
    nuovo, _ = _genera(precedente)
    assert hardware.valida_catalogo_esteso(json.loads(json.dumps(nuovo))) and type(nuovo["versione"]) is int
    testo = G.formatta(nuovo)
    assert json.loads(testo) == nuovo and len(testo.encode()) < 40 * 1024
    assert 12 <= len(nuovo["modelli"]) <= 25
    assert len({m["tag"] for m in nuovo["modelli"]}) == len(nuovo["modelli"])
    for f, elenco in nuovo["download_per_fascia"].items():
        assert len(elenco) >= 2, f
    for m in nuovo["modelli"]:
        assert {"fascia_minima", "parametri_b", "parametri_attivi_b", "benchmark"} <= set(m)
        assert G.hardware.memoria_modello(m["tag"], int(m["dimensione_gb"] * 1e9), m["info_kv"], 8192)[0] * GIB \
            >= m["dimensione_gb"] * 1e9


def test_preferenze_cpu_solo_modelli_per_cpu_in_ordine_di_score_cpu(precedente):
    nuovo, _ = _genera(precedente)
    per_pref = {m["prefisso"]: m for m in nuovo["modelli"]}
    for compito, elenco in nuovo["preferenze_cpu"].items():
        assert "gemma4:e4b" in elenco                                     # l'unico misurato senza scheda video
        coda = SORGENTI["coda_cpu"].get(compito, [])                      # ripiego: pensati per la scheda video
        assert elenco[len(elenco) - len(coda):] == coda
        elenco = elenco[:len(elenco) - len(coda)]
        assert all(per_pref[p]["fascia_minima"] in ("T0", "T1") for p in elenco)
        testa = SORGENTI["testa_misurata_cpu"].get(compito)
        resto = elenco[1:] if testa else elenco
        assert not testa or elenco[0] == testa
        voti = [G.score_cpu(per_pref[p]["benchmark"]["punteggi"][compito],
                            hardware.gb_attivi(per_pref[p]["dimensione_gb"], per_pref[p]["parametri_b"],
                                               per_pref[p]["parametri_attivi_b"])) for p in resto
                if p not in {dopo for _, dopo in SORGENTI["precedenze_cpu"]}]      # spostati apposta
        assert voti == sorted(voti, reverse=True), compito


def test_l_ordine_gpu_parte_dalle_indicazioni_dell_autore(precedente):
    nuovo, _ = _genera(precedente)
    fascia = {m["prefisso"]: m["fascia_minima"] for m in nuovo["modelli"]}
    for compito, ancore in SORGENTI["ancore"]["preferenze"].items():
        elenco = nuovo["preferenze"][compito]
        assert set(ancore) <= set(elenco) and len(elenco) == len(set(elenco))
        # Un modello da portatile non scavalca quelli per scheda video per i soli numeri dichiarati.
        piccoli = [p for p in elenco if fascia[p] in ("T0", "T1")]
        assert elenco[-len(piccoli):] == piccoli
    assert nuovo["preferenze"]["rapporto"][0] == "gemma4:26b-a4b"          # 3 esecuzioni riuscite
    assert nuovo["preferenze"]["codice"][0] == "devstral-small-2"          # una prova sola: non confrontabile
    codice = nuovo["preferenze"]["codice"]
    assert codice.index("qwen3.5:9b") < codice.index("gemma4:26b-a4b")     # il 26B lì ha fallito 3 volte
    for f, ancore in SORGENTI["ancore"]["download_per_fascia"].items():
        assert nuovo["download_per_fascia"][f][:len(ancore)] == ancore


PESI = {"a": 0.5, "b": 0.5}


def _scheda(p, voto, fascia="T3", misure=("a", "b")):
    return {"prefisso": p, "fascia_minima": fascia,
            "benchmark": {"punteggi": {"codice": voto}, "misure": {m: {} for m in misure}}}


def _ordine(ancore, *schede, altri=(), evidenze=(), monkeypatch):
    monkeypatch.setattr(G.hardware, "EVIDENZE", [
        {"compito": c, "modello": m, "esecuzioni": n, **({} if ok is None else {"riuscita": ok})} for c, m, n, ok in evidenze])
    per_prefisso = {s["prefisso"]: s for s in schede}
    return G._con_ancore(list(ancore), [per_prefisso[p] for p in altri], "codice", per_prefisso, PESI)


@pytest.mark.parametrize("voto,evidenze,misure,atteso", [
    (65.0, (), ("a", "b"), ["x", "y"]),                                  # 5 punti esatti non bastano
    (65.1, (), ("a", "b"), ["y", "x"]),
    (65.1, (), ("a",), ["y", "x"]),                                      # metà del peso basta
    (90.0, (), (), ["x", "y"]),                                          # nessuna prova vera: non si confronta
    (90.0, (("codice", "x", 3, True),), ("a", "b"), ["x", "y"]),         # posto provato
    (90.0, (("codice", "x", 2, True),), ("a", "b"), ["y", "x"]),         # due esecuzioni sono poche
    (90.0, (("codice", "x", 3, None),), ("a", "b"), ["y", "x"]),         # senza un esito non prova niente
    (90.0, (("chat", "x", 3, True),), ("a", "b"), ["y", "x"]),           # vale solo per il suo compito
    (90.0, (("codice", "y:q4", 3, False),), ("a", "b"), ["x", "y"]),     # chi ha fallito non sale
])
def test_un_ancora_si_supera_solo_con_un_distacco_netto(monkeypatch, voto, evidenze, misure, atteso):
    x, y = _scheda("x", 60.0), _scheda("y", voto, misure=misure)
    assert _ordine(["x", "y"], x, y, evidenze=evidenze, monkeypatch=monkeypatch) == atteso
    assert _ordine(["x"], x, y, altri=["y"], evidenze=evidenze, monkeypatch=monkeypatch) == atteso


def test_un_ancora_con_poche_prove_non_crolla(monkeypatch):
    """Il suo punteggio basso viene da numeri che mancano, non da una qualità misurata."""
    assert _ordine(["x", "y"], _scheda("x", 20.0, misure=()), _scheda("y", 90.0), monkeypatch=monkeypatch) == ["x", "y"]


def test_niente_passa_davanti_a_un_posto_provato_nemmeno_girandogli_intorno(monkeypatch):
    schede = [_scheda("a1", 50.0), _scheda("ferma", 50.0), _scheda("nuovo", 99.0), _scheda("piccolo", 99.0, "T0")]
    esito = _ordine(["a1", "ferma"], *schede, altri=["nuovo", "piccolo"], evidenze=[("codice", "ferma", 3, True)],
                    monkeypatch=monkeypatch)
    assert esito == ["a1", "ferma", "nuovo", "piccolo"]


def test_le_evidenze_con_tre_esecuzioni_dicono_com_e_andata():
    for e in hardware.EVIDENZE:
        if e.get("prova") == "banco":       # voti nelle prove lunghe: non dicono se il lavoro è riuscito
            assert "riuscita" not in e, e
            continue
        assert isinstance(e.get("riuscita"), bool) == (e["esecuzioni"] >= G.ESECUZIONI_ANCORA), e


def test_il_banco_di_riferimento_non_ferma_posti_nel_catalogo(monkeypatch):
    assert any(e.get("prova") == "banco" and e["esecuzioni"] >= G.ESECUZIONI_ANCORA for e in hardware.EVIDENZE)
    con = {c: G._esiti_misurati(c) for c in hardware.COMPITI_CATALOGO}
    monkeypatch.setattr(G.hardware, "EVIDENZE", [e for e in hardware.EVIDENZE if e.get("prova") != "banco"])
    assert con == {c: G._esiti_misurati(c) for c in hardware.COMPITI_CATALOGO}


def test_il_report_spiega_le_indicazioni_superate(precedente):
    nuovo, _ = _genera(precedente)
    righe = {(r["compito"], r["indicazione"]): r["davanti"] for r in G.indicazioni_superate(SORGENTI, nuovo)}
    assert righe["chat", "gemma4:12b"] == ["gemma4:31b"]
    assert "gemma4:26b-a4b" in righe["sicurezza_report", "gemma4:12b"]
    assert ("rapporto", "gemma4:26b-a4b") not in righe and ("codice", "devstral-small-2") not in righe


def test_qwen3_coder_next_non_e_piu_escluso_per_il_peso(precedente):
    m = next(m for m in precedente["modelli"] if m["tag"].startswith("qwen3-coder-next"))
    assert "qwen3-coder-next" in precedente["preferenze"]["codice"] and "Non misurato con Verice" in m["descrizione"]
    assert not any("GB" in e["motivo"] for e in SORGENTI["esclusi"])       # nessuno è escluso per la sola dimensione


# ── freschezza delle fonti ────────────────────────────────────────────────────

PAGINA_BFCL = '<b><i>Last Updated:\n        2026-12-01 &nbsp;</i></b>'


def test_freschezza_legge_la_data_dei_dati():
    righe = {r["fonte"]: r for r in G.freschezza(SORGENTI, _rete({**RISPOSTE, "leaderboard.html": PAGINA_BFCL}), OGGI)}
    assert righe["LiveBench"]["dati_al"] == "2026-06-25"                   # dall'indirizzo della tabella
    assert righe["LiveCodeBench"]["dati_al"] == "2025-01-01"               # l'ultima domanda
    assert righe["BFCL"] == {"fonte": "BFCL", "dati_al": "2026-12-01", "giorni": 20, "dal_manifesto": False, "vecchia": False}
    assert righe["EvalPlus"]["dal_manifesto"] and righe["EvalPlus"]["vecchia"]
    assert "Hugging Face" not in righe                                     # non è una classifica


@pytest.mark.parametrize("leggi", [None, _rete({}), _rete({"leaderboard.html": "<html>2026-99-99", "performances": "{}"})])
def test_freschezza_senza_rete_usa_la_data_del_manifesto(leggi):
    righe = {r["fonte"]: r for r in G.freschezza(SORGENTI, leggi, OGGI)}
    assert all(r["dati_al"] for r in righe.values()) and righe["BFCL"]["dal_manifesto"]


@pytest.mark.parametrize("oggi,vecchia", [("2026-03-02", False), ("2026-03-03", True)])
def test_freschezza_soglia_a_60_giorni(oggi, vecchia):
    s = {"fonti": {"x": {"nome": "X", "url": ["https://livebench.ai/x"], "dati_al": "2026-01-01"},
                   "y": {"nome": "Y", "url": ["https://livebench.ai/y"]}}}
    x, y = G.freschezza(s, None, oggi)
    assert x["vecchia"] is vecchia and y == {"fonte": "Y", "dati_al": None, "giorni": None, "dal_manifesto": False, "vecchia": True}


# ── scoperta dei candidati ────────────────────────────────────────────────────

def _libreria(*voci):
    return "<ul>" + "".join(f'<li><a href="/library/{n}" class="x"><h2>{n}</h2></a><span title="{d}">ieri</span></li>'
                            for n, d in voci) + "</ul>"


def _pagina_tag(nome, **tag):
    """Ogni tag compare due volte (telefono e computer), come nella pagina vera."""
    riga = '<a href="/library/{n}:{t}" class="y">{n}:{t}</a><span class="font-mono"> {d}</span> • 5.3GB •'
    return "".join(riga.format(n=nome, t=t.replace("__", "-"), d=d * 12) * 2 for t, d in tag.items())


RECENTE = "Dec 15, 2026 7:13 PM UTC"
PESANTE = _manifest(("model", 37_000_000_000))
SCOPERTA = {
    **RISPOSTE,
    "ollama.com/library?sort": _libreria(
        ("qwen4", RECENTE), ("granite4.2", RECENTE), ("glm-solo-cloud", RECENTE), ("qwen-vecchio", "Jan 1, 2025 1:00 AM UTC"),
        ("llama9", RECENTE), ("qwen3-embedding", RECENTE), ("gemma3", RECENTE), ("qwen|malo`<b>", RECENTE)),
    "library/qwen4/tags": _pagina_tag("qwen4", **{"latest": "a", "35b__a3b": "a", "35b__a3b__q4_K_M": "a", "35b": "b",
                                                  "35b__a3b__mlx__bf16": "c", "35b__cloud": "d"}),
    "library/granite4.2/tags": _pagina_tag("granite4.2", **{"latest": "a", "8b": "a", "3b": "b", "3b__q2_K": "c", "30b": "d",
                                                            "30b__q2_K": "e", "x`|<": "f"}),
    "library/glm-solo-cloud/tags": _pagina_tag("glm-solo-cloud", latest="a"),
    "library/qwen4/manifests": PESANTE, "library/granite4.2/manifests": _manifest(("model", 17_700_000_000)),
    "library/glm-solo-cloud/manifests": {"layers": []},
    "author=Qwen": [{"id": "Qwen/Qwen4-35B-A3B-FP8"}, {"id": "Qwen/Qwen4-35B-A3B", "evalResults": _hf(
        ("Idavidrein/gpqa", "diamond", 86.9, None), ("TIGER-Lab/MMLU-Pro", "mmlu_pro", 99.0, 12))["evalResults"]}],
    "author=ibm-granite": [{"id": "ibm-granite/granite-4.2-30b"}],
    "livebench.ai/data/": "model,long_agentic,coding\nqwen4-35b-a3b,24.7,53.1\n",
}


def test_scoperta_elenca_solo_i_modelli_nuovi_delle_famiglie_in_lista():
    leggi = _rete(SCOPERTA)
    esito = G.scopri_candidati(SORGENTI, leggi, OGGI)
    assert esito["stato"] == "ok"
    per_tag = {c["tag"]: c for c in esito["candidati"]}
    assert set(per_tag) == {"qwen4:35b", "granite4.2:30b"}                 # una riga per taglia, niente latest, MLX, cloud
    q = per_tag["qwen4:35b"]
    assert q["gb"] == 37.0 and q["hf"] == "Qwen/Qwen4-35B-A3B" and q["aggiornato"] == "2026-12-15"
    assert "LiveBench 2.0 coding 53.1" in q["voti"] and "GPQA Diamond 86.9" in q["voti"]
    assert not any("99" in v for v in q["voti"])                          # numeri proposti da terzi: mai
    assert per_tag["granite4.2:30b"]["hf"] == "ibm-granite/granite-4.2-30b"
    assert esito["leggeri"] == ["granite4.2:3b-q2_K"]                      # di un modello già in catalogo
    chieste = " ".join(leggi.chiesti)
    assert not any(x in chieste for x in ("llama9", "embedding", "gemma3/", "qwen-vecchio", "malo"))


def test_i_candidati_gia_visti_non_tornano():
    s = copy.deepcopy(SORGENTI)
    s["scoperta"]["visti"] |= {"qwen4": "provato", "granite4.2:30b": "provato"}
    assert G.scopri_candidati(s, _rete(SCOPERTA), OGGI)["candidati"] == []


@pytest.mark.parametrize("risposte,stato", [
    ({}, "scoperta non riuscita"),
    ({"ollama.com/library?sort": "<html>nuovo sito</html>"}, "scoperta non riuscita"),
    ({**SCOPERTA, "library/qwen4/tags": "<html>nuova pagina</html>"}, "1 modelli saltati"),
    ({**SCOPERTA, "library/qwen4/manifests": "non json"}, "1 modelli saltati"),
])
def test_una_pagina_cambiata_non_ferma_niente(risposte, stato):
    esito = G.scopri_candidati(SORGENTI, _rete(risposte), OGGI)
    assert stato in esito["stato"] and "qwen4:35b" not in {c["tag"] for c in esito["candidati"]}


def test_la_scoperta_ha_un_tempo_massimo():
    ore = iter([0.0, 1.0, G.SECONDI_SCOPERTA + 1.0])
    esito = G.scopri_candidati(SORGENTI, _rete(SCOPERTA), OGGI, orologio=lambda: next(ore))
    assert [c["tag"] for c in esito["candidati"]] == ["qwen4:35b"] and "incompleto" in esito["stato"]


def test_i_candidati_stanno_nel_report_e_mai_nel_catalogo(monkeypatch, tmp_path, precedente):
    monkeypatch.setattr(G, "leggi_rete", _rete(SCOPERTA))
    uscita, report = tmp_path / "c.json", tmp_path / "r.md"
    uscita.write_text(json.dumps(precedente), encoding="utf-8")
    assert G.main(["--catalogo", str(uscita), "--report-md", str(report), "--oggi", OGGI]) == 0
    testo = report.read_text(encoding="utf-8")
    assert "### Candidati" in testo and "`qwen4:35b`" in testo and "### Freschezza delle fonti" in testo
    assert "### Indicazioni dell'autore superate" in testo and "malo" not in testo
    assert "qwen4" not in uscita.read_text(encoding="utf-8")
    # Senza report non c'è nessuno a cui mostrarli: niente richieste inutili.
    leggi = _rete(SCOPERTA)
    monkeypatch.setattr(G, "leggi_rete", leggi)
    assert G.main(["--catalogo", str(uscita), "--dry-run", "--oggi", OGGI]) == 0
    assert not any("ollama.com/library" in u for u in leggi.chiesti)


def _testi(m):
    return (m["motivo"] + " " + m["descrizione"]).lower()


@pytest.mark.parametrize("quale", ["generato", "pubblicato"])
def test_la_misura_fase_1_decide_i_modelli_senza_scheda_video(precedente, quale):
    """docs/misure/fase1_risultati/t1.md batte i benchmark dichiarati dai produttori."""
    cat = _genera(precedente)[0] if quale == "generato" else precedente
    per_tag = {m["tag"]: m for m in cat["modelli"]}
    motivi = {e["tag"]: e["motivo"] for e in SORGENTI["esclusi"]}
    # Bocciato: fuori da ogni elenco, e il motivo rimanda alla misura.
    assert "docs/misure/fase1_risultati/t1.md" in motivi["lfm3:1.7b"] and "lfm3:1.7b" not in per_tag
    elenchi = [e for k in ("preferenze", "preferenze_cpu", "download_per_fascia") for e in cat[k].values()]
    assert not any("lfm3" in x for e in elenchi for x in e)
    cpu = cat["preferenze_cpu"]
    assert cpu["sicurezza_analisi"][:2] == ["gemma4:e4b", "qwen3.5:4b"] and cpu["rapporto"][0] == "gemma4:e4b"
    assert cpu["chat"][:2] == ["gemma4:e4b", "granite4.2:3b"]
    assert cat["download_per_fascia"]["T1"][:2] == ["gemma4:e4b", "qwen3.5:4b"]
    # Le schede dicono il vero: i tre misurati non sono più «non misurati», e Granite non è «attento».
    for tag in ("gemma4:e4b", "qwen3.5:4b", "granite4.2:3b"):
        assert "non misurato con verice" not in _testi(per_tag[tag]) and "non ancora provato" not in _testi(per_tag[tag])
        assert "16/12/2026" in per_tag[tag]["descrizione"]
    for tag in ("granite4.2:3b", "granite4.2:8b"):
        assert "attento alle istruzioni" not in _testi(per_tag[tag])
    assert "non misurato con verice" in _testi(per_tag["granite4.2:8b"])


@pytest.mark.parametrize("quale", ["generato", "pubblicato"])
def test_sul_processore_nemotron_mai_misurato_sta_dietro_a_gemma4_e4b(precedente, quale):
    cat = _genera(precedente)[0] if quale == "generato" else precedente
    nemotron = "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB"
    for compito in ("chat", "sicurezza_report"):
        elenco = cat["preferenze_cpu"][compito]
        assert elenco.index("gemma4:e4b") < elenco.index(nemotron), compito


def test_una_precedenza_vale_anche_se_i_benchmark_dicono_il_contrario(precedente):
    """Sposta solo il modello indicato, subito dopo l'altro; chi non è in elenco si ignora."""
    senza = copy.deepcopy(SORGENTI) | {"precedenze_cpu": [], "testa_misurata_cpu": {}}
    prima = _genera(precedente, sorgenti=senza)[0]["preferenze_cpu"]["chat"]
    a, b = prima[2], prima[0]
    con = senza | {"precedenze_cpu": [[a, b], ["assente:1b", a], [a, "assente:1b"]]}
    dopo = _genera(precedente, sorgenti=con)[0]["preferenze_cpu"]["chat"]
    assert dopo == [prima[1], a, b, *prima[3:]]


@pytest.mark.parametrize("quale", ["generato", "pubblicato"])
def test_gemma4_e2b_mai_misurato_non_scavalca_i_misurati(precedente, quale):
    cat = _genera(precedente)[0] if quale == "generato" else precedente
    m = next(m for m in cat["modelli"] if m["tag"] == "gemma4:e2b")
    assert "Non misurato con Verice" in m["descrizione"] and "Non ancora provato con Verice" in m["motivo"]
    visto = 0
    for chiave in ("preferenze", "preferenze_cpu", "download_per_fascia"):
        for nome, elenco in cat[chiave].items():
            if "gemma4:e2b" in elenco:
                visto += 1
                dopo = elenco[elenco.index("gemma4:e2b"):]
                assert not {"qwen3.5:4b", "granite4.2:3b", "gemma4:e4b"} & set(dopo), f"{chiave}.{nome}"
    assert visto


def test_una_misura_nuova_aggiorna_punteggi_e_peso(precedente):
    leggi = _rete({**RISPOSTE, "library/qwen3.5/manifests/9b": _manifest(("model", 6_000_000_000), ("projector", 10**9))})
    nuovo, raccolta = _genera(precedente, leggi)
    m = next(x for x in nuovo["modelli"] if x["tag"] == "qwen3.5:9b")
    assert m["dimensione_gb"] == 7.0
    assert m["benchmark"]["misure"]["livecodebench"] == {"valore": 70.0, "fonte": "LiveCodeBench", "letta_il": OGGI}
    assert m["benchmark"]["misure"]["bfcl"]["valore"] == 61.2
    assert raccolta["stato"]["livebench"] == "ok"
    assert all(u.startswith("https://") for u in leggi.chiesti)


def test_sorgente_giu_conserva_gli_ultimi_valori_validi(precedente):
    primo, _ = _genera(precedente, _rete(RISPOSTE))
    dopo, raccolta = _genera(primo, _rete(RISPOSTE, giu=("performances_generation", "data_overall")), oggi="2026-12-28")
    prima9 = next(x for x in primo["modelli"] if x["tag"] == "qwen3.5:9b")
    dopo9 = next(x for x in dopo["modelli"] if x["tag"] == "qwen3.5:9b")
    assert dopo9["benchmark"] == prima9["benchmark"]                      # non torna al seme, non si azzera
    assert raccolta["stato"]["livecodebench"] != "ok" and raccolta["stato"]["evalplus"] == "ok"
    # Tutto giù: il catalogo resta quello.
    fermo, raccolta = _genera(primo, _rete({}), oggi="2027-01-04")
    assert not G.cambi_sostanziali(primo, fermo) and all(s != "ok" for s in raccolta["stato"].values())


def test_risposta_rotta_vale_come_sorgente_giu(precedente):
    atteso, _ = _genera(precedente)
    rotte = {k: "<html>manutenzione</html>" for k in RISPOSTE}
    nuovo, raccolta = _genera(precedente, _rete(rotte))
    assert not G.cambi_sostanziali(atteso, nuovo)
    for fonte in ("livebench", "evalplus", "livecodebench", "bfcl"):
        assert raccolta["stato"][fonte] != "ok"


def test_tag_sparito_dalla_libreria_esce_dal_catalogo(precedente):
    nuovo, raccolta = _genera(precedente, _rete(RISPOSTE, assenti=("library/qwen3.5/manifests/2b",)))
    assert "qwen3.5:2b" in raccolta["assenti"]
    assert "qwen3.5:2b" not in {m["tag"] for m in nuovo["modelli"]}
    assert hardware.valida_catalogo_esteso(nuovo)


def test_rigenerare_senza_novita_non_cambia_nulla(precedente):
    uno, _ = _genera(precedente, _rete(RISPOSTE), oggi="2026-12-21")
    due, _ = _genera(uno, _rete(RISPOSTE), oggi="2026-12-28")
    assert uno["aggiornato_il"] == "2026-12-21" and due["aggiornato_il"] == "2026-12-28"
    assert not G.cambi_sostanziali(uno, due)
    assert {k: v for k, v in uno.items() if k != "aggiornato_il"} == {k: v for k, v in due.items() if k != "aggiornato_il"}
    due["modelli"][0]["dimensione_gb"] += 1
    assert G.cambi_sostanziali(uno, due)


def test_il_catalogo_del_repo_e_quello_del_generatore(precedente):
    """Il file versionato non si ritocca a mano: si cambia il manifesto e si rigenera."""
    nuovo, _ = _genera(precedente)
    assert not G.cambi_sostanziali(precedente, nuovo)


# ── gate anti-degrado ─────────────────────────────────────────────────────────

def test_gate_lascia_passare_un_aggiornamento_normale(precedente):
    nuovo = copy.deepcopy(precedente)
    nuovo["modelli"][0]["dimensione_gb"] += 0.01
    nuovo["preferenze"]["chat"][0], nuovo["preferenze"]["chat"][1] = nuovo["preferenze"]["chat"][1], nuovo["preferenze"]["chat"][0]
    assert G.verifica_anti_degrado(precedente, nuovo) == {"auto_merge_sicuro": True, "motivi_blocco": []}


def _una_per_fascia(d):
    d["download_per_fascia"]["T0"] = d["download_per_fascia"]["T0"][:1]


def _pochi_modelli(d):
    tieni = {t for f in d["download_per_fascia"].values() for t in f[:2]}
    d["modelli"] = [m for m in d["modelli"] if m["tag"] in tieni]
    for f in d["download_per_fascia"]:
        d["download_per_fascia"][f] = d["download_per_fascia"][f][:2]


def _primi_ribaltati(d):
    for chiave in ("preferenze", "preferenze_cpu"):
        for elenco in d[chiave].values():
            elenco.reverse()


def _non_valido(d):
    d["versione"] = 2


@pytest.mark.parametrize("guasta,parola", [(_una_per_fascia, "T0"), (_pochi_modelli, "modelli totali"),
                                           (_primi_ribaltati, "primi posti"), (_non_valido, "versione")])
def test_gate_blocca_e_dice_perche(precedente, guasta, parola):
    nuovo = copy.deepcopy(precedente)
    guasta(nuovo)
    esito = G.verifica_anti_degrado(precedente, nuovo)
    assert esito["auto_merge_sicuro"] is False and any(parola in m for m in esito["motivi_blocco"]), esito


def test_gate_controlla_l_invariante_fisico(precedente, monkeypatch):
    monkeypatch.setattr(G.hardware, "memoria_modello", lambda *a, **k: (1.0, "stimata"))
    esito = G.verifica_anti_degrado(precedente, copy.deepcopy(precedente))
    assert esito["auto_merge_sicuro"] is False and any("memoria" in m for m in esito["motivi_blocco"])


# ── riga di comando ───────────────────────────────────────────────────────────

def test_cli_offline_dry_run_non_scrive(tmp_path, precedente, capsys):
    uscita = tmp_path / "catalogo.json"
    vecchio = copy.deepcopy(precedente)
    vecchio["modelli"][0]["dimensione_gb"] = 9.99
    uscita.write_text(json.dumps(vecchio), encoding="utf-8")
    prima = uscita.read_bytes()
    report, esito = tmp_path / "r.md", tmp_path / "esito.json"
    assert G.main(["--offline", "--dry-run", "--catalogo", str(uscita), "--report-md", str(report),
                   "--esito-json", str(esito)]) == 0
    assert uscita.read_bytes() == prima
    d = json.loads(esito.read_text())
    assert d["cambiato"] is True and isinstance(d["auto_merge_sicuro"], bool) and isinstance(d["motivi_blocco"], list)
    testo = report.read_text(encoding="utf-8")
    assert "| " in testo and "9.99" in testo and precedente["modelli"][0]["tag"] in testo
    assert "### Freschezza delle fonti" in testo and "### Candidati" not in testo      # offline: niente da scoprire
    # Senza --dry-run scrive; rifarlo non cambia nemmeno un byte (neanche la data).
    assert G.main(["--offline", "--catalogo", str(uscita), "--oggi", "2026-12-21"]) == 0
    scritto = uscita.read_bytes()
    assert scritto != prima and hardware.valida_catalogo_esteso(json.loads(scritto))
    assert G.main(["--offline", "--catalogo", str(uscita), "--oggi", "2026-12-28", "--esito-json", str(esito)]) == 0
    assert uscita.read_bytes() == scritto and json.loads(esito.read_text())["cambiato"] is False


def test_offline_non_apre_connessioni(monkeypatch, tmp_path, precedente):
    monkeypatch.setattr(G.urllib.request, "OpenerDirector", None)
    monkeypatch.setattr(G, "leggi_rete", lambda url: pytest.fail(f"rete in --offline: {url}"))
    assert G.main(["--offline", "--dry-run"]) == 0


def test_campioni_da_cartella(tmp_path, precedente):
    for pezzo, corpo in RISPOSTE.items():
        url = next(u for u in G.url_classifiche(SORGENTI) if pezzo in u)
        (tmp_path / G.nome_campione(url)).write_text(corpo if isinstance(corpo, str) else json.dumps(corpo))
    uscita = tmp_path / "c.json"
    uscita.write_text(json.dumps(precedente))
    assert G.main(["--offline", "--campioni", str(tmp_path), "--catalogo", str(uscita)]) == 0
    m = next(x for x in json.loads(uscita.read_text())["modelli"] if x["tag"] == "qwen3.5:9b")
    assert m["benchmark"]["misure"]["bfcl"]["fonte"] == "BFCL"


@pytest.mark.parametrize("url", ["http://livebench.ai/x", "https://example.com/x", "https://livebench.ai.evil.example/x",
                                 "https://ollama.com.evil.example/library", "https://registry.ollama.com/x",
                                 "file:///etc/passwd"])
def test_rete_solo_https_e_host_previsti(url):
    with pytest.raises(G.SorgenteGiu):
        G.leggi_rete(url)


def test_il_codice_di_raccolta_non_entra_nel_runtime():
    for p in (RADICE / "src").rglob("*.py"):
        testo = p.read_text(encoding="utf-8")
        assert "genera_catalogo" not in re.sub(r'""".*?"""|#.*', "", testo, flags=re.S), p
        assert "livebench.ai" not in testo and "registry.ollama.ai/v2" not in testo, p


# ── workflow ──────────────────────────────────────────────────────────────────

def test_workflow_settimanale_con_permessi_minimi_e_guardrail():
    y = (RADICE / ".github" / "workflows" / "aggiorna-catalogo.yml").read_text(encoding="utf-8")
    assert 'cron: "0 6 * * 1"' in y and "workflow_dispatch:" in y and "dry_run:" in y and "type: boolean" in y
    blocco = re.search(r"^permissions:\n((?:  .+\n)+)", y, re.M).group(1)
    assert sorted(x.split("#")[0].strip() for x in blocco.strip().splitlines()) == ["contents: write", "pull-requests: write"]
    assert "scripts/genera_catalogo.py --report-md /tmp/report_catalogo.md" in y
    for pezzo in ("bot/aggiorna-catalogo", "gh pr merge", "--auto --squash", "revisione-manuale", "auto_merge_sicuro",
                  "src/verice/catalogo_modelli.json", "tests/test_verice_anti_leak.py", "tests/test_genera_catalogo.py",
                  "tests/test_verice_hardware.py", "tests/test_verice_catalogo.py"):
        assert pezzo in y, pezzo
    # Le azioni sono fissate a un commit, e nessun dato esterno entra negli script con ${{ }}.
    assert all(re.search(r"@[0-9a-f]{40}\b", r) for r in y.splitlines() if "uses:" in r)
    for passo in re.findall(r"run: \|\n((?: {10,}.*\n|\n)+)", y):
        assert "${{" not in passo
