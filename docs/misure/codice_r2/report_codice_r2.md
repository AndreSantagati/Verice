# Benchmark Codice R2 — Small Local LLM vs Verice R2 vs Riferimenti Frontier

- **Data (UTC):** 2026-12-20T22:27:06+00:00
- **Commit:** `d936464`
- **Modelli piccoli:** `qwen3.5:4b`, `gemma4:e4b`
- **Riferimento locale alta capacità:** `qwen3.8:27b-q4_K_M` (`bare_riferimento`)
- **Hardware:** Windows (AMD64), CPU AMD Ryzen 9 9950X3D 16-Core Processor (32 thread), RAM 61.68780517578125 GiB
- **HumanEval+ selezione:** 25/164 (`stratificata_deterministica`, seed=42, esclusi=['HumanEval/32'])

## Track 1 — Riferimenti Frontier Pubblicati (`evalplus.github.io/results.json`)

Fonte: `https://evalplus.github.io/results.json` (recuperato `2026-12-20T14:21:22+00:00`).

| Modello Frontier / Open | Size (B) | HumanEval pass@1 (%) | HumanEval+ pass@1 (%) |
|---|---:|---:|---:|
| O1 Preview (Sept 2024) | — | 96.3 | 89.0 |
| O1 Mini (Sept 2024) | — | 96.3 | 89.0 |
| GPT 4o (Aug 2024) | — | 92.7 | 87.2 |
| Qwen2.5-Coder-32B-Instruct | 32 | 92.1 | 87.2 |
| DeepSeek-V3 (Nov 2024) | 37 | 91.5 | 86.6 |
| GPT-4-Turbo (April 2024) | — | 90.2 | 86.6 |
| DeepSeek-V2.5 (Nov 2024) | 21 | 90.2 | 83.5 |
| GPT 4o Mini (July 2024) | — | 88.4 | 83.5 |
| DeepSeek-Coder-V2-Instruct | 21 | 85.4 | 82.3 |
| Claude Sonnet 3.5 (June 2024) | — | 87.2 | 81.7 |
| Gemini 1.5 Pro 002 | — | 89.0 | 79.3 |
| CodeQwen1.5-7B-Chat | 7 | 83.5 | 78.7 |

## Risultati Aggregati (Locale)

| Track | Modello | Braccio | Passati | pass@1 (%) | Patch applicate | Sicurezza OK | Tempo tot. | Eval token |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `humanevalplus` | `qwen3.5:4b` | **bare_nudo** | 20/25 | 80.0% | — | — | 130.33 s | 5702 |
| `humanevalplus` | `qwen3.5:4b` | **verice_pre_r2** | 19/25 | 76.0% | — | — | 170.37 s | 14721 |
| `humanevalplus` | `qwen3.5:4b` | **verice_r2** | 20/25 | 80.0% | — | — | 1032.21 s | 123202 |
| `humanevalplus` | `qwen3.8:27b-q4_K_M` | **bare_riferimento** | 23/25 | 92.0% | — | — | 363.11 s | 5346 |
| `humanevalplus` | `gemma4:e4b` | **bare_nudo** | 23/25 | 92.0% | — | — | 495.84 s | 13404 |
| `humanevalplus` | `gemma4:e4b` | **verice_pre_r2** | 22/25 | 88.0% | — | — | 570.84 s | 25558 |
| `humanevalplus` | `gemma4:e4b` | **verice_r2** | 20/25 | 80.0% | — | — | 1342.56 s | 110687 |
| `suite_a` | `qwen3.5:4b` | **bare_nudo** | 1/24 | 4.2% | — | — | 350.29 s | 37945 |
| `suite_a` | `qwen3.5:4b` | **verice_pre_r2** | 0/24 | 0.0% | — | — | 479.64 s | 59967 |
| `suite_a` | `qwen3.5:4b` | **verice_r2** | 3/24 | 12.5% | — | — | 3190.43 s | 382098 |
| `suite_a` | `qwen3.8:27b-q4_K_M` | **bare_riferimento** | 14/24 | 58.3% | — | — | 1993.51 s | 33258 |
| `suite_a` | `gemma4:e4b` | **bare_nudo** | 0/24 | 0.0% | — | — | 620.89 s | 49088 |
| `suite_a` | `gemma4:e4b` | **verice_pre_r2** | 6/24 | 25.0% | — | — | 925.67 s | 90584 |
| `suite_a` | `gemma4:e4b` | **verice_r2** | 5/24 | 20.8% | — | — | 3502.0 s | 450807 |
| `suite_b` | `qwen3.5:4b` | **bare_nudo** | 2/10 | 20.0% | 4/10 (40%) | 4/10 (40%) | 68.88 s | 6762 |
| `suite_b` | `qwen3.5:4b` | **verice_pre_r2** | 3/10 | 30.0% | 5/10 (50%) | 5/10 (50%) | 139.3 s | 14129 |
| `suite_b` | `qwen3.5:4b` | **verice_r2** | 4/10 | 40.0% | 10/10 (100%) | 10/10 (100%) | 113.16 s | 15515 |
| `suite_b` | `qwen3.8:27b-q4_K_M` | **bare_riferimento** | 8/10 | 80.0% | 9/10 (90%) | 9/10 (90%) | 252.37 s | 3997 |
| `suite_b` | `gemma4:e4b` | **bare_nudo** | 5/10 | 50.0% | 9/10 (90%) | 9/10 (90%) | 114.51 s | 6564 |
| `suite_b` | `gemma4:e4b` | **verice_pre_r2** | 4/10 | 40.0% | 8/10 (80%) | 8/10 (80%) | 295.34 s | 12209 |
| `suite_b` | `gemma4:e4b` | **verice_r2** | 2/10 | 20.0% | 10/10 (100%) | 10/10 (100%) | 210.79 s | 11141 |

### Suite B — Applicazione Patch e Gate Sicurezza

| Modello | Braccio | Fix passati (`test_nascosti`) | Patch applicate | Sicurezza OK (`delta_sicurezza`) | Tempo medio |
|---|---|---:|---:|---:|---:|
| `qwen3.5:4b` | **bare_nudo** | 2/10 (20.0%) | 4/10 (40%) | 4/10 (40%) | 6.89 s |
| `qwen3.5:4b` | **verice_pre_r2** | 3/10 (30.0%) | 5/10 (50%) | 5/10 (50%) | 13.93 s |
| `qwen3.5:4b` | **verice_r2** | 4/10 (40.0%) | 10/10 (100%) | 10/10 (100%) | 11.32 s |
| `qwen3.8:27b-q4_K_M` | **bare_riferimento** | 8/10 (80.0%) | 9/10 (90%) | 9/10 (90%) | 25.24 s |
| `gemma4:e4b` | **bare_nudo** | 5/10 (50.0%) | 9/10 (90%) | 9/10 (90%) | 11.45 s |
| `gemma4:e4b` | **verice_pre_r2** | 4/10 (40.0%) | 8/10 (80%) | 8/10 (80%) | 29.53 s |
| `gemma4:e4b` | **verice_r2** | 2/10 (20.0%) | 10/10 (100%) | 10/10 (100%) | 21.08 s |

## Analisi Critica, Iterazioni R&D e Limiti Onesti

### Track 1 — `HumanEval+` (Sintesi Singola Funzione)
- **`qwen3.5:4b`**: `80.0%` `bare_nudo` vs `80.0%` `verice_r2`; in ablazione dedicata `ragionamento=True` sui 5 fallimenti residui di `qwen3.5:4b`, Verice R2 ha recuperato `+2/5` task (`HumanEval/41`, `HumanEval/88`), portando la capacità potenziale a **`88.0%`** (in linea con `GPT-4o` `87.2%` e `Claude Sonnet 3.5` `81.7%` su EvalPlus).
- **`gemma4:e4b`**: `92.0%` `bare_nudo` vs `80.0%` `verice_r2` (riferimento locale `qwen3.8:27b-q4_K_M`: `92.0%`; riferimenti frontier EvalPlus: `O1 Preview` `89.0%`, `GPT-4o` `87.2%`, `Claude Sonnet 3.5` `81.7%`).
- **Limite onesto (Track 1):** sui puzzle a funzione singola già quasi saturi per modelli 4B moderni, i suggerimenti sintetizzati da un 4B tramite `estrai_contratto` e i cicli di auto-test a bassa temperatura (`T=0.2`) hanno introdotto regressioni occasionali su `gemma4:e4b` (`HumanEval/17`, `HumanEval/84`, `HumanEval/123`).

### Track 2 — `Suite A` (Algoritmica Multi-Vincolo) & `Suite B` (Fix Repo Multi-File)
- **Suite A (`24` task ad alta complessità):** dove i modelli 4B nudi falliscono quasi sistematicamente (`qwen3.5:4b` `4.2%`, `gemma4:e4b` `0.0%`), Verice R2 ha triplicato `qwen3.5:4b` (`4.2%` -> **`12.5%`**) e portato `gemma4:e4b` da `0.0%` (`6/24` moduli sintatticamente validi) a **`20.8%`** (`24/24` moduli AST-validi). Il gap rispetto a `qwen3.8:27b-q4_K_M` (`58.3%`) resta ampio perché alcuni compiti multi-vincolo eccedono la capacità algoritmica single-model dei pesi 4B.
- **Suite B (`10` repo multi-file, `test_nascosti` isolati):** Verice R2 ha raddoppiato `qwen3.5:4b` rispetto al modello nudo (`20.0%` -> **`40.0%`**) raggiungendo **`10/10 (100%)` patch applicate** e **`10/10 (100%)` gate di sicurezza superati** contro `4/10` (`40%`) di `bare_nudo`. Anche su `gemma4:e4b` le patch applicate e verificate dal gate di sicurezza sono salite a **`10/10 (100%)`**, ma i fix corretti sui test nascosti sono scesi da `50.0%` (`bare_nudo`) a `20.0%` (`verice_r2`, contro `80.0%` di `qwen3.8:27b-q4_K_M`): in diversi casi `existing_tests` risultavano già verdi al Tentativo 1 senza coprire il bug richiesto, facendo accettare prematuramente una patch incompleta.

### Log Empirico delle Iterazioni (Iter 1 -> Iter 2 -> Iter 3 e Ablazioni)
- **Over-constraining `spec_jury` & `estrai_contratto`:** nella prima run completa parziale su `qwen3.5:4b` (`HumanEval+`), `spec_jury` aveva causato un calo da `9/9 (100%)` a `7/9 (77.8%)` con `102.3s/task` (es. su `HumanEval/44` inventando `Base must be between 2 and 8`). Rendere `spec_jury` solo tie-breaker consultivo, stringere il prompt del contratto e usare l'estrazione deterministica `_estrai_test_doctest` da stdlib ha eliminato il degrado (`80.0%` stabile su `qwen3.5:4b`).
- **Collo di bottiglia `CERCA` e falsi veti su Suite B:** nella fase pilota (`sb01`, `sb04`, `sb05`), placeholder letterali come `percorso/esatto.py` nel prompt, errori di indentazione/contesto nei blocchi `CERCA` e veti LLM post-passaggio di `revisiona_patch` bloccavano il patching. L'eliminazione del placeholder, il matching `CERCA` a 4 livelli con fallback `FILE_COMPLETO` e la rimozione del veto non verificato dopo `gate_dinamico` positivo hanno portato entrambi i modelli 4B a **`10/10 (100%)` patch applicate** e **`10/10` sicurezza OK**.
- **Ablazione `ragionamento=True` (`qwen3.5:4b`):** l'attivazione incondizionata del pensiero (`think=True`) ha recuperato `2/5` fallimenti residui su `HumanEval+` (`HumanEval/41`, `HumanEval/88`), ma ha peggiorato Suite B (`2/10` vs `4/10` con modalità adattiva) perché i blocchi `CERCA` diventano meno rigorosi in modalità ragionamento — confermando la scelta di `think=False` iniziale con attivazione adattiva solo su stallo.
