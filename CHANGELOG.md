# Changelog

## v0.3.0

### Harness 3.0: Epistemic SQLite Compiler & Falsification Engine
- Added a Two-Tier Progressive Epistemic Compiler (`src/verice/epistemic/`) creating a local `0o600` SQLite store (`epistemic.sqlite`) per workspace:
  - **Tier-0 (0 LLM calls):** Coordinate-preserving PDF span indexing (`pymupdf` + `pdfplumber`), full `.xlsx` (`openpyxl`) and `.csv` SQLite table materialization up to 50,000 rows per sheet (removing the old 500-row cap), structured `.docx` heading/table extraction (`python-docx`), document revision supersession (`Rev 1` vs `Rev 2`), cross-reference & waiver graph extraction, mandatory secret masking prior to storage, scanned-page coverage gap tracking, and Nmap/Trivy/Semgrep/Bandit security report correlation.
  - **Tier-1 (on-demand & idle background queue):** Bounded (`< 500`-token) atomic JSON-schema claim extraction with a deterministic verbatim/numeric commit gate, plus opt-in Local OCR for scanned PDF pages via local Ollama vision models or local `tesseract` (`shell=False`).
- Added, next to the table judge of the risk report, a 3-stage **Epistemic Falsification Pipeline** (`VERIFIED`, `CONFIRMED_CONFLICT`, `COVERAGE_UNKNOWN`):
  1. Workspace-persistent **Human Epistemic Ledger** (`confirm_conflict`, `dismiss_false_positive`, `pin_equivalence`).
  2. Deterministic **Invariant & Read-Only SQL Judge** (unit canonicalization across hours/days/months, revision supersession, waiver joins, coverage-gap gating).
  3. Bounded **Prosecutor → Adversarial Defender** loop on the local LLM for unresolved prose paraphrases.

### Bilingual Split-Pane Workbench & Audit Workpaper Export
- Full bilingual support (`src/verice/i18n.py`, `src/verice/static/verice_i18n.js`): **English (`en`) by default** with 1-click **Italian (`it`) parity** across UI, prompts, falsification receipts, exports and MCP tools.
- Added the right-hand **Source Inspector** (`#inspector-pane`, `verice_inspector.js`) alongside Chat & Projects: clickable `[S#]` / `[T#:r#]` / `[F#]` citation pills, live Coverage Receipt pill, rendered PDF page PNG with exact SVG bounding-box highlight, materialized SQLite table focus + sandboxed Read-Only SQL Explorer (`sqlite3.Connection.set_authorizer`), interactive Falsification Audit triage, and 1-click **Audit Workpaper Export** (`src/verice/export_workpaper.py`) in `.xlsx`, `.docx` and `.md`.

### Built-in Local MCP Server & Zero-Leak Evaluation Harness
- Added a pure-stdlib Model Context Protocol server (`python -m verice --mcp` over `stdio` and loopback `POST /api/mcp` in `src/verice/mcp_server.py`) exposing 5 tools: `verice_list_workspaces`, `verice_compile_folder`, `verice_query_sql`, `verice_lookup_evidence` and `verice_verify_claims`. AI clients cannot record human judgments: only the analyst can, from the interface.
- Added a reproducible synthetic EN+IT benchmark (`docs/misure/reali/corpus_pubblico.json`, `scripts/benchmark_reali.py`: 17 checks, `9/17` correct and none wrong without a model, `15/17` or `17/17` with `qwen3.5:4b` depending on the computer, `17/17` with `qwen3.5:9b`) and a zero-leak external-corpus CLI (`python -m verice.bench --corpus /Volumes/T7/...`) emitting only aggregate metrics and SHA-256 hashes.

### Fixed
- A claim is no longer approved in code because its number matches the source: the sentence must say the same thing, otherwise the model reads it. This also corrects the risk report, where the error was already present in v0.2.0.
- A human judgment applies to the source it was given on, not to the whole claim: a dismissed conflict comes back when another document contradicts the claim (or stays undecided when a newer one needs a model), and a confirmed one stays as long as its source is in force.
- MCP clients can only read folders chosen by the user: linked to a Project in Verice or passed with the new `--allow-folder` option. They can no longer change the folder of an existing Project.
- Files uploaded on Windows are stored unchanged, and local OCR sends the page image to the model.
- Unreadable files, unavailable or partly read folders and claims left unchecked are reported in the interface, over MCP and in the exported workpaper.
- Revisions are ordered by version, then by full date; drafts and files marked as obsolete never replace the one in force. Existing projects are compiled again once, keeping the analyst's judgments.
- A workpaper exported without an audit says so and no longer marks its rows as `VERIFIED`.
- A short numbered paragraph («2. The clerk shall keep the log for 30 days.») is no longer taken for a heading: it keeps the article it belongs to.
- In Chat, and in the GRC tools that read a Project, the credentials found in its files are hidden from the model, as the draft audit already did. «Password: minimum 12 characters» is a rule, not a password, and stays readable; «db_password: …» is now hidden.
- Without asking a model, the draft audit no longer takes «Annex A» for «Annex E» nor «point 2 a)» for «2 e)», and no longer sees a conflict between two different duties of the same control.
- «50 m» is a length, no longer 50 minutes; metres, centimetres and square metres are compared with each other.
- A Markdown or text document that quotes an HTTP response or an Nmap scan keeps its own text: before, only the findings were read.
- Files added to a Project are checked with all the security rules written for them, Dockerfile and requirements included; the rules valid for every kind of file were skipped.
- Projects already read are read again by themselves, once, when a new version reads documents better. Pages read by OCR and the analyst's judgments are kept.
- When a Project holds two versions of a document, Chat and the GRC tools tell the model which one is older. Before, the two looked the same.
- A PDF page whose letters cannot be decoded is reported as not read, and OCR can read it. Before, it counted as read.
- The scanner sees SQL built in a variable before being run, no longer skips the path check because of an unrelated «startswith», and no longer takes «requirements.md» for a list of packages.
- If the engine cuts a prompt that is too long, the draft audit gives no verdict on that claim and leaves it to check.
- If the engine stops in the middle of an audit, what was checked stays and the rest is counted as not checked.
- Tables in PDFs keep all the names of their columns: headings on several rows, merged cells and captions are joined, so a
  figure reaches the model with what it refers to. Before, only the first row was kept.
- The search inside a Project finds more of the right passages: a number is searched whole («16,400», no longer «16» or «400»), another form of a word matches too, and a title repeated in every sentence no longer hides the words that matter.
- The draft audit and the risk report ask every model for its reasons before its verdict. Some models filled the form in alphabetical order and gave the verdict first.
- In the draft audit, what the source does not mention is no longer called a contradiction, and the second reading sees all the passages of the first.
- With Ollama, the Chat of a Project reads the most relevant documents whole when they fit and the computer is fast enough, instead of only some passages.
- With a local model, the draft audit checks every statement, not only the ones with a number or an obligation, and reads the documents the draft is about whole when they fit.
- In the draft audit, a sentence on which the model's two readings disagree (the first finds a conflict, the second withdraws it) is now left to check instead of being marked as verified. On older test data most of these approvals were wrong; a [blind test](docs/misure/prova_cieca_v03.md) on 240 sentences was inconclusive (4 of 9 wrong approvals stopped, 3 of 82 true ones).
- In the draft audit, a sentence with another value than the source ("at least 12 characters" where it says 14) is no longer verified because the source satisfies it too: it is flagged, or left to check.
- The same holds for the number and year of an act ("decree 81/2006" where the source cites 81/2008).
- In the draft audit the model has room to finish its reasoning (1,000 tokens instead of 420): half of the "not sure" answers were cut replies. A reply that is cut or unreadable is "to check", never a confirmed contradiction.
- In the draft audit a model no longer gets stuck copying the rows of dots of a table: it reads them shortened, while the source shown stays as it is. An answer that the engine breaks off all the same is asked once more, then its sentence is left to check: the audit goes on instead of stopping.
- After a dismissed conflict, a claim is no longer shown as verified when the model did not finish its answer about another source: it stays to check.
- Abbreviations ("n. 81/2008", "art. 5", "D.Lgs. 267/2000", "U.S. Treasury") no longer cut a sentence in two, which could leave its number unchecked.
- The draft audit checks up to four sentences together. It is faster only if the engine serves several requests at once (Ollama with `OLLAMA_NUM_PARALLEL=4`, which takes more graphics memory).
- An uploaded PDF has its tables read once instead of twice, and its sources are stored with fewer waits for the disk: on ten public documents, preparing the sources went from 164 to 19 seconds in all, with identical content.
- Vulnerability Scanner: a Python module named `requirements.py` is no longer read as a list of dependencies; colours, invented addresses and fields that contain their own name are no longer reported as passwords; generic passwords in a Python docstring are reported with low severity.
- In documents too long to read whole, passages are searched with all the words of a sentence instead of the first 14, and in the draft audit each one reaches the model with the text just before and after it ([measured](docs/misure/prova_cieca_v03.md)).
- The Chat answers in the language of the question (English, Italian, French, Spanish or German) even when the documents are in another one.
- In a Project too long to read whole, the Chat finds passages written in another language than the question, and looks in each document when a question compares several: the local model first picks the words to search for, with one short extra call made only in these cases.
- When the Chat has read only some passages of the documents a question is about, the model is told so and asked to say that it did not find something, instead of stating that the document does not contain it.

### Scope Focus & Archived Experimental Packs
- Chat, Projects and Documents are always on; the Security pack (Vulnerability Scanner) is optional. It stays on until the user chooses: at the first start, from "Packs" or with `--packs`. Conversations of a pack that is off can still be read.
- Disabled host-side generated-code execution during model calibration.
- Archived the experimental `codice` (Programmer), `ai_pentester` and `pentester` plugins and legacy synthetic calibration/catalogue generators to focus on epistemic verification (preserved at git tag `v0.2.0`).

## v0.2.0

### Changed if you already use Verice
- The Development tools (Programmer) and Security tools (AI Pentester, Vulnerability Scanner, Penetration Tester) are now experimental packs, **off by default**. Turn them on from "Pacchetti" at the bottom of the sidebar; no restart is needed.
- Nothing is deleted. Old conversations started with those tools are read-only until you turn the pack on; you can still read them and download their files.
- With Development on, model calibration also runs a short function written by the model on your computer, without Docker. With it off, that test is skipped.
- "Automatic" may pick a different model than before: the catalogue and its order have changed, and local tests now count.
- The Vulnerability Scanner now starts in "Solo regole" (rules only); choose "Con IA" to involve the model.

### Documents (risk report)
- Reads Excel (`.xlsx`) and CSV files, keeps the table structure of Word and PDF files, and reports images and scanned pages it did not read.
- "Revisiona bozza" also checks the statements in your draft one by one against your documents, and says when the check is incomplete.
- Tables too long for one step are reduced to the relevant rows instead of cut at the top. False alarms on 144 correct statements fell from 58 to 32 with `qwen3.5:9b` and from 54 to 15 with `qwen4:35b-a3b-q4_K_M`; no visible effect with `qwen3.5:4b` ([report](docs/misure/ab_documenti_duri/correzione_7c/correzione_7c.md)).
- Code compares table values, and withdraws or downgrades findings that a table row contradicts; withdrawn ones are listed at the end. False alarms on 288 correct statements fell from 117 to 29 with `qwen3.5:4b` and from 51 to 14 with `qwen3.5:9b` ([report](docs/misure/ab_documenti_duri/fase_7d/fase_7d.md)).
- Both tests compare Verice with and without that one step, not with v0.1, on synthetic documents. Expect less on real ones ([method and limits](docs/misure/ab_documenti_duri/README.md)).

### Chat and Projects
- Both accept `.xlsx` files, keep tables together and warn about images, scanned pages or rows they did not read.
- Files uploaded to a Project before this version keep their old text: upload them again to get the tables and the warnings.

### Model selection
- After a download, Verice starts the model and checks memory, speed, JSON and tool use; if needed it uses a smaller context window or suggests another model ([how it works](docs/misure/prova_avvio.md)).
- Local calibration scores your models. After a download, short and long tests run while the computer is idle and stop when you use Verice. Their weights are the author's judgement, not a measurement ([how it works](docs/misure/calibrazione_lunga.md)).
- "Il tuo computer" shows the catalogue with an estimate of what fits your PC, and Verice warns about known problems in old Ollama versions.
- A local log keeps the last 500 model calls: metadata, a hash of the prompt and a masked excerpt of the answer (up to 120 characters). View or clear it in Advanced Mode.

### Known limits
- Small models can still approve wrong statements. A person must check every result.
- False alarms remain: with `qwen3.5:4b`, 121 of 288 correct statements still got a finding, strong or weak ([report](docs/misure/ab_documenti_duri/fase_7d/fase_7d.md)).
- When a small model such as the 4B reports a conflict without a passage, Verice asks once more and shows the passage only as a hint to check, never as a confirmed contradiction. Our confirmation test with `qwen3.5:4b` missed its limit for false alarms when the right source was missing: 7 out of 69, limit 10% (report not published yet).
- No OCR: text in scanned pages and images is not read.
