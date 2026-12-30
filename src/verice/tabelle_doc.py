"""Estrazione deterministica e strutturata di tabelle da DOCX, PDF, CSV e XLSX.

- Zero dipendenze Python obbligatorie oltre la libreria standard.
- Supporto graceful upgrade opzionale a ``python-docx`` e ``pdfplumber`` se presenti in ambiente
  (importati dinamicamente), con parser nativi deterministici di fallback sempre attivi.
- Guardrail rigorosi contro zip-bomb, path traversal e XXE / DOCTYPE su archivi OOXML.
- Compatibile con Python 3.11+.
"""
import csv
from collections import OrderedDict
from datetime import date, timedelta
import hashlib
import importlib
import io
import math
import re
import threading
import xml.etree.ElementTree as ET
import zipfile

MAX_RIGHE_TABELLA = 500
MAX_COLONNE = 40
MAX_TABELLE_FILE = 60
MAX_CARATTERI_CELLA = 500
MAX_BYTE_DECOMPRESSI_ZIP = 32 * 1024 * 1024
MAX_MEMBRI_ZIP = 400

_RE_DOCTYPE_XXE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_RE_RIGA_COL_XLSX = re.compile(r"^([A-Za-z]+)(\d+)$")
_RE_SEPARATORE_LAYOUT = re.compile(r"\s{2,}|\t+")

_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class ErroreTabella(ValueError):
    """Documento o archivio tabellare non valido, corrotto o bloccato per sicurezza."""


# ---------- Pulizia celle, Markdown e struttura canonica ----------

def pulisci_cella(valore: object) -> str:
    """Normalizza una cella eliminando newline/spazi multipli ed escapando pipe Markdown."""
    if valore is None:
        return ""
    s = str(valore).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"[ \t]+", " ", s).strip()
    s = s.replace("|", r"\|")
    if len(s) > MAX_CARATTERI_CELLA:
        s = s[: MAX_CARATTERI_CELLA - 1].rstrip() + "…"
    return s


def tabella_in_markdown(intestazioni: list[str], righe: list[list[str]]) -> str:
    """Converte intestazioni e righe pulite in tabella Markdown standard."""
    colonne = max(
        len(intestazioni),
        max((len(r) for r in righe), default=0),
    )
    if colonne <= 0:
        return ""
    colonne = min(colonne, MAX_COLONNE)
    head = [pulisci_cella(intestazioni[i] if i < len(intestazioni) else "") for i in range(colonne)]
    if not any(head):
        head = [f"Col{i + 1}" for i in range(colonne)]
    linee = [
        "| " + " | ".join(head) + " |",
        "| " + " | ".join(["---"] * colonne) + " |",
    ]
    for riga in righe[:MAX_RIGHE_TABELLA]:
        celle = [pulisci_cella(riga[i] if i < len(riga) else "") for i in range(colonne)]
        if any(celle):
            linee.append("| " + " | ".join(celle) + " |")
    return "\n".join(linee)


def costruisci_tabella(
    tid: str,
    nome_file: str,
    intestazioni: list[str],
    righe: list[list[str]],
    *,
    pagina: int | None = None,
    sezione: str | None = None,
    sorgente: str = "csv",
    righe_totali: int | None = None,
    colonne_totali: int | None = None,
    avvisi_extra: list[str] | None = None,
) -> dict:
    """Costruisce la rappresentazione canonica di una tabella estratta con contatori di copertura."""
    col_raw = max(len(intestazioni), max((len(r) for r in righe), default=0))
    colonne_totali_eff = max(col_raw, int(colonne_totali)) if colonne_totali is not None else col_raw
    colonne = min(MAX_COLONNE, col_raw)
    head = [pulisci_cella(intestazioni[i] if i < len(intestazioni) else "") for i in range(colonne)]

    righe_non_vuote_all = 0
    righe_pulite: list[list[str]] = []
    for riga in righe:
        if not any(pulisci_cella(c) for c in riga):
            continue
        righe_non_vuote_all += 1
        if len(righe_pulite) < MAX_RIGHE_TABELLA:
            celle = [pulisci_cella(riga[i] if i < len(riga) else "") for i in range(colonne)]
            if any(celle):
                righe_pulite.append(celle)

    righe_totali_eff = max(righe_non_vuote_all, int(righe_totali)) if righe_totali is not None else righe_non_vuote_all
    righe_lette = len(righe_pulite)
    colonne_lette = colonne
    troncata = (righe_lette < righe_totali_eff) or (colonne_lette < colonne_totali_eff)

    avvisi_copertura: list[str] = []
    if righe_lette < righe_totali_eff:
        avvisi_copertura.append(
            f"{nome_file} (Tabella {tid}): lette {righe_lette} righe su {righe_totali_eff} "
            f"(troncata per limite di sicurezza)"
        )
    if colonne_lette < colonne_totali_eff:
        avvisi_copertura.append(
            f"{nome_file} (Tabella {tid}): lette {colonne_lette} colonne su {colonne_totali_eff} "
            f"(troncata per limite di sicurezza)"
        )
    for av in avvisi_extra or ():
        if av and av not in avvisi_copertura:
            avvisi_copertura.append(av)

    # Per le strutture JSON conserviamo i valori leggibili senza backslash prima del pipe
    head_dati = [c.replace(r"\|", "|") for c in head]
    righe_dati = [[c.replace(r"\|", "|") for c in r] for r in righe_pulite]
    md = tabella_in_markdown(head_dati, righe_dati)
    return {
        "id": tid,
        "file": nome_file,
        "pagina": pagina,
        "sezione": sezione,
        "intestazioni": head_dati,
        "righe": righe_dati,
        "righe_totali": righe_totali_eff,
        "righe_lette": righe_lette,
        "colonne_totali": colonne_totali_eff,
        "colonne_lette": colonne_lette,
        "troncata": troncata,
        "avvisi_copertura": avvisi_copertura,
        "markdown": md,
        "sorgente": sorgente,
    }


def formatta_blocco_tabella(tab: dict, *, prefisso_sezione: str = "") -> str:
    """Formatta il blocco testuale con marcatore esplicito ``[Tabella T# ...]`` + Markdown
    e, in caso di taglio, nota esplicita di copertura immediatamente allegata al blocco."""
    parti_meta = [f"Tabella {tab['id']}"]
    if tab.get("pagina") is not None:
        parti_meta.append(f"Pagina {tab['pagina']}")
    if tab.get("sezione"):
        etichetta = f"{prefisso_sezione}{tab['sezione']}" if prefisso_sezione else str(tab["sezione"])
        parti_meta.append(etichetta)
    intestazione = "[" + " · ".join(parti_meta) + "]"
    corpo = f"{intestazione}\n{tab['markdown']}"
    avvisi = tab.get("avvisi_copertura") or []
    if avvisi:
        note = "\n".join(f"> ⚠ Copertura: {av}" for av in avvisi)
        corpo = f"{corpo}\n{note}"
    return corpo


# ---------- Sicurezza ZIP e XML (anti path-traversal, zip-bomb, XXE) ----------

def valida_zip_sicuro(zf: zipfile.ZipFile, *, max_byte: int = MAX_BYTE_DECOMPRESSI_ZIP) -> None:
    """Controlla path traversal, numero membri e dimensione decompressa dichiarata di uno ZIP."""
    voci = zf.infolist()
    if len(voci) > MAX_MEMBRI_ZIP:
        raise ErroreTabella(f"Archivio troppo complesso (oltre {MAX_MEMBRI_ZIP} elementi).")
    totale = 0
    for info in voci:
        nome = info.filename.replace("\\", "/")
        if not nome or nome.startswith("/") or ":" in nome.split("/")[0]:
            raise ErroreTabella("Percorso non valido all'interno dell'archivio.")
        if ".." in nome.split("/"):
            raise ErroreTabella("Percorso di risalita (..) non ammesso nell'archivio.")
        if info.file_size < 0 or info.file_size > max_byte:
            raise ErroreTabella("Dimensione decompressa eccessiva nell'archivio (possibile zip-bomb).")
        totale += info.file_size
        if totale > max_byte:
            raise ErroreTabella("Dimensione totale decompressa eccessiva nell'archivio (possibile zip-bomb).")


def leggi_membro_zip_sicuro(
    zf: zipfile.ZipFile,
    nome_membro: str,
    *,
    budget_rimasto: list[int],
) -> bytes:
    """Legge un membro dello ZIP controllando i byte realmente decompressi in streaming."""
    pezzi: list[bytes] = []
    with zf.open(nome_membro, "r") as f:
        while True:
            blocco = f.read(65536)
            if not blocco:
                break
            budget_rimasto[0] -= len(blocco)
            if budget_rimasto[0] < 0:
                raise ErroreTabella("Limite di decompressione archivio superato (possibile zip-bomb).")
            pezzi.append(blocco)
    return b"".join(pezzi)


def parse_xml_sicuro(raw: bytes) -> ET.Element:
    """Parsifica XML rifiutando esplicitamente DOCTYPE ed ENTITY (anti-XXE / Billion Laughs)."""
    if _RE_DOCTYPE_XXE.search(raw):
        raise ErroreTabella("Dichiarazioni XML DOCTYPE/ENTITY non ammesse per sicurezza.")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as e:
        raise ErroreTabella(f"XML non valido nell'archivio: {e}.") from e


# ---------- 1. CSV ----------

def _rileva_delimitatore_csv(testo: str) -> str:
    righe_campione = [r for r in testo.splitlines()[:20] if r.strip()]
    if not righe_campione:
        return ","
    migliore = ","
    miglior_score = -1
    for delim in (",", ";", "\t"):
        conteggi = []
        for r in righe_campione:
            try:
                campi = next(csv.reader([r], delimiter=delim))
            except csv.Error:
                continue
            conteggi.append(len(campi))
        if not conteggi or max(conteggi) < 2:
            continue
        primo = conteggi[0]
        coerenti = sum(1 for c in conteggi if c == primo and c >= 2)
        score = coerenti * 10 + primo
        if score > miglior_score:
            miglior_score = score
            migliore = delim
    return migliore


def estrai_csv_strutturato(nome_file: str, testo: str) -> tuple[str, list[dict]]:
    """Converte un CSV in tabella canonica ``T1`` + blocco Markdown strutturato senza perdite silenziose."""
    norm = (testo or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not norm:
        return "", []
    delim = _rileva_delimitatore_csv(norm)
    intestazioni: list[str] | None = None
    righe_tenute: list[list[str]] = []
    righe_dati_totali = 0
    colonne_totali = 0
    lettore = csv.reader(io.StringIO(norm), delimiter=delim)
    for riga in lettore:
        if not any(c.strip() for c in riga):
            continue
        colonne_totali = max(colonne_totali, len(riga))
        if intestazioni is None:
            intestazioni = riga[:MAX_COLONNE]
        else:
            righe_dati_totali += 1
            if len(righe_tenute) < MAX_RIGHE_TABELLA:
                righe_tenute.append(riga[:MAX_COLONNE])
    if intestazioni is None:
        return norm, []
    tab = costruisci_tabella(
        "T1",
        nome_file,
        intestazioni,
        righe_tenute,
        sorgente="csv",
        righe_totali=righe_dati_totali,
        colonne_totali=colonne_totali,
    )
    return formatta_blocco_tabella(tab), [tab]


# ---------- 2. XLSX (stdlib zipfile + XML, zero openpyxl) ----------

def _indice_colonna_xlsx(rif_cella: str) -> int | None:
    m = _RE_RIGA_COL_XLSX.match((rif_cella or "").strip())
    if not m:
        return None
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col - 1


def _leggi_shared_strings(zf: zipfile.ZipFile, budget: list[int]) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    raw = leggi_membro_zip_sicuro(zf, "xl/sharedStrings.xml", budget_rimasto=budget)
    root = parse_xml_sicuro(raw)
    out: list[str] = []
    for si in root.findall(f"{_NS_S}si"):
        testi = [t.text or "" for t in si.iter(f"{_NS_S}t")]
        out.append("".join(testi))
    return out


_NUMFMT_DATA_BUILTIN = frozenset({
    14, 15, 16, 17, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36,
    50, 51, 52, 53, 54, 55, 56, 57, 58,
})
_NUMFMT_ORA_BUILTIN = frozenset({18, 19, 20, 21, 45, 46, 47})
_NUMFMT_DATAORA_BUILTIN = frozenset({22})
_RE_FMT_LETTERALI = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')


def _classifica_format_code_xlsx(format_code: str) -> str | None:
    """Classifica un ``formatCode`` custom Excel come ``'date'``, ``'time'``, ``'datetime'`` o ``None``.
    Ignora le stringhe letterali tra virgolette, i caratteri escapati e i modificatori tra parentesi quadre."""
    sezione = (format_code or "").split(";", 1)[0]
    pulito = _RE_FMT_LETTERALI.sub("", sezione).lower()
    if not pulito:
        return None
    ha_data = bool(re.search(r"[yd]", pulito))
    ha_ora = bool(re.search(r"[hs]", pulito))
    if ha_data and ha_ora:
        return "datetime"
    if ha_data:
        return "date"
    if ha_ora:
        return "time"
    if "m" in pulito and not re.search(r"[#0?]", pulito):
        return "date"
    return None


def _leggi_stili_data_xlsx(zf: zipfile.ZipFile, budget: list[int]) -> dict[int, str]:
    """Legge ``xl/styles.xml`` e restituisce ``{indice_stile_s: 'date'|'time'|'datetime'}``."""
    if "xl/styles.xml" not in zf.namelist():
        return {}
    raw = leggi_membro_zip_sicuro(zf, "xl/styles.xml", budget_rimasto=budget)
    root = parse_xml_sicuro(raw)

    custom_fmts: dict[int, str] = {}
    num_fmts = root.find(f"{_NS_S}numFmts")
    if num_fmts is not None:
        for nf in num_fmts.findall(f"{_NS_S}numFmt"):
            try:
                nf_id = int(nf.attrib.get("numFmtId", ""))
            except ValueError:
                continue
            code = nf.attrib.get("formatCode") or ""
            tipo = _classifica_format_code_xlsx(code)
            if tipo:
                custom_fmts[nf_id] = tipo

    stili: dict[int, str] = {}
    cell_xfs = root.find(f"{_NS_S}cellXfs")
    if cell_xfs is not None:
        for idx, xf in enumerate(cell_xfs.findall(f"{_NS_S}xf")):
            if xf.attrib.get("applyNumberFormat") == "0":
                continue
            try:
                nf_id = int(xf.attrib.get("numFmtId", "0"))
            except ValueError:
                continue
            if nf_id in _NUMFMT_DATA_BUILTIN:
                stili[idx] = "date"
            elif nf_id in _NUMFMT_DATAORA_BUILTIN:
                stili[idx] = "datetime"
            elif nf_id in _NUMFMT_ORA_BUILTIN:
                stili[idx] = "time"
            elif nf_id in custom_fmts:
                stili[idx] = custom_fmts[nf_id]
    return stili


def _seriale_excel_a_iso(val_str: str, tipo_data: str, *, date1904: bool = False) -> str | None:
    """Converte un seriale numerico Excel in stringa ISO (gestendo il bug 1900-02-29 e l'epoch 1904)."""
    try:
        num = float(val_str.strip())
    except ValueError:
        return None
    if not math.isfinite(num) or num < 0 or num > 2_958_465:
        return None
    giorni = math.floor(num)
    secondi = round((num - giorni) * 86400)
    if secondi >= 86400:
        giorni += 1
        secondi -= 86400

    ore = secondi // 3600
    minuti = (secondi % 3600) // 60
    sec = secondi % 60
    if tipo_data == "time":
        return f"{giorni * 24 + ore:02d}:{minuti:02d}:{sec:02d}"

    if date1904:
        data_iso = (date(1904, 1, 1) + timedelta(days=giorni)).isoformat()
    else:
        if giorni == 60:
            data_iso = "1900-02-29"
        elif giorni >= 61:
            data_iso = (date(1899, 12, 30) + timedelta(days=giorni)).isoformat()
        elif giorni >= 1:
            data_iso = (date(1899, 12, 31) + timedelta(days=giorni)).isoformat()
        else:
            data_iso = "1899-12-31"

    if tipo_data == "datetime" and secondi > 0:
        return f"{data_iso} {ore:02d}:{minuti:02d}:{sec:02d}"
    return data_iso


def _mappa_fogli_xlsx(zf: zipfile.ZipFile, budget: list[int]) -> tuple[list[tuple[str, str]], bool]:
    nomi_zip = set(zf.namelist())
    rels: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in nomi_zip:
        raw_rels = leggi_membro_zip_sicuro(zf, "xl/_rels/workbook.xml.rels", budget_rimasto=budget)
        root_rels = parse_xml_sicuro(raw_rels)
        for rel in root_rels.findall(f"{_NS_REL}Relationship"):
            rid = rel.attrib.get("Id")
            target = (rel.attrib.get("Target") or "").lstrip("/")
            if rid and target:
                if not target.startswith("xl/"):
                    target = f"xl/{target}"
                rels[rid] = target

    fogli: list[tuple[str, str]] = []
    date1904 = False
    if "xl/workbook.xml" in nomi_zip:
        raw_wb = leggi_membro_zip_sicuro(zf, "xl/workbook.xml", budget_rimasto=budget)
        root_wb = parse_xml_sicuro(raw_wb)
        wb_pr = root_wb.find(f"{_NS_S}workbookPr")
        if wb_pr is not None:
            d1904 = (wb_pr.attrib.get("date1904") or "").strip().lower()
            date1904 = d1904 in ("1", "true")
        for sh in root_wb.iter(f"{_NS_S}sheet"):
            nome = (sh.attrib.get("name") or "").strip() or f"Foglio{len(fogli) + 1}"
            rid = sh.attrib.get(f"{_NS_R}id")
            target = rels.get(rid or "")
            if target and target in nomi_zip:
                fogli.append((nome, target))
    if not fogli:
        for idx, zname in enumerate(
            sorted(n for n in nomi_zip if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
            1,
        ):
            fogli.append((f"Foglio{idx}", zname))
    return fogli, date1904


def _estrai_righe_foglio_xlsx(
    root: ET.Element,
    shared: list[str],
    stili_data: dict[int, str] | None = None,
    *,
    date1904: bool = False,
) -> tuple[list[list[str]], int, int]:
    """Restituisce ``(righe_tenute, righe_dati_totali, colonne_totali)`` convertendo le date seriali."""
    stili = stili_data or {}
    righe: list[list[str]] = []
    righe_non_vuote_totali = 0
    colonne_totali = 0
    for row_el in root.iter(f"{_NS_S}row"):
        valori: dict[int, str] = {}
        col_seq = 0
        ha_valore_riga = False
        max_idx_riga = -1
        for c_el in row_el.findall(f"{_NS_S}c"):
            idx = _indice_colonna_xlsx(c_el.attrib.get("r", ""))
            if idx is None:
                idx = col_seq
            col_seq = idx + 1
            tipo = c_el.attrib.get("t", "")
            val = ""
            if tipo == "s":
                v_el = c_el.find(f"{_NS_S}v")
                if v_el is not None and v_el.text is not None:
                    try:
                        s_idx = int(v_el.text.strip())
                        if 0 <= s_idx < len(shared):
                            val = shared[s_idx]
                    except ValueError:
                        val = v_el.text.strip()
            elif tipo == "inlineStr":
                val = "".join(t.text or "" for t in c_el.iter(f"{_NS_S}t"))
            elif tipo == "b":
                v_el = c_el.find(f"{_NS_S}v")
                val = "TRUE" if (v_el is not None and (v_el.text or "").strip() == "1") else "FALSE"
            else:
                v_el = c_el.find(f"{_NS_S}v")
                if v_el is not None and v_el.text is not None:
                    val = v_el.text
                    if tipo in ("", "n") and stili:
                        s_attr = c_el.attrib.get("s")
                        if s_attr is not None:
                            try:
                                tipo_d = stili.get(int(s_attr))
                            except ValueError:
                                tipo_d = None
                            if tipo_d:
                                conv = _seriale_excel_a_iso(val, tipo_d, date1904=date1904)
                                if conv is not None:
                                    val = conv
            if val and val.strip():
                ha_valore_riga = True
                if idx > max_idx_riga:
                    max_idx_riga = idx
                if idx < MAX_COLONNE:
                    valori[idx] = val
        if ha_valore_riga:
            righe_non_vuote_totali += 1
            colonne_totali = max(colonne_totali, max_idx_riga + 1)
            if len(righe) < MAX_RIGHE_TABELLA + 1 and valori:
                max_c = min(MAX_COLONNE - 1, max(valori))
                riga = [valori.get(i, "") for i in range(max_c + 1)]
                if any(x.strip() for x in riga):
                    righe.append(riga)
    righe_dati_totali = max(0, righe_non_vuote_totali - 1) if righe else 0
    return righe, righe_dati_totali, colonne_totali


def estrai_xlsx_strutturato(nome_file: str, dati: bytes) -> tuple[str, list[dict]]:
    """Estrae i fogli di un file ``.xlsx`` come tabelle canoniche e testo strutturato."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(dati), "r")
    except zipfile.BadZipFile as e:
        raise ErroreTabella(f"File Excel «{nome_file}» non valido o corrotto.") from e

    with zf_ctx as zf:
        valida_zip_sicuro(zf)
        budget = [MAX_BYTE_DECOMPRESSI_ZIP]
        shared = _leggi_shared_strings(zf, budget)
        stili_data = _leggi_stili_data_xlsx(zf, budget)
        fogli, date1904 = _mappa_fogli_xlsx(zf, budget)
        tabelle: list[dict] = []
        blocchi: list[str] = []
        fogli_non_vuoti_totali = 0
        for nome_foglio, percorso_xml in fogli:
            raw_sh = leggi_membro_zip_sicuro(zf, percorso_xml, budget_rimasto=budget)
            root_sh = parse_xml_sicuro(raw_sh)
            righe, righe_dati_tot, col_tot = _estrai_righe_foglio_xlsx(
                root_sh, shared, stili_data, date1904=date1904
            )
            if not righe:
                continue
            fogli_non_vuoti_totali += 1
            if len(tabelle) >= MAX_TABELLE_FILE:
                continue
            tid = f"T{len(tabelle) + 1}"
            tab = costruisci_tabella(
                tid,
                nome_file,
                righe[0],
                righe[1:],
                sezione=nome_foglio,
                sorgente="xlsx",
                righe_totali=righe_dati_tot,
                colonne_totali=col_tot,
            )
            tabelle.append(tab)
            blocchi.append(formatta_blocco_tabella(tab, prefisso_sezione="Foglio "))
        if fogli_non_vuoti_totali > len(tabelle) and tabelle:
            av_file = (
                f"{nome_file}: lette {len(tabelle)} tabelle/fogli su {fogli_non_vuoti_totali} "
                f"(troncato per limite di sicurezza)"
            )
            tabelle[-1]["avvisi_copertura"].append(av_file)
            tabelle[-1]["troncata"] = True
            blocchi.append(f"> ⚠ Copertura: {av_file}")
    if not tabelle:
        raise ErroreTabella(f"Nessun dato leggibile trovato nel foglio Excel «{nome_file}».")
    return "\n\n".join(blocchi), tabelle


# ---------- 3. DOCX (python-docx opzionale o OOXML stdlib in ordine reale) ----------

def _testo_paragrafo_xml(p_el: ET.Element) -> str:
    parti = []
    for node in p_el.iter():
        if node.tag == f"{_NS_W}t" and node.text:
            parti.append(node.text)
        elif node.tag == f"{_NS_W}tab":
            parti.append(" ")
        elif node.tag == f"{_NS_W}br":
            parti.append("\n")
    return "".join(parti).strip()


def _e_heading_xml(p_el: ET.Element) -> bool:
    ppr = p_el.find(f"{_NS_W}pPr")
    if ppr is None:
        return False
    st = ppr.find(f"{_NS_W}pStyle")
    if st is None:
        return False
    val = (st.attrib.get(f"{_NS_W}val") or "").lower()
    return val.startswith(("heading", "titolo", "title"))


def _iter_elementi_docx(contenitore: ET.Element, tag_attesi: tuple[str, ...]):
    """Itera i figli diretti con tag in ``tag_attesi``, entrando ricorsivamente in ``w:sdt/w:sdtContent``."""
    tag_sdt = f"{_NS_W}sdt"
    tag_sdt_content = f"{_NS_W}sdtContent"
    for figlio in list(contenitore):
        if figlio.tag in tag_attesi:
            yield figlio
        elif figlio.tag == tag_sdt:
            sdt_c = figlio.find(tag_sdt_content)
            if sdt_c is not None:
                yield from _iter_elementi_docx(sdt_c, tag_attesi)


def _testo_cella_xml(tc: ET.Element) -> str:
    par = [
        _testo_paragrafo_xml(p)
        for p in _iter_elementi_docx(tc, (f"{_NS_W}p",))
    ]
    return " ".join(x for x in par if x)


def _righe_tabella_xml(tbl_el: ET.Element) -> tuple[list[list[str]], int, int]:
    """Ricostruisce le righe di una tabella DOCX gestendo ``w:gridSpan``, ``w:vMerge`` e ``w:sdt``.
    Restituisce ``(righe_tenute, righe_dati_totali, colonne_totali)``."""
    righe: list[list[str]] = []
    righe_non_vuote_totali = 0
    colonne_totali = 0
    vmerge_attivi: dict[int, str] = {}

    for tr in _iter_elementi_docx(tbl_el, (f"{_NS_W}tr",)):
        celle_riga: list[str] = []
        tr_pr = tr.find(f"{_NS_W}trPr")
        if tr_pr is not None:
            gb = tr_pr.find(f"{_NS_W}gridBefore")
            if gb is not None:
                try:
                    n_before = max(0, int(gb.attrib.get(f"{_NS_W}val", "0")))
                except ValueError:
                    n_before = 0
                celle_riga.extend([""] * n_before)

        for tc in _iter_elementi_docx(tr, (f"{_NS_W}tc",)):
            col = len(celle_riga)
            tc_pr = tc.find(f"{_NS_W}tcPr")
            span = 1
            vmerge_stato: str | None = None
            if tc_pr is not None:
                gs = tc_pr.find(f"{_NS_W}gridSpan")
                if gs is not None:
                    try:
                        span = max(1, int(gs.attrib.get(f"{_NS_W}val", "1")))
                    except ValueError:
                        span = 1
                vm = tc_pr.find(f"{_NS_W}vMerge")
                if vm is not None:
                    vval = (vm.attrib.get(f"{_NS_W}val") or "").strip().lower()
                    vmerge_stato = "restart" if vval == "restart" else "continue"

            txt = _testo_cella_xml(tc)
            if vmerge_stato == "restart":
                vmerge_attivi[col] = txt
                for c_idx in range(col + 1, col + span):
                    vmerge_attivi[c_idx] = ""
                val_col = txt
            elif vmerge_stato == "continue":
                val_col = txt if txt else vmerge_attivi.get(col, "")
            else:
                for c_idx in range(col, col + span):
                    vmerge_attivi.pop(c_idx, None)
                val_col = txt

            celle_riga.append(val_col)
            if span > 1:
                celle_riga.extend([""] * (span - 1))

        if any(c.strip() for c in celle_riga):
            righe_non_vuote_totali += 1
            colonne_totali = max(colonne_totali, len(celle_riga))
            if len(righe) < MAX_RIGHE_TABELLA + 1:
                righe.append(celle_riga[:MAX_COLONNE])

    righe_dati_totali = max(0, righe_non_vuote_totali - 1) if righe else 0
    return righe, righe_dati_totali, colonne_totali


def estrai_docx_strutturato(nome_file: str, dati: bytes) -> tuple[str, list[dict]]:
    """Estrae paragrafi e tabelle da ``.docx`` preservando l'ordine reale, merge e content control."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(dati), "r")
    except zipfile.BadZipFile as e:
        raise ErroreTabella(f"File Word «{nome_file}» non valido o corrotto.") from e

    with zf_ctx as zf:
        valida_zip_sicuro(zf)
        if "word/document.xml" not in zf.namelist():
            raise ErroreTabella(f"File Word «{nome_file}» privo di documento principale.")
        budget = [MAX_BYTE_DECOMPRESSI_ZIP]
        raw_doc = leggi_membro_zip_sicuro(zf, "word/document.xml", budget_rimasto=budget)

    root = parse_xml_sicuro(raw_doc)
    body = root.find(f"{_NS_W}body")
    if body is None:
        raise ErroreTabella(f"Struttura Word non valida in «{nome_file}».")

    blocchi: list[str] = []
    tabelle: list[dict] = []
    tabelle_totali = 0
    sezione_corrente: str | None = None

    for figlio in _iter_elementi_docx(body, (f"{_NS_W}p", f"{_NS_W}tbl")):
        if figlio.tag == f"{_NS_W}p":
            txt = _testo_paragrafo_xml(figlio)
            if txt:
                if _e_heading_xml(figlio):
                    sezione_corrente = txt[:100]
                blocchi.append(txt)
        elif figlio.tag == f"{_NS_W}tbl":
            righe, righe_dati_tot, col_tot = _righe_tabella_xml(figlio)
            if not righe:
                continue
            tabelle_totali += 1
            if len(tabelle) >= MAX_TABELLE_FILE:
                continue
            tid = f"T{len(tabelle) + 1}"
            tab = costruisci_tabella(
                tid,
                nome_file,
                righe[0],
                righe[1:],
                sezione=sezione_corrente,
                sorgente="docx",
                righe_totali=righe_dati_tot,
                colonne_totali=col_tot,
            )
            tabelle.append(tab)
            blocchi.append(formatta_blocco_tabella(tab))

    if tabelle_totali > len(tabelle) and tabelle:
        av_file = (
            f"{nome_file}: lette {len(tabelle)} tabelle su {tabelle_totali} "
            f"(troncato per limite di sicurezza)"
        )
        tabelle[-1]["avvisi_copertura"].append(av_file)
        tabelle[-1]["troncata"] = True
        blocchi.append(f"> ⚠ Copertura: {av_file}")

    testo = "\n\n".join(blocchi).strip()
    if not testo:
        raise ErroreTabella(f"Nessun testo leggibile trovato in «{nome_file}».")
    return testo, tabelle


# ---------- 4. PDF (upgrade opzionale pdfplumber + fallback layout pypdf) ----------

def _importa_pdfplumber():
    try:
        return importlib.import_module("pdfplumber")
    except ImportError:
        return None


def _split_riga_layout(riga: str) -> tuple[list[str], int]:
    s = riga.strip()
    if not s:
        return [], 0
    if "|" in s and s.count("|") >= 2:
        celle = [c.strip() for c in s.strip("|").split("|")]
        if len(celle) >= 2 and any(celle):
            return celle[:MAX_COLONNE], len(celle)
    parti = [p.strip() for p in _RE_SEPARATORE_LAYOUT.split(s) if p.strip()]
    if len(parti) >= 2:
        return parti[:MAX_COLONNE], len(parti)
    return [], 0


def _estrai_tabelle_da_layout(
    testo_layout: str,
    nome_file: str,
    pagina: int,
    prossimo_idx: int,
    *,
    tabelle_omesse: list[int] | None = None,
) -> tuple[str, list[dict]]:
    """Riconosce blocchi tabellari contigui nel testo ``layout`` di una pagina PDF lasciando
    intatta la prosa fuori dalla griglia."""
    righe = (testo_layout or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out_blocchi: list[str] = []
    tabelle: list[dict] = []
    i = 0
    n = len(righe)
    prosa_buf: list[str] = []

    def _scarica_prosa():
        if prosa_buf:
            blocco = "\n".join(prosa_buf).strip()
            if blocco:
                out_blocchi.append(blocco)
            prosa_buf.clear()

    while i < n:
        celle, col_raw = _split_riga_layout(righe[i])
        if len(celle) >= 2:
            # Raccoglie righe contigue con struttura a colonne coerente (contando tutte le righe)
            gruppo = [celle]
            righe_gruppo_totali = 1
            colonne_totali = col_raw
            j = i + 1
            col_ref = len(celle)
            while j < n:
                c_next, c_raw = _split_riga_layout(righe[j])
                if len(c_next) >= 2 and abs(len(c_next) - col_ref) <= 1:
                    righe_gruppo_totali += 1
                    colonne_totali = max(colonne_totali, c_raw)
                    if len(gruppo) < MAX_RIGHE_TABELLA + 1:
                        gruppo.append(c_next)
                    j += 1
                else:
                    break
            # Serve almeno intestazione + 1 riga dati (o 2 righe coerenti) e non frasi lunghe
            if len(gruppo) >= 2 and all(len(c) <= 90 for row in gruppo for c in row):
                _scarica_prosa()
                if len(tabelle) + prossimo_idx - 1 < MAX_TABELLE_FILE:
                    tid = f"T{prossimo_idx + len(tabelle)}"
                    tab = costruisci_tabella(
                        tid,
                        nome_file,
                        gruppo[0],
                        gruppo[1:],
                        pagina=pagina,
                        sorgente="pdf_layout",
                        righe_totali=max(0, righe_gruppo_totali - 1),
                        colonne_totali=colonne_totali,
                    )
                    tabelle.append(tab)
                    out_blocchi.append(formatta_blocco_tabella(tab))
                elif tabelle_omesse is not None:
                    tabelle_omesse[0] += 1
                i = j
                continue
        prosa_buf.append(righe[i])
        i += 1
    _scarica_prosa()
    return "\n\n".join(out_blocchi).strip(), tabelle


# Leggere le tabelle di un PDF lungo costa decine di secondi, e un file caricato in un progetto le usa due volte: per il
# testo e, subito dopo, per la compilazione delle fonti. Le ultime lette restano qui finché la compilazione non le prende.
_MAX_PDF_LETTI = 4
_PDF_LETTI: OrderedDict[str, list[list]] = OrderedDict()
_LUCCHETTO_PDF_LETTI = threading.Lock()


def _ricorda_tabelle_pdf(dati: bytes, pagine: list[list]) -> None:
    with _LUCCHETTO_PDF_LETTI:
        _PDF_LETTI[hashlib.sha256(dati).hexdigest()] = pagine
        while len(_PDF_LETTI) > _MAX_PDF_LETTI:
            _PDF_LETTI.popitem(last=False)


def prendi_tabelle_pdf(dati: bytes) -> list[list] | None:
    """Le tabelle grezze di ogni pagina, se questo PDF è appena stato letto per intero; poi si dimenticano."""
    with _LUCCHETTO_PDF_LETTI:
        return _PDF_LETTI.pop(hashlib.sha256(dati).hexdigest(), None)


def estrai_pdf_strutturato(
    nome_file: str,
    dati: bytes,
    *,
    numera_pagine: bool = True,
) -> tuple[str, list[dict]]:
    """Estrae testo e tabelle strutturate da un PDF mantenendo i marcatori ``[Pagina N]``."""
    tabelle: list[dict] = []
    blocchi_pagina: list[str] = []

    plumber = _importa_pdfplumber()
    if plumber is not None:
        try:
            tabelle_totali = 0
            lette: list[list] = []
            with plumber.open(io.BytesIO(dati)) as pdf:
                for num_pag, page in enumerate(pdf.pages, 1):
                    testo_p = (page.extract_text() or "").strip()
                    tabs_p = page.extract_tables() or []
                    lette.append(tabs_p)
                    parti_p: list[str] = []
                    if numera_pagine and (testo_p or tabs_p):
                        parti_p.append(f"[Pagina {num_pag}]")
                    if testo_p:
                        parti_p.append(testo_p)
                    for raw_tab in tabs_p:
                        righe_non_vuote = [
                            list(row or [])
                            for row in (raw_tab or [])
                            if row and any((str(c or "").strip()) for c in row)
                        ]
                        if len(righe_non_vuote) < 2:
                            continue
                        tabelle_totali += 1
                        if len(tabelle) >= MAX_TABELLE_FILE:
                            continue
                        col_tot = max(len(r) for r in righe_non_vuote)
                        righe_val = [
                            [pulisci_cella(c) for c in row[:MAX_COLONNE]]
                            for row in righe_non_vuote[: MAX_RIGHE_TABELLA + 1]
                        ]
                        tid = f"T{len(tabelle) + 1}"
                        tab = costruisci_tabella(
                            tid,
                            nome_file,
                            righe_val[0],
                            righe_val[1:],
                            pagina=num_pag,
                            sorgente="pdf_pdfplumber",
                            righe_totali=len(righe_non_vuote) - 1,
                            colonne_totali=col_tot,
                        )
                        tabelle.append(tab)
                        parti_p.append(formatta_blocco_tabella(tab))
                    if parti_p:
                        blocchi_pagina.append("\n\n".join(parti_p))
            _ricorda_tabelle_pdf(dati, lette)
            if tabelle_totali > len(tabelle) and tabelle:
                av_file = (
                    f"{nome_file}: lette {len(tabelle)} tabelle su {tabelle_totali} "
                    f"(troncato per limite di sicurezza)"
                )
                tabelle[-1]["avvisi_copertura"].append(av_file)
                tabelle[-1]["troncata"] = True
                blocchi_pagina.append(f"> ⚠ Copertura: {av_file}")
            testo = "\n\n".join(blocchi_pagina).strip()
            if testo:
                return testo, tabelle
        except Exception:  # noqa: BLE001 — fallback deterministico su pypdf
            tabelle.clear()
            blocchi_pagina.clear()

    # Fallback deterministico su pypdf / PyPDF2 con extraction_mode="layout"
    mod_pdf = None
    for mod_nome in ("pypdf", "PyPDF2"):
        try:
            mod_pdf = importlib.import_module(mod_nome)
            break
        except ImportError:
            continue
    if mod_pdf is None:
        raise ErroreTabella("Per leggere file PDF installa il supporto documenti (pypdf).")

    try:
        lettore = mod_pdf.PdfReader(io.BytesIO(dati))
        if getattr(lettore, "is_encrypted", False):
            aperto = lettore.decrypt("")
            if not aperto:
                raise ErroreTabella("Questo PDF è protetto da password e non può essere letto.")
    except ErroreTabella:
        raise
    except Exception as e:  # noqa: BLE001
        raise ErroreTabella(f"Impossibile leggere il PDF «{nome_file}»: {type(e).__name__}.") from e

    tabelle_omesse = [0]
    for num_pag, page in enumerate(lettore.pages, 1):
        try:
            testo_p = page.extract_text(extraction_mode="layout") or ""
        except TypeError:
            testo_p = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            testo_p = (page.extract_text() or "") if hasattr(page, "extract_text") else ""
        testo_p = testo_p.strip()
        if not testo_p:
            continue
        corpo_p, tabs_p = _estrai_tabelle_da_layout(
            testo_p, nome_file, num_pag, len(tabelle) + 1, tabelle_omesse=tabelle_omesse
        )
        tabelle.extend(tabs_p)
        if numera_pagine:
            blocchi_pagina.append(f"[Pagina {num_pag}]\n{corpo_p}")
        else:
            blocchi_pagina.append(corpo_p)

    if tabelle_omesse[0] > 0 and tabelle:
        tot_t = len(tabelle) + tabelle_omesse[0]
        av_file = (
            f"{nome_file}: lette {len(tabelle)} tabelle su {tot_t} "
            f"(troncato per limite di sicurezza)"
        )
        tabelle[-1]["avvisi_copertura"].append(av_file)
        tabelle[-1]["troncata"] = True
        blocchi_pagina.append(f"> ⚠ Copertura: {av_file}")

    testo_finale = "\n\n".join(blocchi_pagina).strip()
    if not testo_finale:
        raise ErroreTabella(
            f"Nessun testo trovato in «{nome_file}»: il PDF sembra una scansione o contiene solo immagini."
        )
    return testo_finale, tabelle
