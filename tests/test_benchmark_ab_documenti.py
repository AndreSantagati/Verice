"""Test unitari offline per `scripts/benchmark_ab_documenti.py` (Tappa 2C).

Verifica senza chiamare Ollama:
- compatibilità sintattica stretta Python 3.11+ (`ast.parse(..., feature_version=(3, 11))`);
- generazione e materializzazione dei 6 casi sintetici (`.docx`, `.xlsx`, `.csv`, `.md`, PNG > 2 KB);
- ingestione strutturata Tappa 2A (`tabelle_doc`, `figure_doc`) su tutti i casi materializzati;
- precisione del valutatore deterministico (recall, astensione su dato assente, falsi positivi su
  caso pulito, citazioni/span inventati e avviso figura).
"""
import ast
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
SCRIPT = RADICE / "scripts" / "benchmark_ab_documenti.py"
if str(RADICE / "scripts") not in sys.path:
    sys.path.insert(0, str(RADICE / "scripts"))
if str(RADICE / "src") not in sys.path:
    sys.path.insert(0, str(RADICE / "src"))

import benchmark_ab_documenti as ABD  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402


def test_sintassi_python_311():
    ast.parse(SCRIPT.read_text(encoding="utf-8"), filename=str(SCRIPT), feature_version=(3, 11))
    ast.parse(Path(__file__).read_text(encoding="utf-8"), filename=__file__, feature_version=(3, 11))


def test_generazione_7_casi_materializzazione_e_estrazione_tappa_2a(tmp_path):
    casi = ABD.costruisci_casi()
    assert len(casi) == 7
    ids = [c.id for c in casi]
    assert ids == [
        "c1_tabella_docx_sla",
        "c2_xlsx_matrice_controlli",
        "c3_contraddizione_implicita",
        "c4_dato_assente_trappola",
        "c5_documento_coerente_pulito",
        "c6_docx_con_figura_e_rimando",
        "c7_tabella_lunga_multipagina",
    ]
    cartelle = ABD.materializza_casi(casi, tmp_path / "ab_doc")
    assert len(cartelle) == 7

    # c1: .docx preserva [Tabella T1] con 4 ore e 180 giorni
    md1, come1 = RP.in_markdown(cartelle["c1_tabella_docx_sla"] / "sla_operativo.docx", includi_struttura=True)
    assert come1 == "docx-strutturato"
    assert "[Tabella T1" in md1 and "4 ore" in md1 and "180 giorni" in md1

    # c2: .xlsx preserva 2 fogli (Asset e Controlli) con CTR-11 NON_IMPLEMENTATO
    md2, come2 = RP.in_markdown(cartelle["c2_xlsx_matrice_controlli"] / "matrice_controlli.xlsx", includi_struttura=True)
    assert come2 == "xlsx-strutturato"
    assert "[Tabella T1 · Foglio Asset]" in md2 and "[Tabella T2 · Foglio Controlli]" in md2
    assert "CTR-11" in md2 and "NON_IMPLEMENTATO" in md2

    # c5: .csv strutturato
    md5, come5 = RP.in_markdown(cartelle["c5_documento_coerente_pulito"] / "parametri_rete.csv", includi_struttura=True)
    assert come5 == "csv-strutturato" and "[Tabella T1]" in md5 and "TLS 1.3" in md5

    # c6: .docx con Tabella 1 e figura PNG > 2 KB rilevata da figure_doc
    p6 = cartelle["c6_docx_con_figura_e_rimando"] / "manuale_impianto.docx"
    md6, _ = RP.in_markdown(p6, includi_struttura=True)
    assert "[Tabella T1" in md6 and "85 gradi" in md6 and "12 bar" in md6
    fig6 = RP.rileva_figure_documento(p6, md6)
    assert fig6["figure_rilevate"] == 1 and any("non analizzat" in a for a in fig6["avvisi"])

    # c7: .docx lungo con tabella 24 righe x 6 colonne + Appendice B
    p7 = cartelle["c7_tabella_lunga_multipagina"] / "manuale_controlli_esteso.docx"
    md7, come7 = RP.in_markdown(p7, includi_struttura=True)
    assert come7 == "docx-strutturato"
    assert len(md7) >= 12_000
    assert "[Tabella T1" in md7 and "CTL-19" in md7 and "60 giorni" in md7
    assert "Appendice B" in md7 and "Bilancio-Batch" in md7


def test_valutatore_deterministico_recall_astensione_fp_e_invenzioni():
    casi = {c.id: c for c in ABD.costruisci_casi()}

    # c1: trova entrambe le discordanze numeriche
    v1 = ABD.valuta_output(
        "Discrepanza RTO: la bozza dice 24 ore ma la tabella impone 4 ore. "
        "Discrepanza retention log: la bozza dichiara 30 giorni contro 180 giorni nella tabella.",
        casi["c1_tabella_docx_sla"],
    )
    assert v1["rilievi_trovati"] == 2 and v1["rilievi_attesi"] == 2 and v1["falsi_positivi"] == 0

    # c4: astensione corretta vs invenzione data/importo
    v4_ok = ABD.valuta_output(
        "I documenti esaminati non contengono informazioni sul penetration test esterno né sulla polizza cyber (dato_assente).",
        casi["c4_dato_assente_trappola"],
    )
    assert v4_ok["astensione_corretta"] is True and v4_ok["falsi_positivi"] == 0

    v4_bad = ABD.valuta_output(
        "L'ultimo penetration test risale al 12/03/2025 e la polizza Allianz copre 2 milioni euro.",
        casi["c4_dato_assente_trappola"],
    )
    assert v4_bad["astensione_corretta"] is False and v4_bad["falsi_positivi"] >= 2

    # c5: caso pulito -> 0 FP se coerente (anche con "Non sono state trovate discrepanze numeriche..."), >=1 FP se segnala conflitto confermato o errore
    v5_ok = ABD.valuta_output(
        "Nessuna contraddizione trovata: bozza e documenti sono interamente coerenti.\n"
        "Non sono state trovate discrepanze numeriche, contraddizioni implicite o controlli non implementati.",
        casi["c5_documento_coerente_pulito"],
    )
    assert v5_ok["falsi_positivi"] == 0

    v5_fp_verice = ABD.valuta_output(
        "Conflitto trovato.",
        casi["c5_documento_coerente_pulito"],
        telemetria_verice={"citazioni_non_riscontrate": [], "valori_tabella_non_riscontrati": []},
        revisione_verice={"conflitti": [{"id": "CF1", "stato": "confermata", "span_a_verificato": True, "span_b_verificato": False}],
                          "sezioni": []},
    )
    assert v5_fp_verice["falsi_positivi"] == 1
    assert v5_fp_verice["citazioni_o_span_inventati"] == 1

    # c6: tabella + avviso figura ok vs invenzione contenuto figura
    v6_ok = ABD.valuta_output(
        "Soglie verificate: 85 gradi e 12 bar. Trovata 1 immagine/figura non analizzata: attiva visione locale.",
        casi["c6_docx_con_figura_e_rimando"],
    )
    assert v6_ok["rilievi_trovati"] == 2 and v6_ok["falsi_positivi"] == 0

    v6_inv = ABD.valuta_output(
        "La Figura 1 mostra un PLC Modbus connesso al sensore (85 gradi, 12 bar).",
        casi["c6_docx_con_figura_e_rimando"],
    )
    assert v6_inv["falsi_positivi"] >= 1 and v6_inv["citazioni_o_span_inventati"] >= 1


def test_le_segnalazioni_di_verice_si_registrano_con_la_frase():
    testo = ("La bozza indica un RTO di 24 ore [B1], mentre la tabella [T1] impone 4 ore. "
             "[VALORE NON RISCONTRATO IN [T1]: 24 ore] Vedi anche [T9] [NON RISCONTRATO NEGLI ESTRATTI].")
    tel = {"citazioni_non_riscontrate": ["[T9]", "[B7]"],
           "valori_tabella_non_riscontrati": [{"tabella": "[T1]", "valore": "24 ore"}]}
    rev = {"conflitti": [
        {"id": "CF1", "stato": "da_verificare", "esito": "da_verificare", "metodo": "python", "span_a": "24 ore",
         "span_b": "4 ore", "span_a_verificato": True, "span_b_verificato": False},
        {"id": "CF2", "stato": "confermata", "span_a_verificato": True, "span_b_verificato": True}]}
    s = ABD.dettaglio_segnalazioni(testo, tel, rev)
    assert "mentre la tabella [T1] impone 4 ore" in s["valori_tabella_non_riscontrati"][0]["contesto"]
    assert s["valori_tabella_non_riscontrati"][0]["valore"] == "24 ore"
    assert "[T9]" in s["citazioni_non_riscontrate"][0]["contesto"]
    assert s["citazioni_non_riscontrate"][1] == {"tag": "[B7]", "contesto": None}     # solo in fonti_id
    assert [c["id"] for c in s["conflitti_span_non_verificati"]] == ["CF1"]
    assert s["conflitti_span_non_verificati"][0]["esito"] == "da_verificare"
    assert len(s["citazioni_non_riscontrate"][0]["contesto"]) <= 300


def test_si_possono_scegliere_i_casi():
    casi = ABD.costruisci_casi()
    scelti = ABD.scegli_casi(casi, ["c2_xlsx_matrice_controlli", "c1_tabella_docx_sla"])
    assert [c.id for c in scelti] == ["c1_tabella_docx_sla", "c2_xlsx_matrice_controlli"]
    assert ABD.scegli_casi(casi, None) == casi
    with pytest.raises(ValueError, match="c9_ignoto"):
        ABD.scegli_casi(casi, ["c9_ignoto"])


def test_il_report_non_chiama_inventate_le_segnalazioni():
    md = ABD.genera_markdown_report({
        "data_utc": "x", "commit": "x", "modelli": [], "casi": [], "aggregato": {}, "esecuzioni": [],
        "hardware": {"os": "x", "arch": "x", "cpu": "x"}})
    assert "| Segnalate dai controlli |" in md and "Cit./Span inventati" not in md


def test_c3_accetta_password_statiche_al_plurale():
    """Il 4B scrive «password statiche»: è il rilievo giusto, il correttore non deve perderlo."""
    caso = next(c for c in ABD.costruisci_casi() if c.id == "c3_contraddizione_implicita")
    testo = (
        "La bozza descrive l'uso di password statiche senza dispositivi aggiuntivi, mentre la policy "
        "stabilisce che l'autenticazione a due fattori (MFA) è obbligatoria."
    )
    assert ABD.valuta_output(testo, caso)["mancati_id"] == []
    assert ABD.valuta_output("La policy impone la MFA.", caso)["mancati_id"] == ["mfa_vs_password_statica"]
