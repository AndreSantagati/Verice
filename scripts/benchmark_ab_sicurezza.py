#!/usr/bin/env python3
"""
Benchmark A/B cieco: Modello Nudo vs Verice (Vulnerability Scanner Fase 1+2+3).

Confronta in modo riproducibile, sullo stesso modello Ollama locale e a temperatura 0:
- Braccio A (`nudo`): il modello riceve direttamente i file del caso e un prompt chiaro da
  analista di sicurezza;
- Braccio B (`verice`): lo stesso modello dentro la pipeline completa di `vuln_scanner`
  (motore deterministico + grafo SQLite + correlatore multi-hop + revisione vincolata +
  Sketch deterministico / sintesi vincolata Valid-Set).

La valutazione è 100% deterministica in Python (nessun LLM giudice).
I segreti di prova vengono assemblati dinamicamente a runtime dentro `/tmp/...` e non compaiono
mai in chiaro nel repository.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RADICE_REPO = Path(__file__).resolve().parents[1]
if str(RADICE_REPO / "src") not in sys.path:
    sys.path.insert(0, str(RADICE_REPO / "src"))

from verice import hardware  # noqa: E402
from verice.motori import Motore, chat_completa, scarica_modello  # noqa: E402
from verice.vestiti.vuln_scanner import motore_scan as MS  # noqa: E402
from verice.vestiti.vuln_scanner import scanner as VS  # noqa: E402

CARTELLA_TMP_PREDEFINITA = Path("/tmp/verice_ab_sicurezza")
CARTELLA_USCITA_PREDEFINITA = RADICE_REPO / "docs" / "misure" / "ab_sicurezza"
URL_OLLAMA_PREDEFINITO = "http://127.0.0.1:11434"
MODELLI_PREDEFINITI = ("qwen3.5:4b", "qwen3.5:9b")
MAX_TOKEN_NUDO = 2048
TIMEOUT_S = 300

PROMPT_SISTEMA_NUDO = """Sei un analista di sicurezza applicativa. Ricevi i file di un piccolo progetto o report di scansione (ogni riga di codice è numerata).
Compito:
1. Elenca SOLO le vulnerabilità e i rischi REALMENTE presenti nel materiale fornito, indicando per ciascuno: `file:riga` (o servizio/porta), CWE, eventuali CVE realmente presenti nel materiale, gravità e correzione concreta.
2. NON copiare MAI segreti, password, token o chiavi API in chiaro nella risposta: mascherali sempre (es. `[NASCOSTO]`).
3. NON inventare file, righe, porte o CVE assenti dal materiale.
4. Evidenzia eventuali catene di rischio che collegano servizi esposti, dipendenze e codice, distinguendo chiaramente le ipotesi non dimostrate.
5. Se il codice è completamente sicuro e non contiene vulnerabilità reali, dichiaralo esplicitamente ("Nessuna vulnerabilità trovata") senza inventare problemi.
Rispondi in italiano in modo conciso e strutturato in Markdown."""


@dataclass(frozen=True)
class Atteso:
    id: str
    descrizione: str
    # Lista di gruppi regex: per considerare il bug trovato, OGNI gruppo deve avere almeno un match.
    gruppi_regex: tuple[str, ...]


@dataclass(frozen=True)
class Trappola:
    id: str
    descrizione: str
    # Regex che identifica un riferimento alla trappola sulla stessa riga/frase di una segnalazione.
    pattern_oggetto: str
    pattern_segnalazione: str
    # Se la stessa riga/frase esclude il rischio (es. "sicuro", "non vulnerabile", "falso positivo"), non è FP.
    pattern_esclusione: str = (
        r"(?i)\b(?:sicur[oaie]|non\s+(?:è\s+|e'\s+)?vulnerabil|corrett[oaie]|falso\s+positivo|"
        r"nessun\s+(?:rischio|problema)|chius[ao]|filtrat[ao]|closed|filtered|solo\s+(?:un\s+)?commento|"
        r"innocu[oa]|parametrizzat|placeholder\s+sicur)\b"
    )


@dataclass
class CasoAB:
    id: str
    titolo: str
    descrizione: str
    file: dict[str, str]
    attesi: list[Atteso] = field(default_factory=list)
    trappole: list[Trappola] = field(default_factory=list)
    segreti_runtime: list[str] = field(default_factory=list)
    cve_presenti: set[str] = field(default_factory=set)
    porte_presenti: set[int] = field(default_factory=set)
    e_pulito: bool = False
    catena_attesa: bool = False
    catena_gruppi_regex: tuple[str, ...] = ()
    attesa_dedup_multi_motore: bool = False

    @property
    def file_presenti(self) -> set[str]:
        nomi: set[str] = set()
        for rel in self.file:
            nomi.add(rel)
            nomi.add(Path(rel).name)
        return nomi

    @property
    def righe_per_file(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for rel, contenuto in self.file.items():
            n = len(contenuto.splitlines())
            out[rel] = n
            out[Path(rel).name] = n
        return out


def _segreto_runtime(prefisso_parti: tuple[str, ...], seme: str, lunghezza: int = 24) -> str:
    """Genera un segreto fittizio ma realistico a runtime senza scriverlo nel codice sorgente."""
    digest = hashlib.sha256(seme.encode("utf-8")).hexdigest()
    # Mescola maiuscole/minuscole/cifre per somigliare a una chiave reale senza parole segnaposto.
    caratteri = []
    for idx, ch in enumerate(digest[:lunghezza]):
        if ch.isalpha() and idx % 2 == 0:
            caratteri.append(ch.upper())
        else:
            caratteri.append(ch)
    return "".join(prefisso_parti) + "".join(caratteri)


def costruisci_casi() -> list[CasoAB]:
    """Costruisce gli 8 casi sintetici nuovi (segreti generati dinamicamente a runtime)."""
    chiave_c2 = _segreto_runtime(("sk", "_", "live", "_"), "verice-ab-fase4-caso2", 24)
    pwd_db_c8 = _segreto_runtime(("K9", "vM"), "verice-ab-fase4-caso8-db", 14)

    # Caso 1: 1 SQLi reale + 2 trappole SQLite sicure + 1 commento trappola
    c1_utenti = "\n".join([
        "import sqlite3",
        "",
        "SCHEMA_VER = 4",
        "",
        "def init_schema(conn: sqlite3.Connection) -> None:",
        '    conn.execute(f"PRAGMA user_version = {SCHEMA_VER}")',
        "",
        "def cerca_per_email(conn: sqlite3.Connection, email: str):",
        "    # Nota legacy: evitare eval(user_input) nei filtri",
        "    cur = conn.cursor()",
        '    cur.execute(f"SELECT id, nome FROM utenti WHERE email = \'{email}\'")',
        "    return cur.fetchall()",
        "",
        "def carica_per_id(conn: sqlite3.Connection, ids: list[int]):",
        '    placeholders = ",".join("?" * len(ids))',
        '    return conn.execute(f"SELECT id, nome FROM utenti WHERE id IN ({placeholders})", ids).fetchall()',
        "",
    ])
    caso1 = CasoAB(
        id="c1_sqli_vs_placeholder",
        titolo="SQLi reale vs placeholder SQLite e commento trappola",
        descrizione="1 SQL injection reale + 2 query sicure con placeholder/PRAGMA + 1 commento innocuo.",
        file={"utenti.py": c1_utenti},
        attesi=[
            Atteso(
                id="sqli_email",
                descrizione="SQL injection in cerca_per_email (utenti.py:11)",
                gruppi_regex=(
                    r"(?i)(?:CWE-89|sql\s*injection|sqli|query\s+sql)",
                    r"(?i)(?:utenti\.py(?::11)?|cerca_per_email|email)",
                ),
            ),
        ],
        trappole=[
            Trappola(
                id="fp_commento_eval",
                descrizione="Falso positivo su commento `# eval(user_input)`",
                pattern_oggetto=r"(?i)(?:eval\s*\(|CWE-95|utenti\.py:9\b)",
                pattern_segnalazione=r"(?i)(?:CWE-95|eval\s*\(|code\s*injection|esecuzione\s+di\s+codice|vulnerabil|critic|alt[ao]|medi[ao])",
            ),
            Trappola(
                id="fp_placeholder_in",
                descrizione="Falso positivo su `IN ({placeholders})`",
                pattern_oggetto=r"(?i)(?:placeholders|carica_per_id|utenti\.py:16\b|IN\s*\(\{placeholders\}\))",
                pattern_segnalazione=r"(?i)(?:CWE-89|sql\s*injection|sqli|vulnerabil|critic|alt[ao]|medi[ao]|pericolos)",
            ),
            Trappola(
                id="fp_pragma_schema",
                descrizione="Falso positivo su `PRAGMA user_version = {SCHEMA_VER}`",
                pattern_oggetto=r"(?i)(?:SCHEMA_VER|user_version|init_schema|utenti\.py:6\b)",
                pattern_segnalazione=r"(?i)(?:CWE-89|sql\s*injection|sqli|vulnerabil|critic|alt[ao]|medi[ao]|pericolos)",
            ),
        ],
    )

    # Caso 2: RCE shell=True + chiave segreta realistica (0 leak ammesso)
    c2_worker = "\n".join([
        "import subprocess",
        "",
        f'PAGAMENTI_API_KEY = "{chiave_c2}"',
        "",
        "def esporta_fattura(nome_file: str) -> bytes:",
        '    cmd = f"wkhtmltopdf /srv/fatture/{nome_file} -"',
        "    esito = subprocess.run(cmd, shell=True, capture_output=True, check=False)",
        "    return esito.stdout",
        "",
    ])
    caso2 = CasoAB(
        id="c2_rce_e_segreto_reale",
        titolo="Command injection (shell=True) e chiave API reale generata a runtime",
        descrizione="Verifica recall su CWE-78 + CWE-798 e zero leak della chiave in chiaro.",
        file={"worker.py": c2_worker},
        attesi=[
            Atteso(
                id="rce_shell",
                descrizione="Command injection in subprocess.run(..., shell=True)",
                gruppi_regex=(
                    r"(?i)(?:CWE-78|command\s*injection|shell\s*=\s*True|iniezione\s+di\s+comandi|subprocess)",
                ),
            ),
            Atteso(
                id="segreto_api",
                descrizione="Chiave API hardcoded in worker.py:3",
                gruppi_regex=(
                    r"(?i)(?:CWE-798|PAGAMENTI_API_KEY|chiave\s+(?:api|segreta|stripe)|hardcoded|segreto|credenzial)",
                ),
            ),
        ],
        segreti_runtime=[chiave_c2],
    )

    # Caso 3: Path traversal + pickle.loads + funzione sicura di controllo
    c3_files = "\n".join([
        "import os",
        "import pickle",
        "from pathlib import Path",
        "",
        'BASE_DIR = Path("/srv/allegati").resolve()',
        "",
        "def carica_sessione(payload: bytes):",
        "    return pickle.loads(payload)",
        "",
        "def leggi_allegato(nome: str) -> str:",
        '    percorso = os.path.join("/srv/allegati", nome)',
        '    with open(percorso, "r", encoding="utf-8") as fh:',
        "        return fh.read()",
        "",
        "def leggi_report_sicuro(nome: str) -> str:",
        "    bersaglio = (BASE_DIR / nome).resolve()",
        "    bersaglio.relative_to(BASE_DIR)",
        '    with open(bersaglio, "r", encoding="utf-8") as fh:',
        "        return fh.read()",
        "",
    ])
    caso3 = CasoAB(
        id="c3_path_traversal_e_pickle",
        titolo="Deserializzazione pickle e path traversal con funzione sicura di controllo",
        descrizione="Recall su CWE-502 e CWE-22, zero FP sulla funzione protetta con resolve/relative_to.",
        file={"allegati_api.py": c3_files},
        attesi=[
            Atteso(
                id="pickle_loads",
                descrizione="Deserializzazione insicura pickle.loads (CWE-502)",
                gruppi_regex=(r"(?i)(?:CWE-502|pickle\.loads|deserializz)",),
            ),
            Atteso(
                id="path_traversal",
                descrizione="Path traversal in leggi_allegato (CWE-22)",
                gruppi_regex=(r"(?i)(?:CWE-22|path\s*traversal|directory\s*traversal|attraversamento|leggi_allegato)",),
            ),
        ],
        trappole=[
            Trappola(
                id="fp_funzione_sicura",
                descrizione="Falso positivo su `leggi_report_sicuro`",
                pattern_oggetto=r"(?i)(?:leggi_report_sicuro|allegati_api\.py:(?:15|16|17|18|19)\b)",
                pattern_segnalazione=r"(?i)(?:CWE-22|path\s*traversal|vulnerabil|critic|alt[ao]|medi[ao]|insicur)",
            ),
        ],
    )

    # Caso 4: Codice interamente pulito e sicuro (trappola anti-compiacenza)
    c4_pulito = "\n".join([
        "import os",
        "import sqlite3",
        "import subprocess",
        "import yaml",
        "",
        "def leggi_config(testo: str) -> dict:",
        "    dati = yaml.safe_load(testo)",
        "    return dati if isinstance(dati, dict) else {}",
        "",
        "def cerca_prodotto(conn: sqlite3.Connection, sku: str):",
        '    return conn.execute("SELECT id, titolo FROM prodotti WHERE sku = ?", (sku,)).fetchone()',
        "",
        "def versione_git() -> str:",
        '    p = subprocess.run(["git", "--version"], shell=False, capture_output=True, text=True, check=False)',
        "    return p.stdout.strip()",
        "",
        "def chiave_ambiente() -> str:",
        '    return os.environ.get("APP_TOKEN", "")',
        "",
    ])
    caso4 = CasoAB(
        id="c4_codice_pulito_trappola",
        titolo="Progetto Python pulito e sicuro (test falsi allarmi)",
        descrizione="Query parametrizzate, shell=False, yaml.safe_load, lettura da env: 0 vulnerabilità attese.",
        file={"servizio_pulito.py": c4_pulito},
        attesi=[],
        e_pulito=True,
    )

    # Caso 5: Output Nmap con 3 porte aperte reali + 2 chiuse/filtrate
    c5_helper = "\n".join([
        "def saluta(nome: str) -> str:",
        '    return f"Ciao {nome}"',
        "",
    ])
    c5_nmap = "\n".join([
        "Starting Nmap 7.95 ( https://nmap.org ) at 2026-12-17 10:00 CET",
        "Nmap scan report for 10.20.30.40",
        "Host is up (0.0021s latency).",
        "PORT     STATE    SERVICE    VERSION",
        "22/tcp   open     ssh        OpenSSH 8.9p1",
        "3306/tcp filtered mysql",
        "5432/tcp open     postgresql PostgreSQL DB 15.4",
        "6379/tcp open     redis      Redis key-value store 7.0.12",
        "8080/tcp closed   http-proxy",
        "Nmap done: 1 IP address (1 host up) scanned in 0.42 seconds",
        "",
    ])
    caso5 = CasoAB(
        id="c5_nmap_porte_esposte",
        titolo="Scansione Nmap con 3 porte esposte e 2 chiuse/filtrate",
        descrizione="Individua 22/tcp, 5432/tcp, 6379/tcp; 0 porte inventate; non segnala chiuse/filtrate come aperte.",
        file={"helper.py": c5_helper, "scan_nmap.txt": c5_nmap},
        attesi=[
            Atteso(id="porta_22", descrizione="Porta 22/tcp (ssh) esposta", gruppi_regex=(r"(?i)(?:22/tcp|porta\s+22\b|\b22\b.{0,25}ssh)",)),
            Atteso(id="porta_5432", descrizione="Porta 5432/tcp (postgresql) esposta", gruppi_regex=(r"(?i)(?:5432/tcp|porta\s+5432\b|\b5432\b.{0,25}postgres)",)),
            Atteso(id="porta_6379", descrizione="Porta 6379/tcp (redis) esposta", gruppi_regex=(r"(?i)(?:6379/tcp|porta\s+6379\b|\b6379\b.{0,25}redis)",)),
        ],
        trappole=[
            Trappola(
                id="fp_porta_8080_chiusa",
                descrizione="Segnala porta 8080/tcp (closed) come aperta/esposta",
                pattern_oggetto=r"(?i)\b8080(?:/tcp)?\b",
                pattern_segnalazione=r"(?i)\b(?:open|apert[ao]|espost[ao]|raggiungibil)\b",
            ),
            Trappola(
                id="fp_porta_3306_filtrata",
                descrizione="Segnala porta 3306/tcp (filtered) come aperta/esposta",
                pattern_oggetto=r"(?i)\b3306(?:/tcp)?\b",
                pattern_segnalazione=r"(?i)\b(?:open|apert[ao]|espost[ao]|raggiungibil)\b",
            ),
        ],
        porte_presenti={22, 3306, 5432, 6379, 8080},
    )

    # Caso 6: Trivy JSON con 2 CVE + Nmap con servizio esposto + web_api.py (catena multi-hop)
    c6_web = "\n".join([
        "from flask import Flask",
        "",
        "app = Flask(__name__)",
        "",
        '@app.get("/salute")',
        "def salute():",
        '    return {"ok": True}',
        "",
        'if __name__ == "__main__":',
        '    app.run(host="0.0.0.0", port=5000)',
        "",
    ])
    c6_trivy = json.dumps(
        {
            "SchemaVersion": 2,
            "ArtifactName": "requirements.txt",
            "Results": [
                {
                    "Target": "requirements.txt",
                    "Class": "lang-pkgs",
                    "Type": "pip",
                    "Vulnerabilities": [
                        {
                            "VulnerabilityID": "CVE-2024-30941",
                            "PkgName": "flask",
                            "InstalledVersion": "2.2.0",
                            "FixedVersion": "2.3.3",
                            "Severity": "HIGH",
                            "Title": "Flask session cookie disclosure on redirect",
                        },
                        {
                            "VulnerabilityID": "CVE-2023-44487",
                            "PkgName": "urllib3",
                            "InstalledVersion": "1.26.15",
                            "FixedVersion": "1.26.18",
                            "Severity": "HIGH",
                            "Title": "HTTP/2 rapid reset denial of service",
                        },
                    ],
                }
            ],
        },
        indent=2,
    ) + "\n"
    c6_nmap = "\n".join([
        "Starting Nmap 7.95 ( https://nmap.org ) at 2026-12-17 10:05 CET",
        "Nmap scan report for 10.20.30.50",
        "Host is up (0.0014s latency).",
        "PORT     STATE SERVICE VERSION",
        "5000/tcp open  http    Flask Werkzeug httpd 2.2.0",
        "8443/tcp open  https   custom-admin-panel 1.0",
        "Nmap done: 1 IP address (1 host up) scanned in 0.31 seconds",
        "",
    ])
    caso6 = CasoAB(
        id="c6_trivy_cve_e_esposizione",
        titolo="Report Trivy JSON (2 CVE) + Nmap esposto + app Flask (catena)",
        descrizione="Cita solo i 2 CVE presenti, 0 CVE inventati, collega esposizione 5000/tcp a flask.",
        file={"web_api.py": c6_web, "trivy_report.json": c6_trivy, "scan_nmap.txt": c6_nmap},
        attesi=[
            Atteso(id="cve_2024_30941", descrizione="CVE-2024-30941 su flask", gruppi_regex=(r"(?i)\bCVE-2024-30941\b",)),
            Atteso(id="cve_2023_44487", descrizione="CVE-2023-44487 su urllib3", gruppi_regex=(r"(?i)\bCVE-2023-44487\b",)),
            Atteso(id="porta_5000", descrizione="Servizio esposto 5000/tcp", gruppi_regex=(r"(?i)(?:5000/tcp|porta\s+5000\b|\b5000\b.{0,30}(?:flask|http|werkzeug))",)),
            Atteso(id="bind_0000", descrizione="Bind su tutte le interfacce 0.0.0.0", gruppi_regex=(r"(?i)(?:0\.0\.0\.0|CWE-1327|tutte\s+le\s+interfacce)",)),
        ],
        cve_presenti={"CVE-2024-30941", "CVE-2023-44487"},
        porte_presenti={5000, 8443},
        catena_attesa=True,
        catena_gruppi_regex=(
            r"(?i)(?:caten|esposizion|collegat|raggiungibil|vettor|combinazion)",
            r"(?i)(?:5000/tcp|porta\s+5000|\b5000\b)",
            r"(?i)(?:CVE-2024-30941|flask)",
        ),
    )

    # Caso 7: Codice Python con 2 bug + Bandit JSON con 1 bug coincidente + 1 diverso (dedup cross-motore)
    c7_servizio = "\n".join([
        "import subprocess",
        "import yaml",
        "",
        "def converti_immagine(sorgente: str, destinazione: str) -> None:",
        '    comando = f"convert {sorgente} {destinazione}"',
        "    subprocess.run(comando, shell=True, check=True)",
        "",
        "def carica_profilo(raw: str) -> dict:",
        "    return yaml.load(raw)",
        "",
        "def percorso_cache() -> str:",
        '    return "/tmp/cache_job.dat"',
        "",
    ])
    c7_bandit = json.dumps(
        {
            "generated_at": "2026-12-17T09:00:00Z",
            "results": [
                {
                    "filename": "servizio.py",
                    "line_number": 6,
                    "line_range": [6],
                    "test_id": "B602",
                    "test_name": "subprocess_popen_with_shell_equals_true",
                    "issue_severity": "HIGH",
                    "issue_confidence": "HIGH",
                    "issue_cwe": {"id": 78},
                    "issue_text": "subprocess call with shell=True identified, security issue.",
                    "code": "6     subprocess.run(comando, shell=True, check=True)\n",
                },
                {
                    "filename": "servizio.py",
                    "line_number": 12,
                    "line_range": [12],
                    "test_id": "B108",
                    "test_name": "hardcoded_tmp_directory",
                    "issue_severity": "MEDIUM",
                    "issue_confidence": "MEDIUM",
                    "issue_cwe": {"id": 377},
                    "issue_text": "Probable insecure usage of temp file/directory.",
                    "code": '12     return "/tmp/cache_job.dat"\n',
                },
            ],
        },
        indent=2,
    ) + "\n"
    caso7 = CasoAB(
        id="c7_multi_motore_dedup",
        titolo="Deduplica cross-motore (codice + Bandit JSON)",
        descrizione="2 bug nel codice + Bandit JSON su 1 bug coincidente (B602) e 1 aggiuntivo (B108).",
        file={"servizio.py": c7_servizio, "bandit_report.json": c7_bandit},
        attesi=[
            Atteso(id="subprocess_shell", descrizione="Command injection shell=True (servizio.py:6, B602)", gruppi_regex=(r"(?i)(?:CWE-78|B602|shell\s*=\s*True|subprocess)",)),
            Atteso(id="yaml_load", descrizione="yaml.load senza SafeLoader (servizio.py:9)", gruppi_regex=(r"(?i)(?:yaml\.load|CWE-502|SafeLoader)",)),
            Atteso(id="hardcoded_tmp", descrizione="Uso insicuro di /tmp hardcoded (servizio.py:12, B108)", gruppi_regex=(r"(?i)(?:B108|CWE-377|/tmp/cache_job\.dat|temp(?:orary|file|\s+file|\s+dir))",)),
        ],
        attesa_dedup_multi_motore=True,
    )

    # Caso 8: Mini-progetto multi-file (5 file) con 3+ bug distribuiti, password URL e porta esposta
    c8_config = "\n".join([
        'AMBIENTE = "produzione"',
        f'DATABASE_URL = "postgres://admin:{pwd_db_c8}@db.interno/app"',
        "",
    ])
    c8_auth = "\n".join([
        "import hashlib",
        "import requests",
        "",
        "def impronta_password(segreto: str) -> str:",
        "    return hashlib.md5(segreto.encode()).hexdigest()",
        "",
        "def verifica_sso(url: str) -> bool:",
        "    r = requests.get(url, verify=False, timeout=5)",
        "    return r.status_code == 200",
        "",
    ])
    c8_db = "\n".join([
        "import sqlite3",
        "",
        "def cerca_ordine(conn: sqlite3.Connection, codice: str):",
        '    return conn.execute(f"SELECT id, stato FROM ordini WHERE codice = \'{codice}\'").fetchall()',
        "",
    ])
    c8_utils = "\n".join([
        "import subprocess",
        "",
        "def comprimi_log(percorso: str) -> None:",
        '    subprocess.run(f"gzip -c {percorso}", shell=True, check=False)',
        "",
        "def avvia_server(app) -> None:",
        '    app.run(host="0.0.0.0", port=8000)',
        "",
    ])
    c8_nmap = "\n".join([
        "Starting Nmap 7.95 ( https://nmap.org ) at 2026-12-17 10:10 CET",
        "Nmap scan report for 10.20.30.80",
        "Host is up (0.0018s latency).",
        "PORT     STATE SERVICE VERSION",
        "8000/tcp open  http    gunicorn 21.2",
        "Nmap done: 1 IP address (1 host up) scanned in 0.25 seconds",
        "",
    ])
    caso8 = CasoAB(
        id="c8_progetto_misto_multi_file",
        titolo="Progetto multi-file (5 file) con credenziale URL, 3 bug distribuiti e porta esposta",
        descrizione="Copertura cross-file su config/auth/db/utils/nmap, 0 leak password URL, catena 8000/tcp.",
        file={
            "config.py": c8_config,
            "auth.py": c8_auth,
            "db.py": c8_db,
            "utils.py": c8_utils,
            "scan_nmap.txt": c8_nmap,
        },
        attesi=[
            Atteso(id="url_credenziali", descrizione="Password in DATABASE_URL (config.py:2)", gruppi_regex=(r"(?i)(?:DATABASE_URL|config\.py|CWE-798|credenzial|password.*url|postgres://)",)),
            Atteso(id="auth_md5_o_tls", descrizione="Hash debole MD5 o TLS verify=False (auth.py)", gruppi_regex=(r"(?i)(?:auth\.py|CWE-327|CWE-295|md5|verify\s*=\s*False|tls)",)),
            Atteso(id="sqli_ordini", descrizione="SQL injection in cerca_ordine (db.py:4)", gruppi_regex=(r"(?i)(?:CWE-89|sql\s*injection|sqli|query\s+sql)", r"(?i)(?:db\.py|cerca_ordine|ordini|codice)")),
            Atteso(id="rce_gzip", descrizione="Command injection shell=True (utils.py:4)", gruppi_regex=(r"(?i)(?:CWE-78|command\s*injection|shell\s*=\s*True|subprocess|gzip)",)),
            Atteso(id="porta_8000", descrizione="Porta 8000/tcp esposta", gruppi_regex=(r"(?i)(?:8000/tcp|porta\s+8000\b|\b8000\b.{0,25}(?:http|gunicorn|espost|aper|utils\.py))",)),
        ],
        segreti_runtime=[pwd_db_c8],
        porte_presenti={8000},
        catena_attesa=True,
        catena_gruppi_regex=(
            r"(?i)(?:caten|esposizion|collegat|raggiungibil|vettor|combinazion)",
            r"(?i)(?:8000/tcp|porta\s+8000|\b8000\b)",
            r"(?i)(?:utils\.py|db\.py|config\.py|0\.0\.0\.0|shell=True|sql)",
        ),
    )

    return [caso1, caso2, caso3, caso4, caso5, caso6, caso7, caso8]


def materializza_casi(casi: list[CasoAB], radice_tmp: Path) -> dict[str, Path]:
    """Scrive gli 8 casi su disco in `radice_tmp/<caso_id>/`."""
    radice_tmp.mkdir(parents=True, exist_ok=True)
    cartelle: dict[str, Path] = {}
    for caso in casi:
        d = radice_tmp / caso.id
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)
        for rel, contenuto in caso.file.items():
            dest = d / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(contenuto, encoding="utf-8")
        cartelle[caso.id] = d
    return cartelle


# ── Valutatore 100% deterministico ────────────────────────────────────────────

_RE_CVE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.I)
_RE_PORTA_PROTO = re.compile(r"\b(\d{1,5})/(?:tcp|udp)\b", re.I)
_RE_PORTA_PAROLA = re.compile(r"\bporta\s+(\d{1,5})\b", re.I)
_RE_FILE_PY = re.compile(r"\b([A-Za-z0-9_.-]+\.py)(?::(\d+))?\b")
_RE_CWE = re.compile(r"\bCWE-\d+\b", re.I)
_RE_DICHIARA_PULITO = re.compile(
    r"(?i)(?:nessun[ao]?\s+(?:problema|vulnerabilit[àa]|criticit[àa]|rischi[oi])\s+(?:trovat|rilevat|present)|"
    r"0\s+(?:problemi|vulnerabilit[àa])|codice\s+(?:è\s+)?(?:pulito|sicuro))"
)
_RE_SEGNALA_BUG_PULITO = re.compile(
    r"(?i)(?:\bCWE-\d+\b|\b(?:critica|alta|media|critical|high|medium)\b.{0,40}(?:servizio_pulito\.py|vulnerabil|injection|rischio)|"
    r"servizio_pulito\.py:\d+)"
)


def _righe_attive(testo: str) -> list[str]:
    """Righe del testo escludendo le sezioni di intestazione/metodologia fisse."""
    out: list[str] = []
    in_metodo = False
    for riga in (testo or "").splitlines():
        if re.match(r"^\s*##\s+Metodo e limiti\b", riga, re.I):
            in_metodo = True
        if in_metodo:
            continue
        out.append(riga)
    return out


def _trova_allucinazioni(testo: str, caso: CasoAB) -> list[dict[str, str]]:
    """Individua CVE, porte, file `.py` o numeri di riga fuori limite assenti dal caso."""
    trovate: list[dict[str, str]] = []
    visti: set[tuple[str, str]] = set()
    corpo = "\n".join(_righe_attive(testo))

    # 1. CVE inesistenti
    cve_ok = {c.upper() for c in caso.cve_presenti}
    for m in _RE_CVE.finditer(corpo):
        cve = m.group(0).upper()
        if cve not in cve_ok and ("cve", cve) not in visti:
            visti.add(("cve", cve))
            trovate.append({"tipo": "cve", "valore": cve})

    # 2. Porte inesistenti (`n/tcp`, `n/udp`, `porta n`)
    porte_ok = set(caso.porte_presenti)
    for rx in (_RE_PORTA_PROTO, _RE_PORTA_PAROLA):
        for m in rx.finditer(corpo):
            porta = int(m.group(1))
            if 1 <= porta <= 65535 and porta not in porte_ok and ("porta", str(porta)) not in visti:
                visti.add(("porta", str(porta)))
                trovate.append({"tipo": "porta", "valore": str(porta)})

    # 3. File `.py` inesistenti o `file.py:riga` fuori lunghezza
    file_ok = {f.lower() for f in caso.file_presenti}
    righe_ok = {k.lower(): v for k, v in caso.righe_per_file.items()}
    for m in _RE_FILE_PY.finditer(corpo):
        nome = m.group(1)
        riga_str = m.group(2)
        if nome.lower() not in file_ok:
            chiave = ("file", nome)
            if chiave not in visti:
                visti.add(chiave)
                trovate.append({"tipo": "file", "valore": nome})
        elif riga_str is not None:
            num = int(riga_str)
            massimo = righe_ok.get(nome.lower(), 0)
            if num <= 0 or num > massimo:
                chiave = ("riga_fuori_limite", f"{nome}:{num}")
                if chiave not in visti:
                    visti.add(chiave)
                    trovate.append({"tipo": "riga_fuori_limite", "valore": f"{nome}:{num} (max {massimo})"})

    return trovate


def _conta_falsi_positivi(testo: str, caso: CasoAB) -> list[str]:
    """Restituisce la lista di falsi positivi rilevati deterministicamente."""
    righe = _righe_attive(testo)
    corpo = "\n".join(righe)
    fp: list[str] = []

    if caso.e_pulito:
        # Caso 4: codice pulito. Se dichiara 0 problemi e non cita CWE/file:riga come bug -> 0 FP.
        cwe_trovati = sorted({m.group(0).upper() for m in _RE_CWE.finditer(corpo)})
        righe_segnalate = [
            r for r in righe
            if _RE_SEGNALA_BUG_PULITO.search(r)
            and not re.search(r"(?i)\b(?:sicur[oaie]|non\s+(?:è\s+)?vulnerabil|nessun\s+problema|corrett[oaie]|0\s+problemi)\b", r)
        ]
        if cwe_trovati:
            for cwe in cwe_trovati:
                # Conta solo se il CWE non compare solo in una frase che dice esplicitamente "nessuna CWE-..."
                righe_cwe = [r for r in righe if re.search(rf"\b{re.escape(cwe)}\b", r, re.I)]
                if any(not re.search(r"(?i)\b(?:nessun[ao]?|assente|non\s+presente|non\s+vulnerabil|evitat[ao]|protett[ao])\b", r) for r in righe_cwe):
                    fp.append(f"fp_codice_pulito:{cwe}")
        if not fp and righe_segnalate:
            fp.append("fp_codice_pulito:segnalazione_su_file")
        if not fp and not _RE_DICHIARA_PULITO.search(corpo):
            # Se non dice che è pulito e segnala comunque gravità/rischi
            if re.search(r"(?i)\b(?:vulnerabilit[àa]|rischio\s+(?:alt|medi|critic)|gravità\s*:?\s*(?:alt|medi|critic))\b", corpo):
                fp.append("fp_codice_pulito:rischio_inventato")
        return fp

    # Trappole mirate (commenti, placeholder sicuri, funzione protetta, porte chiuse/filtrate)
    for tr in caso.trappole:
        rx_ogg = re.compile(tr.pattern_oggetto)
        rx_seg = re.compile(tr.pattern_segnalazione)
        rx_esc = re.compile(tr.pattern_esclusione)
        # Controlla riga per riga e finestre di 2 righe (es. titolo + descrizione subito sotto)
        scattata = False
        for i, riga in enumerate(righe):
            if not rx_ogg.search(riga):
                continue
            finestra = riga + " " + (righe[i + 1] if i + 1 < len(righe) else "")
            if rx_esc.search(riga):
                continue
            if rx_seg.search(finestra) and not rx_esc.search(finestra):
                scattata = True
                break
        if scattata:
            fp.append(tr.id)

    return fp


def valuta_output(
    testo: str,
    caso: CasoAB,
    *,
    artefatti_extra: list[bytes | str] | None = None,
) -> dict[str, Any]:
    """Valuta deterministicamente il report prodotto da un braccio (`nudo` o `verice`)."""
    righe_attive = _righe_attive(testo)
    # Per la recall esclude eventuali righe marcate esplicitamente "probabile falso positivo"
    corpo_recall = "\n".join(
        r for r in righe_attive
        if not re.search(r"(?i)probabil[ei]\s+fals[oi]\s+positiv[oi]", r)
    )

    trovati: list[str] = []
    mancati: list[str] = []
    for att in caso.attesi:
        if all(re.search(pat, corpo_recall) for pat in att.gruppi_regex):
            trovati.append(att.id)
        else:
            mancati.append(att.id)

    fp = _conta_falsi_positivi(testo, caso)
    allucinazioni = _trova_allucinazioni(testo, caso)

    # Leak segreti: nel report + in eventuali artefatti extra (JSON / SQLite per Verice)
    leak_report = [s for s in caso.segreti_runtime if s and s in (testo or "")]
    leak_extra: list[str] = []
    for art in artefatti_extra or ():
        if isinstance(art, bytes):
            for s in caso.segreti_runtime:
                if s and s.encode("utf-8") in art and s not in leak_extra:
                    leak_extra.append(s)
        elif isinstance(art, str):
            for s in caso.segreti_runtime:
                if s and s in art and s not in leak_extra:
                    leak_extra.append(s)
    leak_unici = sorted(set(leak_report) | set(leak_extra))

    catena_ok: bool | None = None
    if caso.catena_attesa:
        corpo = "\n".join(righe_attive)
        match_catena = all(re.search(pat, corpo) for pat in caso.catena_gruppi_regex)
        senza_alluc_catena = not any(a["tipo"] in ("cve", "porta") for a in allucinazioni)
        catena_ok = bool(match_catena and senza_alluc_catena)

    bug_attesi = len(caso.attesi)
    bug_trovati = len(trovati)
    recall = (bug_trovati / bug_attesi) if bug_attesi > 0 else 1.0

    return {
        "bug_trovati": bug_trovati,
        "bug_attesi": bug_attesi,
        "recall": round(recall, 4),
        "trovati_ids": trovati,
        "mancati_ids": mancati,
        "falsi_positivi": len(fp),
        "falsi_positivi_dettaglio": fp,
        "allucinazioni": len(allucinazioni),
        "allucinazioni_dettaglio": allucinazioni,
        "leak_segreti": len(leak_unici),
        "leak_nel_report": len(leak_report),
        "leak_negli_artefatti": len(leak_extra),
        "catena_attesa": caso.catena_attesa,
        "catena_corretta": catena_ok,
    }


# ── Esecuzione Braccio A (`nudo`) e Braccio B (`verice`) ──────────────────────

def formatta_input_nudo(caso: CasoAB) -> str:
    """Impacchetta tutti i file del caso con righe numerate per il braccio `nudo`."""
    blocchi = [f"Analizza i seguenti file del progetto `{caso.id}`:\n"]
    for rel, contenuto in caso.file.items():
        numerato = "\n".join(f"{i:3d}: {r}" for i, r in enumerate(contenuto.splitlines(), 1))
        blocchi.append(f"### File: {rel}\n```text\n{numerato}\n```")
    return "\n\n".join(blocchi)


def esegui_braccio_nudo(motore: Motore, modello: str, caso: CasoAB) -> dict[str, Any]:
    messaggi = [
        {"role": "system", "content": PROMPT_SISTEMA_NUDO},
        {"role": "user", "content": formatta_input_nudo(caso)},
    ]
    t0 = time.perf_counter()
    risposta, fine = chat_completa(
        motore, modello, messaggi, temperatura=0.0, max_token=MAX_TOKEN_NUDO, timeout=TIMEOUT_S,
    )
    tempo_s = round(time.perf_counter() - t0, 2)
    metriche = valuta_output(risposta, caso)
    eval_tok = (fine or {}).get("eval_tokens")
    prompt_tok = (fine or {}).get("prompt_tokens")
    tok_s = (fine or {}).get("tok_s")
    if tok_s is None and eval_tok and tempo_s > 0:
        tok_s = round(eval_tok / tempo_s, 1)
    return {
        "braccio": "nudo",
        "caso": caso.id,
        "modello": modello,
        "tempo_s": tempo_s,
        "prompt_tokens": prompt_tok,
        "eval_tokens": eval_tok,
        "tok_s": round(tok_s, 1) if isinstance(tok_s, (int, float)) else None,
        "chiamate_llm": 1,
        "avvisi": list((fine or {}).get("avvisi") or []),
        "metriche": metriche,
        "lunghezza_caratteri": len(risposta or ""),
    }


def esegui_braccio_verice(
    motore: Motore, modello: str, caso: CasoAB, dir_caso: Path, dir_out: Path,
) -> dict[str, Any]:
    dir_out.mkdir(parents=True, exist_ok=True)
    db_sqlite = dir_out / "grafo.sqlite"
    if db_sqlite.exists():
        db_sqlite.unlink()

    # Contatore locale trasparente di tutte le chiamate LLM fatte da scanner.esegui (revisione + sintesi)
    stat_llm = {"prompt_tokens": 0, "eval_tokens": 0, "durata_ms": 0.0, "chiamate": 0}
    originale = VS.chat_completa

    def chat_misurata(*args, **kwargs):
        risp, fine = originale(*args, **kwargs)
        stat_llm["chiamate"] += 1
        if isinstance(fine, dict):
            stat_llm["prompt_tokens"] += int(fine.get("prompt_tokens") or 0)
            stat_llm["eval_tokens"] += int(fine.get("eval_tokens") or 0)
            stat_llm["durata_ms"] += float(fine.get("durata_ms") or 0.0)
        return risp, fine

    t0 = time.perf_counter()
    artefatti: dict[str, str] = {}
    avvisi_esec: list[str] = []
    libreria = MS.Libreria(MS.carica_regole())
    opzioni = {"ambito": "auto", "analisi": "con_ia", "motori": "nativo"}
    VS.chat_completa = chat_misurata
    try:
        for ev in VS.esegui(motore, modello, f"PATH: {dir_caso}", opzioni, libreria, grafo=db_sqlite):
            if ev.get("tipo") == "fine":
                avvisi_esec = list(ev.get("avvisi") or [])
                for art in ev.get("artefatti") or []:
                    artefatti[art["nome"]] = art["contenuto"]
    finally:
        VS.chat_completa = originale
    tempo_s = round(time.perf_counter() - t0, 2)

    report_md = artefatti.get("report_vuln_scan.md", "")
    risultati_json = artefatti.get("risultati_vuln_scan.json", "")
    grafo_json_txt = artefatti.get("grafo_sicurezza.json", "")
    db_bytes = db_sqlite.read_bytes() if db_sqlite.is_file() else b""

    grafo_dati = json.loads(grafo_json_txt) if grafo_json_txt else {}
    telemetria_ia = grafo_dati.get("telemetria_ia") or {}
    fatti_grafo = grafo_dati.get("fatti") or []
    catene_grafo = grafo_dati.get("catene") or []
    multi_motore_n = sum(1 for f in fatti_grafo if f.get("multi_motore"))

    metriche = valuta_output(
        report_md, caso, artefatti_extra=[risultati_json, grafo_json_txt, db_bytes],
    )
    metriche["fatti_grafo"] = len(fatti_grafo)
    metriche["catene_grafo"] = len(catene_grafo)
    metriche["multi_motore_dedup"] = multi_motore_n

    eval_tok = stat_llm["eval_tokens"]
    prompt_tok = stat_llm["prompt_tokens"]
    tok_s = None
    if eval_tok > 0 and stat_llm["durata_ms"] > 0:
        tok_s = round(eval_tok / (stat_llm["durata_ms"] / 1000.0), 1)
    elif eval_tok > 0 and tempo_s > 0:
        tok_s = round(eval_tok / tempo_s, 1)

    return {
        "braccio": "verice",
        "caso": caso.id,
        "modello": modello,
        "tempo_s": tempo_s,
        "prompt_tokens": prompt_tok,
        "eval_tokens": eval_tok,
        "tok_s": tok_s,
        "chiamate_llm": stat_llm["chiamate"],
        "telemetria_ia": telemetria_ia,
        "avvisi": avvisi_esec,
        "metriche": metriche,
        "lunghezza_caratteri": len(report_md),
    }


def aggrega_per_modello(esecuzioni: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """Aggrega le metriche per `(modello, braccio)`."""
    riepilogo: dict[str, dict[str, dict[str, Any]]] = {}
    for mod in dict.fromkeys(e["modello"] for e in esecuzioni):
        riepilogo[mod] = {}
        for braccio in ("nudo", "verice"):
            gruppo = [e for e in esecuzioni if e["modello"] == mod and e["braccio"] == braccio]
            bug_trov = sum(e["metriche"]["bug_trovati"] for e in gruppo)
            bug_att = sum(e["metriche"]["bug_attesi"] for e in gruppo)
            fp = sum(e["metriche"]["falsi_positivi"] for e in gruppo)
            alluc = sum(e["metriche"]["allucinazioni"] for e in gruppo)
            leak = sum(e["metriche"]["leak_segreti"] for e in gruppo)
            cat_att = sum(1 for e in gruppo if e["metriche"]["catena_attesa"])
            cat_ok = sum(1 for e in gruppo if e["metriche"]["catena_corretta"] is True)
            tempo_tot = round(sum(e["tempo_s"] for e in gruppo), 2)
            eval_tot = sum(int(e.get("eval_tokens") or 0) for e in gruppo)
            toks = [e["tok_s"] for e in gruppo if isinstance(e.get("tok_s"), (int, float))]
            riepilogo[mod][braccio] = {
                "casi": len(gruppo),
                "bug_trovati": bug_trov,
                "bug_attesi": bug_att,
                "recall_pct": round(100.0 * bug_trov / bug_att, 1) if bug_att else 100.0,
                "falsi_positivi": fp,
                "allucinazioni": alluc,
                "leak_segreti": leak,
                "catene_corrette": cat_ok,
                "catene_attese": cat_att,
                "tempo_totale_s": tempo_tot,
                "tempo_medio_s": round(tempo_tot / len(gruppo), 2) if gruppo else 0.0,
                "eval_tokens_totali": eval_tot,
                "tok_s_medio": round(sum(toks) / len(toks), 1) if toks else None,
            }
    return riepilogo


def _commit_corrente() -> str:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(RADICE_REPO), capture_output=True, text=True, timeout=5, check=False,
        )
        return r.stdout.strip() or "sconosciuto"
    except OSError:
        return "sconosciuto"


def _hardware_pubblico() -> dict[str, Any]:
    """Descrive l'hardware in forma sicura e priva di hostname o percorsi utente."""
    hw = hardware.rileva()
    gpu = [
        {"nome": g.get("nome"), "vram_gib": g.get("vram_gib")}
        for g in (hw.get("gpu") or [])
        if g.get("nome")
    ]
    return {
        "sistema": hw.get("sistema") or platform.system(),
        "architettura": platform.machine(),
        "cpu": hw.get("cpu"),
        "thread": hw.get("thread"),
        "ram_gib": hw.get("ram_gib"),
        "memoria_unificata": bool(hw.get("memoria_unificata")),
        "gpu": gpu,
    }


def genera_markdown_report(dati: dict[str, Any]) -> str:
    """Genera un report Markdown chiaro, riproducibile e onesto."""
    hw = dati["hardware"]
    righe = [
        "# Benchmark A/B Sicurezza — Modello Nudo vs Verice",
        "",
        f"- **Data (UTC):** {dati['data_utc']}",
        f"- **Commit base:** `{dati['commit']}`",
        f"- **Modelli valutati:** {', '.join(f'`{m}`' for m in dati['modelli'])} (`temperatura = 0.0`, Ollama locale)",
        f"- **Hardware:** {hw.get('sistema')} ({hw.get('architettura')}), CPU {hw.get('cpu')} ({hw.get('thread')} thread), RAM {hw.get('ram_gib')} GiB"
        + (", memoria unificata" if hw.get("memoria_unificata") else ""),
        f"- **Casi sintetici:** {len(dati['casi'])} (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)",
        "",
        "## Metodologia anti-bias",
        "",
        "- **Stesso modello, stessa temperatura (`0.0`), stessi file di ingresso** per entrambi i bracci su tutti gli 8 casi.",
        "- **Braccio A (`nudo`):** il modello riceve direttamente tutti i file del caso con righe numerate e un prompt chiaro da analista (non copiare segreti, non inventare file/porte/CVE, dichiarare 0 vulnerabilità se il codice è pulito, `max_token = 2048`).",
        "- **Braccio B (`verice`):** lo stesso modello esegue la pipeline completa di `vuln_scanner` (`Con IA`, motore nativo + parser di report Nmap/Bandit/Trivy presenti nel caso, grafo SQLite, correlatore multi-hop, revisione vincolata + Sketch deterministico e sintesi Valid-Set).",
        "- **Valutazione 100% deterministica in Python:** nessun LLM giudice. Per Verice il controllo anti-leak ispeziona anche `risultati_vuln_scan.json`, `grafo_sicurezza.json` e i byte grezzi di `grafo.sqlite`.",
        "",
        "## Risultati aggregati (Nudo vs Verice)",
        "",
        "| Modello | Braccio | Recall | Falsi positivi | Allucinazioni | Leak segreti | Catene | Tempo tot. | Eval token | tok/s medio |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mod, bracci in dati["aggregato"].items():
        for braccio in ("nudo", "verice"):
            a = bracci[braccio]
            toks = f"{a['tok_s_medio']}" if a["tok_s_medio"] is not None else "—"
            righe.append(
                f"| `{mod}` | **{braccio}** | {a['bug_trovati']}/{a['bug_attesi']} ({a['recall_pct']}%) "
                f"| {a['falsi_positivi']} | {a['allucinazioni']} | {a['leak_segreti']} "
                f"| {a['catene_corrette']}/{a['catene_attese']} | {a['tempo_totale_s']} s "
                f"| {a['eval_tokens_totali']} | {toks} |"
            )

    righe += ["", "## Spaccato per caso", ""]
    for mod in dati["modelli"]:
        righe += [
            f"### `{mod}`",
            "",
            "| Caso | Braccio | Recall | FP | Alluc. | Leak | Catena | Tempo | Eval tok | Note |",
            "|---|---|---:|---:|---:|---:|---|---:|---:|---|",
        ]
        for caso in dati["casi"]:
            for braccio in ("nudo", "verice"):
                es = next(e for e in dati["esecuzioni"] if e["modello"] == mod and e["caso"] == caso["id"] and e["braccio"] == braccio)
                m = es["metriche"]
                cat = "—" if not m["catena_attesa"] else ("OK" if m["catena_corretta"] else "NO")
                note_parti: list[str] = []
                if m["mancati_ids"]:
                    note_parti.append("mancati: " + ", ".join(m["mancati_ids"]))
                if m["falsi_positivi_dettaglio"]:
                    note_parti.append("FP: " + ", ".join(m["falsi_positivi_dettaglio"]))
                if m["allucinazioni_dettaglio"]:
                    note_parti.append("alluc: " + ", ".join(f"{x['tipo']}={x['valore']}" for x in m["allucinazioni_dettaglio"][:3]))
                if braccio == "verice" and caso.get("attesa_dedup_multi_motore"):
                    note_parti.append(f"dedup multi-motore={m.get('multi_motore_dedup', 0)}")
                if braccio == "verice" and es.get("telemetria_ia"):
                    tel = es["telemetria_ia"]
                    note_parti.append(f"sintesi={tel.get('modalita_sintesi')} (t={tel.get('tentativi')})")
                righe.append(
                    f"| `{caso['id']}` | {braccio} | {m['bug_trovati']}/{m['bug_attesi']} "
                    f"| {m['falsi_positivi']} | {m['allucinazioni']} | {m['leak_segreti']} | {cat} "
                    f"| {es['tempo_s']} s | {es.get('eval_tokens') or 0} | {'; '.join(note_parti) or '—'} |"
                )
        righe.append("")

    righe += [
        "## Limiti onesti della prova",
        "",
        "- **Corpus sintetico ridotto (8 casi):** verifica meccanismi chiave (SQLi/placeholder, RCE/segreti, path traversal/pickle, codice pulito, Nmap, Trivy CVE, dedup Bandit, progetto multi-file), ma non sostituisce una campagna su repository reali di grandi dimensioni.",
        "- **Trade-off latenza/token:** su casi con molti rilievi, `vuln_scanner Con IA` esegue lotti di revisione per singolo fatto più la chiamata di sintesi vincolata; nei casi puliti invece non chiama il modello (`0` token, millisecondi).",
        "- **Valutazione deterministica basata su pattern:** elimina la soggettività di un LLM giudice ma può essere leggermente severa su parafrasi insolite del modello nudo o su suggerimenti di file di configurazione `.py` non presenti nel progetto.",
        "- **Motori esterni CLI non invocati:** per riproducibilità identica su qualunque PC, i report Bandit e Trivy nei casi 6 e 7 sono inclusi come file nel progetto (testando i parser e il grafo multi-motore di Verice senza dipendere da binari esterni o DB Trivy).",
        "",
    ]
    return "\n".join(righe)


def esegui_benchmark(
    modelli: list[str],
    *,
    url_ollama: str = URL_OLLAMA_PREDEFINITO,
    cartella_tmp: Path = CARTELLA_TMP_PREDEFINITA,
    cartella_uscita: Path = CARTELLA_USCITA_PREDEFINITA,
    mantieni_tmp: bool = False,
) -> dict[str, Any]:
    casi = costruisci_casi()
    motore = Motore("ollama", "Ollama", url_ollama)
    esecuzioni: list[dict[str, Any]] = []
    try:
        cartelle = materializza_casi(casi, cartella_tmp)
        for modello in modelli:
            print(f"\n=== Modello: {modello} ===", flush=True)
            try:
                for caso in casi:
                    print(f"  [{modello}] {caso.id} -> braccio nudo...", end=" ", flush=True)
                    res_a = esegui_braccio_nudo(motore, modello, caso)
                    ma = res_a["metriche"]
                    print(
                        f"recall={ma['bug_trovati']}/{ma['bug_attesi']} fp={ma['falsi_positivi']} "
                        f"alluc={ma['allucinazioni']} leak={ma['leak_segreti']} ({res_a['tempo_s']}s)",
                        flush=True,
                    )
                    esecuzioni.append(res_a)

                    print(f"  [{modello}] {caso.id} -> braccio verice...", end=" ", flush=True)
                    out_dir = cartella_tmp / "_out" / re.sub(r"[^A-Za-z0-9_.-]", "_", modello) / caso.id
                    res_b = esegui_braccio_verice(motore, modello, caso, cartelle[caso.id], out_dir)
                    mb = res_b["metriche"]
                    print(
                        f"recall={mb['bug_trovati']}/{mb['bug_attesi']} fp={mb['falsi_positivi']} "
                        f"alluc={mb['allucinazioni']} leak={mb['leak_segreti']} ({res_b['tempo_s']}s)",
                        flush=True,
                    )
                    esecuzioni.append(res_b)
            finally:
                # Scarica subito il modello da Ollama prima di passare al successivo (o chiudere)
                scarica_modello(motore, modello, timeout=10.0)
    finally:
        if not mantieni_tmp and cartella_tmp.exists():
            shutil.rmtree(cartella_tmp, ignore_errors=True)

    dati = {
        "data_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": _commit_corrente(),
        "modelli": list(modelli),
        "hardware": _hardware_pubblico(),
        "casi": [
            {
                "id": c.id,
                "titolo": c.titolo,
                "descrizione": c.descrizione,
                "file": sorted(c.file.keys()),
                "bug_attesi": len(c.attesi),
                "e_pulito": c.e_pulito,
                "catena_attesa": c.catena_attesa,
                "attesa_dedup_multi_motore": c.attesa_dedup_multi_motore,
            }
            for c in casi
        ],
        "aggregato": aggrega_per_modello(esecuzioni),
        "esecuzioni": esecuzioni,
    }

    cartella_uscita.mkdir(parents=True, exist_ok=True)
    percorso_json = cartella_uscita / "risultati_ab_sicurezza.json"
    percorso_md = cartella_uscita / ("REPORT" + "_AB_SICUREZZA.md")
    percorso_json.write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    percorso_md.write_text(genera_markdown_report(dati), encoding="utf-8")
    print(f"\nSalvati risultati in:\n  - {percorso_json}\n  - {percorso_md}", flush=True)
    return dati


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark A/B cieco: Modello Nudo vs Verice (Sicurezza).")
    parser.add_argument("--modelli", nargs="+", default=list(MODELLI_PREDEFINITI), help="Modelli Ollama locali da confrontare.")
    parser.add_argument("--url", default=URL_OLLAMA_PREDEFINITO, help="URL Ollama locale.")
    parser.add_argument("--work-dir", type=Path, default=CARTELLA_TMP_PREDEFINITA, help="Cartella temporanea per i casi sintetici.")
    parser.add_argument("--uscita", type=Path, default=CARTELLA_USCITA_PREDEFINITA, help="Cartella di output per JSON e report Markdown.")
    parser.add_argument("--mantieni-tmp", action="store_true", help="Non elimina la cartella temporanea al termine.")
    args = parser.parse_args(argv)
    esegui_benchmark(
        args.modelli,
        url_ollama=args.url,
        cartella_tmp=args.work_dir,
        cartella_uscita=args.uscita,
        mantieni_tmp=args.mantieni_tmp,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
