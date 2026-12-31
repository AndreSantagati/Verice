"""TDD di regressione (Passo A) — Bonifica dei 6 bug emersi dall'audit + trasparenza copertura + sfrondamento.

Verifica in isolamento (100% offline, zero chiamate reali a modelli):
1. Zero perdite silenziose di righe/dati in tabelle_doc, indice_progetto, documenti_mirati,
   confronto_passi e regia_fasi (CSV 2000 righe -> 500/2000 + avvisi e copertura espliciti).
2. ID di provenienza globalmente univoci in regia_fasi (nessun reset di B1 per sezione;
   fonti_globali e fonti nei rilievi puntano sempre al file corretto).
3. Conservazione dei conflitti e stato onesto ("parziale", MAI "verificato") su errore parziale
   alla 2ª coppia in confronto_passi / RevisoreBozza.
4. File Office reali: XLSX con seriali data (46082 -> 2026-03-01, epoch 1900 e 1904, custom numFmt)
   e DOCX con w:gridSpan, w:vMerge e w:sdt/w:sdtContent.
5. Controllo deterministico numeri rigoroso: "4 ore" NON matcha "24 ore", "10%" NON matcha "110%",
   decimali/percentuali/valute (99,9%, 99.9 %, 500 €, € 500, 1.250,50 €, 500 EUR, $100) riconosciuti.
6. Correlatore: porta 6379/tcp (Redis server) + CVE libreria Python redis (requirements.txt / pip)
   MAI catena "verificabile".
7. Sfrondamento: motori.py non forza finti logprobs su Ollama; vuln_scanner default solo_regole;
   compatibilità stretta Python 3.11+ AST.
"""
import ast
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from verice import allegati as AL
from verice import documenti_mirati as DM
from verice import indice_progetto as IP
from verice import motori
from verice import tabelle_doc as TD
from verice import vestiti as V
from verice.vestiti._sicurezza import adattatori_motori as AM
from verice.vestiti._sicurezza import correlatore as CO
from verice.vestiti._sicurezza import grafo_fatti as GF
from verice.vestiti.grc import definizioni as D
from verice.vestiti.grc import regia_fasi as RFA
from verice.vestiti.grc import verifica_affermazioni as VA
from verice.vestiti.vuln_scanner import motore_scan as MS
from verice.vestiti.vuln_scanner import scanner as SC

RADICE = Path(__file__).resolve().parents[1]


METODOLOGIA_DUE_SEZIONI = D.valida({
    "id": "audit-bonifica-due-sez",
    "nome": "Audit Bonifica Conformità",
    "descrizione": "Metodologia minima a due sezioni per test di regressione.",
    "standard": "Norma Test",
    "tipo_valutazione": "conformita",
    "fasi": [
        {
            "id": "firewall",
            "titolo": "Sicurezza Perimetrale Firewall",
            "consegna": "Verifica regole e segmentazione firewall.",
            "tipo": "verifica",
            "prefisso": "FW",
            "stati": [{"valore": "Conforme"}, {"valore": "Non conforme"}],
        },
        {
            "id": "backup",
            "titolo": "Continuità e Backup",
            "consegna": "Verifica frequenza, cifratura e ripristino backup.",
            "tipo": "verifica",
            "prefisso": "BK",
            "stati": [{"valore": "Conforme"}, {"valore": "Non conforme"}],
        },
    ],
    "istruzioni_dominio": "Usa solo fatti documentati.",
    "esempio_guida": "Sistema Audit.",
})


def _zip_bytes(membri: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, contenuto in membri.items():
            zf.writestr(nome, contenuto.encode("utf-8"))
    return buf.getvalue()


# ---------- 1. Zero perdite silenziose di righe/dati ----------

def test_bug1_csv_2000_righe_traccia_copertura_e_propaga_fino_a_regia_fasi():
    intestazione = "ID_Controllo,Asset,Valore,Stato"
    righe_dati = [f"CTR-{i:04d},AS-{i % 50},{i} giorni,OK" for i in range(1, 2001)]
    csv_testo = "\n".join([intestazione, *righe_dati]) + "\n"

    md_csv, tabelle = TD.estrai_csv_strutturato("registro_controlli.csv", csv_testo)
    assert len(tabelle) == 1
    t = tabelle[0]
    assert t["righe_totali"] == 2000
    assert t["righe_lette"] == TD.MAX_RIGHE_TABELLA == 500
    assert t["colonne_totali"] == 4
    assert t["colonne_lette"] == 4
    assert t["troncata"] is True
    assert t["avvisi_copertura"]
    assert any("500" in a and "2000" in a and "registro_controlli.csv" in a for a in t["avvisi_copertura"])
    assert "500" in md_csv and "2000" in md_csv

    # Propagazione verso indice_progetto
    doc = IP.spezza_documento("doc1", "registro_controlli.csv", md_csv)
    assert doc.get("troncato") is True
    assert any("500" in a and "2000" in a for a in (doc.get("avvisi_copertura") or []))
    nodi_tab = [n for n in doc["nodi"] if n["tipo_blocco"] == "tabella"]
    assert len(nodi_tab) == 1
    assert nodi_tab[0]["troncato"] is True
    assert nodi_tab[0]["righe_lette"] == 500
    assert nodi_tab[0]["righe_totali"] == 2000

    # Propagazione verso documenti_mirati.recupera_mirato
    indice = {
        "documenti": [doc],
        "nodi": doc["nodi"],
        "grafo": IP.costruisci_grafo(doc["nodi"]),
        "avvisi": list(doc.get("avvisi_copertura") or []),
    }
    rec = DM.recupera_mirato(indice, "CTR-0001 registro controlli", budget_caratteri=20000)
    assert rec.get("avvisi_copertura")
    assert any("500" in a and "2000" in a for a in rec["avvisi_copertura"])

    # Propagazione verso regia_fasi (Crea documento e Revisiona bozza)
    def chiama_crea(sistema, utente, schema=None):
        voce = schema["properties"]["voci"]["items"]["properties"]
        id_validi = voce["fonti_id"]["items"]["enum"]
        fid = id_validi[0]
        return {
            "testo": json.dumps({
                "voci": [{
                    "nome": "Controllo registro",
                    "collegati": [],
                    "motivazione": f"Verificato su [{fid}].",
                    "fonti_id": [fid],
                    "stato": "Conforme",
                }]
            }, ensure_ascii=False),
            "token_in": 100,
            "token_out": 30,
            "tempo": 0.01,
        }

    regia = RFA.RegiaFasi(
        chiama_crea,
        {"registro_controlli.csv": md_csv},
        METODOLOGIA_DUE_SEZIONI,
        "Sistema",
        "Ambito",
        documenti_testo={"registro_controlli.csv": md_csv},
    )
    md_out, info = regia.esegui()
    assert "copertura" in info
    assert info.get("avvisi")
    assert any("500" in a and "2000" in a for a in info["avvisi"])
    assert "Copertura" in md_out and "500" in md_out and "2000" in md_out


def test_bug1_taglio_caratteri_blocco_atomico_non_silenzioso():
    righe_lunghe = "\n".join(f"| K{i} | " + ("valore_lungo_" * 20) + " |" for i in range(90))
    testo_tab = "[Tabella T1]\n| Chiave | Descrizione |\n| --- | --- |\n" + righe_lunghe
    assert len(testo_tab) > IP.MAX_CARATTERI_BLOCCO_ATOMICO

    doc = IP.spezza_documento("doc_big", "grande.md", testo_tab)
    nodo = doc["nodi"][0]
    assert nodo["troncato"] is True
    assert nodo["caratteri_totali"] == len(testo_tab)
    assert nodo["caratteri_letti"] == len(nodo["testo"]) < nodo["caratteri_totali"]
    assert any("grande.md" in a for a in doc["avvisi_copertura"])


# ---------- 2. ID di provenienza globalmente univoci in regia_fasi ----------

def test_bug2_id_globali_univoci_tra_sezioni_e_attribuzione_file_corretta():
    doc_fw = "## Regole Firewall\nIl firewall perimetrale blocca la porta 22 verso internet e filtra la DMZ."
    doc_bk = "## Politica Backup\nIl backup notturno viene cifrato con AES-256 e replicato ogni 24 ore."
    bozza = (
        "# Bozza Audit\n\n"
        "## 1. Sicurezza Perimetrale Firewall\n"
        "Il firewall consente SSH aperto da qualsiasi indirizzo.\n\n"
        "## 2. Continuità e Backup\n"
        "I backup sono eseguiti una volta al mese senza cifratura.\n"
    )

    id_visti_per_sezione: list[list[str]] = []

    def chiama_rev(sistema, utente, schema=None):
        if "e_esito" in schema["properties"]:
            return {
                "testo": json.dumps({
                    "motivazione": "Nessuna contraddizione aggiuntiva.",
                    "span_a": "",
                    "span_b": "",
                    "esito": "coerenti",
                }),
                "token_in": 60, "token_out": 20, "tempo": 0.01,
            }
        id_validi = schema["properties"]["rilievi"]["items"]["properties"]["fonti_id"]["items"]["enum"]
        id_visti_per_sezione.append(list(id_validi))
        # Sceglie l'ID del blocco che cita il file pertinente alla sezione corrente nel prompt
        target_file = "firewall.md" if "Sicurezza Perimetrale Firewall" in utente else "backup.md"
        scelto = id_validi[0]
        for bid in id_validi:
            if f"[{bid}] ({target_file}" in utente:
                scelto = bid
                break
        return {
            "testo": json.dumps({
                "rilievi": [{
                    "problema": f"La bozza contraddice quanto riportato in [{scelto}].",
                    "correzione": f"Allineare il testo ai requisiti documentati in [{scelto}].",
                    "fonti_id": [scelto],
                    "tipo": "errore",
                }],
                "giudizio": f"Rilevata discrepanza rispetto a [{scelto}].",
            }, ensure_ascii=False),
            "token_in": 100, "token_out": 40, "tempo": 0.01,
        }

    rev = RFA.RevisoreBozza(
        chiama_rev,
        {"firewall.md": doc_fw, "backup.md": doc_bk},
        "bozza.md",
        bozza,
        METODOLOGIA_DUE_SEZIONI,
        "Sistema",
        "Ambito",
        documenti_testo={"firewall.md": doc_fw, "backup.md": doc_bk},
        max_coppie_confronto=0,
    )
    _, info = rev.esegui()
    dati_rev = info["revisione"]
    assert "fonti_globali" in dati_rev
    fonti_g = dati_rev["fonti_globali"]

    # I due blocchi di file diversi devono avere ID globali distinti (B1 e B2)
    file_per_id = {fid: meta["file"] for fid, meta in fonti_g.items()}
    assert "firewall.md" in file_per_id.values()
    assert "backup.md" in file_per_id.values()
    assert len(fonti_g) >= 2

    # Il rilievo sulla sezione Firewall deve puntare a firewall.md, NON a backup.md!
    sez_fw = next(s for s in dati_rev["sezioni"] if "Firewall" in s["titolo"])
    sez_bk = next(s for s in dati_rev["sezioni"] if "Backup" in s["titolo"])
    assert sez_fw["rilievi"][0]["fonti"][0]["file"] == "firewall.md"
    assert sez_bk["rilievi"][0]["fonti"][0]["file"] == "backup.md"
    assert sez_fw["rilievi"][0]["fonti_id"][0] != sez_bk["rilievi"][0]["fonti_id"][0]


# ---------- 3. Conservazione conflitti e stato onesto su errore parziale ----------

def test_bug3_errore_seconda_coppia_conserva_primo_conflitto_e_stato_non_verificato():
    doc_soglie = (
        "## Politica Chiavi\nLa rotazione delle chiavi API avviene ogni 90 giorni obbligatoriamente.\n\n"
        "## Politica Sessioni\nIl timeout delle sessioni amministrative è fissato a 15 minuti.\n"
    )
    bozza = (
        "# Bozza Audit\n\n"
        "## 1. Sicurezza Perimetrale Firewall\n"
        "La rotazione delle chiavi API avviene ogni 365 giorni nel sistema.\n\n"
        "## 2. Continuità e Backup\n"
        "Il timeout delle sessioni amministrative è fissato a 120 minuti nel sistema.\n"
    )

    chiamate_confronto = {"n": 0}

    def chiama_parziale(sistema, utente, schema=None):
        if "b_id_evidenza" in schema["properties"]:
            chiamate_confronto["n"] += 1
            if chiamate_confronto["n"] == 1:
                ev = next(x for x in schema["properties"]["b_id_evidenza"]["enum"] if isinstance(x, str))
                if "365 giorni" in utente and "90 giorni" in utente:
                    va, vb = "365 giorni", "90 giorni"
                else:
                    va, vb = "120 minuti", "15 minuti"
                return {
                    "testo": json.dumps({
                        "motivazione": f"Discordanza tra {va} e {vb}.",
                        "id_evidenza": ev,
                        "valore_fonte": vb,
                        "valore_affermato": va,
                        "esito": "contraddetta",
                    }),
                    "token_in": 80, "token_out": 30, "tempo": 0.01,
                }
            raise RuntimeError("Timeout simulato sul secondo confronto")
        return {
            "testo": json.dumps({"rilievi": [], "giudizio": "Sezione esaminata."}),
            "token_in": 80, "token_out": 20, "tempo": 0.01,
        }

    rev = RFA.RevisoreBozza(
        chiama_parziale,
        {"soglie.md": doc_soglie},
        "bozza.md",
        bozza,
        METODOLOGIA_DUE_SEZIONI,
        "Sistema",
        "Ambito",
        documenti_testo={"soglie.md": doc_soglie},
        max_chiamate_verifica=10,
    )
    md_out, info = rev.esegui()
    assert chiamate_confronto["n"] >= 2
    # Il 1° conflitto DEVE essere conservato
    assert len(info["revisione"]["conflitti"]) == 1
    assert info["revisione"]["conflitti"][0]["id"] == "CF1"
    # Lo stato finale NON può essere "verificato"
    assert info["stato"] != "verificato"
    assert info["stato"] == "parziale"
    assert info["revisione"]["stato"] == "parziale"
    assert info["revisione"]["verifica_affermazioni"]["affermazioni_fallite"] >= 1
    assert info["revisione"]["verifica_affermazioni"]["errori"]
    assert "parziale" in md_out.lower() or "fallit" in md_out.lower() or "incomplet" in md_out.lower()


# ---------- 4. Lettura corretta di file Office reali (XLSX date + DOCX merge/sdt) ----------

def test_bug4_xlsx_seriale_data_46082_e_epoch_1904_e_custom_format():
    # 1. Sistema 1900 standard: 46082 -> 2026-03-01; custom format con testo letterale non data
    xlsx_1900 = _zip_bytes({
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Scadenze" sheetId="1" r:id="rId1"/></sheets>'
            '</workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'
        ),
        "xl/sharedStrings.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>Attivita</t></si>'
            '<si><t>Scadenza</t></si>'
            '<si><t>ScadenzaCustom</t></si>'
            '<si><t>Importo</t></si>'
            '<si><t>Audit Annuale</t></si>'
            '</sst>'
        ),
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="2">'
            '<numFmt numFmtId="164" formatCode="dd/mm/yyyy"/>'
            '<numFmt numFmtId="165" formatCode="#,##0 &quot;day&quot;"/>'
            '</numFmts>'
            '<cellXfs count="4">'
            '<xf numFmtId="0"/>'
            '<xf numFmtId="14"/>'
            '<xf numFmtId="164"/>'
            '<xf numFmtId="165"/>'
            '</cellXfs>'
            '</styleSheet>'
        ),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>'
            '<row r="1">'
            '<c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="s"><v>1</v></c>'
            '<c r="C1" t="s"><v>2</v></c>'
            '<c r="D1" t="s"><v>3</v></c>'
            '</row>'
            '<row r="2">'
            '<c r="A2" t="s"><v>4</v></c>'
            '<c r="B2" s="1"><v>46082</v></c>'
            '<c r="C2" s="2"><v>46082</v></c>'
            '<c r="D2" s="3"><v>500</v></c>'
            '</row>'
            '</sheetData>'
            '</worksheet>'
        ),
    })

    md, tabs = TD.estrai_xlsx_strutturato("scadenze.xlsx", xlsx_1900)
    assert len(tabs) == 1
    riga = tabs[0]["righe"][0]
    assert riga[1] == "2026-03-01", riga
    assert riga[2] == "2026-03-01", riga
    # La cella con formato numerico + stringa letterale "day" tra virgolette NON va convertita in data
    assert riga[3] == "500", riga
    assert "46082" not in md
    assert "2026-03-01" in md

    # 2. Sistema 1904 (Mac legacy): date1904="1", seriale 0 -> 1904-01-01, seriale 44620 -> 2026-03-01
    xlsx_1904 = _zip_bytes({
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<workbookPr date1904="1"/>'
            '<sheets><sheet name="Mac" sheetId="1" r:id="rId1"/></sheets>'
            '</workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'
        ),
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs>'
            '</styleSheet>'
        ),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Data</t></is></c></row>'
            '<row r="2"><c r="A2" s="1"><v>44620</v></c></row>'
            '</sheetData>'
            '</worksheet>'
        ),
    })
    _, tabs_1904 = TD.estrai_xlsx_strutturato("mac.xlsx", xlsx_1904)
    assert tabs_1904[0]["righe"][0][0] == "2026-03-01"


def test_bug4_docx_gridspan_vmerge_e_content_controls_sdt():
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{w}"><w:body>'
        # Paragrafo dentro w:sdt -> w:sdtContent a livello body
        f'<w:sdt><w:sdtPr><w:alias w:val="TitoloCtrl"/></w:sdtPr><w:sdtContent>'
        f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Controllo Contenuto Body</w:t></w:r></w:p>'
        f'<w:p><w:r><w:t>Testo estratto da controllo contenuto esterno.</w:t></w:r></w:p>'
        f'</w:sdtContent></w:sdt>'
        # Tabella dentro w:sdt -> w:sdtContent con gridSpan, vMerge e w:sdt dentro cella
        f'<w:sdt><w:sdtContent><w:tbl>'
        # Header: 3 colonne
        f'<w:tr>'
        f'<w:tc><w:p><w:r><w:t>Area</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>Controllo</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>Stato</w:t></w:r></w:p></w:tc>'
        f'</w:tr>'
        # Riga 1: vMerge restart su col 0 + sdt dentro cella col 2
        f'<w:tr>'
        f'<w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>Rete</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>Firewall</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:sdt><w:sdtContent><w:p><w:r><w:t>ATTIVO_SDT</w:t></w:r></w:p></w:sdtContent></w:sdt></w:tc>'
        f'</w:tr>'
        # Riga 2: vMerge continuazione su col 0 -> col 1 deve restare VPN, col 2 deve restare MANCANTE
        f'<w:tr>'
        f'<w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>'
        f'<w:tc><w:p><w:r><w:t>VPN</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>MANCANTE</w:t></w:r></w:p></w:tc>'
        f'</w:tr>'
        # Riga 3: gridSpan=2 su col 0..1 -> col 2 deve restare ALLINEATA (non slittata a col 1!)
        f'<w:tr>'
        f'<w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Sezione Unita</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>CONFORME_COL3</w:t></w:r></w:p></w:tc>'
        f'</w:tr>'
        f'</w:tbl></w:sdtContent></w:sdt>'
        f'</w:body></w:document>'
    )
    docx_bytes = _zip_bytes({"word/document.xml": doc_xml})
    testo, tabs = TD.estrai_docx_strutturato("reale.docx", docx_bytes)

    assert "Controllo Contenuto Body" in testo
    assert "Testo estratto da controllo contenuto esterno." in testo
    assert len(tabs) == 1
    righe = tabs[0]["righe"]
    assert len(righe) == 3
    # Riga 1: sdt dentro cella estratto
    assert righe[0] == ["Rete", "Firewall", "ATTIVO_SDT"]
    # Riga 2: vMerge allineato (VPN in col 1, MANCANTE in col 2, Rete ereditato o cella 0 occupata)
    assert righe[1][1] == "VPN"
    assert righe[1][2] == "MANCANTE"
    # Riga 3: gridSpan=2 -> CONFORME_COL3 DEVE stare in colonna 2 (indice 2), NON in indice 1!
    assert righe[2][0] == "Sezione Unita"
    assert righe[2][2] == "CONFORME_COL3"


# ---------- 5. Controllo deterministico sui numeri rigoroso ----------

def test_bug5_confini_numerici_strettissimi_percentuali_e_valute():
    blocchi = [{
        "bid": "T1",
        "id_provenienza": "T1",
        "tipo_blocco": "tabella",
        "file": "sla.csv",
        "sezione": "Tabella T1",
        "testo": (
            "[Tabella T1]\n"
            "| Parametro | Valore |\n"
            "| --- | --- |\n"
            "| RTO massimo | 24 ore |\n"
            "| Capacità picco | 110% |\n"
            "| SLA disponibilità | 99,9% |\n"
            "| Penale base | 500 € |\n"
            "| Budget extra | 1.250,50 € |\n"
            "| Fee USD | $100 |\n"
        ),
    }]

    # "4 ore" NON deve MAI risultare presente dentro "24 ore"!
    v_4ore = DM.verifica_riferimenti_strutturati("Secondo [T1] il tempo di ripristino è 4 ore.", blocchi)
    assert v_4ore["ok"] is False
    assert any("4 ore" in x["valore"] for x in v_4ore["valori_tabella_non_riscontrati"])

    # "10%" NON deve MAI risultare presente dentro "110%"!
    v_10pct = DM.verifica_riferimenti_strutturati("La tabella [T1] indica una soglia del 10%.", blocchi)
    assert v_10pct["ok"] is False
    assert any("10%" in x["valore"] for x in v_10pct["valori_tabella_non_riscontrati"])

    # Decimali, percentuali (attaccate o spaziate) e valute (prima o dopo) validi
    v_ok = DM.verifica_riferimenti_strutturati(
        "In [T1] l'RTO è 24 ore, la disponibilità è 99,9% (ovvero 99.9 %), "
        "la penale è 500 € (anche € 500 o 500 EUR), il budget è 1.250,50 € e la fee è $100.",
        blocchi,
    )
    assert v_ok["ok"] is True, v_ok

    # Valuta inesistente deve essere rilevata come non riscontrata
    v_euro_err = DM.verifica_riferimenti_strutturati("La penale in [T1] è 900 €.", blocchi)
    assert v_euro_err["ok"] is False
    assert any("900" in x["valore"] for x in v_euro_err["valori_tabella_non_riscontrati"])

    # Anche in verifica_affermazioni: estrazione valori tipizzati riconosce 99,9%, 500 €, 1.250,50 €, $100
    tipi = VA.estrai_valori_tipizzati("SLA 99,9% e penale 500 € con tetto 1.250,50 € e fee $100.")
    gruppi = {x["tipo"] for x in tipi}
    chiavi = {x["chiave_cmp"] for x in tipi}
    assert "percentuale" in gruppi
    assert "valuta" in gruppi
    assert 99.9 in chiavi
    assert ("EUR", 500.0) in chiavi
    assert ("EUR", 1250.5) in chiavi
    assert ("USD", 100.0) in chiavi


# ---------- 6. Correlatore: mai catena verificabile server vs libreria client ----------

def test_bug6_correlatore_redis_server_e_libreria_python_mai_verificabile():
    nmap_redis = """Starting Nmap 7.94 ( https://nmap.org )
Nmap scan report for cache.esempio.local (10.0.0.9)
PORT     STATE SERVICE VERSION
6379/tcp open  redis   Redis key-value store 7.0.12
5432/tcp open  postgresql PostgreSQL DB 15.2
"""
    trivy_client = {
        "SchemaVersion": 2,
        "ArtifactName": ".",
        "ArtifactType": "filesystem",
        "Results": [{
            "Target": "requirements.txt",
            "Class": "lang-pkgs",
            "Type": "pip",
            "Vulnerabilities": [
                {
                    "VulnerabilityID": "CVE-2023-28858",
                    "PkgName": "redis",
                    "InstalledVersion": "4.5.1",
                    "FixedVersion": "4.5.3",
                    "Severity": "HIGH",
                    "Title": "redis-py: async connection pool leaves connection open",
                },
                {
                    "VulnerabilityID": "CVE-2023-99999",
                    "PkgName": "postgresql",
                    "InstalledVersion": "1.0.0",
                    "FixedVersion": "1.1.0",
                    "Severity": "HIGH",
                    "Title": "client driver issue",
                },
            ],
        }],
    }
    with GF.GrafoFatti() as g:
        sid = g.apri_scansione("audit-redis")
        g.registra(sid, AM.da_nmap(nmap_redis) + AM.da_trivy_json(trivy_client))
        g.numera(sid)
        catene = CO.correla(g, sid)

    esposizioni = [c for c in catene if c["tipo"] == "esposizione"]
    # MAI una catena "verificabile" tra porta server 6379/5432 e libreria client Python!
    assert not any(c["certezza"] == "verificabile" for c in esposizioni), esposizioni
    for c in esposizioni:
        assert c["certezza"] == "ipotesi"
        assert any("libreria" in p["motivo"].lower() for p in c["passi"])


# ---------- 7. Sfrondamento + AST Python 3.11+ ----------

def test_passo2_ollama_niente_finti_logprobs_e_vuln_scanner_default_solo_regole():
    # 1. vuln_scanner manifest e scanner default = solo_regole (0 chiamate LLM)
    manifest = V.leggi_manifest(V.CARTELLA_INTERNI / "vuln_scanner")
    opt_analisi = next(o for o in manifest["opzioni_messaggio"] if o["id"] == "analisi")
    assert opt_analisi["predefinito"] == "solo_regole"

    lib = MS.Libreria(MS.carica_regole())
    ev = list(SC.esegui(None, "m", '```python\neval(x)\n```', {}, lib))
    ris = json.loads(next(a["contenuto"] for a in ev[-1]["artefatti"] if a["nome"] == "risultati_vuln_scan.json"))
    assert ris["opzioni"]["analisi"] == "solo_regole"
    assert ris["modello"] is None

    # 2. motori.py su Ollama non forza confidenza finta né richiede logprobs nel payload
    catturati = []

    def handler(req: httpx.Request) -> httpx.Response:
        catturati.append(json.loads(req.content.decode("utf-8")))
        corpo = (
            json.dumps({"message": {"role": "assistant", "content": '{"ok": true}'}, "done": False}) + "\n"
            + json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
                          "prompt_eval_count": 20, "eval_count": 5}) + "\n"
        )
        return httpx.Response(200, text=corpo)

    ollama = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen2.5:7b"], {})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        _, fine = motori.chat_completa(
            ollama, "qwen2.5:7b", [{"role": "user", "content": "test"}],
            client=client, logprobs=True,
        )
    assert "logprobs" not in catturati[0]
    assert "confidenza" not in fine


def test_compatibilita_ast_python_311_file_modificati():
    file_controllati = [
        RADICE / "src/verice/tabelle_doc.py",
        RADICE / "src/verice/allegati.py",
        RADICE / "src/verice/indice_progetto.py",
        RADICE / "src/verice/documenti_mirati.py",
        RADICE / "src/verice/motori.py",
        RADICE / "src/verice/vestiti/grc/verifica_affermazioni.py",
        RADICE / "src/verice/vestiti/grc/regia_fasi.py",
        RADICE / "src/verice/vestiti/_sicurezza/correlatore.py",
        RADICE / "src/verice/vestiti/_sicurezza/adattatori_motori.py",
        RADICE / "src/verice/vestiti/vuln_scanner/motore_scan.py",
        RADICE / "src/verice/vestiti/vuln_scanner/scanner.py",
        Path(__file__).resolve(),
    ]
    for p in file_controllati:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))


def test_revisione_un_rilievo_bozza_tabella_corretto_non_e_marcato_non_riscontrato():
    """21/12/2026: «la bozza dice 24 ore, [T1] impone 4 ore» usciva con «[VALORE NON RISCONTRATO IN [T1]: 24 ore]»
    e contava come citazione inventata. Un valore davvero assente da bozza e tabella resta marcato."""
    bozza = "Il tempo massimo di ripristino (RTO sistema core) è stabilito in 24 ore."
    rev = RFA.RevisoreBozza(lambda *a, **k: None, {"sla.md": "x"}, "bozza.md", bozza, METODOLOGIA_DUE_SEZIONI,
                            "Sistema", "Ambito", documenti_testo={"sla.md": "x"})
    t1 = {"bid": "B2", "id_provenienza": "T1", "testo": "[Tabella T1] | Parametro | Valore |\n| RTO sistema core | 4 ore |"}
    giusto = {"tipo": "errore", "problema": "La bozza indica un RTO di 24 ore, mentre la tabella [T1] impone 4 ore.",
              "correzione": "Portare l'RTO a 4 ore come richiesto da [T1].", "fonti_id": ["T1"]}
    r = rev.valida({"rilievi": [giusto], "giudizio": "La sezione non rispetta [T1]."}, set(), [t1], ["T1"])
    assert "NON RISCONTRATO" not in r["rilievi"][0]["problema"]
    assert rev.telemetria_ia()["valori_tabella_non_riscontrati"] == []
    sbagliato = {**giusto, "problema": "La bozza indica un RTO di 24 ore, mentre la tabella [T1] impone 8 ore."}
    r = rev.valida({"rilievi": [sbagliato], "giudizio": "La sezione non rispetta [T1]."}, set(), [t1], ["T1"])
    assert "[VALORE NON RISCONTRATO IN [T1]: 8 ore]" in r["rilievi"][0]["problema"]
    assert {"tabella": "[T1]", "valore": "8 ore"} in rev.telemetria_ia()["valori_tabella_non_riscontrati"]
