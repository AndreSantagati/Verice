# Changelog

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
