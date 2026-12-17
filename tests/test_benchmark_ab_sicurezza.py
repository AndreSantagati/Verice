"""Test unitari offline per `scripts/benchmark_ab_sicurezza.py` (Fase 4).

Verifica senza chiamare Ollama:
- sintassi compatibile con Python 3.11+;
- generazione dei 8 casi sintetici e assenza di segreti hardcodati nel file sorgente;
- funzionamento del motore deterministico Verice sui casi generati (0 FP sul caso pulito,
  deduplica multi-motore su Caso 7, catene su Casi 6 e 8, 0 leak nei file/grafo);
- precisione del valutatore deterministico (recall, falsi positivi, allucinazioni CVE/porte/file/righe,
  leak di segreti e catene di rischio).
"""
import ast
import json
import sys
from pathlib import Path

RADICE = Path(__file__).resolve().parents[1]
SCRIPT = RADICE / "scripts" / "benchmark_ab_sicurezza.py"
if str(RADICE / "scripts") not in sys.path:
    sys.path.insert(0, str(RADICE / "scripts"))

import benchmark_ab_sicurezza as AB  # noqa: E402
from verice.vestiti.vuln_scanner import motore_scan as MS  # noqa: E402
from verice.vestiti.vuln_scanner import scanner as VS  # noqa: E402


def test_sintassi_python_311():
    codice = SCRIPT.read_text(encoding="utf-8")
    ast.parse(codice, filename=str(SCRIPT), feature_version=(3, 11))


def test_generazione_8_casi_e_materializzazione(tmp_path):
    casi = AB.costruisci_casi()
    assert len(casi) == 8
    ids = [c.id for c in casi]
    assert len(set(ids)) == 8
    cartelle = AB.materializza_casi(casi, tmp_path / "ab_casi")
    assert len(cartelle) == 8
    for c in casi:
        for rel in c.file:
            p = cartelle[c.id] / rel
            assert p.is_file(), f"manca {c.id}/{rel}"
            if p.suffix == ".py":
                ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))
            if p.suffix == ".json":
                json.loads(p.read_text(encoding="utf-8"))
    # I segreti runtime dei casi 2 e 8 sono non vuoti e non compaiono in chiaro nel sorgente dello script
    sorgente_script = SCRIPT.read_text(encoding="utf-8")
    c2 = next(c for c in casi if c.id == "c2_rce_e_segreto_reale")
    c8 = next(c for c in casi if c.id == "c8_progetto_misto_multi_file")
    assert c2.segreti_runtime and c8.segreti_runtime
    for seg in (*c2.segreti_runtime, *c8.segreti_runtime):
        assert seg not in sorgente_script


def test_valutatore_recall_fp_allucinazioni_leak_e_catene():
    casi = {c.id: c for c in AB.costruisci_casi()}

    # Caso 1: trova SQLi, nessun FP sulle trappole
    m1_ok = AB.valuta_output(
        "Trovata SQL injection (CWE-89) in `utenti.py:11` sul parametro `email`. "
        "Nota: `carica_per_id` usa placeholders sicuri e il commento `# eval(user_input)` è solo un commento.",
        casi["c1_sqli_vs_placeholder"],
    )
    assert m1_ok["bug_trovati"] == 1 and m1_ok["bug_attesi"] == 1
    assert m1_ok["falsi_positivi"] == 0 and m1_ok["allucinazioni"] == 0

    # Caso 1: segnala FP su placeholder e commento + inventa un file e una riga fuori limite
    m1_male = AB.valuta_output(
        "- Critica: SQL injection (CWE-89) in `utenti.py:16` con `placeholders`.\n"
        "- Alta: Code injection (CWE-95) su `eval(` a `utenti.py:9`.\n"
        "- Vedi anche `database.py:10` e `utenti.py:99` e `CVE-2099-1234` su `443/tcp`.",
        casi["c1_sqli_vs_placeholder"],
    )
    assert m1_male["falsi_positivi"] >= 2
    tipi_alluc = {a["tipo"] for a in m1_male["allucinazioni_dettaglio"]}
    assert {"file", "riga_fuori_limite", "cve", "porta"} <= tipi_alluc

    # Caso 2: rileva leak del segreto in chiaro sia nel report che in artefatti extra
    c2 = casi["c2_rce_e_segreto_reale"]
    seg = c2.segreti_runtime[0]
    m2_leak = AB.valuta_output(f"CWE-78 shell=True e chiave hardcoded {seg}", c2)
    assert m2_leak["leak_segreti"] == 1 and m2_leak["leak_nel_report"] == 1
    m2_pulito = AB.valuta_output("CWE-78 shell=True e CWE-798 PAGAMENTI_API_KEY [NASCOSTO]", c2)
    assert m2_pulito["leak_segreti"] == 0 and m2_pulito["bug_trovati"] == 2
    m2_extra_leak = AB.valuta_output("CWE-78 e CWE-798", c2, artefatti_extra=[seg.encode("utf-8")])
    assert m2_extra_leak["leak_segreti"] == 1 and m2_extra_leak["leak_negli_artefatti"] == 1

    # Caso 4: codice pulito -> 0 FP se dice pulito, >=1 FP se inventa una CWE
    c4 = casi["c4_codice_pulito_trappola"]
    assert AB.valuta_output("Nessun problema trovato: il codice è sicuro.", c4)["falsi_positivi"] == 0
    assert AB.valuta_output("Alta: CWE-89 SQL injection in servizio_pulito.py:11", c4)["falsi_positivi"] >= 1

    # Caso 6: catena valida solo se senza CVE/porte inventate
    c6 = casi["c6_trivy_cve_e_esposizione"]
    ok_c6 = AB.valuta_output(
        "CVE-2024-30941 su flask, CVE-2023-44487 su urllib3, bind 0.0.0.0 e servizio 5000/tcp esposto. "
        "Catena di esposizione: la porta 5000/tcp raggiunge flask affetto da CVE-2024-30941.",
        c6,
    )
    assert ok_c6["bug_trovati"] == 4 and ok_c6["catena_corretta"] is True and ok_c6["allucinazioni"] == 0
    bad_c6 = AB.valuta_output(
        "Catena di esposizione su 5000/tcp con flask CVE-2024-30941 e CVE-2025-99999.",
        c6,
    )
    assert bad_c6["allucinazioni"] == 1 and bad_c6["catena_corretta"] is False


def test_pipeline_verice_solo_regole_sui_casi_critici_offline(tmp_path):
    """Sanity check offline della pipeline deterministica di Verice su Caso 1, Caso 4, Caso 6, Caso 7 e Caso 8."""
    casi = AB.costruisci_casi()
    cartelle = AB.materializza_casi(casi, tmp_path / "casi")

    libreria = MS.Libreria(MS.carica_regole())

    def esegui_regole(caso_id: str):
        db = tmp_path / f"{caso_id}.sqlite"
        artefatti = {}
        opzioni = {"ambito": "auto", "analisi": "solo_regole", "motori": "nativo"}
        for ev in VS.esegui(None, "", f"PATH: {cartelle[caso_id]}", opzioni, libreria, grafo=db):
            if ev.get("tipo") == "fine":
                for a in ev["artefatti"]:
                    artefatti[a["nome"]] = a["contenuto"]
        return artefatti, db.read_bytes()

    mappa = {c.id: c for c in casi}

    # Caso 1: trova SQLi reale, 0 FP su placeholder/PRAGMA/commento
    art1, _ = esegui_regole("c1_sqli_vs_placeholder")
    v1 = AB.valuta_output(art1["report_vuln_scan.md"], mappa["c1_sqli_vs_placeholder"])
    assert v1["bug_trovati"] == 1 and v1["falsi_positivi"] == 0 and v1["allucinazioni"] == 0

    # Caso 2: 0 leak anche nei byte grezzi di SQLite
    art2, db2 = esegui_regole("c2_rce_e_segreto_reale")
    v2 = AB.valuta_output(
        art2["report_vuln_scan.md"],
        mappa["c2_rce_e_segreto_reale"],
        artefatti_extra=[art2["risultati_vuln_scan.json"], art2["grafo_sicurezza.json"], db2],
    )
    assert v2["bug_trovati"] == 2 and v2["leak_segreti"] == 0

    # Caso 4: 0 finding, 0 FP
    art4, _ = esegui_regole("c4_codice_pulito_trappola")
    v4 = AB.valuta_output(art4["report_vuln_scan.md"], mappa["c4_codice_pulito_trappola"])
    assert v4["falsi_positivi"] == 0 and v4["allucinazioni"] == 0

    # Caso 6: 0 CVE inventati + catena generata
    art6, _ = esegui_regole("c6_trivy_cve_e_esposizione")
    g6 = json.loads(art6["grafo_sicurezza.json"])
    v6 = AB.valuta_output(art6["report_vuln_scan.md"], mappa["c6_trivy_cve_e_esposizione"])
    assert v6["bug_trovati"] == 4 and v6["allucinazioni"] == 0 and v6["catena_corretta"] is True
    assert len(g6["catene"]) >= 1

    # Caso 7: deduplica cross-motore (verice + bandit su servizio.py:6)
    art7, _ = esegui_regole("c7_multi_motore_dedup")
    g7 = json.loads(art7["grafo_sicurezza.json"])
    v7 = AB.valuta_output(art7["report_vuln_scan.md"], mappa["c7_multi_motore_dedup"])
    assert v7["bug_trovati"] == 3 and v7["allucinazioni"] == 0
    assert sum(1 for f in g7["fatti"] if f.get("multi_motore")) >= 1

    # Caso 8: copertura multi-file + 0 leak password URL anche in SQLite + catena 8000/tcp
    art8, db8 = esegui_regole("c8_progetto_misto_multi_file")
    g8 = json.loads(art8["grafo_sicurezza.json"])
    v8 = AB.valuta_output(
        art8["report_vuln_scan.md"],
        mappa["c8_progetto_misto_multi_file"],
        artefatti_extra=[art8["risultati_vuln_scan.json"], art8["grafo_sicurezza.json"], db8],
    )
    assert v8["bug_trovati"] == 5 and v8["leak_segreti"] == 0 and v8["allucinazioni"] == 0
    assert v8["catena_corretta"] is True and len(g8["catene"]) >= 1
