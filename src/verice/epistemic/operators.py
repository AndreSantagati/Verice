"""Hybrid Symbolic Epistemic Operators & Authorizer-Sandboxed Read-Only SQL for Verice v0.3.

Gives small local models (and deterministic audit pipelines) bounded, hallucination-proof query
primitives over `epistemic.sqlite`:
- `query_table_sql`: read-only SQLite execution guarded by `sqlite3.Connection.set_authorizer`
  + `set_progress_handler` 500ms timeout + automatic `[T#:r#]` provenance extraction.
- `lookup_entity`: hybrid entity-claim + FTS5 retrieval with automatic 1-hop waiver/xref expansion.
- `follow_waivers_and_xrefs`: bidirectional traversal of `waives`, `refers_to`, `supersedes`,
  `exposes_service`, and `amplifies_risk` edges.
- `check_revision_currency`: checks active vs superseded status and returns superseding revisions.
- `verify_absence_against_coverage`: prevents false "missing control" claims when scanned pages or
  truncated tables exist.
- `inspect_span` / `inspect_table_window`: powers the Split-Pane Live Source & Evidence Inspector.

Pure Python 3.11+ stdlib. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..ricerca_mirata import alterna
from . import schema as S
from .store import EpistemicStore

_ALLOWED_SQLITE_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
})
_FORBIDDEN_SQL_FUNCTIONS = frozenset({
    "load_extension",
    "fts3_tokenizer",
    "writefile",
    "edit",
})
_RE_TOKEN_WORDS = re.compile(r"[A-Za-z0-9À-ÖØ-öø-ÿ]{2,}(?:[-_.][A-Za-z0-9À-ÖØ-öø-ÿ]+)*")
MAX_SEARCH_WORDS = 40          # a long sentence often has its number or its condition at the end
EVIDENCE_LABEL_CHARS = 12      # «[E123]» and the line breaks around each span in a prompt
RAREST_WORDS = 4               # of a sentence, for the search by its rarest words alone
MERGE_RANK = 10                # merging the searches: how much a first place counts more than a tenth
_RE_WHOLE_NUMBER = re.compile(r"\d+(?:[.,]\d+)+")
_RE_CODE_TOKEN = re.compile(r"\b([A-Z]{2,8}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "what", "which",
    "when", "where", "how", "does", "must", "shall", "all", "any", "into", "over", "under",
    "che", "con", "per", "una", "uno", "del", "della", "dei", "delle", "nel", "nella", "sono",
    "come", "quale", "quali", "dove", "quando", "questo", "questa", "tutti", "tutte", "deve",
})
_SMALL_WORDS = _STOPWORDS | frozenset(
    "a an of in on to at by or as is be it its if no not but than then there their they he she can may has have had been "
    "being who whom whose while whenever according also only such these those "
    "il lo la le li gli un di da su al allo alla ai agli alle dal dallo dalla dai dagli dalle nello nei negli nelle sul "
    "sullo sulla sui sugli sulle ed od se si ne non ma chi cui più tra fra essere ha hanno questi queste".split())


class EpistemicSQLError(ValueError):
    """Rejected or invalid read-only SQL query."""


class EpistemicSQLTimeoutError(TimeoutError):
    """Read-only SQL query exceeded the 500ms execution budget."""


def _readonly_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    dbname: str | None,
    source: str | None,
) -> int:
    if action not in _ALLOWED_SQLITE_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _FORBIDDEN_SQL_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def list_tables_schema(store: EpistemicStore, *, include_superseded: bool = False) -> list[dict]:
    """Return structured metadata and SQL column names for all materialized tables."""
    sql = "SELECT tm.*, d.filename, d.revision_label FROM tables_meta tm JOIN documents d ON d.doc_id = tm.doc_id"
    if not include_superseded:
        sql += " WHERE tm.is_superseded = 0"
    sql += " ORDER BY tm.table_id"
    with store._lock:
        rows = store.db.execute(sql).fetchall()
    out: list[dict] = []
    for r in rows:
        item = dict(r)
        item["columns"] = json.loads(item.pop("columns_json") or "[]")
        out.append(item)
    return out


def query_table_sql(
    store: EpistemicStore,
    sql_query: str,
    params: tuple | list = (),
    *,
    max_rows: int = 200,
    timeout_ms: int = 500,
) -> dict:
    """Execute strictly read-only SQL over `epistemic.sqlite` using `set_authorizer` + timeout."""
    cleaned = (sql_query or "").strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        raise EpistemicSQLError("SQL query cannot be empty.")
    if ";" in cleaned:
        raise EpistemicSQLError("Only a single read-only SELECT statement is permitted.")
    first_kw = cleaned.split(None, 1)[0].upper()
    if first_kw not in ("SELECT", "WITH"):
        raise EpistemicSQLError(f"Only SELECT / WITH queries are permitted (got {first_kw!r}).")

    cap = max(1, min(int(max_rows), 1000))
    deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
    timed_out = False

    def _progress_guard() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1
        return 0

    if store.is_memory:
        with store._lock:
            return _run_guarded_sql(store.db, cleaned, tuple(params), cap, _progress_guard, lambda: timed_out)

    uri = "file:" + quote(store.db_path_str, safe="/:\\") + "?mode=ro"
    ro_conn = sqlite3.connect(uri, uri=True, timeout=1.0, check_same_thread=False)
    ro_conn.row_factory = sqlite3.Row
    try:
        return _run_guarded_sql(ro_conn, cleaned, tuple(params), cap, _progress_guard, lambda: timed_out)
    finally:
        ro_conn.close()


def _run_guarded_sql(
    conn: sqlite3.Connection,
    sql_query: str,
    params: tuple,
    cap: int,
    progress_cb,
    did_timeout,
) -> dict:
    conn.set_authorizer(_readonly_authorizer)
    conn.set_progress_handler(progress_cb, 2000)
    try:
        cur = conn.execute(sql_query, params)
        col_names = [d[0] for d in (cur.description or ())]
        fetched = cur.fetchmany(cap + 1)
    except sqlite3.OperationalError as e:
        if did_timeout():
            raise EpistemicSQLTimeoutError("SQL query timed out (>500ms).") from e
        raise EpistemicSQLError(f"SQL rejected or invalid: {e}") from e
    except sqlite3.DatabaseError as e:
        if "not authorized" in str(e).lower():
            raise EpistemicSQLError(f"Read-only SQL sandbox denied statement: {e}") from e
        raise EpistemicSQLError(f"SQL error: {e}") from e
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)

    truncated = len(fetched) > cap
    rows_slice = fetched[:cap]
    result_rows: list[dict] = []
    provenance_spans: list[str] = []
    seen_spans: set[str] = set()

    for r in rows_slice:
        row_dict = {col_names[i]: r[i] for i in range(len(col_names))}
        result_rows.append(row_dict)
        for k in ("_span_id", "span_id", "finding_id"):
            val = row_dict.get(k)
            if isinstance(val, str) and re.fullmatch(r"(?:S\d+|F\d+|T\d+:r\d+)", val) and val not in seen_spans:
                seen_spans.add(val)
                provenance_spans.append(val)

    return {
        "columns": col_names,
        "rows": result_rows,
        "row_count": len(result_rows),
        "truncated": truncated,
        "provenance_spans": provenance_spans,
    }


# ---------- Symbolic Graph Operators ----------

def _fts_match_expression(query: str) -> str:
    tokens = []
    for m in _RE_TOKEN_WORDS.finditer(query or ""):
        tok = m.group(0).strip()
        low = S.ascii_fold(tok).lower()
        if len(low) >= 2 and low not in _STOPWORDS:
            safe = re.sub(r'["*^():+-]', " ", tok).strip()
            if safe:
                tokens.append(f'"{safe}"')
    return " OR ".join(list(dict.fromkeys(tokens))[:MAX_SEARCH_WORDS])


def _search_terms(query: str) -> list[str]:
    """The words of `query` for a second search: a number whole («16,400», not «16» or «400»), no small words, and
    the beginning of each long word, so that another form of it matches too («reintegrare», «reintegrazione»)."""
    terms = [f'"{re.sub(r"[.,]", " ", m.group(0))}"' for m in _RE_WHOLE_NUMBER.finditer(query or "")]
    for m in _RE_TOKEN_WORDS.finditer(_RE_WHOLE_NUMBER.sub(" ", query or "")):
        word = m.group(0)
        if len(word) >= 2 and S.ascii_fold(word).lower() not in _SMALL_WORDS:
            terms.append(f'"{word[:max(5, len(word) - 2)]}"*' if word.isalpha() and len(word) >= 6 else f'"{word}"')
    return list(dict.fromkeys(terms))[:MAX_SEARCH_WORDS]


def _rarest(store: EpistemicStore, terms: list[str]) -> list[str]:
    """The few `terms` that the fewest passages contain: a title repeated in every sentence no longer hides them."""
    seen = {t: store.db.execute("SELECT count(*) FROM spans_fts WHERE spans_fts MATCH ?", (t,)).fetchone()[0] for t in terms}
    return sorted((t for t in terms if seen[t]), key=seen.__getitem__)[:RAREST_WORDS]


def follow_waivers_and_xrefs(
    store: EpistemicStore,
    targets_or_span_ids: list[str] | tuple[str, ...],
) -> list[dict]:
    """Bidirectionally traverse 1-hop `waives`, `refers_to`, `supersedes`, and security risk edges."""
    seeds = [str(x).strip() for x in (targets_or_span_ids or ()) if str(x).strip()]
    if not seeds:
        return []
    upper_seeds = list(dict.fromkeys(x.upper() for x in seeds))
    norm_seeds = list(dict.fromkeys(filter(None, (S.normalize_entity_key(x).upper() for x in seeds))))
    all_targets = list(dict.fromkeys(upper_seeds + norm_seeds))

    p_seeds = ",".join("?" for _ in seeds)
    p_targets = ",".join("?" for _ in all_targets)

    with store._lock:
        edges = store.db.execute(
            f"""
            SELECT x.xref_id, x.src_span_id, x.dst_target, x.dst_span_id, x.edge_type, x.detail,
                   s_src.verbatim_masked AS src_verbatim, s_src.section_path AS src_section,
                   s_src.page_num AS src_page, d_src.filename AS src_filename, d_src.is_superseded AS src_superseded,
                   s_dst.verbatim_masked AS dst_verbatim, s_dst.section_path AS dst_section,
                   s_dst.page_num AS dst_page, d_dst.filename AS dst_filename, d_dst.is_superseded AS dst_superseded
            FROM xrefs x
            JOIN spans s_src ON s_src.span_id = x.src_span_id
            JOIN documents d_src ON d_src.doc_id = s_src.doc_id
            LEFT JOIN spans s_dst ON s_dst.span_id = x.dst_span_id
            LEFT JOIN documents d_dst ON d_dst.doc_id = s_dst.doc_id
            WHERE x.src_span_id IN ({p_seeds})
               OR x.dst_span_id IN ({p_seeds})
               OR UPPER(x.dst_target) IN ({p_targets})
            ORDER BY CASE x.edge_type WHEN 'waives' THEN 0 WHEN 'supersedes' THEN 1 ELSE 2 END, x.xref_id
            LIMIT 40
            """,
            (*seeds, *seeds, *all_targets),
        ).fetchall()

    results: list[dict] = []
    seen_ids: set[int] = set()
    seed_set = {s.upper() for s in seeds}
    for e in edges:
        xid = int(e["xref_id"])
        if xid in seen_ids:
            continue
        seen_ids.add(xid)
        # Pick whichever endpoint provides the newly joined context (preferring the waiver source on incoming edges)
        src_is_seed = e["src_span_id"].upper() in seed_set
        if src_is_seed and e["dst_span_id"]:
            linked_span = e["dst_span_id"]
            linked_text = e["dst_verbatim"] or ""
            linked_file = e["dst_filename"] or ""
            linked_sec = e["dst_section"] or ""
            linked_page = e["dst_page"]
            linked_sup = bool(e["dst_superseded"])
        else:
            linked_span = e["src_span_id"]
            linked_text = e["src_verbatim"] or ""
            linked_file = e["src_filename"] or ""
            linked_sec = e["src_section"] or ""
            linked_page = e["src_page"]
            linked_sup = bool(e["src_superseded"])

        results.append({
            "edge_type": e["edge_type"],
            "src_span_id": e["src_span_id"],
            "dst_target": e["dst_target"],
            "dst_span_id": e["dst_span_id"],
            "linked_span_id": linked_span,
            "linked_filename": linked_file,
            "linked_section": linked_sec,
            "linked_page": linked_page,
            "linked_verbatim": linked_text,
            "linked_is_superseded": linked_sup,
            "detail": e["detail"],
        })
    return results


def check_revision_currency(store: EpistemicStore, doc_or_span_id: str) -> dict:
    """Determine whether a document or span belongs to an active or superseded revision."""
    key = (doc_or_span_id or "").strip()
    with store._lock:
        doc = store.db.execute("SELECT * FROM documents WHERE doc_id = ?", (key,)).fetchone()
        if doc is None:
            doc = store.db.execute(
                "SELECT d.* FROM spans s JOIN documents d ON d.doc_id = s.doc_id WHERE s.span_id = ?",
                (key,),
            ).fetchone()
        if doc is None:
            return {"found": False, "is_superseded": False, "superseded_by": None}

        superseded_by = None
        if doc["is_superseded"]:
            newer = store.db.execute(
                """
                SELECT doc_id, filename, revision_rank, revision_label
                FROM documents
                WHERE family_key = ? AND is_superseded = 0
                ORDER BY revision_rank DESC LIMIT 1
                """,
                (doc["family_key"],),
            ).fetchone()
            if newer:
                superseded_by = dict(newer)

        return {
            "found": True,
            "doc_id": doc["doc_id"],
            "filename": doc["filename"],
            "revision_rank": doc["revision_rank"],
            "revision_label": doc["revision_label"],
            "is_superseded": bool(doc["is_superseded"]),
            "superseded_by": superseded_by,
        }


def lookup_entity(
    store: EpistemicStore,
    query: str,
    *,
    include_superseded: bool = False,
    follow_waivers: bool = True,
    top_k: int = 12,
) -> dict:
    """Retrieve active claims, exact-code spans, FTS5 BM25 spans, and 1-hop waivers/revisions."""
    q = (query or "").strip()
    if not q:
        return {"spans": [], "claims": [], "xrefs": [], "superseded_hits": 0}

    codes = [m.group(1) for m in _RE_CODE_TOKEN.finditer(q)]
    entity_keys = list(dict.fromkeys(filter(None, [S.normalize_entity_key(q), *(S.normalize_entity_key(c) for c in codes)])))

    matched_claims: list[dict] = []
    span_scores: dict[str, float] = {}

    with store._lock:
        # 1. Structured claims lookup (`observed_table`, `observed_scan`, `extracted_slm`)
        if entity_keys:
            ph = ",".join("?" for _ in entity_keys)
            sup_clause = "" if include_superseded else "AND c.is_superseded = 0"
            c_rows = store.db.execute(
                f"""
                SELECT c.*, d.filename, d.revision_label
                FROM claims c
                JOIN documents d ON d.doc_id = c.doc_id
                WHERE c.entity_key IN ({ph}) {sup_clause}
                ORDER BY c.is_superseded ASC, c.claim_id ASC
                LIMIT 40
                """,
                tuple(entity_keys),
            ).fetchall()
            for cr in c_rows:
                cd = dict(cr)
                matched_claims.append(cd)
                bonus = 5.0 if cd["is_superseded"] else 25.0
                span_scores[cd["span_id"]] = max(span_scores.get(cd["span_id"], 0.0), bonus)

        # 2. Exact code mention search in `spans`
        for code in codes[:6]:
            s_rows = store.db.execute(
                """
                SELECT s.span_id, d.is_superseded
                FROM spans s
                JOIN documents d ON d.doc_id = s.doc_id
                WHERE s.verbatim_masked LIKE ? OR s.section_path LIKE ?
                LIMIT 25
                """,
                (f"%{code}%", f"%{code}%"),
            ).fetchall()
            for sr in s_rows:
                if sr["is_superseded"] and not include_superseded:
                    continue
                score = 4.0 if sr["is_superseded"] else 20.0
                span_scores[sr["span_id"]] = max(span_scores.get(sr["span_id"], 0.0), score)

        # 3. FTS5 BM25 lexical retrieval across all spans, by three sets of words of the same query
        terms = _search_terms(q)
        searches = dict.fromkeys(filter(None, [_fts_match_expression(q), " OR ".join(terms), " OR ".join(_rarest(store, terms))]))
        superseded: set[str] = set()
        merged: dict[str, float] = {}
        for expression in searches or [""]:
            scores = dict(span_scores)
            fts_rows = store.db.execute(
                """
                SELECT f.span_id, bm25(spans_fts) AS rank, d.is_superseded
                FROM spans_fts f
                JOIN documents d ON d.doc_id = f.doc_id
                WHERE spans_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (expression, max(top_k, 30) * 3),
            ).fetchall() if expression else []
            for idx, fr in enumerate(fts_rows):
                if fr["is_superseded"]:
                    superseded.add(fr["span_id"])
                    if not include_superseded:
                        continue
                fts_score = max(1.0, 12.0 - idx * 0.4) * (0.35 if fr["is_superseded"] else 1.0)
                scores[fr["span_id"]] = scores.get(fr["span_id"], 0.0) + fts_score
            for place, sid in enumerate(sorted(scores, key=lambda x: -scores[x])[:max(top_k, 30)], 1):
                merged[sid] = merged.get(sid, 0.0) + 1.0 / (MERGE_RANK + place)
        superseded_hits = len(superseded)

        ranked_ids = sorted(merged, key=lambda x: -merged[x])[:top_k]
        spans_out: list[dict] = []
        if ranked_ids:
            ph_s = ",".join("?" for _ in ranked_ids)
            raw_spans = {
                r["span_id"]: dict(r)
                for r in store.db.execute(
                    f"""
                    SELECT s.*, d.filename, d.doc_type, d.revision_label, d.is_superseded, d.read_at
                    FROM spans s
                    JOIN documents d ON d.doc_id = s.doc_id
                    WHERE s.span_id IN ({ph_s})
                    """,
                    tuple(ranked_ids),
                ).fetchall()
            }
            for sid in ranked_ids:
                if sid in raw_spans:
                    item = raw_spans[sid]
                    item["bbox"] = json.loads(item["bbox_json"]) if item.get("bbox_json") else None
                    item["score"] = round(merged[sid], 3)
                    spans_out.append(item)

    xrefs_out: list[dict] = []
    if follow_waivers and (ranked_ids or codes or entity_keys):
        xrefs_out = follow_waivers_and_xrefs(store, [*ranked_ids, *codes, *entity_keys])

    return {
        "spans": spans_out,
        "claims": matched_claims,
        "xrefs": xrefs_out,
        "superseded_hits": superseded_hits,
    }


def with_text_around(store: EpistemicStore, spans: list[dict], *, budget_chars: int, skip: set[str]) -> list[dict]:
    """`spans` in their order, each prose one between the span before and the one after it in its document.

    A PDF block is often half a sentence: the rest is in the next one. Rows of a table stay alone, and outside PDFs
    so does what belongs to another section. The added spans are citable like the others and never those in `skip`;
    one that would take the whole text past `budget_chars` is left out."""
    left = budget_chars - sum(len(sp["verbatim_masked"]) for sp in spans)
    seen = {sp["span_id"] for sp in spans} | set(skip)
    before: dict[str, dict] = {}
    after: dict[str, dict] = {}
    for sp in spans:
        if sp.get("span_kind") != "prose" or sp.get("table_id"):
            continue
        for side, compare, order in ((before, "<", "DESC"), (after, ">", "ASC")):
            with store._lock:
                row = store.db.execute(
                    f"""
                    SELECT s.*, d.filename, d.doc_type, d.revision_label, d.is_superseded, d.read_at
                    FROM spans s JOIN documents d ON d.doc_id = s.doc_id
                    WHERE s.doc_id = ? AND s.rowid {compare} (SELECT rowid FROM spans WHERE span_id = ?)
                    ORDER BY s.rowid {order} LIMIT 1
                    """,
                    (sp["doc_id"], sp["span_id"]),
                ).fetchone()
            if (row is None or row["span_id"] in seen or row["span_kind"] != "prose" or row["table_id"]
                    or len(row["verbatim_masked"]) > left):
                continue
            if row["doc_type"] != "pdf" and row["section_path"] != sp["section_path"]:
                continue        # another section is another requirement; in a PDF the section is only a guess
            side[sp["span_id"]] = dict(row)
            seen.add(row["span_id"])
            left -= len(row["verbatim_masked"])
    return [x for sp in spans for x in (before.get(sp["span_id"]), sp, after.get(sp["span_id"])) if x is not None]


def whole_documents_for(store: EpistemicStore, claims: list[str], budget_chars: int) -> list[dict]:
    """Every active span, in reading order, of the documents a draft is about, when they fit in `budget_chars`.

    The documents are chosen once for the whole draft: a sentence that shares no word with its source (another
    language, a paraphrase) still gets the right document from the sentences around it."""
    if budget_chars <= 0:
        return []
    votes: dict[str, float] = {}
    for claim in claims:
        for rank, sp in enumerate(lookup_entity(store, claim, follow_waivers=False, top_k=6)["spans"], 1):
            votes[sp["doc_id"]] = votes.get(sp["doc_id"], 0.0) + 1.0 / rank
    best = max(votes.values(), default=0.0)
    chosen: list[dict] = []
    for doc_id in sorted(votes, key=lambda d: (-votes[d], d)):
        if votes[doc_id] < best / 3:
            break
        with store._lock:
            rows = [dict(r) for r in store.db.execute(
                """
                SELECT s.*, d.filename, d.doc_type, d.revision_label, d.is_superseded, d.read_at
                FROM spans s JOIN documents d ON d.doc_id = s.doc_id
                WHERE s.doc_id = ? AND d.is_superseded = 0
                ORDER BY COALESCE(s.page_num, 0), s.rowid
                """,
                (doc_id,),
            ).fetchall()]
        size = sum(len(r["verbatim_masked"]) + EVIDENCE_LABEL_CHARS for r in rows)
        if size <= budget_chars:
            chosen += rows
            budget_chars -= size
    return chosen


def verify_absence_against_coverage(store: EpistemicStore, search_query: str) -> dict:
    """Verify whether an apparent absence of evidence is genuine or masked by coverage gaps."""
    res = lookup_entity(store, search_query, include_superseded=False, top_k=5)
    with store._lock:
        open_gaps = [
            dict(r)
            for r in store.db.execute(
                """
                SELECT cg.*, d.filename
                FROM coverage_gaps cg
                JOIN documents d ON d.doc_id = cg.doc_id
                WHERE cg.resolved_by_ocr = 0 AND d.is_superseded = 0
                ORDER BY cg.gap_id
                """
            ).fetchall()
        ]

    if res["spans"]:
        return {
            "status": "EVIDENCE_FOUND",
            "matched_spans": [s["span_id"] for s in res["spans"]],
            "open_coverage_gaps": open_gaps,
        }
    if open_gaps:
        return {
            "status": "COVERAGE_UNKNOWN",
            "matched_spans": [],
            "open_coverage_gaps": open_gaps,
            "reason": (
                f"No text match found, but {len(open_gaps)} unread coverage gap(s) exist "
                "(unreadable files, scanned pages, diagrams, or truncated rows)."
            ),
        }
    return {
        "status": "CONFIRMED_ABSENT_IN_CORPUS",
        "matched_spans": [],
        "open_coverage_gaps": [],
    }


# ---------- Split-Pane Inspector Helpers & Verified Ask Context ----------

def inspect_span(store: EpistemicStore, span_id: str) -> dict | None:
    """Fetch complete provenance, document metadata, coordinates, and table context for `[S#]`/`[T#:r#]`/`[F#]`."""
    sid = (span_id or "").strip()
    with store._lock:
        row = store.db.execute(
            """
            SELECT s.*, d.filename, d.doc_type, d.page_count, d.revision_rank,
                   d.revision_label, d.is_superseded, d.source_kind
            FROM spans s
            JOIN documents d ON d.doc_id = s.doc_id
            WHERE UPPER(s.span_id) = UPPER(?)
            """,
            (sid,),
        ).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["bbox"] = json.loads(out["bbox_json"]) if out.get("bbox_json") else None
    out["is_superseded"] = bool(out["is_superseded"])
    out["currency"] = check_revision_currency(store, out["doc_id"])
    out["xrefs"] = follow_waivers_and_xrefs(store, [out["span_id"]])
    if out.get("table_id"):
        out["table_window"] = inspect_table_window(
            store, out["table_id"], focus_row=out.get("row_index"), radius=20
        )
    return out


def inspect_table_window(
    store: EpistemicStore,
    table_id: str,
    *,
    focus_row: int | None = None,
    radius: int = 25,
) -> dict | None:
    """Fetch a window of rows around `focus_row` from a materialized SQL table for the UI grid inspector."""
    tid = (table_id or "").strip().upper()
    with store._lock:
        meta = store.db.execute(
            """
            SELECT tm.*, d.filename, d.revision_label, d.is_superseded AS doc_superseded
            FROM tables_meta tm
            JOIN documents d ON d.doc_id = tm.doc_id
            WHERE UPPER(tm.table_id) = ?
            """,
            (tid,),
        ).fetchone()
    if meta is None:
        return None
    sql_tbl = meta["sql_table_name"]
    if not re.fullmatch(r"tbl_t\d+", sql_tbl):
        return None

    cols = json.loads(meta["columns_json"] or "[]")
    center = max(1, int(focus_row or 1))
    rad = max(5, min(int(radius), 200))
    lo = max(1, center - rad)
    hi = center + rad

    res = query_table_sql(
        store,
        f'SELECT * FROM "{sql_tbl}" WHERE _row_index BETWEEN ? AND ? ORDER BY _row_index',
        (lo, hi),
        max_rows=rad * 2 + 5,
    )
    return {
        "table_id": meta["table_id"],
        "doc_id": meta["doc_id"],
        "filename": meta["filename"],
        "title": meta["title"],
        "sheet_or_section": meta["sheet_or_section"],
        "page_num": meta["page_num"],
        "revision_label": meta["revision_label"],
        "is_superseded": bool(meta["is_superseded"] or meta["doc_superseded"]),
        "total_rows": meta["total_rows"],
        "loaded_rows": meta["loaded_rows"],
        "focus_row": focus_row,
        "columns": cols,
        "rows": res["rows"],
    }


def _spans_of_search(store: EpistemicStore, filename: str | None, words: str, top_k: int) -> list[dict]:
    """Best spans for `words`, only from `filename` when given (compared loosely: uploads are renamed on disk)."""
    if filename is None:
        return lookup_entity(store, words, follow_waivers=False, top_k=top_k)["spans"]
    wanted = _loose_name(filename)
    spans = lookup_entity(store, words, follow_waivers=False, top_k=top_k * 20)["spans"]
    return [sp for sp in spans if _loose_name(sp["filename"]) == wanted][:top_k]


def _loose_name(filename: str) -> str:
    return re.sub(r"[\W_]+", " ", Path(filename).name.lower()).strip()


def build_verified_context(
    store: EpistemicStore,
    question: str,
    *,
    budget_chars: int = 14_000,
    top_k: int = 14,
    searches: Sequence[tuple[str | None, str]] = (),
) -> dict:
    """Build a citation-grounded context block + coverage receipt + span metadata map for Verified Ask.

    `searches`: extra (file name or None, words) lookups from `ricerca_mirata`; their spans alternate with the ones
    found with the words of the question, so that every document the question is about can be cited."""
    summary = store.summary()
    retrieved = lookup_entity(store, question, include_superseded=True, follow_waivers=True, top_k=top_k)
    if searches:
        found = [_spans_of_search(store, name, words, top_k) for name, words in searches]
        by_id = {sp["span_id"]: sp for spans in [*found, retrieved["spans"]] for sp in spans}
        order = alterna([[sp["span_id"] for sp in spans] for spans in found],
                        [sp["span_id"] for sp in retrieved["spans"]])
        retrieved["spans"] = [by_id[sid] for sid in order[:top_k]]
    tables = list_tables_schema(store, include_superseded=False)

    with store._lock:
        open_gaps = [
            dict(r)
            for r in store.db.execute(
                """
                SELECT cg.gap_id, cg.doc_id, cg.page_num, cg.gap_type, cg.detail, d.filename
                FROM coverage_gaps cg
                JOIN documents d ON d.doc_id = cg.doc_id
                WHERE cg.resolved_by_ocr = 0 AND d.is_superseded = 0
                ORDER BY cg.gap_id LIMIT 20
                """
            ).fetchall()
        ]
        # Fallback when question has no lexical hit (e.g. "Summarize this project"): include leading active spans
        fallback_spans: list[dict] = []
        if not retrieved["spans"]:
            fallback_spans = [
                dict(r)
                for r in store.db.execute(
                    """
                    SELECT s.*, d.filename, d.doc_type, d.revision_label, d.is_superseded
                    FROM spans s
                    JOIN documents d ON d.doc_id = s.doc_id
                    WHERE d.is_superseded = 0
                    ORDER BY s.rowid LIMIT 12
                    """
                ).fetchall()
            ]

    spans_to_render = retrieved["spans"] or fallback_spans
    span_map: dict[str, dict] = {}
    blocks: list[str] = []
    used_chars = 0

    if tables:
        tbl_lines = ["### Compiled SQL Tables in Project"]
        for t in tables[:12]:
            col_list = ", ".join(c["label"] for c in t["columns"][:10])
            tbl_lines.append(
                f"- [{t['table_id']}] {t['filename']} ({t['sheet_or_section'] or t['title']}): "
                f"{t['loaded_rows']} rows · columns: {col_list}"
            )
        tbl_block = "\n".join(tbl_lines)
        blocks.append(tbl_block)
        used_chars += len(tbl_block)

    blocks.append("### Compiled Evidence Spans (cite exact bracketed IDs like [S1], [T1:r2], [F1])")
    for sp in spans_to_render:
        sid = sp["span_id"]
        sup_tag = " [SUPERSEDED REVISION]" if sp.get("is_superseded") else ""
        rev_tag = f" ({sp['revision_label']})" if sp.get("revision_label") else ""
        page_tag = f" · p.{sp['page_num']}" if sp.get("page_num") else ""
        sec_tag = f" · {sp['section_path']}" if sp.get("section_path") else ""
        entry = f"[{sid}]{sup_tag} ({sp['filename']}{rev_tag}{sec_tag}{page_tag})\n{sp['verbatim_masked']}"
        if used_chars + len(entry) > budget_chars and len(span_map) >= 3:
            break
        blocks.append(entry)
        used_chars += len(entry)
        span_map[sid] = {
            "span_id": sid,
            "doc_id": sp["doc_id"],
            "filename": sp["filename"],
            "section_path": sp.get("section_path") or "",
            "page_num": sp.get("page_num"),
            "table_id": sp.get("table_id"),
            "row_index": sp.get("row_index"),
            "is_superseded": bool(sp.get("is_superseded")),
        }

    # Append 1-hop joined waivers / exceptions not already in `span_map`
    waiver_lines: list[str] = []
    for xr in retrieved["xrefs"]:
        lsid = xr["linked_span_id"]
        if lsid in span_map and xr["edge_type"] != "waives":
            continue
        line = (
            f"- ({xr['edge_type'].upper()}: {xr['src_span_id']} -> {xr['dst_target']}) "
            f"[{lsid}] ({xr['linked_filename']} · {xr['linked_section']}): {xr['linked_verbatim'][:420]}"
        )
        if used_chars + len(line) > budget_chars:
            break
        waiver_lines.append(line)
        used_chars += len(line)
        if lsid not in span_map:
            span_map[lsid] = {
                "span_id": lsid,
                "doc_id": "",
                "filename": xr["linked_filename"],
                "section_path": xr["linked_section"],
                "page_num": xr["linked_page"],
                "is_superseded": xr["linked_is_superseded"],
            }
    if waiver_lines:
        blocks.append("### Linked Waivers, Revisions & Multi-Hop Evidence\n" + "\n".join(waiver_lines))

    if open_gaps:
        gap_lines = [f"- {g['detail']}" for g in open_gaps[:8]]
        blocks.append("### Coverage Gaps (do NOT claim absence on unread sections)\n" + "\n".join(gap_lines))

    coverage_receipt = {
        "documents_active": summary["active_documents"],
        "documents_superseded": summary["superseded_documents"],
        "tables_available": summary["tables"],
        "materialized_rows": summary["materialized_rows"],
        "spans_retrieved": len(span_map),
        "waivers_joined": sum(1 for x in retrieved["xrefs"] if x["edge_type"] == "waives"),
        "unresolved_gaps": open_gaps,
    }
    return {
        "context_text": "\n\n".join(blocks),
        "span_map": span_map,
        "coverage_receipt": coverage_receipt,
    }
