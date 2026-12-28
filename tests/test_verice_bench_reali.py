"""Tests for Milestone 2: Public Multi-Format EN+IT Evaluation & Zero-Leak Workstation CLI."""
from __future__ import annotations

import ast
import importlib.util
import io
import json
from pathlib import Path

import openpyxl
import pytest

from verice import bench, epistemic as EP

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "benchmark_reali.py"


def _load_benchmark_reali():
    spec = importlib.util.spec_from_file_location("benchmark_reali", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_python311_syntax_bench_and_public_runner():
    for path in (REPO_ROOT / "src" / "verice" / "bench.py", SCRIPT_PATH):
        src = path.read_text(encoding="utf-8")
        ast.parse(src, filename=str(path), feature_version=(3, 11))


def test_exact_two_sided_sign_test_p_values():
    assert bench.exact_two_sided_sign_test_p(0, 0) == 1.0
    assert bench.exact_two_sided_sign_test_p(5, 5) == 1.0
    assert bench.exact_two_sided_sign_test_p(10, 0) == pytest.approx(0.001953, abs=1e-5)
    assert bench.exact_two_sided_sign_test_p(9, 1) < 0.025


def test_public_multiformat_en_it_benchmark_never_wrong_without_a_model(tmp_path):
    mod = _load_benchmark_reali()
    report = mod.evaluate_public_benchmark(work_dir=tmp_path / "materialized", deterministic_only=True)

    assert report["cases_evaluated"] == 8
    v3 = report["arms"]["verice_epistemic_v3"]["deterministic_tier0"]
    rag = report["arms"]["chunk_rag_baseline"]

    assert v3["labeled_checks"] == 17
    # Without a model the judge may abstain (the model decides those claims), but it must never be wrong
    runs = [v for c in report["cases"] for v in c["verice_runs"]["deterministic_tier0"]]
    assert all(v["verdict"] in (v["expected"], EP.VERDICT_UNKNOWN) for v in runs)
    assert sum(v["verdict"] == v["expected"] for v in runs) >= 9
    assert v3["conflict_recall"] >= 0.85
    assert v3["false_positive_rate_on_valid"] == 0.0
    assert v3["coverage_unknown_accuracy"] == 1.0

    # The hand-written literal matcher fails >500-row XLSX rows, Rev1/Rev2 supersession, and unit norms
    assert rag["exact_accuracy"] < 0.55
    assert rag["false_positive_rate_on_valid"] >= 0.5

    # Verify Case 1 recorded an actual scanned_page_unocred coverage gap on page 3
    case1 = next(c for c in report["cases"] if c["case_id"] == "en_01_nis2_incident_and_scanned_annex")
    assert case1["summary"]["coverage_gaps_unresolved"] >= 1

    # Verify Case 2 materialized all 1,200 spreadsheet rows into SQLite without truncation
    case2 = next(c for c in report["cases"] if c["case_id"] == "en_02_enterprise_1200_row_xlsx_inventory")
    assert case2["summary"]["materialized_rows"] == 1200


def test_zero_leak_workstation_cli_never_emits_filenames_paths_or_claims(tmp_path):
    canary_folder = tmp_path / "CONFIDENTIAL_T7_VAULT_9921"
    canary_folder.mkdir()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PrivateControls"
    ws.append(["Control_ID", "Window", "Status"])
    ws.append(["CANARY-7788", "4 hours", "Enabled"])
    ws.append(["CANARY-8899", "30 days", "Disabled"])
    buf = io.BytesIO()
    wb.save(buf)
    (canary_folder / "acme_secret_audit_2026.xlsx").write_bytes(buf.getvalue())

    (canary_folder / "internal_pentest_notes.md").write_text(
        "# Confidential Scope\n\nControl CANARY-7788 requires log shipping within 4 hours.\n",
        encoding="utf-8",
    )
    manifest = {
        "checks": [
            {
                "claim": "Control CANARY-7788 requires log shipping within 240 minutes.",
                "expected_verdict": "VERIFIED",
            },
            {
                "claim": "Control CANARY-8899 Status is Enabled.",
                "expected_verdict": "CONFIRMED_CONFLICT",
            },
        ]
    }
    (canary_folder / "manifest_qa.json").write_text(json.dumps(manifest), encoding="utf-8")

    out_json = tmp_path / "zero_leak_out.json"
    rc = bench.main([
        "--corpus", str(canary_folder),
        "--deterministic-only",
        "--out", str(out_json),
    ])
    assert rc == 0
    raw_out = out_json.read_text(encoding="utf-8")

    for forbidden_token in (
        "CONFIDENTIAL_T7_VAULT_9921",
        "acme_secret_audit_2026",
        "internal_pentest_notes",
        "PrivateControls",
        "CANARY-7788",
        "CANARY-8899",
        "log shipping",
    ):
        assert forbidden_token not in raw_out

    parsed = json.loads(raw_out)
    assert parsed["schema_version"] == bench.BENCH_SCHEMA_VERSION
    assert len(parsed["corpus_fingerprint_sha256"]) == 64
    assert parsed["corpus_stats"]["files_compiled"] == 2
    run = parsed["model_runs"][0]
    assert run["ground_truth"]["exact_accuracy"] == 1.0
    assert run["citation_validity_rate"] == 1.0


def test_zero_leak_guard_fails_closed_and_paired_bare_comparison_works(tmp_path):
    with pytest.raises(RuntimeError, match="Zero-leak invariant violated"):
        bench.assert_zero_leak_report({"leak": "secret_client_policy.pdf"}, ["secret_client_policy.pdf"])

    ws_dir = tmp_path / "paired_eval"
    ws_dir.mkdir()
    (ws_dir / "policy.csv").write_text(
        "Control,Threshold,Status\nCT-10,24 hours,Enabled\nCT-11,48 hours,Enabled\nCT-12,7 days,Disabled\n",
        encoding="utf-8",
    )
    (ws_dir / "manifest_qa.json").write_text(
        json.dumps([
            {"claim": "Control CT-10 Threshold is 1 day.", "expected_verdict": "VERIFIED"},
            {"claim": "Control CT-11 Threshold is 2 days.", "expected_verdict": "VERIFIED"},
            {"claim": "Control CT-12 Status is Enabled.", "expected_verdict": "CONFIRMED_CONFLICT"},
        ]),
        encoding="utf-8",
    )

    # Simulate a sycophantic bare model that flags every paraphrase as CONFIRMED_CONFLICT
    def fake_llm_factory(_model_name: str):
        def _call(_msgs: list[dict], schema: dict) -> str:
            if "claims" in schema.get("properties", {}):
                return json.dumps({"claims": []})
            return json.dumps({"verdict": EP.VERDICT_CONFLICT})
        return _call

    rep = bench.run_corpus_benchmark(
        ws_dir,
        models=["mock-slm:4b"],
        llm_factory=fake_llm_factory,
    )
    gt = rep["model_runs"][0]["ground_truth"]
    assert gt["exact_accuracy"] == 1.0
    assert gt["false_positive_rate_on_valid"] == 0.0
    paired = gt["paired_vs_bare_model"]
    assert paired["bare_false_positive_rate_on_valid"] == 1.0
    assert paired["verice_wins"] == 2
    assert paired["bare_wins"] == 0
