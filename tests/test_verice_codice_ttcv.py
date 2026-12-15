"""TDD tests for TTCV (Test-Time Compute Verificato) in Programmatore · Analisi repo."""
import json
from pathlib import Path

from verice import motori
from verice import vestiti as V
from verice.vestiti.codice import grafo as G
from verice.vestiti.codice import plugin as plugin_codice
from verice.vestiti.codice import repo as R
from verice.vestiti.codice import ttcv

GIB = 2 ** 30
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})

CALC = "def somma(a, b):\n    return a - b\n"
TEST_CALC = (
    "import unittest\n"
    "from calc import somma\n\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_somma(self):\n"
    "        self.assertEqual(somma(2, 3), 5)\n\n"
    "    def test_zero(self):\n"
    "        self.assertEqual(somma(0, 0), 0)\n"
)


class SequenzaModello:
    def __init__(self, risposte):
        self.risposte = list(risposte)
        self.chiamate = []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append({"modello": modello, "messaggi": messaggi, **kw})
        if self.risposte:
            r = self.risposte.pop(0)
            if isinstance(r, Exception):
                raise r
            return r, {"motivo": "stop"}
        return "Nessuna modifica.", {"motivo": "stop"}


def _istantanea(base: Path) -> dict[str, bytes]:
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def _esegui_analisi(monkeypatch, risposte, *, sorgenti=None, richiesta="Correggi somma in calc.py",
                    docker=False, esegui=None, hw=None, ttcv_attivo=True):
    seq = SequenzaModello(risposte)
    monkeypatch.setattr(R, "chat_completa", seq)
    sorg = sorgenti or {"calc.py": CALC, "test_calc.py": TEST_CALC}
    instr = R.Instradamento("allegati", richiesta, sorgenti=sorg)
    eventi = list(R.analizza(
        E4B, "gemma4:e4b", instr, docker=docker, esegui=esegui, hw=hw,
        kv_type="q8_0", ttcv=ttcv_attivo,
    ))
    return eventi[-1], seq


def test_budget_ttcv_adattamento_hardware():
    hw_t3 = {"ram_gib": 24.0, "gpu": [{"nome": "Metal", "vram_gib": 16.0}], "memoria_unificata": True}
    b_t3 = ttcv.budget_ttcv(hw_t3, docker_attivo=True)
    assert b_t3["fascia"] == "T3"
    assert b_t3["max_tentativi"] == 3
    assert b_t3["usa_docker"] is True

    # Hard cap assoluto = 3
    b_cap = ttcv.budget_ttcv(hw_t3, docker_attivo=True, max_tentativi=99)
    assert b_cap["max_tentativi"] == 3

    # T1 solo CPU -> riduce tentativi e salta loop Docker pesanti
    hw_t1 = {"ram_gib": 16.0, "gpu": [], "memoria_unificata": False}
    b_t1 = ttcv.budget_ttcv(hw_t1, docker_attivo=True)
    assert b_t1["fascia"] == "T1"
    assert b_t1["max_tentativi"] == 2
    assert b_t1["usa_docker"] is False
    assert "T1" in b_t1["motivo"] or "CPU" in b_t1["motivo"]

    # T0 -> max 2 tentativi (1 riparazione), niente Docker
    hw_t0 = {"ram_gib": 8.0, "gpu": [], "memoria_unificata": False}
    b_t0 = ttcv.budget_ttcv(hw_t0, docker_attivo=True)
    assert b_t0["fascia"] == "T0"
    assert b_t0["max_tentativi"] == 2
    assert b_t0["usa_docker"] is False

    # Senza Docker su T3 -> niente loop dinamico e max 2 tentativi
    b_no_docker = ttcv.budget_ttcv(hw_t3, docker_attivo=False)
    assert b_no_docker["usa_docker"] is False
    assert b_no_docker["max_tentativi"] == 2


def test_gate_copia_isolata_non_tocca_originale(tmp_path):
    orig = "def f():\n    return 1\n"
    nuovo = "def f():\n    return 2\n"
    p = tmp_path / "mod.py"
    p.write_text(orig, encoding="utf-8")
    prima = _istantanea(tmp_path)

    diff = R.diff_unificato("mod.py", orig, nuovo)
    ok = ttcv.gate_copia_isolata({"mod.py": orig}, {"mod.py": nuovo}, diff)
    assert ok["ok"] is True

    rotto = ttcv.gate_copia_isolata({"mod.py": orig}, {"mod.py": nuovo}, "--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1,2 @@\n-riga inesistente\n+alt\n")
    assert rotto["ok"] is False
    assert _istantanea(tmp_path) == prima


def test_gate_statico_ast_e_delta_sicurezza():
    lib = R.libreria()
    # Pre-esistente md5 non introdotto dalla patch -> ammesso se nessun NUOVO finding viene introdotto
    orig_con_md5 = "import hashlib\n\ndef digest(x):\n    return hashlib.md5(x).hexdigest()\n\ndef v():\n    return 1\n"
    nuovo_pulito = orig_con_md5.replace("return 1", "return 2")
    res_ok = ttcv.gate_statico({"app.py": orig_con_md5}, {"app.py": nuovo_pulito}, lib)
    assert res_ok["ok"] is True
    assert res_ok["nuovi_finding"] == []

    # Patch con SyntaxError -> respinta
    res_ast = ttcv.gate_statico({"app.py": orig_con_md5}, {"app.py": "def v(:\n"}, lib)
    assert res_ast["ok"] is False
    assert "sintassi" in res_ast["dettaglio"].lower()

    # Patch che introduce eval(x) -> respinta per delta sicurezza
    nuovo_insicuro = orig_con_md5.replace("return 1", "return eval(str(digest))")
    res_sec = ttcv.gate_statico({"app.py": orig_con_md5}, {"app.py": nuovo_insicuro}, lib)
    assert res_sec["ok"] is False
    assert len(res_sec["nuovi_finding"]) >= 1
    assert any("eval" in (f.get("regola", "") + f.get("titolo", "")).lower() for f in res_sec["nuovi_finding"])


def test_gate_dinamico_isola_regressioni():
    sorg = {"calc.py": CALC, "test_calc.py": TEST_CALC}
    g = G.costruisci(sorg, set(sorg))

    def esegui_ok(file, moduli):
        fissa = "a + b" in file["calc.py"]
        return {"stato": "completato", "test": {
            "test_calc.T.test_somma": {"esito": "passato" if fissa else "fallito"},
            "test_calc.T.test_zero": {"esito": "passato"},
        }}

    res_ok = ttcv.gate_dinamico(g, {"calc.py": "def somma(a, b):\n    return a + b\n"}, esegui_ok)
    assert res_ok["ok"] is True
    assert res_ok["regressioni"] == []
    assert res_ok["prima"] == [1, 2]
    assert res_ok["dopo"] == [2, 2]

    def esegui_reg(file, moduli):
        rotte = "1 / 0" in file["calc.py"]
        return {"stato": "completato", "test": {
            "test_calc.T.test_somma": {"esito": "fallito"},
            "test_calc.T.test_zero": {"esito": "errore" if rotte else "passato"},
        }}

    res_ko = ttcv.gate_dinamico(g, {"calc.py": "def somma(a, b):\n    return 1 / 0\n"}, esegui_reg)
    assert res_ko["ok"] is False
    assert "test_calc.T.test_zero" in res_ko["regressioni"]


def test_ttcv_ciclo_chiuso_ripara_errore_sicurezza_al_tentativo_2(monkeypatch):
    hw_t3 = {"ram_gib": 24.0, "gpu": [{"nome": "Metal", "vram_gib": 16.0}], "memoria_unificata": True}
    patch_insicura = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return eval(f'{a}+{b}')\n>>>>>>> SOSTITUISCI\n"
    )
    patch_sana = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return a + b\n>>>>>>> SOSTITUISCI\n"
    )

    def esegui(file, moduli):
        ok = "a + b" in file["calc.py"]
        return {"stato": "completato", "test": {
            "test_calc.T.test_somma": {"esito": "passato" if ok else "fallito"},
            "test_calc.T.test_zero": {"esito": "passato"},
        }}

    verdetto_ok = json.dumps({"approvata": True, "motivo": "Coerente", "problemi": []})
    fine, seq = _esegui_analisi(monkeypatch, [patch_insicura, patch_sana, verdetto_ok], docker=lambda: True,
                                esegui=esegui, hw=hw_t3)
    chiamate_patch = [c for c in seq.chiamate if c.get("max_token") != R.MAX_TOKEN_REVISIONE]
    assert len(chiamate_patch) == 2
    # Il secondo prompt riceve solo l'errore deterministico (delta sicurezza), non opinioni libere
    prompt_rip = "\n".join(m["content"] for m in chiamate_patch[1]["messaggi"])
    assert "sicurezza" in prompt_rip.lower() or "eval" in prompt_rip.lower()

    cert = fine["dettagli"]["ttcv"]
    assert cert["tentativi_usati"] == 2
    assert cert["max_tentativi"] == 3
    assert cert["budget_esaurito"] is False
    assert cert["verificato"] is True
    assert fine["dettagli"]["verificato"] is True
    art = {a["nome"]: a["contenuto"] for a in fine["artefatti"]}
    assert "proposta.patch" in art
    assert "a + b" in art["proposta.patch"]
    assert "Certificato deterministico" in art["analisi_repo.md"]
    grafo = json.loads(art["grafo_repo.json"])
    assert grafo["verifica"]["ttcv"]["tentativi_usati"] == 2


def test_ttcv_ciclo_chiuso_ripara_regressione_test_in_docker(monkeypatch):
    hw_t3 = {"ram_gib": 24.0, "gpu": [{"nome": "Metal", "vram_gib": 16.0}], "memoria_unificata": True}
    patch_rotta = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return 1\n>>>>>>> SOSTITUISCI\n"
    )
    patch_ok = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return a + b\n>>>>>>> SOSTITUISCI\n"
    )

    def esegui(file, moduli):
        c = file["calc.py"]
        return {"stato": "completato", "test": {
            "test_calc.T.test_somma": {"esito": "passato" if "a + b" in c else "fallito"},
            "test_calc.T.test_zero": {"esito": "passato" if "return 1" not in c else "fallito"},
        }}

    verdetto_ok = json.dumps({"approvata": True, "motivo": "Coerente", "problemi": []})
    fine, seq = _esegui_analisi(monkeypatch, [patch_rotta, patch_ok, verdetto_ok], docker=lambda: True,
                                esegui=esegui, hw=hw_t3)
    chiamate_patch = [c for c in seq.chiamate if c.get("max_token") != R.MAX_TOKEN_REVISIONE]
    assert len(chiamate_patch) == 2
    cert = fine["dettagli"]["ttcv"]
    assert cert["tentativi_usati"] == 2
    assert cert["verificato"] is True
    assert cert["storico"][0]["esito"] == "fallito"
    assert cert["storico"][1]["esito"] == "superato"


def test_ttcv_esaurisce_budget_a_3_tentativi_e_blocca_patch(monkeypatch):
    hw_t3 = {"ram_gib": 24.0, "gpu": [{"nome": "Metal", "vram_gib": 16.0}], "memoria_unificata": True}
    patch_insicura = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return eval(f'{a}+{b}')\n>>>>>>> SOSTITUISCI\n"
    )

    def esegui(file, moduli):
        return {"stato": "completato", "test": {
            "test_calc.T.test_somma": {"esito": "passato"},
            "test_calc.T.test_zero": {"esito": "passato"},
        }}

    fine, seq = _esegui_analisi(
        monkeypatch,
        [patch_insicura, patch_insicura, patch_insicura, patch_insicura],
        docker=lambda: True, esegui=esegui, hw=hw_t3,
    )
    assert len(seq.chiamate) == 3
    cert = fine["dettagli"]["ttcv"]
    assert cert["tentativi_usati"] == 3
    assert cert["max_tentativi"] == 3
    assert cert["budget_esaurito"] is True
    assert cert["verificato"] is False
    assert fine["dettagli"]["verificato"] is False
    art = {a["nome"]: a["contenuto"] for a in fine["artefatti"]}
    assert "proposta.patch" not in art
    assert "budget" in art["analisi_repo.md"].lower() or "esaurit" in art["analisi_repo.md"].lower()


def test_ttcv_hardware_t1_limita_riparazioni_e_salta_docker(monkeypatch):
    hw_t1 = {"ram_gib": 16.0, "gpu": [], "memoria_unificata": False}
    patch_sintassi = (
        "<<<<<<< CERCA file=calc.py\n    return a - b\n=======\n"
        "    return a +\n>>>>>>> SOSTITUISCI\n"
    )

    def vietato(*a, **k):
        raise AssertionError("T1 solo CPU deve saltare Docker")

    fine, seq = _esegui_analisi(
        monkeypatch, [patch_sintassi, patch_sintassi, patch_sintassi],
        docker=lambda: True, esegui=vietato, hw=hw_t1,
    )
    assert len(seq.chiamate) == 2
    cert = fine["dettagli"]["ttcv"]
    assert cert["max_tentativi"] == 2
    assert cert["usa_docker"] is False
    assert cert["tentativi_usati"] == 2
    assert cert["budget_esaurito"] is True


def test_plugin_passa_ttcv_su_analisi_repo(monkeypatch, tmp_path):
    catturati = []

    def finta_analizza(motore, modello, instr, storia, **kw):
        catturati.append(kw)
        yield {"tipo": "risultato", "testo": "ok", "dettagli": {"modalita": "analisi_repo"}}

    monkeypatch.setattr(plugin_codice.repo, "analizza", finta_analizza)
    p = plugin_codice.Programmatore()
    ev = list(p.esegui(V.Contesto("c", "analizza", [], E4B, "gemma4:e4b", 4096,
                                  opzioni={"modalita": "analisi_repo"})))
    assert ev[-1]["tipo"] == "fine"
    assert catturati and catturati[0].get("ttcv") is True
