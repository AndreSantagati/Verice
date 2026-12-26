"""Grafo dei fatti di sicurezza (`vestiti/_sicurezza/`): SQLite, adattatori dei motori, correlatore,
verifica anti-invenzione e integrazione nel Vulnerability Scanner.

Tutto offline e senza bandit, semgrep o trivy installati: le uscite JSON sono ricalcate su quelle vere
di bandit 1.9.4, semgrep 1.189.0 e trivy 0.77.0; `subprocess.run` e il modello sono funzioni finte."""
import ast
import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice import vestiti as V
from verice.server import crea_app
from verice.vestiti._sicurezza import adattatori_motori as AM
from verice.vestiti._sicurezza import correlatore as CO
from verice.vestiti._sicurezza import grafo_fatti as GF
from verice.vestiti.vuln_scanner import motore_scan as MS
from verice.vestiti.vuln_scanner import plugin as plugin_scanner
from verice.vestiti.vuln_scanner import scanner as SC

OLLAMA = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen2.5-coder:7b"],
                       {"qwen2.5-coder:7b": int(4.7 * 2 ** 30)})
GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AWS = "AKIA" + "FINTOFINTOFINTO1"
PAROLA = "ciao-segreta"                      # una password qualunque: nessun prefisso riconoscibile
CORTA = "pippo"                              # sotto i 6 caratteri della regola generica
SEGRETI = (GITHUB, AWS, PAROLA, CORTA)

APP = f"""import subprocess, pickle, yaml
from flask import Flask
app = Flask(__name__)
DB_PASS = "{PAROLA}"
def g(dato, cur):
    eval(dato)
    subprocess.run(
        dato,
        shell=True)
    cur.execute(f"SELECT * FROM u WHERE n = '{{dato}}'")
    pickle.loads(dato)
TOKEN = "{GITHUB}"
app.run(host="0.0.0.0", port=5000, debug=True)
"""


def _bandit(filename="src/app.py") -> dict:
    def r(test_id, nome, cwe, riga, intervallo, testo, sev, codice):
        return {"code": codice, "col_offset": 4, "filename": filename, "issue_confidence": "HIGH",
                "issue_cwe": {"id": cwe, "link": f"https://cwe.mitre.org/data/definitions/{cwe}.html"},
                "issue_severity": sev, "issue_text": testo, "line_number": riga, "line_range": intervallo,
                "test_id": test_id, "test_name": nome}
    return {"errors": [], "generated_at": "2026-12-17T08:46:00Z", "metrics": {}, "results": [
        r("B105", "hardcoded_password_string", 259, 4, [4], f"Possible hardcoded password: '{PAROLA}'", "LOW",
          f'3 app = Flask(__name__)\n4 DB_PASS = "{PAROLA}"\n5 def g(dato, cur):\n'),
        r("B307", "blacklist", 78, 6, [6], "Use of possibly insecure function - consider using safer ast.literal_eval.",
          "MEDIUM", "5 def g(dato, cur):\n6     eval(dato)\n7     subprocess.run(\n"),
        r("B602", "subprocess_popen_with_shell_equals_true", 78, 9, [7, 8, 9],
          "subprocess call with shell=True identified, security issue.", "HIGH",
          "8         dato,\n9         shell=True)\n10     cur.execute()\n")]}


def _semgrep(path="src/app.py") -> dict:
    return {"version": "1.189.0", "errors": [], "paths": {"scanned": [path]}, "results": [
        {"check_id": "home.utente.progetto.py-eval", "path": path, "start": {"line": 6, "col": 5}, "end": {"line": 6, "col": 15},
         "extra": {"message": "eval su dato", "metadata": {"cwe": ["CWE-95: Eval Injection"]}, "severity": "ERROR",
                   "lines": "requires login", "fingerprint": "requires login"}}]}


def _trivy() -> dict:
    return {"SchemaVersion": 2, "ArtifactName": ".", "ArtifactType": "filesystem", "Results": [
        {"Target": "requirements.txt", "Class": "lang-pkgs", "Type": "pip", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2023-30861", "PkgName": "flask", "InstalledVersion": "0.12",
             "FixedVersion": "2.3.2, 2.2.5", "Severity": "HIGH", "Title": "flask: Possible disclosure of session cookie",
             "CweIDs": ["CWE-539"]},
            {"VulnerabilityID": "CVE-2020-14343", "PkgName": "pyyaml", "InstalledVersion": "5.1", "FixedVersion": "5.4",
             "Severity": "CRITICAL", "Title": "PyYAML: incomplete fix"}]},
        {"Target": "Dockerfile", "Class": "config", "Type": "dockerfile", "Misconfigurations": [
            {"Type": "Dockerfile Security Check", "ID": "DS-0002", "Title": "Image user should not be 'root'",
             "Message": "Last USER command in Dockerfile should not be 'root'", "Resolution": "Add 'USER <non root user name>'",
             "Severity": "HIGH", "Status": "FAIL", "CauseMetadata": {"StartLine": 2, "EndLine": 2}},
            {"ID": "DS-0026", "Title": "No HEALTHCHECK defined", "Severity": "LOW", "Status": "PASS", "CauseMetadata": {}}]}]}


NMAP_OUT = """Starting Nmap 7.94 ( https://nmap.org )
Nmap scan report for app.esempio.local (10.0.0.5)
PORT     STATE  SERVICE VERSION
22/tcp   open   ssh     OpenSSH 8.9p1
5000/tcp open   http    Werkzeug httpd 0.16.0 (Python 3.8)
3306/tcp closed mysql
"""


@pytest.fixture(scope="module")
def libreria():
    return MS.Libreria(MS.carica_regole())


@pytest.fixture
def grafo():
    with GF.GrafoFatti() as g:
        yield g


@pytest.fixture
def progetto(tmp_path):
    base = tmp_path / "progetto"
    (base / "src").mkdir(parents=True)
    (base / "src" / "app.py").write_text(APP, encoding="utf-8")
    (base / "requirements.txt").write_text("flask==0.12\npyyaml==5.1\n", encoding="utf-8")
    (base / "Dockerfile").write_text("FROM python:3.12\nUSER root\n", encoding="utf-8")
    return base


def _rilievi_nativi(libreria, testo=APP, nome="src/app.py"):
    s = MS.Scansione()
    trovati = MS.analizza_elemento(MS.Elemento(Path(nome).name, testo, "file", nome), libreria, "auto", s)
    return AM.da_finding(MS.deduplica(trovati)) + AM.importazioni(s.importati)


def _popola(grafo, libreria, *, nmap=NMAP_OUT, trivy=True, bandit=True, semgrep=False):
    sid = grafo.apri_scansione("prova")
    r = _rilievi_nativi(libreria)
    if bandit:
        r += AM.da_bandit_json(_bandit())
    if semgrep:
        r += AM.da_semgrep_json(_semgrep())
    if trivy:
        r += AM.da_trivy_json(_trivy())
    if nmap:
        r += AM.da_nmap(nmap)
    grafo.registra(sid, r)
    grafo.numera(sid)
    CO.correla(grafo, sid)
    return sid


def _trova(fatti, **kw):
    return [f for f in fatti if all(f[k] == v for k, v in kw.items())]


# ── 1. SQLite e deduplica fra motori ─────────────────────────────────────────

def test_schema_con_le_tabelle_e_i_vincoli(grafo):
    tabelle = {r[0] for r in grafo.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"scansioni", "asset", "fatti", "ricevute", "relazioni"} <= tabelle
    for tabella, colonne in {
            "scansioni": {"id", "timestamp", "target_hash", "motori_usati_json", "stato"},
            "asset": {"id", "scansione_id", "tipo", "chiave_canonica", "metadati_json"},
            "fatti": {"id", "scansione_id", "asset_id", "origine", "motore", "regola_id", "cwe", "cve", "severita",
                      "titolo", "stato_verifica", "fingerprint", "multi_motore"},
            "ricevute": {"id", "fatto_id", "tipo", "percorso_o_sorgente", "riga_inizio", "riga_fine",
                         "estratto_mascherato", "sha256_estratto"},
            "relazioni": {"id", "scansione_id", "sorgente_id", "destinazione_id", "tipo_arco"}}.items():
        assert colonne <= {r[1] for r in grafo.db.execute(f"PRAGMA table_info({tabella})")}, tabella
    sid = grafo.apri_scansione("x")
    with pytest.raises(sqlite3.IntegrityError):
        grafo.db.execute("INSERT INTO asset (scansione_id, tipo, chiave_canonica) VALUES (?, 'inventato', 'x')", (sid,))
    with pytest.raises(sqlite3.IntegrityError):
        grafo.db.execute("INSERT INTO asset (scansione_id, tipo, chiave_canonica) VALUES (999, 'file', 'x')")


def test_stesso_bug_da_nativo_e_bandit_un_fatto_due_ricevute(grafo, libreria):
    sid = _popola(grafo, libreria, trivy=False, nmap="")
    shell = _trova(grafo.fatti(sid), regola_id="py_subprocess_shell")
    assert len(shell) == 1 and shell[0]["multi_motore"] is True and shell[0]["confidenza"] == "alta"
    assert shell[0]["stato_verifica"] == "verificato" and shell[0]["motori"] == ["verice", "bandit"]
    ricevute = shell[0]["ricevute"]
    # bandit segnala la riga 9 di un'istruzione che occupa le righe 7-9: la finestra le riunisce
    assert [(r["motore"], r["riga_inizio"], r["riga_fine"]) for r in ricevute] == [("verice", 7, 7), ("bandit", 7, 9)]
    # B307 dichiara CWE-78 per eval, la regola nativa CWE-95: è lo stesso problema sulla stessa riga
    ev = _trova(grafo.fatti(sid), regola_id="py_eval_exec")
    assert len(ev) == 1 and ev[0]["multi_motore"] and ev[0]["cwe"] == "CWE-95"
    assert not _trova(grafo.fatti(sid), regola_id="bandit_b602")


def test_tre_motori_sullo_stesso_punto(grafo, libreria):
    sid = _popola(grafo, libreria, semgrep=True, trivy=False, nmap="")
    ev = _trova(grafo.fatti(sid), regola_id="py_eval_exec")
    assert len(ev) == 1 and ev[0]["motori"] == ["verice", "bandit", "semgrep"] and len(ev[0]["ricevute"]) == 3


def test_la_deduplica_non_nasconde_problemi_distinti(grafo, libreria):
    """Tre query vicine trovate dallo stesso motore restano tre fatti; CWE diverse sulla stessa riga anche."""
    testo = "def f(c, x):\n" + "".join(f"    c.execute('SELECT {i}' + x)\n" for i in range(3)) + "    eval(x); import os; os.system(x)\n"
    sid = grafo.apri_scansione("x")
    r = _rilievi_nativi(libreria, testo, "q.py")
    b = _bandit("q.py")
    b["results"] = [dict(b["results"][1], test_id="B608", issue_cwe={"id": 89}, line_number=3, line_range=[3])]
    grafo.registra(sid, r + AM.da_bandit_json(b))
    sql = _trova(grafo.fatti(sid), regola_id="py_sql_costruita")
    assert [f["riga"] for f in sql] == [2, 3, 4] and [f["multi_motore"] for f in sql] == [False, True, False]
    assert {f["regola_id"] for f in grafo.fatti(sid)} == {"py_sql_costruita", "py_eval_exec", "py_os_system"}


def test_rilievo_ripetuto_dallo_stesso_motore_non_si_duplica(grafo):
    sid = grafo.apri_scansione("x")
    grafo.registra(sid, AM.da_bandit_json(_bandit()) + AM.da_bandit_json(_bandit("./src/app.py")))
    fatti = grafo.fatti(sid)
    assert len(fatti) == 3 and all(len(f["ricevute"]) == 1 and not f["multi_motore"] for f in fatti)


def test_esito_indipendente_dall_ordine_e_fingerprint_unici(libreria):
    r = _rilievi_nativi(libreria) + AM.da_bandit_json(_bandit()) + AM.da_semgrep_json(_semgrep()) + AM.da_trivy_json(_trivy())
    esiti = []
    for ordine in (r, list(reversed(r))):
        with GF.GrafoFatti() as g:
            sid = g.apri_scansione("x")
            g.registra(sid, ordine)
            g.numera(sid)
            CO.correla(g, sid)
            d = g.esporta(sid)
        d["scansione"].pop("timestamp")
        esiti.append(json.dumps(d, sort_keys=True))
        impronte = [f["fingerprint"] for f in d["fatti"]]
        assert len(set(impronte)) == len(impronte)
    assert esiti[0] == esiti[1]


def test_grafo_persistente_su_file_e_scansioni_separate(tmp_path, libreria):
    percorso = tmp_path / "dati" / "grafo.sqlite"
    with GF.GrafoFatti(percorso) as g:
        primo = _popola(g, libreria)
        n = len(g.fatti(primo))
    if os.name == "posix":
        assert percorso.stat().st_mode & 0o077 == 0             # solo l'utente
    with GF.GrafoFatti(percorso) as g:
        secondo = _popola(g, libreria, trivy=False)
        assert secondo != primo and len(g.fatti(primo)) == n and len(g.fatti(secondo)) < n


def test_asset_e_relazioni_da_trivy_nmap_e_import(grafo, libreria):
    sid = _popola(grafo, libreria)
    asset = {(a["tipo"], a["chiave"]) for a in grafo.asset(sid)}
    assert {("file", "src/app.py"), ("dipendenza", "flask@0.12"), ("host", "app.esempio.local (10.0.0.5)"),
            ("porta", "app.esempio.local (10.0.0.5):5000/tcp")} <= asset
    assert any(t == "servizio" and "Werkzeug" in c for t, c in asset)
    assert not any("3306" in c for _, c in asset)                                # porta chiusa: non esposta
    archi = {(r["sorgente"], r["arco"], r["destinazione"]) for r in grafo.relazioni(sid)}
    assert ("requirements.txt", "usa_dipendenza", "flask@0.12") in archi
    assert ("src/app.py", "usa_dipendenza", "flask@0.12") in archi                # dall'import nel codice
    assert ("src/app.py", "usa_dipendenza", "pyyaml@5.1") in archi                # «import yaml» è PyYAML
    assert any(a == "espone_servizio" and "5000/tcp" in d for _, a, d in archi)


# ── 2. segreti ───────────────────────────────────────────────────────────────

def _tutto_il_db(grafo) -> str:
    return "\n".join(grafo.db.iterdump())


def test_nessun_segreto_in_sqlite_ne_nell_esportazione(grafo, libreria):
    sid = _popola(grafo, libreria, semgrep=True)
    for dove in (_tutto_il_db(grafo), json.dumps(grafo.esporta(sid), ensure_ascii=False),
                 json.dumps(CO.esporta_digest_per_llm(grafo, sid), ensure_ascii=False)):
        assert not [s for s in SEGRETI if s in dove]
    assert any("[nascosto]" in r["estratto"] for f in grafo.fatti(sid) for r in f["ricevute"])


@pytest.mark.parametrize("estratto,classe", [
    (f'DB_PASS = "{PAROLA}"', "CWE-798"), (f"x = '{CORTA}'", "CWE-259"), (f"DB_PASS={CORTA}", "CWE-798"),
    (f'a = 1\nAPI_KEY={PAROLA}\nb = 2', "CWE-200"),                # la regola .env vale su ogni riga, non solo la prima
    (f"Authorization: Bearer {PAROLA}{PAROLA}", "CWE-200"), (f"Set-Cookie: sid={PAROLA}; Secure", "CWE-614"),
    (f"db = 'postgres://u:{PAROLA}@h/x'", "CWE-89"), (f"k = {AWS}", "CWE-200"), (f"LOGIN {CORTA}", "CWE-798")])
def test_la_ricevuta_si_maschera_dentro_il_grafo_chiunque_la_scriva(grafo, estratto, classe):
    sid = grafo.apri_scansione("x")
    grafo.registra(sid, [GF.Rilievo("file", "a.py", "bandit", "r", f"titolo {GITHUB}", "alta", classe, classe=classe,
                                    riga=1, estratto=estratto, metadati={"nota": f"token {GITHUB}"})])
    ricevuta = grafo.fatti(sid)[0]["ricevute"][0]
    assert not [s for s in SEGRETI if s in _tutto_il_db(grafo)], ricevuta
    # l'impronta è del testo mascherato: quella dell'originale permetterebbe di indovinare il segreto
    assert ricevuta["sha256"] == hashlib.sha256(ricevuta["estratto"].encode()).hexdigest()


def test_il_titolo_di_bandit_non_porta_la_password_nel_rapporto(libreria):
    """B105 scrive la password nel testo del problema («Possible hardcoded password: 'x'»)."""
    b = _bandit()
    b["results"][0]["issue_text"] = f"Possible hardcoded password: '{CORTA}'"
    s = MS.scansiona(json.dumps(b), "auto", libreria)
    assert s.strumenti == ["bandit"] and not [x for x in SEGRETI if x in json.dumps(s.finding)]
    righe = {f["regola"]: f["estratto"] for f in s.finding}
    assert righe["bandit_b307"] == "eval(dato)"                  # la riga segnalata, non la prima del contesto


# ── 3. guardrail dei comandi ─────────────────────────────────────────────────

class Comandi:
    """subprocess.run finto: registra argv e opzioni, risponde per nome del motore."""

    def __init__(self, risposte=None, errore=None):
        self.risposte, self.errore, self.chiamate = risposte or {}, errore, []

    def __call__(self, argv, **kw):
        self.chiamate.append((list(argv), kw))
        nome = Path(argv[0]).name
        if "--version" in argv:
            return subprocess.CompletedProcess(argv, 0, f"{nome} 1.2.3\n", "")
        if self.errore:
            raise self.errore
        codice, fuori, err = self.risposte.get(nome, (0, "{}", ""))
        return subprocess.CompletedProcess(argv, codice, fuori, err)

    def di(self, nome):
        return next(a for a, _ in self.chiamate if Path(a[0]).name == nome and "--version" not in a)


@pytest.fixture
def comandi(monkeypatch):
    def fai(presenti=("bandit", "semgrep", "trivy"), **kw):
        c = Comandi(**kw)
        monkeypatch.setattr(AM.subprocess, "run", c)
        monkeypatch.setattr(AM.shutil, "which", lambda n, *a, **k: f"/opt/motori/{n}" if n in presenti else None)
        return c
    return fai


@pytest.mark.parametrize("argv", [
    "bandit -r .", ["bash", "-c", "ls"], ["/tmp/bandit", "-r", "."], ["nmap", "10.0.0.5"], [], ["bandit", 3], ("bandit", "."),
    ["bandit", "--ini", "b.ini", "-r", ".\n"], ["bandit", "--ini", "b.ini", "-r", ".; rm -rf x"],
    ["bandit", "--ini", "b.ini", "-r", "$(id)"], ["bandit", "--ini", "b.ini", "-r", "a|b"],
    ["bandit", "--ini", "b.ini", "-r", "../fuori"], ["bandit", "--ini", "b.ini", "-r", "/etc"],
    ["bandit", "--ini", "b.ini", "-r", ".", "-o", "x.json"], ["bandit", "-r", "."],           # .bandit del progetto
    ["semgrep", "scan", "--autofix", "."], ["semgrep", "scan", "--config", "auto", "."],
    ["semgrep", "scan", "--config", "p/python", "."], ["semgrep", "scan", "--config=https://x.example/r.yml", "."],
    ["semgrep", "scan", "--metrics=on", "."], ["semgrep", "login"],
    ["trivy", "image", "nginx"], ["trivy", "fs", "--server", "http://x.example", "."], ["trivy", "fs", "--output", "x", "."],
    ["trivy", "fs", "--offline-scan=false", "."], ["trivy", "fs", "--skip-db-update=false", "."], ["trivy", "server"]])
def test_il_guardrail_rifiuta(argv, comandi, tmp_path):
    c = comandi()
    (tmp_path / "b.ini").write_text("[bandit]\n", encoding="utf-8")
    with pytest.raises(AM.ErroreComando):
        AM.esegui_comando_sicuro(argv, tmp_path, 10)
    assert c.chiamate == []


def test_il_guardrail_non_accetta_shell_ed_esegue_senza(comandi, tmp_path):
    c = comandi()
    with pytest.raises(TypeError):
        AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10, shell=True)
    esito = AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10)
    (argv, kw), = c.chiamate
    assert esito.stato == "ok" and argv[0] == "/opt/motori/trivy"
    assert kw["shell"] is False and kw["capture_output"] and kw["text"] and kw["timeout"] == 10
    assert kw["stdin"] == subprocess.DEVNULL


def test_nessuna_shell_nei_sorgenti():
    for f in Path(AM.__file__).parent.glob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.keyword) and n.arg == "shell":
                assert isinstance(n.value, ast.Constant) and n.value.value is False, f.name


def test_flag_offline_forzati_anche_se_chi_chiama_li_dimentica(comandi, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIVY_SERVER", "http://fuori.example")
    monkeypatch.setenv("SEMGREP_APP_TOKEN", "finto")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "finto")
    c = comandi()
    AM.esegui_comando_sicuro(["trivy", "fs", "--format", "json", "."], tmp_path, 10)
    AM.esegui_comando_sicuro(["semgrep", "scan", "--json", "."], tmp_path, 10)
    trivy, semgrep = c.di("trivy"), c.di("semgrep")
    assert trivy[1] == "fs" and {"--offline-scan", "--skip-db-update", "--skip-java-db-update"} <= set(trivy)
    assert semgrep[1] == "scan" and {"--metrics=off", "--no-git-ignore", "--disable-version-check"} <= set(semgrep)
    for _, kw in c.chiamate:
        env = kw["env"]
        assert not {"TRIVY_SERVER", "SEMGREP_APP_TOKEN", "AWS_SECRET_ACCESS_KEY"} & set(env)
        # ogni tentativo di uscire in HTTP finisce su una porta locale chiusa
        assert env["HTTPS_PROXY"].startswith("http://127.0.0.1:") and env["NO_PROXY"] == ""


def test_configurazioni_ostili_del_progetto(comandi, tmp_path):
    """Un trivy.yaml nella cartella corrente cambierebbe le opzioni di trivy (file scritti, server)."""
    c = comandi()
    (tmp_path / "trivy.yaml").write_text("output: x\n", encoding="utf-8")
    with pytest.raises(AM.ErroreComando, match="trivy.yaml"):
        AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10)
    AM.esegui_motore("trivy", tmp_path)                        # l'adattatore parte da una cartella neutra
    argv, kw = c.chiamate[-1]
    assert "--version" not in argv and Path(kw["cwd"]).resolve() != tmp_path.resolve() and argv[-1] == str(tmp_path.resolve())


def test_eseguibile_piantato_nel_progetto_o_script_batch_non_si_lancia(comandi, tmp_path, monkeypatch):
    c = comandi()
    for trovato in (str(tmp_path / "trivy"), "C:\\motori\\trivy.cmd", "/opt/motori/trivy.BAT"):
        monkeypatch.setattr(AM.shutil, "which", lambda n, *a, _t=trovato, **k: _t)
        with pytest.raises(AM.ErroreComando):
            AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10)
    assert c.chiamate == []


def test_timeout_tool_assente_ed_errori_non_sollevano(comandi, tmp_path):
    comandi(errore=subprocess.TimeoutExpired("trivy", 5))
    assert AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 5).stato == "timeout"
    e = AM.esegui_motore("trivy", tmp_path)
    assert e["stato"] == "timeout" and e["rilievi"] == [] and e["motivo"]
    comandi(errore=PermissionError("no"))
    assert AM.esegui_motore("trivy", tmp_path)["stato"] == "errore"
    comandi(presenti=())
    assert AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 5).stato == "assente"
    assert AM.esegui_motore("trivy", tmp_path)["stato"] == "assente"
    comandi(risposte={"trivy": (1, "", f"FATAL: first run, token {GITHUB}")})
    e = AM.esegui_motore("trivy", tmp_path)
    assert e["stato"] == "errore" and "FATAL" in e["motivo"] and GITHUB not in e["motivo"]
    comandi(risposte={"bandit": (0, "non è json", "")})
    assert AM.esegui_motore("bandit", tmp_path)["stato"] == "errore"


def test_trivy_senza_archivio_controlla_almeno_le_configurazioni(comandi, progetto, monkeypatch):
    """Offline e mai aggiornato, trivy si rifiuta di partire: le configurazioni però non vogliono l'archivio."""
    solo_config = {"Results": _trivy()["Results"][1:]}
    c = comandi()
    c_vero = c.__class__.__call__

    def run(self, argv, **kw):
        esito = c_vero(self, argv, **kw)
        if "vuln,misconfig" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "FATAL\tDB error: --skip-db-update cannot be specified on the first run")
        return subprocess.CompletedProcess(argv, 0, json.dumps(solo_config), "") if "misconfig" in argv else esito
    monkeypatch.setattr(Comandi, "__call__", run)
    e = AM.esegui_motore("trivy", progetto)
    assert e["stato"] == "ok" and [r.regola for r in e["rilievi"]] == ["trivy_ds_0002"]
    assert "archivio" in e["motivo"] and "--download-db-only" in e["motivo"]


def test_database_rotto_a_meta_si_riparte_in_memoria(tmp_path, progetto, comandi, modello, monkeypatch):
    comandi(presenti=())
    vero = GF.GrafoFatti.registra

    def registra(self, *a):
        if self.db.execute("PRAGMA database_list").fetchone()[2]:            # solo quello su file
            raise sqlite3.OperationalError("database or disk is full")
        return vero(self, *a)
    monkeypatch.setattr(GF.GrafoFatti, "registra", registra)
    ev, _, g = _esegui(tmp_path, f"PATH: {progetto}", analisi="solo_regole")
    assert g["fatti"] and g["catene"] and any("memoria" in a for a in ev[-1]["avvisi"])


def test_rileva_motori_locali(comandi):
    c = comandi(presenti=("bandit",))
    r = AM.rileva_motori_locali()
    assert set(r) == {"semgrep", "bandit", "trivy"}
    assert r["bandit"]["disponibile"] and r["bandit"]["versione"] == "1.2.3" and not r["trivy"]["disponibile"]
    assert all(kw["timeout"] <= 15 for _, kw in c.chiamate)
    c.chiamate.clear()
    assert AM.rileva_motori_locali(con_versione=False)["bandit"]["disponibile"] and c.chiamate == []


def test_semgrep_solo_con_regole_locali(comandi, progetto):
    c = comandi(risposte={"semgrep": (0, json.dumps(_semgrep(str(progetto / "src" / "app.py"))), "")})
    e = AM.esegui_motore("semgrep", progetto)
    assert e["stato"] == "saltato" and "regole" in e["motivo"] and c.chiamate == []
    (progetto / ".semgrep.yml").write_text("rules: []\n", encoding="utf-8")
    e = AM.esegui_motore("semgrep", progetto)
    assert e["stato"] == "ok" and str((progetto / ".semgrep.yml").resolve()) in " ".join(c.di("semgrep"))
    r, = e["rilievi"]
    # niente percorso della macchina nel nome della regola, e la riga vera al posto di «requires login»
    assert r.chiave == "src/app.py" and r.regola == "semgrep_py_eval" and "utente" not in json.dumps(r.finding)
    assert r.estratto.strip() == "eval(dato)" and r.tipo_ricevuta == "estratto_file"


def test_rilievi_fuori_dalla_radice_o_nelle_cartelle_saltate_si_scartano(comandi, progetto, tmp_path):
    fuori = tmp_path / "fuori.py"
    fuori.write_text("eval(x)\n", encoding="utf-8")
    b = _bandit(str(progetto / "src" / "app.py"))
    b["results"][0]["filename"], b["results"][1]["filename"] = str(fuori), str(progetto / "node_modules" / "x.py")
    comandi(risposte={"bandit": (0, json.dumps(b), "")})
    e = AM.esegui_motore("bandit", progetto)
    assert e["stato"] == "ok" and [r.chiave for r in e["rilievi"]] == ["src/app.py"]


@pytest.mark.parametrize("testo,attesi,resto", [
    ("MOTORI: tutti\nPATH: /x", ["bandit", "semgrep", "trivy"], "PATH: /x"),
    ("PATH: /x\nMOTORI: bandit, trivy", ["bandit", "trivy"], "PATH: /x"),
    ("MOTORI: nessuno\n/x", [], "/x"), ("PATH: /x", None, "PATH: /x"),
    ("motori: tutti\nauto: 2", None, "motori: tutti\nauto: 2"),                  # uno YAML, non la direttiva
    ("x = 1\ny = 2\nMOTORI: tutti", None, "x = 1\ny = 2\nMOTORI: tutti")])
def test_direttiva_motori(testo, attesi, resto):
    richiesti, pulito, ignoti = AM.leggi_direttiva(testo)
    assert (richiesti, pulito.strip(), ignoti) == (attesi, resto, [])


def test_direttiva_con_motore_sconosciuto():
    assert AM.leggi_direttiva("MOTORI: bandit, nikto\n/x") == (["bandit"], "/x", ["nikto"])


@pytest.mark.parametrize("lettore", [AM.da_bandit_json, AM.da_semgrep_json, AM.da_trivy_json])
@pytest.mark.parametrize("guasto", ["", "{", "[]", "null", '{"results": 3, "Results": 3}', '{"results": [1, null, {}]}',
                                    '{"Results": [null, {"Vulnerabilities": [1], "Misconfigurations": ["x"]}]}',
                                    '{"results": [{"line_number": "x", "start": 3, "extra": [], "issue_cwe": "78", "line_range": "ab"}]}'])
def test_report_guasti_non_sollevano(lettore, guasto):
    assert isinstance(lettore(guasto), list)


def test_http_incollato_diventa_endpoint_senza_valori_dei_cookie(grafo):
    sid = grafo.apri_scansione("x")
    grafo.registra(sid, AM.da_http(f"GET /login HTTP/1.1\n\nHTTP/1.1 200 OK\nServer: nginx/1.18.0\nSet-Cookie: sid={PAROLA}\n"))
    assert any(a["tipo"] == "endpoint" and "/login" in a["chiave"] for a in grafo.asset(sid))
    assert any(f["cwe"] == "CWE-614" for f in grafo.fatti(sid)) and PAROLA not in _tutto_il_db(grafo)


# ── 4. correlatore ───────────────────────────────────────────────────────────

def test_catena_servizio_dipendenza_codice(grafo, libreria):
    sid = _popola(grafo, libreria)
    catene = grafo.catene(sid)
    c1 = catene[0]
    assert c1["id"] == "C1" and c1["tipo"] == "esposizione"
    fatti = {f["id"]: f for f in grafo.fatti(sid)}
    membri = [fatti[i] for i in c1["fatti"]]
    assert {"porta", "dipendenza", "file"} == {m["asset_tipo"] for m in membri}
    assert any(m["cve"] for m in membri) and "5000/tcp" in membri[0]["asset"]
    assert all(m["ricevute"] for m in membri)                                    # ogni anello ha un'ancora
    # la porta 5000 è scritta in app.run(port=5000) e app.py importa flask: legami osservati, non supposti
    assert c1["certezza"] == "verificabile" and {p["legame"] for p in c1["passi"]} <= {"porta_nel_codice", "importazione"}
    assert all(p["da"] in fatti and p["a"] in fatti and p["motivo"] for p in c1["passi"])
    assert c1["severita"] == min((m["severita"] for m in membri), key=MS.ORDINE_SEVERITA.get)
    assert any(r["arco"] == "amplifica_rischio" for r in grafo.relazioni(sid))


def test_senza_un_legame_osservato_la_catena_e_dichiarata_ipotesi(grafo, libreria):
    sid = _popola(grafo, libreria, nmap=NMAP_OUT.replace("5000/tcp", "8443/tcp"))
    c = next(c for c in grafo.catene(sid) if c["tipo"] == "esposizione")
    assert c["certezza"] == "ipotesi" and any(p["legame"] == "stesso_materiale" for p in c["passi"])


def test_un_servizio_senza_relazione_non_genera_catene(grafo, libreria):
    solo_ssh = "\n".join(r for r in NMAP_OUT.splitlines() if "5000" not in r)
    sid = _popola(grafo, libreria, nmap=solo_ssh)
    assert not [c for c in grafo.catene(sid) if c["tipo"] == "esposizione"]


def test_prodotto_del_servizio_uguale_alla_dipendenza(grafo):
    t = _trivy()
    t["Results"][0]["Vulnerabilities"][0].update(PkgName="Werkzeug", InstalledVersion="0.16.0")
    sid = grafo.apri_scansione("x")
    grafo.registra(sid, AM.da_trivy_json(t) + AM.da_nmap(NMAP_OUT))
    grafo.numera(sid)
    c = CO.correla(grafo, sid)[0]
    assert c["certezza"] == "verificabile" and c["passi"][0]["legame"] == "stesso_prodotto"


def test_cluster_e_conferma_incrociata(grafo, libreria):
    sid = _popola(grafo, libreria, trivy=False, nmap="")
    per_tipo = {c["tipo"]: c for c in grafo.catene(sid)}
    fatti = {f["id"]: f for f in grafo.fatti(sid)}
    cluster = per_tipo["cluster"]
    assert {fatti[i]["asset"] for i in cluster["fatti"]} == {"src/app.py"}
    assert {"CWE-798"} < {fatti[i]["classe"] for i in cluster["fatti"]}         # segreto + input non validato
    assert all(fatti[i]["multi_motore"] for i in per_tipo["conferma"]["fatti"])


def test_grafo_vuoto(grafo):
    sid = grafo.apri_scansione("x")
    grafo.numera(sid)
    assert CO.correla(grafo, sid) == []
    d = CO.esporta_digest_per_llm(grafo, sid)
    assert d["id_fatti_validi"] == [] and d["id_catene_validi"] == []


# ── 5. digest e verifica anti-invenzione ─────────────────────────────────────

def test_digest_compatto_e_chiuso(grafo, libreria):
    sid = _popola(grafo, libreria)
    grafo.registra(sid, [GF.Rilievo("file", "src/app.py", "modello", "idea", "Proposta del modello", "critica", "CWE-352",
                                    riga=1, estratto="x", origine="proposto_llm")])
    grafo.numera(sid)
    d = CO.esporta_digest_per_llm(grafo, sid)
    assert [f["id"] for f in d["fatti"]] == d["id_fatti_validi"] and d["id_fatti_validi"][0] == "F1"
    assert [c["id"] for c in d["catene"]] == d["id_catene_validi"] and "C1" in d["id_catene_validi"]
    assert all(f["origine"] in ("osservato", "calcolato") and f["dove"] for f in d["fatti"])
    assert "Proposta del modello" not in json.dumps(d, ensure_ascii=False)
    assert "src/app.py" in d["asset_validi"] and "flask@0.12" in d["asset_validi"]
    testo = CO.testo_digest(d)
    assert "F1" in testo and "C1" in testo and "src/app.py:6" in testo


def test_digest_dentro_il_budget_e_coerente_anche_con_molti_fatti(grafo):
    sid = grafo.apri_scansione("x")
    grafo.registra(sid, [GF.Rilievo("file", f"m{i:03}.py", "verice", "py_eval_exec", "eval " * 20, "alta", "CWE-95", riga=i + 1,
                                    estratto="eval(x) " * 25) for i in range(300)])
    grafo.numera(sid)
    CO.correla(grafo, sid)
    d = CO.esporta_digest_per_llm(grafo, sid)
    assert len(CO.testo_digest(d)) <= CO.MAX_CARATTERI_DIGEST and 5 <= len(d["fatti"]) < 300
    assert d["omessi"]["fatti"] == 300 - len(d["fatti"])
    assert all(set(c["fatti"]) <= set(d["id_fatti_validi"]) for c in d["catene"])


@pytest.fixture
def digest(grafo, libreria):
    return CO.esporta_digest_per_llm(grafo, _popola(grafo, libreria))


@pytest.mark.parametrize("testo,tipo,riferimento", [
    ("F1 è sfruttabile con CVE-2099-9999.", "cve", "CVE-2099-9999"), ("Vedi F99 subito.", "id", "F99"),
    ("La catena C42 è grave, come F1.", "id", "C42"), ("F1: anche 31337/tcp è aperta.", "porta", "31337"),
    ("F1 sulla porta 8081.", "porta", "8081"), ("F1; chiudi le porte 22, 5000 e 9999.", "porta", "9999"),
    ("F1 in src/pagamenti.py.", "file", "src/pagamenti.py"), ("F1 su 10.0.0.5:4444", "porta", "4444")])
def test_verifica_cattura_le_invenzioni(digest, testo, tipo, riferimento):
    v = CO.verifica_sintesi_contro_grafo(testo, digest)
    assert not v["promossa"] and [(x["tipo"], x["riferimento"]) for x in v["non_supportati"]] == [(tipo, riferimento)]
    assert f"{riferimento} [non supportato" in CO.annota(testo, v) or tipo == "porta"


@pytest.mark.parametrize("testo", [
    "F1 e F2 vanno corretti prima di C1.", "F1: CVE-2023-30861 in flask, aggiorna a 2.3.2.",
    "F1 in app.py:6 (src/app.py) è raggiungibile sulla porta 5000, cioè 5000/tcp; la 22/tcp è SSH.",
    "F1: usa ast.literal_eval invece di eval; con Node.js o request.json() il rischio è lo stesso.",
    {"sintesi": "Tutto parte da F1", "priorita": [{"id": "C1", "perche": "espone F2", "azione": "chiudi 5000/tcp"}]}])
def test_verifica_promuove_un_testo_ancorato(digest, testo):
    v = CO.verifica_sintesi_contro_grafo(testo, digest)
    assert v["promossa"] and v["non_supportati"] == [], v


def test_verifica_senza_ancore_non_promuove(digest):
    v = CO.verifica_sintesi_contro_grafo("Il codice sembra insicuro.", digest)
    assert v["non_supportati"] == [] and not v["promossa"] and v["motivo"]


# ── 6. dal vestito vuln_scanner ──────────────────────────────────────────────

class Modello:
    """Risponde alla revisione (lista JSON) e alla sintesi (digest): la seconda cita riferimenti inventati."""

    def __init__(self, sintesi=None, errore_sintesi=None):
        self.sintesi, self.errore_sintesi, self.revisioni, self.richieste_sintesi = sintesi, errore_sintesi, 0, []

    def __call__(self, motore, modello, messaggi, **kw):
        if "revisioni" in (kw.get("schema") or {}).get("properties", {}):
            self.revisioni += 1
            rev = [{"id": v["id"], "che_cosa_e": "codice_eseguito", "stato": "confermato", "impatto": "Esegue comandi.",
                    "fix_proposta": "Togli eval."} for v in json.loads(messaggi[1]["content"][3:-3])]
            return json.dumps({"revisioni": rev}), {"motivo": "stop"}
        self.richieste_sintesi.append({"messaggi": messaggi, **kw})
        if self.errore_sintesi:
            raise self.errore_sintesi
        return json.dumps(self.sintesi), {"motivo": "stop"}


@pytest.fixture
def modello(monkeypatch):
    def fai(**kw):
        kw.setdefault("sintesi", {"sintesi": "F1 è il problema principale.",
                                  "priorita": [{"id": "F1", "perche": "Esegue codice.", "azione": "Togli eval."}]})
        m = Modello(**kw)
        monkeypatch.setattr(SC, "chat_completa", m)
        return m
    return fai


def _contesto(testo, **opzioni):
    return SimpleNamespace(conversazione="a" * 32, testo=testo, motore=OLLAMA, modello="qwen2.5-coder:7b", num_ctx=16384,
                           opzioni=opzioni, annullamento=None)


def _esegui(tmp_path, testo, **opzioni):
    v = plugin_scanner.inizializza(V.AmbienteApp(tmp_path / "dati", None))
    ev = list(v.esegui(_contesto(testo, **opzioni)))
    assert ev[-1]["tipo"] == "fine", ev[-1]
    file = {a["nome"]: a["contenuto"] for a in ev[-1]["artefatti"]}
    return ev, file, json.loads(file["grafo_sicurezza.json"])


@pytest.mark.parametrize("analisi", ["solo_regole", "con_ia"])
def test_scanner_produce_il_grafo_accanto_ai_report(tmp_path, progetto, comandi, modello, analisi):
    c, m = comandi(presenti=()), modello()
    (progetto / "bandit.json").write_text(json.dumps(_bandit()), encoding="utf-8")        # report già presente
    ev, file, g = _esegui(tmp_path, f"PATH: {progetto}", analisi=analisi)
    assert list(file) == ["report_vuln_scan.md", "risultati_vuln_scan.json", "grafo_sicurezza.json"] and c.chiamate == []
    ris = json.loads(file["risultati_vuln_scan.json"])
    assert {"asset", "fatti", "ricevute", "catene", "motori", "relazioni"} <= set(g) and g["scansione"]["stato"] == "completa"
    # gli stessi id nel rapporto e nel grafo, un problema per fatto
    assert [f["id"] for f in ris["finding"]] == [f["id"] for f in g["fatti"]]
    shell = [f for f in ris["finding"] if f["regola"] == "py_subprocess_shell"]
    assert len(shell) == 1 and shell[0]["multi_motore"] and shell[0]["motori"] == ["verice", "bandit"]
    impronte = {r["id"]: r for r in g["ricevute"]}
    for f in g["fatti"]:
        assert f["ricevute"] and all(len(impronte[r]["sha256"]) == 64 for r in f["ricevute"])
    stati = {x["nome"]: x["stato"] for x in g["motori"]}
    assert stati == {"verice": "ok", "bandit": "assente", "semgrep": "assente", "trivy": "assente"}
    chat = ev[-2]["testo"]
    assert "semgrep" in chat and "## Grafo dei fatti" in file["report_vuln_scan.md"]
    for dove in (*file.values(), chat):
        assert not [s for s in (GITHUB, PAROLA) if s in dove]
    assert (m.revisioni > 0, len(m.richieste_sintesi)) == ((True, 1) if analisi == "con_ia" else (False, 0))
    stati = [e for e in ev if e["tipo"] == "stato"]
    assert [e["passo"] for e in stati] == list(range(1, len(stati) + 1)) and stati[-1]["passi"] == len(stati)
    # il database resta accanto agli artefatti della conversazione, e sparisce con lei
    db = tmp_path / "dati" / "artefatti" / ("a" * 32) / "grafo_fatti.sqlite"
    assert db.is_file() and not [s for s in (GITHUB, PAROLA) if s.encode() in db.read_bytes()]
    # sola lettura: il progetto non cambia
    assert sorted(p.name for p in progetto.iterdir()) == ["Dockerfile", "bandit.json", "requirements.txt", "src"]


def test_la_sintesi_riceve_solo_il_digest_e_le_invenzioni_si_annotano(tmp_path, progetto, comandi, modello):
    comandi(presenti=())
    m = modello(sintesi={"sintesi": "F1 si sfrutta con CVE-2099-9999 sulla porta 31337.",
                         "priorita": [{"id": "F99", "perche": "inventato", "azione": "niente"},
                                      {"id": "F1", "perche": "vero", "azione": "togli eval"}]})
    ev, file, g = _esegui(tmp_path, f"PATH: {progetto}", analisi="con_ia")
    assert len(m.richieste_sintesi) == 2                                         # tentativo 1 + 1 retry mirato (Fase 2)
    r = m.richieste_sintesi[0]
    ids = {f["id"] for f in g["fatti"]} | {c["id"] for c in g["catene"]}
    schema = r.get("schema_json") or r["schema"]
    prop_id = schema["properties"]["priorita"]["items"]["properties"]
    assert set((prop_id.get("id_rif") or prop_id["id"])["enum"]) <= ids
    utente = r["messaggi"][1]["content"]
    assert utente.startswith("<<<") and "F1" in utente and not [s for s in SEGRETI[:3] if s in utente]
    assert g["sintesi"]["verifica"]["promossa"] is False
    assert {x["riferimento"] for x in g["sintesi"]["verifica"]["non_supportati"]} == {"CVE-2099-9999", "31337", "F99"}
    assert [p["id"] for p in g["sintesi"]["priorita"]] == ["F1"]                          # la voce inventata non entra
    for testo in (ev[-2]["testo"], file["report_vuln_scan.md"]):
        assert "CVE-2099-9999 [non supportato" in testo and "non hanno una ricevuta" in testo
    assert any("CVE-2099-9999" in a for a in ev[-1]["avvisi"])


def test_un_cve_inventato_nella_revisione_si_annota(tmp_path, progetto, comandi, modello, monkeypatch):
    comandi(presenti=())
    modello()
    vero = SC.leggi_revisioni

    def con_cve(testo, ids):
        return {k: {**v, "impatto": "Come CVE-2099-9999."} for k, v in vero(testo, ids).items()}
    monkeypatch.setattr(SC, "leggi_revisioni", con_cve)
    _, file, _ = _esegui(tmp_path, f"PATH: {progetto}", analisi="con_ia")
    impatti = [f["revisione"]["impatto"] for f in json.loads(file["risultati_vuln_scan.json"])["finding"] if f["revisione"]]
    assert impatti and all("CVE-2099-9999 [non supportato" in i for i in impatti)


def test_un_cve_vero_fuori_dal_digest_non_passa_per_inventato(tmp_path, comandi, modello, monkeypatch):
    """Il digest mostra meno fatti di quanti se ne rivedono: nelle revisioni valgono i CVE di tutto il grafo."""
    comandi(presenti=())
    modello()
    t = _trivy()
    t["Results"][0]["Vulnerabilities"] = [dict(t["Results"][0]["Vulnerabilities"][0], VulnerabilityID=f"CVE-2024-{1000 + i}")
                                          for i in range(30)]
    vero = SC.leggi_revisioni
    monkeypatch.setattr(SC, "leggi_revisioni", lambda testo, ids: {
        k: {**v, "impatto": "Vedi CVE-2024-1027."} for k, v in vero(testo, ids).items()})
    _, file, g = _esegui(tmp_path, json.dumps(t), analisi="con_ia")
    assert len(g["fatti"]) > CO.MAX_FATTI_DIGEST
    impatti = [f["revisione"]["impatto"] for f in json.loads(file["risultati_vuln_scan.json"])["finding"] if f["revisione"]]
    assert impatti and not any("non supportato" in i for i in impatti)


@pytest.mark.parametrize("kw", [{"errore_sintesi": TimeoutError("lento")}, {"sintesi": ["no"]}, {"sintesi": {"sintesi": 3}}])
def test_sintesi_fallita_resta_il_rapporto(tmp_path, progetto, comandi, modello, kw):
    comandi(presenti=())
    modello(**kw)
    ev, file, g = _esegui(tmp_path, f"PATH: {progetto}", analisi="con_ia")
    assert g["fatti"] and g["sintesi"] is None and any("sintesi" in a for a in ev[-1]["avvisi"])


def test_motori_esterni_su_richiesta(tmp_path, progetto, comandi, modello):
    modello()
    t = json.loads(json.dumps(_trivy()))
    c = comandi(presenti=("bandit", "trivy"), risposte={
        "bandit": (0, json.dumps(_bandit(str((progetto / "src" / "app.py").resolve()))), ""), "trivy": (0, json.dumps(t), "")})
    # senza la direttiva: rilevati, detti, non eseguiti
    ev, _, g = _esegui(tmp_path, f"PATH: {progetto}", analisi="solo_regole")
    assert c.chiamate == [] and "MOTORI: tutti" in ev[-2]["testo"]
    assert {x["nome"]: x["stato"] for x in g["motori"]}["bandit"] == "non_richiesto"
    ev, file, g = _esegui(tmp_path, f"MOTORI: tutti\nPATH: {progetto}", analisi="solo_regole")
    stati = {x["nome"]: (x["stato"], x["versione"]) for x in g["motori"]}
    assert stati["bandit"] == ("ok", "1.2.3") and stati["trivy"][0] == "ok" and stati["semgrep"][0] == "assente"
    assert str(progetto) not in json.dumps(g["motori"])                          # il comando si mostra senza percorsi
    ris = json.loads(file["risultati_vuln_scan.json"])
    root = [f for f in ris["finding"] if f["file"] == "Dockerfile" and f["riga"] == 2]
    assert len(root) == 1 and root[0]["motori"] == ["verice", "trivy"]           # docker_root = DS-0002
    assert any(f.get("riferimento") == "CVE-2020-14343" for f in ris["finding"]) and "bandit 1.2.3" in ev[-2]["testo"]
    c.chiamate.clear()
    _esegui(tmp_path, f"MOTORI: tutti\nPATH: {progetto}", analisi="solo_regole", ambito="configurazioni")
    assert {Path(a[0]).name for a, _ in c.chiamate} == {"trivy"}                 # l'ambito vale anche per loro


def test_un_motore_che_si_rompe_non_ferma_lo_scanner(tmp_path, progetto, comandi, modello, monkeypatch):
    comandi(errore=subprocess.TimeoutExpired("x", 1))
    ev, _, g = _esegui(tmp_path, f"MOTORI: tutti\nPATH: {progetto}", analisi="solo_regole")
    assert g["fatti"] and g["scansione"]["stato"] == "parziale" and any("bandit" in a for a in ev[-1]["avvisi"])
    monkeypatch.setattr(AM, "esegui_motore", lambda *a, **k: 1 / 0)
    ev, _, g = _esegui(tmp_path, f"MOTORI: bandit\nPATH: {progetto}", analisi="solo_regole")
    assert g["fatti"] and ev[-1]["tipo"] == "fine"


def test_database_non_scrivibile_si_ripiega_in_memoria(tmp_path, progetto, comandi, modello):
    comandi(presenti=())
    (tmp_path / "dati").mkdir()
    (tmp_path / "dati" / "artefatti").write_text("non è una cartella", encoding="utf-8")
    ev, _, g = _esegui(tmp_path, f"PATH: {progetto}", analisi="solo_regole")
    assert g["fatti"] and any("memoria" in a for a in ev[-1]["avvisi"])


def test_testo_incollato_con_codice_nmap_e_trivy(tmp_path, comandi, modello):
    comandi(presenti=("bandit",))
    testo = (f"MOTORI: tutti\n```python file=app.py\n{APP}```\n```\n{NMAP_OUT}```\n```json\n{json.dumps(_trivy())}\n```")
    ev, _, g = _esegui(tmp_path, testo, analisi="solo_regole")
    assert g["catene"][0]["id"] == "C1" and g["catene"][0]["tipo"] == "esposizione"
    assert next(x for x in g["motori"] if x["nome"] == "bandit")["stato"] == "saltato"    # serve un percorso su disco
    assert "Catene di rischio" in ev[-2]["testo"]


def test_scanner_chiamato_come_prima_non_cambia(libreria, modello):
    """Chi chiama `scanner.esegui` senza `grafo` ha gli stessi due file e nessuna chiamata in più."""
    m = modello()
    ev = list(SC.esegui(OLLAMA, "m", f"```python\n{APP}```", {}, libreria))
    assert [a["nome"] for a in ev[-1]["artefatti"]] == ["report_vuln_scan.md", "risultati_vuln_scan.json"]
    assert m.richieste_sintesi == [] and "grafo" not in json.loads(ev[-1]["artefatti"][1]["contenuto"])


@pytest.mark.usefixtures("pacchetti_attivi")
def test_dal_server_grafo_scaricabile_e_cancellato_con_la_conversazione(tmp_path, progetto, comandi, modello):
    comandi(presenti=())
    modello()
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [OLLAMA], docker=False,
                   rileva_hardware=lambda: {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0,
                                            "ram_libera_gib": 8.0, "gpu": [], "memoria_unificata": False,
                                            "disco_libero_gib": 100.0},
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"})
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    cid = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": f"PATH: {progetto}", "modo": "vuln_scanner"})
    fine = [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")][-1]
    voce = next(a for a in fine["artefatti"] if a["nome"] == "grafo_sicurezza.json")
    assert c.get(f"/api/artefatti/{cid}/{voce['id']}").json()["fatti"]
    cartella = tmp_path / "dati" / "artefatti" / cid
    assert (cartella / "grafo_fatti.sqlite").is_file()
    assert c.delete(f"/api/conversazioni/{cid}").status_code == 200 and not cartella.exists()


# ── motore_scan: il tetto delle voci vale dentro una cartella sola ───────────

def test_tetto_delle_voci_dentro_il_ciclo_dei_file(tmp_path, libreria, monkeypatch):
    for i in range(40):
        (tmp_path / f"m{i:02}.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(MS, "MAX_VOCI_VISITATE", 10)
    monkeypatch.setattr(MS, "MAX_FILE", 4)
    letti, vero = [], MS._leggi_candidato
    monkeypatch.setattr(MS, "_leggi_candidato", lambda f, *a, **k: letti.append(f) or vero(f, *a, **k))
    s = MS.scansiona(f"PATH: {tmp_path}", "auto", libreria)
    assert s.trovati_totali == 10 and s.letti == 4 and len(letti) == 4            # nessuna stat oltre MAX_FILE


# ── 7. hardening audit Fase 1 (telemetria, argv/UNC/FIFO, segreti, 3.11, correlatore) ──

def test_telemetria_disattivata_e_cache_isolata_ma_db_trivy_preservato(comandi, tmp_path, monkeypatch):
    home_finta = tmp_path / "home_utente"
    home_finta.mkdir()
    trivy_db = tmp_path / "trivy_cache_esistente"
    (trivy_db / "db").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home_finta))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home_finta / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home_finta / ".cache"))
    monkeypatch.setenv("TRIVY_CACHE_DIR", str(trivy_db))
    c = comandi()
    AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10)
    AM.esegui_comando_sicuro(["semgrep", "scan", "--json", "."], tmp_path, 10)
    (tmp_path / "b.ini").write_text("[bandit]\n", encoding="utf-8")
    AM.esegui_comando_sicuro(["bandit", "--ini", "b.ini", "-r", "."], tmp_path, 10)
    per_nome = {Path(a[0]).name: kw["env"] for a, kw in c.chiamate}
    for nome, env in per_nome.items():
        assert env["TRIVY_DISABLE_TELEMETRY"] == "true", nome
        assert env["TRIVY_SKIP_VERSION_CHECK"] == "true", nome
        assert env["TRIVY_NO_PROGRESS"] == "true", nome
        assert env["SEMGREP_SEND_METRICS"] == "off", nome
        assert env["SEMGREP_ENABLE_VERSION_CHECK"] == "0", nome
        assert env["DO_NOT_TRACK"] == "1", nome
        # XDG config/cache/state puntano a una cartella temporanea per-run, mai alla home reale né a cwd
        for var in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "SEMGREP_SETTINGS_FILE", "SEMGREP_LOG_FILE"):
            p = Path(env[var]).resolve()
            assert not p.is_relative_to(home_finta.resolve()), (nome, var, p)
            assert not p.is_relative_to(tmp_path.resolve()), (nome, var, p)
    # Su Trivy il DB offline pre-installato in TRIVY_CACHE_DIR viene preservato; sugli altri motori non passa
    assert Path(per_nome["trivy"]["TRIVY_CACHE_DIR"]).resolve() == trivy_db.resolve()
    assert "TRIVY_CACHE_DIR" not in per_nome["semgrep"]
    assert "TRIVY_CACHE_DIR" not in per_nome["bandit"]
    # Se non esiste nessun DB Trivy pre-installato, anche TRIVY_CACHE_DIR va nella cartella temporanea
    monkeypatch.delenv("TRIVY_CACHE_DIR")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home_finta))
    c.chiamate.clear()
    AM.esegui_comando_sicuro(["trivy", "fs", "."], tmp_path, 10)
    env_senza_db = c.chiamate[-1][1]["env"]
    p_cache = Path(env_senza_db["TRIVY_CACHE_DIR"]).resolve()
    assert not p_cache.is_relative_to(home_finta.resolve()) and not p_cache.is_relative_to(tmp_path.resolve())


@pytest.mark.parametrize("unc", [r"\\server\share\proj", "//server/share/proj", r"\\?\UNC\server\share", r"\\.\CON"])
def test_percorsi_unc_rifiutati_ovunque(unc, comandi, tmp_path, libreria):
    c = comandi()
    with pytest.raises(AM.ErroreComando, match="rete"):
        AM.esegui_comando_sicuro(["trivy", "fs", unc], tmp_path, 10)
    with pytest.raises(AM.ErroreComando, match="rete"):
        AM.esegui_comando_sicuro(["trivy", "fs", "."], unc, 10)
    e = AM.esegui_motore("trivy", unc)
    assert e["stato"] == "errore" and "rete" in e["motivo"]
    with pytest.raises(MS.ErroreInput, match="percorso di rete"):
        MS.scansiona(f"PATH: {unc}", "auto", libreria)
    with pytest.raises(OSError):
        MS.leggi_relativo(tmp_path, unc)
    assert c.chiamate == []


def test_argomenti_trattino_separatore_fifo_e_symlink_fuori(comandi, tmp_path, monkeypatch):
    c = comandi()
    (tmp_path / "b.ini").write_text("[bandit]\n", encoding="utf-8")
    # Iniezione di flag come valore di opzione TESTO/PERCORSO rifiutata
    for cattivo in (
        ["semgrep", "scan", "--exclude", "--autofix", "."],
        ["semgrep", "scan", "--timeout", "--autofix", "."],
        ["semgrep", "scan", "--jobs", "abc", "."],
        ["trivy", "fs", "--skip-dirs", "--server=http://evil", "."],
        ["trivy", "fs", "--timeout", "--output=x", "."],
        ["bandit", "--ini", "b.ini", "-s", "-o", "-r", "."],
    ):
        with pytest.raises(AM.ErroreComando):
            AM.esegui_comando_sicuro(cattivo, tmp_path, 10)
    # Separatore `--` ammesso per file che iniziano con `-` e usato in _argomenti
    strano = tmp_path / "-target.py"
    strano.write_text("x = 1\n", encoding="utf-8")
    assert AM.esegui_comando_sicuro(["trivy", "fs", "--", "-target.py"], tmp_path, 10).stato == "ok"
    AM.esegui_motore("trivy", tmp_path)
    assert "--" in c.di("trivy") and c.di("trivy")[-2] == "--"
    # FIFO rifiutata prima di lanciare il motore (non si blocca mai)
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "canale.pipe"
        os.mkfifo(fifo)
        c.chiamate.clear()
        with pytest.raises(AM.ErroreComando, match="file normale|cartella"):
            AM.esegui_comando_sicuro(["trivy", "fs", str(fifo)], tmp_path, 10)
        assert AM.esegui_motore("trivy", fifo)["stato"] == "errore"
        assert c.chiamate == []
    # Symlink singolo file verso l'esterno rifiutato da esegui_motore
    fuori = tmp_path / "fuori.py"
    fuori.write_text("eval(x)\n", encoding="utf-8")
    proj = tmp_path / "proj"
    proj.mkdir()
    link = proj / "esca.py"
    try:
        link.symlink_to(fuori)
    except OSError:
        pass
    else:
        c.chiamate.clear()
        assert AM.esegui_motore("bandit", link)["stato"] == "errore"
        assert c.chiamate == []
    # Eseguibile dentro radice rilevato anche se trovato passa da un symlink di cartella (es. /tmp -> /private/tmp)
    alias_dir = tmp_path / "alias_proj"
    try:
        alias_dir.symlink_to(proj)
    except OSError:
        pass
    else:
        finto_bin = alias_dir / "trivy"
        finto_bin.write_text("", encoding="utf-8")
        monkeypatch.setattr(AM.shutil, "which", lambda n, *a, **k: str(finto_bin))
        with pytest.raises(AM.ErroreComando, match="dentro la cartella"):
            AM.esegui_comando_sicuro(["trivy", "fs", "."], proj, 10)


def test_mascheramento_segreti_end_to_end_semgrep_trivy_contesto_e_query(tmp_path, comandi, modello, libreria):
    comandi(presenti=())
    m = modello()
    # Semgrep segnala CWE-798 con password corta sia quotata sia senza virgolette nel titolo e nel rimedio
    sg = {"version": "1.189.0", "errors": [], "paths": {"scanned": ["app.py"]}, "results": [
        {"check_id": "regola.hardcoded-pass", "path": "app.py", "start": {"line": 2, "col": 1}, "end": {"line": 2, "col": 20},
         "extra": {"message": f"Hardcoded password: {CORTA} e '{PAROLA}'", "metadata": {"cwe": ["CWE-798"]},
                   "severity": "ERROR", "lines": f'DB_PASS = "{CORTA}"'}}]}
    codice = f'x = 1\nDB_PASS = "{CORTA}"\n'
    http = f"GET /api?token={PAROLA}&api_key={CORTA} HTTP/1.1\n\nHTTP/1.1 200 OK\nAuthorization: Bearer {PAROLA}\nSet-Cookie: sid={CORTA}\n"
    testo = f"```python file=app.py\n{codice}```\n```json\n{json.dumps(sg)}\n```\n```\n{http}```"
    ev, file, g = _esegui(tmp_path, testo, analisi="con_ia")
    chat = ev[-2]["testo"]
    db = tmp_path / "dati" / "artefatti" / ("a" * 32) / "grafo_fatti.sqlite"
    # Verifica che né CORTA né PAROLA finiscano in SQLite, JSON, Markdown, chat o prompt inviati al modello
    for nome_posto, contenuto in (
        ("sqlite", db.read_bytes().decode("latin1")),
        ("grafo_json", file["grafo_sicurezza.json"]),
        ("risultati_json", file["risultati_vuln_scan.json"]),
        ("report_md", file["report_vuln_scan.md"]),
        ("chat", chat),
        ("digest_llm", json.dumps(m.richieste_sintesi, ensure_ascii=False)),
    ):
        assert CORTA not in contenuto and PAROLA not in contenuto, f"segreto in chiaro in {nome_posto}"
    # Anche il contesto ±4 righe passato all'LLM per la revisione nasconde la password corta sul fatto CWE-798
    s = MS.scansiona(testo, "auto", libreria)
    f_cred = next(f for f in s.finding if GF.classe_di(f["regola"], f["cwe"]) == GF.CLASSE_CREDENZIALI)
    ctx = MS.contesto(s, f_cred, libreria)
    assert CORTA not in ctx and "[nascosto]" in ctx


def test_compatibilita_sintassi_python_311():
    radice_repo = Path(AM.__file__).resolve().parents[4]
    file_fase1 = [
        radice_repo / "src/verice/vestiti/_sicurezza/__init__.py",
        radice_repo / "src/verice/vestiti/_sicurezza/grafo_fatti.py",
        radice_repo / "src/verice/vestiti/_sicurezza/adattatori_motori.py",
        radice_repo / "src/verice/vestiti/_sicurezza/correlatore.py",
        radice_repo / "src/verice/vestiti/vuln_scanner/scanner.py",
        radice_repo / "src/verice/vestiti/vuln_scanner/plugin.py",
        radice_repo / "src/verice/vestiti/vuln_scanner/motore_scan.py",
        Path(__file__).resolve(),
    ]
    for p in file_fase1:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))


def test_verifica_sintesi_casi_limite_e_ipotesi_non_spacciata_per_confermata(grafo, libreria):
    sid = _popola(grafo, libreria, nmap=NMAP_OUT.replace("5000/tcp", "8443/tcp"))
    d = CO.esporta_digest_per_llm(grafo, sid)
    # Nel digest testuale e nelle righe Markdown del rapporto la catena ipotesi è marcata come non confermata
    testo_d = CO.testo_digest(d)
    assert "ipotesi (non confermata" in testo_d and "[ipotesi]" in testo_d
    righe_md = "\n".join(SC._righe_catene(d["catene"], passi=True))
    assert "ipotesi da verificare" in righe_md and "[ipotesi]" in righe_md and "legami osservati** — Servizio" not in righe_md
    # Intervallo di ID inventato (F1-F99) catturato e annotato
    v_range = CO.verifica_sintesi_contro_grafo("Vedi F1-F99 subito.", d)
    assert not v_range["promossa"] and v_range["non_supportati"] == [{"tipo": "id", "riferimento": "F99"}]
    assert "F99 [non supportato" in CO.annota("Vedi F1-F99 subito.", v_range)
    # Porta con sintassi porta: / port= / URL catturata
    for frase, porta in (("F1 su porta: 9876.", "9876"), ("F1 con port=9876.", "9876"),
                         ("F1 su http://app.esempio.local:9876/x.", "9876")):
        vp = CO.verifica_sintesi_contro_grafo(frase, d)
        assert not vp["promossa"] and vp["non_supportati"] == [{"tipo": "porta", "riferimento": porta}], frase
    # Annotazione di una porta inventata (es. 80) non corrompe CWE-80 né «riga 80»
    v_80 = CO.verifica_sintesi_contro_grafo("F1 alla riga 80 (CWE-80) espone la porta 80.", d)
    ann = CO.annota("F1 alla riga 80 (CWE-80) espone la porta 80.", v_80)
    assert "riga 80 [" not in ann and "CWE-80 [" not in ann and "porta 80 [non supportato" in ann
    # process.env e process.env.SECRET non danno falsi positivi come file inesistenti
    v_env = CO.verifica_sintesi_contro_grafo("F1: leggi i segreti da process.env o process.env.API_KEY.", d)
    assert v_env["promossa"] and v_env["non_supportati"] == [], v_env
    # Una catena di esposizione senza passi non può mai essere marcata verificabile
    f1 = grafo.fatti(sid)[0]
    cat_vuota = CO._catena_esposizione([f1], [f1], [])
    assert cat_vuota["certezza"] == "ipotesi"


# ── 8. Fase 3A: falsi positivi SQLite, endpoint motori e opzione UI ──────────

def test_sql_costruita_ignora_placeholder_sqlite_ma_cattura_sqli_vera(libreria):
    codice_sicuro = """
VERSIONE_SCHEMA = 1
def leggi(db, ids, origini):
    db.execute(f"PRAGMA user_version = {VERSIONE_SCHEMA}")
    segni = ",".join("?" * len(ids))
    db.execute(f"SELECT * FROM fatti WHERE id IN ({segni})", ids)
    segni2 = ", ".join(["?"] * len(origini))
    db.execute(f"SELECT * FROM fatti WHERE origine IN ({segni2})", origini)
    segni3 = ",".join("?" for _ in ids)
    db.execute(f"SELECT * FROM fatti WHERE id IN ({segni3})", ids)
"""
    s_ok = MS.scansiona(f"```python\n{codice_sicuro}```", "codice", libreria)
    assert not [f for f in s_ok.finding if f["regola"] == "py_sql_costruita"], s_ok.finding

    codice_vuln = """
def leggi_insicuro(db, utente, ids):
    segni = ",".join("?" * len(ids))
    db.execute(f"SELECT * FROM utenti WHERE nome = '{utente}'")
    db.execute(f"SELECT * FROM utenti WHERE id IN ({segni}) AND nome = '{utente}'", ids)
    dinamico = ",".join(ids)
    db.execute(f"SELECT * FROM utenti WHERE id IN ({dinamico})")
"""
    s_ko = MS.scansiona(f"```python\n{codice_vuln}```", "codice", libreria)
    righe_sqli = sorted(f["riga"] for f in s_ko.finding if f["regola"] == "py_sql_costruita")
    assert righe_sqli == [4, 5, 7], righe_sqli


@pytest.mark.usefixtures("pacchetti_attivi")
def test_endpoint_api_sicurezza_motori_offline_senza_leak(tmp_path, monkeypatch):
    monkeypatch.setattr(
        AM, "rileva_motori_locali",
        lambda con_versione=True: {
            "bandit": {"disponibile": True, "versione": "1.9.4", "motivo": ""},
            "semgrep": {"disponibile": False, "versione": None, "motivo": "non installato"},
            "trivy": {"disponibile": False, "versione": None, "motivo": "/Users/utente/privato/trivy non ammesso"},
        },
    )
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [OLLAMA], docker=False,
                   rileva_hardware=lambda: {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0,
                                            "ram_libera_gib": 8.0, "gpu": [], "memoria_unificata": False,
                                            "disco_libero_gib": 100.0},
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"})
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    r = c.get("/api/sicurezza/motori")
    assert r.status_code == 200
    dati = r.json()
    per_nome = {m["nome"]: m for m in dati["motori"]}
    assert list(per_nome) == ["verice", "bandit", "semgrep", "trivy"]
    assert per_nome["verice"]["disponibile"] is True and per_nome["verice"]["nativo"] is True
    assert per_nome["bandit"]["disponibile"] is True and per_nome["bandit"]["versione"] == "1.9.4"
    assert per_nome["semgrep"]["disponibile"] is False and per_nome["semgrep"]["versione"] is None
    assert "/Users/utente/privato" not in r.text


def test_opzione_ui_motori_e_precedenza_direttiva_testuale(tmp_path, progetto, comandi, modello):
    modello()
    c = comandi(presenti=("bandit",), risposte={
        "bandit": (0, json.dumps(_bandit(str((progetto / "src" / "app.py").resolve()))), ""),
    })
    # Default (nativo): nessun motore esterno eseguito
    _, _, g0 = _esegui(tmp_path, f"PATH: {progetto}", analisi="solo_regole")
    assert c.chiamate == []
    assert next(m for m in g0["motori"] if m["nome"] == "bandit")["stato"] == "non_richiesto"
    # Opzione UI motori="tutti": esegue bandit senza bisogno di scrivere MOTORI: nel testo
    _, _, g1 = _esegui(tmp_path, f"PATH: {progetto}", analisi="solo_regole", motori="tutti")
    assert len(c.chiamate) >= 1
    assert next(m for m in g1["motori"] if m["nome"] == "bandit")["stato"] == "ok"
    # Direttiva testuale MOTORI: nessuno prevale sull'opzione UI motori="tutti"
    c.chiamate.clear()
    _, _, g2 = _esegui(tmp_path, f"MOTORI: nessuno\nPATH: {progetto}", analisi="solo_regole", motori="tutti")
    assert c.chiamate == []
    assert next(m for m in g2["motori"] if m["nome"] == "bandit")["stato"] == "non_richiesto"


def test_compatibilita_python_311_server_e_fase3a():
    radice = Path(AM.__file__).resolve().parents[4]
    for rel in (
        "src/verice/server.py",
        "src/verice/vestiti/_sicurezza/sintesi_vincolata.py",
        "src/verice/vestiti/vuln_scanner/motore_scan.py",
        "src/verice/vestiti/vuln_scanner/scanner.py",
    ):
        p = radice / rel
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))


def test_con_ia_salta_revisione_codice_su_rilievi_solo_nmap_o_solo_trivy(tmp_path, comandi, modello):
    """Micro-fix da Fase 4: i rilievi non-sorgente (porte/servizi nmap o CVE/dipendenze trivy)
    non vanno al lotto PROMPT_REVISIONE per-riga, non emettono avvisi spuri di revisione fallita,
    ma completano normalmente la sintesi vincolata sul grafo."""
    comandi(presenti=())

    # 1. Caso solo Nmap
    d_nmap = tmp_path / "solo_nmap"
    d_nmap.mkdir()
    (d_nmap / "scan_nmap.txt").write_text(NMAP_OUT, encoding="utf-8")
    m1 = modello()
    ev1, file1, g1 = _esegui(tmp_path / "run_nmap", f"PATH: {d_nmap}", analisi="con_ia")
    ris1 = json.loads(file1["risultati_vuln_scan.json"])
    assert len(ris1["finding"]) >= 1
    assert m1.revisioni == 0
    assert ris1["revisione_ia"]["eseguita"] is False and ris1["revisione_ia"]["lotti"] == 0
    assert not any("revisione del modello non è riuscita" in a for a in ev1[-1]["avvisi"])
    assert len(m1.richieste_sintesi) == 1
    assert g1["telemetria_ia"]["modalita_sintesi"] == "vincolata"
    stati1 = [e for e in ev1 if e["tipo"] == "stato"]
    assert [e["passo"] for e in stati1] == list(range(1, len(stati1) + 1)) and stati1[-1]["passi"] == len(stati1)

    # 2. Caso solo Trivy (dipendenze/CVE senza file sorgente)
    d_trivy = tmp_path / "solo_trivy"
    d_trivy.mkdir()
    trivy_cve = {"SchemaVersion": 2, "Results": [_trivy()["Results"][0]]}
    (d_trivy / "trivy_report.json").write_text(json.dumps(trivy_cve), encoding="utf-8")
    m2 = modello()
    ev2, file2, g2 = _esegui(tmp_path / "run_trivy", f"PATH: {d_trivy}", analisi="con_ia")
    ris2 = json.loads(file2["risultati_vuln_scan.json"])
    assert len(ris2["finding"]) == 2
    assert m2.revisioni == 0
    assert ris2["revisione_ia"]["eseguita"] is False and ris2["revisione_ia"]["lotti"] == 0
    assert not any("revisione del modello non è riuscita" in a for a in ev2[-1]["avvisi"])
    assert len(m2.richieste_sintesi) == 1
    assert g2["telemetria_ia"]["modalita_sintesi"] == "vincolata"

    # 3. Caso misto (codice Python + Nmap): rivede SOLO i rilievi sorgente, salta le porte Nmap
    d_misto = tmp_path / "misto"
    d_misto.mkdir()
    (d_misto / "app.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    (d_misto / "scan_nmap.txt").write_text(NMAP_OUT, encoding="utf-8")
    m3 = modello()
    ev3, file3, g3 = _esegui(tmp_path / "run_misto", f"PATH: {d_misto}", analisi="con_ia")
    ris3 = json.loads(file3["risultati_vuln_scan.json"])
    sorgenti = [f for f in ris3["finding"] if f["origine"] != "nmap"]
    nmap_f = [f for f in ris3["finding"] if f["origine"] == "nmap"]
    assert sorgenti and nmap_f
    assert m3.revisioni == 1
    assert ris3["revisione_ia"]["rivisti"] == len(sorgenti)
    assert all(f["revisione"] is not None for f in sorgenti)
    assert all(f["revisione"] is None for f in nmap_f)
    assert len(m3.richieste_sintesi) == 1
    assert not any("revisione del modello non è riuscita" in a for a in ev3[-1]["avvisi"])
