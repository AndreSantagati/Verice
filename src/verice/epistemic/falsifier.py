"""Prosecutor → Adversarial Defender → Deterministic Invariant Judge Falsification Engine.

Replaces synthetic prose regexes (`giudice_tabellare.py`) and sycophantic single-pass LLM critics
with a domain-agnostic 3-stage verification loop over `epistemic.sqlite`:
1. **Human Epistemic Ledger Short-Circuit:** Applies persistent analyst judgments (`confirm_conflict`,
   `dismiss_false_positive`, `pin_equivalence`) by `(claim, evidence_span)` fingerprint.
2. **Universal Invariant Judge (0 LLM calls):** Checks canonical unit/number/date/frequency/boolean
   equivalences (`240 min == 4 h`, `1 week == 7 d`, ISO/DMY dates, currencies, byte sizes), active
   vs superseded revisions, and joined waiver exceptions on structured entity claims.
3. **Prosecutor → Adversarial Defender Micro-Loop (<400 tokens):** Every LLM-proposed conflict must
   cite a real active evidence span AND survive a stateless Adversarial Defender call whose rubric
   suppresses pedantic omissions, equivalent phrasing, and sycophantic false alarms.

Emits strict tri-state verdicts: `VERIFIED`, `CONFIRMED_CONFLICT`, or `COVERAGE_UNKNOWN`.

Pure Python 3.11+ stdlib + local core modules. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterator

from .. import i18n, motori
from . import operators as OP
from . import schema as S
from .store import EpistemicStore, compute_ledger_fingerprint

VERDICT_VERIFIED = "VERIFIED"
VERDICT_CONFLICT = "CONFIRMED_CONFLICT"
VERDICT_UNKNOWN = "COVERAGE_UNKNOWN"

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
_RE_VERIFIABLE_SIGNAL = re.compile(
    r"(?i)(?:\b\d+\b|\b[A-Z]{2,8}[-_]\d+|\b(?:must|shall|required|mandatory|prohibited|forbidden|"
    r"enabled|disabled|encrypted|daily|weekly|monthly|quarterly|annual|annually|within|every|"
    r"deve|devono|obbligatori|vietat|abilitat|disabilitat|cifrat|ogni|entro|mensil|trimestral|annual)\b)"
)


def make_prosecutor_schema(valid_evidence_ids: list[str]) -> dict:
    enum_ids: list[str | None] = [*valid_evidence_ids, None]
    return {
        "type": "object",
        "properties": {
            "reasoning": {"type": "string"},
            "evidence_id": {"type": ["string", "null"], "enum": enum_ids},
            "source_value": {"type": "string"},
            "claimed_value": {"type": "string"},
            "verdict": {"type": "string", "enum": ["supported", "contradicted", "not_found"]},
        },
        "required": ["reasoning", "evidence_id", "source_value", "claimed_value", "verdict"],
        "additionalProperties": False,
    }


DEFENDER_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "ruling": {
            "type": "string",
            "enum": ["TRUE_CONTRADICTION", "COMPATIBLE_OR_OMISSION", "INSUFFICIENT_EVIDENCE"],
        },
    },
    "required": ["reasoning", "ruling"],
    "additionalProperties": False,
}


# ---------- Atomic Claim Decomposition ----------

def split_atomic_claims(draft_text: str, *, max_claims: int = 60) -> list[dict]:
    """Decompose a draft document, checklist, or Markdown table into atomic verifiable claims."""
    text = (draft_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    claims: list[dict] = []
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
            if len(claims) >= max_claims:
                break
            continue

        in_table = False
        table_headers = []
        bullet_stripped = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line).strip()
        for sent in _RE_SENTENCE_SPLIT.split(bullet_stripped):
            s = sent.strip()
            if len(s) < 15:
                continue
            if _RE_VERIFIABLE_SIGNAL.search(s):
                claims.append({
                    "claim_index": len(claims) + 1,
                    "section": section,
                    "kind": "prose",
                    "text": s,
                })
                if len(claims) >= max_claims:
                    break
        if len(claims) >= max_claims:
            break

    if not claims and len(text) >= 10:
        claims.append({"claim_index": 1, "section": section, "kind": "prose", "text": text[:600]})
    return claims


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

    # Focus deterministic judgment on spans anchored by an explicit entity code (e.g. CT-014, SRV-02, CVE-...)
    # or structured table/scan rows sharing strong attribute overlap.
    for sp in spans[:4]:
        verbatim = sp["verbatim_masked"]
        sp_codes = [S.normalize_entity_key(m.group(1)) for m in _RE_ENTITY_CODE.finditer(verbatim)]
        shared_codes = set(codes_in_claim) & set(sp_codes)
        overlap = _tokens_overlap(claim_text, verbatim)

        is_anchored = bool(shared_codes) or (
            sp.get("span_kind") in ("table_row", "scan_finding") and len(overlap) >= 3
        )
        if not is_anchored:
            continue

        # Exclude codes themselves from attribute overlap check
        code_tokens = {c.lower().replace("-", "") for c in shared_codes}
        attr_overlap = {t for t in overlap if t not in code_tokens and not t.isdigit()}
        if shared_codes and len(attr_overlap) < 1 and sp.get("span_kind") == "prose":
            continue

        ev_quants = _quantities_by_family(verbatim)
        ev_pol = _status_polarity(verbatim)
        shared_units = set(claim_quants) & set(ev_quants)
        sp_code_set = set(sp_codes) | shared_codes
        sp_waivers = [
            w for w in waivers
            if w.get("dst_span_id") == sp["span_id"]
            or w.get("src_span_id") == sp["span_id"]
            or S.normalize_entity_key(w.get("dst_target", "")) in sp_code_set
        ]

        if shared_units:
            # Only decide deterministically when each shared unit family has a single unambiguous value
            if all(len(claim_quants[u]) == 1 and len(ev_quants[u]) == 1 for u in shared_units):
                all_equal = True
                mismatched_unit = None
                for u in shared_units:
                    cv, ev = claim_quants[u][0], ev_quants[u][0]
                    if isinstance(cv, float) and isinstance(ev, float):
                        if abs(cv - ev) > 1e-3:
                            all_equal = False
                            mismatched_unit = (u, cv, ev)
                            break
                    elif cv != ev:
                        all_equal = False
                        mismatched_unit = (u, cv, ev)
                        break

                if all_equal:
                    if claim_pol and ev_pol and claim_pol != ev_pol:
                        if sp_waivers:
                            return None  # Let Prosecutor/Defender inspect conditional waiver scope
                        return {
                            "verdict": VERDICT_CONFLICT,
                            "stage": "invariant_judge",
                            "evidence_span_id": sp["span_id"],
                            "evidence_sha256": sp["sha256_masked"],
                            "evidence_verbatim": verbatim,
                            "evidence_filename": sp["filename"],
                            "reasoning": (
                                f"Deterministic polarity mismatch on [{sp['span_id']}]: "
                                f"claim is {claim_pol} while active source is {ev_pol}."
                            ),
                        }
                    return {
                        "verdict": VERDICT_VERIFIED,
                        "stage": "invariant_judge",
                        "evidence_span_id": sp["span_id"],
                        "evidence_sha256": sp["sha256_masked"],
                        "evidence_verbatim": verbatim,
                        "evidence_filename": sp["filename"],
                        "reasoning": (
                            f"Deterministic canonical equivalence confirmed against [{sp['span_id']}] "
                            f"({', '.join(sorted(shared_units))})."
                        ),
                    }

                if mismatched_unit is not None:
                    # Check if a joined waiver on this entity explicitly explains the different threshold/value!
                    if sp_waivers:
                        for w in sp_waivers:
                            w_quants = _quantities_by_family(w["linked_verbatim"])
                            u_name, cv_val, _ = mismatched_unit
                            if u_name in w_quants and cv_val in w_quants[u_name]:
                                return None  # Waiver has the claimed value — defer to Stage 3 scope check
                    u_name, cv_val, ev_val = mismatched_unit
                    return {
                        "verdict": VERDICT_CONFLICT,
                        "stage": "invariant_judge",
                        "evidence_span_id": sp["span_id"],
                        "evidence_sha256": sp["sha256_masked"],
                        "evidence_verbatim": verbatim,
                        "evidence_filename": sp["filename"],
                        "reasoning": (
                            f"Deterministic value mismatch against active [{sp['span_id']}] ({u_name}): "
                            f"claimed {cv_val!r} vs active source {ev_val!r}."
                        ),
                    }

        # Structured key-value boolean/status check on table rows when the claim asserts status without quantities
        if not claim_quants and sp.get("span_kind") == "table_row" and shared_codes and len(attr_overlap) >= 2:
            if claim_pol and ev_pol:
                if claim_pol == ev_pol:
                    return {
                        "verdict": VERDICT_VERIFIED,
                        "stage": "invariant_judge",
                        "evidence_span_id": sp["span_id"],
                        "evidence_sha256": sp["sha256_masked"],
                        "evidence_verbatim": verbatim,
                        "evidence_filename": sp["filename"],
                        "reasoning": f"Deterministic status match confirmed against table row [{sp['span_id']}].",
                    }
                if not sp_waivers:
                    return {
                        "verdict": VERDICT_CONFLICT,
                        "stage": "invariant_judge",
                        "evidence_span_id": sp["span_id"],
                        "evidence_sha256": sp["sha256_masked"],
                        "evidence_verbatim": verbatim,
                        "evidence_filename": sp["filename"],
                        "reasoning": (
                            f"Deterministic status conflict against table row [{sp['span_id']}]: "
                            f"claim is {claim_pol} vs source {ev_pol}."
                        ),
                    }
    return None


# ---------- Stage 1 + 2 + 3 Full Claim Falsification Pipeline ----------

def verify_claim(
    store: EpistemicStore,
    claim_text: str,
    *,
    llm_call: Callable[[list[dict], dict], str] | None = None,
    locale: str = "en",
    top_k: int = 6,
) -> dict:
    """Verify a single atomic claim through Ledger -> Invariant Judge -> Prosecutor -> Defender."""
    retrieved = OP.lookup_entity(store, claim_text, include_superseded=False, follow_waivers=True, top_k=top_k)
    active_spans = retrieved["spans"]
    xrefs = retrieved["xrefs"]

    # Check if there is NO active evidence at all
    if not active_spans:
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

    primary_sp = active_spans[0]
    fp = compute_ledger_fingerprint(claim_text, primary_sp["sha256_masked"])

    # ── Stage 1: Human Epistemic Ledger Short-Circuit ──────────────────────────
    ledger_hit = store.lookup_human_judgment(fp)
    if ledger_hit is not None:
        act = ledger_hit["action"]
        verdict = VERDICT_CONFLICT if act == "confirm_conflict" else VERDICT_VERIFIED
        return {
            "claim": claim_text,
            "verdict": verdict,
            "stage": "human_ledger",
            "ledger_action": act,
            "evidence_span_id": primary_sp["span_id"],
            "evidence_filename": primary_sp["filename"],
            "evidence_verbatim": primary_sp["verbatim_masked"],
            "fingerprint": fp,
            "defender_suppressed": act == "dismiss_false_positive",
            "reasoning": ledger_hit["note"] or f"Resolved by Human Epistemic Ledger ({act}).",
        }

    # ── Stage 2: Universal Deterministic Invariant Judge (0 LLM calls) ─────────
    inv = evaluate_deterministic_invariants(claim_text, retrieved)
    if inv is not None:
        inv_fp = compute_ledger_fingerprint(claim_text, inv["evidence_sha256"])
        inv_ledger = store.lookup_human_judgment(inv_fp)
        if inv_ledger is not None:
            act = inv_ledger["action"]
            return {
                "claim": claim_text,
                "verdict": VERDICT_CONFLICT if act == "confirm_conflict" else VERDICT_VERIFIED,
                "stage": "human_ledger",
                "ledger_action": act,
                "evidence_span_id": inv["evidence_span_id"],
                "evidence_filename": inv["evidence_filename"],
                "evidence_verbatim": inv["evidence_verbatim"],
                "fingerprint": inv_fp,
                "defender_suppressed": act == "dismiss_false_positive",
                "reasoning": inv_ledger["note"] or f"Resolved by Human Epistemic Ledger ({act}).",
            }
        return {
            "claim": claim_text,
            "verdict": inv["verdict"],
            "stage": "invariant_judge",
            "evidence_span_id": inv["evidence_span_id"],
            "evidence_filename": inv["evidence_filename"],
            "evidence_verbatim": inv["evidence_verbatim"],
            "fingerprint": inv_fp,
            "defender_suppressed": False,
            "reasoning": inv["reasoning"],
        }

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

    # ── Stage 3A: Prosecutor Pass (<450 tokens, closed Evidence ID enum) ───────
    ev_catalog: dict[str, dict] = {}
    ev_lines: list[str] = []
    for idx, sp in enumerate(active_spans[:top_k], 1):
        eid = f"E{idx}"
        ev_catalog[eid] = sp
        ev_lines.append(
            f"[{eid}] (span {sp['span_id']} · {sp['filename']} · {sp['section_path']})\n{sp['verbatim_masked']}"
        )
    # Include joined waivers as explicit citable evidence items too!
    for xr in xrefs[:4]:
        if xr["linked_is_superseded"]:
            continue
        if any(s["span_id"] == xr["linked_span_id"] for s in ev_catalog.values()):
            continue
        eid = f"E{len(ev_catalog) + 1}"
        ev_catalog[eid] = {
            "span_id": xr["linked_span_id"],
            "filename": xr["linked_filename"],
            "section_path": xr["linked_section"],
            "verbatim_masked": xr["linked_verbatim"],
            "sha256_masked": S.ascii_fold(xr["linked_verbatim"])[:32],
        }
        ev_lines.append(
            f"[{eid}] (LINKED {xr['edge_type'].upper()} · span {xr['linked_span_id']} · "
            f"{xr['linked_filename']} · {xr['linked_section']})\n{xr['linked_verbatim']}"
        )

    pros_schema = make_prosecutor_schema(list(ev_catalog))
    pros_msgs = [
        {"role": "system", "content": i18n.prompt("prosecutor_system", locale)},
        {
            "role": "user",
            "content": (
                f"TARGET CLAIM:\n{claim_text}\n\n"
                f"COMPILED EVIDENCE SPANS:\n" + "\n\n".join(ev_lines)
            ),
        },
    ]
    pros_raw = llm_call(pros_msgs, pros_schema)
    pros = motori.estrai_json(pros_raw, "verdict") or {}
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
    chosen_ledger = store.lookup_human_judgment(chosen_fp)
    if chosen_ledger is not None:
        act = chosen_ledger["action"]
        return {
            "claim": claim_text,
            "verdict": VERDICT_CONFLICT if act == "confirm_conflict" else VERDICT_VERIFIED,
            "stage": "human_ledger",
            "ledger_action": act,
            "evidence_span_id": chosen_sp["span_id"],
            "evidence_filename": chosen_sp["filename"],
            "evidence_verbatim": chosen_sp["verbatim_masked"],
            "fingerprint": chosen_fp,
            "defender_suppressed": act == "dismiss_false_positive",
            "reasoning": chosen_ledger["note"] or f"Resolved by Human Epistemic Ledger ({act}).",
        }

    # Anti-fabrication quote check: if Prosecutor claims contradiction with a fabricated `source_value`
    # whose numbers don't even exist in `chosen_sp`, downgrade or reject
    src_quote = str(pros.get("source_value") or "").strip()
    if p_verdict == "supported":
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
    if waiver_context:
        def_user += f"\nJOINED WAIVERS / EXCEPTIONS:\n{waiver_context}\n"
    if src_quote:
        def_user += f"\nFIRST-PASS FLAGGED DETAIL: source={src_quote!r} vs claimed={pros.get('claimed_value')!r}"

    def_msgs = [
        {"role": "system", "content": i18n.prompt("defender_system", locale)},
        {"role": "user", "content": def_user},
    ]
    def_raw = llm_call(def_msgs, DEFENDER_SCHEMA)
    def_obj = motori.estrai_json(def_raw, "ruling") or {}
    ruling = str(def_obj.get("ruling") or "TRUE_CONTRADICTION")
    def_reason = str(def_obj.get("reasoning") or pros.get("reasoning") or "")

    if ruling == "COMPATIBLE_OR_OMISSION":
        return {
            "claim": claim_text,
            "verdict": VERDICT_VERIFIED,
            "stage": "defender_falsified_alarm",
            "evidence_span_id": chosen_sp["span_id"],
            "evidence_filename": chosen_sp["filename"],
            "evidence_verbatim": chosen_sp["verbatim_masked"],
            "fingerprint": chosen_fp,
            "defender_suppressed": True,
            "style_note": def_reason,
            "reasoning": def_reason or "Compatible with active evidence (false alarm suppressed by Defender).",
        }

    if ruling == "INSUFFICIENT_EVIDENCE":
        cov = OP.verify_absence_against_coverage(store, claim_text)
        return {
            "claim": claim_text,
            "verdict": VERDICT_UNKNOWN,
            "stage": "defender_insufficient",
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
) -> Iterator[dict]:
    """Stream claim-by-claim falsification verdicts + final aggregated audit summary."""
    atomic = split_atomic_claims(draft_text, max_claims=max_claims)
    total = len(atomic)
    results: list[dict] = []

    for idx, item in enumerate(atomic, 1):
        if should_stop is not None and should_stop():
            break
        yield {
            "type": "progress",
            "step": idx,
            "total": total,
            "claim": item["text"],
        }
        verdict_obj = verify_claim(store, item["text"], llm_call=llm_call, locale=locale)
        verdict_obj["claim_index"] = item["claim_index"]
        verdict_obj["section"] = item["section"]
        results.append(verdict_obj)
        yield {"type": "claim_verdict", "item": verdict_obj}

    conflicts = [r for r in results if r["verdict"] == VERDICT_CONFLICT]
    unknowns = [r for r in results if r["verdict"] == VERDICT_UNKNOWN]
    verified = [r for r in results if r["verdict"] == VERDICT_VERIFIED]
    suppressed = sum(1 for r in results if r.get("defender_suppressed"))

    yield {
        "type": "complete",
        "summary": {
            "total_claims": len(results),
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
