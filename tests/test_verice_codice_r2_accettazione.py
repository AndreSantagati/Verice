"""Test di accettazione black-box R2 (M2 + M3 integrati):
- retrocompatibilità dei default legacy (docker=False, nessun opt-in R2) su
  codice.risolvi(), plugin.Programmatore e repo.analizza();
- flusso end-to-end codice.risolvi() con esecuzione_locale=True, contratto=True,
  spec_jury=True, max_riparazioni=4 e adatta_ragionamento=True contro
  sandbox.esegui_test_locale reale;
- flusso end-to-end repo.analizza() su repository multi-file layout src/ con patch
  CERCA indent-shifted, esecuzione reale unittest in processo_locale e riparazione
  TTCV guidata dal traceback.
"""
import json
from pathlib import Path

from verice import motori
from verice import vestiti as V
from verice.vestiti.codice import codice, plugin as plugin_codice, repo as R

GIB = 2 ** 30
E4B = motori.Motore(
    "ollama",
    "Ollama",
    "http://127.0.0.1:11434",
    ["gemma4:e4b"],
    {"gemma4:e4b": int(8.9 * GIB)},
)
PROCEDI_TRIAGE = {
    "procedi": True,
    "premesse_errate": [],
    "dati_mancanti": [],
    "limiti_sandbox": [],
    "risposta_utente": "",
}


class _SequenzaModello:
    def __init__(self, risposte):
        self.risposte = list(risposte)
        self.chiamate = []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append({"modello": modello, "messaggi": messaggi, **kw})
        if self.risposte:
            voce = self.risposte.pop(0)
            if callable(voce):
                return voce(messaggi, **kw)
            if isinstance(voce, tuple):
                return voce
            return voce, {"motivo": "stop"}
        return "Nessuna ulteriore risposta.", {"motivo": "stop"}


def _blocco_codice(soluzione: str, test: str, spiegazione: str = "Implementazione completa.") -> str:
    return (
        f"{spiegazione}\n\n"
        f"```python file=soluzione.py\n{soluzione.rstrip()}\n```\n\n"
        f"```python file=test_soluzione.py\n{test.rstrip()}\n```\n"
    )


def _istantanea(radice: Path) -> dict[str, bytes]:
    return {
        p.relative_to(radice).as_posix(): p.read_bytes()
        for p in sorted(radice.rglob("*"))
        if p.is_file()
    }


def _artefatto(eventi: list[dict], nome: str) -> str:
    fine = eventi[-1]
    for art in fine.get("artefatti") or []:
        if art.get("nome") == nome:
            return art["contenuto"]
    raise AssertionError(f"Artefatto mancante: {nome}")


# ── 1. Retrocompatibilità legacy senza Docker né opt-in R2 ────────────────────


def test_default_legacy_risolvi_plugin_e_repo_senza_docker_ne_opt_in(monkeypatch, tmp_path):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)

    sol_ok = "def raddoppia(x):\n    return x * 2\n"
    test_ok = (
        "import unittest\n"
        "from soluzione import raddoppia\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_base(self):\n"
        "        self.assertEqual(raddoppia(3), 6)\n"
    )

    # A) codice.risolvi() con default R2 spenti e docker=False
    seq_risolvi = _SequenzaModello([
        json.dumps(PROCEDI_TRIAGE),
        _blocco_codice(sol_ok, test_ok),
    ])
    monkeypatch.setattr(codice, "chat_completa", seq_risolvi)
    eventi_ris = list(codice.risolvi(
        E4B, "gemma4:e4b", "Scrivi raddoppia(x).", docker=False,
    ))
    fine_ris = eventi_ris[-1]
    assert fine_ris["tipo"] == "risultato"
    assert len(seq_risolvi.chiamate) == 2
    assert fine_ris["dettagli"]["verificato"] is False
    assert fine_ris["dettagli"]["isolamento"] == "nessuno"
    assert "Non verificato" in fine_ris["testo"]
    assert "contratto" not in fine_ris["dettagli"]
    assert "spec_jury" not in fine_ris["dettagli"]
    assert "tentativi_riparazione" not in fine_ris["dettagli"]
    assert codice.AVVISO_ESECUZIONE_LOCALE not in fine_ris["avvisi"]

    # B) plugin.Programmatore con docker=False e nessun opt-in ambiente
    prog = plugin_codice.Programmatore()
    stato_prog = prog.stato({"docker": False})
    assert stato_prog["stato"] == "limitato"
    assert "VERICE_ESECUZIONE_LOCALE" not in stato_prog["motivo"]

    seq_plugin = _SequenzaModello([
        json.dumps(PROCEDI_TRIAGE),
        _blocco_codice(sol_ok, test_ok),
    ])
    monkeypatch.setattr(codice, "chat_completa", seq_plugin)
    contesto = V.Contesto(
        conversazione="conv-r2-legacy",
        testo="Scrivi una funzione Python raddoppia(x).",
        storia=[],
        motore=E4B,
        modello="gemma4:e4b",
        max_token=4096,
        docker=False,
    )
    ev_plugin = list(prog.esegui(contesto))
    fine_plugin = ev_plugin[-1]
    testo_plugin = "".join(e["testo"] for e in ev_plugin if e["tipo"] == "testo")
    assert fine_plugin["tipo"] == "fine"
    assert len(seq_plugin.chiamate) == 2
    assert fine_plugin["dettagli"]["verificato"] is False
    assert fine_plugin["dettagli"]["isolamento"] == "nessuno"
    assert "Non verificato" in testo_plugin
    assert codice.AVVISO_ESECUZIONE_LOCALE not in fine_plugin["avvisi"]

    # C) repo.analizza() con docker=False e default R2 spenti (ttcv=False, esecuzione_locale=False)
    (tmp_path / "calc.py").write_text("def somma(a, b):\n    return a - b\n", encoding="utf-8")
    (tmp_path / "test_calc.py").write_text(
        "import unittest\nfrom calc import somma\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_somma(self):\n"
        "        self.assertEqual(somma(2, 3), 5)\n",
        encoding="utf-8",
    )
    patch_risposta = (
        "Correggo somma.\n\n"
        "<<<<<<< CERCA file=calc.py\n"
        "def somma(a, b):\n"
        "    return a - b\n"
        "=======\n"
        "def somma(a, b):\n"
        "    return a + b\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    seq_repo = _SequenzaModello([
        patch_risposta,
        json.dumps({"approvata": True, "motivo": "ok", "problemi": []}),
    ])
    monkeypatch.setattr(R, "chat_completa", seq_repo)
    instr = R.Instradamento("percorso", "Correggi somma in calc.py", percorso=str(tmp_path))
    ev_repo = list(R.analizza(E4B, "gemma4:e4b", instr, docker=False))
    fine_repo = ev_repo[-1]
    assert len(seq_repo.chiamate) == 2
    assert all("<<<ERRORE>>>" not in c["messaggi"][-1]["content"] for c in seq_repo.chiamate)
    assert fine_repo["dettagli"]["verificato"] is False
    assert fine_repo["dettagli"]["ttcv"]["gate"]["dinamico"] is None
    assert fine_repo["dettagli"]["ttcv"]["usa_esecuzione_locale"] is False
    assert fine_repo["dettagli"]["ttcv"]["tentativi_usati"] == 1
    assert fine_repo["dettagli"].get("isolamento", "nessuno") != "processo_locale"
    assert "La modifica non è stata provata con i test" in fine_repo["testo"]
    assert _artefatto(ev_repo, "proposta.patch").strip() != ""


# ── 2. End-to-end codice.risolvi() con sandbox locale reale e R2 opt-in ───────


def test_codice_risolvi_e2e_locale_contratto_spec_jury_e_riparazione_da_traceback(monkeypatch):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    contratto_json = {
        "firme": ["clamp(valore: int, minimo: int, massimo: int) -> int"],
        "invarianti": ["Restituisce un intero compreso fra minimo e massimo"],
        "casi_limite": ["valore uguale ai bordi", "minimo == massimo", "minimo > massimo solleva ValueError"],
        "trappole": ["Dimenticare la validazione minimo > massimo"],
    }
    spec_codice = (
        "```python file=test_spec_verice.py\n"
        "import unittest\n"
        "from soluzione import clamp\n\n"
        "class TestSpecClamp(unittest.TestCase):\n"
        "    def test_bordi_e_intervallo_vuoto(self):\n"
        "        self.assertEqual(clamp(5, 5, 5), 5)\n"
        "        with self.assertRaises(ValueError):\n"
        "            clamp(1, 10, 5)\n"
        "```\n"
    )
    sol_buggy = (
        "def clamp(valore, minimo, massimo):\n"
        "    if valore < minimo:\n"
        "        return minimo\n"
        "    if valore > massimo:\n"
        "        return massimo - 1\n"
        "    return valore\n"
    )
    sol_ok = (
        "def clamp(valore, minimo, massimo):\n"
        "    if minimo > massimo:\n"
        "        raise ValueError('intervallo non valido')\n"
        "    if valore < minimo:\n"
        "        return minimo\n"
        "    if valore > massimo:\n"
        "        return massimo\n"
        "    return valore\n"
    )
    test_primari = (
        "import unittest\n"
        "from soluzione import clamp\n\n"
        "class TestClamp(unittest.TestCase):\n"
        "    def test_dentro(self):\n"
        "        self.assertEqual(clamp(4, 0, 10), 4)\n\n"
        "    def test_sotto(self):\n"
        "        self.assertEqual(clamp(-3, 0, 10), 0)\n\n"
        "    def test_sopra(self):\n"
        "        self.assertEqual(clamp(25, 0, 10), 10)\n"
    )

    seq = _SequenzaModello([
        json.dumps(PROCEDI_TRIAGE),
        json.dumps(contratto_json),
        spec_codice,
        _blocco_codice(sol_buggy, test_primari, "Prima bozza."),
        _blocco_codice(sol_ok, test_primari, "Corretta dopo traceback."),
    ])
    monkeypatch.setattr(codice, "chat_completa", seq)

    eventi = list(codice.risolvi(
        E4B,
        "gemma4:e4b",
        "Scrivi clamp(valore, minimo, massimo) con ValueError se minimo > massimo.",
        docker=False,
        esecuzione_locale=True,
        contratto=True,
        max_riparazioni=4,
        spec_jury=True,
        adatta_ragionamento=True,
    ))

    fine = eventi[-1]
    assert fine["tipo"] == "risultato"
    assert len(seq.chiamate) == 5

    # Il prompt di riparazione riceve il traceback reale da sandbox.esegui_test_locale e le righe numerate
    prompt_riparazione = seq.chiamate[4]["messaggi"][-1]["content"]
    assert "soluzione.py con numeri di riga" in prompt_riparazione
    assert "AssertionError" in prompt_riparazione or "test_sopra" in prompt_riparazione

    det = fine["dettagli"]
    assert det["verificato"] is True
    assert det["isolamento"] == "processo_locale"
    assert det["contratto"] == contratto_json
    assert det["spec_jury"]["attiva"] is True
    assert det["spec_jury"]["passati"] == det["spec_jury"]["totale"] >= 1
    assert det["tentativi_riparazione"] == 1
    assert codice.AVVISO_ESECUZIONE_LOCALE in fine["avvisi"]
    assert codice.AVVISO_ESECUZIONE_LOCALE in fine["testo"]
    assert "processo Python locale isolato" in fine["testo"]
    assert "raise ValueError" in _artefatto(eventi, "soluzione.py")


def test_codice_risolvi_e2e_escalation_ragionamento_e_fallback_su_stallo(monkeypatch):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    sol_bug = "def somma_positivi(nums):\n    return sum(nums)\n"
    sol_bug_2 = "def somma_positivi(nums):\n    return sum(x for x in nums if x > 1)\n"
    sol_ok = "def somma_positivi(nums):\n    return sum(x for x in nums if x > 0)\n"
    test_ok = (
        "import unittest\n"
        "from soluzione import somma_positivi\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_misti(self):\n"
        "        self.assertEqual(somma_positivi([-2, 1, 3]), 4)\n"
    )

    seq = _SequenzaModello([
        json.dumps(PROCEDI_TRIAGE),
        _blocco_codice(sol_bug, test_ok),
        _blocco_codice(sol_bug, test_ok),
        _blocco_codice(sol_bug_2, test_ok),
        ("", {"motivo": "length", "avvisi": [codice.AVVISO_SOLO_RAGIONAMENTO]}),  # attempt 3 ragionamento=True
        _blocco_codice(sol_ok, test_ok, "Riparazione riuscita."),               # attempt 3 fallback ragionamento=False
    ])
    monkeypatch.setattr(codice, "chat_completa", seq)

    eventi = list(codice.risolvi(
        E4B,
        "gemma4:e4b",
        "Scrivi somma_positivi(nums).",
        docker=False,
        triage=True,
        esecuzione_locale=True,
        max_riparazioni=4,
        adatta_ragionamento=True,
    ))

    fine = eventi[-1]
    assert fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["isolamento"] == "processo_locale"
    assert fine["dettagli"]["tentativi_riparazione"] == 3
    # Attempt 1 e 2 senza ragionamento, attempt 3 escalato con fallback a ragionamento=False
    rag_chiamate = [c.get("ragionamento") for c in seq.chiamate[2:]]
    assert rag_chiamate == [False, False, True, False]


def test_codice_risolvi_e2e_doctest_dal_prompt_guida_riparazione(monkeypatch):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)
    richiesta = (
        "Scrivi somma_pari(nums) che somma solo gli interi pari.\n"
        "Esempi:\n"
        ">>> somma_pari([1, 2, 3, 4])\n"
        "6\n"
        ">>> somma_pari([1, 3, 5])\n"
        "0\n"
    )
    sol_bug = "def somma_pari(nums):\n    return sum(nums)\n"
    sol_ok = "def somma_pari(nums):\n    return sum(x for x in nums if x % 2 == 0)\n"
    # Il test del candidato controlla solo numeri pari e passerebbe da solo:
    # e il doctest estratto dal prompt a scoprire il bug e guidare la riparazione.
    test_debole = (
        "import unittest\n"
        "from soluzione import somma_pari\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_solo_pari(self):\n"
        "        self.assertEqual(somma_pari([2, 4]), 6)\n"
    )

    seq = _SequenzaModello([
        json.dumps(PROCEDI_TRIAGE),
        _blocco_codice(sol_bug, test_debole, "Prima bozza."),
        _blocco_codice(sol_ok, test_debole, "Corretta dopo doctest."),
    ])
    monkeypatch.setattr(codice, "chat_completa", seq)

    eventi = list(codice.risolvi(
        E4B,
        "gemma4:e4b",
        richiesta,
        docker=False,
        esecuzione_locale=True,
        max_riparazioni=4,
    ))

    fine = eventi[-1]
    assert fine["tipo"] == "risultato"
    assert len(seq.chiamate) == 3
    prompt_rip = seq.chiamate[2]["messaggi"][-1]["content"]
    assert "test_doctest_verice" in prompt_rip
    assert "AssertionError" in prompt_rip
    det = fine["dettagli"]
    assert det["verificato"] is True
    assert det["isolamento"] == "processo_locale"
    assert det["punteggi"][10] == 3
    assert "x % 2 == 0" in _artefatto(eventi, "soluzione.py")


# ── 3. End-to-end repo.analizza() su progetto layout src/ con TTCV locale ─────


def test_repo_analizza_e2e_src_layout_indent_shift_e_riparazione_locale(monkeypatch, tmp_path):
    monkeypatch.delenv("VERICE_ESECUZIONE_LOCALE", raising=False)

    (tmp_path / "src" / "magazzino").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "magazzino" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "magazzino" / "regole.py").write_text(
        "SCONTO_MASSIMO = 50\n\n"
        "def limita_sconto(percentuale: int) -> int:\n"
        "    return max(0, min(SCONTO_MASSIMO, percentuale))\n",
        encoding="utf-8",
    )
    calcoli_orig = (
        "from magazzino.regole import limita_sconto\n\n\n"
        "class Prezzario:\n"
        "    def calcola(self, prezzo: int, sconto: int) -> int:\n"
        "        perc = limita_sconto(sconto)\n"
        "        return prezzo + (prezzo * perc) // 100\n"
    )
    (tmp_path / "src" / "magazzino" / "calcoli.py").write_text(calcoli_orig, encoding="utf-8")
    (tmp_path / "tests" / "test_calcoli.py").write_text(
        "import unittest\n"
        "from magazzino.calcoli import Prezzario\n\n\n"
        "class TestPrezzario(unittest.TestCase):\n"
        "    def test_sconto_zero(self):\n"
        "        self.assertEqual(Prezzario().calcola(100, 0), 100)\n\n"
        "    def test_sconto_dieci(self):\n"
        "        self.assertEqual(Prezzario().calcola(100, 10), 90)\n",
        encoding="utf-8",
    )
    prima_su_disco = _istantanea(tmp_path)

    # Tentativo 1: CERCA con indentazione spostata (2 spazi invece di 4/8) che introduce una regressione su test_sconto_zero
    risposta_1 = (
        "Correggo il segno dello sconto.\n\n"
        "<<<<<<< CERCA file=src/magazzino/calcoli.py\n"
        "  def calcola(self, prezzo: int, sconto: int) -> int:\n"
        "    perc = limita_sconto(sconto)\n"
        "    return prezzo + (prezzo * perc) // 100\n"
        "=======\n"
        "    def calcola(self, prezzo: int, sconto: int) -> int:\n"
        "        perc = limita_sconto(sconto)\n"
        "        return prezzo - (prezzo * perc) // 100 - 1\n"
        ">>>>>>> SOSTITUISCI\n"
    )
    # Tentativo 2 (riparazione dopo traceback reale da esecuzione_locale): patch corretta
    risposta_2 = (
        "<<<<<<< CERCA file=src/magazzino/calcoli.py\n"
        "    def calcola(self, prezzo: int, sconto: int) -> int:\n"
        "        perc = limita_sconto(sconto)\n"
        "        return prezzo + (prezzo * perc) // 100\n"
        "=======\n"
        "    def calcola(self, prezzo: int, sconto: int) -> int:\n"
        "        perc = limita_sconto(sconto)\n"
        "        return prezzo - (prezzo * perc) // 100\n"
        ">>>>>>> SOSTITUISCI\n"
    )

    seq = _SequenzaModello([
        risposta_1,
        risposta_2,
    ])
    monkeypatch.setattr(R, "chat_completa", seq)

    instr = R.Instradamento(
        "percorso",
        "Correggi il calcolo dello sconto in src/magazzino/calcoli.py",
        percorso=str(tmp_path),
    )
    eventi = list(R.analizza(
        E4B,
        "gemma4:e4b",
        instr,
        docker=False,
        ttcv=True,
        esecuzione_locale=True,
        max_tentativi=4,
        adatta_ragionamento=True,
    ))

    fine = eventi[-1]
    assert fine["tipo"] == "risultato"
    assert len(seq.chiamate) == 2

    # La riparazione TTCV riceve il traceback reale prodotto da sandbox.esegui_test_locale sul progetto src/
    prompt_rip = seq.chiamate[1]["messaggi"][-1]["content"]
    assert "<<<ERRORE>>>" in prompt_rip
    assert "AssertionError" in prompt_rip or "test_sconto_zero" in prompt_rip

    det = fine["dettagli"]
    assert det["verificato"] is True
    assert det["isolamento"] == "processo_locale"
    assert det["revisione_patch"]["stato"] == "approvata"
    assert det["revisione_patch"]["approvata"] is True
    assert det["ttcv"]["esito"] == "verificato"
    assert det["ttcv"]["verificato"] is True
    assert det["ttcv"]["tentativi_usati"] == 2
    assert det["test"]["prima"] == [1, 2]
    assert det["test"]["dopo"] == [2, 2]
    assert R.AVVISO_ESECUZIONE_LOCALE in fine["avvisi"]
    assert R.AVVISO_ESECUZIONE_LOCALE in fine["testo"]

    patch = _artefatto(eventi, "proposta.patch")
    assert "src/magazzino/calcoli.py" in patch
    applicato = R.applica_diff(calcoli_orig, patch)
    assert "return prezzo - (prezzo * perc) // 100" in applicato
    assert _istantanea(tmp_path) == prima_su_disco
