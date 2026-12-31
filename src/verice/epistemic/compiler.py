"""Two-Tier Progressive Epistemic Compiler for Verice v0.3.

- **Tier 0 (`compile_tier0`, 0 LLM calls):** Deterministically compiles PDFs (with PyMuPDF
  page/bbox coordinates + pdfplumber tables), Word `.docx` (`python-docx`), Excel `.xlsx`
  (`openpyxl`, up to 50,000 rows per sheet into SQLite `tbl_t#`), CSV, Markdown/text, and security
  evidence (`nmap`, `trivy`, `bandit`, `semgrep`, HTTP headers, static rules) into `epistemic.sqlite`,
  recording exact `[S#]`, `[T#:r#]`, `[F#]` spans, revision supersession, cross-reference/waiver
  edges, and explicit coverage gaps.
- **Opt-in Local OCR (`run_local_ocr`):** Resolves `scanned_page_unocred` coverage gaps via a local
  Vision model in Ollama or local `tesseract` (`shell=False`), masking secrets before commit.
- **Tier 1 (`compile_tier1_slice`):** Atomic `<500-token` SLM JSON-schema claim extraction on
  uncompiled prose spans with a deterministic verbatim/numeric commit gate, designed to run both
  on-demand and inside the preemptible idle background worker (`sottofondo.py`).

Pure Python 3.11+ + declared dependencies (`pymupdf`, `pdfplumber`, `python-docx`, `openpyxl`).
Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import subprocess
import tempfile
from typing import Any, Callable, Iterator
import zipfile

import docx
import openpyxl
import pdfplumber
import pymupdf

from .. import allegati, i18n, indice_progetto, motori
from .. import tabelle_doc as TD
from . import ingestors_security as IS
from . import schema as S
from .store import EpistemicStore

SCANNED_PAGE_MIN_CHARS = 40
MAX_PROSE_SPAN_CHARS = 1400
MIN_TIER1_SPAN_CHARS = 45
MAX_OCR_PAGES_PER_CALL = 15

_RE_HEADING_MD = re.compile(r"^(#{1,5})\s+(.+?)\s*$")
_RE_HEADING_CLAUSE = re.compile(
    r"^(?:(?:art\.?|articolo|article|section|sez\.?|sezione|chapter|cap\.?|capitolo|"
    r"annex|appendix|allegato|appendice)\s+[A-Za-z0-9_.-]+|\d+(?:\.\d+){0,3}\.?)\s+[:.\-–—]?\s*[A-ZÀ-ÖØ-Þ].{1,110}$",
    re.IGNORECASE,
)
_RE_NUMBERED_SENTENCE = re.compile(r"\d[\d.]*\s+(?:\S+\s+){5,}\S*[.;:,?!]$|\d+\.?\s.*\n", re.DOTALL)
_RE_WAIVER_EDGE = re.compile(
    r"(?i)\b(?:waiv(?:es?|ed|er)|exempt(?:s|ed|ion)?|derog(?:a|he|ato)|eccezion[ei]|esclus[oaei]|override[sn]?)"
    r"[^.\n]{0,90}?\b([A-Z]{2,8}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*|(?:art\.?|section|sez\.?|annex|allegato)\s+[A-Za-z0-9.]+)"
)
_RE_XREF_CLAUSE = re.compile(
    r"(?i)\b(?:see|refer\s+to|per|as\s+defined\s+in|under|vedi|cfr\.?|ai\s+sensi\s+di|secondo|come\s+in)\s+"
    r"(?:the\s+|l['’]|il\s+|la\s+)?((?:annex|appendix|allegato|appendice|art\.?|articolo|article|"
    r"section|sez\.?|sezione|table|tabella)\s+[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)"
)
_RE_MENTIONED_CODE = re.compile(r"\b([A-Z]{2,8}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b")
_RE_RAW_NUM = re.compile(r"(?<![A-Za-z0-9_.-])\d+(?:[.,]\d+)?(?![A-Za-z0-9_.-])")

TIER1_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "entity_key": {"type": "string"},
                    "attribute": {"type": "string"},
                    "value_raw": {"type": "string"},
                    "polarity": {
                        "type": "string",
                        "enum": ["affirmative", "negative", "conditional_exception"],
                    },
                    "scope_filter": {"type": "string"},
                    "verbatim_anchor": {"type": "string"},
                },
                "required": [
                    "entity_key",
                    "attribute",
                    "value_raw",
                    "polarity",
                    "scope_filter",
                    "verbatim_anchor",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def project_epistemic_path(cartella_dati: Path, pid: str) -> Path:
    return Path(cartella_dati) / "progetti" / pid / "epistemic.sqlite"


def project_raw_file_path(cartella_dati: Path, pid: str, fid: str, filename: str) -> Path:
    ext = os.path.splitext(filename)[1].lower()
    safe_ext = ext if re.fullmatch(r"\.[a-z0-9]{1,8}", ext) else ".bin"
    return Path(cartella_dati) / "progetti" / pid / "raw" / f"{fid}{safe_ext}"


def save_project_raw_file(cartella_dati: Path, pid: str, fid: str, filename: str, data: bytes) -> Path:
    """Persist uploaded binary file with `0o600` permissions inside `<dati>/progetti/<pid>/raw/`
    so PyMuPDF page rendering, bounding-box inspection, and opt-in Local OCR work on uploaded files."""
    dest = project_raw_file_path(cartella_dati, pid, fid, filename)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Without O_BINARY Windows rewrites every LF byte as CRLF and corrupts PDF/XLSX/DOCX files.
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return dest


# ---------- Tier-0 Deterministic Compilation ----------

# To raise whenever a change in this file makes the same document read differently: Projects already read are read again.
READER_VERSION = 1
_OLD_READING = "old-reading:"


def _forget_old_readings(store: EpistemicStore) -> None:
    """Mark what an earlier version of the reader compiled, so that unchanged files are not skipped."""
    with store._lock, store.db:
        if store.db.execute("PRAGMA application_id").fetchone()[0] == READER_VERSION:
            return
        store.db.execute(
            "UPDATE documents SET sha256 = ? || sha256, mtime = NULL WHERE sha256 != '' AND sha256 NOT LIKE ? || '%'",
            (_OLD_READING, _OLD_READING),
        )
        store.db.execute(f"PRAGMA application_id = {READER_VERSION}")


def _added_after_reading(store: EpistemicStore, doc_id: str) -> tuple[str, list]:
    """When the document was read and the pages read by OCR: the same file read again must not lose them."""
    with store._lock:
        doc = store.db.execute("SELECT read_at FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        pages = store.db.execute(
            "SELECT verbatim_masked, section_path, page_num FROM spans WHERE doc_id = ? AND span_kind = 'ocr_page' "
            "ORDER BY rowid", (doc_id,)).fetchall()
    return doc["read_at"], pages


def _put_back(store: EpistemicStore, doc_id: str, read_at: str, pages: list) -> None:
    with store._lock, store.db:
        store.db.execute("UPDATE documents SET read_at = ? WHERE doc_id = ?", (read_at, doc_id))
        missing = {r["page_num"] for r in store.db.execute(
            "SELECT page_num FROM coverage_gaps WHERE doc_id = ? AND gap_type = 'scanned_page_unocred'", (doc_id,))}
    for p in pages:
        if p["page_num"] in missing:
            sid = store.insert_span(doc_id=doc_id, verbatim=p["verbatim_masked"], span_kind="ocr_page",
                                    section_path=p["section_path"], page_num=p["page_num"])
            _extract_prose_xrefs(store, sid, p["verbatim_masked"])
            store.mark_ocr_resolved(doc_id, p["page_num"])


def compile_tier0(
    store: EpistemicStore,
    *,
    filename: str,
    data: bytes,
    doc_id: str | None = None,
    source_kind: str = "upload",
    source_path: str = "",
    mtime: float | None = None,
    finalize: bool = True,
) -> dict:
    """Deterministically compile a single file into `store` (0 LLM calls)."""
    if not data:
        raise ValueError(f"Cannot compile empty file: {filename!r}")
    digest = sha256_bytes(data)
    did = doc_id or hashlib.sha256(f"{source_kind}:{source_path or filename}".encode("utf-8")).hexdigest()[:16]

    # Skip re-compilation if identical sha256 is already loaded
    with store._lock:
        prev = store.db.execute("SELECT sha256 FROM documents WHERE doc_id = ?", (did,)).fetchone()
    if prev is not None and prev["sha256"] == digest:
        return {"doc_id": did, "filename": filename, "skipped_unchanged": True}
    kept = _added_after_reading(store, did) if prev is not None and prev["sha256"] == _OLD_READING + digest else None

    ext = os.path.splitext(filename)[1].lower()
    # The hash is saved only at the end: a compilation interrupted halfway is done again, not taken as complete.
    compile_as = {".pdf": _compile_pdf, ".xlsx": _compile_xlsx, ".docx": _compile_docx, ".csv": _compile_csv}.get(
        ext, _compile_text_or_security)
    with store.many_writes():
        info = compile_as(store, did, filename, data, "", source_kind, source_path, mtime)
        if kept is not None:
            _put_back(store, did, *kept)
    with store._lock, store.db:
        store.db.execute("UPDATE documents SET sha256 = ? WHERE doc_id = ?", (digest, did))

    if finalize:
        finalize_compilation(store)
    return info


def record_unreadable_file(
    store: EpistemicStore,
    *,
    filename: str,
    reason: str,
    doc_id: str,
    sha256: str = "",
    source_kind: str = "upload",
    source_path: str = "",
    mtime: float | None = None,
) -> None:
    """Keep a file that could not be read in the store as an open coverage gap, so its absence is never silent.

    Replaces any earlier content of the document: what was compiled before may no longer be true. An empty `sha256`
    and a missing `mtime` make the next compilation try again."""
    store.upsert_document(
        doc_id=doc_id, filename=filename, sha256=sha256,
        doc_type=os.path.splitext(filename)[1].lower().lstrip(".") or "unknown",
        source_kind=source_kind, source_path=source_path, mtime=mtime, tier1_status="complete",
    )
    store.insert_coverage_gap(
        doc_id=doc_id, gap_type="unreadable_file", detail=f"{filename}: file could not be read ({reason}).",
    )


_FOLDER_NOTICE_ID = "dir_folder_notice"


def _record_folder_notice(store: EpistemicStore, detail: str) -> None:
    """Coverage gap about the linked folder as a whole; the next complete scan removes it."""
    store.upsert_document(
        doc_id=_FOLDER_NOTICE_ID, filename="(linked folder)", sha256="", doc_type="folder",
        source_kind="folder", tier1_status="complete",
    )
    store.insert_coverage_gap(doc_id=_FOLDER_NOTICE_ID, gap_type="unreadable_file", detail=detail)


def finalize_compilation(store: EpistemicStore) -> dict:
    """Run deterministic post-ingest graph passes: revision supersession, xref resolution, security joins."""
    superseded = store.recompute_supersession()
    resolved = store.resolve_xrefs()
    sec_joins = IS.correlate_security_xrefs(store)
    return {"superseded_documents": superseded, "resolved_xrefs": resolved, "security_xrefs": sec_joins}


def _extract_prose_xrefs(store: EpistemicStore, span_id: str, text: str) -> None:
    """Extract deterministic cross-references and waiver edges from a prose/table span."""
    seen: set[tuple[str, str]] = set()
    for wm in _RE_WAIVER_EDGE.finditer(text):
        target = wm.group(1).strip()
        key = ("waives", target.upper())
        if key not in seen:
            seen.add(key)
            store.insert_xref(src_span_id=span_id, dst_target=target, edge_type="waives", detail=wm.group(0)[:180])

    for xm in _RE_XREF_CLAUSE.finditer(text):
        target = xm.group(1).strip()
        key = ("refers_to", target.upper())
        if key not in seen:
            seen.add(key)
            store.insert_xref(src_span_id=span_id, dst_target=target, edge_type="refers_to", detail=xm.group(0)[:180])

    codes = [m.group(1) for m in _RE_MENTIONED_CODE.finditer(text)]
    if len(codes) >= 2 and re.search(r"(?i)\b(?:waiv|exempt|derog|eccezion|see|vedi|cfr|applies\s+to)\b", text):
        primary = codes[0]
        for other in codes[1:5]:
            if other != primary:
                edge = "waives" if re.search(r"(?i)\b(?:waiv|exempt|derog|eccezion)\b", text) else "refers_to"
                key = (edge, other.upper())
                if key not in seen:
                    seen.add(key)
                    store.insert_xref(src_span_id=span_id, dst_target=other, edge_type=edge)


def _is_heading(text: str) -> bool:
    """A clause title. A numbered paragraph («2. The clerk shall keep the log for 30 days.») is not one: taken for a
    title, it would hide the article it belongs to."""
    return bool(_RE_HEADING_CLAUSE.match(text.split("\n", 1)[0].strip())) and not _RE_NUMBERED_SENTENCE.match(text)


def _chunk_paragraph(text: str, max_chars: int = MAX_PROSE_SPAN_CHARS) -> list[str]:
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    parts: list[str] = []
    sentences = re.split(r"(?<=[.!?;])\s+", clean)
    buf: list[str] = []
    buf_len = 0
    for sent in sentences:
        if not sent:
            continue
        if len(sent) > max_chars:
            if buf:
                parts.append(" ".join(buf))
                buf, buf_len = [], 0
            for i in range(0, len(sent), max_chars):
                parts.append(sent[i : i + max_chars])
            continue
        if buf and buf_len + 1 + len(sent) > max_chars:
            parts.append(" ".join(buf))
            buf, buf_len = [sent], len(sent)
        else:
            buf.append(sent)
            buf_len += len(sent) + (1 if buf_len else 0)
    if buf:
        parts.append(" ".join(buf))
    return parts


# ---------- Format Compilers ----------

def _pdf_tables(data: bytes) -> Iterator[list]:
    """The raw tables of each page: the ones just read while the file was uploaded, or read now."""
    read = TD.prendi_tabelle_pdf(data)
    if read is not None:
        yield from read
        return
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            yield page.extract_tables() or []


_RE_NUMBER_CELL = re.compile(r"[(\-–−+]?[$€£]?\s?\d[\d.,]*\s?%?\)?")
_MAX_HEAD_ROWS = 6
_MAX_NAME_CHARS = 100       # longer than this, a cell under the first row is a sentence, often one begun on the page before


def _is_numbers(cell: str) -> bool:
    return bool(cell) and all(_RE_NUMBER_CELL.fullmatch(x) for x in cell.split())


def _split_table(raw: list[list[str | None]]) -> tuple[str, list[str], list[list[str]]]:
    """Caption, column names and data rows of a table read from a page.

    The names of the columns often take several rows ("GDP" above "2021 | 2022 | 2023") and merged cells: a cell covered by
    another arrives as None, an empty one as "". Only the shape is looked at: where text gives way to values.
    """
    width = max((len(r) for r in raw), default=0)
    grid = []
    for row in raw:
        cells = [None if c is None else str(c).strip() for c in row or []]
        if any(cells):
            grid.append(cells + [""] * (width - len(cells)))
    caption: list[str] = []
    while len(grid) > 2 and grid[0][0] and not any(grid[0][1:]) and not _is_numbers(grid[0][0]) and any(grid[1][1:]):
        caption.append(" ".join(grid.pop(0)[0].split()))
    if not grid:
        return " ".join(caption), [], []

    numeric = [
        sum(_is_numbers(r[i] or "") for r in grid) * 2 > sum(bool(r[i]) for r in grid) for i in range(width)
    ]

    used = sum(any(r[i] for r in grid) for i in range(width))

    def in_head(row: list[str | None]) -> bool:
        filled = [i for i in range(width) if row[i]]
        if any(len(row[i] or "") > _MAX_NAME_CHARS for i in filled):
            return False
        values = [i for i in filled if _is_numbers(row[i] or "")]
        if not row[0]:      # under the first name there is nothing: years or counts, not amounts, or more words
            return all(re.fullmatch(r"\d{1,4}", x) for i in values for x in (row[i] or "").split())
        late = not any(r[0] for r in grid[:size]) and len(filled) * 2 >= max(used, 5)       # the first name comes lower down
        return not values and len(filled) > 1 and (late or any(numeric[i] for i in filled))

    size = 1
    while size < min(len(grid) - 1, _MAX_HEAD_ROWS) and in_head(grid[size]):
        size += 1

    names: list[list[str]] = [[] for _ in range(width)]
    group = [0] * width                             # columns under the same merged cell of the row above
    for row in grid[:size]:
        now = list(range(1, width + 1))
        for i in range(width):
            text = row[i]
            if text is None and i and group[i] == group[i - 1]:
                text, now[i] = row[i - 1], now[i - 1]
                row[i] = text                       # merged with the cell on its left
            text = " ".join((text or "").split())
            if text and text not in names[i]:
                names[i].append(text)
        group = now

    rows: list[list[str]] = []
    for row in grid[size:]:
        cells = [c or "" for c in row]
        lines = [c.split("\n") for c in cells if c]
        if len(lines[0]) > 1 and all(len(x) == len(lines[0]) and all(map(_is_numbers, x)) for x in lines):
            rows += [[c.split("\n")[k] if c else "" for c in cells] for k in range(len(lines[0]))]  # rows with no line between
        else:
            rows.append([" ".join(c.split()) for c in cells])
    keep: list[list[int]] = []                      # one value laid out over thin columns ("$" | "5,093") is one column
    for i in range(width):
        if not names[i] and not any(r[i] for r in rows):
            continue
        same = keep and names[i] and names[keep[-1][0]] == names[i]
        if same and all(sum(any(map(str.isalnum, r[k])) for k in (*keep[-1], i)) <= 1 for r in rows):
            keep[-1].append(i)
        else:
            keep.append([i])
    if len(keep) == 1:
        keep = [[i] for i in keep[0]]
    return (
        " ".join(caption),
        [" · ".join(names[k[0]]) for k in keep],
        [[" ".join(r[i] for i in k if r[i]) for k in keep] for r in rows],
    )


def _compile_pdf(
    store: EpistemicStore,
    doc_id: str,
    filename: str,
    data: bytes,
    digest: str,
    source_kind: str,
    source_path: str,
    mtime: float | None,
) -> dict:
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Unable to open PDF {filename!r}: {type(e).__name__}") from e

    with pdf:
        if pdf.needs_pass and not pdf.authenticate(""):
            store.upsert_document(
                doc_id=doc_id, filename=filename, sha256=digest, doc_type="pdf",
                source_kind=source_kind, source_path=source_path, mtime=mtime,
                page_count=0, tier1_status="complete",
            )
            store.insert_coverage_gap(
                doc_id=doc_id, gap_type="encrypted_locked",
                detail=f"{filename}: password-protected PDF could not be decrypted.",
            )
            return {"doc_id": doc_id, "filename": filename, "doc_type": "pdf", "spans": 0, "tables": 0}

        page_count = len(pdf)
        first_page_text = (pdf[0].get_text("text") or "").strip() if page_count > 0 else ""
        store.upsert_document(
            doc_id=doc_id, filename=filename, sha256=digest, doc_type="pdf",
            source_kind=source_kind, source_path=source_path, mtime=mtime,
            page_count=page_count, head_text=first_page_text, tier1_status="pending",
        )

        section_path = filename
        prose_spans = 0
        unreadable_pages: set[int] = set()
        for p_idx in range(page_count):
            page = pdf[p_idx]
            page_num = p_idx + 1
            raw_page_text = (page.get_text("text") or "").strip()
            images_on_page = page.get_images(full=False)

            if len(raw_page_text) < SCANNED_PAGE_MIN_CHARS:
                store.insert_coverage_gap(
                    doc_id=doc_id,
                    page_num=page_num,
                    gap_type="scanned_page_unocred",
                    detail=f"{filename} p.{page_num}: scanned or image-only page ({len(raw_page_text)} chars).",
                )
                continue

            unreadable = allegati.quota_illeggibile(raw_page_text) > allegati.SOGLIA_ILLEGGIBILE
            if unreadable:              # the letters are drawn, not written: only OCR can read them
                unreadable_pages.add(page_num)
                store.insert_coverage_gap(
                    doc_id=doc_id, page_num=page_num, gap_type="scanned_page_unocred",
                    detail=f"{filename} p.{page_num}: the text of this page cannot be decoded (font without letters).",
                )
            if images_on_page:
                store.insert_coverage_gap(
                    doc_id=doc_id,
                    page_num=page_num,
                    gap_type="image_diagram",
                    detail=f"{filename} p.{page_num}: {len(images_on_page)} embedded figure(s)/diagram(s).",
                )

            blocks = page.get_text("blocks") or []
            for blk in blocks:
                if len(blk) < 5:
                    continue
                x0, y0, x1, y1, btext = blk[0], blk[1], blk[2], blk[3], str(blk[4] or "").strip()
                btype = blk[6] if len(blk) > 6 else 0
                if btype != 0 or not btext or (unreadable and allegati.quota_illeggibile(btext) > 0.5):
                    continue
                normalized = re.sub(r"[ \t]+", " ", btext.replace("\r\n", "\n")).strip()
                first_line = normalized.split("\n", 1)[0].strip()
                if len(normalized) <= 130 and _is_heading(normalized):
                    section_path = first_line
                for chunk in _chunk_paragraph(normalized):
                    sid = store.insert_span(
                        doc_id=doc_id,
                        verbatim=chunk,
                        span_kind="prose",
                        section_path=section_path,
                        page_num=page_num,
                        bbox=(x0, y0, x1, y1),
                    )
                    _extract_prose_xrefs(store, sid, chunk)
                    prose_spans += 1

    # Extract structured tables with pdfplumber when present
    tables_loaded = 0
    try:
        for p_idx, extracted in enumerate(_pdf_tables(data), 1):
            if p_idx in unreadable_pages:
                continue
            for t_idx, raw_tbl in enumerate(extracted, 1):
                caption, names, rows = _split_table(raw_tbl)
                if rows and len(names) >= 2:
                    store.materialize_table(
                        doc_id=doc_id,
                        headers=names,
                        rows=rows,
                        title=f"{filename} p.{p_idx} Table {t_idx}",
                        sheet_or_section=f"Page {p_idx} · Table {t_idx}" + (f" · {caption[:160]}" if caption else ""),
                        page_num=p_idx,
                    )
                    tables_loaded += 1
    except Exception as e:  # noqa: BLE001 — malformed PDF vector lines must never abort compilation
        store.insert_coverage_gap(
            doc_id=doc_id, gap_type="unreadable_file",
            detail=f"{filename}: tables could not be extracted ({type(e).__name__}); only running text was read.",
        )

    if prose_spans == 0:
        with store._lock, store.db:
            store.db.execute("UPDATE documents SET tier1_status = 'complete' WHERE doc_id = ?", (doc_id,))

    return {"doc_id": doc_id, "filename": filename, "doc_type": "pdf", "spans": prose_spans, "tables": tables_loaded}


def _compile_xlsx(
    store: EpistemicStore,
    doc_id: str,
    filename: str,
    data: bytes,
    digest: str,
    source_kind: str,
    source_path: str,
    mtime: float | None,
) -> dict:
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        TD.valida_zip_sicuro(zf, max_byte=128 * 1024 * 1024)

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        store.upsert_document(
            doc_id=doc_id, filename=filename, sha256=digest, doc_type="xlsx",
            source_kind=source_kind, source_path=source_path, mtime=mtime,
            page_count=len(sheet_names), head_text=" ".join(sheet_names),
            tier1_status="complete",  # Structured spreadsheets need 0 Tier-1 LLM calls!
        )
        tables_loaded = 0
        total_rows = 0
        for sheet_name in sheet_names:
            ws = wb[sheet_name]
            headers: list[str] | None = None
            rows: list[list[str]] = []
            for raw_row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v).strip() for v in raw_row]
                if not any(vals):
                    continue
                if headers is None:
                    headers = vals
                else:
                    rows.append(vals)
            if headers and rows:
                res = store.materialize_table(
                    doc_id=doc_id,
                    headers=headers,
                    rows=rows,
                    title=f"{filename} · {sheet_name}",
                    sheet_or_section=sheet_name,
                )
                if res:
                    tables_loaded += 1
                    total_rows += res["loaded_rows"]
                    # Extract any waiver/xref mentions in table cells (first 1,000 rows)
                    tid = res["table_id"]
                    for r_idx, r_vals in enumerate(rows[:1000], 1):
                        joined = " | ".join(v for v in r_vals if v)
                        if joined:
                            _extract_prose_xrefs(store, f"{tid}:r{r_idx}", joined)
    finally:
        wb.close()

    return {
        "doc_id": doc_id,
        "filename": filename,
        "doc_type": "xlsx",
        "spans": total_rows,
        "tables": tables_loaded,
    }


def _compile_docx(
    store: EpistemicStore,
    doc_id: str,
    filename: str,
    data: bytes,
    digest: str,
    source_kind: str,
    source_path: str,
    mtime: float | None,
) -> dict:
    media_count = 0
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        TD.valida_zip_sicuro(zf, max_byte=64 * 1024 * 1024)
        media_count = sum(1 for n in zf.namelist() if n.startswith("word/media/"))

    document = docx.Document(io.BytesIO(data))
    head_preview = "\n".join(p.text.strip() for p in document.paragraphs[:8] if p.text and p.text.strip())
    store.upsert_document(
        doc_id=doc_id, filename=filename, sha256=digest, doc_type="docx",
        source_kind=source_kind, source_path=source_path, mtime=mtime,
        page_count=1, head_text=head_preview, tier1_status="pending",
    )
    if media_count > 0:
        store.insert_coverage_gap(
            doc_id=doc_id,
            gap_type="image_diagram",
            detail=f"{filename}: {media_count} embedded image(s)/diagram(s) in Word document.",
        )

    headings: list[str] = []
    prose_spans = 0
    for para in document.paragraphs:
        txt = (para.text or "").strip()
        if not txt:
            continue
        style_name = (getattr(para.style, "name", "") or "").lower()
        if style_name.startswith("heading") or style_name.startswith("titolo"):
            m_lvl = re.search(r"(\d+)", style_name)
            lvl = int(m_lvl.group(1)) if m_lvl else 1
            headings = headings[: max(0, lvl - 1)] + [txt[:120]]
            continue
        if len(txt) <= 120 and _is_heading(txt):
            headings = [txt]
        sec = " > ".join(headings) if headings else filename
        for chunk in _chunk_paragraph(txt):
            sid = store.insert_span(doc_id=doc_id, verbatim=chunk, span_kind="prose", section_path=sec)
            _extract_prose_xrefs(store, sid, chunk)
            prose_spans += 1

    tables_loaded = 0
    for t_idx, tbl in enumerate(document.tables, 1):
        grid: list[list[str]] = []
        for row in tbl.rows:
            cells = [re.sub(r"\s+", " ", (c.text or "")).strip() for c in row.cells]
            if any(cells):
                grid.append(cells)
        if len(grid) >= 2:
            sec_label = (" > ".join(headings) + f" · Table {t_idx}") if headings else f"Table {t_idx}"
            res = store.materialize_table(
                doc_id=doc_id,
                headers=grid[0],
                rows=grid[1:],
                title=f"{filename} · Table {t_idx}",
                sheet_or_section=sec_label,
            )
            if res:
                tables_loaded += 1
                tid = res["table_id"]
                for r_idx, r_vals in enumerate(grid[1:1001], 1):
                    _extract_prose_xrefs(store, f"{tid}:r{r_idx}", " | ".join(r_vals))

    if prose_spans == 0:
        with store._lock, store.db:
            store.db.execute("UPDATE documents SET tier1_status = 'complete' WHERE doc_id = ?", (doc_id,))

    return {"doc_id": doc_id, "filename": filename, "doc_type": "docx", "spans": prose_spans, "tables": tables_loaded}


def _compile_csv(
    store: EpistemicStore,
    doc_id: str,
    filename: str,
    data: bytes,
    digest: str,
    source_kind: str,
    source_path: str,
    mtime: float | None,
) -> dict:
    text = allegati._decodifica_testo(filename, data)
    delim = TD._rileva_delimitatore_csv(text)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    headers: list[str] | None = None
    rows: list[list[str]] = []
    for raw_row in reader:
        vals = [c.strip() for c in raw_row]
        if not any(vals):
            continue
        if headers is None:
            headers = vals
        else:
            rows.append(vals)

    store.upsert_document(
        doc_id=doc_id, filename=filename, sha256=digest, doc_type="csv",
        source_kind=source_kind, source_path=source_path, mtime=mtime,
        page_count=1, head_text=",".join(headers or []), tier1_status="complete",
    )
    loaded = 0
    if headers and rows:
        res = store.materialize_table(
            doc_id=doc_id,
            headers=headers,
            rows=rows,
            title=filename,
            sheet_or_section=filename,
        )
        loaded = res.get("loaded_rows", 0)
        tid = res.get("table_id")
        if tid:
            for r_idx, r_vals in enumerate(rows[:1000], 1):
                _extract_prose_xrefs(store, f"{tid}:r{r_idx}", " | ".join(r_vals))
    return {"doc_id": doc_id, "filename": filename, "doc_type": "csv", "spans": loaded, "tables": 1 if loaded else 0}


def _compile_text_or_security(
    store: EpistemicStore,
    doc_id: str,
    filename: str,
    data: bytes,
    digest: str,
    source_kind: str,
    source_path: str,
    mtime: float | None,
) -> dict:
    text = allegati._decodifica_testo(filename, data)
    sec_fmt = IS.detect_security_format(filename, text)
    ext = os.path.splitext(filename)[1].lower().lstrip(".") or "txt"
    # The output of a tool can be quoted inside a document: its findings are read, and the text around them stays.
    quoted = sec_fmt in ("nmap_text", "http_headers") and ext in ("md", "markdown", "rst", "txt")
    if sec_fmt and not quoted:
        store.upsert_document(
            doc_id=doc_id, filename=filename, sha256=digest, doc_type=sec_fmt,
            source_kind=source_kind, source_path=source_path, mtime=mtime,
            page_count=1, head_text=text[:400], tier1_status="complete",
        )
        res = IS.ingest_security_artifact(store, doc_id=doc_id, filename=filename, text=text, fmt=sec_fmt)
        return {"doc_id": doc_id, "filename": filename, "doc_type": sec_fmt, "spans": res["findings"], "tables": 1 if res["findings"] else 0}

    store.upsert_document(
        doc_id=doc_id, filename=filename, sha256=digest, doc_type=ext,
        source_kind=source_kind, source_path=source_path, mtime=mtime,
        page_count=1, head_text=text[:600], tier1_status="pending",
    )

    # Also check static security rules if code/config
    sec_hits = IS.scan_code_or_config_rules(store, doc_id=doc_id, filename=filename, text=text)
    if quoted:
        sec_hits += IS.ingest_security_artifact(store, doc_id=doc_id, filename=filename, text=text, fmt=sec_fmt)["findings"]

    # Parse Markdown headings, Markdown pipe tables, and prose paragraphs
    lines = text.splitlines()
    headings: list[str] = []
    para_buf: list[str] = []
    md_table_buf: list[str] = []
    prose_spans = 0
    tables_loaded = 0

    def flush_para() -> None:
        nonlocal prose_spans
        if not para_buf:
            return
        joined = "\n".join(para_buf).strip()
        para_buf.clear()
        if not joined:
            return
        sec = " > ".join(headings) if headings else filename
        for chunk in _chunk_paragraph(joined):
            sid = store.insert_span(doc_id=doc_id, verbatim=chunk, span_kind="prose", section_path=sec)
            _extract_prose_xrefs(store, sid, chunk)
            prose_spans += 1

    def flush_md_table() -> None:
        nonlocal tables_loaded
        if len(md_table_buf) < 2:
            para_buf.extend(md_table_buf)
            md_table_buf.clear()
            return
        parsed_rows: list[list[str]] = []
        for idx, raw_line in enumerate(md_table_buf):
            stripped = raw_line.strip().strip("|")
            cells = [c.strip() for c in stripped.split("|")]
            if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
                continue
            parsed_rows.append(cells)
        md_table_buf.clear()
        if len(parsed_rows) >= 2 and max(len(r) for r in parsed_rows) >= 2:
            tables_loaded += 1
            sec = (" > ".join(headings) + f" · Table {tables_loaded}") if headings else f"Table {tables_loaded}"
            res = store.materialize_table(
                doc_id=doc_id,
                headers=parsed_rows[0],
                rows=parsed_rows[1:],
                title=f"{filename} · Table {tables_loaded}",
                sheet_or_section=sec,
            )
            tid = res.get("table_id")
            if tid:
                for r_idx, r_vals in enumerate(parsed_rows[1:1001], 1):
                    _extract_prose_xrefs(store, f"{tid}:r{r_idx}", " | ".join(r_vals))

    for line in lines:
        sline = line.strip()
        if sline.startswith("|") and sline.endswith("|") and sline.count("|") >= 2:
            flush_para()
            md_table_buf.append(sline)
            continue
        if md_table_buf:
            flush_md_table()
        hm = _RE_HEADING_MD.match(sline)
        if hm:
            flush_para()
            lvl = len(hm.group(1))
            headings = headings[: max(0, lvl - 1)] + [hm.group(2).strip()[:120]]
            continue
        if not sline:
            flush_para()
            continue
        if not para_buf and len(sline) <= 120 and _is_heading(sline):
            headings = [sline]
        para_buf.append(line)

    if md_table_buf:
        flush_md_table()
    flush_para()

    if prose_spans == 0 or ext in {"py", "js", "ts", "sh", "sql", "json", "xml"}:
        with store._lock, store.db:
            store.db.execute("UPDATE documents SET tier1_status = 'complete' WHERE doc_id = ?", (doc_id,))

    return {
        "doc_id": doc_id,
        "filename": filename,
        "doc_type": ext,
        "spans": prose_spans + sec_hits,
        "tables": tables_loaded,
    }


# ---------- Project & Folder Synchronization ----------

def compile_folder_tier0(store: EpistemicStore, folder_path: str | Path) -> dict:
    """Compile a read-only local folder into `store` with incremental `(sha256, mtime)` skipping."""
    root = indice_progetto.valida_cartella_locale(str(folder_path))
    scan = indice_progetto.scansiona_cartella_locale(root)
    active_doc_ids: set[str] = set()
    compiled = 0
    skipped = 0
    unreadable = 0

    for item in scan["file"]:
        rel = str(item.get("rel") or item.get("nome_relativo") or "")
        abs_path = Path(item["percorso"])
        mtime = float(item["mtime_ns"]) / 1e9 if "mtime_ns" in item else float(item["mtime"])
        did = "dir_" + hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]
        active_doc_ids.add(did)

        with store._lock:
            existing = store.db.execute(
                "SELECT mtime FROM documents WHERE doc_id = ? AND source_kind = 'folder' AND sha256 != ''", (did,)
            ).fetchone()
        if existing is not None and existing["mtime"] is not None and abs(float(existing["mtime"]) - mtime) < 1e-6:
            skipped += 1
            continue
        raw = b""
        try:
            raw = abs_path.read_bytes()
            if not raw:
                store.remove_document(did)
                continue
            compile_tier0(
                store,
                filename=rel,
                data=raw,
                doc_id=did,
                source_kind="folder",
                source_path=str(abs_path),
                mtime=mtime,
                finalize=False,
            )
            compiled += 1
        except Exception as e:  # noqa: BLE001 — unreadable individual file must not halt folder compile
            unreadable += 1
            settled = raw and not isinstance(e, sqlite3.Error)  # locked file or busy store: try again next time
            record_unreadable_file(
                store, filename=rel, reason=type(e).__name__, doc_id=did,
                sha256=sha256_bytes(raw) if settled else "", source_kind="folder", source_path=str(abs_path),
                mtime=mtime if settled else None,
            )

    if scan["troncata"]:
        active_doc_ids.add(_FOLDER_NOTICE_ID)
        _record_folder_notice(
            store, f"The linked folder has too many files: only the first {len(scan['file'])} were read.")

    # Prune deleted folder files
    with store._lock:
        old_folder_docs = [
            r["doc_id"]
            for r in store.db.execute("SELECT doc_id FROM documents WHERE source_kind = 'folder'")
        ]
    for old_id in old_folder_docs:
        if old_id not in active_doc_ids:
            store.remove_document(old_id)

    post = finalize_compilation(store)
    return {
        "compiled": compiled, "skipped": skipped, "unreadable": unreadable, **post, "summary": store.summary(),
    }


_COMPILE_LOCKS: dict[str, threading.Lock] = {}


def compile_project_tier0(cartella_dati: Path, progetti, pid: str) -> EpistemicStore:
    """Open (and incrementally Tier-0 compile) `<dati>/progetti/<pid>/epistemic.sqlite`.

    One compilation at a time per project: the page sends several requests together, and two compilations of the
    same files would assign the same span ids and fail."""
    with _COMPILE_LOCKS.setdefault(str(project_epistemic_path(cartella_dati, pid)), threading.Lock()):
        return _compile_project_tier0(cartella_dati, progetti, pid)


def _compile_project_tier0(cartella_dati: Path, progetti, pid: str) -> EpistemicStore:
    proj = progetti.leggi(pid)
    db_path = project_epistemic_path(cartella_dati, pid)
    store = EpistemicStore(db_path)
    _forget_old_readings(store)

    active_upload_ids: set[str] = set()
    for fmeta in proj.get("file") or ():
        fid = fmeta["id"]
        fname = fmeta["nome"]
        did = f"up_{fid[:16]}"
        active_upload_ids.add(did)
        raw_path = project_raw_file_path(cartella_dati, pid, fid, fname)
        if raw_path.is_file():
            raw_bytes = b""
            try:
                raw_bytes = raw_path.read_bytes()
                compile_tier0(
                    store,
                    filename=fname,
                    data=raw_bytes,
                    doc_id=did,
                    source_kind="upload",
                    source_path=str(raw_path),
                    finalize=False,
                )
            except Exception as e:  # noqa: BLE001 — one unreadable upload must not block the whole project
                settled = raw_bytes and not isinstance(e, sqlite3.Error)
                record_unreadable_file(
                    store, filename=fname, reason=type(e).__name__, doc_id=did,
                    sha256=sha256_bytes(raw_bytes) if settled else "", source_path=str(raw_path),
                )
        else:
            # Legacy project file where only extracted `.txt` exists
            try:
                txt = progetti.testo_file(pid, fid)
            except KeyError:
                continue
            if txt.strip():
                ext_low = os.path.splitext(fname)[1].lower()
                eff_name = f"{fname}.md" if ext_low in (".pdf", ".docx", ".xlsx", ".csv") else fname
                compile_tier0(
                    store,
                    filename=eff_name,
                    data=txt.encode("utf-8"),
                    doc_id=did,
                    source_kind="upload_text",
                    finalize=False,
                )

    with store._lock:
        old_uploads = [
            r["doc_id"]
            for r in store.db.execute("SELECT doc_id FROM documents WHERE source_kind IN ('upload', 'upload_text')")
        ]
    for old_id in old_uploads:
        if old_id not in active_upload_ids:
            store.remove_document(old_id)

    if proj.get("cartella_locale"):
        try:
            compile_folder_tier0(store, proj["cartella_locale"])
        except indice_progetto.ErroreCartella:
            _record_folder_notice(
                store, "The linked folder is not available: its current content was not read.")
            finalize_compilation(store)
    else:
        finalize_compilation(store)
    return store


# ---------- PDF Page Rendering & Opt-in Local OCR ----------

def render_pdf_page_png(pdf_bytes: bytes, page_num: int, *, dpi: int = 140) -> dict:
    """Render a 1-indexed PDF page to PNG bytes via PyMuPDF along with page point dimensions
    so the UI Source Inspector can overlay exact SVG `[x0, y0, x1, y1]` highlight rectangles."""
    dpi_clamped = max(72, min(220, int(dpi)))
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
        if pdf.needs_pass and not pdf.authenticate(""):
            raise ValueError("Encrypted PDF requires a user password.")
        if page_num < 1 or page_num > len(pdf):
            raise IndexError(f"Page {page_num} out of range (1..{len(pdf)}).")
        page = pdf[page_num - 1]
        rect = page.rect
        pix = page.get_pixmap(dpi=dpi_clamped, alpha=False)
        return {
            "png_bytes": pix.tobytes("png"),
            "page_num": page_num,
            "page_count": len(pdf),
            "width_pt": round(float(rect.width), 2),
            "height_pt": round(float(rect.height), 2),
            "width_px": pix.width,
            "height_px": pix.height,
        }


def run_local_ocr(
    store: EpistemicStore,
    *,
    doc_id: str,
    pdf_bytes: bytes | None = None,
    vision_fn: Callable[[bytes, int], str] | None = None,
    max_pages: int = MAX_OCR_PAGES_PER_CALL,
) -> dict:
    """Resolve `scanned_page_unocred` gaps on `doc_id` using an opt-in local Vision model or `tesseract`."""
    with store._lock:
        doc = store.db.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        if not doc:
            raise KeyError(doc_id)
        gaps = store.db.execute(
            """
            SELECT DISTINCT page_num FROM coverage_gaps
            WHERE doc_id = ? AND gap_type = 'scanned_page_unocred' AND resolved_by_ocr = 0 AND page_num IS NOT NULL
            ORDER BY page_num LIMIT ?
            """,
            (doc_id, max_pages),
        ).fetchall()

    pages = [int(g["page_num"]) for g in gaps]
    if not pages:
        return {"doc_id": doc_id, "pages_ocred": 0, "engine": None}

    if pdf_bytes is None:
        src_path = doc["source_path"]
        if not src_path or not Path(src_path).is_file():
            raise FileNotFoundError(f"Original PDF binary not available for OCR on {doc['filename']!r}.")
        pdf_bytes = Path(src_path).read_bytes()

    tesseract_bin = shutil.which("tesseract")
    engine_used = "vision_llm" if vision_fn is not None else ("tesseract" if tesseract_bin else None)
    if engine_used is None:
        return {
            "doc_id": doc_id,
            "pages_ocred": 0,
            "engine": None,
            "error": "No local Vision model or local tesseract binary available.",
        }

    ocred = 0
    for pnum in pages:
        rendered = render_pdf_page_png(pdf_bytes, pnum, dpi=180)
        png = rendered["png_bytes"]
        extracted = ""
        if vision_fn is not None:
            extracted = (vision_fn(png, pnum) or "").strip()
        elif tesseract_bin:
            extracted = _run_tesseract_safe(tesseract_bin, png)
        if extracted:
            for chunk in _chunk_paragraph(extracted):
                sid = store.insert_span(
                    doc_id=doc_id,
                    verbatim=chunk,
                    span_kind="ocr_page",
                    section_path=f"{doc['filename']} · OCR Page {pnum}",
                    page_num=pnum,
                )
                _extract_prose_xrefs(store, sid, chunk)
            store.mark_ocr_resolved(doc_id, pnum)
            ocred += 1

    if ocred:
        finalize_compilation(store)
    return {"doc_id": doc_id, "pages_ocred": ocred, "engine": engine_used}


def _run_tesseract_safe(tesseract_bin: str, png_bytes: bytes) -> str:
    """Invoke local `tesseract` with `shell=False` in an isolated temporary directory."""
    with tempfile.TemporaryDirectory(prefix="verice_ocr_") as tmp:
        img_path = Path(tmp) / "page.png"
        img_path.write_bytes(png_bytes)
        proc = subprocess.run(
            [tesseract_bin, str(img_path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def make_ollama_vision_ocr_fn(motore: motori.Motore, modello: str) -> Callable[[bytes, int], str]:
    """Create a local Vision OCR callback using `motori.chat_completa` on loopback."""
    def _ocr(png_bytes: bytes, page_num: int) -> str:
        b64 = base64.b64encode(png_bytes).decode("ascii")
        msgs = [
            {
                "role": "system",
                "content": (
                    "Transcribe all readable text and table rows from this scanned document page verbatim. "
                    "Do not summarize or add commentary."
                ),
            },
            {
                "role": "user",
                "content": f"Transcribe page {page_num}.",
                "immagini": [{"mime": "image/png", "base64": b64}],
            },
        ]
        txt, _ = motori.chat_completa(motore, modello, msgs, temperatura=0.0, max_token=1536)
        return txt
    return _ocr


# ---------- Tier-1 Atomic SLM Compilation + Deterministic Commit Gate ----------

def _passes_tier1_commit_gate(span_verbatim: str, item: dict) -> bool:
    """Reject hallucinated SLM claims before SQLite `INSERT`.

    1. `verbatim_anchor` must appear verbatim (case/whitespace-normalized) inside `span_verbatim`.
    2. Every number in `value_raw` must also appear in `span_verbatim` (modulo decimal separator).
    """
    anchor = re.sub(r"\s+", " ", str(item.get("verbatim_anchor") or "")).strip()
    if len(anchor) < 4:
        return False
    norm_span = re.sub(r"\s+", " ", span_verbatim).strip()
    if anchor.lower() not in norm_span.lower():
        return False

    val_raw = str(item.get("value_raw") or "").strip()
    if not val_raw:
        return False

    span_nums = {
        S.parse_number(m.group(0))
        for m in _RE_RAW_NUM.finditer(norm_span)
    }
    span_nums.discard(None)
    for nm in _RE_RAW_NUM.finditer(val_raw):
        parsed = S.parse_number(nm.group(0))
        if parsed is not None and parsed not in span_nums:
            # Also check canonical unit conversion (e.g. written number "four" vs 4)
            span_quants = {q.get("num") for q in S.extract_canonical_quantities(norm_span)}
            val_quants = {q.get("num") for q in S.extract_canonical_quantities(val_raw)}
            if not (val_quants and val_quants <= span_quants):
                return False
    return True


def compile_tier1_slice(
    store: EpistemicStore,
    *,
    llm_call: Callable[[list[dict], dict], str],
    locale: str = "en",
    max_spans: int = 12,
    span_ids: list[str] | None = None,
    should_stop: Callable[[], bool] | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> dict:
    """Compile a bounded slice of prose spans into relational `claims` using `<500-token` SLM micro-calls."""
    sys_prompt = i18n.prompt("tier1_extract_system", locale)

    with store._lock:
        if span_ids:
            placeholders = ",".join("?" for _ in span_ids)
            candidates = store.db.execute(
                f"""
                SELECT s.span_id, s.doc_id, s.section_path, s.verbatim_masked
                FROM spans s
                JOIN documents d ON d.doc_id = s.doc_id
                WHERE s.span_id IN ({placeholders})
                  AND s.span_kind IN ('prose', 'ocr_page')
                  AND d.is_superseded = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM claims c WHERE c.span_id = s.span_id AND c.origin = 'extracted_slm'
                  )
                LIMIT ?
                """,
                (*span_ids, max_spans),
            ).fetchall()
        else:
            candidates = store.db.execute(
                """
                SELECT s.span_id, s.doc_id, s.section_path, s.verbatim_masked
                FROM spans s
                JOIN documents d ON d.doc_id = s.doc_id
                WHERE s.span_kind IN ('prose', 'ocr_page')
                  AND d.is_superseded = 0
                  AND d.tier1_status != 'complete'
                  AND LENGTH(s.verbatim_masked) >= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM claims c WHERE c.span_id = s.span_id AND c.origin = 'extracted_slm'
                  )
                ORDER BY s.rowid
                LIMIT ?
                """,
                (MIN_TIER1_SPAN_CHARS, max_spans),
            ).fetchall()

    processed = 0
    accepted = 0
    rejected = 0
    touched_docs: set[str] = set()

    for row in candidates:
        if should_stop is not None and should_stop():
            break
        sid = row["span_id"]
        did = row["doc_id"]
        verbatim = row["verbatim_masked"]
        if progress_cb is not None:
            progress_cb(f"Tier-1 compiling {sid}…")

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"[{sid}] ({row['section_path']})\n{verbatim}"},
        ]
        raw_resp = llm_call(messages, TIER1_JSON_SCHEMA)
        parsed = motori.estrai_json(raw_resp, "claims")
        processed += 1
        touched_docs.add(did)

        items = parsed.get("claims") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
            continue
        for item in items[:8]:
            if not isinstance(item, dict):
                continue
            if _passes_tier1_commit_gate(verbatim, item):
                store.insert_claim(
                    doc_id=did,
                    span_id=sid,
                    origin="extracted_slm",
                    entity_key=str(item.get("entity_key") or ""),
                    attribute=str(item.get("attribute") or "requirement"),
                    value_raw=str(item.get("value_raw") or ""),
                    polarity=str(item.get("polarity") or "affirmative"),
                    scope_filter=str(item.get("scope_filter") or ""),
                )
                accepted += 1
            else:
                rejected += 1

    # Update `tier1_status` for documents with no remaining uncompiled prose spans
    with store._lock, store.db:
        for did in touched_docs:
            rem = store.db.execute(
                """
                SELECT COUNT(*) AS c FROM spans s
                WHERE s.doc_id = ?
                  AND s.span_kind IN ('prose', 'ocr_page')
                  AND LENGTH(s.verbatim_masked) >= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM claims c WHERE c.span_id = s.span_id AND c.origin = 'extracted_slm'
                  )
                """,
                (did, MIN_TIER1_SPAN_CHARS),
            ).fetchone()
            new_status = "complete" if int(rem["c"] or 0) == 0 else "partial"
            store.db.execute("UPDATE documents SET tier1_status = ? WHERE doc_id = ?", (new_status, did))

    return {
        "spans_processed": processed,
        "claims_accepted": accepted,
        "claims_rejected_by_gate": rejected,
    }
