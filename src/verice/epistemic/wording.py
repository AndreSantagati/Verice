"""Decide in code whether a claim says the same thing as its source, or abstain.

Matching numbers are not proof: «logs are deleted after 90 days» and «logs are retained for 90 days» share the
code and the value but not the meaning. A claim is therefore approved without a model only when nothing in it is
left unread:

- prose: a sentence of the source has the same words in the same order, apart from articles and equivalent
  quantities (`24 hours` == `1 day`);
- table row: the claim names at most one column, states that column's value, and every other word comes from the row.

In any other case the answer is `False`, which means «not decided here», never «wrong».

Pure Python 3.11+ stdlib. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

import re

from . import schema as S

# Words that can be added or dropped without changing what a sentence states. Keep this list minimal: negations,
# modals (must/may), comparators (within/after/at least), frequencies and qualifiers must never enter it.
_NEUTRAL = frozenset(
    "the a an is are be of has il lo la i gli le l un uno una di del dello della dei degli delle d e sono ha pari".split()
)
# Dropped only in front of a code: «Control CT-01» is «CT-01», but «access control» is not «access».
_CODE_TITLES = frozenset("control controls controllo controlli".split())
# "e" is both «è» and «and» once accents are folded.
_STATUS = frozenset(
    "enabled disabled active inactive yes no compliant attivo attiva inattivo inattiva disattivo disattiva "
    "abilitato abilitata disabilitato disabilitata conforme si".split()
)
_RE_WORD = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*")
_RE_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_RE_EXCEPTION = re.compile(
    r"(?i)\b(?:except\w*|unless|exclud\w*|waive\w*|exempt\w*|however|only|eccezion\w*|eccett\w*|salvo|tranne|"
    r"esclus\w*|esent\w*|derog\w*|tuttavia|solo|soltanto)\b"
)
_CODE = re.compile(r"[a-z]{2,8}[-_]\d[\w.-]*")
# A single letter that is a name, not an article or a unit: «Annex A», «Class: E», «point 2 d)». Not «A log is kept»,
# nor «24 H» or «(within 2 d)».
_RE_LETTER = re.compile(
    r"(?<![\w'’.])(?:(?<!\d )([A-Z])(?![\w'’])|([a-z])(?=\)))"
)


def _mark_letters(text: str) -> str:
    def mark(m: re.Match) -> str:
        before = text[: m.start()].rstrip()
        if m[1] and (not before or before[-1] in ".!?;") and re.match(r"\s+[a-zà-ÿ]", text[m.end():]):
            return m[0]                             # the first word of a sentence
        if m[2] and before.count("(") > before.count(")") and before[-1:].isdigit():
            return m[0]
        return f"letter-{m[0].lower()}"
    return _RE_LETTER.sub(mark, text)


def canonical_tokens(text: str) -> list[str]:
    """Words in order, with neutral words dropped and each quantity replaced by its canonical value."""
    low = _mark_letters(text or "").lower()
    quantities = sorted(S.extract_canonical_quantities(low), key=lambda q: -len(q["raw"]))
    marks: list[str] = []
    for q in quantities:
        value = q.get("freq") or q.get("iso") or f"{q['num']:g}"
        pos = low.find(q["raw"])
        if pos < 0:
            continue
        low = f"{low[:pos]} \ue000{chr(0xE100 + len(marks))} {low[pos + len(q['raw']):]}"
        marks.append(f"<{q['unit']}={value}>")

    out: list[str] = []
    for i, part in enumerate(re.split(r"\ue000(.)", low)):
        if i % 2:
            out.append(marks[ord(part) - 0xE100])
            continue
        for m in _RE_WORD.finditer(S.ascii_fold(part)):
            word = m.group(0)
            # Column names use underscores; codes keep one canonical spelling.
            pieces = [word.replace("_", "-")] if _CODE.fullmatch(word) else word.split("_")
            out.extend(p for p in pieces if p not in _NEUTRAL)
    return [
        w for i, w in enumerate(out)
        if not (w in _CODE_TITLES and i + 1 < len(out) and _CODE.fullmatch(out[i + 1]))
    ]


def _find(needle: list[str], hay: list[str], start: int = 0) -> int:
    if not needle:
        return -1
    return next((i for i in range(start, len(hay) - len(needle) + 1) if hay[i : i + len(needle)] == needle), -1)


def parse_row(text: str) -> list[tuple[str, str]]:
    """Cells of a `Label: value | Label: value` row; empty when the text is not a row."""
    parts = [p.strip() for p in (text or "").split(" | ")]
    if len(parts) < 2 or not all(":" in p for p in parts):
        return []
    return [(p.split(":", 1)[0].strip(), p.split(":", 1)[1].strip()) for p in parts]


def _is_quantity(token: str) -> bool:
    return token.startswith("<")


def same_wording(claim: str, source: str) -> bool:
    """True when a whole sentence of `source` states exactly what `claim` states."""
    wanted = canonical_tokens(claim)
    if len(wanted) < 3:
        return False
    sentences = [s for s in _RE_SENTENCE.split(source or "") if s.strip()]
    if not any(canonical_tokens(s) == wanted for s in sentences):
        return False
    # The matching sentence may be limited by the one next to it.
    others = " ".join(s for s in sentences if canonical_tokens(s) != wanted)
    return not _RE_EXCEPTION.search(others)


def row_states(claim: str, row: str) -> bool:
    """True when the table row states exactly what `claim` states."""
    cells = [(canonical_tokens(lab), canonical_tokens(val)) for lab, val in parse_row(row)]
    if not cells:
        return False

    claim_cells = parse_row(claim)
    if claim_cells:  # a table row of the draft: every cell must be in the source row under the same column
        wanted = [(canonical_tokens(lab), canonical_tokens(val)) for lab, val in claim_cells]
        return len(wanted) >= 2 and all(w in cells for w in wanted)

    words = canonical_tokens(claim)
    codes = {w for w in words if _CODE.fullmatch(w)}
    key = next((c for c in cells if c[1] and set(c[1]) & codes), None)
    if key is None:
        return False
    read = [False] * len(words)

    def mark(tokens: list[str], start: int = 0) -> int:
        pos = _find(tokens, words, start)
        if pos >= 0:
            read[pos : pos + len(tokens)] = [True] * len(tokens)
        return pos

    mark(key[1])
    for tok in key[0]:  # «Asset AST-01» when the column is `Asset_ID`
        mark([tok])
    others = [c for c in cells if c is not key]
    named = [c for c in others if _find(c[0], words) >= 0]
    if len(named) > 1:
        return False  # which value belongs to which column is no longer certain
    if named:
        label, value = named[0]
        pos = mark(label)
        if mark(value, pos + len(label)) < 0:
            return False
    stated = bool(named)
    for cell in others:
        if named and cell is named[0]:
            continue
        # With a named column, a value from another column is acceptable only as plain text (the row's title).
        typed = any(_is_quantity(t) or t in _STATUS for t in cell[1])
        if named and typed:
            continue
        if mark(cell[1]) >= 0 and typed:
            stated = True
    return stated and all(read)


# Only for `unread_share`, which decides whether two texts are about the same thing and never approves anything.
_FUNCTION_WORDS = frozenset(
    "in on at to for from by and or as in nel nella nei nelle al allo alla ai alle dal dalla da per con su sul sulla "
    "si che risulta risultano".split()
)


# They introduce a duty or its value and never say what it is about: «CT-01 requires…», «the interval is…».
_FRAME_WORDS = frozenset(
    "require requires required requiring must shall should provides prescribes establishes sets states deadline interval "
    "period frequency duration limit term "
    "richiede richiedono prevede prevedono deve devono stabilisce impone dispone scadenza intervallo periodo frequenza "
    "durata limite termine".split()
)


def names_row(claim: str, row: str) -> bool:
    """True when the claim contains the whole first cell of the row, i.e. it is about that row."""
    cells = parse_row(row)
    return bool(cells) and _find(canonical_tokens(cells[0][1]), canonical_tokens(claim)) >= 0


def named_cell(claim: str, row: str) -> str:
    """Value of the only column (first one excluded) that the claim names; empty if none or more than one."""
    words = canonical_tokens(claim)
    named = [val for lab, val in parse_row(row)[1:] if _find(canonical_tokens(lab), words) >= 0]
    return named[0] if len(named) == 1 else ""


def unread_share(claim: str, source: str) -> float:
    """Share of the claim's words that the source never uses.

    Codes, function words, the words that only introduce a duty and the values under comparison (quantities,
    statuses) are not counted."""
    words = [
        w for w in canonical_tokens(claim)
        if not _is_quantity(w) and not _CODE.fullmatch(w) and w not in _STATUS
        and w not in _FUNCTION_WORDS and w not in _FRAME_WORDS
    ]
    if not words:
        return 0.0
    known = [w for w in canonical_tokens(source) if not _is_quantity(w)]

    def is_known(w: str) -> bool:
        stem = w if len(w) <= 4 else w[: max(4, len(w) - 2)]
        return any(k == w or (len(w) > 4 and k.startswith(stem)) for k in known)

    return sum(not is_known(w) for w in words) / len(words)
