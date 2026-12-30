English | [Italiano](README.it.md)

# Verice

Verice is a local, verifiable epistemic workbench and MCP server for confidential documents, GRC
audits and vulnerability assessment. It runs entirely on your computer: the app listens only on
`127.0.0.1` and talks only to model engines on the same machine (Ollama, LM Studio,
`llama-server`). Instead of asking a small model to read raw files directly, Verice compiles your
workspace into a local SQLite epistemic store (`epistemic.sqlite`) and runs deterministic Python
checks for tables, revisions, waivers, secret masking, coverage gaps and risk matrices.

You get Verified Chat & Projects with a Split-Pane Source Inspector, the GRC Risk Report, the
Vulnerability Scanner, `.xlsx`/`.docx`/`.md` audit workpaper export and a local MCP server out of
the box.

Verifiable means every claim links back to a source span, table row or finding (`[S1]`,
`[T1:r12]`, `[F1]`) and unverified regions are surfaced explicitly as `COVERAGE_UNKNOWN` — the
final judgement always stays with a person.

Version v0.3.0. Bilingual interface: English by default, with full Italian parity (`EN` / `IT`).

## What it is

- **Local and loopback only.** The server binds to `127.0.0.1`; model URLs that are not
  loopback are rejected in code; HTTP clients use `trust_env=False`, so a system proxy cannot
  reroute traffic. Workspace SQLite databases and stored raw files use `0o600` permissions. No
  telemetry, no CDN: every page asset ships in the repository.
- **Two-tier Epistemic SQLite Compiler.** Tier-0 runs in Python with `0` LLM calls: it indexes
  prose spans with PDF bounding boxes, materializes full `.xlsx` and `.csv` tables (up to 50,000
  rows per sheet) into queryable SQLite tables, resolves document revision chains (`Rev 1` vs
  `Rev 2`), joins waiver references, masks secrets before storage and records coverage gaps (such
  as non-OCR scanned pages). Tier-1 optionally runs bounded (`< 500` tokens) local model
  extractions with a verbatim and numeric commit gate.
- **Falsification before trust.** Candidate claims pass through a 3-stage pipeline: the
  workspace's persistent Human Epistemic Ledger, a deterministic Invariant & SQL Judge (unit
  normalization, revision supersession, waiver joins, coverage gating) and, only for unresolved
  paraphrases, a Prosecutor/Defender check on the local model.
- **Internet only on request.** The public model catalogue and Hugging Face search are off by
  default; they work only after you enable them and click.
- **Tools as plugins.** Domain tools live in folders with a `manifest.json` and a `plugin.py`
  (see [docs/GUIDA.md](docs/GUIDA.md)).

## What you get by default

**Split-Pane Epistemic Workbench (Chat and Projects)**
- Left pane: Verified Ask with a live Coverage Receipt pill, clickable citation badges (`[S1]`,
  `[T1:r12]`, `[F1]`), rolling compression of long conversations, stepped context window
  (`num_ctx` 8k, 16k, 32k on Ollama) and Reasoning toggle.
- Right pane (Source Inspector): rendered PDF page preview with SVG bounding-box highlight,
  materialized SQLite table viewer + sandboxed Read-Only SQL Explorer, Falsification Audit panel
  with 1-click analyst triage (`Confirm` / `Dismiss` saved to the Human Ledger), opt-in Local OCR
  for scanned pages and 1-click Workpaper Export (`.xlsx`, `.docx`, `.md`).
- Projects: link a local folder in strict read-only mode or upload `.pdf` (including
  owner-password AES standards), `.docx`, `.xlsx`, `.csv`, `.md`, code and scanner reports, with
  incremental `mtime`/SHA-256 compilation, document graph and BM25 retrieval.

**Documents: GRC risk report**
- Four built-in methodologies: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Methodologies with a risk matrix and without one (compliance checks in the style of
  GDPR, EU AI Act or NIS2).
- A guided assistant creates a new methodology from a PDF, DOCX or MD file, or from text.
- Phased execution and draft review mode backed by the Epistemic Falsification Engine.

**Vulnerability Scanner**
- Deterministic rules and Python AST checks over code, configuration files and tool reports
  (`nmap`, `bandit`, `semgrep`, `trivy`), streaming up to 2,000 files into a local SQLite Evidence
  & Asset Graph with masked SHA-256 receipts, cross-engine deduplication and multi-hop risk chains.
- Optional offline local engines (`bandit`, `semgrep`, `trivy`) on explicit user request, plus
  Valid-Set JSON Schema synthesis and the built-in Evidence Graph console.

**Local LLM Recorder** (Advanced Mode only)
- Bounded SQLite audit log (up to 500 recent calls) storing only masked metadata, prompt
  SHA-256 hashes, token counts, speed and schema/confidence flags — never full prompt or
  response text.

## Local MCP Server and External Corpus CLI

Verice exposes its Epistemic SQLite Store and Falsification Engine over the Model Context Protocol
(`JSON-RPC 2.0` on `stdio` and loopback `POST /api/mcp`) with 5 read-only/workspace tools
(`verice_list_workspaces`, `verice_compile_folder`, `verice_query_sql`,
`verice_lookup_evidence`, `verice_verify_claims`; human judgments can only be recorded from the
Verice interface). An MCP client can only read folders you chose: those linked to a Project in Verice
and, over `stdio`, those you pass with `--allow-folder`, subfolders included. It can also read every
Verice Project, so connect only programs you trust. There is also a zero-leak benchmark CLI for
external drives that outputs only aggregate metrics and SHA-256 hashes:

```
python -m verice --mcp
python -m verice --mcp --allow-folder /path/to/audits
python -m verice.bench --corpus /Volumes/T7/audit_corpus --out report.json
```

## What to expect from your computer

| Use | With a 16 GB graphics card or a 24 GB Mac | CPU only, 16 GB of RAM |
|---|---|---|
| Compiling documents & SQL | Seconds, 0 model calls | Seconds, 0 model calls |
| Risk report | Yes: 7-10 minutes with Gemma 4 26B | Leave it running: about 55 minutes with Gemma 4 E4B |
| Chat & falsification | Yes | Yes, if short: recommended small models write 10-24 tokens per second |
| Unstructured extraction | Needs checking | Only a proposal, always to be confirmed |

Where these numbers come from:
- Compiling documents: on a desktop PC, about 1 second for a 10,000-row table and about 11 seconds for
  3,000 paragraphs of text. Large projects take longer, only the first time.
- Report: three runs on an RTX 5080, one on an M5 Pro Mac and one on the CPU alone, on a
  desktop PC limited to 8 threads: a laptop may take longer. Gemma 4 E4B on the CPU met 6
  quality criteria out of 8, the 26B met 7 or 8. The result files are not published.
- Chat: the speed comes from Phase 1, below.

## Quickstart

Requirements:
- Python 3.11 or newer;
- a local engine, for example [Ollama](https://ollama.com), with at least one model.
  To check drafts faster on a graphics card with memory to spare, start Ollama with `OLLAMA_NUM_PARALLEL=4`;
- for the dedicated app window, a Chromium-based browser (Chrome, Edge, Chromium, Brave).

```
git clone https://github.com/AndreSantagati/verice.git
cd verice
```

Start:
- macOS: double-click `avvia_verice.command`, or run `./avvia_verice.sh` in Terminal;
- Linux: `./avvia_verice.sh`;
- Windows: double-click `avvia_verice.bat`.

The first start creates `.venv/` and installs the dependencies from `requirements.txt`; later
starts reinstall only when that file changes. Verice opens in a dedicated app window;
closing the window stops Verice.

Main flags (after the launcher name, for example `./avvia_verice.sh --browser`):

- `--browser`: open in a tab of the default browser instead of the app window;
- `--no-browser`: open nothing, print the address only;
- `--resta-aperto`: keep running after the app window is closed (Ctrl+C to stop);
- `--packs LIST`: choose the optional packs (`security`, `all` or `none`) and remember them; from the page: «Packs»;
- `--mcp`: run the local `stdio` MCP server without opening a window;
- `--allow-folder FOLDER`: with `--mcp`, let MCP clients read this folder too (repeatable).

## v0.3 synthetic benchmark

`scripts/benchmark_reali.py` runs 17 labeled checks on 8 small workspaces (4 English, 4 Italian) with
real file formats and invented content: `.pdf` with scanned pages, `.xlsx` with 1,100-1,200 rows,
`Rev 1` and `Rev 2` `.docx` policies with waivers, Nmap, Trivy and Bandit reports.

| Setup | Correct | Conflicts found | Valid claims flagged as conflicts | Left undecided |
|---|---:|---:|---:|---:|
| Verice, no model | 9/17 | 7/8 | 0/8 | 8/17 |
| Verice + `qwen3.5:4b`, RTX 5080 | 15/17 | 8/8 | 2/8 | 0/17 |
| Verice + `qwen3.5:4b`, MacBook Pro | 17/17 | 8/8 | 0/8 | 0/17 |
| Verice + `qwen3.5:9b`, both | 17/17 | 8/8 | 0/8 | 0/17 |

- Two runs on the RTX 5080, one on the MacBook Pro. The two `qwen3.5:4b` rows differ by two answers: too few
  to say that one computer is more accurate, enough to show that this model can change its mind.
- It is a regression test, not an estimate of accuracy on your documents: most checks change a number, a
  unit or a status on a control that has an explicit code.
- Without a model Verice approves only claims worded like the source; the others stay undecided.
- Protocol, limits and the literal matcher used for comparison: [docs/misure/reali/readme.md](docs/misure/reali/readme.md).

## v0.1 snapshot: measured numbers

Measured on 2026-12-13 on a MacBook Pro, one run each (read-only analysis of a real
repository; the Programmer pack was archived after `v0.2.0`):
- Vulnerability Scanner: 2,000 files (40 MB) read in 5.9 s; Python allocation peak 13 MiB
  (tracemalloc).
- Repository analysis (archived Programmer): 502 files in 3.3 s; Python allocation peak 19 MiB.

Memory management tested on:
- a dedicated GPU, RTX 5080 16 GB;
- Apple Silicon unified memory, M5 Pro 24 GB: for interactive tools the budget is computed
  by rule as 24 GiB minus 45%, that is ~13.20 GiB, to leave room for the system and other
  apps.

Tests: 2,400+ automated tests in pytest after pruning archived packs, including headless Chromium
UI tests for the Split-Pane Workbench and anti-leak tests scanning every public file.

## Security A/B benchmark: bare model vs Verice

This measures the built-in Vulnerability Scanner.

Blind A/B run on 2026-12-17 against local Ollama (`temperature = 0.0`, Apple M5 Pro 24 GB) on
8 synthetic security cases (SQLi vs safe SQLite placeholders, RCE + runtime secret, path
traversal + pickle, clean code trap, Nmap ports, Trivy CVEs + exposure chain, Bandit JSON
deduplication, multi-file project with DB URL credentials), evaluated 100% deterministically in
Python (no LLM judge):

| Arm | Model | Recall | False positives | Hallucinations | Secret leaks | Chains | Total time | Eval tokens |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Bare model | `qwen3.5:4b` | 17/20 (85.0%) | 2 | 0 | 0 | 1/2 | 138.4 s | 9,206 |
| **Verice** | `qwen3.5:4b` | **20/20 (100.0%)** | **0** | **0** | **0** | **2/2** | **72.0 s** | **4,546** |
| Bare model | `qwen3.5:9b` | 20/20 (100.0%) | 2 | 0 | 2 | 2/2 | 133.7 s | 8,702 |
| **Verice** | `qwen3.5:9b` | **20/20 (100.0%)** | **0** | **0** | **0** | **2/2** | **75.3 s** | **4,785** |

- Even with an explicit prompt forbidding secret disclosure, bare `qwen3.5:9b` copied runtime
  secrets in plaintext in 2/2 secret cases; Verice had 0 leaks across Markdown, JSON and raw
  SQLite bytes.
- Honest limits: small synthetic corpus (8 cases), single machine (Apple M5 Pro); deterministic
  rules catch known patterns and tool reports reliably, while complex business-logic flaws still
  require broader SAST rulesets and human security review.
- Full report (in Italian):
  [docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md](docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md).

## Phase 1: an idea tested and dropped

Question: if a small model has to point to the sentence that proves each extracted value, does
it make fewer silent errors, that is, wrong values accepted without a warning? The thresholds
were set before measuring; among them, at most a third of the errors and within 10 seconds per
text. **No model met them**, and the feature will not be built.

Measured on 2026-12-16 on a PC with an i5-14500, 16 GB of RAM and no dedicated graphics card:

| Model | Texts | Correct fields, no proof | Silent errors, no proof | Silent errors, with proof | Median time, no proof | Outcome |
|---|---|---|---|---|---|---|
| `lfm3:1.7b` | household papers | 173/300 | 117 | 101 | 4.4 s | fails |
| `lfm3:1.7b` | security | 154/300 | 84 | 64 | 4.9 s | fails |
| `granite4.2:3b` | household papers | 205/300 | 81 | 76 | 4.5 s | fails |
| `granite4.2:3b` | security | 248/300 | 38 | 37 | 4.9 s | fails |
| `qwen3.5:4b` | household papers | 251/300 | 45 | 52 | 10.6 s | fails |
| `qwen3.5:4b` | security | 292/300 | 3 | 1 | 12.3 s | inconclusive |

- The limit is in the idea: the sentence proves that a value is written, not that it concerns
  you. A relative's bill passes the check.
- After this measurement `lfm3:1.7b` was removed from the catalogue.
- Limits of the measurement: 60 synthetic texts per domain, one PC, one run. The 292/300 holds
  for those texts, not for your documents.
- Gemma 4 E4B, the first recommendation for PCs without a graphics card, was measured
  separately and only without proof: 233/300 correct fields on household papers, with 61
  silent errors, and 297/300 on security texts, with none. About 3 seconds per text
  ([report](docs/misure/fase1_risultati/t1_gemma4_e4b_nudo.md)).

Full report (in Italian): [t1.md](docs/misure/fase1_risultati/t1.md). Thresholds and method:
[protocol](docs/misure/README.md).

## Honest limits

- Local models make mistakes, even the 9B–26B ones and the small ones more so: every output
  still needs human review.
- Scanned PDFs without a text layer are flagged as `COVERAGE_UNKNOWN` by default; opt-in Local
  OCR requires either a local vision model in Ollama or a locally installed `tesseract` binary.
- The ISO, OWASP and DO methodologies are starting points to adapt to your regulatory
  context, not certified implementations.
- The app window needs a local Chromium-based browser; without one Verice falls back to
  the system browser.
- The experimental Programmer, AI Pentester and Penetration Tester packs from `v0.2.0` were
  archived in `v0.3.0` to keep Verice focused on epistemic verification (available at git tag
  `v0.2.0`).

## Documentation and licence

- Technical guide: [docs/GUIDA.md](docs/GUIDA.md) (architecture, security model, `VERICE_*`
  variables, writing a new tool, running the tests).
- Licence: Apache-2.0, see [LICENSE](LICENSE).
