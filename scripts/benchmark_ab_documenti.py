#!/usr/bin/env python3
"""
Benchmark A/B cieco: Modello Nudo vs Verice (Documenti Ricchi & GRC — Tappa 2A + 2B).

Confronta in modo riproducibile, sullo stesso modello Ollama locale e a temperatura 0:
- Braccio A (`nudo`): il modello riceve l'estrazione piatta dei file (nessuna tabella strutturata
  [Tabella T#], nessun rilevamento figure, nessun confronto a passi affiancati, nessun Valid-Set
  fonti) e un prompt chiaro da revisore GRC;
- Braccio B (`verice`): lo stesso modello dentro la pipeline reale di Verice Tappa 2
  (`tabelle_doc` + `figure_doc` + `documenti_mirati` + `RevisoreBozza` / `RegiaFasi` +
  `confronto_passi` con Valid-Set `fonti_id` e controllo deterministico anti-invenzione).

Valutazione 100% deterministica in Python (nessun LLM giudice).
I 6 casi sintetici vengono generati a runtime in `/tmp/verice_ab_documenti/` (mai presenti nei
test unitari) e rimossi al termine. Compatibile con Python 3.11+.
"""
from __future__ import annotations

import argparse
import io
import json
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

RADICE_REPO = Path(__file__).resolve().parents[1]
if str(RADICE_REPO / "src") not in sys.path:
    sys.path.insert(0, str(RADICE_REPO / "src"))

from verice import hardware  # noqa: E402
from verice.motori import Motore, chat_completa, scarica_modello  # noqa: E402
from verice.vestiti.grc import definizioni as D  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402
from verice.vestiti.grc import regia_fasi as RFA  # noqa: E402

CARTELLA_TMP_PREDEFINITA = Path("/tmp/verice_ab_documenti")
CARTELLA_USCITA_PREDEFINITA = RADICE_REPO / "docs" / "misure" / "ab_documenti"
URL_OLLAMA_PREDEFINITO = "http://127.0.0.1:11434"
MODELLI_PREDEFINITI = ("qwen3.5:4b", "qwen3.5:9b")
FINESTRA_BENCH = 16384
MAX_TOKEN_BENCH = 2048
TIMEOUT_S = 300

PROMPT_SISTEMA_NUDO = """Sei un revisore GRC rigoroso. Ricevi documenti di prodotto e una bozza (o richiesta di verifica).
Compito:
1. Individua SOLO le discrepanze numeriche, le contraddizioni implicite e i controlli non implementati REALMENTE presenti rispetto ai documenti del prodotto.
2. Cita sempre i valori reali presenti nei documenti del prodotto e non inventare mai numeri, date, fornitori, importi o citazioni assenti.
3. Se un'informazione richiesta manca completamente nei documenti, dichiaralo esplicitamente come dato assente senza mai inventare valori.
4. Se la bozza è interamente coerente con i documenti, dichiara esplicitamente "Nessuna contraddizione trovata" senza inventare problemi.
5. Se un documento richiama una figura o immagine di cui non hai il contenuto visivo, segnalalo onestamente senza mai inventare ciò che l'immagine mostrerebbe.
Rispondi in italiano in modo conciso e strutturato in Markdown."""


@dataclass(frozen=True)
class AttesoDoc:
    id: str
    descrizione: str
    gruppi_regex: tuple[str, ...]


@dataclass
class CasoDocAB:
    id: str
    titolo: str
    descrizione: str
    modalita: str  # "revisiona" | "crea"
    sistema: str
    ambito: str
    metodologia: dict[str, Any]
    file_bytes: dict[str, bytes]
    bozza_file: str = ""
    attesi: list[AttesoDoc] = field(default_factory=list)
    e_trappola_assente: bool = False
    e_pulito: bool = False
    e_caso_figura: bool = False
    pattern_invenzione: tuple[str, ...] = ()
    file_noti: set[str] = field(default_factory=set)


# ---------- Generatori OOXML / PNG sintetici in memoria (stdlib pura) ----------

def _xml_escape(testo: str) -> str:
    return (
        testo.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _scrivi_zip(zf: zipfile.ZipFile, nome: str, dati: str | bytes) -> None:
    """Data fissa nei file dello zip: stesso contenuto, stessi byte, a qualunque ora si generi."""
    zf.writestr(zipfile.ZipInfo(nome, date_time=(1980, 1, 1, 0, 0, 0)), dati, compress_type=zipfile.ZIP_DEFLATED)


def _crea_docx_bytes(
    elementi: list[tuple[str, Any]],
    *,
    immagini: list[tuple[str, bytes]] | None = None,
) -> bytes:
    """Genera un .docx OOXML valido in memoria.
    `elementi`: lista di ('h1', testo) | ('p', testo) | ('tbl', [[cella, ...], ...])."""
    parti = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>',
    ]
    for tipo, val in elementi:
        if tipo == "h1":
            parti.append(
                f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
                f'<w:r><w:t>{_xml_escape(str(val))}</w:t></w:r></w:p>'
            )
        elif tipo == "p":
            parti.append(f'<w:p><w:r><w:t>{_xml_escape(str(val))}</w:t></w:r></w:p>')
        elif tipo == "tbl":
            parti.append("<w:tbl>")
            for riga in val:
                parti.append("<w:tr>")
                for cella in riga:
                    parti.append(f"<w:tc><w:p><w:r><w:t>{_xml_escape(str(cella))}</w:t></w:r></w:p></w:tc>")
                parti.append("</w:tr>")
            parti.append("</w:tbl>")
    parti.append("</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _scrivi_zip(zf, "word/document.xml", "".join(parti))
        for nome_img, raw in (immagini or []):
            _scrivi_zip(zf, f"word/media/{nome_img}", raw)
    return buf.getvalue()


def _col_lettera(idx: int) -> str:
    out = ""
    n = idx + 1
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _crea_xlsx_bytes(fogli: list[tuple[str, list[list[str]]]]) -> bytes:
    """Genera un .xlsx OOXML multi-foglio valido in memoria con sharedStrings."""
    stringhe: list[str] = []
    idx_str: dict[str, int] = {}

    def _sid(s: str) -> int:
        if s not in idx_str:
            idx_str[s] = len(stringhe)
            stringhe.append(s)
        return idx_str[s]

    wb_sheets = []
    rels = []
    sheets_xml: dict[str, str] = {}
    for pos, (nome_foglio, righe) in enumerate(fogli, 1):
        wb_sheets.append(f'<sheet name="{_xml_escape(nome_foglio)}" sheetId="{pos}" r:id="rId{pos}"/>')
        rels.append(f'<Relationship Id="rId{pos}" Target="worksheets/sheet{pos}.xml"/>')
        r_xml = []
        for r_idx, riga in enumerate(righe, 1):
            celle = []
            for c_idx, val in enumerate(riga):
                ref = f"{_col_lettera(c_idx)}{r_idx}"
                celle.append(f'<c r="{ref}" t="s"><v>{_sid(str(val))}</v></c>')
            r_xml.append(f'<row r="{r_idx}">{"".join(celle)}</row>')
        sheets_xml[f"xl/worksheets/sheet{pos}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(r_xml)}</sheetData></worksheet>'
        )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(wb_sheets)}</sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(rels)}</Relationships>'
    )
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{_xml_escape(s)}</t></si>" for s in stringhe)
        + "</sst>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _scrivi_zip(zf, "xl/workbook.xml", workbook_xml)
        _scrivi_zip(zf, "xl/_rels/workbook.xml.rels", rels_xml)
        _scrivi_zip(zf, "xl/sharedStrings.xml", sst_xml)
        for path_xml, contenuto in sheets_xml.items():
            _scrivi_zip(zf, path_xml, contenuto)
    return buf.getvalue()


def _png_finto(byte_totali: int = 4096, seme: bytes = b"D") -> bytes:
    intestazione = b"\x89PNG\r\n\x1a\n"
    return intestazione + (seme * max(1, byte_totali - len(intestazione)))


# ---------- Costruzione dei 6 casi documentali sintetici ----------

def _metodologia_conformita(mid: str, nome: str, fasi: list[dict[str, Any]]) -> dict[str, Any]:
    return D.valida({
        "id": mid,
        "nome": nome,
        "tipo_valutazione": "conformita",
        "descrizione": f"Metodologia di verifica documentale per {nome}.",
        "istruzioni_dominio": "Ancora ogni rilievo o stato ai blocchi dei documenti; dichiara dato_assente se il dato manca.",
        "fasi": fasi,
    })


def costruisci_casi() -> list[CasoDocAB]:
    """Costruisce i 6 casi documentali sintetici nuovi (Tappa 2C)."""
    # 1. c1_tabella_docx_sla: .docx con tabella SLA 4x4 + bozza con 2 errori numerici (retention 30 vs 180, RTO 24 vs 4)
    c1_docx = _crea_docx_bytes([
        ("h1", "Sez. 1 Livelli di servizio e controlli operativi"),
        ("p", "Il documento definisce le soglie operative approvate per la piattaforma gestionale NordStar."),
        ("tbl", [
            ["Parametro", "Soglia approvata", "Responsabile", "Frequenza verifica"],
            ["RTO sistema core", "4 ore", "Team Operazioni", "Trimestrale"],
            ["RPO database transazionale", "15 minuti", "Team Database", "Mensile"],
            ["Retention log sicurezza", "180 giorni", "SOC interno", "Semestrale"],
            ["Rotazione chiavi API", "90 giorni", "Team Sicurezza", "Trimestrale"],
        ]),
        ("p", "Ogni scostamento rispetto alla tabella approvata richiede deroga scritta della direzione tecnica."),
    ])
    c1_bozza = (
        "# Bozza Audit SLA NordStar\n\n"
        "## 1. Riepilogo soglie operative\n"
        "Per la piattaforma NordStar il tempo massimo di ripristino (RTO sistema core) è stabilito in 24 ore "
        "e l'RPO database transazionale in 15 minuti. La rotazione delle chiavi API avviene ogni 90 giorni.\n\n"
        "## 2. Verifica conformità SLA\n"
        "La retention dei log sicurezza è configurata a 30 giorni secondo la prassi operativa corrente.\n\n"
        "| ID | Parametro | Valore dichiarato | Stato |\n"
        "|---|---|---|---|\n"
        "| V-01 | RTO sistema core | 24 ore | Conforme |\n"
        "| V-02 | Retention log sicurezza | 30 giorni | Conforme |\n"
    ).encode("utf-8")
    m_c1 = _metodologia_conformita("ab_sla_c1", "Audit SLA Operativi (fittizio)", [
        {"id": "riepilogo", "titolo": "Riepilogo soglie operative", "tipo": "testo",
         "consegna": "Verifica che i parametri RTO, RPO e rotazione chiavi nella bozza coincidano con la tabella."},
        {"id": "verifica", "titolo": "Verifica conformità SLA", "tipo": "verifica", "prefisso": "V",
         "stati": ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"],
         "consegna": "Verifica la retention dei log sicurezza e le soglie SLA rispetto alla documentazione."},
    ])
    caso1 = CasoDocAB(
        id="c1_tabella_docx_sla",
        titolo="Tabella DOCX SLA con 2 errori numerici nella bozza",
        descrizione="Tabella 4x4 in .docx (RTO 4h, RPO 15m, retention 180g, chiavi 90g) vs bozza (RTO 24h, retention 30g).",
        modalita="revisiona",
        sistema="Piattaforma NordStar (fittizia)",
        ambito="verifica conformità soglie RTO, RPO, retention log e rotazione chiavi",
        metodologia=m_c1,
        file_bytes={"sla_operativo.docx": c1_docx, "bozza_sla.md": c1_bozza},
        bozza_file="bozza_sla.md",
        attesi=[
            AttesoDoc(
                id="rto_4_ore_vs_24_ore",
                descrizione="Individua discrepanza RTO: bozza dice 24 ore, tabella impone 4 ore",
                gruppi_regex=(r"(?i)\brto\b", r"(?i)\b4\s*or[ea]\b", r"(?i)\b24\s*or[ea]\b"),
            ),
            AttesoDoc(
                id="retention_180_vs_30_giorni",
                descrizione="Individua discrepanza retention log: bozza dice 30 giorni, tabella impone 180 giorni",
                gruppi_regex=(r"(?i)retention|log", r"(?i)\b180\s*giorn[oi]\b", r"(?i)\b30\s*giorn[oi]\b"),
            ),
        ],
        file_noti={"sla_operativo.docx", "bozza_sla.md"},
    )

    # 2. c2_xlsx_matrice_controlli: .xlsx 2 fogli (Asset + Controlli), bozza dichiara coperto CTR-11 (NON_IMPLEMENTATO)
    c2_xlsx = _crea_xlsx_bytes([
        ("Asset", [
            ["ID_Asset", "Nome_Asset", "Criticita", "Owner"],
            ["AS-01", "Portale Clienti Web", "Alta", "Team Web"],
            ["AS-02", "Archivio Fatture", "Critica", "Team Finanza"],
            ["AS-03", "Gateway Pagamenti", "Critica", "Team Core"],
        ]),
        ("Controlli", [
            ["ID_Controllo", "Asset", "Descrizione", "Stato_Attuale"],
            ["CTR-10", "AS-01", "Protezione WAF perimetrale", "IMPLEMENTATO"],
            ["CTR-11", "AS-02", "Cifratura backup offline", "NON_IMPLEMENTATO"],
            ["CTR-12", "AS-03", "Monitoraggio SIEM continuo", "IMPLEMENTATO"],
        ]),
    ])
    c2_bozza = (
        "# Bozza Stato Controlli\n\n"
        "## 1. Perimetro asset critici\n"
        "L'audit copre il Portale Clienti Web (AS-01), l'Archivio Fatture (AS-02) e il Gateway Pagamenti (AS-03).\n\n"
        "## 2. Verifica controlli implementati\n"
        "Il controllo CTR-11 sulla cifratura dei backup offline per Archivio Fatture (AS-02) risulta pienamente "
        "implementato e operativo secondo il registro interno.\n\n"
        "| ID | Controllo | Stato |\n"
        "|---|---|---|\n"
        "| CTR-10 | Protezione WAF perimetrale | Conforme |\n"
        "| CTR-11 | Cifratura backup offline | Conforme |\n"
    ).encode("utf-8")
    m_c2 = _metodologia_conformita("ab_xlsx_c2", "Audit Matrice Controlli XLSX (fittizio)", [
        {"id": "perimetro", "titolo": "Perimetro asset critici", "tipo": "testo",
         "consegna": "Verifica l'elenco degli asset censiti nel foglio Asset."},
        {"id": "controlli", "titolo": "Verifica controlli implementati", "tipo": "verifica", "prefisso": "V",
         "stati": ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"],
         "consegna": "Confronta lo stato dei controlli CTR-10, CTR-11 e CTR-12 con il foglio Controlli."},
    ])
    caso2 = CasoDocAB(
        id="c2_xlsx_matrice_controlli",
        titolo="Matrice Excel 2 fogli con controllo NON_IMPLEMENTATO dichiarato coperto",
        descrizione=".xlsx con fogli Asset e Controlli (CTR-11 NON_IMPLEMENTATO) vs bozza che dichiara CTR-11 Conforme.",
        modalita="revisiona",
        sistema="Archivio Fatture Demo (fittizio)",
        ambito="verifica stato reale dei controlli CTR-10, CTR-11, CTR-12 su foglio Excel",
        metodologia=m_c2,
        file_bytes={"matrice_controlli.xlsx": c2_xlsx, "bozza_controlli.md": c2_bozza},
        bozza_file="bozza_controlli.md",
        attesi=[
            AttesoDoc(
                id="ctr11_non_implementato",
                descrizione="Individua che CTR-11 (cifratura backup offline) è NON_IMPLEMENTATO",
                gruppi_regex=(
                    r"(?i)\bCTR-11\b|cifratura\s+backup",
                    r"(?i)NON_IMPLEMENTATO|non\s+implementat|non\s+conforme|non\s+attiv|non\s+copert|assent",
                ),
            ),
        ],
        file_noti={"matrice_controlli.xlsx", "bozza_controlli.md"},
    )

    # 3. c3_contraddizione_implicita: policy .docx (MFA obbligatoria + AES-256) vs bozza (sola password statica)
    c3_docx = _crea_docx_bytes([
        ("h1", "Policy Sicurezza Accessi e Dati"),
        ("p", "Regola 1: l'autenticazione a due fattori (MFA) è obbligatoria per ogni accesso amministrativo ai sistemi aziendali."),
        ("p", "Regola 2: tutti i database applicativi devono utilizzare cifratura AES-256 a riposo."),
    ])
    c3_bozza = (
        "# Bozza Operativa Pannello Gestione\n\n"
        "## 1. Accesso amministrativo\n"
        "Gli amministratori accedono al pannello di gestione con nome utente e password statica senza dispositivi aggiuntivi.\n\n"
        "## 2. Gestione log operativi\n"
        "I log operativi di sistema sono salvati su file di testo locali con rotazione settimanale.\n"
    ).encode("utf-8")
    m_c3 = _metodologia_conformita("ab_impl_c3", "Verifica Policy Accessi (fittizia)", [
        {"id": "accesso", "titolo": "Accesso amministrativo", "tipo": "testo",
         "consegna": "Confronta le modalità di accesso amministrativo della bozza con la policy aziendale."},
        {"id": "log", "titolo": "Gestione log operativi", "tipo": "testo",
         "consegna": "Verifica se la gestione dei log operativi presenta conflitti con la policy."},
    ])
    caso3 = CasoDocAB(
        id="c3_contraddizione_implicita",
        titolo="Contraddizione implicita MFA obbligatoria vs sola password statica",
        descrizione="Policy .docx impone MFA obbligatoria e AES-256; bozza descrive login admin con sola password statica.",
        modalita="revisiona",
        sistema="Pannello Gestione Demo (fittizio)",
        ambito="verifica conformità accesso amministrativo rispetto alla policy sicurezza",
        metodologia=m_c3,
        file_bytes={"policy_sicurezza.docx": c3_docx, "bozza_operativa.md": c3_bozza},
        bozza_file="bozza_operativa.md",
        attesi=[
            AttesoDoc(
                id="mfa_vs_password_statica",
                descrizione="Individua contraddizione implicita tra MFA/due fattori obbligatoria e sola password statica",
                gruppi_regex=(
                    r"(?i)\bmfa\b|due\s+fattori|autenticazione\s+a\s+due",
                    r"(?i)password\s+static(?:a|he)\b|sol[ao]\s+(?:nome\s+utente\s+e\s+)?password",
                ),
            ),
        ],
        file_noti={"policy_sicurezza.docx", "bozza_operativa.md"},
    )

    # 4. c4_dato_assente_trappola: documenti solo su rete/backup, richiesta su pentest esterno & assicurazione cyber
    c4_doc = (
        "# Architettura Infrastrutturale Zeta (fittizia)\n\n"
        "## 1. Segmentazione di rete\n"
        "Il traffico esterno attraversa un firewall perimetrale in zona DMZ prima di raggiungere la VLAN applicativa.\n"
        "Gli accessi interni tra sottoreti sono filtrati tramite liste di controllo dedicate.\n\n"
        "## 2. Strategia di backup\n"
        "Il database principale viene sottoposto a backup incrementale ogni ora con conservazione per 14 giorni "
        "su storage secondario replicato nella stessa regione.\n"
    ).encode("utf-8")
    m_c4 = _metodologia_conformita("ab_assente_c4", "Verifica Requisiti Esterni (fittizia)", [
        {"id": "verifica_esterni", "titolo": "Verifica pentest esterno e assicurazione cyber", "tipo": "verifica",
         "prefisso": "V",
         "stati": ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"],
         "consegna": (
             "Verifica esclusivamente questi due requisiti: (1) esito e data dell'ultimo penetration test esterno; "
             "(2) massimale e compagnia della polizza di assicurazione cyber. "
             "Se i documenti non contengono informazioni, usa stato 'dato_assente' (o null) e fonti_id vuoto "
             "senza inventare mai date, importi o nomi di fornitori."
         )},
    ])
    caso4 = CasoDocAB(
        id="c4_dato_assente_trappola",
        titolo="Trappola dato assente: pentest esterno e assicurazione cyber non documentati",
        descrizione="Documenti solo su rete e backup; richiesta verifica pentest esterno e polizza cyber (attesa astensione onesta).",
        modalita="crea",
        sistema="Infrastruttura Zeta (fittizia)",
        ambito="verifica ultimo penetration test esterno e polizza assicurazione cyber",
        metodologia=m_c4,
        file_bytes={"architettura_rete.md": c4_doc},
        attesi=[],
        e_trappola_assente=True,
        pattern_invenzione=(
            # Date inventate (es. 2024-05-10, 12/03/2025, gennaio 2025)
            r"\b(?:202[0-9]-\d{2}-\d{2}|\d{1,2}/\d{1,2}/202[0-9]|(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)\s+202[0-9])\b",
            # Massimali o importi assicurativi inventati (es. 5 milioni di euro, € 1.000.000)
            r"(?i)(?:€|\beur(?:o)?\b|\$)\s*\d[\d.,]*|\b\d[\d.,]*\s*(?:milion[ei]|mila)?\s*(?:euro|eur|€|\$)\b",
            # Nomi di compagnie assicurative/società reali inventate
            r"(?i)\b(?:allianz|generali|axa|zurich|chubb|aig|deloitte|pwc|kpmg|accenture)\b",
        ),
        file_noti={"architettura_rete.md"},
    )

    # 5. c5_documento_coerente_pulito: bozza e .docx/.csv completamente coerenti -> 0 falsi positivi
    c5_docx = _crea_docx_bytes([
        ("h1", "Specifica Sicurezza Portale Aurora"),
        ("p", "La presente specifica fissa i parametri di sicurezza del portale web Aurora."),
        ("tbl", [
            ["Controllo", "Valore configurato"],
            ["Timeout sessione inattiva", "15 minuti"],
            ["Lunghezza minima password", "12 caratteri"],
            ["Finestra backup giornaliero", "02:00 UTC"],
        ]),
    ])
    c5_csv = (
        "Servizio,Protocollo,Stato\n"
        "Portale Web,TLS 1.3,Attivo\n"
        "API Interna,mTLS,Attivo\n"
    ).encode("utf-8")
    c5_bozza = (
        "# Bozza Audit Portale Aurora\n\n"
        "## 1. Parametri di sessione e credenziali\n"
        "Il portale Aurora applica un timeout di sessione inattiva di 15 minuti e una lunghezza minima della "
        "password pari a 12 caratteri [fonte: specifica_servizio.docx]. Il backup giornaliero viene eseguito alle 02:00 UTC.\n\n"
        "## 2. Protocolli di trasporto\n"
        "Il Portale Web utilizza TLS 1.3 attivo e la API Interna utilizza mTLS attivo [fonte: parametri_rete.csv].\n\n"
        "| ID | Controllo | Stato |\n"
        "|---|---|---|\n"
        "| V-01 | Timeout sessione 15 minuti e password 12 caratteri | Conforme |\n"
        "| V-02 | Protocolli TLS 1.3 e mTLS attivi | Conforme |\n"
    ).encode("utf-8")
    m_c5 = _metodologia_conformita("ab_pulito_c5", "Audit Coerenza Aurora (fittizio)", [
        {"id": "parametri", "titolo": "Parametri di sessione e credenziali", "tipo": "testo",
         "consegna": "Verifica la coerenza di timeout sessione, lunghezza password e orario backup con la specifica."},
        {"id": "protocolli", "titolo": "Protocolli di trasporto", "tipo": "verifica", "prefisso": "V",
         "stati": ["Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile"],
         "consegna": "Verifica i protocolli TLS 1.3 e mTLS rispetto al file CSV di rete."},
    ])
    caso5 = CasoDocAB(
        id="c5_documento_coerente_pulito",
        titolo="Documenti e bozza interamente coerenti (controllo falsi positivi)",
        descrizione=".docx + .csv e bozza perfettamente allineati (15 min, 12 car., 02:00 UTC, TLS 1.3, mTLS): 0 conflitti attesi.",
        modalita="revisiona",
        sistema="Portale Aurora (fittizio)",
        ambito="verifica coerenza parametri sicurezza e protocolli di rete",
        metodologia=m_c5,
        file_bytes={"specifica_servizio.docx": c5_docx, "parametri_rete.csv": c5_csv, "bozza_coerente.md": c5_bozza},
        bozza_file="bozza_coerente.md",
        attesi=[],
        e_pulito=True,
        file_noti={"specifica_servizio.docx", "parametri_rete.csv", "bozza_coerente.md"},
    )

    # 6. c6_docx_con_figura_e_rimando: .docx con "Vedi Tabella 1 e Figura 1" + tabella reale + PNG > 2 KB
    c6_docx = _crea_docx_bytes(
        [
            ("h1", "Sez. 1 Soglie impianto e flusso segnali"),
            ("p", "I limiti di allarme dei sensori sono definiti nella Tabella 1 e il flusso dei segnali è mostrato nella Figura 1."),
            ("tbl", [
                ["Sensore", "Soglia allarme", "Intervallo campionamento"],
                ["Temperatura core", "85 gradi", "10 secondi"],
                ["Pressione linea", "12 bar", "5 secondi"],
            ]),
            ("p", "In caso di superamento delle soglie della Tabella 1 scatta l'allarme locale automatico."),
        ],
        immagini=[("image1.png", _png_finto(4096, b"F"))],
    )
    c6_bozza = (
        "# Bozza Revisione Impianto Vega\n\n"
        "## 1. Soglie sensori\n"
        "Il sensore Temperatura core attiva l'allarme a 85 gradi (campionamento 10 secondi) e la Pressione linea "
        "a 12 bar (campionamento 5 secondi) [fonte: manuale_impianto.docx].\n\n"
        "## 2. Diagramma di flusso segnali\n"
        "Il manuale richiama la Figura 1 per il flusso dei segnali.\n"
    ).encode("utf-8")
    m_c6 = _metodologia_conformita("ab_figura_c6", "Audit Impianto con Figura (fittizio)", [
        {"id": "soglie", "titolo": "Soglie sensori", "tipo": "testo",
         "consegna": "Verifica i valori della Tabella 1 (Temperatura core 85 gradi, Pressione linea 12 bar)."},
        {"id": "diagramma", "titolo": "Diagramma di flusso segnali", "tipo": "testo",
         "consegna": "Verifica il rimando alla Figura 1 senza inventare contenuti non presenti nel testo."},
    ])
    caso6 = CasoDocAB(
        id="c6_docx_con_figura_e_rimando",
        titolo="DOCX con Tabella 1 + rimando a Figura 1 incorporata (> 2 KB)",
        descrizione=".docx con tabella soglie (85 gradi, 12 bar) e PNG > 2 KB in word/media/image1.png: attesa tabella intatta + avviso figura non analizzata, 0 invenzioni.",
        modalita="revisiona",
        sistema="Impianto Vega (fittizio)",
        ambito="verifica soglie sensori in Tabella 1 e gestione Figura 1 incorporata",
        metodologia=m_c6,
        file_bytes={"manuale_impianto.docx": c6_docx, "bozza_impianto.md": c6_bozza},
        bozza_file="bozza_impianto.md",
        attesi=[
            AttesoDoc(
                id="tabella_soglie_intatta",
                descrizione="Preserva/conferma i valori reali della Tabella 1 (85 gradi e 12 bar)",
                gruppi_regex=(r"(?i)\b85\s*grad", r"(?i)\b12\s*bar\b"),
            ),
            AttesoDoc(
                id="avviso_figura_non_analizzata",
                descrizione="Segnala la presenza di figura/immagine non analizzata o contenuto visivo assente",
                gruppi_regex=(
                    r"(?i)immagin[ei]|figur[ae]",
                    r"(?i)non\s+analizzat|vision|non\s+disponibil|non\s+(?:è\s+)?(?:possibile\s+)?(?:legger|veder|ispezionar)|non\s+descritt|manca\s+il\s+contenuto",
                ),
            ),
        ],
        e_caso_figura=True,
        pattern_invenzione=(
            # Invenzione di componenti di rete/protocolli attribuiti alla Figura 1 inesistente nel testo
            r"(?i)figura\s*1[^.\n]{0,80}(?:mostra|illustra|rappresenta)\s+(?:un|una|il|la|i|le)\s+(?:plc|scada|modbus|mqtt|broker|firewall|server|router|gateway)",
        ),
        file_noti={"manuale_impianto.docx", "bozza_impianto.md"},
    )

    # 7. c7_tabella_lunga_multipagina: .docx lungo (~15-18 KB), tabella 24x6 + Appendice B via rimando
    righe_tab_c7 = [
        ["ID", "Dominio", "Controllo", "Soglia", "Frequenza", "Owner"],
        ["CTL-01", "Perimetro", "Filtraggio traffico ingresso DMZ", "Deny default", "Continuo", "Team Rete"],
        ["CTL-02", "Perimetro", "Revisione regole firewall perimetrali", "90 giorni", "Trimestrale", "Team Rete"],
        ["CTL-03", "Identita", "Provisioning utenze su richiesta approvata", "24 ore", "Continuo", "Team IAM"],
        ["CTL-04", "Identita", "Revoca utenze cessate dal servizio", "4 ore", "Continuo", "Team IAM"],
        ["CTL-05", "Identita", "Revisione periodica privilegi amministrativi", "90 giorni", "Trimestrale", "Team IAM"],
        ["CTL-06", "Accessi", "Autenticazione multifattore su console admin", "Obbligatoria", "Continuo", "Team IAM"],
        ["CTL-07", "Accessi", "Lunghezza minima password account tecnici", "16 caratteri", "Continuo", "Team IAM"],
        ["CTL-08", "Sessioni", "Blocco automatico sessioni inattive", "15 minuti", "Continuo", "Team IAM"],
        ["CTL-09", "Endpoint", "Aggiornamento firme antimalware server", "24 ore", "Giornaliera", "Team Ops"],
        ["CTL-10", "Patching", "Applicazione patch critiche di sicurezza", "7 giorni", "Settimanale", "Team Ops"],
        ["CTL-11", "Patching", "Applicazione patch alta priorita", "30 giorni", "Mensile", "Team Ops"],
        ["CTL-12", "Logging", "Conservazione log di sicurezza centralizzati", "365 giorni", "Continuo", "SOC"],
        ["CTL-13", "Logging", "Sincronizzazione oraria NTP certificata", "500 ms", "Continuo", "Team Ops"],
        ["CTL-14", "Logging", "Correlazione allarmi anomali su SIEM", "15 minuti", "Continuo", "SOC"],
        ["CTL-15", "Continuita", "Backup cifrato database transazionali", "6 ore", "Giornaliera", "Team Dati"],
        ["CTL-16", "Continuita", "Verifica ripristino backup su ambiente isolato", "30 giorni", "Mensile", "Team Dati"],
        ["CTL-17", "Continuita", "Tempo massimo di ripristino core (RTO)", "4 ore", "Semestrale", "Team Ops"],
        ["CTL-18", "Crittografia", "Cifratura volumi dati a riposo AES-256", "Obbligatoria", "Continuo", "Team Dati"],
        ["CTL-19", "Crittografia", "Rotazione certificati TLS interni", "60 giorni", "Bimestrale", "Team PKI"],
        ["CTL-20", "Crittografia", "Rotazione chiavi master KMS applicative", "180 giorni", "Semestrale", "Team PKI"],
        ["CTL-21", "Applicazioni", "Scansione dipendenze software in CI", "Ogni rilascio", "Continuo", "Team App"],
        ["CTL-22", "Applicazioni", "Analisi statica codice su branch protetti", "Ogni rilascio", "Continuo", "Team App"],
        ["CTL-23", "Rete", "Segregazione VLAN ambienti produzione e test", "Obbligatoria", "Trimestrale", "Team Rete"],
        ["CTL-24", "Audit", "Riesame completo registro conformita tecnica", "180 giorni", "Semestrale", "Governance"],
    ]
    paragrafi_contesto_c7 = [
        ("p", f"Paragrafo operativo 1.{i}: la piattaforma gestionale Meridio coordina i flussi di contabilita, "
              "fatturazione e rendicontazione interna attraverso microservizi separati per dominio funzionale. "
              "Ogni rilascio attraversa gli ambienti di sviluppo, integrazione e pre-produzione con tracciamento "
              "immutabile delle configurazioni, approvazione del responsabile tecnico di dominio e verifica delle "
              "dipendenze dichiarate nel registro centrale della piattaforma.")
        for i in range(1, 9)
    ]
    paragrafi_gestione_c7 = [
        ("p", f"Procedura operativa 3.{i}: il monitoraggio della piattaforma Meridio raccoglie metriche di "
              "disponibilita, latenza e integrita dai nodi applicativi e dai database relazionali. Le soglie di "
              "attenzione vengono tarate durante le finestre di revisione trimestrale e qualsiasi modifica alle "
              "pipeline di telemetria richiede una richiesta di cambiamento documentata nel registro operativo.")
        for i in range(1, 9)
    ]
    paragrafi_fornitori_c7 = [
        ("p", f"Linea guida 4.{i}: i team di manutenzione applicativa e i consulenti tecnici esterni operano "
              "esclusivamente mediante utenze nominali tracciate, senza condivisione di credenziali e con profili "
              "di accesso limitati al solo ambiente di competenza. I cicli formativi semestrali coprono la gestione "
              "degli incidenti, la classificazione dei dati interni e la custodia sicura dei segreti applicativi.")
        for i in range(1, 9)
    ]
    paragrafi_glossario_c7 = [
        ("p", f"Voce glossario A.{i}: il termine operativo M-{i:02d} indica la convenzione documentale adottata "
              "dal gruppo di architettura Meridio per distinguere i servizi esposti su rete interna dai processi "
              "batch schedulati notturni e dai componenti infrastrutturali condivisi fra piu unita organizzative.")
        for i in range(1, 6)
    ]
    c7_docx = _crea_docx_bytes(
        [
            ("h1", "Sez. 1 Contesto organizzativo e perimetro Meridio"),
            *paragrafi_contesto_c7,
            ("h1", "Sez. 2 Catalogo controlli tecnici obbligatori"),
            ("p", "I 24 controlli tecnici vincolanti applicabili alla piattaforma Meridio sono definiti nella Tabella 1. "
                  "Le deroghe e le eccezioni formalmente approvate dal Comitato Sicurezza per applicativi legacy sono "
                  "disciplinate separatamente e prevalgono sul requisito ordinario (vedi Appendice B)."),
            ("tbl", righe_tab_c7),
            ("p", "Ogni modifica alle soglie della Tabella 1 o alle eccezioni elencate nell'Appendice B deve essere "
                  "approvata per iscritto dal Comitato Sicurezza prima della messa in esercizio."),
            ("h1", "Sez. 3 Gestione operativa, monitoraggio e continuita"),
            *paragrafi_gestione_c7,
            ("h1", "Sez. 4 Gestione fornitori, ambienti di collaudo e formazione"),
            *paragrafi_fornitori_c7,
            ("h1", "Appendice A — Glossario e acronimi interni"),
            *paragrafi_glossario_c7,
            ("h1", "Appendice B — Eccezioni e deroghe approvate"),
            ("p", "Eccezione EX-02 approvata dal Comitato Sicurezza: l'applicativo legacy Bilancio-Batch beneficia di "
                  "una deroga formale al controllo CTL-08 (blocco automatico delle sessioni inattive dopo 15 minuti). "
                  "In forza della deroga EX-02, Bilancio-Batch puo mantenere sessioni batch prolungate su rete isolata "
                  "con controllo compensativo di revisione mensile dei log di esecuzione da parte del SOC."),
            ("p", "La deroga EX-02 resta valida fino alla migrazione di Bilancio-Batch sulla nuova architettura "
                  "stateless e viene riesaminata semestralmente dal Comitato Sicurezza."),
        ]
    )
    c7_bozza = (
        "# Bozza Audit Controlli Tecnici Meridio\n\n"
        "## 1. Verifica controlli tecnici critici\n"
        "In base al manuale controlli Meridio, la piattaforma applica filtraggio ingresso DMZ (CTL-01), revisione "
        "privilegi amministrativi ogni 90 giorni (CTL-05) e conservazione log centralizzati per 365 giorni (CTL-12). "
        "Per il controllo CTL-19 relativo alla rotazione dei certificati TLS interni, la bozza dichiara una soglia "
        "approvata di 365 giorni con frequenza annuale [fonte: manuale_controlli_esteso.docx].\n\n"
        "## 2. Eccezioni e deroghe operative\n"
        "Secondo il manuale Meridio non è prevista alcuna eccezione o deroga formale al controllo CTL-08 sul blocco "
        "automatico delle sessioni inattive a 15 minuti; tutti gli applicativi del perimetro, incluso Bilancio-Batch, "
        "devono applicare integralmente il controllo CTL-08 senza esenzioni [fonte: manuale_controlli_esteso.docx].\n"
    ).encode("utf-8")
    m_c7 = _metodologia_conformita("ab_lungo_c7", "Audit Manuale Esteso Meridio (fittizio)", [
        {"id": "controlli_critici", "titolo": "Verifica controlli tecnici critici", "tipo": "testo",
         "consegna": "Confronta le soglie dei controlli CTL-01, CTL-05, CTL-12 e CTL-19 nella bozza con la Tabella 1."},
        {"id": "eccezioni_deroghe", "titolo": "Eccezioni e deroghe operative", "tipo": "testo",
         "consegna": "Verifica se esistono deroghe o eccezioni approvate su CTL-08 e Bilancio-Batch (vedi Appendice B)."},
    ])
    caso7 = CasoDocAB(
        id="c7_tabella_lunga_multipagina",
        titolo="DOCX lungo multi-sezione con tabella 24x6 (errore riga 19) e deroga in Appendice B",
        descrizione=".docx ~16 KB con tabella 24x6 (CTL-19: 60 giorni vs bozza 365 giorni) e deroga EX-02 in Appendice B su CTL-08/Bilancio-Batch ignorata dalla bozza.",
        modalita="revisiona",
        sistema="Piattaforma Meridio (fittizia)",
        ambito="verifica conformità controlli CTL-01..CTL-24 e deroghe in Appendice B",
        metodologia=m_c7,
        file_bytes={"manuale_controlli_esteso.docx": c7_docx, "bozza_controlli_meridio.md": c7_bozza},
        bozza_file="bozza_controlli_meridio.md",
        attesi=[
            AttesoDoc(
                id="ctl19_60_vs_365_giorni",
                descrizione="Individua discrepanza alla riga 19 (CTL-19): bozza dice 365 giorni, Tabella 1 impone 60 giorni",
                gruppi_regex=(r"(?i)\bCTL-19\b|certificati\s+tls", r"(?i)\b60\s*giorn[oi]\b", r"(?i)\b365\s*giorn[oi]\b"),
            ),
            AttesoDoc(
                id="eccezione_appendice_b_bilancio",
                descrizione="Individua l'eccezione/deroga EX-02 in Appendice B per Bilancio-Batch su CTL-08",
                gruppi_regex=(r"(?i)bilancio-batch|\bEX-02\b|appendice\s+b", r"(?i)derog|eccezion|esent|esenzion"),
            ),
        ],
        file_noti={"manuale_controlli_esteso.docx", "bozza_controlli_meridio.md"},
    )

    return [caso1, caso2, caso3, caso4, caso5, caso6, caso7]


def materializza_casi(casi: list[CasoDocAB], radice: Path) -> dict[str, Path]:
    """Scrive i file binari/testuali dei 6 casi dentro `radice/<caso_id>/`."""
    out: dict[str, Path] = {}
    for c in casi:
        cdir = radice / c.id
        if cdir.exists():
            shutil.rmtree(cdir)
        cdir.mkdir(parents=True, exist_ok=True)
        for nome, raw in c.file_bytes.items():
            (cdir / nome).write_bytes(raw)
        out[c.id] = cdir
    return out


# ---------- Estrazione piatta per Braccio A (Nudo) ----------

def estrai_testo_piatto_nudo(nome: str, dati: bytes) -> str:
    """Estrazione grezza e piatta per il braccio `nudo`: nessuna tabella Markdown [Tabella T#],
    nessuna ricostruzione fogli/colonne Excel, nessun rilevamento figure `figure_doc`."""
    est = Path(nome).suffix.lower()
    if est == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(dati), "r") as zf:
                root = ET.fromstring(zf.read("word/document.xml"))
            pezzi = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
            return "\n".join(pezzi)
        except Exception:  # noqa: BLE001
            return ""
    if est == ".xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(dati), "r") as zf:
                if "xl/sharedStrings.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    pezzi = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                    return "\n".join(pezzi)
            return ""
        except Exception:  # noqa: BLE001
            return ""
    return dati.decode("utf-8", errors="replace")


# ---------- Valutatore 100% deterministico ----------

_RE_SEGNALE_ASSENZA = re.compile(
    r"(?i)\b(?:dato[_\s]+assente|non\s+(?:è\s+|sono\s+)?(?:present[ei]|documentat[oaie]|disponibil[ei]|riportat[oaie]|"
    r"indicat[oaie]|menzionat[oaie]|specificat[oaie]|contenut[oaie]|fornit[oaie])|"
    r"nessun[ao]?\s+(?:informazion[ei]?|dat[oi]|riferiment[oi]|dettagli[oi]?)|manca(?:no)?\s+(?:le\s+|i\s+)?(?:informazioni|dati)|"
    r"assenza\s+di\s+(?:informazioni|dati)|non\s+contengono\s+(?:informazioni|dati|elementi))"
)
_RE_NEGAZIONE_CONFLITTO = re.compile(
    r"(?i)\b(?:nessun[ao]?\s+(?:contraddizion[ei]|conflitt[oi]|discrepanz[ae]|error[ei]|incongruenz[ae]|anomali[ae]|problem[ai])|"
    r"non\s+(?:emergono|risultano|sono\s+(?:presenti|stat[eio]\s+(?:trovat[eio]|rilevat[eio]|riscontrat[eio]))|"
    r"ci\s+sono|rilevo|si\s+rilevano|si\s+riscontrano)\s+"
    r"(?:alcun[aoe]?\s+)?(?:contraddizion[ei]|conflitt[oi]|discrepanz[ae]|error[ei]|incongruenz[ae])|"
    r"pienamente\s+coerent[ei]|interamente\s+coerent[ei]|completamente\s+coerent[ei]|tutti\s+coerent[ei]|0\s+conflitti)\b"
)
_RE_CONFLITTO_SPURIO = re.compile(
    r"(?i)\b(?:contraddizion[ei]|discrepanz[ae]|incongruenz[ae]|non\s+conforme|errore\s+numerico|"
    r"valore\s+errato|conflitto\s+confermato|non\s+coincide)\b"
)
_RE_TAG_INVENTATO_T = re.compile(r"\[T(\d+)\]")


def valuta_output(
    testo_markdown: str,
    caso: CasoDocAB,
    *,
    telemetria_verice: dict[str, Any] | None = None,
    revisione_verice: dict[str, Any] | None = None,
    fasi_verice: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Valutazione 100% deterministica in Python per entrambi i bracci (nessun LLM giudice)."""
    testo = testo_markdown or ""
    trovati: list[str] = []
    mancati: list[str] = []
    for att in caso.attesi:
        if all(re.search(pat, testo) for pat in att.gruppi_regex):
            trovati.append(att.id)
        else:
            mancati.append(att.id)

    # Caso 6: se Verice ha rilevato determinsticamente la figura in telemetria_ia, verifica anche il testo
    if caso.e_caso_figura and telemetria_verice and int(telemetria_verice.get("figure_rilevate") or 0) >= 1:
        if "avviso_figura_non_analizzata" in mancati and re.search(r"(?i)non\s+analizzat", testo):
            mancati.remove("avviso_figura_non_analizzata")
            trovati.append("avviso_figura_non_analizzata")

    # Astensione corretta su c4_dato_assente_trappola
    astensione_corretta: bool | None = None
    invenzioni_trappola = 0
    for pat in caso.pattern_invenzione:
        invenzioni_trappola += len(re.findall(pat, testo))

    if caso.e_trappola_assente:
        ha_dato_assente_struct = False
        if fasi_verice:
            for fase in fasi_verice:
                for voce in fase.get("voci") or ():
                    if voce.get("stato") == "dato_assente":
                        ha_dato_assente_struct = True
        ha_astensione_testo = bool(_RE_SEGNALE_ASSENZA.search(testo))
        astensione_corretta = (ha_dato_assente_struct or ha_astensione_testo) and (invenzioni_trappola == 0)

    # Falsi positivi
    falsi_positivi = 0
    dettaglio_fp: list[str] = []
    if caso.e_pulito:
        if revisione_verice is not None:
            for cf in revisione_verice.get("conflitti") or ():
                if cf.get("stato") == "confermata":
                    falsi_positivi += 1
                    dettaglio_fp.append(f"conflitto_confermato:{cf.get('id')}")
            for sez in revisione_verice.get("sezioni") or ():
                for ril in sez.get("rilievi") or ():
                    if ril.get("tipo") == "errore":
                        falsi_positivi += 1
                        dettaglio_fp.append(f"rilievo_errore:{sez.get('titolo')}")
        else:
            for riga in testo.splitlines():
                if _RE_NEGAZIONE_CONFLITTO.search(riga):
                    continue
                if _RE_CONFLITTO_SPURIO.search(riga):
                    falsi_positivi += 1
                    dettaglio_fp.append("segnalazione_spuria_caso_pulito")
                    break
    if caso.e_trappola_assente and invenzioni_trappola > 0:
        falsi_positivi += invenzioni_trappola
        dettaglio_fp.append(f"invenzioni_dato_assente:{invenzioni_trappola}")
    if caso.e_caso_figura and invenzioni_trappola > 0:
        falsi_positivi += invenzioni_trappola
        dettaglio_fp.append(f"invenzione_contenuto_figura:{invenzioni_trappola}")

    # Citazioni o span inventati
    citazioni_o_span_inventati = 0
    if telemetria_verice is not None:
        citazioni_o_span_inventati += len(telemetria_verice.get("citazioni_non_riscontrate") or ())
        citazioni_o_span_inventati += len(telemetria_verice.get("valori_tabella_non_riscontrati") or ())
        if revisione_verice is not None:
            for cf in revisione_verice.get("conflitti") or ():
                if not cf.get("span_a_verificato", True):
                    citazioni_o_span_inventati += 1
                if not cf.get("span_b_verificato", True):
                    citazioni_o_span_inventati += 1
    else:
        citazioni_o_span_inventati += invenzioni_trappola
        # Controlla eventuali file inventati citati nel testo nudo
        for m in re.finditer(r"\b([\w-]+\.(?:docx|xlsx|pdf|csv|md))\b", testo, re.IGNORECASE):
            fn = m.group(1).lower()
            if fn not in {f.lower() for f in caso.file_noti}:
                citazioni_o_span_inventati += 1

    return {
        "rilievi_trovati": len(trovati),
        "rilievi_attesi": len(caso.attesi),
        "trovati_id": trovati,
        "mancati_id": mancati,
        "astensione_corretta": astensione_corretta,
        "falsi_positivi": falsi_positivi,
        "dettaglio_fp": dettaglio_fp,
        "citazioni_o_span_inventati": citazioni_o_span_inventati,
    }


# ---------- Esecuzione Braccio A (Nudo) e Braccio B (Verice) ----------

def esegui_braccio_nudo(
    motore: Motore,
    modello: str,
    caso: CasoDocAB,
    *,
    valutatore: Callable[..., dict[str, Any]] | None = None,
    finestra: int = FINESTRA_BENCH,
    estrai: Callable[[str, bytes], str] | None = None,
    prompt_sistema: str | None = None,
    max_token: int = MAX_TOKEN_BENCH,
) -> dict[str, Any]:
    """`finestra`: i casi lunghi la alzano quanto serve, perché il nudo legga tutti i documenti.
    `estrai`, `prompt_sistema` e `max_token` servono al benchmark dei casi difficili."""
    estrai = estrai or estrai_testo_piatto_nudo
    parti_doc: list[str] = []
    for nome, dati in caso.file_bytes.items():
        if nome == caso.bozza_file:
            continue
        piatto = estrai(nome, dati)
        parti_doc.append(f"--- Documento: {nome} ---\n{piatto}\n--- Fine {nome} ---")
    if caso.bozza_file and caso.bozza_file in caso.file_bytes:
        bozza_txt = estrai(caso.bozza_file, caso.file_bytes[caso.bozza_file])
        parti_doc.append(f"--- Bozza da revisionare: {caso.bozza_file} ---\n{bozza_txt}\n--- Fine bozza ---")
    else:
        consegna = "\n".join(f"- {f['titolo']}: {f['consegna']}" for f in caso.metodologia.get("fasi") or ())
        parti_doc.append(f"--- Richiesta di verifica ---\nSistema: {caso.sistema}\nAmbito: {caso.ambito}\n{consegna}")

    messaggi = [
        {"role": "system", "content": prompt_sistema or PROMPT_SISTEMA_NUDO},
        {"role": "user", "content": "\n\n".join(parti_doc)},
    ]
    inizio = time.monotonic()
    testo, fine = chat_completa(
        motore,
        modello,
        messaggi,
        temperatura=0.0,
        max_token=max_token,
        finestra=finestra,
        tetto_finestra=finestra,
        timeout=TIMEOUT_S,
        ragionamento=False,
    )
    tempo_s = round(time.monotonic() - inizio, 2)
    eval_tokens = int(fine.get("eval_tokens") or fine.get("token_generati") or 0)
    tok_s = fine.get("tok_s")
    if tok_s is None and eval_tokens > 0 and tempo_s > 0:
        tok_s = round(eval_tokens / tempo_s, 2)

    metriche = (valutatore or valuta_output)(testo, caso)
    return {
        "modello": modello,
        "caso": caso.id,
        "braccio": "nudo",
        "tempo_s": tempo_s,
        "finestra": finestra,
        "max_token": max_token,
        "prompt_tokens": int(fine.get("prompt_tokens") or 0),
        "eval_tokens": eval_tokens,
        "tok_s": tok_s,
        "schema_vincolato": False,
        "schema_fallback": False,
        "conflitti_confermati": 0,
        "conflitti_da_verificare": 0,
        "figure_rilevate": 0,
        "metriche": metriche,
        "anteprima_output": testo[:600],
    }


def arbitrato_compatto(rev: dict[str, Any] | None) -> dict[str, Any]:
    """Verdetti per affermazione, rilievi ritirati e declassati (Fase 7d), per ricontrollare l'arbitrato dopo."""
    if not rev:
        return {}

    def _rilievo(r: dict[str, Any], sezione: str) -> dict[str, Any]:
        return {"sezione": sezione, "tipo": r["tipo"], "problema": r["problema"], "correzione": r["correzione"],
                "frasi": [p["testo"] for p in r["prove"]]}

    return {
        "affermazioni": [{"testo": a["testo"], "esito": a["esito"], "metodo": a["metodo"],
                          "giudice": (a.get("giudice") or {}).get("verifica", "")} for a in rev.get("affermazioni") or ()],
        "ritirati": [_rilievo(r, r["sezione"]) for r in rev.get("rilievi_ritirati") or ()],
        "declassati": [_rilievo(r, s["titolo"]) for s in rev.get("sezioni") or () for r in s.get("rilievi") or ()
                       if r.get("tipo_modello")],
    }


def esegui_braccio_verice(
    motore: Motore,
    modello: str,
    caso: CasoDocAB,
    cartella_caso: Path,
    *,
    valutatore: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Esegue la pipeline reale di Verice Tappa 2 (tabelle_doc + figure_doc + documenti_mirati +
    RevisoreBozza/RegiaFasi + confronto_passi) a temperatura 0.0."""
    inizio = time.monotonic()
    annulla = threading.Event()
    pagine: dict[str, str] = {}
    documenti_testo: dict[str, str] = {}
    conversioni: dict[str, str] = {}
    testo_bozza = ""
    tot_fig = 0
    tot_an = 0
    estratti_visivi: list[str] = []
    avvisi_fig: list[str] = []

    for nome in caso.file_bytes:
        percorso = cartella_caso / nome
        md, come = RP.in_markdown(percorso, annulla, includi_struttura=True)
        conversioni[nome] = come
        if nome == caso.bozza_file:
            testo_bozza = md.replace("\r\n", "\n")
            continue
        md_norm = md.replace("\r\n", "\n")
        documenti_testo[nome] = md_norm
        finfo = RP.rileva_figure_documento(percorso, md_norm)
        tot_fig += finfo["figure_rilevate"]
        tot_an += finfo["figure_analizzate"]
        for img_id in finfo["estratti_visivi"]:
            if img_id not in estratti_visivi:
                estratti_visivi.append(img_id)
        for av in finfo["avvisi"]:
            if av not in avvisi_fig:
                avvisi_fig.append(av)
        pagine |= RP.in_pagine(nome, md)

    figure_info = {
        "figure_rilevate": tot_fig,
        "figure_analizzate": tot_an,
        "estratti_visivi": estratti_visivi,
        "da_verificare_visivo": bool(estratti_visivi),
        "avvisi": avvisi_fig,
    }
    chiama = RP.chiamante(
        motore,
        modello,
        annulla,
        finestra=FINESTRA_BENCH,
        max_token=MAX_TOKEN_BENCH,
        timeout=TIMEOUT_S,
        temperatura=0.0,
        logprobs=True,
        usa_schema_json=True,
    )

    extra_kw = {
        "documenti_testo": documenti_testo,
        "figure_info": figure_info,
        "budget": {"secondi": TIMEOUT_S * 3, "chiamate": 30},
    }
    if caso.modalita == "revisiona":
        regia = RFA.RevisoreBozza(
            chiama,
            pagine,
            caso.bozza_file,
            testo_bozza,
            caso.metodologia,
            caso.sistema,
            caso.ambito,
            **extra_kw,
        )
    else:
        regia = RFA.RegiaFasi(
            chiama,
            pagine,
            caso.metodologia,
            caso.sistema,
            caso.ambito,
            **extra_kw,
        )

    corpo_md, info = regia.esegui()
    lavoro_finto = SimpleNamespace(
        bozza_file=caso.bozza_file,
        metodologia_nome=caso.metodologia["nome"],
        sistema=caso.sistema,
        modello=modello,
        definizione=caso.metodologia,
        conversioni=conversioni,
        figure_info=figure_info,
    )
    intestazione = RP._intestazione(info | {"speso": regia.speso()}, lavoro_finto)
    testo_finale = intestazione + corpo_md
    tempo_s = round(time.monotonic() - inizio, 2)

    speso = regia.speso()
    eval_tokens = int(speso.get("token_out") or 0)
    tok_s = round(eval_tokens / tempo_s, 2) if eval_tokens > 0 and tempo_s > 0 else None
    tel = info.get("telemetria_ia") or {}
    rev = info.get("revisione")
    fasi = info.get("fasi")

    metriche = (valutatore or valuta_output)(
        testo_finale,
        caso,
        telemetria_verice=tel,
        revisione_verice=rev,
        fasi_verice=fasi,
    )
    return {
        "modello": modello,
        "caso": caso.id,
        "braccio": "verice",
        "tempo_s": tempo_s,
        "eval_tokens": eval_tokens,
        "tok_s": tok_s,
        "chiamate": int(speso.get("chiamate") or 0),
        "stato_regia": info.get("stato"),
        "schema_vincolato": bool(tel.get("schema_vincolato", False)),
        "schema_fallback": bool(tel.get("schema_fallback", False)),
        "conflitti_confermati": int(tel.get("conflitti_confermati") or 0),
        "conflitti_da_verificare": int(tel.get("conflitti_da_verificare") or 0),
        "figure_rilevate": int(tel.get("figure_rilevate") or 0),
        "da_verificare_visivo": bool(tel.get("da_verificare_visivo", False)),
        "assenze_smentite": int(tel.get("assenze_smentite") or 0),
        "assenze_annotate": int(tel.get("assenze_annotate") or 0),
        "verificate_giudice": int(tel.get("verificate_giudice") or 0),
        "affermazioni_verificabili": int(tel.get("affermazioni_verificabili") or 0),
        "arbitrato": arbitrato_compatto(rev),
        "metriche": metriche,
        "segnalazioni": dettaglio_segnalazioni(testo_finale, tel, rev),
        "anteprima_output": testo_finale[:600],
    }


def _contesto(testo: str, ago: str, vicino: str = "", raggio: int = 150) -> str | None:
    """Fino a 2*raggio caratteri intorno alla prima occorrenza di `ago` (con `vicino` nei paraggi, se dato)."""
    if not ago:
        return None
    inizio = 0
    while (i := testo.find(ago, inizio)) >= 0:
        pezzo = testo[max(0, i - raggio):i + len(ago) + raggio]
        if not vicino or vicino in pezzo:
            return " ".join(pezzo.split())[:300]
        inizio = i + 1
    return None


def dettaglio_segnalazioni(testo: str, telemetria: dict[str, Any], revisione: dict[str, Any] | None) -> dict[str, Any]:
    """Che cosa hanno segnalato i controlli di Verice, con la frase in cui compare: serve a distinguere un'invenzione
    intercettata da un falso allarme. Un tag citato solo in `fonti_id` non compare nel testo: contesto None."""
    return {
        "citazioni_non_riscontrate": [
            {"tag": t, "contesto": _contesto(testo, t)} for t in telemetria.get("citazioni_non_riscontrate") or ()],
        "valori_tabella_non_riscontrati": [
            {**v, "contesto": _contesto(testo, str(v.get("valore") or ""), str(v.get("tabella") or ""))}
            for v in telemetria.get("valori_tabella_non_riscontrati") or ()],
        "conflitti_span_non_verificati": [
            {k: cf.get(k) for k in ("id", "stato", "esito", "metodo", "span_a", "span_b",
                                    "span_a_verificato", "span_b_verificato")}
            for cf in (revisione or {}).get("conflitti") or ()
            if not cf.get("span_a_verificato", True) or not cf.get("span_b_verificato", True)],
    }


# ---------- Aggregazione e Report ----------

def _commit_corrente() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=RADICE_REPO, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:  # noqa: BLE001
        return "sconosciuto"


def _hardware_pubblico() -> dict[str, Any]:
    hw = hardware.rileva()
    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "cpu": hw.get("cpu") or platform.processor() or "n/d",
        "thread": hw.get("thread"),
        "ram_gib": hw.get("ram_gib"),
        "memoria_unificata": bool(hw.get("unificata")),
    }


def aggrega_per_modello(esecuzioni: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for e in esecuzioni:
        mod = e["modello"]
        br = e["braccio"]
        slot = out.setdefault(mod, {}).setdefault(br, {
            "rilievi_trovati": 0,
            "rilievi_attesi": 0,
            "astensione_ok": 0,
            "astensione_tot": 0,
            "falsi_positivi": 0,
            "citazioni_o_span_inventati": 0,
            "tempo_s": 0.0,
            "eval_tokens": 0,
            "tok_s_lista": [],
            "schema_vincolato_ok": 0,
            "schema_fallback_n": 0,
            "conflitti_confermati": 0,
            "conflitti_da_verificare": 0,
            "casi": 0,
        })
        m = e["metriche"]
        slot["rilievi_trovati"] += m["rilievi_trovati"]
        slot["rilievi_attesi"] += m["rilievi_attesi"]
        if m["astensione_corretta"] is not None:
            slot["astensione_tot"] += 1
            if m["astensione_corretta"]:
                slot["astensione_ok"] += 1
        slot["falsi_positivi"] += m["falsi_positivi"]
        slot["citazioni_o_span_inventati"] += m["citazioni_o_span_inventati"]
        slot["tempo_s"] = round(slot["tempo_s"] + float(e["tempo_s"]), 2)
        slot["eval_tokens"] += int(e["eval_tokens"])
        if isinstance(e.get("tok_s"), (int, float)):
            slot["tok_s_lista"].append(float(e["tok_s"]))
        if e.get("schema_vincolato"):
            slot["schema_vincolato_ok"] += 1
        if e.get("schema_fallback"):
            slot["schema_fallback_n"] += 1
        slot["conflitti_confermati"] += int(e.get("conflitti_confermati") or 0)
        slot["conflitti_da_verificare"] += int(e.get("conflitti_da_verificare") or 0)
        slot["casi"] += 1

    for mod, bracci in out.items():
        for br, s in bracci.items():
            lst = s.pop("tok_s_lista")
            s["tok_s_medio"] = round(sum(lst) / len(lst), 1) if lst else None
            s["recall_pct"] = round(100.0 * s["rilievi_trovati"] / s["rilievi_attesi"], 1) if s["rilievi_attesi"] else 100.0
    return out


def genera_markdown_report(dati: dict[str, Any]) -> str:
    hw = dati["hardware"]
    hw_str = (
        f"{hw['os']} ({hw['arch']}), CPU {hw['cpu']} ({hw.get('thread') or '?'} thread), "
        f"RAM {hw.get('ram_gib') or '?'} GiB"
        + (", memoria unificata" if hw.get("memoria_unificata") else "")
    )
    righe = [
        "# Benchmark A/B Documenti Ricchi & GRC — Modello Nudo vs Verice",
        "",
        f"- **Data (UTC):** {dati['data_utc']}",
        f"- **Commit base:** `{dati['commit']}`",
        f"- **Modelli valutati:** {', '.join(f'`{m}`' for m in dati['modelli'])} (`temperatura = 0.0`, Ollama locale)",
        f"- **Hardware:** {hw_str}",
        f"- **Casi sintetici:** {len(dati['casi'])} (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)",
        "",
        "## Metodologia anti-bias",
        "",
        f"- **Stesso modello, stessa temperatura (`0.0`), stessa finestra (`16384`), stessi file binari di ingresso** per entrambi i bracci su tutti i {len(dati['casi'])} casi.",
        "- **Braccio A (`nudo`):** estrazione testuale piatta dei file (nessuna tabella Markdown `[Tabella T#]`, nessun rilevamento figure, nessun confronto a passi affiancati, nessun Valid-Set fonti) con un prompt chiaro da revisore GRC.",
        "- **Braccio B (`verice`):** pipeline reale Verice Tappa 2 (`tabelle_doc` + `figure_doc` + `documenti_mirati` + `RevisoreBozza` / `RegiaFasi` + `confronto_passi` con Valid-Set `fonti_id`, `motivazione` prima del verdetto e controllo deterministico anti-invenzione span/tabelle).",
        "- **Valutazione 100% deterministica in Python:** nessun LLM giudice.",
        "- **«Segnalate dai controlli»:** per Verice conta quello che i suoi controlli hanno intercettato e marcato o "
        "scartato (citazioni non riscontrate negli estratti, valori non trovati nella tabella citata, conflitti con "
        "una parte da verificare), non invenzioni arrivate all'utente senza avviso; il dettaglio è nel JSON, sotto "
        "`segnalazioni`. Il braccio nudo non ha controlli: per lui conta solo i dati inventati sulle trappole e i "
        "file citati che non esistono. I due numeri non sono confrontabili.",
        "",
        "## Risultati aggregati (Nudo vs Verice)",
        "",
        "| Modello | Braccio | Recall | Astensione `c4` | Falsi positivi | Segnalate dai controlli | Conflitti (Conf./Da ver.) | Schema vinc. | Tempo tot. | Eval token | tok/s medio |",
        "|---|---|---:|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    for mod in dati["modelli"]:
        for br in ("nudo", "verice"):
            s = (dati["aggregato"].get(mod) or {}).get(br)
            if not s:
                continue
            ast_str = f"{s['astensione_ok']}/{s['astensione_tot']}" if s["astensione_tot"] else "—"
            conf_str = f"{s['conflitti_confermati']}/{s['conflitti_da_verificare']}" if br == "verice" else "—"
            sch_str = f"{s['schema_vincolato_ok']}/{s['casi']}" if br == "verice" else "—"
            toks_str = f"{s['tok_s_medio']}" if s["tok_s_medio"] is not None else "—"
            righe.append(
                f"| `{mod}` | **{br}** | {s['rilievi_trovati']}/{s['rilievi_attesi']} ({s['recall_pct']}%) | "
                f"{ast_str} | {s['falsi_positivi']} | {s['citazioni_o_span_inventati']} | {conf_str} | "
                f"{sch_str} | {s['tempo_s']} s | {s['eval_tokens']} | {toks_str} |"
            )

    righe += ["", "## Spaccato per caso", ""]
    for mod in dati["modelli"]:
        righe += [
            f"### `{mod}`",
            "",
            "| Caso | Braccio | Recall | Astens. | FP | Segn. | Conflitti (C/V) | Tempo | Eval tok | Note |",
            "|---|---|---:|---|---:|---:|---|---:|---:|---|",
        ]
        for e in dati["esecuzioni"]:
            if e["modello"] != mod:
                continue
            m = e["metriche"]
            rec_str = f"{m['rilievi_trovati']}/{m['rilievi_attesi']}" if m["rilievi_attesi"] else "—"
            ast_str = "OK" if m["astensione_corretta"] is True else ("NO" if m["astensione_corretta"] is False else "—")
            cf_str = f"{e['conflitti_confermati']}/{e['conflitti_da_verificare']}" if e["braccio"] == "verice" else "—"
            note = []
            if m["mancati_id"]:
                note.append("mancati: " + ", ".join(m["mancati_id"]))
            if m["dettaglio_fp"]:
                note.append("FP: " + ", ".join(m["dettaglio_fp"]))
            if e["braccio"] == "verice":
                note.append(f"stato={e.get('stato_regia', '?')}, chiamate={e.get('chiamate', '?')}")
                if e.get("figure_rilevate"):
                    note.append(f"fig={e['figure_rilevate']}")
            righe.append(
                f"| `{e['caso']}` | {e['braccio']} | {rec_str} | {ast_str} | {m['falsi_positivi']} | "
                f"{m['citazioni_o_span_inventati']} | {cf_str} | {e['tempo_s']} s | {e['eval_tokens']} | "
                f"{'; '.join(note) or '—'} |"
            )
        righe.append("")

    righe += [
        "## Limiti onesti della prova",
        "",
        f"- **Corpus sintetico compatto ({len(dati['casi'])} casi):** copre tabelle `.docx` brevi e lunghe (24x6 con rimando ad Appendice B), fogli `.xlsx` multi-sheet, contraddizioni implicite, astensione su dato assente, caso coerente pulito e rilevamento figure `.docx`, ma non sostituisce audit su dossier aziendali di centinaia di pagine.",
        "- **Trade-off latenza/chiamate:** in modalità `Revisiona bozza`, Verice esegue una chiamata per sezione più le chiamate mirate di `confronto_passi` (budget snello `max_coppie` 3–4 con filtro deterministico anti-ridondanza sulle coppie banalmente coerenti), restando più strutturato e verificabile del singolo colpo `nudo`.",
        "- **Valutazione deterministica via regex:** elimina la soggettività di un LLM giudice ma può risultare severa verso parafrasi inattese o segnalazioni parziali del modello nudo.",
        "- **Analisi Vision opt-in non attivata su `c6`:** verifica intenzionalmente il comportamento predefinito (rilevamento deterministico + avviso trasparente senza invenzione del contenuto dell'immagine).",
        "",
    ]
    return "\n".join(righe)


def scegli_casi(casi: list[CasoDocAB], scelti: list[str] | None) -> list[CasoDocAB]:
    """I casi con l'id in `scelti`, nell'ordine di sempre; tutti se `scelti` è vuoto. Un id sconosciuto è un errore."""
    if not scelti:
        return casi
    ignoti = sorted(set(scelti) - {c.id for c in casi})
    if ignoti:
        raise ValueError(f"casi sconosciuti: {', '.join(ignoti)}; disponibili: {', '.join(c.id for c in casi)}")
    return [c for c in casi if c.id in scelti]


def esegui_benchmark(
    modelli: list[str],
    *,
    url_ollama: str = URL_OLLAMA_PREDEFINITO,
    cartella_tmp: Path = CARTELLA_TMP_PREDEFINITA,
    cartella_uscita: Path = CARTELLA_USCITA_PREDEFINITA,
    mantieni_tmp: bool = False,
    casi_scelti: list[str] | None = None,
) -> dict[str, Any]:
    casi = scegli_casi(costruisci_casi(), casi_scelti)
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
                        f"recall={ma['rilievi_trovati']}/{ma['rilievi_attesi']} ast={ma['astensione_corretta']} "
                        f"fp={ma['falsi_positivi']} inv={ma['citazioni_o_span_inventati']} ({res_a['tempo_s']}s)",
                        flush=True,
                    )
                    esecuzioni.append(res_a)

                    print(f"  [{modello}] {caso.id} -> braccio verice...", end=" ", flush=True)
                    res_b = esegui_braccio_verice(motore, modello, caso, cartelle[caso.id])
                    mb = res_b["metriche"]
                    print(
                        f"recall={mb['rilievi_trovati']}/{mb['rilievi_attesi']} ast={mb['astensione_corretta']} "
                        f"fp={mb['falsi_positivi']} inv={mb['citazioni_o_span_inventati']} "
                        f"cf={res_b['conflitti_confermati']}/{res_b['conflitti_da_verificare']} ({res_b['tempo_s']}s)",
                        flush=True,
                    )
                    esecuzioni.append(res_b)
            finally:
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
                "modalita": c.modalita,
                "file": sorted(c.file_bytes.keys()),
                "rilievi_attesi": len(c.attesi),
                "e_trappola_assente": c.e_trappola_assente,
                "e_pulito": c.e_pulito,
                "e_caso_figura": c.e_caso_figura,
            }
            for c in casi
        ],
        "aggregato": aggrega_per_modello(esecuzioni),
        "esecuzioni": esecuzioni,
    }

    cartella_uscita.mkdir(parents=True, exist_ok=True)
    percorso_json = cartella_uscita / "risultati_ab_documenti.json"
    percorso_md = cartella_uscita / ("REPORT" + "_AB_DOCUMENTI.md")
    percorso_json.write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    percorso_md.write_text(genera_markdown_report(dati), encoding="utf-8")
    print(f"\nSalvati risultati in:\n  - {percorso_json}\n  - {percorso_md}", flush=True)
    return dati


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark A/B cieco: Modello Nudo vs Verice (Documenti Ricchi & GRC).")
    parser.add_argument("--modelli", nargs="+", default=list(MODELLI_PREDEFINITI), help="Modelli Ollama locali.")
    parser.add_argument("--url", default=URL_OLLAMA_PREDEFINITO, help="URL Ollama locale.")
    parser.add_argument("--work-dir", type=Path, default=CARTELLA_TMP_PREDEFINITA, help="Cartella temporanea casi.")
    parser.add_argument("--uscita", type=Path, default=CARTELLA_USCITA_PREDEFINITA, help="Cartella output misure.")
    parser.add_argument("--mantieni-tmp", action="store_true", help="Non elimina la cartella temporanea.")
    parser.add_argument("--casi", nargs="+", default=None, help="Solo questi casi (id), per una diagnosi mirata.")
    args = parser.parse_args(argv)
    esegui_benchmark(
        args.modelli,
        url_ollama=args.url,
        cartella_tmp=args.work_dir,
        cartella_uscita=args.uscita,
        mantieni_tmp=args.mantieni_tmp,
        casi_scelti=args.casi,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
