"""Tetto di 2000 file, lettura in streaming e priorità ai sorgenti, per Vulnerability Scanner
(`vuln_scanner/motore_scan.py`, `scanner.py`) e Programmatore · Analisi repo (`codice/repo.py`,
`codice/grafo.py`).

Una monorepo sintetica di 483 file (sorgenti, test, documentazione, configurazioni e rumore
da escludere) più una cartella di 2100 file per il tetto vero. Tutto offline: modello finto,
nessuna rete, nessuna scrittura nelle cartelle analizzate."""
import json
import os
import threading
import weakref
from pathlib import Path

import pytest

from verice.vestiti.vuln_scanner import motore_scan as MS
from verice.vestiti.vuln_scanner import scanner as SC

N_SRC, N_JS, N_TEST, N_DOC = 300, 40, 60, 60
CONFIG = {"Dockerfile": "FROM python:3.12\nUSER app\n", "requirements.txt": "requests==2.32.3\n",
          "pyproject.toml": "[project]\nname = 'demo'\n", "package.json": '{"name": "demo"}\n'}
# Rumore: ognuno contiene un problema che lo scanner troverebbe, così un file letto per sbaglio si vede.
RUMORE = {"dist/bundle.js": "eval(x)\n", "build/out.py": "eval(x)\n", "node_modules/p/index.js": "eval(x)\n",
          "vendor/lib.py": "eval(x)\n", "coverage/lcov.js": "eval(x)\n", ".next/s.js": "eval(x)\n",
          ".nuxt/s.js": "eval(x)\n", ".cache/c.py": "eval(x)\n", "target/t.py": "eval(x)\n",
          "web/app.min.js": "eval(x)\n", "web/style.min.css": "a{}\n", "web/main.bundle.js": "eval(x)\n",
          "web/app.js.map": '{"version":3}\n', "package-lock.json": '{"lockfileVersion": 3}\n',
          "yarn.lock": "# yarn\n", "pnpm-lock.yaml": "lockfileVersion: '9.0'\n", "poetry.lock": "# poetry\n",
          "Cargo.lock": "# cargo\n"}
NOMI_RUMORE = ("dist/", "build/", "node_modules/", "vendor/", "coverage/", ".next/", ".nuxt/", ".cache/", "target/",
               ".min.js", ".min.css", ".bundle.js", ".map", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
               "poetry.lock", "Cargo.lock")


def _scrivi(base: Path, file: dict) -> Path:
    for nome, testo in file.items():
        p = base / nome
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(testo, encoding="utf-8", newline="\n")
    return base


def _monorepo() -> dict:
    file = {"src/pkg/__init__.py": ""}
    for i in range(N_SRC):
        corpo = f"from pkg import m{i - 1:03}\n\n\ndef f{i}(x):\n    return m{i - 1:03}.f{i - 1}(x)\n" if i else \
            "def f0(x):\n    return x\n"
        if i == 150:
            corpo += "\n\ndef pericolosa(dato):\n    return eval(dato)\n"
        file[f"src/pkg/m{i:03}.py"] = corpo
    for i in range(N_JS):
        file[f"app/web/c{i:02}.js"] = f"import {{ g }} from './c{max(i - 1, 0):02}.js';\nexport function g{i}() {{ return g(); }}\n"
    for i in range(N_TEST):
        file[f"tests/test_m{i:03}.py"] = f"import unittest\nfrom pkg import m{i:03}\n\n\nclass T(unittest.TestCase):\n" \
                                          f"    def test_f(self):\n        self.assertEqual(m{i:03}.f{i}(1), 1)\n"
    for i in range(N_DOC):
        file[f"docs/d{i:02}.md"] = f"# Documento {i}\n\nPassword di esempio: nessuna.\n"
    return {**file, **CONFIG, **RUMORE}


@pytest.fixture(scope="module")
def monorepo(tmp_path_factory) -> Path:
    return _scrivi(tmp_path_factory.mktemp("mono") / "repo", _monorepo())


@pytest.fixture(scope="module")
def libreria():
    return MS.Libreria(MS.carica_regole())


def _rumoroso(percorso: str) -> bool:
    return any(x in percorso for x in NOMI_RUMORE)


# ── priorità (unità) ─────────────────────────────────────────────────────────

def test_livello_priorita_focus_sorgenti_config_test_e_documentazione():
    ordine = sorted(["docs/guida.md", "tests/test_a.py", "Dockerfile", "src/a.py", "script.py", "README.md",
                     "lib/b.js", "app/web/c.ts", "deep/x/y/z.py", "conftest.py", "web/a.spec.ts", "pkg/focus.md"],
                    key=lambda r: MS.livello_priorita(r, ["pkg/focus.md"]))
    assert ordine == ["pkg/focus.md", "lib/b.js", "src/a.py", "app/web/c.ts", "script.py", "deep/x/y/z.py",
                      "Dockerfile", "conftest.py", "tests/test_a.py", "web/a.spec.ts", "README.md", "docs/guida.md"]
    assert MS.livello_priorita("pkg/sub/x.py", ["pkg"])[0] == 0          # anche una cartella in focus


def test_rumore_riconosciuto():
    for nome in ("a.min.js", "x/b.min.css", "c.bundle.js", "d.js.map", "package-lock.json", "yarn.lock",
                 "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "sub/Cargo.lock"):
        assert MS.e_rumore(nome), nome
    for nome in ("app.js", "package.json", "minimo.js", "Cargo.toml", "mappa.py"):
        assert not MS.e_rumore(nome), nome
    assert {"dist", "build", "target", "vendor", "coverage", ".next", ".nuxt", ".cache"} <= MS.CARTELLE_SALTATE


# ── Vulnerability Scanner oltre i 250 file ──────────────────────────────────

def test_scanner_analizza_tutta_la_monorepo_oltre_250_file_senza_rumore(monorepo, libreria):
    s = MS.scansiona(f"PATH: {monorepo}", "auto", libreria)
    attesi = N_SRC + 1 + N_JS + N_TEST + N_DOC + len(CONFIG)
    analizzati = [a["nome"] for a in s.analizzati]
    assert len(analizzati) == attesi > 250 and s.letti == s.trovati_totali == attesi
    assert not s.troncato_per_tetto and MS.nota_tetto(s) == ""
    assert not [a for a in analizzati if _rumoroso(a)]
    assert not [f for f in s.finding if _rumoroso(f["file"])]
    assert any(f["file"] == "src/pkg/m150.py" and f["regola"] for f in s.finding)
    generati = {x["nome"] for x in s.saltati if x["motivo"] == MS.MOTIVO_GENERATO}
    assert generati == {"web/app.min.js", "web/style.min.css", "web/main.bundle.js", "web/app.js.map",
                        "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock"}


def test_scanner_tiene_solo_le_righe_attorno_ai_problemi(tmp_path, libreria):
    righe = [f"x{i} = {i}" for i in range(1, 61)]
    righe[29] = "y = eval(dato)"                                   # riga 30
    _scrivi(tmp_path, {"a.py": "\n".join(righe) + "\n", "b.py": "z = 1\n"})
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert s.testi == {}                                           # niente testi interi dei file da disco
    totale, tenute = s.finestre["a.py"]
    assert totale == 60 and sorted(tenute) == list(range(26, 35)) and "b.py" not in s.finestre
    f = next(f for f in s.finding if f["file"] == "a.py" and f["riga"] == 30)
    ctx = MS.contesto(s, f, libreria)
    assert ctx.splitlines()[4] == "  30 >>> y = eval(dato)" and len(ctx.splitlines()) == 9
    assert "x10 = 10" not in ctx
    # il testo incollato resta intero, come prima
    incollato = MS.scansiona("```python\nimport os\nos.system(cmd)\n```", "auto", libreria)
    assert "os.system(cmd)" in incollato.testi["snippet.py"]


def test_itera_da_percorso_non_trattiene_i_file_gia_dati(monorepo):
    s = MS.Scansione()
    rif = []
    for el in MS.itera_da_percorso(str(monorepo), s):
        rif.append(weakref.ref(el))
        del el                          # senza cicli basta il conteggio dei riferimenti, niente gc.collect
        assert rif[-1]() is None
    assert len(rif) == s.letti > 250


def test_itera_da_percorso_errore_subito_e_annullamento_a_meta(monorepo, tmp_path):
    with pytest.raises(MS.ErroreInput, match="non esiste"):
        MS.itera_da_percorso(str(tmp_path / "manca"), MS.Scansione())          # senza consumare l'iteratore
    fermo, s, visti = threading.Event(), MS.Scansione(), 0
    for _ in MS.itera_da_percorso(str(monorepo), s, annullato=fermo):
        visti += 1
        if visti == 10:
            fermo.set()
    assert visti == 10 and s.letti == 10


# ── priorità quando il tetto taglia (con verifica a rovescio) ───────────────

def test_scanner_con_il_tetto_prima_i_sorgenti_poi_config_niente_test_e_documentazione(monorepo, libreria, monkeypatch):
    monkeypatch.setattr(MS, "MAX_FILE", N_SRC + 1 + N_JS + len(CONFIG))
    s = MS.scansiona(f"PATH: {monorepo}", "auto", libreria)
    letti = {a["nome"] for a in s.analizzati}
    assert {f"src/pkg/m{i:03}.py" for i in range(N_SRC)} <= letti and set(CONFIG) <= letti
    assert not [x for x in letti if x.startswith(("tests/", "docs/"))]
    assert s.troncato_per_tetto and s.trovati_totali == N_SRC + 1 + N_JS + N_TEST + N_DOC + len(CONFIG)
    nota = MS.nota_tetto(s)
    assert f"analizzati {MS.MAX_FILE} file su {s.trovati_totali} trovati" in nota and "PATH:" in nota
    assert nota in s.avvisi


def test_scanner_a_rovescio_senza_priorita_il_tetto_taglia_i_sorgenti(monorepo, libreria, monkeypatch):
    """Con il vecchio ordine (alfabetico) lo stesso tetto legge documentazione e lascia fuori sorgenti."""
    monkeypatch.setattr(MS, "MAX_FILE", N_SRC + 1 + N_JS + len(CONFIG))
    monkeypatch.setattr(MS, "livello_priorita", lambda rel, focus=(): (0, rel))
    letti = {a["nome"] for a in MS.scansiona(f"PATH: {monorepo}", "auto", libreria).analizzati}
    assert any(x.startswith("docs/") for x in letti)
    assert not {f"src/pkg/m{i:03}.py" for i in range(N_SRC)} <= letti


# ── tetto vero a 2000 e tetto dei byte ──────────────────────────────────────

@pytest.fixture(scope="module")
def duemila(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("duemila") / "r"
    file = {f"src/m{i:04}.py": f"V{i} = {i}\n" for i in range(2100)}
    file.update({f"docs/d{i}.md": "# doc\n" for i in range(20)})
    return _scrivi(base, file)


def test_tetto_predefinito_2000_file_nello_scanner(duemila, libreria):
    assert MS.MAX_FILE == 2000
    s = MS.scansiona(f"PATH: {duemila}", "auto", libreria)
    assert len(s.analizzati) == s.letti == 2000 and s.trovati_totali == 2120 and s.troncato_per_tetto
    assert not [a for a in s.analizzati if a["nome"].startswith("docs/")]
    assert "analizzati 2000 file su 2120 trovati" in MS.nota_tetto(s)
    for rel in ("../fuori/segreto.py", "/etc/hosts"):
        with pytest.raises(OSError):
            MS.leggi_relativo(duemila, rel)


def test_tetto_dei_byte_letti_in_tutto(tmp_path, libreria, monkeypatch):
    monkeypatch.setattr(MS, "MAX_BYTE_TOTALI", 10 * 1000)
    _scrivi(tmp_path, {f"m{i:02}.py": "x = 1\n" * 166 for i in range(20)})               # ~1 KB ciascuno
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert s.letti == 10 and s.byte_letti <= 10 * 1000 and s.troncato_per_tetto
    assert sum(x["motivo"].startswith("oltre il tetto di") for x in s.saltati) == 10
    assert "analizzati 10 file su 20 trovati" in MS.nota_tetto(s)


def test_rapporto_dello_scanner_con_nota_e_conteggi(duemila, libreria):
    eventi = list(SC.esegui(None, "m", f"PATH: {duemila}", {"analisi": "solo_regole"}, libreria))
    fine = eventi[-1]
    artefatti = {a["nome"]: a["contenuto"] for a in fine["artefatti"]}
    dati = json.loads(artefatti["risultati_vuln_scan.json"])
    assert dati["input"]["trovati_totali"] == 2120 and dati["input"]["letti"] == 2000
    assert dati["input"]["troncato_per_tetto"] is True
    nota = "analizzati 2000 file su 2120 trovati"
    assert nota in artefatti["report_vuln_scan.md"] and "PATH:" in artefatti["report_vuln_scan.md"]
    assert any(nota in a for a in fine["avvisi"])
    assert "al massimo 2000 file" in artefatti["report_vuln_scan.md"]
    testo = next(e["testo"] for e in eventi if e["tipo"] == "testo")
    assert "2000 file analizzati su 2120 trovati" in testo


def test_la_nota_del_manifest_dello_scanner_dice_il_tetto_vero():
    testo = (Path(MS.__file__).with_name("manifest.json")).read_text(encoding="utf-8")
    assert f"al massimo {MS.MAX_FILE} file" in testo and "100 file" not in testo
