# Synthetic Multi-Format Benchmark (Verice v0.3)

This suite checks `verice.epistemic` on multi-document workspaces in **English** and **Italian**. The file formats are real; the content is invented.

## Two Complementary Modes

1. **Public Reproducible Suite (`scripts/benchmark_reali.py` + `corpus_pubblico.json`):**
   Materializes 8 workspaces combining multi-page `.pdf` policies (including scanned pages without text layers), 1,200-row `.xlsx` inventories, `Rev 1` vs `Rev 2` `.docx` procedures with waiver annexes, `.csv` registers, and `trivy.json`, `bandit.json` and `.nmap` outputs, with 17 labeled checks. Two arms:
   - `chunk_rag_baseline`: a hand-written literal matcher over flat text capped at 500 rows. It calls no model: it is not a real RAG system, and it is not Verice v0.2;
   - `verice_epistemic_v3`: SQLite compiler + waiver/revision/scan joins + judge in code, and the Prosecutor/Defender model calls only with `--models`.

   Results at temperature 0: RTX 5080 on 2026-12-28 (two runs per model, same result) and MacBook Pro on 2026-12-29 (one run per model):

   | Arm | Correct | Conflicts found | Valid claims flagged as conflicts | Left undecided |
   |---|---:|---:|---:|---:|
   | Literal matcher | 7/17 | 5/8 | 5/8 | - |
   | Verice, no model | 9/17 | 7/8 | 0/8 | 8/17 |
   | Verice + `qwen3.5:4b`, RTX 5080 | 15/17 | 8/8 | 2/8 | 0/17 |
   | Verice + `qwen3.5:4b`, MacBook Pro | 17/17 | 8/8 | 0/8 | 0/17 |
   | Verice + `qwen3.5:9b`, both | 17/17 | 8/8 | 0/8 | 0/17 |

   On both computers the same 9 checks were decided without a model. The two `qwen3.5:4b` rows differ on two valid claims (`en_03`, key rotation every 30 days; `it_07`, yearly audits), flagged as conflicts only on the RTX 5080. The cause was not investigated, and two answers are too few to compare the computers.

   **Limits.** Most checks swap a number, a unit or a status on a control with an explicit code, and the cases, the labels and the literal matcher were written together with the code they test. 17 checks are too few to estimate accuracy on real documents. Use this suite to notice regressions. An earlier version of the judge scored 17/17 without a model because it approved any claim whose code and number matched, whatever the sentence said ("logs are deleted after 90 days" against "logs are retained for 90 days").

2. **Private Workstation / External SSD Zero-Leak CLI (`python -m verice.bench`):**
   Runs directly against any read-only folder on your machine (for example an external SSD of GRC documentation and vulnerability scans) and outputs **only** SHA-256 corpus fingerprints, structural distributions, compile latencies, citation validity, Defender suppression rates, and paired sign-test p-values — never filenames, paths, or text excerpts:

   ```bash
   .venv/bin/python -m verice.bench --corpus "/Volumes/T7/audit_workspace" --models qwen3.5:4b qwen3.5:9b --out t7_eval.json
   ```
