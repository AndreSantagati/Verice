# Fase 7d: Verice contro verice_7c su più serie

- **Data (UTC):** 2026-12-22T13:11:01+00:00 · **commit:** `0285775` · **generatore:** versione 1
- **prova3:** 24 casi (12 lunghi), 144 esecuzioni lette da `docs/misure/ab_documenti_duri/prova3`, impronta `8472bfaf836ae348676fae93045099a86dd40d04c96ac00bf233b96942ddc598`
- **prova3_extra:** 24 casi (12 lunghi), 96 esecuzioni lette da `docs/misure/ab_documenti_duri/prova3_extra`, impronta `049935a9ce7e2afbd77a09fd3b31038a65531a69c7b3a425f2e5f434497f973f`
- **`qwen3.5:4b`:** 48 casi su 48
- **`qwen3.5:9b`:** 48 casi su 48
- **`qwen4:35b-a3b-q4_K_M`:** 24 casi su 24
- Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`, sezione «Fase 7d».

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Con le segnalazioni deboli | p | Errori trovati: dopo/prima | Δ recall | Ritirati, declassati (su frasi sbagliate) | Funziona? |
|---|---|---:|---|---:|---|---:|---|---|
| `qwen3.5:4b` | 29/117 su 288 (0/88) | < 0,0001 | 121/199 su 288 (0/78) | < 0,0001 | 240/222 su 240 (18/0) | 7,5 | 96, 15 (0) | sì |
| `qwen3.5:9b` | 14/51 su 288 (0/37) | < 0,0001 | 130/168 su 288 (0/38) | < 0,0001 | 240/226 su 240 (14/0) | 5,8 | 37, 17 (0) | sì |
| `qwen4:35b-a3b-q4_K_M` | 1/13 su 144 (0/12) | 0,0005 | 35/52 su 144 (0/17) | < 0,0001 | 120/114 su 120 (6/0) | 5,0 | 6, 12 (0) | sì |

| Modello | Affermazioni decise in codice | Chiamate al modello: dopo/prima | Tempo: dopo/prima |
|---|---:|---:|---:|
| `qwen3.5:4b` | 528/576 | 288/792 | 1101,0/1727,5 s |
| `qwen3.5:9b` | 528/576 | 288/792 | 1655,9/2730,7 s |
| `qwen4:35b-a3b-q4_K_M` | 264/288 | 129/379 | 2292,2/3235,7 s |

Regola scritta prima: per un modello la 7d funziona se i falsi positivi calano con p < 0.05, calano con p < 0.05 anche contando le segnalazioni deboli, gli errori trovati non calano di più di 5 punti e al massimo 1 rilievo ritirato o declassato riguarda una frase davvero sbagliata. «Dopo» = Verice con giudice e arbitrato, «prima» = verice_7c. I due bracci usano le stesse risposte del modello; il tempo è quello che ogni braccio avrebbe avuto da solo.

**Esito della 7d (4B e 9B insieme): riuscita.**
