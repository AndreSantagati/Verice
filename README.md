English | [Italiano](README.it.md)

# Verice

Verice is a desktop workbench for local AI models. It runs entirely on your computer: the
app listens only on `127.0.0.1`, talks only to model engines on the same machine (Ollama,
LM Studio, `llama-server`) and wraps them in deterministic Python checks that do the parts a
model should not be trusted with: quoting, arithmetic, file paths, scoring.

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

**Chat and Projects**
- Rolling compression of long conversations; context window in steps (`num_ctx` 8k, 16k,
  32k, Ollama only); a Reasoning toggle for models that support it.
- Quick attachments, including PDFs encrypted with an owner password only (often AES, common
  for published standards); images for vision models.
- Projects: a local folder read in read-only mode, with a document graph (tables of
  contents), BM25 retrieval and one-hop expansion along the graph.

**Programmer**
- Reads up to 2,000 files of a repository in streaming, builds an AST/import graph, and
  flags file paths and line numbers cited in the answer that do not exist in the repository.
- Proposes changes as a read-only `proposta.patch`: Python files are checked with
  `ast.parse()` and the patch goes through a critical reviewer pass.
- Optional Docker sandbox to run the generated tests.

**Cybersecurity suite**
- AI Pentester: controlled attacks on a local model or on your system prompt, with agent
  (tool hijacking) tests, multi-turn conversations with early stop, and custom probes with
  homoglyph mutations and canary codes.
- Vulnerability Scanner: fixed rules over code, configuration files and reports from other
  tools, streaming up to 2,000 files, with an optional opinion from the model.
- Penetration Tester: planning, checking and documenting an authorised test on web,
  network or API targets, starting from the evidence you paste.

**GRC risk report**
- Four built-in methodologies: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Methodologies with a risk matrix and without one (compliance checks in the style of
  GDPR, EU AI Act or NIS2).
- A guided assistant creates a new methodology from a PDF, DOCX or MD file, or from text.
- Execution in phases, and a review mode for an existing draft.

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
starts reinstall only when that file changes. Verice opens in a dedicated app window;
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

Tests: 1,800+ automated tests, counted with pytest, including 39 UI tests on headless
Chromium and the anti-leak tests that scan the public files.

## Honest limits

- Local models (9B–26B) make mistakes: every output still needs human review.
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
