"""Zero-Leak Local Real-World Benchmark CLI (`python -m verice.bench`).

Designed to run directly on an analyst's workstation against private folders (e.g. an external SSD
of confidential GRC policies, spreadsheets, and vulnerability scans) and emit ONLY aggregate,
zero-leak JSON metrics:
- SHA-256 corpus fingerprint
- Document type, page, table, row, claim, xref, and coverage-gap distributions
- Tier-0 and Tier-1 compilation speeds & deterministic commit-gate rejection rates
- Ground-truth audit recall, false-positive rate on valid statements, Defender false-alarm
  suppression rate, citation validity rate, and exact paired two-sided sign-test p-values when an
  optional `manifest_qa.json` is present.

NEVER writes filenames, file paths, document snippets, entity codes, or model text into `--out`.
Pure Python 3.11+ stdlib + core `verice` modules (zero imports from `verice.vestiti`).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import time
from typing import Any, Callable

from . import epistemic as EP
from . import indice_progetto, motori

BENCH_SCHEMA_VERSION = "verice-bench-0.3"


def exact_two_sided_sign_test_p(wins_a: int, wins_b: int) -> float:
    """Exact two-sided binomial sign-test p-value (p = 0.5) without external scipy dependency."""
    n = int(wins_a) + int(wins_b)
    if n <= 0:
        return 1.0
    k = min(int(wins_a), int(wins_b))
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2.0 ** n)
    return min(1.0, round(2.0 * tail, 6))


def compute_corpus_fingerprint(files: list[dict]) -> str:
    """Order-independent SHA-256 fingerprint over `(hashed_relpath, content_sha256)` pairs."""
    h = hashlib.sha256()
    records = []
    for item in files:
        rel_hash = hashlib.sha256(item["rel"].encode("utf-8")).hexdigest()
        content_hash = hashlib.sha256(Path(item["percorso"]).read_bytes()).hexdigest()
        records.append(f"{rel_hash}:{content_hash}")
    for rec in sorted(records):
        h.update(rec.encode("ascii") + b"\n")
    return h.hexdigest()


def assert_zero_leak_report(report: dict, forbidden_literals: list[str]) -> None:
    """Fail closed before saving if any path, filename, or canary string appears in the report JSON."""
    serialized = json.dumps(report, ensure_ascii=False)
    for lit in forbidden_literals:
        clean = (lit or "").strip()
        if len(clean) >= 4 and clean in serialized:
            raise RuntimeError("Zero-leak invariant violated: sensitive literal detected in benchmark report.")


def _bare_model_verdict(
    raw_corpus_concat: str,
    claim_text: str,
    llm_call: Callable[[list[dict], dict], str],
) -> str:
    """Baseline bare-model verifier over truncated raw text (simulates uncompiled local LLM usage)."""
    schema = {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": ["VERIFIED", "CONFIRMED_CONFLICT", "COVERAGE_UNKNOWN"],
            }
        },
        "required": ["verdict"],
        "additionalProperties": False,
    }
    msgs = [
        {
            "role": "system",
            "content": (
                "Given the reference documents below, classify the target claim as VERIFIED, "
                "CONFIRMED_CONFLICT, or COVERAGE_UNKNOWN. Return JSON only."
            ),
        },
        {
            "role": "user",
            "content": f"DOCUMENTS:\n{raw_corpus_concat[:18000]}\n\nCLAIM:\n{claim_text}",
        },
    ]
    raw = llm_call(msgs, schema)
    parsed = motori.estrai_json(raw, "verdict") or {}
    v = str(parsed.get("verdict") or "COVERAGE_UNKNOWN")
    return v if v in (EP.VERDICT_VERIFIED, EP.VERDICT_CONFLICT, EP.VERDICT_UNKNOWN) else EP.VERDICT_UNKNOWN


def run_corpus_benchmark(
    corpus_dir: str | Path,
    *,
    models: list[str] = (),
    manifest_path: str | Path | None = None,
    deterministic_only: bool = False,
    tier1_sample_spans: int = 10,
    llm_factory: Callable[[str], Callable[[list[dict], dict], str]] | None = None,
) -> dict:
    """Compile `corpus_dir` in-memory (read-only) and return a strictly zero-leak aggregate report."""
    root = indice_progetto.valida_cartella_locale(str(corpus_dir))
    scan = indice_progetto.scansiona_cartella_locale(root)
    eval_files = [
        f for f in scan["file"]
        if Path(f["rel"]).name.lower() != "manifest_qa.json"
    ]
    fingerprint = compute_corpus_fingerprint(eval_files)

    manifest_items: list[dict] = []
    cand_manifest = Path(manifest_path) if manifest_path else (root / "manifest_qa.json")
    if cand_manifest.is_file():
        loaded = json.loads(cand_manifest.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("checks"), list):
            manifest_items = [x for x in loaded["checks"] if isinstance(x, dict)]
        elif isinstance(loaded, list):
            manifest_items = [x for x in loaded if isinstance(x, dict)]

    t0_start = time.perf_counter()
    store = EP.EpistemicStore(":memory:")
    forbidden: list[str] = [str(root), root.name]
    raw_concat_parts: list[str] = []

    try:
        for item in eval_files:
            rel = item["rel"]
            forbidden.append(rel)
            forbidden.append(Path(rel).stem)
            raw_bytes = Path(item["percorso"]).read_bytes()
            if not raw_bytes:
                continue
            did = "doc_" + hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]
            EP.compile_tier0(
                store,
                filename=rel,
                data=raw_bytes,
                doc_id=did,
                source_kind="folder",
                mtime=float(item["mtime_ns"]) / 1e9,
                finalize=False,
            )
            if len(raw_concat_parts) < 12:
                try:
                    raw_concat_parts.append(raw_bytes.decode("utf-8", errors="ignore")[:3000])
                except Exception:  # noqa: BLE001
                    pass

        post = EP.finalize_compilation(store)
        tier0_ms = round((time.perf_counter() - t0_start) * 1000.0, 2)
        summary = store.summary()

        with store._lock:
            type_rows = store.db.execute(
                "SELECT doc_type, COUNT(*) AS c FROM documents GROUP BY doc_type ORDER BY doc_type"
            ).fetchall()
            valid_span_ids = {
                r[0] for r in store.db.execute("SELECT span_id FROM spans").fetchall()
            }
        doc_types_dist = {str(r["doc_type"]): int(r["c"]) for r in type_rows}

        # Synthetic self-consistency probes derived from observed table claims if no manifest_qa.json is supplied
        auto_probes: list[dict] = []
        if not manifest_items:
            with store._lock:
                obs = store.db.execute(
                    """
                    SELECT entity_key, attribute, value_raw
                    FROM claims
                    WHERE origin IN ('observed_table', 'observed_scan') AND is_superseded = 0
                    LIMIT 20
                    """
                ).fetchall()
            for r in obs:
                auto_probes.append({
                    "claim": f"{r['entity_key']} {r['attribute']} is {r['value_raw']}.",
                    "expected": None,
                })

        checks_to_run = [
            {
                "claim": str(m.get("claim") or ""),
                "expected": m.get("expected_verdict") or m.get("expected"),
            }
            for m in (manifest_items or auto_probes)
            if str(m.get("claim") or "").strip()
        ]
        for chk in checks_to_run:
            forbidden.append(chk["claim"])

        effective_models = ["deterministic_tier0"] if (deterministic_only or not models) else list(models)
        model_runs: list[dict] = []
        raw_concat = "\n\n".join(raw_concat_parts)

        for model_name in effective_models:
            llm_fn = None
            if model_name != "deterministic_tier0":
                if llm_factory is not None:
                    llm_fn = llm_factory(model_name)
                else:
                    llm_fn = _default_local_llm_fn(model_name)

            run_start = time.perf_counter()
            t1_stats = {"spans_processed": 0, "claims_accepted": 0, "claims_rejected_by_gate": 0}
            t1_ms = 0.0
            if llm_fn is not None and tier1_sample_spans > 0:
                t1_t0 = time.perf_counter()
                t1_stats = EP.compile_tier1_slice(store, llm_call=llm_fn, max_spans=tier1_sample_spans)
                t1_ms = round((time.perf_counter() - t1_t0) * 1000.0, 2)

            verdicts: list[dict] = []
            bare_verdicts: list[str] = []
            for chk in checks_to_run:
                v = EP.verify_claim(store, chk["claim"], llm_call=llm_fn)
                verdicts.append(v)
                if llm_fn is not None and chk["expected"] in (
                    EP.VERDICT_VERIFIED, EP.VERDICT_CONFLICT, EP.VERDICT_UNKNOWN
                ):
                    bare_verdicts.append(_bare_model_verdict(raw_concat, chk["claim"], llm_fn))

            wall_s = round(time.perf_counter() - run_start, 3)
            cited = [v["evidence_span_id"] for v in verdicts if v.get("evidence_span_id")]
            valid_citations = sum(1 for sid in cited if sid in valid_span_ids)
            suppressed = sum(1 for v in verdicts if v.get("defender_suppressed"))
            conflicts = sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_CONFLICT)

            run_entry: dict[str, Any] = {
                "model": model_name,
                "wall_clock_s": wall_s,
                "tier1_spans_processed": t1_stats["spans_processed"],
                "tier1_claims_accepted": t1_stats["claims_accepted"],
                "tier1_claims_rejected": t1_stats["claims_rejected_by_gate"],
                "tier1_ms_total": t1_ms,
                "claims_evaluated": len(verdicts),
                "invariant_resolved": sum(1 for v in verdicts if v["stage"] == "invariant_judge"),
                "confirmed_conflicts": conflicts,
                "coverage_unknowns": sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_UNKNOWN),
                "verified_claims": sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_VERIFIED),
                "defender_suppressed_count": suppressed,
                "defender_suppression_rate": round(
                    suppressed / max(1, suppressed + conflicts), 4
                ),
                "citation_validity_rate": round(valid_citations / len(cited), 4) if cited else 1.0,
            }

            labeled = [
                (chk["expected"], v["verdict"], idx)
                for idx, (chk, v) in enumerate(zip(checks_to_run, verdicts))
                if chk["expected"] in (EP.VERDICT_VERIFIED, EP.VERDICT_CONFLICT, EP.VERDICT_UNKNOWN)
            ]
            if labeled:
                exp_conflicts = [x for x in labeled if x[0] == EP.VERDICT_CONFLICT]
                exp_verified = [x for x in labeled if x[0] == EP.VERDICT_VERIFIED]
                exp_unknown = [x for x in labeled if x[0] == EP.VERDICT_UNKNOWN]
                verice_exact = sum(1 for exp, got, _ in labeled if exp == got)

                run_entry["ground_truth"] = {
                    "labeled_checks": len(labeled),
                    "exact_accuracy": round(verice_exact / len(labeled), 4),
                    "conflict_recall": (
                        round(sum(1 for _, got, _ in exp_conflicts if got == EP.VERDICT_CONFLICT) / len(exp_conflicts), 4)
                        if exp_conflicts else None
                    ),
                    "false_positive_rate_on_valid": (
                        round(sum(1 for _, got, _ in exp_verified if got == EP.VERDICT_CONFLICT) / len(exp_verified), 4)
                        if exp_verified else None
                    ),
                    "coverage_unknown_accuracy": (
                        round(sum(1 for _, got, _ in exp_unknown if got == EP.VERDICT_UNKNOWN) / len(exp_unknown), 4)
                        if exp_unknown else None
                    ),
                }

                if bare_verdicts and len(bare_verdicts) == len(labeled):
                    wins_verice = 0
                    wins_bare = 0
                    bare_fp = 0
                    bare_conflict_hits = 0
                    for (exp, got_v, _), got_b in zip(labeled, bare_verdicts):
                        v_ok = got_v == exp
                        b_ok = got_b == exp
                        if v_ok and not b_ok:
                            wins_verice += 1
                        elif b_ok and not v_ok:
                            wins_bare += 1
                        if exp == EP.VERDICT_VERIFIED and got_b == EP.VERDICT_CONFLICT:
                            bare_fp += 1
                        if exp == EP.VERDICT_CONFLICT and got_b == EP.VERDICT_CONFLICT:
                            bare_conflict_hits += 1

                    run_entry["ground_truth"]["paired_vs_bare_model"] = {
                        "bare_exact_accuracy": round(
                            sum(1 for (exp, _, _), gb in zip(labeled, bare_verdicts) if exp == gb) / len(labeled), 4
                        ),
                        "bare_conflict_recall": (
                            round(bare_conflict_hits / len(exp_conflicts), 4) if exp_conflicts else None
                        ),
                        "bare_false_positive_rate_on_valid": (
                            round(bare_fp / len(exp_verified), 4) if exp_verified else None
                        ),
                        "verice_wins": wins_verice,
                        "bare_wins": wins_bare,
                        "sign_test_p_value": exact_two_sided_sign_test_p(wins_verice, wins_bare),
                    }

            model_runs.append(run_entry)

        report = {
            "schema_version": BENCH_SCHEMA_VERSION,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "corpus_fingerprint_sha256": fingerprint,
            "corpus_stats": {
                "files_compiled": summary["documents"],
                "doc_types_distribution": doc_types_dist,
                "active_documents": summary["active_documents"],
                "superseded_documents": summary["superseded_documents"],
                "spans_total": summary["spans"],
                "tables_total": summary["tables"],
                "materialized_rows_total": summary["materialized_rows"],
                "claims_observed_total": summary["claims"],
                "xrefs_total": summary["xrefs"],
                "security_xrefs": post["security_xrefs"],
                "coverage_gaps_total": summary["coverage_gaps_total"],
                "coverage_gaps_unresolved": summary["coverage_gaps_unresolved"],
                "tier0_compile_ms": tier0_ms,
            },
            "model_runs": model_runs,
        }
        assert_zero_leak_report(report, forbidden)
        return report
    finally:
        store.close()


def _default_local_llm_fn(model_name: str) -> Callable[[list[dict], dict], str]:
    discovered = motori.scopri()
    engine = next((m for m in discovered if model_name in m.modelli), None)
    if engine is None:
        engine = discovered[0] if discovered else motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")

    def _call(msgs: list[dict], schema: dict) -> str:
        txt, _ = motori.chat_completa(engine, model_name, msgs, temperatura=0.0, max_token=480, schema=schema)
        return txt

    return _call


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m verice.bench",
        description="Zero-leak local Epistemic Compiler & Falsification benchmark runner.",
    )
    parser.add_argument("--corpus", required=True, help="Read-only local folder to evaluate.")
    parser.add_argument("--models", nargs="*", default=[], help="Local model tags (e.g. qwen3.5:4b qwen3.5:9b).")
    parser.add_argument("--manifest", default=None, help="Optional ground-truth manifest_qa.json.")
    parser.add_argument("--out", default=None, help="Output path for aggregate zero-leak JSON report.")
    parser.add_argument("--deterministic-only", action="store_true", help="Run Tier-0 + Invariant Judge only (0 LLM calls).")
    parser.add_argument("--tier1-spans", type=int, default=10, help="Sampled prose spans for Tier-1 timing.")
    args = parser.parse_args(argv)

    report = run_corpus_benchmark(
        args.corpus,
        models=args.models,
        manifest_path=args.manifest,
        deterministic_only=args.deterministic_only,
        tier1_sample_spans=args.tier1_spans,
    )
    formatted = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(formatted + "\n", encoding="utf-8")
    else:
        print(formatted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
