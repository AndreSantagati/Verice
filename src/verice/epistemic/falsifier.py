"""Prosecutor → Adversarial Defender → Deterministic Invariant Judge Falsification Engine.

Domain-agnostic 3-stage verification loop over `epistemic.sqlite`:
1. **Human Epistemic Ledger:** Applies persistent analyst judgments (`confirm_conflict`,
   `dismiss_false_positive`, `pin_equivalence`) by `(claim, evidence_span)` fingerprint, to that source only.
2. **Universal Invariant Judge (0 LLM calls):** Flags values that differ after canonical unit/number/date
   normalization (`240 min == 4 h`, `1 week == 7 d`) and opposite statuses. Approves only claims worded
   like an active source or a table row (`wording.py`): equal numbers alone are never proof.
3. **Prosecutor → Adversarial Defender Micro-Loop (<400 tokens):** Every LLM-proposed conflict must
   cite a real active evidence span AND survive a stateless Adversarial Defender call whose rubric
   suppresses pedantic omissions, equivalent phrasing, and sycophantic false alarms. A claim whose
   alarm is withdrawn is left to the analyst (`COVERAGE_UNKNOWN`), not approved.

Emits strict tri-state verdicts: `VERIFIED`, `CONFIRMED_CONFLICT`, or `COVERAGE_UNKNOWN`.

Pure Python 3.11+ stdlib + local core modules. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial
import logging
import re
from typing import Any, Callable, Iterator

from .. import i18n, motori
from . import operators as OP
from . import schema as S
from . import wording as W
from .store import EpistemicStore, compute_ledger_fingerprint

_log = logging.getLogger(__name__)

VERDICT_VERIFIED = "VERIFIED"
VERDICT_CONFLICT = "CONFIRMED_CONFLICT"
VERDICT_UNKNOWN = "COVERAGE_UNKNOWN"
# The model did not finish its answer: the source has not been read, whatever else is known about the claim
UNREADABLE_STAGES = ("prosecutor_unreadable", "defender_unreadable")

# Claims checked together with a model. An engine that serves one request at a time queues them, at no cost;
# one that serves four (Ollama with OLLAMA_NUM_PARALLEL=4) took 2.4 s instead of 6.4 for four answers.
CLAIMS_TOGETHER = 4
# The model reasons before the verdict, about 280 tokens on average. With 420 at most, 7% of the first readings on 360
# sentences were cut before the verdict, and so were half of the «not sure» answers.
ANSWER_TOKENS = 1_000
PASSAGES_CHARS = 8_000     # best passages plus the text around them: they must fit the smallest window (4,096 tokens)

_NEGATIVE_MARKERS = re.compile(
    r"(?i)\b(?:not|never|no|none|disabled?|prohibited|forbidden|exempt(?:ed)?|waived|without|"
    r"non|mai|nessun[oa]?|disabilitat[oaie]|disattiv[oaie]|vietat[oaie]|proibit[oaie]|esent[ei]|senza)\b"
)
_AFFIRMATIVE_STATUS = frozenset({
    "enabled", "active", "yes", "true", "mandatory", "required", "compliant", "enforced",
    "attivo", "attiva", "abilitato", "abilitata", "si", "sì", "obbligatorio", "obbligatoria", "conforme",
})
_NEGATIVE_STATUS = frozenset({
    "disabled", "inactive", "no", "false", "optional", "prohibited", "non-compliant", "absent",
    "disattivo", "disattiva", "disabilitato", "disabilitata", "facoltativo", "opzionale", "vietato", "assente",
})
_RE_ENTITY_CODE = re.compile(r"\b([A-Z]{2,8}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*)\b")
_RE_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ0-9\[-])")
# A full stop that does not end the sentence: «decree n. 81/2008», «art. 5», «D.Lgs. 267/2000», «U.S. Treasury», «Marc D. Hill»
_RE_ABBREVIATION = re.compile(
    r"(?:^|[\s(\['’\"«/])(?:(?:[A-Z]\.)+(?:[A-Za-z]{1,4}\.)?|(?i:dr|mr|mrs|ms|prof|dott|ing|avv|sig|geom|arch|vs|cfr|e\.g|i\.e)\.)$")
_RE_ABBREVIATION_BEFORE_NUMBER = re.compile(
    r"(?:^|[\s(\['’\"«/])(?i:nn?|nr|no|nos|num|artt?|sec|sez|par|parr|pp?|pag|pagg|cap|ch|cl|co|fig|tab|all|lett|vol|ca|approx|reg|dir)\.$")
_RE_VERIFIABLE_SIGNAL = re.compile(
    r"(?i)(?:\b\d+\b|\b[A-Z]{2,8}[-_]\d+|\b(?:must|shall|required|mandatory|prohibited|forbidden|"
    r"enabled|disabled|encrypted|daily|weekly|monthly|quarterly|annual|annually|within|every|"
    r"deve|devono|obbligatori|vietat|abilitat|disabilitat|cifrat|ogni|entro|mensil|trimestral|annual)\b)"
)


# «decreto legislativo n. 81/2008», «Regulation (EU) 2016/679»: number and year of an act, not a date or a fraction
_RE_ACT = re.compile(r"(?<![\d/.,-])(\d{1,5})/((?:19|20)\d{2})(?![\d/-])|(?<![\d/.,-])((?:19|20)\d{2})/(\d{1,5})(?![\d/-])")


def _acts(text: str) -> set[str]:
    return {f"{int(m[1] or m[4])}/{m[2] or m[3]}" for m in _RE_ACT.finditer(text)}


def make_prosecutor_schema(valid_evidence_ids: list[str]) -> dict:
    return motori.modulo({
        "reasoning": {"type": "string"},
        "evidence_id": {"type": ["string", "null"], "enum": [*valid_evidence_ids, None]},
        "source_value": {"type": "string"},
        "claimed_value": {"type": "string"},
        "verdict": {"type": "string", "enum": ["supported", "contradicted", "not_found"]},
    })


DEFENDER_SCHEMA: dict = motori.modulo({
    "reasoning": {"type": "string"},
    "ruling": {
        "type": "string",
        "enum": ["TRUE_CONTRADICTION", "COMPATIBLE_OR_OMISSION", "SOURCE_IS_SILENT", "INSUFFICIENT_EVIDENCE"],
    },
})


# ---------- Atomic Claim Decomposition ----------

def split_atomic_claims(draft_text: str, *, max_claims: int = 60) -> list[dict]:
    """Decompose a draft document, checklist, or Markdown table into atomic verifiable claims."""
    return scan_draft(draft_text)[0][:max_claims]


def _sentences(line: str) -> list[str]:
    """The sentences of a line. In doubt two stay together: a claim cut before its number is checked without it."""
    out: list[str] = []
    for piece in _RE_SENTENCE_SPLIT.split(line):
        if out and (_RE_ABBREVIATION.search(out[-1])
                    or (piece[:1].isdigit() and _RE_ABBREVIATION_BEFORE_NUMBER.search(out[-1]))):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return out


def scan_draft(draft_text: str, *, every_statement: bool = False) -> tuple[list[dict], int]:
    """The claims of the draft, plus the number of sentences left out.

    Without a model only sentences with a value, code, obligation or frequency can be checked. With one
    (`every_statement`) every statement is a claim: «governed by the laws of California» has no number and can
    still be wrong. Questions and lines that only introduce a list state nothing and are always left out."""
    text = (draft_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return [], 0

    claims: list[dict] = []
    left_out = 0
    section = ""
    table_headers: list[str] = []
    in_table = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            in_table = False
            table_headers = []
            continue
        if line.startswith("#"):
            section = line.lstrip("#").strip()[:120]
            in_table = False
            table_headers = []
            continue

        # Markdown pipe table rows preserve column headers per row
        if line.startswith("|") and line.endswith("|") and line.count("|") >= 2:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
                continue
            if not in_table:
                in_table = True
                table_headers = cells
                continue
            pairs = [
                f"{table_headers[i] if i < len(table_headers) and table_headers[i] else f'Col{i+1}'}: {val}"
                for i, val in enumerate(cells)
                if val
            ]
            if pairs:
                claims.append({
                    "claim_index": len(claims) + 1,
                    "section": section,
                    "kind": "table_row",
                    "text": " | ".join(pairs),
                })
            continue

        in_table = False
        table_headers = []
        bullet_stripped = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line).strip()
        for sent in _sentences(bullet_stripped):
            s = sent.strip()
            if len(s) < 15:
                continue
            if s.endswith(("?", ":")) if every_statement else not _RE_VERIFIABLE_SIGNAL.search(s):
                left_out += 1
            else:
                claims.append({
                    "claim_index": len(claims) + 1,
                    "section": section,
                    "kind": "prose",
                    "text": s,
                })

    if not claims and len(text) >= 10:
        claims.append({"claim_index": 1, "section": section, "kind": "prose", "text": text[:600]})
        left_out = 0
    return claims, left_out


# ---------- Stage 2: Universal Language-Agnostic Invariant Judge ----------

def _quantities_by_family(text: str) -> dict[str, list[Any]]:
    by_fam: dict[str, list[Any]] = {}
    for q in S.extract_canonical_quantities(text):
        u = q["unit"]
        val = q.get("freq") if u == "FREQ" else (q.get("iso") if u == "DATE:ISO" else q.get("num"))
        by_fam.setdefault(u, [])
        if val not in by_fam[u]:
            by_fam[u].append(val)
    return by_fam


def _other_value(claim_text: str, source: str) -> tuple[Any, list[Any]] | None:
    """(claimed value, source values) when the source gives that kind of quantity, or cites acts by number and year,
    but never the claimed one.

    A model approves «at least 12 characters» on a source that says 14, because 14 satisfies it too: the claim is still
    not what the source says."""
    stated = _quantities_by_family(source)
    for unit, values in _quantities_by_family(claim_text).items():
        if unit not in stated or unit.startswith("DATE"):
            continue
        for v in values:
            if not any(abs(v - s) <= 1e-3 if isinstance(v, float) and isinstance(s, float) else v == s for s in stated[unit]):
                return v, stated[unit]
    cited = _acts(source)
    other = sorted(_acts(claim_text) - cited)
    return (other[0], sorted(cited)) if other and cited else None


def _unseen_act(claim_text: str, read: str) -> bool:
    cited = _acts(read)
    return bool(cited) and not _acts(claim_text) <= cited


def _status_polarity(text: str) -> str | None:
    tokens = set(re.findall(r"[a-zà-öø-ÿ-]+", (text or "").lower()))
    has_aff = bool(tokens & _AFFIRMATIVE_STATUS)
    has_neg = bool(tokens & _NEGATIVE_STATUS) or bool(_NEGATIVE_MARKERS.search(text or ""))
    if has_neg and not has_aff:
        return "negative"
    if has_aff and not has_neg:
        return "affirmative"
    return None


def _tokens_overlap(a: str, b: str) -> set[str]:
    ta = {
        w for w in re.findall(r"[a-z0-9]{3,}", S.ascii_fold(a).lower())
        if w not in {"the", "and", "for", "must", "shall", "with", "every", "within", "che", "per", "con", "ogni", "entro"}
    }
    tb = {
        w for w in re.findall(r"[a-z0-9]{3,}", S.ascii_fold(b).lower())
        if w not in {"the", "and", "for", "must", "shall", "with", "every", "within", "che", "per", "con", "ogni", "entro"}
    }
    return ta & tb


def evaluate_deterministic_invariants(
    claim_text: str,
    retrieved: dict,
) -> dict | None:
    """Universal 0-LLM-call Invariant Judge over canonical quantities, active revisions, and waivers.

    Returns a verdict dict ONLY when deterministic structural invariants conclusively prove or
    falsify the claim; returns `None` when semantic nuance requires Stage 3 (Prosecutor/Defender).
    """
    spans = [sp for sp in retrieved["spans"] if not sp.get("is_superseded")]
    if not spans:
        return None

    codes_in_claim = [S.normalize_entity_key(m.group(1)) for m in _RE_ENTITY_CODE.finditer(claim_text)]
    waivers = [x for x in retrieved["xrefs"] if x["edge_type"] == "waives" and not x["linked_is_superseded"]]
    claim_quants = _quantities_by_family(claim_text)
    claim_pol = _status_polarity(claim_text)

    def outcome(sp: dict, verdict: str, reasoning: str) -> dict:
        return {
            "verdict": verdict,
            "stage": "invariant_judge",
            "evidence_span_id": sp["span_id"],
            "evidence_sha256": sp["sha256_masked"],
            "evidence_verbatim": sp["verbatim_masked"],
            "evidence_filename": sp["filename"],
            "reasoning": reasoning,
        }

    approvals: list[dict] = []
    conflicts: list[dict] = []

    # Focus deterministic judgment on spans anchored by an explicit entity code (e.g. CT-014, SRV-02, CVE-...)
    # or structured table/scan rows sharing strong attribute overlap.
    for sp in spans[:4]:
        verbatim = sp["verbatim_masked"]
        sp_codes = [S.normalize_entity_key(m.group(1)) for m in _RE_ENTITY_CODE.finditer(verbatim)]
        shared_codes = set(codes_in_claim) & set(sp_codes)
        overlap = _tokens_overlap(claim_text, verbatim)

        # A claim about AST-01 is never judged on the row of AST-02, nor «Payroll hosting» on «Email hosting».
        is_anchored = bool(shared_codes) or (
            not codes_in_claim
            and sp.get("span_kind") in ("table_row", "scan_finding") and len(overlap) >= 3
            and W.names_row(claim_text, verbatim)
        )
        if not is_anchored:
            continue

        # Exclude codes themselves from attribute overlap check
        code_tokens = {c.lower().replace("-", "") for c in shared_codes}
        attr_overlap = {t for t in overlap if t not in code_tokens and not t.isdigit()}
        if shared_codes and len(attr_overlap) < 1 and sp.get("span_kind") == "prose":
            continue

        # Approve only when nothing in the claim is left unread: equal numbers alone never prove it.
        if W.row_states(claim_text, verbatim) or W.same_wording(claim_text, verbatim):
            approvals.append(outcome(
                sp, VERDICT_VERIFIED, f"[{sp['span_id']}] states the same thing, up to equivalent units."
            ))
            continue

        # A mismatch is meaningful only if the source is about what the claim says: either the claim names the
        # column, or the source uses all of the claim's words. «Logs are reviewed every 30 days» does not contradict
        # «keys are rotated every 90 days», even under the same control: with a word left over, the model reads.
        compared = W.named_cell(claim_text, verbatim)
        if not compared:
            if W.unread_share(claim_text, verbatim) > 0:
                continue
            compared = verbatim

        ev_quants = _quantities_by_family(compared)
        ev_pol = _status_polarity(compared)
        shared_units = set(claim_quants) & set(ev_quants)
        sp_code_set = set(sp_codes) | shared_codes
        sp_waivers = [
            w for w in waivers
            if w.get("dst_span_id") == sp["span_id"]
            or w.get("src_span_id") == sp["span_id"]
            or S.normalize_entity_key(w.get("dst_target", "")) in sp_code_set
        ]

        # Only decide deterministically when each shared unit family has a single unambiguous value
        if shared_units and all(len(claim_quants[u]) == 1 and len(ev_quants[u]) == 1 for u in shared_units):
            mismatched_unit = None
            for u in sorted(shared_units):
                cv, ev = claim_quants[u][0], ev_quants[u][0]
                same = abs(cv - ev) <= 1e-3 if isinstance(cv, float) and isinstance(ev, float) else cv == ev
                if not same:
                    mismatched_unit = (u, cv, ev)
                    break

            if mismatched_unit is not None:
                u_name, cv_val, ev_val = mismatched_unit
                # A joined waiver on this entity may explicitly explain the different value: defer to Stage 3
                if any(cv_val in _quantities_by_family(w["linked_verbatim"]).get(u_name, ()) for w in sp_waivers):
                    return None
                conflicts.append(outcome(
                    sp, VERDICT_CONFLICT,
                    f"Deterministic value mismatch against active [{sp['span_id']}] ({u_name}): "
                    f"claimed {cv_val!r} vs active source {ev_val!r}.",
                ))
            elif claim_pol and ev_pol and claim_pol != ev_pol:
                if sp_waivers:
                    return None  # Let Prosecutor/Defender inspect conditional waiver scope
                conflicts.append(outcome(
                    sp, VERDICT_CONFLICT,
                    f"Deterministic polarity mismatch on [{sp['span_id']}]: "
                    f"claim is {claim_pol} while active source is {ev_pol}.",
                ))

        # Structured key-value boolean/status check on table rows when the claim asserts status without quantities
        elif (
            not claim_quants and sp.get("span_kind") == "table_row" and shared_codes and len(attr_overlap) >= 2
            and claim_pol and ev_pol and claim_pol != ev_pol and not sp_waivers
        ):
            conflicts.append(outcome(
                sp, VERDICT_CONFLICT,
                f"Deterministic status conflict against table row [{sp['span_id']}]: "
                f"claim is {claim_pol} vs source {ev_pol}.",
            ))

    # Active sources that disagree with each other are not decided here.
    if approvals and conflicts:
        return None
    return (approvals or conflicts or [None])[0]


# ---------- Stage 1 + 2 + 3 Full Claim Falsification Pipeline ----------

def _linked_evidence(xrefs: list[dict]) -> list[dict]:
    """Active waivers and references joined to the retrieved spans, in the same shape as a span."""
    return [
        {
            "span_id": xr["linked_span_id"],
            "filename": xr["linked_filename"],
            "section_path": xr["linked_section"],
            "verbatim_masked": xr["linked_verbatim"],
            "sha256_masked": S.ascii_fold(xr["linked_verbatim"])[:32],
            "edge_type": xr["edge_type"],
        }
        for xr in xrefs[:4]
        if not xr["linked_is_superseded"]
    ]


def verify_claim(
    store: EpistemicStore,
    claim_text: str,
    *,
    llm_call: Callable[[list[dict], dict], str] | None = None,
    locale: str = "en",
    top_k: int = 6,
    documents: list[dict] | None = None,
) -> dict:
    """Verify a single atomic claim through Ledger -> Invariant Judge -> Prosecutor -> Defender.

    `documents`: whole documents for the Prosecutor to read (`whole_documents_for`), besides the best passages.

    A human judgment is about the claim and ONE source, not about the claim as a whole:
    - a confirmed conflict holds as long as that source is in force, whatever the other sources say;
    - a dismissal excludes that source only. The others are still checked, and a contradiction found there wins.
      Without a model, a newer source on the same subject that code cannot settle leaves the claim undecided."""
    def lookup(k: int) -> dict:
        return OP.lookup_entity(store, claim_text, include_superseded=False, follow_waivers=True, top_k=k)

    def judged_sources(found: dict) -> list[tuple[dict, dict]]:
        out = []
        for sp in [*found["spans"], *_linked_evidence(found["xrefs"])]:
            entry = store.lookup_human_judgment(compute_ledger_fingerprint(claim_text, sp["sha256_masked"]))
            if entry is not None:
                out.append((sp, entry))
        seen = {sp["span_id"] for sp, _ in out}
        return out + [x for x in store.judged_spans(claim_text) if x[0]["span_id"] not in seen]

    def from_ledger(sp: dict, entry: dict, caveat: str = "") -> dict:
        act = entry["action"]
        return {
            "claim": claim_text,
            "verdict": VERDICT_CONFLICT if act == "confirm_conflict" else VERDICT_VERIFIED,
            "stage": "human_ledger",
            "ledger_action": act,
            "evidence_span_id": sp["span_id"],
            "evidence_filename": sp["filename"],
            "evidence_verbatim": sp["verbatim_masked"],
            "fingerprint": compute_ledger_fingerprint(claim_text, sp["sha256_masked"]),
            "defender_suppressed": act == "dismiss_false_positive",
            "reasoning": (entry["note"] or f"Resolved by Human Epistemic Ledger ({act}).") + caveat,
        }

    retrieved = lookup(top_k)
    judged = judged_sources(retrieved)
    if not judged:
        return _verify_on_evidence(store, claim_text, retrieved, llm_call=llm_call, locale=locale, top_k=top_k,
                                   documents=documents)

    # Judged sources must not take the place of the ones still to be checked
    retrieved = lookup(top_k + len(judged))
    judged = judged_sources(retrieved)
    confirmed = next((x for x in judged if x[1]["action"] == "confirm_conflict"), None)
    if confirmed is not None:
        return from_ledger(*confirmed)

    dismissed_ids = {sp["span_id"] for sp, _ in judged}
    others = [sp for sp in retrieved["spans"] if sp["span_id"] not in dismissed_ids][:top_k]
    unread = [sp for sp in documents or [] if sp["span_id"] not in dismissed_ids]
    if not others and not unread:
        return from_ledger(*judged[0])

    def still_open(conflict: dict) -> dict:
        cited = ", ".join(f"[{sp['span_id']}]" for sp, _ in judged)
        note = f"Your earlier decision covers {cited} only; this is another source. "
        return {**conflict, "reasoning": note + conflict["reasoning"]}

    # One source at a time: here a contradiction must surface even if another source agrees with the claim
    decided_at = min(entry["created_at"] for _, entry in judged)
    newer = None
    for sp in others:
        inv = evaluate_deterministic_invariants(claim_text, {**retrieved, "spans": [sp]})
        if inv is not None and inv["verdict"] == VERDICT_CONFLICT:
            return still_open(_from_invariant(claim_text, inv))
        if inv is None and newer is None and sp["read_at"] > decided_at and _same_subject(claim_text, sp["verbatim_masked"]):
            newer = sp
    if llm_call is None and newer is not None:
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "newer_source_unread",
            "evidence_span_id": newer["span_id"],
            "evidence_filename": newer["filename"],
            "evidence_verbatim": newer["verbatim_masked"],
            "fingerprint": compute_ledger_fingerprint(claim_text, newer["sha256_masked"]),
            "defender_suppressed": False,
            "reasoning": (
                f"[{newer['span_id']}] was added after your decision and is about the same subject: "
                "read it, or run the audit with a model."
            ),
        }
    if llm_call is None:
        return from_ledger(*judged[0], " Other sources related to this claim were not read by a model.")

    rest = {
        **retrieved,
        "spans": others,
        "xrefs": [x for x in retrieved["xrefs"] if x["linked_span_id"] not in dismissed_ids],
        "dismissed": dismissed_ids,
    }
    res = _verify_on_evidence(store, claim_text, rest, llm_call=llm_call, locale=locale, top_k=top_k,
                              documents=unread)
    if res["verdict"] == VERDICT_CONFLICT or res["stage"] in UNREADABLE_STAGES:
        return still_open(res)
    return from_ledger(*judged[0])


def _same_subject(claim_text: str, source: str) -> bool:
    codes = {S.normalize_entity_key(m.group(1)) for m in _RE_ENTITY_CODE.finditer(claim_text)}
    if codes and not codes & {S.normalize_entity_key(m.group(1)) for m in _RE_ENTITY_CODE.finditer(source)}:
        return False
    return bool(W.named_cell(claim_text, source)) or W.unread_share(claim_text, source) < 0.5


def _from_invariant(claim_text: str, inv: dict) -> dict:
    return {
        "claim": claim_text,
        "verdict": inv["verdict"],
        "stage": "invariant_judge",
        "evidence_span_id": inv["evidence_span_id"],
        "evidence_filename": inv["evidence_filename"],
        "evidence_verbatim": inv["evidence_verbatim"],
        "fingerprint": compute_ledger_fingerprint(claim_text, inv["evidence_sha256"]),
        "defender_suppressed": False,
        "reasoning": inv["reasoning"],
    }


# The dots that lead to a page number or a figure, the line of a signature: a model that copies them may never stop.
# Not «|» and «,»: in a table a row of them is a row of empty cells.
_RE_ROW_OF_SIGNS = re.compile(r"([.…·•_*=~—–-])(?:[ \t]*\1){5,}")


def _short_rows(text: str) -> str:
    return _RE_ROW_OF_SIGNS.sub(r"\1\1\1", text)


class EngineStopped(RuntimeError):
    """The engine does not answer any more: out of reach, out of memory, model gone."""


def _answer(llm_call: Callable[[list[dict], dict], str], msgs: list[dict], schema: dict) -> str:
    """The reply of the model. One that the engine breaks off (a model repeating itself) is asked once more, and if it
    happens again it is empty: that sentence is left to check, the others go on. Any other error is an `EngineStopped`."""
    msgs = [{**m, "content": _short_rows(m["content"])} for m in msgs]
    for _ in range(2):
        try:
            return llm_call(msgs, schema)
        except motori.RispostaInterrotta as e:
            _log.warning("answer broken off by the engine: %s", e)
        except Exception as e:
            raise EngineStopped(str(e) or type(e).__name__) from e
    return ""


def _verify_on_evidence(
    store: EpistemicStore,
    claim_text: str,
    retrieved: dict,
    *,
    llm_call: Callable[[list[dict], dict], str] | None,
    locale: str,
    top_k: int,
    documents: list[dict] | None = None,
) -> dict:
    """Judge -> Prosecutor -> Defender on the given evidence, none of which has a human judgment."""
    active_spans = retrieved["spans"]
    xrefs = retrieved["xrefs"]
    documents = documents if llm_call is not None and documents else []

    # Check if there is NO active evidence at all
    if not active_spans and not documents:
        cov = OP.verify_absence_against_coverage(store, claim_text)
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "coverage_gate",
            "evidence_span_id": None,
            "evidence_filename": None,
            "evidence_verbatim": "",
            "fingerprint": compute_ledger_fingerprint(claim_text, ""),
            "defender_suppressed": False,
            "open_coverage_gaps": cov["open_coverage_gaps"],
            "reasoning": cov.get("reason") or "No matching active evidence span found in compiled corpus.",
        }

    primary_sp = (active_spans or documents)[0]
    fp = compute_ledger_fingerprint(claim_text, primary_sp["sha256_masked"])

    # ── Stage 2: Universal Deterministic Invariant Judge (0 LLM calls) ─────────
    inv = evaluate_deterministic_invariants(claim_text, retrieved)
    if inv is not None:
        return _from_invariant(claim_text, inv)

    # Without an LLM engine (deterministic-only mode), classify remaining prose claims conservatively
    if llm_call is None:
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "deterministic_only",
            "evidence_span_id": primary_sp["span_id"],
            "evidence_filename": primary_sp["filename"],
            "evidence_verbatim": primary_sp["verbatim_masked"],
            "fingerprint": fp,
            "defender_suppressed": False,
            "reasoning": "Requires semantic SLM verification (Prosecutor/Defender pass).",
        }

    # ── Stage 3A: Prosecutor Pass (closed Evidence ID enum) ────────────────────
    # Whole documents come first and are the same for every claim: the engine reads them once.
    ev_catalog: dict[str, dict] = {f"E{i}": sp for i, sp in enumerate(documents, 1)}
    doc_lines: list[str] = []
    for eid, sp in ev_catalog.items():
        if not doc_lines or sp["filename"] != documents[int(eid[1:]) - 2]["filename"]:
            doc_lines.append(f"=== {sp['filename']} ===")
        doc_lines.append(f"[{eid}] {sp['verbatim_masked']}")
    read = {sp["span_id"] for sp in documents}
    ev_lines: list[str] = []
    passages = active_spans[:top_k]
    if not documents:
        passages = OP.with_text_around(store, passages, budget_chars=PASSAGES_CHARS, skip=retrieved.get("dismissed") or set())
    for sp in passages:
        if sp["span_id"] in read:
            continue
        eid = f"E{len(ev_catalog) + 1}"
        ev_catalog[eid] = sp
        ev_lines.append(
            f"[{eid}] (span {sp['span_id']} · {sp['filename']} · {sp['section_path']})\n{sp['verbatim_masked']}"
        )
    # Include joined waivers as explicit citable evidence items too!
    for ev in _linked_evidence(xrefs):
        if any(s["span_id"] == ev["span_id"] for s in ev_catalog.values()):
            continue
        eid = f"E{len(ev_catalog) + 1}"
        ev_catalog[eid] = ev
        ev_lines.append(
            f"[{eid}] (LINKED {ev['edge_type'].upper()} · span {ev['span_id']} · "
            f"{ev['filename']} · {ev['section_path']})\n{ev['verbatim_masked']}"
        )

    pros_schema = make_prosecutor_schema(list(ev_catalog))
    pros_msgs = [
        {"role": "system", "content": i18n.prompt("prosecutor_system", locale)},
        {
            "role": "user",
            "content": (
                "FULL DOCUMENTS (every passage, in reading order):\n" + "\n".join(doc_lines)
                + ("\n\nPASSAGES FROM OTHER DOCUMENTS:\n" + "\n\n".join(ev_lines) if ev_lines else "")
                + f"\n\nTARGET CLAIM:\n{claim_text}"
            ) if documents else (
                f"TARGET CLAIM:\n{claim_text}\n\n"
                f"COMPILED EVIDENCE SPANS:\n" + "\n\n".join(ev_lines)
            ),
        },
    ]
    pros_raw = _answer(llm_call, pros_msgs, pros_schema)
    pros = motori.leggi_modulo(pros_raw, "verdict")
    if pros is None:
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "prosecutor_unreadable",
            "evidence_span_id": None,
            "evidence_filename": None,
            "evidence_verbatim": "",
            "fingerprint": fp,
            "defender_suppressed": False,
            "reasoning": i18n.prompt("unreadable_answer", locale),
        }
    p_verdict = str(pros.get("verdict") or "not_found")
    p_eid = pros.get("evidence_id")
    chosen_sp = ev_catalog.get(str(p_eid)) if p_eid else None

    if p_verdict == "not_found" or chosen_sp is None:
        cov = OP.verify_absence_against_coverage(store, claim_text)
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "prosecutor_not_found",
            "evidence_span_id": None,
            "evidence_filename": None,
            "evidence_verbatim": "",
            "fingerprint": fp,
            "defender_suppressed": False,
            "open_coverage_gaps": cov["open_coverage_gaps"],
            "reasoning": str(pros.get("reasoning") or cov.get("reason") or "Evidence does not cover this claim."),
        }

    chosen_fp = compute_ledger_fingerprint(claim_text, chosen_sp.get("sha256_masked", ""))

    # Anti-fabrication quote check: if Prosecutor claims contradiction with a fabricated `source_value`
    # whose numbers don't even exist in `chosen_sp`, downgrade or reject
    src_quote = str(pros.get("source_value") or "").strip()
    near: list[str] = []
    if documents and chosen_sp["span_id"] in read:
        # A PDF block is often half a sentence: the ones around it complete it
        at = next(i for i, sp in enumerate(documents) if sp["span_id"] == chosen_sp["span_id"])
        near = [sp["verbatim_masked"][:600] for i, sp in enumerate(documents[max(0, at - 1):at + 2], max(0, at - 1))
                if i != at and sp["filename"] == chosen_sp["filename"]]
    other_value = p_verdict == "supported" and (
        _other_value(claim_text, "\n".join([chosen_sp["verbatim_masked"], *near])) is not None
        # The quoted fragment may stop just before «81/2008»: the act must be somewhere in what the model read
        or _unseen_act(claim_text, "\n".join(sp["verbatim_masked"] for sp in ev_catalog.values())))
    if p_verdict == "supported" and not other_value:
        return {
            "claim": claim_text,
            "verdict": VERDICT_VERIFIED,
            "stage": "prosecutor_supported",
            "evidence_span_id": chosen_sp["span_id"],
            "evidence_filename": chosen_sp["filename"],
            "evidence_verbatim": chosen_sp["verbatim_masked"],
            "fingerprint": chosen_fp,
            "defender_suppressed": False,
            "reasoning": str(pros.get("reasoning") or f"Supported by [{chosen_sp['span_id']}]."),
        }

    # ── Stage 3B: Stateless Adversarial Defender Micro-Gate (<400 tokens) ──────
    waiver_context = "\n".join(
        f"- [{x['linked_span_id']}] ({x['edge_type']}): {x['linked_verbatim'][:320]}"
        for x in xrefs[:4]
        if not x["linked_is_superseded"]
    )
    def_user = (
        f"DRAFT CLAIM:\n{claim_text}\n\n"
        f"ACTIVE SOURCE EVIDENCE [{chosen_sp['span_id']}] ({chosen_sp['filename']} · {chosen_sp['section_path']}):\n"
        f"{chosen_sp['verbatim_masked']}\n"
    )
    if near:
        def_user += "\nTEXT JUST BEFORE AND AFTER IT:\n" + "\n[…]\n".join(near) + "\n"
    elif len(ev_catalog) > 1 and not documents:
        # The rule may be in one passage and the article that allows it in another
        def_user += "\nTHE OTHER PASSAGES THE FIRST REVIEWER READ:\n" + "\n\n".join(
            f"({sp['filename']} · {sp['section_path']}) {sp['verbatim_masked']}" for sp in ev_catalog.values() if sp is not chosen_sp) + "\n"
    if waiver_context:
        def_user += f"\nJOINED WAIVERS / EXCEPTIONS:\n{waiver_context}\n"
    if src_quote:
        def_user += f"\nFIRST-PASS FLAGGED DETAIL: source={src_quote!r} vs claimed={pros.get('claimed_value')!r}"

    def_msgs = [
        {"role": "system", "content": i18n.prompt("defender_system", locale)},
        {"role": "user", "content": def_user},
    ]
    def_raw = _answer(llm_call, def_msgs, DEFENDER_SCHEMA)
    def_obj = motori.leggi_modulo(def_raw, "ruling") or {}
    # An answer cut halfway or unreadable confirms nothing
    ruling = str(def_obj.get("ruling") or "INSUFFICIENT_EVIDENCE")
    def_reason = str(def_obj.get("reasoning") or pros.get("reasoning") or "")
    if not def_obj:
        def_reason = f"{i18n.prompt('unreadable_answer', locale)} {def_reason}".strip()

    if ruling == "COMPATIBLE_OR_OMISSION":
        # Two readings that disagree prove nothing: the alarm is withdrawn, but the analyst has to look
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "defender_falsified_alarm",
            "evidence_span_id": chosen_sp["span_id"],
            "evidence_filename": chosen_sp["filename"],
            "evidence_verbatim": chosen_sp["verbatim_masked"],
            "fingerprint": chosen_fp,
            "defender_suppressed": True,
            "style_note": def_reason,
            "reasoning": f"{i18n.prompt('other_value_doubt' if other_value else 'defender_doubt', locale)} {def_reason}".strip(),
        }

    if ruling in ("SOURCE_IS_SILENT", "INSUFFICIENT_EVIDENCE"):
        cov = OP.verify_absence_against_coverage(store, claim_text)
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "defender_insufficient" if def_obj else "defender_unreadable",
            "evidence_span_id": chosen_sp["span_id"],
            "evidence_filename": chosen_sp["filename"],
            "evidence_verbatim": chosen_sp["verbatim_masked"],
            "fingerprint": chosen_fp,
            "defender_suppressed": True,
            "open_coverage_gaps": cov["open_coverage_gaps"],
            "reasoning": def_reason or "Cited span does not establish a contradiction.",
        }

    return {
        "claim": claim_text,
        "verdict": VERDICT_CONFLICT,
        "stage": "defender_confirmed",
        "evidence_span_id": chosen_sp["span_id"],
        "evidence_filename": chosen_sp["filename"],
        "evidence_verbatim": chosen_sp["verbatim_masked"],
        "fingerprint": chosen_fp,
        "defender_suppressed": False,
        "reasoning": def_reason or str(pros.get("reasoning") or "Confirmed contradiction."),
    }


def audit_draft_stream(
    store: EpistemicStore,
    draft_text: str,
    *,
    llm_call: Callable[[list[dict], dict], str] | None = None,
    locale: str = "en",
    max_claims: int = 40,
    should_stop: Callable[[], bool] | None = None,
    documents: list[dict] | None = None,
) -> Iterator[dict]:
    """Stream claim-by-claim falsification verdicts + final aggregated audit summary.

    With a model every statement of the draft is checked; `documents` are the whole documents it reads.
    The summary always says how many claims of the draft were not checked (limit reached, audit or engine stopped).
    With a model several claims are checked together; the verdicts still come out in the order of the draft."""
    found, left_out = scan_draft(draft_text, every_statement=llm_call is not None)
    atomic = found[:max_claims]
    total = len(atomic)
    results: list[dict] = []
    engine_error: str | None = None

    def check(item: dict) -> dict | None:
        if should_stop is not None and should_stop():
            return None
        return verify_claim(store, item["text"], llm_call=llm_call, locale=locale, documents=documents)

    pool = ThreadPoolExecutor(CLAIMS_TOGETHER, thread_name_prefix="audit") if llm_call is not None else None
    try:
        checks = [pool.submit(check, item).result if pool else partial(check, item) for item in atomic]
        for idx, (item, result) in enumerate(zip(atomic, checks), 1):
            if should_stop is not None and should_stop():
                break
            yield {
                "type": "progress",
                "step": idx,
                "total": total,
                "claims_found": len(found),
                "claim": item["text"],
            }
            try:
                verdict_obj = result()
            except EngineStopped as e:          # what was checked so far stays, the rest is counted as not checked
                if should_stop is None or not should_stop():
                    engine_error = store.masker(str(e))[:300]
                    _log.warning("audit ended by the engine at claim %d of %d: %s", idx, total, engine_error)
                break
            if verdict_obj is None:
                break
            verdict_obj["claim_index"] = item["claim_index"]
            verdict_obj["section"] = item["section"]
            results.append(verdict_obj)
            yield {"type": "claim_verdict", "item": verdict_obj}
    finally:
        # Whoever called closes the store after this: no check may still be reading it
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)

    conflicts = [r for r in results if r["verdict"] == VERDICT_CONFLICT]
    unknowns = [r for r in results if r["verdict"] == VERDICT_UNKNOWN]
    verified = [r for r in results if r["verdict"] == VERDICT_VERIFIED]
    suppressed = sum(1 for r in results if r.get("defender_suppressed"))

    yield {
        "type": "complete",
        "summary": {
            "total_claims": len(results),
            "claims_found": len(found),
            "claims_unchecked": len(found) - len(results),
            "sentences_not_checkable": left_out,
            "engine_error": engine_error,
            "confirmed_conflicts": len(conflicts),
            "coverage_unknowns": len(unknowns),
            "verified_claims": len(verified),
            "false_alarms_suppressed": suppressed,
            "invariant_resolved": sum(1 for r in results if r["stage"] == "invariant_judge"),
            "ledger_resolved": sum(1 for r in results if r["stage"] == "human_ledger"),
            "store_summary": store.summary(),
        },
        "results": results,
    }
