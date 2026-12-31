"""EpistemicStore: thread-safe, secret-masked SQLite source of truth for compiled documents & evidence.

Enforces:
- `0o600` file permissions on disk (`epistemic.sqlite`).
- Mandatory secret & credential masking before any SQLite `INSERT` or SHA-256 receipt hash.
- Materialized SQL tables (`tbl_t1`, up to 50,000 rows) with explicit `[T#:r#]` row provenance.
- Automatic document-family revision supersession (`Rev 2 > Rev 1`) and cross-reference resolution.

Pure Python 3.11+ stdlib + `verice.utilita_verifica` (zero imports from `verice.vestiti`).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Iterator

from .. import utilita_verifica as UV
from . import schema as S

MASK_PLACEHOLDER = "[REDACTED]"

_RE_AUTH_HEADER = re.compile(
    r"(?i)\b((?:authorization\s*:\s*(?:bearer|basic|token)|x-api-key\s*:|api[_-]?key\s*[=:])[ \t]*)[^\s\"'`,;]+"
)
_RE_COOKIE_HEADER = re.compile(r"(?im)^(\s*(?:set-cookie|cookie)\s*:\s*[^=;\s]+=)[^;\r\n]+")
_RE_URL_CREDENTIALS = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)")
_RE_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:token|access_token|api[_-]?key|apikey|password|passwd|pwd|secret|auth|session[_-]?id|sid)=)[^&#\s\"']+"
)
_RE_MODERN_TOKENS = re.compile(
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|gh[poursa]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,})"
)
# The name can have something before it («db_password», «- password», «export PASSWORD»). A value made only of letters is a
# secret when the line ends with it: in «Password: minimum 12 characters» it is a word of the rule, and must stay readable.
_RE_KV_SECRET_LINE = re.compile(
    r"(?im)^([ \t]*(?:export[ \t]+|[-*][ \t]+)?(?:[\w.-]*[_.-])?"
    r"(?:password|passwd|pwd|secret|secret[_-]?key|api[_-]?key|access[_-]?token|private[_-]?key)"
    r"[ \t]*[=:][ \t]*[\"'`]?)(?!\$\{|\{\{|<)"
    r"((?=[^\"'`\s#;]*[^\"'`\s#;.,A-Za-z\u00c0-\u024f])[^\"'`\s#;]{4,}|[^\"'`\s#;]{4,}(?=[\"'`]|[ \t]*(?:[#;]|$)))([\"'`]?)"
)
_RE_SQL_IDENT = re.compile(r"[^a-z0-9_]+")
_RE_ENTITY_CODE = re.compile(r"\b([A-Z]{2,8}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()


class SecretMasker:
    """Core secret masker combining `utilita_verifica` rules with HTTP/URL/config credential scrubbing."""

    def __init__(self, libreria: UV.Libreria | None = None):
        self.libreria = libreria or UV.Libreria(UV.carica_regole())

    def __call__(self, text: Any, *, credential_only: bool = False) -> str:
        s = str(text or "")
        if not s:
            return ""
        s = self.libreria.maschera(s)
        s = _RE_MODERN_TOKENS.sub(MASK_PLACEHOLDER, s)
        s = _RE_AUTH_HEADER.sub(r"\1" + MASK_PLACEHOLDER, s)
        s = _RE_COOKIE_HEADER.sub(r"\1" + MASK_PLACEHOLDER, s)
        s = _RE_URL_CREDENTIALS.sub(r"\1" + MASK_PLACEHOLDER + r"\2", s)
        s = _RE_QUERY_SECRET.sub(r"\1" + MASK_PLACEHOLDER, s)
        s = _RE_KV_SECRET_LINE.sub(r"\1" + MASK_PLACEHOLDER + r"\3", s)
        if credential_only:
            return MASK_PLACEHOLDER
        return "\n".join(self.libreria.maschera(line) for line in s.split("\n"))


def _safe_sql_columns(headers: list[str], count: int) -> list[dict]:
    """Build unique, SQL-safe column descriptors preserving original human labels."""
    used: set[str] = {"_row_index", "_span_id"}
    cols: list[dict] = []
    for idx in range(count):
        raw = (headers[idx] if idx < len(headers) else "").strip() or f"col_{idx + 1}"
        folded = S.ascii_fold(raw).lower()
        base = _RE_SQL_IDENT.sub("_", folded).strip("_") or f"col_{idx + 1}"
        if base[0].isdigit():
            base = f"c_{base}"
        base = base[:48]
        sql_name = base
        suffix = 2
        while sql_name in used:
            sql_name = f"{base}_{suffix}"
            suffix += 1
        used.add(sql_name)
        cols.append({"index": idx, "label": raw[:240], "sql_name": sql_name, "sql_type": "TEXT"})
    return cols


def _infer_column_types(cols: list[dict], rows: list[list[str]]) -> None:
    """Upgrade a column to `REAL` when non-empty values are cleanly numeric (and not IDs/ZIPs with leading zeros)."""
    sample = rows[:500]
    for col in cols:
        idx = col["index"]
        non_empty = [r[idx].strip() for r in sample if idx < len(r) and r[idx].strip()]
        if not non_empty:
            continue
        all_numeric = True
        for val in non_empty:
            if re.match(r"^0\d+$", val):
                all_numeric = False
                break
            if S.parse_number(val) is None or not re.fullmatch(
                r"[-+]?(?:\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)", val
            ):
                all_numeric = False
                break
        if all_numeric:
            col["sql_type"] = "REAL"


def compute_ledger_fingerprint(claim_text: str, evidence_span_sha: str, verdict_kind: str = "conflict") -> str:
    """Deterministic fingerprint for Human Epistemic Ledger entries."""
    norm_claim = re.sub(r"\s+", " ", S.ascii_fold(claim_text or "").lower()).strip()
    payload = f"{verdict_kind}\x1f{norm_claim}\x1f{evidence_span_sha or ''}"
    return sha256_text(payload)[:32]


class EpistemicStore:
    """Thread-safe SQLite store backing Verice v0.3's compiled document & security evidence graph."""

    def __init__(self, db_path: str | Path = ":memory:", masker: SecretMasker | None = None):
        self.masker = masker or SecretMasker()
        self._lock = threading.RLock()
        self.is_memory = str(db_path) == ":memory:"
        if self.is_memory:
            self.db_path_str = ":memory:"
        else:
            p = Path(db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
            os.close(fd)
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
            self.db_path_str = str(p)
        self.db = sqlite3.connect(self.db_path_str, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self.db:
            self.db.execute("PRAGMA foreign_keys = ON")
            if not self.is_memory:
                self.db.execute("PRAGMA journal_mode = WAL")
            if self.db.execute("PRAGMA user_version").fetchone()[0] in (1, 2):
                # Several requests may open the same old project: one upgrades it, the others wait and find it done
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 1:
                    self._migrate_from_v1()
                elif version == 2 and "read_at" not in {r["name"] for r in self.db.execute("PRAGMA table_info(documents)")}:
                    self.db.execute("ALTER TABLE documents ADD COLUMN read_at TEXT NOT NULL DEFAULT ''")
                self.db.execute(f"PRAGMA user_version = {S.SCHEMA_VERSION}")
                self.db.commit()
            self.db.executescript(S.DDL)
            self.db.execute(f"PRAGMA user_version = {S.SCHEMA_VERSION}")

    def _migrate_from_v1(self) -> None:
        """v1 ranked revisions wrongly and could not record unreadable files: compile everything again.

        Every table except `human_ledger` is derived from the documents, so only the analyst's judgments are kept."""
        for r in self.db.execute("SELECT sql_table_name FROM tables_meta").fetchall():
            if re.fullmatch(r"tbl_t\d+", r["sql_table_name"]):
                self.db.execute(f'DROP TABLE IF EXISTS "{r["sql_table_name"]}"')
        for table in ("coverage_gaps", "xrefs", "claims", "tables_meta", "spans_fts", "spans", "documents"):
            self.db.execute(f"DROP TABLE IF EXISTS {table}")

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def __enter__(self) -> EpistemicStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def many_writes(self) -> Iterator[None]:
        """Thousands of small commits in a row, without waiting for the disk at each one.

        For content that can be compiled again: the next ordinary commit (a human judgment too) waits for the disk
        and makes these permanent with it, and in WAL mode a power cut cannot corrupt the file."""
        with self._lock:
            self.db.commit()                # SQLite refuses to change this setting inside a transaction
            before = self.db.execute("PRAGMA synchronous").fetchone()[0]
            self.db.execute("PRAGMA synchronous = NORMAL")
        try:
            yield
        finally:
            with self._lock:
                self.db.commit()
                self.db.execute(f"PRAGMA synchronous = {int(before)}")

    # ---------- ID Allocators ----------

    def _next_counter(self, prefix: str, table: str, col: str) -> str:
        # «T12» and «T12:r3» both count as 12
        row = self.db.execute(
            f"SELECT MAX(CAST(SUBSTR({col}, {len(prefix) + 1}) AS INTEGER)) FROM {table} WHERE {col} GLOB ?",
            (f"{prefix}[0-9]*",)).fetchone()
        return f"{prefix}{int(row[0] or 0) + 1}"

    def next_prose_span_id(self) -> str:
        with self._lock:
            return self._next_counter("S", "spans", "span_id")

    def next_finding_span_id(self) -> str:
        with self._lock:
            return self._next_counter("F", "spans", "span_id")

    def next_table_id(self) -> str:
        with self._lock:
            return self._next_counter("T", "tables_meta", "table_id")

    # ---------- Document Lifecycle & Revision Supersession ----------

    def get_document_by_name(self, filename: str, source_path: str = "") -> dict | None:
        with self._lock:
            if source_path:
                row = self.db.execute(
                    "SELECT * FROM documents WHERE source_path = ? OR filename = ? ORDER BY source_path DESC LIMIT 1",
                    (source_path, filename),
                ).fetchone()
            else:
                row = self.db.execute("SELECT * FROM documents WHERE filename = ?", (filename,)).fetchone()
            return dict(row) if row else None

    def remove_document(self, doc_id: str) -> None:
        """Delete a document, its materialized `tbl_*` SQL tables, FTS rows, and cascaded spans/claims."""
        with self._lock, self.db:
            tbls = [
                r["sql_table_name"]
                for r in self.db.execute("SELECT sql_table_name FROM tables_meta WHERE doc_id = ?", (doc_id,))
            ]
            for sql_tbl in tbls:
                if re.fullmatch(r"tbl_t\d+", sql_tbl):
                    self.db.execute(f'DROP TABLE IF EXISTS "{sql_tbl}"')
            self.db.execute("DELETE FROM spans_fts WHERE doc_id = ?", (doc_id,))
            self.db.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))

    def upsert_document(
        self,
        *,
        doc_id: str,
        filename: str,
        sha256: str,
        doc_type: str,
        source_kind: str = "upload",
        source_path: str = "",
        mtime: float | None = None,
        page_count: int = 0,
        head_text: str = "",
        tier1_status: str = "pending",
        meta: dict | None = None,
    ) -> dict:
        family_key, rev_rank, rev_label = S.infer_revision_info(filename, head_text)
        safe_meta = json.dumps(meta or {}, ensure_ascii=False, sort_keys=True)
        with self._lock:
            existing = self.db.execute("SELECT sha256 FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if existing is not None:
                self.remove_document(doc_id)
            with self.db:
                self.db.execute(
                    """
                    INSERT INTO documents (
                        doc_id, filename, source_kind, source_path, sha256, mtime, doc_type,
                        page_count, revision_rank, revision_label, family_key, is_superseded,
                        tier1_status, meta_json, read_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        self.masker(filename),
                        source_kind,
                        source_path,
                        sha256,
                        mtime,
                        doc_type,
                        int(page_count),
                        int(rev_rank),
                        rev_label,
                        family_key,
                        tier1_status,
                        safe_meta,
                        _now_iso(),
                    ),
                )
            return dict(self.db.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone())

    def recompute_supersession(self) -> int:
        """Deterministically mark older revisions in multi-revision document families as superseded."""
        superseded_count = 0
        with self._lock, self.db:
            self.db.execute("UPDATE documents SET is_superseded = 0")
            self.db.execute("UPDATE tables_meta SET is_superseded = 0")
            self.db.execute("UPDATE claims SET is_superseded = 0")
            self.db.execute("DELETE FROM xrefs WHERE edge_type = 'supersedes'")

            families = self.db.execute(
                """
                SELECT family_key, MAX(revision_rank) AS max_rank, COUNT(*) AS cnt
                FROM documents
                WHERE family_key LIKE 'family:%'
                GROUP BY family_key
                HAVING cnt > 1 AND max_rank > 0
                """
            ).fetchall()

            for fam in families:
                fk = fam["family_key"]
                max_rank = fam["max_rank"]
                newest = self.db.execute(
                    "SELECT doc_id FROM documents WHERE family_key = ? AND revision_rank = ? ORDER BY doc_id LIMIT 1",
                    (fk, max_rank),
                ).fetchone()
                older = self.db.execute(
                    "SELECT doc_id FROM documents WHERE family_key = ? AND revision_rank < ?",
                    (fk, max_rank),
                ).fetchall()
                newest_span = None
                if newest:
                    sp = self.db.execute(
                        "SELECT span_id FROM spans WHERE doc_id = ? ORDER BY rowid LIMIT 1", (newest["doc_id"],)
                    ).fetchone()
                    newest_span = sp["span_id"] if sp else None

                for old in older:
                    old_id = old["doc_id"]
                    superseded_count += 1
                    self.db.execute("UPDATE documents SET is_superseded = 1 WHERE doc_id = ?", (old_id,))
                    self.db.execute("UPDATE tables_meta SET is_superseded = 1 WHERE doc_id = ?", (old_id,))
                    self.db.execute("UPDATE claims SET is_superseded = 1 WHERE doc_id = ?", (old_id,))
                    old_span = self.db.execute(
                        "SELECT span_id FROM spans WHERE doc_id = ? ORDER BY rowid LIMIT 1", (old_id,)
                    ).fetchone()
                    if newest_span and old_span:
                        self.db.execute(
                            """
                            INSERT INTO xrefs (src_span_id, dst_target, dst_span_id, edge_type, detail)
                            VALUES (?, ?, ?, 'supersedes', 'Newer revision supersedes older document')
                            """,
                            (newest_span, old_id, old_span["span_id"]),
                        )
        return superseded_count

    # ---------- Spans, Materialized SQL Tables, Claims, XRefs, Coverage ----------

    def insert_span(
        self,
        *,
        doc_id: str,
        verbatim: str,
        span_id: str | None = None,
        span_kind: str = "prose",
        section_path: str = "",
        page_num: int | None = None,
        bbox: list[float] | tuple[float, ...] | None = None,
        table_id: str | None = None,
        row_index: int | None = None,
        char_start: int | None = None,
        char_end: int | None = None,
        credential_only: bool = False,
    ) -> str:
        masked = self.masker(verbatim, credential_only=credential_only).strip()
        if not masked:
            masked = "[EMPTY]"
        digest = sha256_text(masked)
        sec_masked = self.masker(section_path)
        bbox_str = json.dumps([round(float(x), 2) for x in bbox]) if bbox and len(bbox) == 4 else None
        with self._lock, self.db:
            sid = span_id or (
                self.next_finding_span_id() if span_kind == "scan_finding" else self.next_prose_span_id()
            )
            self.db.execute(
                """
                INSERT OR REPLACE INTO spans (
                    span_id, doc_id, span_kind, section_path, page_num, bbox_json,
                    table_id, row_index, char_start, char_end, verbatim_masked, sha256_masked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    doc_id,
                    span_kind,
                    sec_masked,
                    page_num,
                    bbox_str,
                    table_id,
                    row_index,
                    char_start,
                    char_end,
                    masked,
                    digest,
                ),
            )
            self.db.execute("DELETE FROM spans_fts WHERE span_id = ?", (sid,))
            self.db.execute(
                "INSERT INTO spans_fts (span_id, doc_id, section_path, verbatim_masked) VALUES (?, ?, ?, ?)",
                (sid, doc_id, sec_masked, masked),
            )
            return sid

    def materialize_table(
        self,
        *,
        doc_id: str,
        headers: list[str],
        rows: list[list[Any]],
        title: str = "",
        sheet_or_section: str = "",
        page_num: int | None = None,
        max_rows: int = S.MAX_MATERIALIZED_TABLE_ROWS,
    ) -> dict:
        """Materialize a spreadsheet/CSV/document table into SQLite (`tbl_t<N>`, up to 50,000 rows)."""
        col_count = min(
            S.MAX_TABLE_COLUMNS,
            max(len(headers), max((len(r) for r in rows), default=0)),
        )
        if col_count == 0:
            return {}

        masked_headers = [self.masker(headers[i] if i < len(headers) else "") for i in range(col_count)]
        non_empty_rows: list[list[str]] = []
        for raw_row in rows:
            cleaned = [
                self.masker("" if i >= len(raw_row) or raw_row[i] is None else str(raw_row[i])).strip()
                for i in range(col_count)
            ]
            if any(cleaned):
                non_empty_rows.append(cleaned)

        total_rows = len(non_empty_rows)
        loaded_slice = non_empty_rows[:max_rows]
        loaded_rows = len(loaded_slice)

        cols = _safe_sql_columns(masked_headers, col_count)
        _infer_column_types(cols, loaded_slice)

        with self._lock, self.db:
            tid = self.next_table_id()
            sql_tbl = f"tbl_{tid.lower()}"
            col_defs = [
                "_row_index INTEGER PRIMARY KEY",
                "_span_id TEXT NOT NULL",
                *(f'"{c["sql_name"]}" {c["sql_type"]}' for c in cols),
            ]
            self.db.execute(f'DROP TABLE IF EXISTS "{sql_tbl}"')
            self.db.execute(f'CREATE TABLE "{sql_tbl}" ({", ".join(col_defs)})')

            self.db.execute(
                """
                INSERT INTO tables_meta (
                    table_id, doc_id, sql_table_name, sheet_or_section, page_num,
                    title, columns_json, total_rows, loaded_rows, is_superseded
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    tid,
                    doc_id,
                    sql_tbl,
                    self.masker(sheet_or_section),
                    page_num,
                    self.masker(title),
                    json.dumps(cols, ensure_ascii=False),
                    total_rows,
                    loaded_rows,
                ),
            )

            placeholders = ", ".join(["?"] * (2 + col_count))
            insert_sql = f'INSERT INTO "{sql_tbl}" VALUES ({placeholders})'

            # Identify primary key / entity column if present (first column with codes or ID-like header)
            key_col_idx = self._detect_entity_column(cols, loaded_slice)

            sql_batch: list[tuple] = []
            span_batch: list[tuple] = []
            fts_batch: list[tuple] = []
            claim_batch: list[tuple] = []
            sec_label = self.masker(sheet_or_section or title or tid)

            for r_idx, r_vals in enumerate(loaded_slice, 1):
                sid = f"{tid}:r{r_idx}"
                typed_vals: list[Any] = []
                kv_pairs: list[str] = []
                for c in cols:
                    raw_v = r_vals[c["index"]]
                    if raw_v:
                        kv_pairs.append(f"{c['label']}: {raw_v}")
                    if c["sql_type"] == "REAL":
                        typed_vals.append(S.parse_number(raw_v) if raw_v else None)
                    else:
                        typed_vals.append(raw_v)
                verbatim = " | ".join(kv_pairs) if kv_pairs else "[EMPTY_ROW]"
                digest = sha256_text(verbatim)

                sql_batch.append((r_idx, sid, *typed_vals))
                span_batch.append((sid, doc_id, "table_row", sec_label, page_num, None, tid, r_idx, verbatim, digest))
                fts_batch.append((sid, doc_id, sec_label, verbatim))

                # Emit deterministic `observed_table` claims for entity-keyed rows (up to 5,000 rows per table)
                if key_col_idx is not None and r_idx <= 5000:
                    raw_entity = r_vals[key_col_idx]
                    ent_key = S.normalize_entity_key(raw_entity)
                    if ent_key:
                        for c in cols:
                            if c["index"] == key_col_idx:
                                continue
                            cell_val = r_vals[c["index"]]
                            if not cell_val:
                                continue
                            v_num, v_unit = S.primary_canonical_value(cell_val)
                            claim_batch.append((
                                doc_id,
                                sid,
                                "observed_table",
                                ent_key,
                                c["sql_name"],
                                cell_val[:300],
                                v_num,
                                v_unit,
                                "affirmative",
                                "",
                            ))

            self.db.executemany(
                """
                INSERT INTO spans (
                    span_id, doc_id, span_kind, section_path, page_num, bbox_json,
                    table_id, row_index, verbatim_masked, sha256_masked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                span_batch,
            )
            self.db.executemany(
                "INSERT INTO spans_fts (span_id, doc_id, section_path, verbatim_masked) VALUES (?, ?, ?, ?)",
                fts_batch,
            )
            self.db.executemany(insert_sql, sql_batch)
            if claim_batch:
                self.db.executemany(
                    """
                    INSERT INTO claims (
                        doc_id, span_id, origin, entity_key, attribute, value_raw,
                        value_num, value_unit_canon, polarity, scope_filter
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    claim_batch,
                )

            if loaded_rows < total_rows:
                self.db.execute(
                    """
                    INSERT INTO coverage_gaps (doc_id, page_num, gap_type, detail, resolved_by_ocr)
                    VALUES (?, ?, 'truncated_rows', ?, 0)
                    """,
                    (
                        doc_id,
                        page_num,
                        f"Table {tid} ({sec_label}): materialized {loaded_rows} of {total_rows} rows (cap {max_rows}).",
                    ),
                )

            return {
                "table_id": tid,
                "sql_table_name": sql_tbl,
                "columns": cols,
                "total_rows": total_rows,
                "loaded_rows": loaded_rows,
            }

    @staticmethod
    def _detect_entity_column(cols: list[dict], rows: list[list[str]]) -> int | None:
        if not cols or not rows:
            return None
        id_words = ("id", "code", "codice", "control", "controllo", "asset", "host", "cve", "rule", "req", "ref")
        for c in cols[:3]:
            idx = c["index"]
            lbl = c["sql_name"]
            vals = [r[idx] for r in rows[:50] if idx < len(r) and r[idx]]
            if not vals:
                continue
            code_hits = sum(1 for v in vals if _RE_ENTITY_CODE.search(v))
            if code_hits >= max(1, len(vals) // 2) or any(w == lbl or lbl.endswith(f"_{w}") or lbl.startswith(f"{w}_") for w in id_words):
                return idx
        return 0 if len(cols) >= 2 else None

    def insert_claim(
        self,
        *,
        doc_id: str,
        span_id: str,
        origin: str,
        entity_key: str,
        attribute: str,
        value_raw: str,
        value_num: float | None = None,
        value_unit_canon: str | None = None,
        polarity: str = "affirmative",
        scope_filter: str = "",
    ) -> int:
        norm_ent = S.normalize_entity_key(entity_key) or "general"
        norm_attr = _RE_SQL_IDENT.sub("_", S.ascii_fold(attribute).lower()).strip("_") or "statement"
        masked_val = self.masker(value_raw).strip()
        if value_num is None and value_unit_canon is None:
            value_num, value_unit_canon = S.primary_canonical_value(masked_val)
        pol = polarity if polarity in ("affirmative", "negative", "conditional_exception") else "affirmative"
        with self._lock, self.db:
            cur = self.db.execute(
                """
                INSERT INTO claims (
                    doc_id, span_id, origin, entity_key, attribute, value_raw,
                    value_num, value_unit_canon, polarity, scope_filter
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    span_id,
                    origin,
                    norm_ent,
                    norm_attr[:64],
                    masked_val[:400],
                    value_num,
                    value_unit_canon,
                    pol,
                    self.masker(scope_filter)[:200],
                ),
            )
            return int(cur.lastrowid)

    def insert_xref(
        self,
        *,
        src_span_id: str,
        dst_target: str,
        edge_type: str,
        dst_span_id: str | None = None,
        detail: str = "",
    ) -> None:
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT INTO xrefs (src_span_id, dst_target, dst_span_id, edge_type, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (src_span_id, dst_target.strip()[:120], dst_span_id, edge_type, self.masker(detail)[:240]),
            )

    def resolve_xrefs(self) -> int:
        """Resolve symbolic `dst_target` references (`Annex B`, `Art. 4`, `CT-014`, `T2`) to concrete `dst_span_id`s."""
        resolved = 0
        with self._lock, self.db:
            unresolved = self.db.execute(
                "SELECT xref_id, src_span_id, dst_target FROM xrefs WHERE dst_span_id IS NULL"
            ).fetchall()
            if not unresolved:
                return 0

            for xr in unresolved:
                target = xr["dst_target"]
                dst_sid: str | None = None

                # 1. Direct span or table ID (e.g. T2 -> T2:r1, S12 -> S12)
                if re.fullmatch(r"(?:S\d+|F\d+|T\d+:r\d+)", target, re.I):
                    hit = self.db.execute(
                        "SELECT span_id FROM spans WHERE UPPER(span_id) = UPPER(?)", (target,)
                    ).fetchone()
                    if hit:
                        dst_sid = hit["span_id"]
                elif re.fullmatch(r"T\d+", target, re.I):
                    hit = self.db.execute(
                        "SELECT span_id FROM spans WHERE UPPER(table_id) = UPPER(?) ORDER BY row_index LIMIT 1",
                        (target,),
                    ).fetchone()
                    if hit:
                        dst_sid = hit["span_id"]

                # 2. Entity key in claims (e.g. CT-014, EX-02, SRV-01)
                if dst_sid is None:
                    ent = S.normalize_entity_key(target)
                    if ent:
                        hit = self.db.execute(
                            """
                            SELECT span_id FROM claims
                            WHERE entity_key = ? AND span_id != ? AND is_superseded = 0
                            ORDER BY claim_id LIMIT 1
                            """,
                            (ent, xr["src_span_id"]),
                        ).fetchone()
                        if hit:
                            dst_sid = hit["span_id"]

                # 3. Section path match (e.g. "Annex B", "Allegato B", "Art. 4")
                if dst_sid is None:
                    like_pat = f"%{target}%"
                    hit = self.db.execute(
                        """
                        SELECT s.span_id
                        FROM spans s
                        JOIN documents d ON d.doc_id = s.doc_id
                        WHERE s.section_path LIKE ? AND s.span_id != ? AND d.is_superseded = 0
                        ORDER BY s.rowid LIMIT 1
                        """,
                        (like_pat, xr["src_span_id"]),
                    ).fetchone()
                    if hit:
                        dst_sid = hit["span_id"]

                if dst_sid:
                    self.db.execute("UPDATE xrefs SET dst_span_id = ? WHERE xref_id = ?", (dst_sid, xr["xref_id"]))
                    resolved += 1
        return resolved

    def insert_coverage_gap(
        self,
        *,
        doc_id: str,
        gap_type: str,
        detail: str,
        page_num: int | None = None,
        resolved_by_ocr: int = 0,
    ) -> int:
        with self._lock, self.db:
            cur = self.db.execute(
                """
                INSERT INTO coverage_gaps (doc_id, page_num, gap_type, detail, resolved_by_ocr)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, page_num, gap_type, self.masker(detail)[:400], int(bool(resolved_by_ocr))),
            )
            return int(cur.lastrowid)

    def mark_ocr_resolved(self, doc_id: str, page_num: int | None = None) -> int:
        with self._lock, self.db:
            if page_num is None:
                cur = self.db.execute(
                    "UPDATE coverage_gaps SET resolved_by_ocr = 1 WHERE doc_id = ? AND gap_type = 'scanned_page_unocred'",
                    (doc_id,),
                )
            else:
                cur = self.db.execute(
                    "UPDATE coverage_gaps SET resolved_by_ocr = 1 WHERE doc_id = ? AND page_num = ?",
                    (doc_id, page_num),
                )
            return int(cur.rowcount)

    # ---------- Human Epistemic Ledger ----------

    def record_human_judgment(
        self,
        *,
        fingerprint: str,
        action: str,
        note: str = "",
        claim_preview: str = "",
        span_id: str = "",
    ) -> dict:
        if action not in ("confirm_conflict", "dismiss_false_positive", "pin_equivalence"):
            raise ValueError(f"Invalid ledger action: {action!r}")
        fp = fingerprint.strip()[:64]
        if not fp:
            raise ValueError("Fingerprint is required")
        now = _now_iso()
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT INTO human_ledger (fingerprint, claim_preview, span_id, action, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    action = excluded.action,
                    note = excluded.note,
                    claim_preview = excluded.claim_preview,
                    span_id = excluded.span_id,
                    created_at = excluded.created_at
                """,
                (
                    fp,
                    self.masker(claim_preview)[:240],
                    span_id[:40],
                    action,
                    self.masker(note)[:400],
                    now,
                ),
            )
            row = self.db.execute("SELECT * FROM human_ledger WHERE fingerprint = ?", (fp,)).fetchone()
            return dict(row)

    def lookup_human_judgment(self, fingerprint: str) -> dict | None:
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM human_ledger WHERE fingerprint = ?", ((fingerprint or "").strip()[:64],)
            ).fetchone()
            return dict(row) if row else None

    def judged_spans(self, claim_text: str) -> list[tuple[dict, dict]]:
        """(active span, human judgment) for every source on which a person decided about this claim, whether or not
        a search for the claim would find that source."""
        with self._lock:
            ledger = {r["fingerprint"]: dict(r) for r in self.db.execute("SELECT * FROM human_ledger")}
            if not ledger:
                return []
            shas = [r[0] for r in self.db.execute(
                "SELECT DISTINCT s.sha256_masked FROM spans s JOIN documents d ON d.doc_id = s.doc_id "
                "WHERE d.is_superseded = 0"
            )]
            out = []
            for sha in shas:
                entry = ledger.get(compute_ledger_fingerprint(claim_text, sha))
                if entry is None:
                    continue
                rows = self.db.execute(
                    "SELECT s.*, d.filename, d.doc_type, d.revision_label, d.is_superseded, d.read_at FROM spans s "
                    "JOIN documents d ON d.doc_id = s.doc_id WHERE s.sha256_masked = ? AND d.is_superseded = 0",
                    (sha,),
                ).fetchall()
                out += [(dict(r), entry) for r in rows]
            return out

    def list_human_ledger(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM human_ledger ORDER BY ledger_id DESC LIMIT ?", (max(1, min(limit, 1000)),)
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- Inspection & Summary ----------

    def summary(self) -> dict:
        with self._lock:
            docs = self.db.execute("SELECT COUNT(*) AS c, SUM(is_superseded) AS sup FROM documents").fetchone()
            pending = self.db.execute(
                "SELECT COUNT(*) AS c FROM documents WHERE tier1_status != 'complete' AND is_superseded = 0"
            ).fetchone()
            spans = self.db.execute("SELECT COUNT(*) AS c FROM spans").fetchone()
            tbls = self.db.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(loaded_rows), 0) AS r FROM tables_meta"
            ).fetchone()
            claims = self.db.execute("SELECT COUNT(*) AS c FROM claims").fetchone()
            xrefs = self.db.execute("SELECT COUNT(*) AS c FROM xrefs").fetchone()
            gaps = self.db.execute(
                "SELECT COUNT(*) AS tot, COALESCE(SUM(CASE WHEN resolved_by_ocr = 0 THEN 1 ELSE 0 END), 0) AS open "
                "FROM coverage_gaps"
            ).fetchone()
            ledger = self.db.execute("SELECT COUNT(*) AS c FROM human_ledger").fetchone()
            total_docs = int(docs["c"] or 0)
            sup_docs = int(docs["sup"] or 0)
            return {
                "documents": total_docs,
                "active_documents": total_docs - sup_docs,
                "superseded_documents": sup_docs,
                "tier1_pending_documents": int(pending["c"] or 0),
                "spans": int(spans["c"] or 0),
                "tables": int(tbls["c"] or 0),
                "materialized_rows": int(tbls["r"] or 0),
                "claims": int(claims["c"] or 0),
                "xrefs": int(xrefs["c"] or 0),
                "coverage_gaps_total": int(gaps["tot"] or 0),
                "coverage_gaps_unresolved": int(gaps["open"] or 0),
                "human_ledger_entries": int(ledger["c"] or 0),
            }
