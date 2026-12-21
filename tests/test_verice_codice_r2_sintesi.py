"""Test R2 per sandbox locale indurita, contratto, riparazione guidata da tracce,
ragionamento adattivo e giuria di specifica non bloccante (M2).
Tutto offline e deterministico (nessun modello reale, nessuna rete, nessun Docker).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from verice import motori
from verice import vestiti as V
from verice.vestiti.codice import codice, plugin as plugin_codice, sandbox

PROCEDI = {
    "procedi": True,
    "premesse_errate": [],
    "dati_mancanti": [],
    "limiti_sandbox": [],
    "risposta_utente": "",
}
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"])


def _blocco_codice(soluzione: str, test: str, spiegazione: str = "Fatto.") -> str:
    return (
        f"{spiegazione}\n\n"
        f"```python file=soluzione.py\n{soluzione.rstrip()}\n```\n\n"
        f"```python file=test_soluzione.py\n{test.rstrip()}\n```\n"
    )


SOL_OK = """def somma(a, b):
    return a + b
"""
TEST_OK = """import unittest
from soluzione import somma

class T(unittest.TestCase):
    def test_somma(self):
        self.assertEqual(somma(2, 3), 5)
"""

SOL_BUG = """def somma(a, b):
    return a - b
"""
SOL_EVAL = """def somma(a, b):
    return eval(f"{a}+{b}")
"""
SOL_SYNTAX_ERR = """def somma(a, b)
    return a + b
"""


# ── 1. sandbox.esegui_test_locale: validazione percorsi, isolamento, timeout ──


@pytest.mark.parametrize("cattivo", [
    "",
    "   ",
    "soluzione.py\x00.txt",
    "/etc/passwd",
    "\\windows\\win.ini",
    "C:soluzione.py",
    "C:\\temp\\soluzione.py",
    "d:/temp/soluzione.py",
    "../fuori.py",
    "pkg/../../fuori.py",
    "pkg\\..\\..\\fuori.py",
    ".",
    "a/./b.py",
    "a//b.py",
    "a/",
    "_esegui.py",
])
def test_esegui_test_locale_rifiuta_percorsi_non_sicuri(cattivo):
    with pytest.raises(ValueError):
        sandbox.esegui_test_locale({cattivo: "x = 1\n"}, ["test_soluzione"])


def test_esegui_test_locale_rifiuta_symlink_che_esce(tmp_path):
    fuori = tmp_path / "fuori"
    fuori.mkdir()
    (fuori / "segreto.py").write_text("X = 1\n", encoding="utf-8")
    radice = tmp_path / "work"
    radice.mkdir()
    try:
        os.symlink(fuori, radice / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("collegamenti simbolici non permessi in questo ambiente")
    with pytest.raises(ValueError):
        sandbox._valida_percorso_relativo("link/segreto.py", radice)


def test_esegui_test_locale_esegue_test_e_ripulisce_ambiente(monkeypatch):
    monkeypatch.setenv("VERICE_SEGRETO_PROVA", "segreto-non-esporre")
    sol = (
        "import os\n"
        "def leggi_env():\n"
        "    return os.environ.get('VERICE_SEGRETO_PROVA')\n"
        "def somma(a, b):\n"
        "    return a + b\n"
    )
    tst = (
        "import unittest\n"
        "from soluzione import leggi_env, somma\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_env(self):\n"
        "        self.assertIsNone(leggi_env())\n"
        "    def test_somma(self):\n"
        "        self.assertEqual(somma(3, 4), 7)\n"
    )
    res = sandbox.esegui_test_locale({"soluzione.py": sol, "test_soluzione.py": tst}, ["test_soluzione"], timeout=15)
    assert set(res) >= {"stato", "secondi", "test", "passati", "totale", "dettaglio", "isolamento"}
    assert res["stato"] == "completato"
    assert res["passati"] == 2 and res["totale"] == 2
    assert res["isolamento"] == "processo_locale"


def test_esegui_test_locale_cattura_dettagli_fallimento():
    tst = (
        "import unittest\n"
        "from soluzione import somma\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_sbagliato(self):\n"
        "        self.assertEqual(somma(2, 3), 5)\n"
    )
    res = sandbox.esegui_test_locale({"soluzione.py": SOL_BUG, "test_soluzione.py": tst}, ["test_soluzione"], timeout=15)
    assert res["stato"] == "completato"
    assert res["passati"] == 0 and res["totale"] == 1
    det = res["test"]["test_soluzione.T.test_sbagliato"]["dettaglio"]
    assert "AssertionError" in det and "-1 != 5" in det


def test_esegui_test_locale_timeout_termina_albero_processi(tmp_path, monkeypatch):
    # Verifica anche su Windows che taskkill /F /T /PID venga invocato e i figli non restino vivi.
    marker = tmp_path / "nipote.pid"
    chiamate_taskkill = []
    if os.name == "nt":
        orig_run = sandbox.subprocess.run

        def spy_run(cmd, *a, **kw):
            if cmd and cmd[0] == "taskkill":
                chiamate_taskkill.append(list(cmd))
            return orig_run(cmd, *a, **kw)

        monkeypatch.setattr(sandbox.subprocess, "run", spy_run)

    tst = (
        "import subprocess, sys, time, unittest\n"
        f"MARKER = {repr(str(marker))}\n"
        "class T(unittest.TestCase):\n"
        "    def test_lento(self):\n"
        "        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "        with open(MARKER, 'w', encoding='utf-8') as f:\n"
        "            f.write(str(p.pid))\n"
        "        time.sleep(30)\n"
    )
    res = sandbox.esegui_test_locale({"soluzione.py": SOL_OK, "test_soluzione.py": tst}, ["test_soluzione"], timeout=2)
    assert res["stato"] == "timeout"
    assert res["isolamento"] == "processo_locale"
    assert "dettaglio" in res
    if os.name == "nt":
        assert chiamate_taskkill and chiamate_taskkill[0][:4] == ["taskkill", "/F", "/T", "/PID"]
    if marker.is_file():
        nipote_pid = int(marker.read_text(encoding="utf-8").strip())
        # Breve attesa per raccolta OS del processo ucciso
        deadline = time.monotonic() + 2.0
        vivo = True
        while time.monotonic() < deadline:
            try:
                if os.name == "nt":
                    out = subprocess.run(["tasklist", "/FI", f"PID eq {nipote_pid}"], capture_output=True, text=True)
                    vivo = str(nipote_pid) in out.stdout
                else:
                    os.kill(nipote_pid, 0)
                    vivo = True
            except OSError:
                vivo = False
            if not vivo:
                break
            time.sleep(0.05)
        assert not vivo


# ── 2. Retrocompatibilità legacy e opt-in locale ─────────────────────────────


def test_retrocompatibilita_default_senza_docker_e_zero_chiamate_extra(monkeypatch):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append(kw)
        if kw.get("schema") is not None:
            return json.dumps(PROCEDI), {"motivo": "stop"}
        return _blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", finto)
    fine = list(codice.risolvi(None, "m", "somma", docker=False, modalita="approfondita"))[-1]
    assert len(chiamate) == 2  # solo triage + 1 candidato
    assert fine["dettagli"]["verificato"] is False
    assert fine["dettagli"]["motivo"] == "docker assente"
    assert fine["dettagli"]["isolamento"] == "nessuno"
    assert "Non verificato" in fine["testo"]


def test_plugin_senza_docker_legacy_e_opt_in_env(monkeypatch):
    risposta = _blocco_codice(SOL_OK, TEST_OK)
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (risposta, {"motivo": "stop"}))

    # Default: Docker assente e nessuna env var -> Non verificato
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    p = plugin_codice.Programmatore()
    assert p.stato({"docker": False})["stato"] == "limitato"
    assert "non eseguito" in p.stato({"docker": False})["motivo"]
    ev_legacy = list(p.esegui(V.Contesto("c", "somma", [], E4B, "m", 4096, docker=False)))
    assert ev_legacy[-1]["dettagli"]["verificato"] is False
    assert ev_legacy[-1]["dettagli"]["isolamento"] == "nessuno"

    # Opt-in via env VERICE_ESECUZIONE_LOCALE=1 -> esecuzione locale reale
    monkeypatch.setenv("VERICE_ESECUZIONE_LOCALE", "1")
    assert "processo Python locale isolato" in p.stato({"docker": False})["motivo"]
    ev_loc = list(p.esegui(V.Contesto("c", "somma", [], E4B, "m", 4096, docker=False)))
    fine = ev_loc[-1]
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["isolamento"] == "processo_locale"
    assert codice.AVVISO_ESECUZIONE_LOCALE in fine["avvisi"]
    testo_risposta = next(e["testo"] for e in ev_loc if e["tipo"] == "testo")
    assert codice.AVVISO_ESECUZIONE_LOCALE in testo_risposta
    assert "senza rete" not in testo_risposta


def test_esecuzione_locale_opt_in_abilita_tre_candidati_in_approfondita(monkeypatch):
    risposte = iter([
        _blocco_codice(SOL_BUG, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, modalita="approfondita", esecuzione_locale=True,
    ))[-1]
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["candidati"] == 3
    assert fine["dettagli"]["scelto"] == 2
    assert fine["dettagli"]["isolamento"] == "processo_locale"
    assert codice.AVVISO_ESECUZIONE_LOCALE in fine["avvisi"]


# ── 3. Contratto fail-open ───────────────────────────────────────────────────


def test_contratto_valido_e_fail_open_su_errore(monkeypatch):
    # Caso A: contratto valido
    chiamate = []

    def modello_ok(motore, modello, messaggi, **kw):
        chiamate.append((messaggi, kw))
        if kw.get("schema") == codice.SCHEMA_CONTRATTO:
            return json.dumps({
                "firme": ["def somma(a: int, b: int) -> int"],
                "invarianti": ["commutativa"],
                "casi_limite": ["numeri negativi"],
                "trappole": ["non sottrarre"],
            }), {"motivo": "stop"}
        return _blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", modello_ok)
    fine = list(codice.risolvi(
        None, "m", "Scrivi def somma(a, b)", docker=False, triage=False, contratto=True,
    ))[-1]
    assert fine["dettagli"]["contratto"]["firme"] == ["def somma(a: int, b: int) -> int"]
    sistema_gen = chiamate[-1][0][0]["content"]
    assert "commutativa" in sistema_gen and "SEMPRE priorità" in sistema_gen

    # Caso B: contratto rotto / eccezione -> fail-open, prosegue senza bloccarsi
    def modello_rotto(motore, modello, messaggi, **kw):
        if kw.get("schema") == codice.SCHEMA_CONTRATTO:
            raise RuntimeError("timeout schema")
        return _blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", modello_rotto)
    fine2 = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, contratto=True,
    ))[-1]
    assert fine2["dettagli"]["contratto"] is None
    assert "def somma" in fine2["testo"]


# ── 4. Gate statici e riparazione iterativa guidata da tracce ────────────────


def test_riparazione_iterativa_con_tracce_e_numeri_di_riga(monkeypatch):
    # Tentativo iniziale: bug logico; riparazione 1: ancora bug; riparazione 2: corretto.
    risposte = iter([
        _blocco_codice(SOL_BUG, TEST_OK),
        _blocco_codice("def somma(a, b):\n    return a * b\n", TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
    ])
    viste = []

    def finto(motore, modello, messaggi, **kw):
        viste.append(messaggi)
        return next(risposte), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", finto)
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, esecuzione_locale=True, max_riparazioni=3,
    ))[-1]
    assert len(viste) == 3
    prompt_rip1 = viste[1][-1]["content"]
    assert "AssertionError" in prompt_rip1 and "-1 != 5" in prompt_rip1
    assert "   1 | def somma" in prompt_rip1
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["tentativi_riparazione"] == 2
    assert fine["dettagli"]["punteggi"][fine["dettagli"]["scelto"]] == 1


def test_merito_monotonico_rifiuta_sicurezza_peggiore_o_regressione(monkeypatch):
    # C1 supera test ma ha eval() (sicurezza KO); riparazione 1 toglie eval e supera test -> vince;
    # Se invece riparazione reintroducesse bug o eval, non sovrascrive.
    risposte = iter([
        _blocco_codice(SOL_EVAL, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, esecuzione_locale=True, max_riparazioni=2,
    ))[-1]
    assert "eval(" not in fine["artefatti"][0]["contenuto"]
    assert fine["dettagli"]["scelto"] == 10
    assert fine["dettagli"]["tentativi_riparazione"] == 1


def test_riparazione_mantiene_il_migliore_se_tentativo_successivo_rompe_ast(monkeypatch):
    # Iniziale: 1/2 test; rip 1: 1/2; rip 2: SyntaxError -> il migliore resta con 1/2 e AST valido.
    test_2 = """import unittest
from soluzione import somma

class T(unittest.TestCase):
    def test_zero(self):
        self.assertEqual(somma(0, 0), 0)
    def test_pos(self):
        self.assertEqual(somma(2, 3), 5)
"""
    risposte = iter([
        _blocco_codice(SOL_BUG, test_2),
        _blocco_codice("def somma(a, b):\n    return 0\n", test_2),
        _blocco_codice(SOL_SYNTAX_ERR, test_2),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, esecuzione_locale=True, max_riparazioni=2,
    ))[-1]
    assert fine["dettagli"]["punteggi"][fine["dettagli"]["scelto"]] == 1
    assert "def somma(a, b):" in fine["artefatti"][0]["contenuto"]


# ── 5. Ragionamento adattivo con escalation e fallback automatico ────────────


def test_ragionamento_adattivo_scala_al_terzo_tentativo_e_ripiega_su_vuoto(monkeypatch):
    chiamate = []
    risposte = iter([
        (_blocco_codice(SOL_BUG, TEST_OK), {"motivo": "stop", "avvisi": []}),           # candidato 1
        (_blocco_codice(SOL_BUG, TEST_OK), {"motivo": "stop", "avvisi": []}),           # rip 1 (rag=False)
        (_blocco_codice(SOL_BUG, TEST_OK), {"motivo": "stop", "avvisi": []}),           # rip 2 (rag=False)
        ("", {"motivo": "length", "avvisi": [motori.AVVISO_SOLO_RAGIONAMENTO]}),        # rip 3 (rag=True -> vuoto!)
        (_blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop", "avvisi": []}),            # fallback rip 3 (rag=False)
    ])

    def finto(motore, modello, messaggi, **kw):
        chiamate.append(kw)
        return next(risposte)

    monkeypatch.setattr(codice, "chat_completa", finto)
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, esecuzione_locale=True,
        max_token=2048, num_ctx=8192, max_riparazioni=3, adatta_ragionamento=True,
    ))[-1]
    # chiamate: [0]=gen, [1]=rip1, [2]=rip2, [3]=rip3(rag=True), [4]=fallback(rag=False)
    assert len(chiamate) == 5
    assert chiamate[1]["ragionamento"] is False and chiamate[1]["temperatura"] == 0.0
    assert chiamate[2]["ragionamento"] is False
    assert chiamate[3]["ragionamento"] is True and chiamate[3]["max_token"] >= 4096
    assert chiamate[3]["finestra"] == chiamate[1]["finestra"]  # num_ctx preservato
    assert chiamate[4]["ragionamento"] is False
    assert motori.AVVISO_SOLO_RAGIONAMENTO not in fine["avvisi"]
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["punteggi"][fine["dettagli"]["scelto"]] == 1


# ── 6. Spec-jury non bloccante e tie-breaker ─────────────────────────────────


def test_spec_jury_scarta_spec_rotta_senza_bloccare(monkeypatch):
    risposte = iter([
        "```python file=test_spec_verice.py\ndef broken(:\n```",   # spec sintatticamente rotta
        _blocco_codice(SOL_OK, TEST_OK),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, esecuzione_locale=True, spec_jury=True,
    ))[-1]
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["spec_jury"]["attiva"] is False


def test_spec_jury_fa_da_spareggio_e_non_veta_se_riparazione_peggiora(monkeypatch):
    # Caso A: spareggio in approfondita fra due candidati che passano i test primari.
    # C1 restituisce 0 su negativi; C2 funziona anche sui negativi; spec-jury testa i negativi.
    sol_c1 = "def somma(a, b):\n    return 5 if a == 2 and b == 3 else 0\n"
    spec_ok = (
        "import unittest\n"
        "from soluzione import somma\n\n"
        "class SpecT(unittest.TestCase):\n"
        "    def test_neg(self):\n"
        "        self.assertEqual(somma(-2, -3), -5)\n"
    )
    risposte_a = iter([
        f"```python file=test_spec_verice.py\n{spec_ok}```",
        _blocco_codice(sol_c1, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
        _blocco_codice(sol_c1, TEST_OK),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte_a), {"motivo": "stop"}))
    fine_a = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, modalita="approfondita",
        esecuzione_locale=True, spec_jury=True,
    ))[-1]
    assert fine_a["dettagli"]["verificato"] is True
    assert fine_a["dettagli"]["scelto"] == 2
    assert fine_a["dettagli"]["spec_jury"] == {"attiva": True, "passati": 1, "totale": 1}

    # Caso B: in Rapida C1 passa i suoi test primari ma fallisce spec-jury;
    # la riparazione rompe il test primario -> NON veta C1, resta verificato=True con avviso.
    risposte_b = iter([
        f"```python file=test_spec_verice.py\n{spec_ok}```",
        _blocco_codice(sol_c1, TEST_OK),
        _blocco_codice(SOL_BUG, TEST_OK),
    ])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte_b), {"motivo": "stop"}))
    fine_b = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False,
        esecuzione_locale=True, spec_jury=True, max_riparazioni=1,
    ))[-1]
    assert fine_b["dettagli"]["verificato"] is True
    assert fine_b["dettagli"]["scelto"] == 1
    assert codice.AVVISO_SPEC_JURY in fine_b["avvisi"]


def test_finestra_bloccata_in_r2_e_none_in_legacy(monkeypatch):
    # Legacy con num_ctx=None e tutti i flag R2 spenti -> finestra resta None (comportamento precedente)
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    finestre_legacy = []

    def modello_legacy(motore, modello, messaggi, **kw):
        finestre_legacy.append(kw.get("finestra"))
        if kw.get("schema") is not None:
            return json.dumps(PROCEDI), {"motivo": "stop"}
        return _blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", modello_legacy)
    fine_leg = list(codice.risolvi(None, "m", "somma", docker=False))[-1]
    assert finestre_legacy == [None, None]
    assert fine_leg["dettagli"]["num_ctx"] is None

    # R2 attivo con num_ctx=None -> finestra bloccata >= GRADINI_FINESTRA[0] fin dall'inizio su tutte le chiamate
    finestre_r2 = []
    spec_ok = (
        "import unittest\nfrom soluzione import somma\n"
        "class S(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(somma(1, 2), 3)\n"
    )

    def modello_r2(motore, modello, messaggi, **kw):
        finestre_r2.append(kw.get("finestra"))
        if kw.get("schema") == codice.SCHEMA_TRIAGE:
            return json.dumps(PROCEDI), {"motivo": "stop"}
        if kw.get("schema") == codice.SCHEMA_CONTRATTO:
            return json.dumps({
                "firme": ["def somma(a, b)"], "invarianti": [], "casi_limite": [], "trappole": [],
            }), {"motivo": "stop"}
        if "test_spec_verice.py" in messaggi[0]["content"]:
            return f"```python file=test_spec_verice.py\n{spec_ok}```", {"motivo": "stop"}
        return _blocco_codice(SOL_OK, TEST_OK), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", modello_r2)
    fine_r2 = list(codice.risolvi(
        None, "m", "somma", docker=False, esecuzione_locale=True,
        contratto=True, spec_jury=True, adatta_ragionamento=True,
    ))[-1]
    assert finestre_r2 and all(f == motori.GRADINI_FINESTRA[0] for f in finestre_r2)
    assert fine_r2["dettagli"]["num_ctx"] == motori.GRADINI_FINESTRA[0]


def test_spec_jury_non_forza_riparazione_ma_avvisa_e_spareggia(monkeypatch):
    # Caso 1: in Rapida C1 passa il 100% dei test primari ma fallisce spec_jury;
    # spec_jury NON deve forzare _ripara_iterativo() (0 chiamate di riparazione), resta verificato=True
    # e segnala AVVISO_SPEC_JURY.
    sol_c1 = "def somma(a, b):\n    return 5 if a == 2 and b == 3 else 0\n"
    spec_ok = (
        "import unittest\nfrom soluzione import somma\n"
        "class SpecT(unittest.TestCase):\n"
        "    def test_neg(self):\n"
        "        self.assertEqual(somma(-2, -3), -5)\n"
    )
    chiamate = []
    risposte = iter([
        f"```python file=test_spec_verice.py\n{spec_ok}```",
        _blocco_codice(sol_c1, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),  # NON deve essere consumata perché non si ripara
    ])

    def finto(motore, modello, messaggi, **kw):
        chiamate.append((messaggi, kw))
        return next(risposte), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", finto)
    fine = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False,
        esecuzione_locale=True, spec_jury=True, max_riparazioni=4, adatta_ragionamento=True,
    ))[-1]
    assert len(chiamate) == 2  # solo spec + gen (zero riparazioni innescate da spec_jury)
    assert fine["dettagli"]["tentativi_riparazione"] == 0
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["scelto"] == 1
    assert fine["dettagli"]["spec_jury"] == {"attiva": True, "passati": 0, "totale": 1}
    assert codice.AVVISO_SPEC_JURY in fine["avvisi"]

    # Caso 2: in Approfondita con 2 candidati che passano entrambi i test primari,
    # spec_jury funge da spareggio scegliendo il candidato 2 senza riparazioni.
    chiamate2 = []
    risposte2 = iter([
        f"```python file=test_spec_verice.py\n{spec_ok}```",
        _blocco_codice(sol_c1, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
        _blocco_codice(sol_c1, TEST_OK),
    ])

    def finto2(motore, modello, messaggi, **kw):
        chiamate2.append((messaggi, kw))
        return next(risposte2), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", finto2)
    fine2 = list(codice.risolvi(
        None, "m", "somma", docker=False, triage=False, modalita="approfondita",
        esecuzione_locale=True, spec_jury=True, max_riparazioni=4, adatta_ragionamento=True,
    ))[-1]
    assert len(chiamate2) == 4  # spec + 3 candidati, zero riparazioni
    assert fine2["dettagli"]["verificato"] is True
    assert fine2["dettagli"]["scelto"] == 2
    assert fine2["dettagli"]["spec_jury"] == {"attiva": True, "passati": 1, "totale": 1}


def test_estrai_test_doctest_cattura_bug_e_innesca_riparazione(monkeypatch):
    # Verifica unitaria dell'estrattore fail-open: ignora shell/prosa/traceback/print/ellipsis,
    # mantiene gli esempi Python validi con valore atteso letterale.
    richiesta_mista = (
        "Scrivi `somma(a, b)`:\n"
        ">>> pip install qualcosa\n"
        ">>> print(somma(1, 2))\n3\n"
        ">>> somma(2, 3)\n5\n"
        ">>> somma(-2, -3)\n-5\n"
        ">>> somma(1.0, 2.5)\n3.5\n"
        ">>> somma(1, 2) == 3\nTrue\n"
        ">>> somma(x_non_definito, 1)\n2\n"
    )
    mod = codice._estrai_test_doctest(richiesta_mista)
    assert mod is not None
    assert "test_doctest_0" in mod and "test_doctest_3" in mod
    assert "pip install" not in mod and "print(" not in mod and "x_non_definito" not in mod

    # In risolvi() R2: il candidato C1 passa il proprio TEST_OK (somma(2, 3) == 5),
    # ma fallisce il doctest estratto dalla richiesta (somma(-2, -3) == -5) -> innesca _ripara_iterativo!
    sol_bug_neg = "def somma(a, b):\n    return 5 if (a, b) == (2, 3) else 0\n"
    chiamate = []
    risposte = iter([
        _blocco_codice(sol_bug_neg, TEST_OK),
        _blocco_codice(SOL_OK, TEST_OK),
    ])

    def finto(motore, modello, messaggi, **kw):
        chiamate.append((messaggi, kw))
        return next(risposte), {"motivo": "stop"}

    monkeypatch.setattr(codice, "chat_completa", finto)
    fine = list(codice.risolvi(
        None, "m", richiesta_mista, docker=False, triage=False,
        esecuzione_locale=True, max_riparazioni=3, adatta_ragionamento=True,
    ))[-1]
    assert len(chiamate) == 2  # gen + 1 riparazione guidata dal fallimento del doctest
    assert "test_doctest_verice" in chiamate[1][0][-1]["content"]
    assert fine["dettagli"]["tentativi_riparazione"] == 1
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["scelto"] == 10
    assert "return a + b" in fine["artefatti"][0]["contenuto"]
