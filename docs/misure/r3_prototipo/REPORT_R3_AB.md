# Benchmark A/B Prototipo Verice R3 — Small Local LLM (4B) su RTX 5080

- **Data (UTC):** 2026-12-23
- **Branch:** `rd/verice-r3-parallel-dccd` (basato su `feat/motore-gestito` dopo Phase 1 bugfix + Phase 2 Windows Anti-Tax)
- **Hardware:** Windows 11, GPU dedicata NVIDIA GeForce RTX 5080 (`15.92 GiB` VRAM, regime Verice `dgpu`), Ollama `0.40.25` con `OLLAMA_NUM_PARALLEL=4`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`
- **Modelli 4B misurati:** `gemma4:e4b`, `qwen3.5:4b`
- **Baseline di confronto:** misure congelate nel repository in `docs/misure/codice_r2/report_codice_r2.md` (`bare_nudo`, `verice_pre_r2`, `verice_r2`, riferimento locale `qwen3.8:27b-q4_K_M`)

---

## 1. Suite B Congelata a 3 Bracci (`20` nuovi repository × `3` esecuzioni × `2` modelli)

Per verificare se i guadagni osservati sui 10 repository iniziali dipendessero dal gate **Fail-Before-Fix (FBF)**, dal campionamento multiplo o dal lettore patch, il codice di `src/verice/vestiti/codice/r3_torneo.py` è stato **congelato** prima delle esecuzioni su **20 nuovi repository multi-file** (`sbn01`–`sbn20`) mai usati durante lo sviluppo.

- **Codice congelato (`r3_torneo.py`) SHA-256:** `709abb83de087f7db5560ad88e0e93e1d0ae6f5f4354430fcce5040e8bf1f941`
- **Dataset nuovi repository (`casi_suite_b_nuovi.json`) SHA-256:** `acda116745ec3d134204c1edaff4cce845ac21997400e0738be117943956e5bd` (pre-validati deterministicamente: `20/20` verdi su `existing_tests` e `20/20` rossi su `test_nascosti` prima della patch; questo controllo non garantisce che i test nascosti chiedano solo ciò che è scritto nella richiesta, vedi `sbn17` sotto)
- **Protocollo (`scripts/benchmark_suite_b_3arm.py`):** 3 esecuzioni per modello con semi distinti (non indipendenti: sugli stessi 20 repository gli esiti si ripetono quasi sempre, e il riproduttore FBF è generato a `T=0.0`) (`seed_base = 3000 + 1000 * run`), `k = 4`, confrontando sugli stessi `(modello, run, repo)`:
  1. **`r3`**: `torneo_repo_patch` completo (FBF + torneo parallelo `k=4` + eventuale 1-round RSA);
  2. **`r3_senza_fbf`**: identico a `r3` con `usa_fail_before_fix=False`;
  3. **`bare_stesso_budget`**: modello nudo con lo **stesso lettore patch** (`_estrai_modifiche_r3` + `repo.applica_modifiche` + `gate_statico` + `existing_tests`) e lo **stesso budget di tempo** `budget_s = dt_r3` misurato su `r3` per quella cella (selezione cieca per voto di maggioranza tra le patch che superano `existing_tests`; registra anche **`bare_pass1`**, il solo tentativo greedy `T=0.0`).

### Risultati Aggregati (`60` celle per modello, `120` celle complessive)

| Modello | Braccio | Passati (`test_nascosti`) | Per run (`r1 / r2 / r3`) | Patch applicate | Tempo tot. | Tempo medio | FBF validi | Spill WDDM |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **`qwen3.5:4b`** | `r3` | **31/60 (51.7%)** | 11/20 · 9/20 · 11/20 | 44/60 | 922.6 s | 15.38 s | 57/60 | 0/60 |
| **`qwen3.5:4b`** | `r3_senza_fbf` | **29/60 (48.3%)** | 10/20 · 9/20 · 10/20 | 51/60 | 663.4 s | 11.06 s | — | — |
| **`qwen3.5:4b`** | `bare_stesso_budget` | **26/60 (43.3%)** | 8/20 · 10/20 · 8/20 | 51/60 | 1209.5 s* | 20.16 s* | — | — |
| **`qwen3.5:4b`** | `bare_pass1` (stesso lettore) | **19/60 (31.7%)** | 6/20 · 6/20 · 7/20 | 28/60 | — | — | — | — |
| **`gemma4:e4b`** | `r3` | **44/60 (73.3%)** | 14/20 · 16/20 · 14/20 | 58/60 | 1708.4 s | 28.47 s | 57/60 | 0/60 |
| **`gemma4:e4b`** | `r3_senza_fbf` | **45/60 (75.0%)** | 16/20 · 15/20 · 14/20 | 59/60 | 1053.4 s | 17.56 s | — | — |
| **`gemma4:e4b`** | `bare_stesso_budget` | **49/60 (81.7%)** | 16/20 · 16/20 · 17/20 | 59/60 | 1807.2 s* | 30.12 s* | — | — |
| **`gemma4:e4b`** | `bare_pass1` (stesso lettore) | **38/60 (63.3%)** | 13/20 · 13/20 · 12/20 | 51/60 | — | — | — | — |
| **Totale (2 modelli)** | `r3` | **75/120 (62.5%)** | — | 102/120 | 2631.0 s | 21.93 s | 114/120 | 0/120 |
| **Totale (2 modelli)** | `r3_senza_fbf` | **74/120 (61.7%)** | — | 110/120 | 1716.8 s | 14.31 s | — | — |
| **Totale (2 modelli)** | `bare_stesso_budget` | **75/120 (62.5%)** | — | 110/120 | 3016.7 s* | 25.14 s* | — | — |
| **Totale (2 modelli)** | `bare_pass1` (stesso lettore) | **57/120 (47.5%)** | — | 79/120 | — | — | — | — |

\* Nota metodologica sul budget: `bare_stesso_budget` ferma l'avvio di nuovi lotti al raggiungimento di `budget_s = dt_r3`, ma lascia completare l'ultimo lotto parallelo (`k=4`) già avviato (media `8.8` campioni/cella su `qwen3.5:4b`, `10.5` su `gemma4:e4b`). Il tempo effettivo di `bare_stesso_budget` è quindi leggermente superiore a `r3` (`+31%` su `qwen3.5:4b`, `+5.8%` su `gemma4:e4b`).

### Confronti Appaiati (Test dei Segni Esatto a Due Code)

Poiché le 3 corse ripetono gli stessi 20 repository (misure ripetute), vengono riportati sia il confronto **per repository indipendente (`n=20`, confrontando il numero di pass su 3 run per ciascun caso)** sia quello **per cella (`n=60` / `n=120`)**.

#### Per repository indipendente (`n=20` casi per modello)

| Confronto (`A` vs `B`) | `qwen3.5:4b` (`n=20` repo) | `gemma4:e4b` (`n=20` repo) |
|---|---:|---:|
| `r3` vs `r3_senza_fbf` | `A>B: 8, B>A: 6, pari: 6`, `p = 0.7905` | `A>B: 3, B>A: 3, pari: 14`, `p = 1.0000` |
| `r3` vs `bare_stesso_budget` | `A>B: 8, B>A: 4, pari: 8`, `p = 0.3877` | `A>B: 2, B>A: 5, pari: 13`, `p = 0.4531` |
| `r3_senza_fbf` vs `bare_stesso_budget` | `A>B: 4, B>A: 3, pari: 13`, `p = 1.0000` | `A>B: 1, B>A: 4, pari: 15`, `p = 0.3750` |
| `r3` vs `bare_pass1` | `A>B: 8, B>A: 3, pari: 9`, `p = 0.2266` | `A>B: 6, B>A: 3, pari: 11`, `p = 0.5078` |
| `r3_senza_fbf` vs `bare_pass1` | `A>B: 6, B>A: 1, pari: 13`, `p = 0.1250` | `A>B: 5, B>A: 1, pari: 14`, `p = 0.2188` |
| `bare_stesso_budget` vs `bare_pass1` | `A>B: 5, B>A: 0, pari: 15`, `p = 0.0625` | `A>B: 5, B>A: 0, pari: 15`, `p = 0.0625` |

#### Per repository, sommando i due modelli (`n=20`, 6 celle per repository)

| Confronto (`A` vs `B`) | Repository `A>B` / `B>A` | Test dei segni | Differenza (`A−B`) | Intervallo 95% |
|---|---:|---:|---:|---:|
| `r3` vs `r3_senza_fbf` | 9 / 4 | `p = 0.2668` | +0.8 pt | −14.2 / +14.2 |
| `r3` vs `bare_stesso_budget` | 8 / 5 | `p = 0.5811` | 0.0 pt | −11.7 / +10.8 |
| `r3_senza_fbf` vs `bare_stesso_budget` | 4 / 6 | `p = 0.7539` | −0.8 pt | −7.5 / +6.7 |
| `r3` vs `bare_pass1` | 11 / 4 | `p = 0.1185` | +15.0 pt | −0.8 / +30.0 |
| `r3_senza_fbf` vs `bare_pass1` | 9 / 1 | `p = 0.0215` | +14.2 pt | +5.8 / +22.5 |
| `bare_stesso_budget` vs `bare_pass1` | 10 / 0 | `p = 0.0020` | +15.0 pt | +7.5 / +22.5 |

Intervalli da ricampionamento dei 20 repository (20.000 estrazioni). **Sono questi i valori su cui basare le conclusioni.**

#### Per singola cella `(repo, run)` (`n=60` per modello, `n=120` aggregato)

> Solo descrittivo: le celle dello stesso repository non sono indipendenti, quindi questi `p` sono troppo ottimisti.

| Confronto (`A` vs `B`) | `qwen3.5:4b` (`n=60`) | `gemma4:e4b` (`n=60`) | Aggregato (`n=120`) |
|---|---:|---:|---:|
| `r3` vs `r3_senza_fbf` | `solo_A=13, solo_B=11`, `p = 0.8388` | `solo_A=7, solo_B=8`, `p = 1.0000` | `solo_A=20, solo_B=19`, `p = 1.0000` |
| `r3` vs `bare_stesso_budget` | `solo_A=12, solo_B=7`, `p = 0.3593` | `solo_A=4, solo_B=9`, `p = 0.2669` | `solo_A=16, solo_B=16`, `p = 1.0000` |
| `r3_senza_fbf` vs `bare_stesso_budget` | `solo_A=7, solo_B=4`, `p = 0.5488` | `solo_A=1, solo_B=5`, `p = 0.2188` | `solo_A=8, solo_B=9`, `p = 1.0000` |
| `r3` vs `bare_pass1` | `solo_A=18, solo_B=6`, `p = 0.0227` | `solo_A=13, solo_B=7`, `p = 0.2632` | `solo_A=31, solo_B=13`, `p = 0.0096` |
| `r3_senza_fbf` vs `bare_pass1` | `solo_A=11, solo_B=1`, `p = 0.0064` | `solo_A=8, solo_B=1`, `p = 0.0391` | `solo_A=19, solo_B=2`, `p = 0.0002` |
| `bare_stesso_budget` vs `bare_pass1` | `solo_A=7, solo_B=0`, `p = 0.0156` | `solo_A=11, solo_B=0`, `p = 0.0010` | `solo_A=18, solo_B=0`, `p = 0.00001` |

### Analisi Critica della Suite B a 3 Bracci

- **Nessun vantaggio rilevato per FBF sui 20 nuovi repository:** `r3` (`75/120`, `62.5%`) e `r3_senza_fbf` (`74/120`, `61.7%`) differiscono di `+0.8 pt`, con intervallo 95% di circa `±14 pt`. La prova non dimostra che siano equivalenti: non può escludere un effetto di diversi punti in un senso o nell'altro. Il costo invece è misurato: `r3` richiede **`1.53×`** il tempo (`2631.0 s` vs `1716.8 s`).
- **Dove FBF cambia l'esito:** `114/120` riproduttori sono validi secondo il gate (falliscono sul repo originale). Su 120 celle passa solo `r3` in **20** (es. `sbn18_src_circuit_breaker` `3/3` su `gemma4:e4b`; `sbn11_grafo_ciclo_costi` `3/3` su `qwen3.5:4b`) e passa solo `r3_senza_fbf` in **19** (es. `sbn11_grafo_ciclo_costi` e `sbn14_src_merge_intervalli` `3/3` su `gemma4:e4b`; `sbn10_src_filtro_date_fuso` `3/3` su `qwen3.5:4b`). **La causa non è stata misurata:** riproduttori e risposte dei modelli non sono stati salvati. Che un riproduttore sbagliato scarti patch corrette è un'ipotesi.
- **Difetto di selezione nel codice congelato:** in `torneo_repo_patch` una risposta RSA inutilizzabile (punteggio `(0,0,0,0)`) può sostituire una patch applicata con punteggio uguale o inferiore. Riprodotto con un modello finto con FBF attivo. È compatibile con le `5` celle di `qwen3.5:4b` con `percorso: "rsa"` e `applicata: false` (`sbn10` r1 e r2, `sbn18` r2 e r3, `sbn19` r3). L'effetto sul punteggio di `r3` non è noto; il codice non è stato corretto, per non alterare l'impronta congelata.
- **Caso `sbn17_indice_ricerca_stopword` difettoso:** `0/3` in tutti i bracci e su entrambi i modelli. Il test nascosto controlla la pulizia dei vecchi termini quando si reindicizza un documento, che la richiesta non nomina: una soluzione che fa solo quanto richiesto fallisce, aggiungendo quella pulizia passa. Abbassa tutte le percentuali ma non cambia i confronti fra bracci.
- **Confronto a parità di lettore patch e budget:** una volta condiviso `_estrai_modifiche_r3` e dato al modello nudo lo stesso budget temporale, `bare_stesso_budget` pareggia `r3` nel totale (`75/120` vs `75/120`, `p = 1.0000`), lo supera numericamente su `gemma4:e4b` (`81.7%` vs `73.3%`, `p = 0.2669`) ed è leggermente sotto su `qwen3.5:4b` (`43.3%` vs `51.7%`, `p = 0.3593`).
- **Da dove viene il guadagno:** dal passaggio dal singolo tentativo (`bare_pass1`, `57/120 = 47.5%`) a più tentativi con lo stesso lettore patch, gate statico e `existing_tests`: `r3_senza_fbf` `+14.2 pt` (`p = 0.0215` per repository) e `bare_stesso_budget` `+15.0 pt` (`p = 0.0020`). Il confronto non misura il contributo del lettore patch, che è comune a tutti i bracci. In `13` delle `18` celle guadagnate da `bare_stesso_budget` la prima patch non era stata applicata: ritentare solo quando la patch non si applica o rompe i test esistenti potrebbe dare gran parte del guadagno in meno tempo, ma **non è stato misurato**.

---

## 2. Misure Iniziali di Sviluppo (Suite B 10 repo, Suite A 24 task, GRC)

### Track 1 (Sviluppo) — Suite B iniziale (`10` repository multi-file, `test_nascosti` isolati)

> **Avvertenza metodologica:** la corsa iniziale di `gemma4:e4b` (`7/10`, file `suite_b_r3_gemma4_e4b.json`) **precede** l'introduzione dell'estrattore di ripiego `_estrai_modifiche_r3` e l'aggiornamento del prompt patch (aggiunti successivamente per la corsa di `qwen3.5:4b` e poi congelati per il benchmark a 3 bracci della Sezione 1). Inoltre i confronti storici `bare_nudo` / `verice_r2` provengono da `report_codice_r2.md` senza parità di lettore patch né di budget temporale.

| Modello | `bare_nudo` | `verice_pre_r2` | `verice_r2` | `verice_r3` iniziale (`k=4`) | Patch applicate R3 | Riproduttori FBF validi | Spill WDDM |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`gemma4:e4b`** (4B)† | 5/10 (50.0%) | 4/10 (40.0%) | 2/10 (20.0%) | **7/10 (70.0%)** | 10/10 (100%) | 9/10 (90%) | 0/10 |
| **`qwen3.5:4b`** (4B) | 2/10 (20.0%) | 3/10 (30.0%) | 4/10 (40.0%) | **6/10 (60.0%)** | 7/10 (70%) | 9/10 (90%) | 0/10* |
| `qwen3.8:27b-q4_K_M` (ref) | 8/10 (80.0%) | — | — | — | — | — | — |

† Corsa `gemma4:e4b` eseguita prima dell'estrattore `_estrai_modifiche_r3` e del prompt aggiornato.  
\* Nota WDDM live: in una prima esecuzione di `qwen3.5:4b` subito dopo il cambio modello da `gemma4:e4b`, la guardia PDH `controlla_spill_wddm()` ha rilevato un vero spill transitorio (`spill_wddm: true`) su `sb01` durante lo swap in VRAM; a regime caldo gli spill sono stati `0/10` su entrambi i modelli (e `0/120` nella Suite B congelata).

- Su questi 10 repository, `verice_r3` ha superato la regressione `50% → 20%` osservata su `gemma4:e4b` in `verice_r2` (dove `existing_tests` già verdi facevano accettare patch incomplete al Tentativo 1), ma il benchmark controllato a 3 bracci della Sezione 1 mostra che sui 20 nuovi repository quel recupero non è attribuibile al solo FBF.
- Su `sb02_src_layout_cache_chiavi` (`gemma4:e4b`), il fix vincente è stato prodotto dal passo di 1-round RSA (`percorso: "rsa"`).
- Su `qwen3.5:4b`, prima di `_estrai_modifiche_r3`, `8/10` repo avevano `applicata: false` (`1/10` pass) perché il 4B emetteva blocchi ```` ```python file=... ```` anziché delimitatori `<<<<<<< CERCA`; l'estrattore di ripiego ha portato la corsa a `6/10 (60.0%)` in `17.2 s` medi/repo.

---

### Track 2 — Suite A (`24` compiti algoritmici multi-vincolo, `test_nascosti` isolati)

> **Stato:** tuning su Suite A **chiuso** (nessuna ulteriore iterazione su `torneo_sintesi`).

| Modello | `bare_nudo` | `verice_pre_r2` | `verice_r2` | `verice_r3` (`k=4`, `max_token=2048`) | Tempi (`pre_r2` / `r2` / `r3`) | Spill WDDM |
|---|---:|---:|---:|---:|---:|---:|
| **`qwen3.5:4b`** (4B) | 1/24 (4.2%) | 0/24 (0.0%) | 3/24 (12.5%) | **4/24 (16.7%)** | `480 s` / `3190 s` / `1551 s` | 0/24 |
| **`gemma4:e4b`** (4B) | 0/24 (0.0%) | **6/24 (25.0%)** | 5/24 (20.8%) | 5/24 (20.8%) | **`926 s`** (`925.67 s`) / `3502 s` / `1377 s` | 0/24 |
| `qwen3.8:27b-q4_K_M` (ref) | 14/24 (58.3%) | — | — | — | `1994 s` (`bare`) | — |

**Analisi critica su Suite A:**
- Su `gemma4:e4b`, **`verice_pre_r2` (`6/24 = 25.0%` in `926 s`) resta superiore sia a `verice_r2` (`5/24` in `3502 s`) sia a `verice_r3` (`5/24` in `1377 s`)**. Rispetto a `verice_r2`, `verice_r3` riduce il tempo di esecuzione (`2.06×` su `qwen3.5:4b`, `2.54×` su `gemma4:e4b`), ma non supera `verice_pre_r2` su `gemma4:e4b`.
- Su `gemma4:e4b`, `5/5` successi R3 (`sa02`, `sa03`, `sa05`, `sa10`, `sa17`) sono arrivati da 1-round RSA (`percorso: "rsa"`); su `qwen3.5:4b`, RSA ha recuperato `sa01` e `sa17`.
- **Ablazione `max_token=4096` su `sa01..sa08` (`gemma4:e4b`):** `2/8 (25.0%)` in `867 s` contro `3/8 (37.5%)` in `457 s` a `max_token=2048` (`1.9×` più lenta senza guadagno). Il collo di bottiglia su Suite A è l'assenza di un oracolo esterno sulle specifiche complesse (SemVer 2.0, Vixie Cron, 2-SAT, Buddy Allocator): i test auto-scritti da un 4B condividono i punti ciechi del codice.

---

### Track 3 — GRC R3 (`r3_neurosimbolico.py`: vincoli, unità, omoglifi ID, astensioni e held-out)

#### Corsa iniziale live (`6` casi di sviluppo `grc_r3`)

| Modello | Accuratezza `grc_r3` | Decisi in Python (`0.00 s`, 0 chiamate LLM) | Decisi via DCCD (`modello`) | Tempo medio |
|---|---:|---:|---:|---:|
| **`qwen3.5:4b`** | 6/6 (100.0%) | 5/6 (`g01`–`g05`) | 1/6 (`g06`, `dccd: true`) | `1.08 s` (`6.46 s` tot con cold load) |
| **`gemma4:e4b`** | 6/6 (100.0%) | 5/6 (`g01`–`g05`) | 1/6 (`g06`, `dccd: true`) | `1.87 s` (`11.21 s` tot con cold load) |

#### Indurimento del verificatore simbolico e `40` test di regressione

Il verificatore simbolico in `src/verice/vestiti/grc/r3_neurosimbolico.py` è stato modificato per ridurre i falsi positivi e i falsi negativi. **Non basta: vedi la verifica su clausole reali più sotto.** Regole aggiunte:
- **Giorni lavorativi vs giorni di calendario:** unità separate (`durata_lavorativa_g` vs `durata_s`), con astensione esplicita (`None`) nei confronti misti (es. `5 giorni lavorativi` vs `5 giorni di calendario` o `7 giorni`).
- **Equivalenza `12 mesi == 1 anno`:** dimensione dedicata `durata_mesi` (`1 anno = 12 mesi` esatti); nei confronti misti mesi/anni vs giorni si usano intervalli di calendario conservativi (es. `365 giorni` vs `1 anno` e `30 giorni` vs `1 mese` si astengono, mentre casi disgiunti come `5 giorni` vs `1 mese` restano decidibili).
- **Negazioni ed eccezioni:** astensione (`None`) in presenza di negazioni residue (`non`, `not`, `senza`, `salvo`, `tranne`, `deroga`, `escluso`, `eccezione`, ecc.) dopo aver rimosso gli operatori comparativi leciti (`non oltre`, `non meno di`, `non superiore a`, `non inferiore a`).
- **Soggetti o ambiti diversi:** astensione (`None`) quando le frasi riferiscono codici/ID diversi, assi semantici incompatibili (es. amministratori vs utenti standard, giornaliero vs mensile, backup vs log/notifiche, alta vs bassa criticità) o lemmi di dominio disgiunti.
- **Identificativi e omoglifi (`confronta_identificativi`):** rimossa la regola Hamming-1 generica; segnala solo sostituzioni puramente visive (`0/O`, `1/I/L`, `5/S`, `8/B`, `2/Z`) e si astiene (`None`) quando gli ID differiscono per almeno un carattere reale (es. `CT-014` vs `CT-015`, `BF-1HTJA` vs `BF-1HTJB`).
- **Test dedicati:** test unitari in `tests/test_verice_r3_prototipo.py` più `40` casi in `tests/test_verice_r3_grc_heldout.py` (`30` di vincoli + `10` di identificativi), tutti superati. Nonostante il nome del file **non sono una validazione indipendente**: li ha scritti lo stesso agente insieme alle regole. Valgono come test di regressione.

#### Verifica su `190` coppie da clausole reali (23/12/2026, una esecuzione, senza modelli)

`valuta_vincolo_comparativo` sulle coppie di `docs/misure/estrazione_campi/coppie.json` (norme UE, NIST, foglietti illustrativi):

| Etichetta della coppia | `supportata` | `contraddetta` | Astensione | Totale |
|---|---:|---:|---:|---:|
| `coerente` | 9 | 1 | 48 | 58 |
| `errore` | **19** | 9 | 72 | 100 |
| `non_riferibile` | 0 | 3 | 29 | 32 |

- A due classi (coerente / non coerente): `41` coppie decise, `21` giuste e `20` sbagliate. **`19` dei `28` verdetti `supportata` sono bozze alterate.** I `contraddetta` sono giusti `12` volte su `13`.
- Il controllo confronta quasi solo numero e unità. Dichiara `supportata`, per esempio: «conservati per 12 mesi» / «cancellati dopo 12 mesi»; «revocato entro 24 ore dalla cessazione» / «concesso entro 24 ore dalla richiesta»; «deve» / «dovrebbe».
- In `verifica_affermazione_r3` questi verdetti hanno `confidenza: "deterministica"`: saltano la verifica del modello e il falsificatore non li riesamina.
- Si astiene su «in 3 giorni» / «entro 7 giorni», che per la regola di Verice (ogni scostamento dalla fonte è un errore) va segnalato. Legge «1.000 giorni» come 1 giorno.
- Limite: coppie ed etichette sono state scritte da un modello linguistico e il controllo alla cieca non è ancora stato fatto. Il verificatore non va corretto guardando queste coppie.

---

## 3. File dei Risultati Raw (riproducibili)

- **Suite B congelata 3 bracci (`20` nuovi repo × `3` run × `2` modelli):**
  - `docs/misure/r3_prototipo/casi_suite_b_nuovi.json`
  - `docs/misure/r3_prototipo/suite_b_nuovi_3arm_esecuzioni.jsonl` (`120` record; resta in locale, non pubblicato; contiene gli esiti, non le risposte dei modelli)
  - `docs/misure/r3_prototipo/suite_b_nuovi_3arm_riepilogo.json`
- **Misure iniziali di sviluppo:**
  - `docs/misure/r3_prototipo/grc_r3_qwen35_4b.json`
  - `docs/misure/r3_prototipo/grc_r3_gemma4_e4b.json`
  - `docs/misure/r3_prototipo/suite_b_r3_gemma4_e4b.json` *(pre-estrattore `_estrai_modifiche_r3` e pre-prompt aggiornato)*
  - `docs/misure/r3_prototipo/suite_b_r3_qwen35_4b.json`
  - `docs/misure/r3_prototipo/suite_a_r3_qwen35_4b.json`
  - `docs/misure/r3_prototipo/suite_a_r3_gemma4_e4b.json`
  - `docs/misure/r3_prototipo/suite_a_r3_gemma4_e4b_4096_lim8.json`

---

## 4. Stato e Raccomandazioni (R&D → Produzione)

1. **Già su `feat/motore-gestito`:**
   - **Phase 1 (`b679689`)** e **Phase 2 (`80f3ac2`)** (bugfix + Windows PDH WDDM Guard + primitive `chat_parallela` / `chat_dccd` / `cache_prompt` / `seed`).
2. **Candidato da portare avanti (il ramo R3 resta locale):**
   - **Lettore patch tollerante (`_estrai_modifiche_r3`) + più tentativi, senza FBF:** da `47.5%` (`bare_pass1`) a `61.7%` (`r3_senza_fbf`, `14.3 s/repo`, `p = 0.0215` per repository) o `62.5%` (`bare_stesso_budget`, `25.1 s/repo`, `p = 0.0020`). Prima di integrarlo, misurare la variante che ritenta solo se la patch non si applica o rompe i test esistenti.
3. **Non pronto per il merge predefinito (da lasciare sperimentale / da ridisegnare):**
   - **GRC simbolico (`r3_neurosimbolico.py`): non integrare.** Approva bozze alterate (`19` dei `28` `supportata` sulle clausole reali). Come minimo non deve più poter dichiarare `supportata`. La strada da seguire è la prova sull'estrazione dei campi (`docs/misure/estrazione_campi/`).
   - **Gate Fail-Before-Fix (`torneo_repo_patch` con FBF attivo):** nessun vantaggio rilevato rispetto a `r3_senza_fbf` (`75/120` vs `74/120`, intervallo 95% circa `±14 pt`) né a `bare_stesso_budget` (`75/120` vs `75/120`), con `+53%` di tempo rispetto a `r3_senza_fbf`. Per riprovarlo servono: correzione del difetto di selezione, salvataggio di riproduttori e risposte, un controllo sul riproduttore prima di usarlo come gate.
   - **Suite A (`torneo_sintesi`):** non supera `verice_pre_r2` su `gemma4:e4b` (`5/24` vs `6/24`); tuning chiuso.
   - **Online Attention-Matching KV Compaction (kernel CUDA/C++):** sulla RTX 5080 con KV `q8_0` e `OLLAMA_NUM_PARALLEL=4` gli spill WDDM sono stati `0/120` anche su Suite B congelata; un kernel custom ha senso solo se il target si sposta su contesti `64K–128K` o modelli `27B–35B` stretti in 16 GB.
