"""Test unitari R2 per repo.py e ttcv.py (M3):
- patching tollerante all'indentazione con corrispondenza univoca sicura;
- scoperta ed esecuzione test multi-file / layout src/ con gerarchia preservata;
- budget_ttcv R2 opt-in vs retrocompatibilita T1/T3;
- prompt di riparazione arricchito con traceback e righe numerate;
- ciclo TTCV multi-round con esecuzione_locale e adattamento del ragionamento.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from verice import motori
from verice.vestiti.codice import grafo as G
from verice.vestiti.codice import repo as R
from verice.vestiti.codice import sandbox as S
from verice.vestiti.codice import ttcv

GIB = 2 ** 30
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": int(8.9 * GIB)})


def _esegui_in_sottoprocesso_isolato(file_dict: dict[str, str], moduli: list[str], timeout: int = 20) -> dict:
    """Esecutore Python -I -B locale minimale per verificare file_per_prova_progetto end-to-end."""
    runner = (
        "import io, json, os, sys, unittest\n"
        "workdir = sys.argv[1]\n"
        "moduli = json.loads(sys.argv[2])\n"
        "sys.path.insert(0, workdir)\n"
        "os.chdir(workdir)\n"
        "esiti = {}\n"
        "class Res(unittest.TextTestResult):\n"
        "    def addSuccess(self, t): super().addSuccess(t); esiti[t.id()] = ['passato', '']\n"
        "    def addFailure(self, t, e): super().addFailure(t, e); esiti[t.id()] = ['fallito', self._exc_info_to_string(e, t)]\n"
        "    def addError(self, t, e): super().addError(t, e); esiti[getattr(t, 'id', lambda: str(t))()] = ['errore', self._exc_info_to_string(e, t)]\n"
        "suite = unittest.TestSuite()\n"
        "loader = unittest.TestLoader()\n"
        "for m in moduli:\n"
        "    try:\n"
        "        suite.addTests(loader.loadTestsFromName(m))\n"
        "    except Exception as exc:\n"
        "        esiti[m] = ['errore', f'{type(exc).__name__}: {exc}']\n"
        "unittest.TextTestRunner(stream=io.StringIO(), resultclass=Res).run(suite)\n"
        "print('@@R2@@' + json.dumps(esiti))\n"
    )
    with tempfile.TemporaryDirectory(prefix="verice_r2_test_") as tmp:
        rad = Path(tmp)
        for rel, testo in file_dict.items():
            dest = rad / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(testo, encoding="utf-8", newline="\n")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", runner, str(rad), json.dumps(list(moduli))],
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
        assert "@@R2@@" in proc.stdout, proc.stderr
        raw = json.loads(proc.stdout.rsplit("@@R2@@", 1)[1].strip())
        test = {k: {"esito": v[0], "dettaglio": v[1]} for k, v in raw.items()}
        passati = sum(1 for v in test.values() if v["esito"] == "passato")
        return {"stato": "completato", "test": test, "passati": passati, "totale": len(test)}


class _SequenzaModello:
    def __init__(self, risposte):
        self.risposte = list(risposte)
        self.chiamate = []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append({"modello": modello, "messaggi": messaggi, **kw})
        if self.risposte:
            voce = self.risposte.pop(0)
            if callable(voce):
                return voce(motore, modello, messaggi, **kw)
            if isinstance(voce, tuple):
                return voce
            return voce, {"motivo": "stop", "avvisi": []}
        return "Nessuna modifica.", {"motivo": "stop", "avvisi": []}


# ── 1. Matching indent-normalizzato sicuro ───────────────────────────────────

def test_applica_modifiche_indent_normalizzato_univoco_positivo_e_negativo():
    sorg = (
        "class Calc:\n"
        "    def somma(self, a, b):\n"
        "        tot = a - b\n"
        "        return tot\n"
    )
    # 0 spazi in CERCA vs 8 spazi reali (+8)
    blocco_meno = (
        "<<<<<<< CERCA file=calc.py\n"
        "def somma(self, a, b):\n"
        "    tot = a - b\n"
        "    return tot\n"
        "=======\n"
        "def somma(self, a, b):\n"
        "    tot = a + b\n"
        "    return tot\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    mods, _ = R.estrai_modifiche(blocco_meno)
    # Qui "def somma" ha 4 spazi nel file e 0 nel CERCA -> delta +4
    nuovi = R.applica_modifiche(mods, {"calc.py": sorg})
    assert "calc.py" in nuovi
    assert "    def somma(self, a, b):\n        tot = a + b\n        return tot\n" in nuovi["calc.py"]
    assert mods[0].esito == "applicata"

    # 12 spazi in CERCA vs 8 spazi reali (-4) con riga vuota interna
    sorg2 = (
        "class Calc:\n"
        "    def f(self, x):\n"
        "        a = x + 1\n\n"
        "        return a - 1\n"
    )
    blocco_piu = (
        "<<<<<<< CERCA file=calc.py\n"
        "            a = x + 1\n\n"
        "            return a - 1\n"
        "=======\n"
        "            a = x + 2\n\n"
        "            return a\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    mods2, _ = R.estrai_modifiche(blocco_piu)
    nuovi2 = R.applica_modifiche(mods2, {"calc.py": sorg2})
    assert "calc.py" in nuovi2
    assert "        a = x + 2\n\n        return a\n" in nuovi2["calc.py"]


def test_applica_modifiche_rifiuta_ambiguo_tab_e_sost_non_compatibile():
    # Ambiguo su due indentazioni diverse
    file_amb = {
        "a.py": (
            "def f():\n"
            "    return x + 1\n"
            "class C:\n"
            "    def g(self):\n"
            "        return x + 1\n"
        )
    }
    mods_amb, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=a.py\nreturn x + 1\n=======\nreturn x + 2\n>>>>>>> SOSTITUISCI"
    )
    assert R.applica_modifiche(mods_amb, file_amb) == {}
    assert "ambiguo" in mods_amb[0].esito and "2 volte" in mods_amb[0].esito

    # Conflitto tab / spazi
    file_tab = {"t.py": "def f():\n\treturn 1\n"}
    mods_tab, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=t.py\n    return 1\n=======\n    return 2\n>>>>>>> SOSTITUISCI"
    )
    assert R.applica_modifiche(mods_tab, file_tab) == {}
    assert "non si trovano" in mods_tab[0].esito

    # SOSTITUISCI ha meno indentazione base di cerca_indent -> rifiutato
    file_sost = {"s.py": "def f():\n    x = 1\n    return x\n"}
    mods_sost, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=s.py\n        x = 1\n        return x\n=======\n  x = 2\n  return x\n>>>>>>> SOSTITUISCI"
    )
    assert R.applica_modifiche(mods_sost, file_sost) == {}
    assert "indentazione" in mods_sost[0].esito.lower()


# ── 2. Multi-file src/-layout e package-aware TTCV ───────────────────────────

SRC_REPO = {
    "src/mypkg/__init__.py": "",
    "src/mypkg/math_ops.py": "def add(a, b):\n    return a - b\n",
    "src/mypkg/core.py": "from .math_ops import add\n\ndef compute(x):\n    return add(x, 10)\n",
    "tests/test_core.py": (
        "import unittest\n"
        "from mypkg.core import compute\n\n"
        "class CoreTests(unittest.TestCase):\n"
        "    def test_compute(self):\n"
        "        self.assertEqual(compute(5), 15)\n"
    ),
    "tests/test_pytest_style.py": "def test_plain():\n    assert True\n",
}


def test_radici_import_e_test_progetto_adatti_src_layout():
    assert R.radici_import(SRC_REPO) == ["src", ""]
    g = G.costruisci(SRC_REPO, set(SRC_REPO))
    nuovi = {"src/mypkg/math_ops.py": "def add(a, b):\n    return a + b\n"}

    # Legacy test_adatto continua a restituire None su multi-file/import locali
    assert R.test_adatto(g, nuovi) is None

    # R2 trova i test dei chiamanti a 1 hop ed esclude file non-unittest
    adatti = R.test_progetto_adatti(g, nuovi)
    assert adatti == [("tests/test_core.py", ["tests.test_core"])]

    # Supporta anche len(nuovi) >= 2
    nuovi2 = {
        "src/mypkg/math_ops.py": "def add(a, b):\n    return a + b\n",
        "src/mypkg/core.py": "from .math_ops import add\n\ndef compute(x):\n    return add(x, 10)\n",
    }
    adatti2 = R.test_progetto_adatti(g, nuovi2)
    assert adatti2 == [("tests/test_core.py", ["tests.test_core"])]


def test_file_per_prova_progetto_ed_esecuzione_reale_src_layout():
    g = G.costruisci(SRC_REPO, set(SRC_REPO))
    nuovi_ok = {"src/mypkg/math_ops.py": "def add(a, b):\n    return a + b\n"}
    file_dict, moduli = R.file_per_prova_progetto(g, nuovi_ok, "tests/test_core.py")

    assert "src/mypkg/__init__.py" in file_dict
    assert "src/mypkg/math_ops.py" in file_dict
    assert "src/mypkg/core.py" in file_dict
    assert "tests/test_core.py" in file_dict
    assert "_verice_run_test.py" in file_dict
    assert moduli == ["_verice_run_test"]

    # Verifica esecuzione reale con python -I -B su gate_dinamico
    gate = ttcv.gate_dinamico(g, nuovi_ok, _esegui_in_sottoprocesso_isolato)
    assert gate is not None
    assert gate["ok"] is True
    assert gate["prima"] == [0, 1]
    assert gate["dopo"] == [1, 1]
    assert gate["regressioni"] == []

    # Caso fallito: produce traccia_errore dettagliata con AssertionError
    nuovi_ko = {"src/mypkg/math_ops.py": "def add(a, b):\n    return a * b\n"}
    gate_ko = ttcv.gate_dinamico(g, nuovi_ko, _esegui_in_sottoprocesso_isolato)
    assert gate_ko is not None
    assert gate_ko["ok"] is False
    assert "AssertionError" in gate_ko["traccia_errore"]
    assert gate_ko["dettagli_fallimenti"]


# ── 3. budget_ttcv R2 opt-in vs legacy T1/T3 ────────────────────────────────

def test_budget_ttcv_r2_opt_in_vs_legacy():
    hw_t1 = {"ram_gib": 16.0, "gpu": [], "memoria_unificata": False}
    hw_t3 = {"ram_gib": 24.0, "gpu": [{"nome": "Metal", "vram_gib": 16.0}], "memoria_unificata": True}

    # Legacy invariato
    b_t1_leg = ttcv.budget_ttcv(hw_t1, docker_attivo=True)
    assert b_t1_leg["max_tentativi"] == 2
    assert b_t1_leg["usa_docker"] is False
    assert b_t1_leg["usa_esecuzione_locale"] is False
    assert b_t1_leg["limitato"] is True

    b_t3_nodock = ttcv.budget_ttcv(hw_t3, docker_attivo=False, max_tentativi=99)
    assert b_t3_nodock["max_tentativi"] == 2
    assert b_t3_nodock["limitato"] is True
    assert b_t3_nodock["usa_esecuzione_locale"] is False

    # R2 opt-in abilita esecuzione locale anche su T1 e senza Docker, e sblocca cap R2 = 4
    b_t1_r2 = ttcv.budget_ttcv(hw_t1, docker_attivo=False, max_tentativi=4, usa_esecuzione_locale=True)
    assert b_t1_r2["max_tentativi"] == 4
    assert b_t1_r2["usa_docker"] is False
    assert b_t1_r2["usa_esecuzione_locale"] is True
    assert b_t1_r2["limitato"] is False

    b_r2_cap = ttcv.budget_ttcv(hw_t3, docker_attivo=False, max_tentativi=99, usa_esecuzione_locale=True)
    assert b_r2_cap["max_tentativi"] == ttcv.MAX_TENTATIVI_R2 == 4
    assert b_r2_cap["usa_esecuzione_locale"] is True


# ── 4. Prompt riparazione arricchito con traceback e righe numerate ──────────

def test_prompt_riparazione_ttcv_arricchito_con_traceback_e_righe():
    sorg = {"src/mypkg/math_ops.py": "def add(a, b):\n    # bug qui\n    return a - b\n"}
    traccia = (
        'Traceback (most recent call last):\n'
        '  File "src/mypkg/math_ops.py", line 3, in add\n'
        '    return a - b\n'
        'AssertionError: -3 != 7'
    )
    prompt = ttcv.prompt_riparazione_ttcv(
        "Correggi add",
        "gate dinamico: test post-patch non superati (0/1)",
        ["src/mypkg/math_ops.py"],
        sorg,
        traccia_test=traccia,
    )
    assert "AssertionError: -3 != 7" in prompt
    assert "<<<CONTESTO src/mypkg/math_ops.py" in prompt
    assert "   3:     return a - b" in prompt
    assert "<<<FILE src/mypkg/math_ops.py>>>" in prompt
    assert "percorso/esatto.py" not in ttcv.PROMPT_RIPARAZIONE_TTCV
    assert "percorso/esatto.py" not in prompt
    assert "File modificabili ammessi: src/mypkg/math_ops.py" in prompt
    assert "<<<<<<< CERCA file=src/mypkg/math_ops.py" in prompt


# ── 5. analizza R2: esecuzione_locale, fallback lazy e adatta_ragionamento ──

def test_analizza_r2_esecuzione_locale_e_adatta_ragionamento(monkeypatch):
    monkeypatch.setattr(S, "esegui_test_locale", _esegui_in_sottoprocesso_isolato, raising=False)
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)

    patch_t1 = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a * b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    patch_t2 = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a - b - 1\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    patch_t4_ok = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a + b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    verdetto = json.dumps({"approvata": True, "motivo": "Coerente", "problemi": []})

    # Tentativo 1: fallisce test (a * b)
    # Tentativo 2 (rapido): fallisce test (a - b - 1)
    # Tentativo 3 (ragionamento=True): emette solo ragionamento -> auto-fallback ragionamento=False -> patch_t4_ok
    seq = _SequenzaModello([
        patch_t1,
        patch_t2,
        ("<think>sto pensando troppo</think>", {"motivo": "length", "avvisi": [motori.AVVISO_SOLO_RAGIONAMENTO]}),
        patch_t4_ok,
        verdetto,
    ])
    monkeypatch.setattr(R, "chat_completa", seq)
    hw_t1 = {"ram_gib": 16.0, "gpu": [], "memoria_unificata": False}
    instr = R.Instradamento("allegati", "Correggi add in math_ops.py", sorgenti=SRC_REPO)

    fine = list(R.analizza(
        E4B, "gemma4:e4b", instr, docker=lambda: False, hw=hw_t1,
        ttcv=True, max_tentativi=4, esecuzione_locale=True, adatta_ragionamento=True,
    ))[-1]

    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["isolamento"] == "processo_locale"
    assert fine["dettagli"]["ttcv"]["isolamento"] == "processo_locale"
    assert fine["dettagli"]["ttcv"]["tentativi_usati"] == 3
    assert fine["dettagli"]["test"]["dopo"] == [1, 1]
    assert any("processo Python locale isolato" in a for a in fine["avvisi"])

    # Verifica escalation al tentativo 3 con ragionamento=True e max_token >= 4096, poi fallback ragionamento=False
    # Con gate_dinamico superato in R2, revisiona_patch() non viene invocato
    assert len(seq.chiamate) == 4
    chiamate_rip = seq.chiamate[1:]
    assert len(chiamate_rip) == 3  # tentativo 2 + tentativo 3 (ragionamento=True) + fallback (ragionamento=False)
    assert "ragionamento" not in chiamate_rip[0]
    assert chiamate_rip[1]["ragionamento"] is True and chiamate_rip[1]["max_token"] >= 4096
    assert chiamate_rip[2]["ragionamento"] is False
    # Verifica che il prompt del tentativo 2 abbia ricevuto il traceback del fallimento precedente
    prompt_t2 = "\n".join(m["content"] for m in chiamate_rip[0]["messaggi"])
    assert "AssertionError" in prompt_t2


def test_analizza_legacy_ignora_multifile_senza_docker_e_rispetta_env_opt_in(monkeypatch):
    monkeypatch.setattr(S, "esegui_test_locale", _esegui_in_sottoprocesso_isolato, raising=False)
    patch_ok = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a + b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    verdetto = json.dumps({"approvata": True, "motivo": "Coerente", "problemi": []})

    # Senza opt-in: niente esecuzione locale su multi-file / Docker assente
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    monkeypatch.setattr(R, "chat_completa", _SequenzaModello([patch_ok, verdetto]))
    instr = R.Instradamento("allegati", "Correggi add in math_ops.py", sorgenti=SRC_REPO)
    fine_leg = list(R.analizza(E4B, "gemma4:e4b", instr, docker=lambda: False, ttcv=True))[-1]
    assert fine_leg["dettagli"]["verificato"] is False
    assert "test" not in fine_leg["dettagli"]

    # Con env VERICE_ESECUZIONE_LOCALE=1: attiva esecuzione locale automaticamente
    monkeypatch.setenv("VERICE_ESECUZIONE_LOCALE", "1")
    monkeypatch.setattr(R, "chat_completa", _SequenzaModello([patch_ok, verdetto]))
    fine_env = list(R.analizza(E4B, "gemma4:e4b", instr, docker=lambda: False, ttcv=True))[-1]
    assert fine_env["dettagli"]["verificato"] is True
    assert fine_env["dettagli"]["isolamento"] == "processo_locale"


def test_analizza_r2_integrazione_reale_con_sandbox_esegui_test_locale(monkeypatch):
    """Integrazione reale con sandbox.esegui_test_locale su repo multi-file layout src/."""
    assert hasattr(S, "esegui_test_locale")
    patch_rotta = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a * b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    patch_ok = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a + b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    verdetto = json.dumps({"approvata": True, "motivo": "Coerente", "problemi": []})
    seq = _SequenzaModello([patch_rotta, patch_ok, verdetto])
    monkeypatch.setattr(R, "chat_completa", seq)
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)

    instr = R.Instradamento("allegati", "Correggi add in math_ops.py", sorgenti=SRC_REPO)
    fine = list(R.analizza(
        E4B, "gemma4:e4b", instr, docker=lambda: False,
        ttcv=True, esecuzione_locale=True,
    ))[-1]

    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["isolamento"] == "processo_locale"
    assert fine["dettagli"]["test"]["prima"] == [0, 1]
    assert fine["dettagli"]["test"]["dopo"] == [1, 1]
    assert fine["dettagli"]["ttcv"]["tentativi_usati"] == 2
    assert len(seq.chiamate) == 2
    prompt_rip = "\n".join(m["content"] for m in seq.chiamate[1]["messaggi"])
    assert "AssertionError" in prompt_rip


def test_analizza_r2_recupera_tentativo1_senza_cerca_e_blocca_veto_revisore_su_test_verdi(monkeypatch):
    monkeypatch.setattr(S, "esegui_test_locale", _esegui_in_sottoprocesso_isolato, raising=False)
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)

    risposta_senza_blocchi = "Suggerisco di cambiare `a - b` in `a + b` nella funzione add."
    patch_ok = (
        "<<<<<<< CERCA file=src/mypkg/math_ops.py\n"
        "    return a - b\n"
        "=======\n"
        "    return a + b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    veto_revisore = json.dumps({"approvata": False, "motivo": "falso veto 4B", "problemi": ["inesistente"]})
    seq = _SequenzaModello([risposta_senza_blocchi, patch_ok, veto_revisore])
    monkeypatch.setattr(R, "chat_completa", seq)

    def vietato_revisiona(*a, **k):
        raise AssertionError("revisiona_patch non deve essere chiamato quando gate_dinamico passa in R2")

    monkeypatch.setattr(R, "revisiona_patch", vietato_revisiona)

    instr = R.Instradamento("allegati", "Correggi add in math_ops.py", sorgenti=SRC_REPO)
    fine = list(R.analizza(
        E4B, "gemma4:e4b", instr, docker=lambda: False,
        ttcv=True, esecuzione_locale=True,
    ))[-1]

    # Attempt 1 senza CERCA non si ferma piu': attempt 2 recupera la patch e i test passano
    assert len(seq.chiamate) == 2
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["ttcv"]["tentativi_usati"] == 2
    assert "la risposta iniziale non conteneva blocchi CERCA/SOSTITUISCI validi" in fine["dettagli"]["ttcv"]["storico"][0]["dettaglio"]
    assert fine["dettagli"]["revisione_patch"]["approvata"] is True
    assert fine["dettagli"]["revisione_patch"]["stato"] == "approvata"
    assert fine["dettagli"]["file_modificati"] == ["src/mypkg/math_ops.py"]
    # Finestra bloccata >= 8192 anche con num_ctx=None e identica fra tentativo 1 e riparazione
    fin0 = seq.chiamate[0]["finestra"]
    fin1 = seq.chiamate[1]["finestra"]
    assert fin0 is not None and fin0 >= motori.GRADINI_FINESTRA[0]
    assert fin1 == fin0


# ── 6. Fallback CERCA (numeri riga / trimmed) e FILE_COMPLETO ────────────────

def test_applica_modifiche_fallback_numeri_riga_e_trimmed_univoco():
    # Fallback 3: prefissi "12 | " e "12: " parziali su CERCA e consistenti su SOSTITUISCI
    sorg_num = {
        "mod.py": (
            "def calcola(x):\n"
            "    if x < 0:\n"
            "        return 0\n"
            "    return x * 2\n"
        )
    }
    mods_pipe, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=mod.py\n"
        "  2 |     if x < 0:\n"
        "        return 0\n"
        "  4 |     return x * 2\n"
        "=======\n"
        "  2 |     if x <= 0:\n"
        "  3 |         return 0\n"
        "  4 |     return x * 3\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    nuovi_pipe = R.applica_modifiche(mods_pipe, sorg_num)
    assert "mod.py" in nuovi_pipe
    assert "if x <= 0:\n        return 0\n    return x * 3\n" in nuovi_pipe["mod.py"]

    # Fallback 4: righe non vuote ordinate (righe vuote extra/mancanti e indent sballato su riga interna)
    sorg_trim = {
        "svc.py": (
            "class Svc:\n"
            "    def esegui(self, val):\n"
            "        if val is None:\n\n"
            "            return 0\n"
            "        return val + 1\n"
        )
    }
    mods_trim, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=svc.py\n"
        "def esegui(self, val):\n"
        "  if val is None:\n"
        "      return 0\n"
        "  return val + 1\n"
        "=======\n"
        "def esegui(self, val):\n"
        "    if val is None:\n"
        "        return -1\n"
        "    return val + 1\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    nuovi_trim = R.applica_modifiche(mods_trim, sorg_trim)
    assert "svc.py" in nuovi_trim
    assert "    def esegui(self, val):\n        if val is None:\n            return -1\n" in nuovi_trim["svc.py"]

    # Ambiguo su Fallback 4 -> rifiutato
    sorg_amb = {"dup.py": "def a():\n    x = 1\n\ndef b():\n    x = 1\n"}
    mods_amb, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=dup.py\n  x = 1\n=======\n  x = 2\n>>>>>>> SOSTITUISCI\n"
    )
    assert R.applica_modifiche(mods_amb, sorg_amb) == {}
    assert "ambiguo" in mods_amb[0].esito


def test_file_completo_estrai_applica_proposta_patch_e_suggerimento_ttcv():
    sorg = {"src/mypkg/math_ops.py": "def add(a, b):\n    return a - b\n"}
    risposta = (
        "Ecco il file completo corretto:\n\n"
        "<<<<<<< FILE_COMPLETO file=src/mypkg/math_ops.py\n"
        "def add(a, b):\n"
        "    return a + b\n"
        ">>>>>>> FINE_FILE\n"
    )
    mods, testo_senza = R.estrai_modifiche(risposta)
    assert len(mods) == 1 and mods[0].completa is True
    assert "[[MODIFICA 1]]" in testo_senza

    nuovi = R.applica_modifiche(mods, sorg)
    assert nuovi == {"src/mypkg/math_ops.py": "def add(a, b):\n    return a + b\n"}
    assert mods[0].esito == "applicata"

    patch, ok, avvisi = R.proposta_patch(nuovi, sorg)
    assert ok == ["src/mypkg/math_ops.py"] and avvisi == []
    assert R.applica_diff(sorg["src/mypkg/math_ops.py"], patch) == nuovi["src/mypkg/math_ops.py"]

    # Rifiuta FILE_COMPLETO su file > 300 righe
    lungo = {"big.py": "".join(f"x{i} = {i}\n" for i in range(305))}
    mods_big, _ = R.estrai_modifiche(
        "<<<<<<< FILE_COMPLETO file=big.py\nx0 = 1\n>>>>>>> FINE_FILE\n"
    )
    assert R.applica_modifiche(mods_big, lungo) == {}
    assert "300 righe" in mods_big[0].esito

    # Prompt TTCV include suggerimento FILE_COMPLETO concreto quando CERCA non combacia
    prompt = ttcv.prompt_riparazione_ttcv(
        "Correggi add",
        "src/mypkg/math_ops.py: le righe da sostituire non si trovano nel file",
        ["src/mypkg/math_ops.py"],
        sorg,
    )
    assert "FILE_COMPLETO" in ttcv.PROMPT_RIPARAZIONE_TTCV and "FINE_FILE" in ttcv.PROMPT_RIPARAZIONE_TTCV
    assert "<<<<<<< FILE_COMPLETO file=src/mypkg/math_ops.py" in prompt and ">>>>>>> FINE_FILE" in prompt



