"""Verice v0.3 Epistemic Compiler & Falsification Engine (`verice.epistemic`).

Unifies General Document Verification, GRC, and Vulnerability Assessment onto a single
air-gapped SQLite Evidence & Span Graph (`epistemic.sqlite`) with:
- Tier-0 deterministic multi-format compilation (0 LLM calls; up to 50,000 rows per table)
- Tier-1 atomic `<500-token` SLM compilation with deterministic verbatim/number commit gate
- Hybrid symbolic operators + `set_authorizer` read-only SQLite execution
- Prosecutor → Adversarial Defender → Deterministic Invariant Judge falsification loop
- Persistent Human Epistemic Ledger (`confirm_conflict`, `dismiss_false_positive`, `pin_equivalence`)
"""
from .compiler import (
    compile_folder_tier0,
    compile_project_tier0,
    compile_tier0,
    compile_tier1_slice,
    finalize_compilation,
    make_ollama_vision_ocr_fn,
    project_epistemic_path,
    project_raw_file_path,
    render_pdf_page_png,
    run_local_ocr,
    save_project_raw_file,
)
from .falsifier import (
    VERDICT_CONFLICT,
    VERDICT_UNKNOWN,
    VERDICT_VERIFIED,
    audit_draft_stream,
    evaluate_deterministic_invariants,
    scan_draft,
    split_atomic_claims,
    verify_claim,
)
from .operators import (
    EpistemicSQLError,
    EpistemicSQLTimeoutError,
    build_verified_context,
    check_revision_currency,
    follow_waivers_and_xrefs,
    inspect_span,
    inspect_table_window,
    list_tables_schema,
    lookup_entity,
    query_table_sql,
    verify_absence_against_coverage,
    whole_documents_for,
)
from .schema import SCHEMA_VERSION, extract_canonical_quantities, infer_revision_info, normalize_entity_key
from .second_check import SecondCheck, calibrated_threshold
from .store import EpistemicStore, SecretMasker, compute_ledger_fingerprint

__all__ = [
    "EpistemicSQLError",
    "EpistemicSQLTimeoutError",
    "EpistemicStore",
    "SCHEMA_VERSION",
    "SecondCheck",
    "SecretMasker",
    "VERDICT_CONFLICT",
    "VERDICT_UNKNOWN",
    "VERDICT_VERIFIED",
    "audit_draft_stream",
    "build_verified_context",
    "calibrated_threshold",
    "check_revision_currency",
    "compile_folder_tier0",
    "compile_project_tier0",
    "compile_tier0",
    "compile_tier1_slice",
    "compute_ledger_fingerprint",
    "evaluate_deterministic_invariants",
    "extract_canonical_quantities",
    "finalize_compilation",
    "follow_waivers_and_xrefs",
    "infer_revision_info",
    "inspect_span",
    "inspect_table_window",
    "list_tables_schema",
    "lookup_entity",
    "make_ollama_vision_ocr_fn",
    "normalize_entity_key",
    "project_epistemic_path",
    "project_raw_file_path",
    "query_table_sql",
    "render_pdf_page_png",
    "run_local_ocr",
    "save_project_raw_file",
    "scan_draft",
    "split_atomic_claims",
    "verify_absence_against_coverage",
    "verify_claim",
    "whole_documents_for",
]
