"""Test unitari 100% offline per `scripts/benchmark_codice_r2.py` e `docs/misure/codice_r2/casi_codice_r2.json`."""
from __future__ import annotations

import ast
import difflib
import json
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
SCRIPT = RADICE / "scripts" / "benchmark_codice_r2.py"
CASI_JSON = RADICE / "docs" / "misure" / "codice_r2" / "casi_codice_r2.json"

if str(RADICE / "scripts") not in sys.path:
    sys.path.insert(0, str(RADICE / "scripts"))

import benchmark_codice_r2 as B  # noqa: E402
from verice.vestiti.codice import repo as REPO  # noqa: E402


def test_sintassi_python_311():
    codice = SCRIPT.read_text(encoding="utf-8")
    ast.parse(codice, filename=str(SCRIPT), feature_version=(3, 11))


def test_casi_codice_r2_schema_e_completezza():
    dati = B.carica_casi_codice_r2(CASI_JSON)
    suite_a = dati["suite_a"]
    suite_b = dati["suite_b"]

    assert len(suite_a) == 24
    assert len({c["id"] for c in suite_a}) == 24
    for c in suite_a:
        assert c["titolo"] and c["richiesta"] and c["entry_point"]
        tree = ast.parse(c["test_nascosti"], filename=f"{c['id']}_test.py")
        assert f"from soluzione import" in c["test_nascosti"]
        assert c["entry_point"] in c["test_nascosti"]
        asserts = sum(
            1 for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("assert")
        )
        assert asserts >= 8, f"{c['id']} ha solo {asserts} assert"

    assert len(suite_b) == 10
    assert len({c["id"] for c in suite_b}) == 10
    src_layout_cnt = 0
    for c in suite_b:
        assert c["titolo"] and c["richiesta"]
        files = c["file"]
        hidden = c["test_nascosti"]
        assert 2 <= len(files) <= 5
        assert len(hidden) >= 1
        assert not (set(files) & set(hidden))
        if any(p.startswith("src/") for p in files):
            src_layout_cnt += 1
        assert any(Path(p).name.startswith("test_") for p in files)
        for rel, txt in {**files, **hidden}.items():
            if rel.endswith(".py"):
                ast.parse(txt, filename=f"{c['id']}/{rel}")
    assert src_layout_cnt >= 4


def test_suite_b_buggy_falliscono_test_nascosti_pre_patch(tmp_path):
    dati = B.carica_casi_codice_r2(CASI_JSON)
    for c in dati["suite_b"]:
        ws = tmp_path / c["id"]
        for rel, txt in {**c["file"], **c["test_nascosti"]}.items():
            p = ws / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt, encoding="utf-8", newline="\n")
        existing = [rel for rel in c["file"] if Path(rel).name.startswith("test_") and rel.endswith(".py")]
        hidden = list(c["test_nascosti"].keys())
        res_ex = B._esegui_unittest_su_dir(ws, existing)
        assert res_ex["ok"], f"{c['id']} existing_tests fallito pre-patch: {res_ex}"
        res_hid = B._esegui_unittest_su_dir(ws, hidden)
        assert not res_hid["ok"], f"{c['id']} test_nascosti passato sorprendentemente pre-patch!"


def test_isolamento_test_nascosti_workspace_suite_b(tmp_path):
    dati = B.carica_casi_codice_r2(CASI_JSON)
    for c in dati["suite_b"]:
        ws = tmp_path / "ws" / c["id"]
        B.materializza_workspace_suite_b(c, ws)
        presenti = {p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()}
        assert presenti == set(c["file"].keys())
        assert not (presenti & set(c["test_nascosti"].keys()))
        lettura = REPO.leggi_percorso(str(ws))
        assert not (set(lettura.tutti) & set(c["test_nascosti"].keys()))

    collidente = {
        "id": "bad",
        "file": {"test_nascosto.py": "x=1"},
        "test_nascosti": {"test_nascosto.py": "x=2"},
    }
    with pytest.raises(ValueError):
        B.materializza_workspace_suite_b(collidente, tmp_path / "coll")


def test_estrai_codice_python_e_valuta_humanevalplus():
    prompt = "from typing import List\n\n\ndef somma(xs: List[int]) -> int:\n    \"\"\"Somma.\"\"\"\n"
    # 1. Solo corpo indentato + blocco <think>
    risp_corpo = "<think>ragionamento</think>\n```python\n    return sum(xs)\n```"
    cod1 = B.estrai_codice_python(risp_corpo, "somma", prompt)
    assert "def somma" in cod1 and "return sum(xs)" in cod1

    # 2. Funzione completa ma senza import List
    risp_no_imp = "```python\ndef somma(xs: List[int]) -> int:\n    return sum(xs)\n```"
    cod2 = B.estrai_codice_python(risp_no_imp, "somma", prompt)
    assert "from typing import List" in cod2

    # Valutazione HumanEval+ con shim numpy (np.allclose, np.ndarray, np.float64)
    row = {
        "task_id": "HumanEval/0",
        "entry_point": "has_close",
        "prompt": "from typing import List\n\ndef has_close(nums: List[float], thr: float) -> bool:\n",
        "test": (
            "import numpy as np\n"
            "def check(candidate):\n"
            "    assert isinstance(np.float64(1.0), float)\n"
            "    assert np.allclose([1.0, 2.0], [1.0, 2.0000001], rtol=1e-6, atol=1e-6)\n"
            "    assert candidate([1.0, 2.0, 1.1], 0.2) is True\n"
            "    assert candidate([1.0, 2.0, 3.0], 0.5) is False\n"
        ),
    }
    ok_code = (
        "from typing import List\n"
        "def has_close(nums: List[float], thr: float) -> bool:\n"
        "    s = sorted(nums)\n"
        "    return any(s[i+1] - s[i] < thr for i in range(len(s)-1))\n"
    )
    assert B.valuta_humanevalplus(ok_code, row)["passato"] is True
    bad_code = "def has_close(nums, thr):\n    return False\n"
    assert B.valuta_humanevalplus(bad_code, row)["passato"] is False
    assert B.valuta_humanevalplus("def has_close(:", row)["stato"] == "errore_sintassi"


def test_valuta_suite_a_determinismo_e_anti_stub():
    caso = {
        "id": "sa_demo",
        "entry_point": "raddoppia",
        "test_nascosti": (
            "import unittest\n"
            "from soluzione import raddoppia\n"
            "class T(unittest.TestCase):\n"
            "    def test_1(self): self.assertEqual(raddoppia(3), 6)\n"
            "    def test_2(self): self.assertEqual(raddoppia(0), 0)\n"
        ),
    }
    ok = B.valuta_suite_a("def raddoppia(x: int) -> int:\n    return x * 2\n", caso)
    assert ok["passato"] is True and ok["test_passati"] == 2 and ok["test_totali"] == 2

    fail = B.valuta_suite_a("def raddoppia(x: int) -> int:\n    return x + 1\n", caso)
    assert fail["passato"] is False and fail["test_passati"] == 0 and fail["test_totali"] == 2

    stub = B.valuta_suite_a("def raddoppia(x: int) -> int:\n    pass\n", caso)
    assert stub["passato"] is False and stub["e_stub"] is True


def _diff_unificato(rel: str, prima: str, dopo: str) -> str:
    return "".join(
        difflib.unified_diff(
            prima.splitlines(keepends=True),
            dopo.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
    )


def test_valuta_suite_b_post_hoc_sicurezza_e_regressione():
    caso = {
        "id": "sb_demo",
        "file": {
            "src/pkg/__init__.py": "from .calc import somma_pos\n",
            "src/pkg/calc.py": "def somma_pos(xs: list[int]) -> int:\n    return sum(xs)\n",
            "tests/test_calc.py": (
                "import unittest\nfrom pkg import somma_pos\n"
                "class T(unittest.TestCase):\n"
                "    def test_pos(self): self.assertEqual(somma_pos([1, 2]), 3)\n"
            ),
        },
        "test_nascosti": {
            "tests/test_hidden.py": (
                "import unittest\nfrom pkg import somma_pos\n"
                "class TH(unittest.TestCase):\n"
                "    def test_filtra_neg(self): self.assertEqual(somma_pos([1, -5, 2]), 3)\n"
            ),
        },
    }
    orig = caso["file"]["src/pkg/calc.py"]

    # 1. Patch vuota -> fail
    assert B.valuta_suite_b("", caso)["patch_presente"] is False

    # 2. Patch che introduce shell=True -> bloccata da delta_sicurezza
    p_sec = _diff_unificato(
        "src/pkg/calc.py",
        orig,
        "import subprocess\ndef somma_pos(xs: list[int]) -> int:\n"
        "    subprocess.run(f'echo {len(xs)}', shell=True)\n    return sum(xs)\n",
    )
    r_sec = B.valuta_suite_b(p_sec, caso)
    assert r_sec["sicurezza_ok"] is False and r_sec["nuovi_finding"] >= 1 and r_sec["passato"] is False

    # 3. Patch che rompe existing_tests -> regressione
    p_reg = _diff_unificato("src/pkg/calc.py", orig, "def somma_pos(xs: list[int]) -> int:\n    return 0\n")
    r_reg = B.valuta_suite_b(p_reg, caso)
    assert r_reg["existing_ok"] is False and r_reg["passato"] is False

    # 4. Patch corretta -> PASS su existing_tests e test_nascosti post-hoc
    p_ok = _diff_unificato(
        "src/pkg/calc.py", orig, "def somma_pos(xs: list[int]) -> int:\n    return sum(x for x in xs if x > 0)\n"
    )
    r_ok = B.valuta_suite_b(p_ok, caso)
    assert r_ok["passato"] is True and r_ok["sicurezza_ok"] is True
    assert r_ok["existing_ok"] is True and r_ok["nascosti_ok"] is True


def test_parse_evalplus_results_e_selezione_humanevalplus():
    fixture = {
        "GPT 4o (Aug 2024)": {"pass@1": {"humaneval": 92.7, "humaneval+": 87.2}, "size": None, "link": "https://example.com"},
        "Claude Sonnet 3.5 (June 2024)": {"pass@1": {"humaneval": 87.2, "humaneval+": 81.7}, "size": None},
        "Model-No-Scores": {"pass@1": {"humaneval": None, "humaneval+": None}},
    }
    parsed = B.parse_evalplus_results(fixture, data_utc="2026-12-20T00:00:00+00:00")
    assert parsed["totale_modelli_pubblicati"] == 2
    assert parsed["modelli"][0]["modello"] == "GPT 4o (Aug 2024)"
    assert parsed["modelli"][0]["humaneval_plus_pass1"] == 87.2

    rows = [
        {"task_id": f"HumanEval/{i}", "prompt": "def f():\n", "entry_point": "f", "test": "def check(c): pass"}
        for i in range(164)
    ]
    sel1, meta1 = B.seleziona_humanevalplus(rows, 50, seed=42)
    sel2, _ = B.seleziona_humanevalplus(rows, 50, seed=42)
    assert len(sel1) == 50
    assert [r["task_id"] for r in sel1] == [r["task_id"] for r in sel2]
    assert all(r["task_id"] != "HumanEval/32" for r in sel1)
    assert meta1["strategia"] == "stratificata_deterministica"

    tutti, meta_full = B.seleziona_humanevalplus(rows, 0)
    assert len(tutti) == 164 and meta_full["strategia"] == "completo"


def test_esegui_benchmark_offline_con_mock(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    he_rows = [
        {
            "task_id": "HumanEval/0",
            "prompt": "def doppia(n: int) -> int:\n",
            "entry_point": "doppia",
            "test": "def check(candidate):\n    assert candidate(3) == 6\n",
        },
        {
            "task_id": "HumanEval/1",
            "prompt": "def tripla(n: int) -> int:\n",
            "entry_point": "tripla",
            "test": "def check(candidate):\n    assert candidate(3) == 9\n",
        },
    ]
    (cache_dir / "humanevalplus_rows.json").write_text(json.dumps(he_rows), encoding="utf-8")
    (cache_dir / "evalplus_results.json").write_text(
        json.dumps({
            "data_utc": "2026-12-20T00:00:00+00:00",
            "risultati": {"GPT 4o (Aug 2024)": {"pass@1": {"humaneval": 92.7, "humaneval+": 87.2}}},
        }),
        encoding="utf-8",
    )

    casi_min = {
        "versione": 1,
        "suite_a": [{
            "id": "sa_mock",
            "titolo": "Mock A",
            "richiesta": "Implementa incr(x) in soluzione.py.",
            "entry_point": "incr",
            "test_nascosti": (
                "import unittest\nfrom soluzione import incr\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self): self.assertEqual(incr(1), 2)\n"
            ),
        }],
        "suite_b": [{
            "id": "sb_mock",
            "titolo": "Mock B",
            "richiesta": "Correggi off-by-one in src/m/op.py.",
            "file": {
                "src/m/__init__.py": "from .op import dec\n",
                "src/m/op.py": "def dec(x: int) -> int:\n    return x\n",
                "tests/test_op.py": "import unittest\nfrom m import dec\nclass T(unittest.TestCase):\n    def test_0(self): self.assertIsNotNone(dec(1))\n",
            },
            "test_nascosti": {
                "tests/test_hidden_op.py": "import unittest\nfrom m import dec\nclass TH(unittest.TestCase):\n    def test_dec(self): self.assertEqual(dec(5), 4)\n",
            },
        }],
    }
    casi_path = tmp_path / "casi_min.json"
    casi_path.write_text(json.dumps(casi_min), encoding="utf-8")

    chiamate_codice = []
    chiamate_repo = []

    def fake_chat_completa(motore, modello, msgs, **kwargs):
        txt = msgs[-1]["content"]
        if "doppia" in txt:
            return "```python\ndef doppia(n: int) -> int:\n    return n * 2\n```", {"eval_tokens": 10}
        if "tripla" in txt:
            return "```python\ndef tripla(n: int) -> int:\n    return n + 1\n```", {"eval_tokens": 10}
        if "incr" in txt:
            return "```python\ndef incr(x: int) -> int:\n    return x + 1\n```", {"eval_tokens": 10}
        return (
            "<<<<<<< CERCA file=src/m/op.py\ndef dec(x: int) -> int:\n    return x\n"
            "=======\ndef dec(x: int) -> int:\n    return x - 1\n>>>>>>> SOSTITUISCI",
            {"eval_tokens": 15},
        )

    def fake_cod_risolvi(motore, modello, richiesta, **kwargs):
        chiamate_codice.append((richiesta, kwargs))
        if "doppia" in richiesta:
            sol = "def doppia(n: int) -> int:\n    return n * 2\n"
        elif "tripla" in richiesta:
            sol = "def tripla(n: int) -> int:\n    return n * 3\n" if kwargs.get("esecuzione_locale") else "def tripla(n: int) -> int:\n    return 0\n"
        else:
            sol = "def incr(x: int) -> int:\n    return x + 1\n"
        yield {"tipo": "risultato", "testo": "", "dettagli": {"verificato": bool(kwargs.get("esecuzione_locale"))}, "artefatti": [{"nome": "soluzione.py", "contenuto": sol}]}

    def fake_repo_analizza(motore, modello, instr, **kwargs):
        chiamate_repo.append((instr.percorso, kwargs))
        # Verifica isolamento: test_nascosti non deve esistere nel workspace letto da repo.analizza!
        assert not (Path(instr.percorso) / "tests" / "test_hidden_op.py").exists()
        patch = _diff_unificato("src/m/op.py", "def dec(x: int) -> int:\n    return x\n", "def dec(x: int) -> int:\n    return x - 1\n")
        yield {"tipo": "risultato", "testo": "", "dettagli": {"verificato": bool(kwargs.get("esecuzione_locale"))}, "artefatti": [{"nome": "proposta.patch", "contenuto": patch}]}

    monkeypatch.setattr(B, "chat_completa", fake_chat_completa)
    monkeypatch.setattr(B.COD, "risolvi", fake_cod_risolvi)
    monkeypatch.setattr(B.REPO, "analizza", fake_repo_analizza)
    monkeypatch.setattr(B, "scarica_modello", lambda *a, **kw: None)

    out_dir = tmp_path / "uscita"
    dati = B.esegui_benchmark(
        ["mock-4b"],
        track="tutti",
        limite=2,
        cache_dir=cache_dir,
        work_dir=tmp_path / "work",
        uscita=out_dir,
        casi_json=casi_path,
    )

    assert (out_dir / "risultati_codice_r2.json").is_file()
    assert (out_dir / "report_codice_r2.md").is_file()
    assert dati["aggregato"]["humanevalplus"]["mock-4b"]["bare_nudo"]["pass1_pct"] == 50.0
    assert dati["aggregato"]["humanevalplus"]["mock-4b"]["verice_r2"]["pass1_pct"] == 100.0
    assert dati["aggregato"]["suite_a"]["mock-4b"]["verice_r2"]["pass1_pct"] == 100.0
    assert dati["aggregato"]["suite_b"]["mock-4b"]["verice_r2"]["pass1_pct"] == 100.0
    assert any(
        "doppia" in req and kw.get("esecuzione_locale") is True and kw.get("modalita") == "rapida"
        for req, kw in chiamate_codice
    )
    assert any(
        "incr" in req and kw.get("esecuzione_locale") is True and kw.get("modalita") == "rapida"
        for req, kw in chiamate_codice
    )
    assert any(
        kw.get("esecuzione_locale") is True and kw.get("max_tentativi") == 4 and isinstance(kw.get("hw"), dict)
        for _, kw in chiamate_repo
    )


def test_riprendi_salta_esecuzioni_gia_presenti_e_salva_checkpoint(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    he_rows = [{
        "task_id": "HumanEval/0",
        "prompt": "def doppia(n: int) -> int:\n",
        "entry_point": "doppia",
        "test": "def check(candidate):\n    assert candidate(3) == 6\n",
    }]
    (cache_dir / "humanevalplus_rows.json").write_text(json.dumps(he_rows), encoding="utf-8")
    (cache_dir / "evalplus_results.json").write_text(
        json.dumps({"data_utc": "2026-12-20T00:00:00+00:00", "risultati": {}}), encoding="utf-8",
    )

    chiamate = []

    def fake_chat(motore, modello, msgs, **kwargs):
        chiamate.append((modello, "bare"))
        return "```python\ndef doppia(n: int) -> int:\n    return n * 2\n```", {"eval_tokens": 5}

    def fake_risolvi(motore, modello, richiesta, **kwargs):
        chiamate.append((modello, "r2" if kwargs.get("esecuzione_locale") else "pre"))
        yield {
            "tipo": "risultato", "testo": "", "dettagli": {"verificato": True},
            "artefatti": [{"nome": "soluzione.py", "contenuto": "def doppia(n: int) -> int:\n    return n * 2\n"}],
        }

    monkeypatch.setattr(B, "chat_completa", fake_chat)
    monkeypatch.setattr(B.COD, "risolvi", fake_risolvi)
    monkeypatch.setattr(B, "scarica_modello", lambda *a, **kw: None)

    out_dir = tmp_path / "uscita"
    d1 = B.esegui_benchmark(
        ["m1"], track="humanevalplus", bracci=["bare_nudo", "verice_r2"],
        limite=1, cache_dir=cache_dir, work_dir=tmp_path / "w1", uscita=out_dir,
    )
    assert len(d1["esecuzioni"]) == 2
    assert len(chiamate) == 2

    chiamate.clear()
    # Riprendi aggiungendo `verice_pre_r2` e `m2`: `m1` bare_nudo e verice_r2 NON vanno rieseguiti!
    d2 = B.esegui_benchmark(
        ["m1", "m2"], track="humanevalplus", bracci=["bare_nudo", "verice_pre_r2", "verice_r2"],
        limite=1, cache_dir=cache_dir, work_dir=tmp_path / "w2", uscita=out_dir, riprendi=True,
    )
    assert len(d2["esecuzioni"]) == 6
    assert ("m1", "bare") not in chiamate
    assert ("m1", "r2") not in chiamate
    assert ("m1", "pre") in chiamate
    assert {("m2", "bare"), ("m2", "pre"), ("m2", "r2")} <= set(chiamate)


def test_scrivi_output_sanifica_percorsi_utente(tmp_path):
    campione_win = "File \"C:\\" + "Users\\mario.rossi\\AppData\\Local\\Temp\\x.py\""
    campione_mac = "/Users/" + "mario.rossi/tmp/x.py"
    dati = B._scrivi_output(
        tmp_path,
        commit="abc1234",
        modelli=["m1"],
        riferimento=None,
        tracks_attivi=["suite_b"],
        hw_pub={"sistema": "Windows"},
        he_meta={},
        frontier_ref={},
        esecuzioni=[{
            "track": "suite_b",
            "caso": "sb01",
            "modello": "m1",
            "braccio": "verice_r2",
            "tempo_s": 1.0,
            "eval_tokens": 10,
            "chiamate_llm": 1,
            "metriche": {"passato": False, "errore": campione_win},
            "ttcv": {"dettaglio": campione_mac},
        }],
    )
    testo_json = (tmp_path / "risultati_codice_r2.json").read_text(encoding="utf-8")
    assert "mario.rossi" not in testo_json
    assert "<utente>" in dati["esecuzioni"][0]["metriche"]["errore"]
    assert "<utente>" in dati["esecuzioni"][0]["ttcv"]["dettaglio"]


def test_artefatto_soluzione_con_backticks_non_viene_troncato(monkeypatch):
    codice_con_backticks = (
        "def f():\n"
        "    '''Esempio:\n"
        "    ```text\n"
        "    valore\n"
        "    ```\n"
        "    '''\n"
        "    return '```ok```'\n"
    )

    def fake_risolvi(motore, modello, richiesta, **kwargs):
        yield {
            "tipo": "risultato",
            "testo": "",
            "dettagli": {"verificato": True, "isolamento": "processo_locale"},
            "artefatti": [{"nome": "soluzione.py", "contenuto": codice_con_backticks}],
        }

    monkeypatch.setattr(B.COD, "risolvi", fake_risolvi)
    codice_estr, tele = B._esegui_sintesi_braccio(
        None, "mock-4b", "verice_r2", "Scrivi f()", "f",
    )
    ast.parse(codice_estr)
    assert "return '```ok```'" in codice_estr
    assert tele["verificato_verice"] is True


def test_solo_report_cli_rigenera_markdown_con_suite_b_patch_sicurezza(tmp_path):
    B._scrivi_output(
        tmp_path,
        commit="deadbee",
        modelli=["m1"],
        riferimento=None,
        tracks_attivi=["suite_b"],
        hw_pub={"sistema": "Linux", "architettura": "x86_64", "cpu": "CPU", "thread": 4, "ram_gib": 16},
        he_meta={},
        frontier_ref={},
        esecuzioni=[{
            "track": "suite_b",
            "caso": "sb01",
            "modello": "m1",
            "braccio": "verice_r2",
            "tempo_s": 2.5,
            "eval_tokens": 42,
            "chiamate_llm": 2,
            "metriche": {
                "passato": True,
                "patch_applicata": True,
                "sicurezza_ok": True,
                "nascosti_passati": 2,
                "nascosti_totali": 2,
                "existing_passati": 1,
                "existing_totali": 1,
            },
        }],
    )
    out_md = tmp_path / "report_codice_r2.md"
    out_md.unlink()
    rc = B.main(["--solo-report", "--uscita", str(tmp_path)])
    assert rc == 0
    md = out_md.read_text(encoding="utf-8")
    assert "Patch applicate" in md
    assert "Sicurezza OK" in md
    assert "1/1 (100%)" in md
    assert "Suite B — Applicazione Patch e Gate Sicurezza" in md

