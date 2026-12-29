#!/usr/bin/env python3
"""Public Multi-Format EN+IT Synthetic Benchmark Runner (`scripts/benchmark_reali.py`).

What it measures: 17 hand-written checks on 8 small workspaces with invented content in real file formats. Most
checks swap a number, a unit or a status on a control that has an explicit code. It is a regression test of
file reading, revisions, units and table rows, not an estimate of accuracy on real documents.

Materializes the 8 multi-format workspaces defined in `docs/misure/reali/corpus_pubblico.json`
into genuine binary `.pdf` (with coordinates + image-only scanned pages), 1,100–1,200 row `.xlsx`,
revisioned `.docx` (`Rev 1` vs `Rev 2` + waiver annexes), `.csv`, `.nmap`, Trivy `.json`, and
Bandit `.json` files, then compares 2 evaluation arms:

1. `verice_epistemic_v3` — Tier-0 Epistemic SQLite Compiler + Deterministic Invariant Judge
   (and Prosecutor -> Adversarial Defender when `--models` are supplied).
2. `chunk_rag_baseline` — A hand-written literal matcher: flat text capped at 500 rows, then the first number
   of the claim against the first number of the best line. It calls no model, so it is neither a real RAG
   system nor Verice v0.2, and beating it says nothing about them.

There is no bare-model arm here; `python -m verice.bench` has one for private folders.

Usage:
    .venv/bin/python scripts/benchmark_reali.py --deterministic-only
    .venv/bin/python scripts/benchmark_reali.py --models qwen3.5:4b qwen3.5:9b --out /tmp/reali_report.json
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Callable

import docx
import openpyxl
import pymupdf

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from verice import bench, epistemic as EP, motori  # noqa: E402

CORPUS_SPEC_PATH = REPO_ROOT / "docs" / "misure" / "reali" / "corpus_pubblico.json"
CHUNK_RAG_ROW_CAP = 500


def _build_scanned_pixmap_png() -> bytes:
    """Create a tiny valid grayscale PNG simulating a non-OCR'd scanned annex page."""
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 120, 160), False)
    pix.clear_with(235)
    return pix.tobytes("png")


def _write_pdf_file(dest: Path, pages: list[str]) -> None:
    doc = pymupdf.open()
    scan_png = _build_scanned_pixmap_png()
    try:
        for page_text in pages:
            page = doc.new_page(width=595, height=842)
            stripped = (page_text or "").strip()
            if not stripped:
                # Genuine image-only scanned page (0 extractable chars, 1 embedded raster image)
                page.insert_image(pymupdf.Rect(72, 72, 520, 760), stream=scan_png)
                continue
            y = 64.0
            for para in stripped.split("\n"):
                line = para.strip()
                if not line:
                    continue
                rect = pymupdf.Rect(64, y, 535, min(y + 90.0, 800.0))
                page.insert_textbox(rect, line, fontsize=11, fontname="helv")
                y += 62.0
        dest.write_bytes(doc.tobytes())
    finally:
        doc.close()


def _write_xlsx_bulk(dest: Path, spec: dict) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(spec.get("sheet") or "Sheet1")
    headers = list(spec["headers"])
    ws.append(headers)

    row_count = int(spec["row_count"])
    special = {int(k): list(v) for k, v in (spec.get("special_rows") or {}).items()}
    is_italian = headers[0].lower() == "codice"

    for idx in range(1, row_count + 1):
        if idx in special:
            ws.append(special[idx])
        elif is_italian:
            ws.append([f"ISO-{idx:04d}", "Generale", "Annuale", "14 giorni", "Attivo"])
        else:
            ws.append([f"AST-{idx:04d}", "Standard", "14 days", "Enabled", "ops@example.com"])

    buf = io.BytesIO()
    wb.save(buf)
    dest.write_bytes(buf.getvalue())


def _write_docx_file(dest: Path, spec: dict) -> None:
    d = docx.Document()
    for kind, text in spec.get("paragraphs", []):
        if kind == "h1":
            d.add_heading(text, level=1)
        elif kind == "h2":
            d.add_heading(text, level=2)
        else:
            d.add_paragraph(text)

    for tbl_rows in spec.get("tables", []):
        if not tbl_rows:
            continue
        cols = len(tbl_rows[0])
        tbl = d.add_table(rows=len(tbl_rows), cols=cols)
        for r_i, row in enumerate(tbl_rows):
            for c_i, val in enumerate(row):
                tbl.cell(r_i, c_i).text = str(val)

    buf = io.BytesIO()
    d.save(buf)
    dest.write_bytes(buf.getvalue())


def materialize_public_cases(
    out_dir: str | Path,
    *,
    spec_path: str | Path = CORPUS_SPEC_PATH,
) -> list[dict]:
    """Materialize all 8 EN+IT workspaces + `manifest_qa.json` into `out_dir`."""
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    materialized: list[dict] = []

    for case in spec["cases"]:
        cid = str(case["id"])
        cdir = base / cid
        cdir.mkdir(parents=True, exist_ok=True)

        for fname, pages in (case.get("pdf_files") or {}).items():
            _write_pdf_file(cdir / fname, list(pages))

        if case.get("xlsx_bulk"):
            xspec = case["xlsx_bulk"]
            _write_xlsx_bulk(cdir / xspec["filename"], xspec)

        for fname, dspec in (case.get("docx_files") or {}).items():
            _write_docx_file(cdir / fname, dspec)

        for fname, content in (case.get("text_files") or {}).items():
            (cdir / fname).write_text(str(content), encoding="utf-8")

        manifest = {
            "case_id": cid,
            "locale": case.get("locale", "en"),
            "title": case.get("title", cid),
            "checks": case.get("checks", []),
        }
        (cdir / "manifest_qa.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        materialized.append({
            "id": cid,
            "locale": case.get("locale", "en"),
            "title": case.get("title", cid),
            "dir": cdir,
            "checks": list(case.get("checks", [])),
        })
    return materialized


# ---------- Baseline Arm: Uncompiled 500-Row-Capped Flat Chunk RAG ----------

_RE_NUM = re.compile(r"(?<![A-Za-z0-9_.-])\d+(?:[.,]\d+)?(?![A-Za-z0-9_.-])")
_RE_CODE = re.compile(r"\b[A-Za-z]{2,8}[-_]\d{1,5}(?:[-_][A-Za-z0-9]+)*\b")
_NEG_WORDS = frozenset({"disabled", "disabilitato", "inactive", "disattivo", "no", "false"})
_POS_WORDS = frozenset({"enabled", "abilitato", "active", "attivo", "yes", "true"})


def _flat_extract_chunks(case_dir: Path) -> list[str]:
    """Simulate legacy uncompiled flat-Markdown chunking (500-row cap, no supersession, no unit norm)."""
    chunks: list[str] = []
    for p in sorted(case_dir.iterdir()):
        if not p.is_file() or p.name == "manifest_qa.json":
            continue
        ext = p.suffix.lower()
        if ext == ".pdf":
            with pymupdf.open(p) as doc:
                for page in doc:
                    txt = (page.get_text("text") or "").strip()
                    if txt:
                        chunks.extend(line.strip() for line in txt.splitlines() if line.strip())
        elif ext == ".xlsx":
            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            try:
                for ws in wb.worksheets:
                    rows = list(ws.iter_rows(values_only=True))
                    if not rows:
                        continue
                    hdr = [str(c or "") for c in rows[0]]
                    # Legacy 500-row cap truncates rows > 500
                    for r in rows[1 : 1 + CHUNK_RAG_ROW_CAP]:
                        chunks.append(
                            " | ".join(f"{hdr[i]}: {r[i]}" for i in range(min(len(hdr), len(r))))
                        )
            finally:
                wb.close()
        elif ext == ".docx":
            d = docx.Document(str(p))
            for para in d.paragraphs:
                if para.text.strip():
                    chunks.append(para.text.strip())
            for tbl in d.tables:
                for row in tbl.rows:
                    chunks.append(" | ".join(c.text.strip() for c in row.cells))
        else:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            chunks.extend(line.strip() for line in txt.splitlines() if line.strip())
    return chunks


def _chunk_rag_verdict(chunks: list[str], claim: str) -> str:
    """Hand-written stand-in, not a RAG system: lexical retriever + literal number/status comparator (no revision rank, no unit norm)."""
    codes = [m.group(0).lower() for m in _RE_CODE.finditer(claim)]
    claim_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", claim.lower())}

    scored: list[tuple[int, int, str]] = []
    for idx, ch in enumerate(chunks):
        low = ch.lower()
        code_hits = sum(4 for c in codes if c in low)
        if codes and code_hits == 0:
            continue
        tok_hits = len(claim_tokens & set(re.findall(r"[a-z0-9]{3,}", low)))
        if code_hits + tok_hits >= 2:
            # Tie-breaker `-idx` prefers earliest alphabetical file (e.g., rev1 before rev2!)
            scored.append((code_hits + tok_hits, -idx, ch))

    if not scored:
        # Without a coverage ledger, naive RAG often guesses VERIFIED/CONFLICT or abstains inconsistently;
        # even granting it COVERAGE_UNKNOWN on zero lexical hits, it still fails >500-row tables,
        # Rev 1 vs Rev 2 supersession, and unit paraphrases (240 min vs 4 h, 1 day vs 24 h).
        return EP.VERDICT_UNKNOWN

    scored.sort(reverse=True)
    best = scored[0][2]
    c_nums = _RE_NUM.findall(claim)
    b_nums = _RE_NUM.findall(best)
    if c_nums and b_nums:
        return EP.VERDICT_VERIFIED if c_nums[0] == b_nums[0] else EP.VERDICT_CONFLICT
    if not c_nums and b_nums:
        # Word numbers like "un giorno" against "24 ore" trigger false literal conflicts
        return EP.VERDICT_CONFLICT

    c_words = set(re.findall(r"[a-zà-öø-ÿ]+", claim.lower()))
    b_words = set(re.findall(r"[a-zà-öø-ÿ]+", best.lower()))
    if (c_words & _POS_WORDS and b_words & _NEG_WORDS) or (c_words & _NEG_WORDS and b_words & _POS_WORDS):
        return EP.VERDICT_CONFLICT
    return EP.VERDICT_VERIFIED


def evaluate_public_benchmark(
    *,
    work_dir: str | Path | None = None,
    models: list[str] = (),
    deterministic_only: bool = False,
    llm_factory: Callable[[str], Callable[[list[dict], dict], str]] | None = None,
) -> dict:
    """Run `verice_epistemic_v3` vs `chunk_rag_baseline` across all 8 cases."""
    t_start = time.perf_counter()
    temp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    try:
        target_dir = Path(temp_ctx.name) if temp_ctx is not None else Path(work_dir)
        cases = materialize_public_cases(target_dir)

        rag_total = 0
        rag_exact = 0
        rag_fp_on_valid = 0
        rag_valid_total = 0
        rag_conflict_hits = 0
        rag_conflict_total = 0

        verice_case_reports: list[dict] = []
        effective_models = ["deterministic_tier0"] if (deterministic_only or not models) else list(models)
        agg_by_model: dict[str, dict[str, Any]] = {
            m: {
                "labeled_checks": 0,
                "exact_hits": 0,
                "valid_total": 0,
                "false_positives": 0,
                "conflict_total": 0,
                "conflict_hits": 0,
                "unknown_total": 0,
                "unknown_hits": 0,
                "wins_vs_chunk_rag": 0,
                "losses_vs_chunk_rag": 0,
            }
            for m in effective_models
        }

        for case in cases:
            chunks = _flat_extract_chunks(case["dir"])
            rag_verdicts: list[str] = []
            for chk in case["checks"]:
                rv = _chunk_rag_verdict(chunks, chk["claim"])
                rag_verdicts.append(rv)
                exp = chk["expected_verdict"]
                rag_total += 1
                if rv == exp:
                    rag_exact += 1
                if exp == EP.VERDICT_VERIFIED:
                    rag_valid_total += 1
                    if rv == EP.VERDICT_CONFLICT:
                        rag_fp_on_valid += 1
                elif exp == EP.VERDICT_CONFLICT:
                    rag_conflict_total += 1
                    if rv == EP.VERDICT_CONFLICT:
                        rag_conflict_hits += 1

            # Evaluate Verice Epistemic v0.3 per case
            store = EP.EpistemicStore(":memory:")
            try:
                for p in sorted(case["dir"].iterdir()):
                    if not p.is_file() or p.name == "manifest_qa.json":
                        continue
                    EP.compile_tier0(
                        store,
                        filename=p.name,
                        data=p.read_bytes(),
                        source_kind="folder",
                        finalize=False,
                    )
                EP.finalize_compilation(store)

                case_arms: dict[str, list[dict]] = {}
                for m_name in effective_models:
                    llm_fn = None
                    if m_name != "deterministic_tier0":
                        llm_fn = (
                            llm_factory(m_name)
                            if llm_factory is not None
                            else _resolve_engine_call(m_name)
                        )
                    m_stats = agg_by_model[m_name]
                    m_verdicts: list[dict] = []
                    for chk, rv in zip(case["checks"], rag_verdicts):
                        res = EP.verify_claim(
                            store,
                            chk["claim"],
                            llm_call=llm_fn,
                            locale=case["locale"],
                        )
                        got = res["verdict"]
                        exp = chk["expected_verdict"]
                        m_verdicts.append({
                            "verdict": got,
                            "expected": exp,
                            "stage": res["stage"],
                            "evidence_span_id": res["evidence_span_id"],
                        })
                        m_stats["labeled_checks"] += 1
                        if got == exp:
                            m_stats["exact_hits"] += 1
                        if exp == EP.VERDICT_VERIFIED:
                            m_stats["valid_total"] += 1
                            if got == EP.VERDICT_CONFLICT:
                                m_stats["false_positives"] += 1
                        elif exp == EP.VERDICT_CONFLICT:
                            m_stats["conflict_total"] += 1
                            if got == EP.VERDICT_CONFLICT:
                                m_stats["conflict_hits"] += 1
                        elif exp == EP.VERDICT_UNKNOWN:
                            m_stats["unknown_total"] += 1
                            if got == EP.VERDICT_UNKNOWN:
                                m_stats["unknown_hits"] += 1

                        if got == exp and rv != exp:
                            m_stats["wins_vs_chunk_rag"] += 1
                        elif rv == exp and got != exp:
                            m_stats["losses_vs_chunk_rag"] += 1
                    case_arms[m_name] = m_verdicts

                verice_case_reports.append({
                    "case_id": case["id"],
                    "locale": case["locale"],
                    "summary": store.summary(),
                    "chunk_rag_verdicts": rag_verdicts,
                    "verice_runs": case_arms,
                })
            finally:
                store.close()

        arms_summary: dict[str, Any] = {
            "chunk_rag_baseline": {
                "labeled_checks": rag_total,
                "exact_accuracy": round(rag_exact / max(1, rag_total), 4),
                "conflict_recall": round(rag_conflict_hits / max(1, rag_conflict_total), 4),
                "false_positive_rate_on_valid": round(rag_fp_on_valid / max(1, rag_valid_total), 4),
            },
            "verice_epistemic_v3": {},
        }
        for m_name, st in agg_by_model.items():
            tot = max(1, st["labeled_checks"])
            arms_summary["verice_epistemic_v3"][m_name] = {
                "labeled_checks": st["labeled_checks"],
                "exact_accuracy": round(st["exact_hits"] / tot, 4),
                "conflict_recall": round(st["conflict_hits"] / max(1, st["conflict_total"]), 4),
                "false_positive_rate_on_valid": round(st["false_positives"] / max(1, st["valid_total"]), 4),
                "coverage_unknown_accuracy": round(st["unknown_hits"] / max(1, st["unknown_total"]), 4),
                "wins_vs_chunk_rag": st["wins_vs_chunk_rag"],
                "losses_vs_chunk_rag": st["losses_vs_chunk_rag"],
                "sign_test_p_vs_chunk_rag": bench.exact_two_sided_sign_test_p(
                    st["wins_vs_chunk_rag"], st["losses_vs_chunk_rag"]
                ),
            }

        return {
            "schema_version": "verice-public-reali-0.3",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "wall_clock_s": round(time.perf_counter() - t_start, 3),
            "cases_evaluated": len(cases),
            "arms": arms_summary,
            "cases": verice_case_reports,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def _resolve_engine_call(model_name: str) -> Callable[[list[dict], dict], str]:
    discovered = motori.scopri()
    engine = next((m for m in discovered if model_name in m.modelli), None)
    if engine is None:
        engine = discovered[0] if discovered else motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")

    def _call(msgs: list[dict], schema: dict) -> str:
        txt, _ = motori.chat_completa(engine, model_name, msgs, temperatura=0.0, max_token=480, schema=schema)
        return txt

    return _call


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Verice v0.3 public multi-format EN+IT evaluation.")
    parser.add_argument("--materialize-only", default=None, help="Materialize the 8 workspaces into a folder and exit.")
    parser.add_argument("--work-dir", default=None, help="Keep materialized files in this directory.")
    parser.add_argument("--models", nargs="*", default=[], help="Local LLM tags to benchmark alongside Tier-0.")
    parser.add_argument("--deterministic-only", action="store_true", help="Run deterministic Tier-0 + Invariant Judge.")
    parser.add_argument("--out", default=None, help="Write JSON evaluation report to this path.")
    args = parser.parse_args(argv)

    if args.materialize_only:
        cases = materialize_public_cases(args.materialize_only)
        print(json.dumps({"materialized_cases": len(cases), "dir": str(args.materialize_only)}, indent=2))
        return 0

    report = evaluate_public_benchmark(
        work_dir=args.work_dir,
        models=args.models,
        deterministic_only=args.deterministic_only,
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered + "\n", encoding="utf-8")
        print(f"Report saved to {out_p.resolve()}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
