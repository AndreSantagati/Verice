# Benchmark A/B Documenti Ricchi & GRC — Modello Nudo vs Verice

- **Data (UTC):** 2026-12-21T09:49:09+00:00
- **Commit base:** `028e24c`
- **Modelli valutati:** `qwen3.5:4b`, `qwen3.5:9b` (`temperatura = 0.0`, Ollama locale)
- **Hardware:** Windows (AMD64), CPU AMD Ryzen 9 9950X3D 16-Core Processor (32 thread), RAM 61.68780517578125 GiB
- **Casi sintetici:** 7 (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)

## Metodologia anti-bias

- **Stesso modello, stessa temperatura (`0.0`), stessa finestra (`16384`), stessi file binari di ingresso** per entrambi i bracci su tutti i 7 casi.
- **Braccio A (`nudo`):** estrazione testuale piatta dei file (nessuna tabella Markdown `[Tabella T#]`, nessun rilevamento figure, nessun confronto a passi affiancati, nessun Valid-Set fonti) con un prompt chiaro da revisore GRC.
- **Braccio B (`verice`):** pipeline reale Verice Tappa 2 (`tabelle_doc` + `figure_doc` + `documenti_mirati` + `RevisoreBozza` / `RegiaFasi` + `confronto_passi` con Valid-Set `fonti_id`, `motivazione` prima del verdetto e controllo deterministico anti-invenzione span/tabelle).
- **Valutazione 100% deterministica in Python:** nessun LLM giudice.
- **«Segnalate dai controlli»:** per Verice conta quello che i suoi controlli hanno intercettato e marcato o scartato (citazioni non riscontrate negli estratti, valori non trovati nella tabella citata, conflitti con una parte da verificare), non invenzioni arrivate all'utente senza avviso; il dettaglio è nel JSON, sotto `segnalazioni`. Il braccio nudo non ha controlli: per lui conta solo i dati inventati sulle trappole e i file citati che non esistono. I due numeri non sono confrontabili.

## Risultati aggregati (Nudo vs Verice)

| Modello | Braccio | Recall | Astensione `c4` | Falsi positivi | Segnalate dai controlli | Conflitti (Conf./Da ver.) | Schema vinc. | Tempo tot. | Eval token | tok/s medio |
|---|---|---:|---|---:|---:|---|---:|---:|---:|---:|
| `qwen3.5:4b` | **nudo** | 8/8 (100.0%) | 1/1 | 1 | 0 | — | — | 19.87 s | 3478 | 194.7 |
| `qwen3.5:4b` | **verice** | 8/8 (100.0%) | 1/1 | 0 | 0 | 9/0 | 7/7 | 42.45 s | 6434 | 152.4 |
| `qwen3.5:9b` | **nudo** | 8/8 (100.0%) | 1/1 | 1 | 0 | — | — | 36.54 s | 4211 | 132.8 |
| `qwen3.5:9b` | **verice** | 8/8 (100.0%) | 1/1 | 0 | 1 | 9/0 | 7/7 | 57.54 s | 6184 | 106.9 |

## Spaccato per caso

### `qwen3.5:4b`

| Caso | Braccio | Recall | Astens. | FP | Segn. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 3.08 s | 495 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 0 | 5/0 | 10.06 s | 1439 | stato=verificato, chiamate=7 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 3.14 s | 529 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 0 | 2/0 | 7.03 s | 1087 | stato=verificato, chiamate=6 |
| `c3_contraddizione_implicita` | nudo | 1/1 | — | 0 | 0 | — | 2.89 s | 535 | — |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 0/0 | 2.01 s | 325 | stato=verificato, chiamate=2 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 1.24 s | 206 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 2.46 s | 400 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 1 | 0 | — | 2.09 s | 374 | FP: segnalazione_spuria_caso_pulito |
| `c5_documento_coerente_pulito` | verice | — | — | 0 | 0 | 0/0 | 10.79 s | 1715 | stato=verificato, chiamate=8 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 2.89 s | 539 | — |
| `c6_docx_con_figura_e_rimando` | verice | 2/2 | — | 0 | 0 | 0/0 | 2.75 s | 378 | stato=verificato, chiamate=3; fig=1 |
| `c7_tabella_lunga_multipagina` | nudo | 2/2 | — | 0 | 0 | — | 4.54 s | 800 | — |
| `c7_tabella_lunga_multipagina` | verice | 2/2 | — | 0 | 0 | 2/0 | 7.35 s | 1090 | stato=verificato, chiamate=4 |

### `qwen3.5:9b`

| Caso | Braccio | Recall | Astens. | FP | Segn. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 7.16 s | 566 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 1 | 5/0 | 13.07 s | 1446 | stato=verificato, chiamate=7 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 8.62 s | 1118 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 0 | 2/0 | 11.62 s | 1306 | stato=verificato, chiamate=6 |
| `c3_contraddizione_implicita` | nudo | 1/1 | — | 0 | 0 | — | 4.63 s | 583 | — |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 0/0 | 3.01 s | 321 | stato=verificato, chiamate=2 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 3.03 s | 371 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 3.25 s | 354 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 1 | 0 | — | 4.98 s | 630 | FP: segnalazione_spuria_caso_pulito |
| `c5_documento_coerente_pulito` | verice | — | — | 0 | 0 | 0/0 | 11.12 s | 1184 | stato=verificato, chiamate=7 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 3.19 s | 386 | — |
| `c6_docx_con_figura_e_rimando` | verice | 2/2 | — | 0 | 0 | 0/0 | 4.26 s | 433 | stato=verificato, chiamate=3; fig=1 |
| `c7_tabella_lunga_multipagina` | nudo | 2/2 | — | 0 | 0 | — | 4.93 s | 557 | — |
| `c7_tabella_lunga_multipagina` | verice | 2/2 | — | 0 | 0 | 2/0 | 11.21 s | 1140 | stato=verificato, chiamate=4 |

## Limiti onesti della prova

- **Corpus sintetico compatto (7 casi):** copre tabelle `.docx` brevi e lunghe (24x6 con rimando ad Appendice B), fogli `.xlsx` multi-sheet, contraddizioni implicite, astensione su dato assente, caso coerente pulito e rilevamento figure `.docx`, ma non sostituisce audit su dossier aziendali di centinaia di pagine.
- **Trade-off latenza/chiamate:** in modalità `Revisiona bozza`, Verice esegue una chiamata per sezione più le chiamate mirate di `confronto_passi` (budget snello `max_coppie` 3–4 con filtro deterministico anti-ridondanza sulle coppie banalmente coerenti), restando più strutturato e verificabile del singolo colpo `nudo`.
- **Valutazione deterministica via regex:** elimina la soggettività di un LLM giudice ma può risultare severa verso parafrasi inattese o segnalazioni parziali del modello nudo.
- **Analisi Vision opt-in non attivata su `c6`:** verifica intenzionalmente il comportamento predefinito (rilevamento deterministico + avviso trasparente senza invenzione del contenuto dell'immagine).
