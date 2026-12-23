# Benchmark A/B Prototipo Verice R3 — Small Local LLM (4B) su RTX 5080

- **Data (UTC):** 2026-12-23
- **Branch:** `rd/verice-r3-parallel-dccd` (basato su `feat/motore-gestito` dopo Phase 1 bugfix + Phase 2 Windows Anti-Tax)
- **Hardware:** Windows 11, GPU dedicata NVIDIA GeForce RTX 5080 (`15.92 GiB` VRAM, regime Verice `dgpu`), Ollama `0.40.25` con `OLLAMA_NUM_PARALLEL=4`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`
- **Modelli 4B misurati:** `gemma4:e4b`, `qwen3.5:4b`
- **Baseline di confronto:** misure congelate nel repository in `docs/misure/codice_r2/report_codice_r2.md` (`bare_nudo`, `verice_pre_r2`, `verice_r2`, riferimento locale `qwen3.8:27b-q4_K_M`)

---

## 1. Sintesi dei Risultati Misurati

### Track 1 — Suite B (`10` repository multi-file, `test_nascosti` isolati)

| Modello | `bare_nudo` | `verice_pre_r2` | `verice_r2` | **`verice_r3` (`k=4`)** | Δ vs `verice_r2` | Δ vs `bare_nudo` | Patch applicate R3 | Riproduttori FBF validi | Spill WDDM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`gemma4:e4b`** (4B) | 5/10 (50.0%) | 4/10 (40.0%) | 2/10 (20.0%) | **7/10 (70.0%)** | **+50.0 pt (`3.5×`)** | **+20.0 pt** | 10/10 (100%) | 9/10 (90%) | 0/10 |
| **`qwen3.5:4b`** (4B) | 2/10 (20.0%) | 3/10 (30.0%) | 4/10 (40.0%) | **6/10 (60.0%)** | **+20.0 pt (`1.5×`)** | **+40.0 pt (`3.0×`)** | 7/10 (70%) | 9/10 (90%) | 0/10* |
| `qwen3.8:27b-q4_K_M` (ref) | 8/10 (80.0%) | — | — | — | — | — | — | — | — |

\* Nota WDDM live: in una prima esecuzione di `qwen3.5:4b` subito dopo il cambio modello da `gemma4:e4b` (prima dell'aggiunta dell'estrattore di ripiego `_estrai_modifiche_r3`), la guardia PDH `controlla_spill_wddm()` ha rilevato un vero spill transitorio (`spill_wddm: true`) su `sb01` durante lo swap in VRAM; a regime caldo gli spill sono stati `0/10` su entrambi i modelli.

**Evidenze chiave su Suite B:**
- Il gate deterministico **Fail-Before-Fix** (`verifica_fail_before_fix`) ha risolto completamente la regressione `50% → 20%` di `gemma4:e4b` in Verice R2 (dove `existing_tests` già verdi facevano accettare patch incomplete al Tentativo 1), portando `gemma4:e4b` a **7/10 (70.0%)** — a un solo repository dal riferimento `27B` (`8/10`).
- Su `sb02_src_layout_cache_chiavi` (`gemma4:e4b`), il fix vincente è stato prodotto dal passo di **1-round Recursive Self-Aggregation (`percorso: "rsa"`)**.
- Su `qwen3.5:4b`, la prima corsa aveva `applicata: false` su `8/10` repo (1/10 pass) pur avendo `9/10` riproduttori validi, perché il 4B emetteva blocchi ```` ```python file=... ```` anziché delimitatori `<<<<<<< CERCA`. L'aggiunta dell'estrattore deterministico di ripiego `_estrai_modifiche_r3` ha portato `qwen3.5:4b` da `1/10` a **6/10 (60.0%)** in soli **17.2 s medi/repo**.

---

### Track 2 — Suite A (`24` compiti algoritmici multi-vincolo, `test_nascosti` isolati)

| Modello | `bare_nudo` | `verice_pre_r2` | `verice_r2` | **`verice_r3` (`k=4`, `max_token=2048`)** | Tempo R2 → R3 | Spill WDDM |
|---|---:|---:|---:|---:|---:|---:|
| **`qwen3.5:4b`** (4B) | 1/24 (4.2%) | 0/24 (0.0%) | 3/24 (12.5%) | **4/24 (16.7%)** | `3190 s → 1551 s` (**`2.06×` più veloce**) | 0/24 |
| **`gemma4:e4b`** (4B) | 0/24 (0.0%) | — | 5/24 (20.8%) | **5/24 (20.8%)** | `1377 s` (media `57.4 s/task`) | 0/24 |
| `qwen3.8:27b-q4_K_M` (ref) | 14/24 (58.3%) | — | — | — | — | — |

**Analisi critica e ablazione onesta su Suite A:**
- Su `gemma4:e4b`, **5/5 successi** (`sa02`, `sa03`, `sa05`, `sa10`, `sa17`) sono stati ottenuti tramite **1-round RSA (`percorso: "rsa"`)**; su `qwen3.5:4b`, RSA ha recuperato `sa01` e `sa17`.
- **Ablazione `max_token=4096` su `sa01..sa08` (`gemma4:e4b`):** poiché a `2048` token `23/24` casi saturavano il tetto di uscita, è stata eseguita un'ablazione dedicata con `max_token=4096` (`suite_a_r3_gemma4_e4b_4096_lim8.json`). Risultato: **2/8 (25.0%) in 867 s** contro **3/8 (37.5%) in 457 s** a `max_token=2048` (`1.9×` più lenta senza guadagno). Il limite residuo su Suite A non è quindi il tetto di token, ma l'assenza di un oracolo esterno sulle specifiche complesse (SemVer 2.0, Vixie Cron, 2-SAT, Buddy Allocator): i test auto-scritti da un 4B condividono i punti ciechi del codice. Il default è stato mantenuto a `max_token=2048` con timeout sandbox ridotto a `15 s` per bloccare cicli infiniti come `sa22` (`439 s` → `<60 s`).

---

### Track 3 — GRC R3 (`grc_r3`: vincoli comparativi, unità, omoglifi ID e prosa a soggetto terzo)

| Modello | Accuratezza `grc_r3` | Decisi in Python (`0.00 s`, 0 chiamate LLM) | Decisi via DCCD (`modello`) | Tempo medio |
|---|---:|---:|---:|---:|
| **`qwen3.5:4b`** | **6/6 (100.0%)** | 5/6 (`g01`–`g05`: `entro`/`almeno`/unità/omoglifi) | 1/6 (`g06`, `dccd: true`) | `1.08 s` (`6.46 s` tot con cold load) |
| **`gemma4:e4b`** | **6/6 (100.0%)** | 5/6 (`g01`–`g05`: `entro`/`almeno`/unità/omoglifi) | 1/6 (`g06`, `dccd: true`) | `1.87 s` (`11.21 s` tot con cold load) |

---

## 2. File dei Risultati Raw (riproducibili)

- `docs/misure/r3_prototipo/grc_r3_qwen35_4b.json`
- `docs/misure/r3_prototipo/grc_r3_gemma4_e4b.json`
- `docs/misure/r3_prototipo/suite_b_r3_gemma4_e4b.json`
- `docs/misure/r3_prototipo/suite_b_r3_qwen35_4b.json`
- `docs/misure/r3_prototipo/suite_a_r3_qwen35_4b.json`
- `docs/misure/r3_prototipo/suite_a_r3_gemma4_e4b.json`
- `docs/misure/r3_prototipo/suite_a_r3_gemma4_e4b_4096_lim8.json`

---

## 3. Raccomandazioni di Merge (R&D → Produzione)

1. **Pronti per il merge su `feat/motore-gestito`:**
   - **Phase 1 (`bd2b236`)** e **Phase 2 (`7157d27`)** sono già su `feat/motore-gestito` e 100% verdi (inclusa la suite Chrome `73/73` e Windows PDH WDDM Guard).
   - **GRC R3 (`r3_neurosimbolico.py`)**: il risolutore simbolico comparativo/unità + controllo omoglifi ID risolve istantaneamente (`0.00 s`, deterministico) classi di errori su cui `giudice_tabellare` si asteneva; DCCD e falsificatore ancorato sono puliti e sicuri (zero ritiri allucinati).
   - **Codice R3 (`r3_torneo.py`) per Suite B / Repo Patch**: guadagno enorme e dimostrato su entrambi i 4B (`gemma4:e4b` `20% → 70%`, `qwen3.5:4b` `40% → 60%`) grazie a **Fail-Before-Fix + Torneo Parallelo + RSA**.
2. **Da lasciare opt-in / sperimentale:**
   - **Online Attention-Matching KV Compaction (kernel CUDA/C++):** sulla RTX 5080 con KV `q8_0` e `OLLAMA_NUM_PARALLEL=4` abbiamo misurato `0` spill WDDM e `~99.9%` prefix cache hit su `4B` fino a ~6K token; un kernel custom ha senso solo come fase successiva se il target si sposta su agenti `64K–128K` o modelli `27B–35B` stretti in 16 GB.
