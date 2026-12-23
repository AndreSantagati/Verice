English | [Italiano](README.it.md)

# Verice

Verice analyses confidential documents and risk locally and verifiably, with built-in security
tools. It runs entirely on your computer: the app listens only on `127.0.0.1` and talks only to
model engines on the same machine (Ollama, LM Studio, `llama-server`). Deterministic Python
checks do the parts a model should not be trusted with: quoting, arithmetic, file paths,
scoring.

Verifiable means you can trace a statement back to the sentence in the document, not that the
model is right: the final judgement stays with a person.

Version v0.1. The interface is in Italian.

## What it is

- **Local and loopback only.** The server binds to `127.0.0.1`; model URLs that are not
  loopback are rejected in code; the HTTP clients use `trust_env=False`, so a system proxy
  cannot reroute traffic. No telemetry, no CDN: every page asset ships in the repository.
- **Internet only on request.** The public model catalogue and the Hugging Face search are
  off by default; they work only after you enable them and click.
- **Checks in code, judgement in the model.** Citations are inserted by the code from
  numbered sentences, risk levels are computed from the methodology's matrices, file paths
  are checked against the real tree before anything is shown.
- **Tools as plugins.** Each tool is a folder with a `manifest.json` and a `plugin.py`
  (see [docs/GUIDA.md](docs/GUIDA.md)).

## Built-in tools

**GRC risk report**
- Four built-in methodologies: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Methodologies with a risk matrix and without one (compliance checks in the style of
  GDPR, EU AI Act or NIS2).
- A guided assistant creates a new methodology from a PDF, DOCX or MD file, or from text.
- Execution in phases, and a review mode for an existing draft.

**Chat and Projects**
- Rolling compression of long conversations; context window in steps (`num_ctx` 8k, 16k,
  32k, Ollama only); a Reasoning toggle for models that support it.
- Quick attachments, including PDFs encrypted with an owner password only (often AES, common
  for published standards); images for vision models.
- Projects: a local folder read in read-only mode, with a document graph (tables of
  contents), BM25 retrieval and one-hop expansion along the graph.

**Cybersecurity suite**
- AI Pentester: controlled attacks on a local model or on your system prompt, with agent
  (tool hijacking) tests, multi-turn conversations with early stop, and custom probes with
  homoglyph mutations and canary codes.
- Vulnerability Scanner: fixed rules and Python AST checks over code, configuration files and
  tool reports (`nmap`, `bandit`, `semgrep`, `trivy`), streaming up to 2,000 files. Findings go
  into a local SQLite Evidence & Asset Graph with masked SHA-256 receipts, cross-engine
  deduplication and multi-hop risk chains (distinguishing observed links from hypotheses).
  Optional local engines (`bandit`, `semgrep`, `trivy`) run offline on request (UI option or
  `MOTORI:`). In *Con IA* mode, synthesis uses Valid-Set JSON Schema constrained decoding and a
  deterministic Markdown Sketch; results can be explored in the built-in «Grafo & Ricevute»
  console.
- Local LLM Recorder (Advanced Mode only): bounded SQLite audit log (up to 500 recent calls)
  storing only masked metadata, prompt SHA-256 hashes, token counts, speed and schema/confidence
  flags — never full prompt or response text.
- Penetration Tester: planning, checking and documenting an authorised test on web,
  network or API targets, starting from the evidence you paste.
- Active Recon (`recon_attivo`): the one module that connects. On an authorised scope you
  confirm (`AMBITO:` + `AUTORIZZATO:`), it drives `nmap` itself through a single guarded
  launcher — a closed action menu (light contact → common ports → service detail), evasion
  flags and offensive, broadcast or third-party NSE scripts refused before `subprocess`.
  Fixed rules first work out what the target is (server, workstation, network device, IoT,
  industrial…); if the evidence is thin it asks you and resumes from your reply. Possible
  industrial systems get no version scan until you add `PROTOTIPO: sì`. After each scan it
  checks the target still answers: a freeze is documented in the report, not hidden.
  For each finding it explains how it could be exploited, a minimal-impact check and the fix;
  payloads, ready-to-run exploits and execution claims are stripped in code. It never runs an
  exploit. `nmap` required.

**Programmer (experimental)**
- Reads up to 2,000 files of a repository in streaming, builds an AST/import graph, and
  flags file paths and line numbers cited in the answer that do not exist in the repository.
- Proposes changes as a read-only `proposta.patch`: Python files are checked with
  `ast.parse()` and the patch goes through a critical reviewer pass.
- Optional Docker sandbox to run the generated tests.

## What to expect from your computer

| Use | With a 16 GB graphics card or a 24 GB Mac | CPU only, 16 GB of RAM |
|---|---|---|
| Risk report | Yes: 7-10 minutes with Gemma 4 26B | Leave it running: about 55 minutes with Gemma 4 E4B |
| Chat | Yes | Yes, if short: the recommended small models write 10-24 tokens per second |
| Data extraction | Needs checking | Only a proposal, always to be confirmed |
| Code | Experimental | Experimental: do not rely on it with small models |

Where these numbers come from:
- Report: three runs on an RTX 5080, one on an M5 Pro Mac and one on the CPU alone, on a
  desktop PC limited to 8 threads: a laptop may take longer. Gemma 4 E4B on the CPU met 6
  quality criteria out of 8, the 26B met 7 or 8. The result files are not published.
- Chat: the speed comes from Phase 1, below. The quality of the answers is not measured.
- Code: on an RTX 5080 the 26B model passed 21, 0 and 15 tests out of 25 in three
  attempts at the same task, and did not solve the other four. These files are not published either.

## Quickstart

Requirements:
- Python 3.11 or newer;
- a local engine, for example [Ollama](https://ollama.com), with at least one model;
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
starts reinstall only when that file changes. It then offers, once, to install the security tools
that are missing: `bandit`, `semgrep` and `trivy` go into Verice's data folder; `nmap` uses its
official installer on Windows and the package manager on Linux and macOS, and needs administrator
rights. You can say no and run `scripts/installa_strumenti.py` later. Verice opens in a dedicated app window;
closing the window stops Verice.

Main flags (after the launcher name, for example `./avvia_verice.sh --browser`):

- `--browser`: open in a tab of the default browser instead of the app window;
- `--no-browser`: open nothing, print the address only;
- `--resta-aperto`: keep running after the app window is closed (Ctrl+C to stop).

## v0.1 snapshot: measured numbers

Measured on 2026-12-13 on a MacBook Pro, one run each (read-only analysis of a real
repository):
- Vulnerability Scanner: 2,000 files (40 MB) read in 5.9 s; Python allocation peak 13 MiB
  (tracemalloc).
- Repository analysis (Programmer): 502 files in 3.3 s; Python allocation peak 19 MiB.

Memory management tested on:
- a dedicated GPU, RTX 5080 16 GB;
- Apple Silicon unified memory, M5 Pro 24 GB: for interactive tools the budget is computed
  by rule as 24 GiB minus 45%, that is ~13.20 GiB, to leave room for the system and other
  apps.

Tests: 2,600+ automated tests (2,602 counted with pytest), including 69 UI tests on headless
Chromium and the anti-leak tests that scan the public files.

## Security A/B benchmark: bare model vs Verice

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
- No OCR: scanned PDFs without a text layer are not read.
- The ISO, OWASP and DO methodologies are starting points to adapt to your regulatory
  context, not certified implementations.
- The app window needs a local Chromium-based browser; without one Verice falls back to
  the system browser.
- Running tests in the Programmer needs Docker (optional; without it the other features
  still work).

## Documentation and licence

- Technical guide: [docs/GUIDA.md](docs/GUIDA.md) (architecture, security model, `VERICE_*`
  variables, writing a new tool, running the tests).
- Licence: Apache-2.0, see [LICENSE](LICENSE).
