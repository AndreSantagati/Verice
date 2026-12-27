# Real-World Multi-Format Evaluation Protocol (Verice v0.3)

This suite evaluates **Harness 3.0 (`verice.epistemic`)** against realistic, unedited-format multi-document workspaces in **English** and **Italian** — eliminating the synthetic prose overfitting of `v0.2` (`giudice_tabellare.py`).

## Two Complementary Modes

1. **Public Reproducible Multi-Format Suite (`scripts/benchmark_reali.py` + `corpus_pubblico.json`):**
   Materializes 8 real-format workspaces combining multi-page `.pdf` policies (including scanned pages without text layers), 1,200-row multi-sheet `.xlsx` asset & control inventories, `Rev 1` vs `Rev 2` `.docx` procedures with Annex waivers, `.csv` registers, and real-format `trivy.json`, `bandit.json`, and `.nmap` outputs in English (`en`) and Italian (`it`).
   Compares three arms on identical local models (`temperature = 0.0`):
   - `bare_model`: truncated raw document concatenation;
   - `chunk_rag_baseline`: lexical top-k paragraph retrieval + single-pass critic;
   - `verice_epistemic_v3`: Two-Tier Epistemic SQLite Compiler + 1-hop waiver/revision/scan joins + `Invariant Judge → Prosecutor → Adversarial Defender`.

2. **Private Workstation / External SSD Zero-Leak CLI (`python -m verice.bench`):**
   Runs directly against any read-only folder on your machine (for example an external SSD of GRC documentation and vulnerability scans) and outputs **only** SHA-256 corpus fingerprints, structural distributions, compile latencies, citation validity, Defender suppression rates, and paired sign-test p-values — never filenames, paths, or text excerpts:

   ```bash
   .venv/bin/python -m verice.bench --corpus "/Volumes/T7/audit_workspace" --models qwen3.5:4b qwen3.5:9b --out t7_eval.json
   ```
