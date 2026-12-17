# Benchmark A/B Documenti Ricchi & GRC — Modello Nudo vs Verice

- **Data (UTC):** 2026-12-17T14:48:28+00:00
- **Commit base:** `d1b5af6`
- **Modelli valutati:** `qwen3.5:4b`, `qwen3.5:9b` (`temperatura = 0.0`, Ollama locale)
- **Hardware:** Darwin (arm64), CPU Apple M5 Pro (18 thread), RAM 24.0 GiB
- **Casi sintetici:** 6 (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)

## Metodologia anti-bias

- **Stesso modello, stessa temperatura (`0.0`), stessa finestra (`16384`), stessi file binari di ingresso** per entrambi i bracci su tutti i 6 casi.
- **Braccio A (`nudo`):** estrazione testuale piatta dei file (nessuna tabella Markdown `[Tabella T#]`, nessun rilevamento figure, nessun confronto a passi affiancati, nessun Valid-Set fonti) con un prompt chiaro da revisore GRC.
- **Braccio B (`verice`):** pipeline reale Verice Tappa 2 (`tabelle_doc` + `figure_doc` + `documenti_mirati` + `RevisoreBozza` / `RegiaFasi` + `confronto_passi` con Valid-Set `fonti_id`, `motivazione` prima del verdetto e controllo deterministico anti-invenzione span/tabelle).
- **Valutazione 100% deterministica in Python:** nessun LLM giudice.

## Risultati aggregati (Nudo vs Verice)

| Modello | Braccio | Recall | Astensione `c4` | Falsi positivi | Cit./Span inventati | Conflitti (Conf./Da ver.) | Schema vinc. | Tempo tot. | Eval token | tok/s medio |
|---|---|---:|---|---:|---:|---|---:|---:|---:|---:|
| `qwen3.5:4b` | **nudo** | 6/6 (100.0%) | 1/1 | 1 | 0 | — | — | 36.8 s | 2469 | 70.5 |
| `qwen3.5:4b` | **verice** | 5/6 (83.3%) | 1/1 | 0 | 2 | 4/1 | 6/6 | 116.75 s | 7762 | 64.5 |
| `qwen3.5:9b` | **nudo** | 6/6 (100.0%) | 1/1 | 0 | 0 | — | — | 45.53 s | 2962 | 71.6 |
| `qwen3.5:9b` | **verice** | 6/6 (100.0%) | 1/1 | 1 | 3 | 2/2 | 6/6 | 121.11 s | 8095 | 66.6 |

## Spaccato per caso

### `qwen3.5:4b`

| Caso | Braccio | Recall | Astens. | FP | Inv. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 10.09 s | 632 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 0 | 2/0 | 21.6 s | 1467 | stato=verificato, chiamate=6 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 6.97 s | 487 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 2 | 1/1 | 27.95 s | 1856 | stato=verificato, chiamate=6 |
| `c3_contraddizione_implicita` | nudo | 1/1 | — | 0 | 0 | — | 7.13 s | 493 | — |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 1/0 | 6.77 s | 429 | stato=verificato, chiamate=3 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 2.65 s | 177 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 3.11 s | 172 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 1 | 0 | — | 5.85 s | 400 | FP: segnalazione_spuria_caso_pulito |
| `c5_documento_coerente_pulito` | verice | — | — | 0 | 0 | 0/0 | 34.38 s | 2289 | stato=verificato, chiamate=9 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 4.11 s | 280 | — |
| `c6_docx_con_figura_e_rimando` | verice | 1/2 | — | 0 | 0 | 0/0 | 22.94 s | 1549 | mancati: tabella_soglie_intatta; stato=verificato, chiamate=8; fig=1 |

### `qwen3.5:9b`

| Caso | Braccio | Recall | Astens. | FP | Inv. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 11.98 s | 634 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 2 | 1/1 | 25.87 s | 1760 | stato=verificato, chiamate=6 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 8.57 s | 608 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 1 | 0/1 | 24.16 s | 1615 | stato=verificato, chiamate=6 |
| `c3_contraddizione_implicita` | nudo | 1/1 | — | 0 | 0 | — | 7.38 s | 477 | — |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 1/0 | 8.68 s | 520 | stato=verificato, chiamate=3 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 3.89 s | 249 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 9.17 s | 655 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 0 | 0 | — | 7.03 s | 523 | — |
| `c5_documento_coerente_pulito` | verice | — | — | 1 | 0 | 0/0 | 30.48 s | 2023 | FP: rilievo_errore:Protocolli di trasporto; stato=verificato, chiamate=8 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 6.68 s | 471 | — |
| `c6_docx_con_figura_e_rimando` | verice | 2/2 | — | 0 | 0 | 0/0 | 22.75 s | 1522 | stato=verificato, chiamate=8; fig=1 |

## Limiti onesti della prova

- **Corpus sintetico compatto (6 casi):** copre tabelle `.docx`, fogli `.xlsx` multi-sheet, contraddizioni implicite, astensione su dato assente, caso coerente pulito e rilevamento figure `.docx`, ma non sostituisce audit su documenti aziendali di decine o centinaia di pagine.
- **Trade-off latenza/chiamate:** in modalità `Revisiona bozza`, Verice esegue una chiamata per sezione più le chiamate mirate di `confronto_passi` (con tetto `max_coppie=6`), risultando più lento del singolo colpo `nudo` in cambio di provenienza vincolata, verifiche deterministiche anti-invenzione e controlli automatici ripetibili.
- **Valutazione deterministica via regex:** elimina la soggettività di un LLM giudice ma può risultare severa verso parafrasi inattese o segnalazioni parziali del modello nudo.
- **Analisi Vision opt-in non attivata su `c6`:** verifica intenzionalmente il comportamento predefinito (rilevamento deterministico + avviso trasparente senza invenzione del contenuto dell'immagine).
