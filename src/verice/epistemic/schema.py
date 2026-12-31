"""Relational schema and canonical value/revision helpers for Verice's Epistemic SQLite Store.

Pure Python 3.11+ stdlib. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

from datetime import date
import re
import unicodedata

SCHEMA_VERSION = 3
MAX_MATERIALIZED_TABLE_ROWS = 50_000
MAX_TABLE_COLUMNS = 64

DDL = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'upload',
    source_path TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL,
    mtime REAL,
    doc_type TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    revision_rank INTEGER NOT NULL DEFAULT 0,
    revision_label TEXT NOT NULL DEFAULT '',
    family_key TEXT NOT NULL DEFAULT '',
    is_superseded INTEGER NOT NULL DEFAULT 0,
    tier1_status TEXT NOT NULL DEFAULT 'pending',
    meta_json TEXT NOT NULL DEFAULT '{}',
    read_at TEXT NOT NULL DEFAULT ''   -- when this content was read; compared with human_ledger.created_at
);
CREATE INDEX IF NOT EXISTS idx_documents_family ON documents(family_key, revision_rank);

CREATE TABLE IF NOT EXISTS spans (
    span_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    span_kind TEXT NOT NULL DEFAULT 'prose',
    section_path TEXT NOT NULL DEFAULT '',
    page_num INTEGER,
    bbox_json TEXT,
    table_id TEXT,
    row_index INTEGER,
    char_start INTEGER,
    char_end INTEGER,
    verbatim_masked TEXT NOT NULL,
    sha256_masked TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spans_doc_page ON spans(doc_id, page_num);
CREATE INDEX IF NOT EXISTS idx_spans_table_row ON spans(table_id, row_index);

CREATE VIRTUAL TABLE IF NOT EXISTS spans_fts USING fts5(
    span_id UNINDEXED,
    doc_id UNINDEXED,
    section_path,
    verbatim_masked
);

CREATE TABLE IF NOT EXISTS tables_meta (
    table_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    sql_table_name TEXT NOT NULL UNIQUE,
    sheet_or_section TEXT NOT NULL DEFAULT '',
    page_num INTEGER,
    title TEXT NOT NULL DEFAULT '',
    columns_json TEXT NOT NULL,
    total_rows INTEGER NOT NULL,
    loaded_rows INTEGER NOT NULL,
    is_superseded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tables_doc ON tables_meta(doc_id);

CREATE TABLE IF NOT EXISTS claims (
    claim_id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    span_id TEXT NOT NULL REFERENCES spans(span_id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('observed_table', 'observed_scan', 'extracted_slm')),
    entity_key TEXT NOT NULL,
    attribute TEXT NOT NULL,
    value_raw TEXT NOT NULL,
    value_num REAL,
    value_unit_canon TEXT,
    polarity TEXT NOT NULL DEFAULT 'affirmative',
    scope_filter TEXT NOT NULL DEFAULT '',
    is_superseded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_claims_entity ON claims(entity_key, attribute);
CREATE INDEX IF NOT EXISTS idx_claims_doc ON claims(doc_id);
CREATE INDEX IF NOT EXISTS idx_claims_span ON claims(span_id);

CREATE TABLE IF NOT EXISTS xrefs (
    xref_id INTEGER PRIMARY KEY AUTOINCREMENT,
    src_span_id TEXT NOT NULL REFERENCES spans(span_id) ON DELETE CASCADE,
    dst_target TEXT NOT NULL,
    dst_span_id TEXT,
    edge_type TEXT NOT NULL CHECK (
        edge_type IN ('refers_to', 'waives', 'supersedes', 'exposes_service', 'amplifies_risk')
    ),
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_xrefs_src ON xrefs(src_span_id);
CREATE INDEX IF NOT EXISTS idx_xrefs_dst_target ON xrefs(dst_target);
CREATE INDEX IF NOT EXISTS idx_xrefs_dst_span ON xrefs(dst_span_id);

CREATE TABLE IF NOT EXISTS coverage_gaps (
    gap_id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    page_num INTEGER,
    gap_type TEXT NOT NULL CHECK (
        gap_type IN ('scanned_page_unocred', 'image_diagram', 'truncated_rows', 'encrypted_locked',
                     'unreadable_file')
    ),
    detail TEXT NOT NULL,
    resolved_by_ocr INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_coverage_doc ON coverage_gaps(doc_id, resolved_by_ocr);

CREATE TABLE IF NOT EXISTS human_ledger (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    claim_preview TEXT NOT NULL DEFAULT '',
    span_id TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL CHECK (
        action IN ('confirm_conflict', 'dismiss_false_positive', 'pin_equivalence')
    ),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

# ---------- Revision & Document Family Detection ----------

_RE_REV_TOKEN = re.compile(
    r"(?i)(?:^|[\s._(-])(?:rev(?:isione|ision)?\.?\s*|ver(?:sione|sion)?\.?\s*|v)(\d+)(?:\.(\d+))?(?:$|[\s._)-])"
)
_RE_DATE_IN_NAME = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])?(?!\d)")
_RE_SUPERSEDED_MARKER = re.compile(r"(?i)\b(?:obsolet[oaie]?|superseded|deprecated|draft|bozza|old|archivio|storico)\b")
_RE_STRIP_REV_SUFFIX = re.compile(
    r"(?i)(?:[\s._-]*(?:rev(?:isione|ision)?\.?\s*\d+(?:\.\d+)?|ver(?:sione|sion)?\.?\s*\d+(?:\.\d+)?|"
    r"v\d+(?:\.\d+)?|20\d{2}[-_.]?(?:0[1-9]|1[0-2])(?:[-_.]?(?:0[1-9]|[12]\d|3[01]))?|"
    r"finale|final|draft|bozza|old|obsolet[oa]|superseded))+$"
)


def ascii_fold(text: str) -> str:
    return unicodedata.normalize("NFD", text or "").encode("ascii", "ignore").decode("ascii")


def normalize_entity_key(raw: str) -> str:
    """Normalize an entity code or subject label into a canonical lookup key."""
    s = (raw or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"[A-Za-z]{1,8}[-_.]\d[\w.-]*", s):
        return s.upper().replace("_", "-")
    folded = ascii_fold(s).lower()
    return re.sub(r"[^a-z0-9:/._-]+", "_", folded).strip("_")[:120]


def infer_revision_info(filename: str, head_text: str = "") -> tuple[str, int, str]:
    """Infer `(family_key, revision_rank, revision_label)` deterministically from filename & header.

    Higher `revision_rank` means newer revision within the same `family_key`: version first, then the full date.
    Versioned and date-only names get different families, because `policy_v2` and `policy_2026-01` cannot be ordered.
    Drafts and files marked as obsolete rank below every other revision, so they never hide the one in force.
    Documents without explicit revision markers get `revision_rank = 0` and unique family keys so
    distinct documents are never falsely marked superseded.
    """
    stem = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", (filename or "").strip())
    sample = f"{stem}\n{(head_text or '')[:600]}"

    major, minor = 0, 0
    label_parts: list[str] = []
    has_rev = False

    matches = list(_RE_REV_TOKEN.finditer(sample))
    if matches:
        # Prefer filename match if present, else first header match
        fn_matches = list(_RE_REV_TOKEN.finditer(stem))
        m = fn_matches[-1] if fn_matches else matches[0]
        major = int(m.group(1))
        minor = int(m.group(2) or 0)
        has_rev = True
        label_parts.append(f"v{major}.{minor}" if m.group(2) else f"Rev.{major}")

    date_score = 0
    dm = _RE_DATE_IN_NAME.search(stem) or _RE_DATE_IN_NAME.search((head_text or "")[:350])
    if dm:
        yr, mo, dy = int(dm.group(1)), int(dm.group(2)), int(dm.group(3) or 1)
        date_score = yr * 10000 + mo * 100 + dy
        if not has_rev:
            has_rev = True
            label_parts.append(f"{yr:04d}-{mo:02d}" + (f"-{dy:02d}" if dm.group(3) else ""))

    not_in_force = bool(_RE_SUPERSEDED_MARKER.search(re.sub(r"[_.]+", " ", stem)))
    versioned = bool(matches)
    base_family = _RE_STRIP_REV_SUFFIX.sub("", stem).strip()
    family_norm = re.sub(r"[^a-z0-9]+", "_", ascii_fold(base_family).lower()).strip("_")

    if not has_rev or not family_norm:
        unique_key = re.sub(r"[^a-z0-9]+", "_", ascii_fold(stem).lower()).strip("_")
        return f"single:{unique_key}", 0, ""

    # Digits: up to 5 for major, 3 for minor, 8 for the date (YYYYMMDD). Fits a signed 64-bit integer.
    rank = min(major, 99_999) * 10**11 + min(minor, 999) * 10**8 + date_score
    if not_in_force:
        rank = 1
    family = f"family:{family_norm}" + ("" if versioned else ":by_date")
    return family, max(rank, 1), " ".join(label_parts)


# ---------- Universal Canonical Value & Unit Normalization ----------

_TIME_TO_SECONDS: dict[str, float] = {
    "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0, "secondo": 1.0, "secondi": 1.0,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0, "minuto": 60.0, "minuti": 60.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0, "ora": 3600.0, "ore": 3600.0,
    "d": 86400.0, "day": 86400.0, "days": 86400.0, "gg": 86400.0, "giorno": 86400.0, "giorni": 86400.0,
    "w": 604800.0, "wk": 604800.0, "week": 604800.0, "weeks": 604800.0, "settimana": 604800.0, "settimane": 604800.0,
}
_TIME_TO_MONTHS: dict[str, float] = {
    "month": 1.0, "months": 1.0, "mese": 1.0, "mesi": 1.0,
    "quarter": 3.0, "quarters": 3.0, "trimestre": 3.0, "trimestri": 3.0,
    "year": 12.0, "years": 12.0, "yr": 12.0, "yrs": 12.0, "anno": 12.0, "anni": 12.0,
}
_BYTES_MULT: dict[str, float] = {
    "bit": 0.125, "bits": 0.125,
    "b": 1.0, "byte": 1.0, "bytes": 1.0,
    "kb": 1024.0, "kib": 1024.0,
    "mb": 1024.0 ** 2, "mib": 1024.0 ** 2,
    "gb": 1024.0 ** 3, "gib": 1024.0 ** 3,
    "tb": 1024.0 ** 4, "tib": 1024.0 ** 4,
}
# "m" alone is not here: «15m» is a time, «15 m» a length (see `_num_unit`).
_LENGTH_TO_METRES: dict[str, float] = {
    "mm": 0.001, "cm": 0.01, "mt": 1.0, "metre": 1.0, "metres": 1.0, "meter": 1.0, "meters": 1.0, "metro": 1.0, "metri": 1.0,
    "km": 1000.0,
}
_AREAS = frozenset({"mq", "m2", "m²", "sqm", "metro quadrato", "metri quadrati", "metri quadri", "square metres", "square meters"})
_VOLUMES = frozenset({"mc", "m3", "m³", "metro cubo", "metri cubi", "cubic metres", "cubic meters"})
_CURRENCIES: dict[str, str] = {
    "€": "CUR:EUR", "eur": "CUR:EUR", "euro": "CUR:EUR",
    "$": "CUR:USD", "usd": "CUR:USD",
    "£": "CUR:GBP", "gbp": "CUR:GBP",
}
_WORD_NUMBERS: dict[str, float] = {
    "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0, "six": 6.0, "seven": 7.0,
    "eight": 8.0, "nine": 9.0, "ten": 10.0, "twelve": 12.0, "fifteen": 15.0, "twenty": 20.0,
    "twenty-four": 24.0, "thirty": 30.0, "forty-eight": 48.0, "sixty": 60.0, "ninety": 90.0,
    "un": 1.0, "uno": 1.0, "una": 1.0, "due": 2.0, "tre": 3.0, "quattro": 4.0, "cinque": 5.0,
    "sei": 6.0, "sette": 7.0, "otto": 8.0, "nove": 9.0, "dieci": 10.0, "dodici": 12.0,
    "quindici": 15.0, "venti": 20.0, "ventiquattro": 24.0, "trenta": 30.0, "quarantotto": 48.0,
    "sessanta": 60.0, "novanta": 90.0,
}
_ALL_UNITS = sorted(
    {*_TIME_TO_SECONDS, *_TIME_TO_MONTHS, *_BYTES_MULT, *_LENGTH_TO_METRES, *_AREAS, *_VOLUMES, "eur", "euro", "usd", "gbp", "%",
     "char", "chars", "character", "characters", "carattere", "caratteri"},
    key=len,
    reverse=True,
)
_RE_PRE_CURRENCY = re.compile(r"([€$£])\s*(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)")
_RE_NUM_UNIT = re.compile(
    rf"(?<![A-Za-z0-9_.-])(\d{{1,3}}(?:[.,]\d{{3}})+|\d+(?:[.,]\d+)?)\s*(%|{'|'.join(re.escape(u) for u in _ALL_UNITS)})(?![A-Za-z0-9_²³])",
    re.IGNORECASE,
)
_RE_WORD_UNIT = re.compile(
    rf"\b({'|'.join(sorted((re.escape(k) for k in _WORD_NUMBERS), key=len, reverse=True))})"
    rf"(?:\s+|['’]\s?)({'|'.join(re.escape(u) for u in _ALL_UNITS if len(u) > 1)})\b",
    re.IGNORECASE,
)
# «cm 90», «mt. 10,00», «mq. 60»: the unit first, as Italian rules on buildings write it
_RE_PRE_LENGTH = re.compile(
    r"(?<![\w.,/'’])(m|mt|cm|mq)\.?\s+(\d+(?:[.,]\d+)?)(?![\w²³])(?!\s*(?:mt?|cm|mq|m²|metri)(?![\w]))"
)
_RE_HALF_HOUR = re.compile(r"(?i)\b(?:half\s+an\s+hour|mezz['’]?\s?ora)\b")
_RE_ISO_DATE = re.compile(r"(?<![0-9-])(20\d{2}|19\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![0-9-])")
_RE_DMY_DATE = re.compile(r"(?<![0-9/.-])(0?[1-9]|[12]\d|3[01])[/.](0?[1-9]|1[0-2])[/.](20\d{2}|19\d{2})(?![0-9/.-])")

_FREQ_PATTERNS: dict[str, str] = {
    "FREQ:CONTINUOUS": r"continu(?:ous|ously|a|o|ativa|ativo)",
    "FREQ:HOURLY": r"hourly|ogni\s+ora|orari[ao]",
    "FREQ:DAILY": r"daily|quotidian[ao]|giornalier[ao]",
    "FREQ:WEEKLY": r"weekly|settimanal[ei]",
    "FREQ:MONTHLY": r"monthly|mensil[ei]",
    "FREQ:QUARTERLY": r"quarterly|trimestral[ei]",
    "FREQ:SEMIANNUAL": r"semiannual(?:ly)?|half[- ]yearly|bi[- ]annual|semestral[ei]",
    "FREQ:ANNUAL": r"annual(?:ly)?|yearly|annual[ei]",
}


def parse_number(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    if "." in s and "," in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", s) else s.replace(",", ".")
    elif "." in s and re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def _unit_to_canonical(num: float, unit_raw: str) -> tuple[float, str] | None:
    u = unit_raw.strip().lower()
    if u == "%":
        return round(num, 6), "RATIO:PCT"
    if u in _CURRENCIES:
        return round(num, 4), _CURRENCIES[u]
    if u in _TIME_TO_SECONDS:
        return round(num * _TIME_TO_SECONDS[u], 4), "TIME:SEC"
    if u in _TIME_TO_MONTHS:
        return round(num * _TIME_TO_MONTHS[u], 4), "TIME:MONTH"
    if u in _BYTES_MULT:
        return round(num * _BYTES_MULT[u], 4), "SIZE:BYTE"
    if u in _LENGTH_TO_METRES:
        return round(num * _LENGTH_TO_METRES[u], 6), "LEN:METRE"
    if u in _AREAS:
        return round(num, 4), "AREA:M2"
    if u in _VOLUMES:
        return round(num, 4), "VOL:M3"
    if u in {"char", "chars", "character", "characters", "carattere", "caratteri"}:
        return round(num, 4), "LEN:CHAR"
    return None


def _num_unit(m: re.Match, text: str) -> str | None:
    """The unit of a number, or None when the letter after it is only a letter («point 2 d)»)."""
    unit = m.group(2).lower()
    if len(unit) == 1 and unit.isalpha() and text.startswith(")", m.end()):
        before = text[: m.start()]
        if before.count("(") <= before.count(")"):
            return None
    if unit == "m" and (m.group(0)[len(m.group(1))].isspace() or not m.group(1).isdigit()):
        return "metre"
    return unit


def extract_canonical_quantities(text: str) -> list[dict]:
    """Extract canonicalized typed quantities (units, currencies, percentages, dates, frequencies)."""
    t = text or ""
    items: list[dict] = []

    for m in _RE_ISO_DATE.finditer(t):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            items.append({"unit": "DATE:ISO", "num": float(d.toordinal()), "iso": d.isoformat(), "raw": m.group(0)})
        except ValueError:
            pass

    for m in _RE_DMY_DATE.finditer(t):
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            items.append({"unit": "DATE:ISO", "num": float(d.toordinal()), "iso": d.isoformat(), "raw": m.group(0)})
        except ValueError:
            pass

    for m in _RE_PRE_CURRENCY.finditer(t):
        val = parse_number(m.group(2))
        if val is not None:
            items.append({"unit": _CURRENCIES[m.group(1)], "num": round(val, 4), "raw": m.group(0)})

    for m in _RE_NUM_UNIT.finditer(t):
        val, unit = parse_number(m.group(1)), _num_unit(m, t)
        if val is None or unit is None:
            continue
        conv = _unit_to_canonical(val, unit)
        if conv is not None:
            items.append({"unit": conv[1], "num": conv[0], "raw": m.group(0)})

    for m in _RE_PRE_LENGTH.finditer(t):
        val = parse_number(m.group(2))
        conv = None if val is None else _unit_to_canonical(val, "metre" if m.group(1) == "m" else m.group(1))
        if conv is not None:
            items.append({"unit": conv[1], "num": conv[0], "raw": m.group(0)})

    for m in _RE_WORD_UNIT.finditer(t):
        val = _WORD_NUMBERS.get(m.group(1).lower())
        if val is None:
            continue
        conv = _unit_to_canonical(val, m.group(2))
        if conv is not None:
            items.append({"unit": conv[1], "num": conv[0], "raw": m.group(0)})

    for m in _RE_HALF_HOUR.finditer(t):
        items.append({"unit": "TIME:SEC", "num": 1800.0, "raw": m.group(0)})

    folded = ascii_fold(t).lower()
    for canon_freq, pat in _FREQ_PATTERNS.items():
        fm = re.search(rf"\b(?:{pat})\b", folded)
        if fm:
            items.append({"unit": "FREQ", "num": None, "freq": canon_freq, "raw": fm.group(0)})

    return items


def primary_canonical_value(text: str) -> tuple[float | None, str | None]:
    """Return `(value_num, value_unit_canon)` for a single cell or atomic value string."""
    qs = extract_canonical_quantities(text)
    if qs:
        first = qs[0]
        if first["unit"] == "FREQ":
            return None, first["freq"]
        if first["unit"] == "DATE:ISO":
            return first["num"], f"DATE:{first['iso']}"
        return first["num"], first["unit"]
    num = parse_number(text)
    if num is not None and re.fullmatch(r"\s*[-+]?(?:\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*", text or ""):
        return num, "NUM:SCALAR"
    return None, None
