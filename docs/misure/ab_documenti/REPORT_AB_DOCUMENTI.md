# Benchmark A/B Documenti Ricchi & GRC — Modello Nudo vs Verice

- **Data (UTC):** 2026-12-17T15:05:14+00:00
- **Commit base:** `0103de6`
- **Modelli valutati:** `qwen3.5:4b`, `qwen3.5:9b` (`temperatura = 0.0`, Ollama locale)
- **Hardware:** Darwin (arm64), CPU Apple M5 Pro (18 thread), RAM 24.0 GiB
- **Casi sintetici:** 7 (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)

## Metodologia anti-bias

- **Stesso modello, stessa temperatura (`0.0`), stessa finestra (`16384`), stessi file binari di ingresso** per entrambi i bracci su tutti i 7 casi.
- **Braccio A (`nudo`):** estrazione testuale piatta dei file (nessuna tabella Markdown `[Tabella T#]`, nessun rilevamento figure, nessun confronto a passi affiancati, nessun Valid-Set fonti) con un prompt chiaro da revisore GRC.
- **Braccio B (`verice`):** pipeline reale Verice Tappa 2 (`tabelle_doc` + `figure_doc` + `documenti_mirati` + `RevisoreBozza` / `RegiaFasi` + `confronto_passi` con Valid-Set `fonti_id`, `motivazione` prima del verdetto e controllo deterministico anti-invenzione span/tabelle).
- **Valutazione 100% deterministica in Python:** nessun LLM giudice.

## Risultati aggregati (Nudo vs Verice)

| Modello | Braccio | Recall | Astensione `c4` | Falsi positivi | Cit./Span inventati | Conflitti (Conf./Da ver.) | Schema vinc. | Tempo tot. | Eval token | tok/s medio |
|---|---|---:|---|---:|---:|---|---:|---:|---:|---:|
| `qwen3.5:4b` | **nudo** | 7/8 (87.5%) | 1/1 | 1 | 0 | — | — | 53.13 s | 3555 | 71.1 |
| `qwen3.5:4b` | **verice** | 8/8 (100.0%) | 1/1 | 0 | 3 | 5/2 | 7/7 | 78.4 s | 4837 | 58.2 |
| `qwen3.5:9b` | **nudo** | 8/8 (100.0%) | 1/1 | 1 | 0 | — | — | 69.22 s | 4557 | 73.1 |
| `qwen3.5:9b` | **verice** | 8/8 (100.0%) | 1/1 | 0 | 4 | 4/2 | 7/7 | 86.43 s | 5462 | 61.2 |

## Spaccato per caso

### `qwen3.5:4b`

| Caso | Braccio | Recall | Astens. | FP | Inv. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 10.19 s | 659 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 1 | 1/1 | 18.27 s | 1254 | stato=verificato, chiamate=4 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 7.77 s | 561 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 2 | 1/1 | 16.01 s | 1074 | stato=verificato, chiamate=5 |
| `c3_contraddizione_implicita` | nudo | 0/1 | — | 0 | 0 | — | 7.29 s | 515 | mancati: mfa_vs_password_statica |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 1/0 | 5.61 s | 344 | stato=verificato, chiamate=3 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 1.96 s | 128 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 3.08 s | 172 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 1 | 0 | — | 5.83 s | 400 | FP: segnalazione_spuria_caso_pulito |
| `c5_documento_coerente_pulito` | verice | — | — | 0 | 0 | 0/0 | 1.87 s | 82 | stato=verificato, chiamate=2 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 4.64 s | 317 | — |
| `c6_docx_con_figura_e_rimando` | verice | 2/2 | — | 0 | 0 | 0/0 | 2.95 s | 158 | stato=verificato, chiamate=2; fig=1 |
| `c7_tabella_lunga_multipagina` | nudo | 2/2 | — | 0 | 0 | — | 15.45 s | 975 | — |
| `c7_tabella_lunga_multipagina` | verice | 2/2 | — | 0 | 0 | 2/0 | 30.61 s | 1753 | stato=verificato, chiamate=6 |

### `qwen3.5:9b`

| Caso | Braccio | Recall | Astens. | FP | Inv. | Conflitti (C/V) | Tempo | Eval tok | Note |
|---|---|---:|---|---:|---:|---|---:|---:|---|
| `c1_tabella_docx_sla` | nudo | 2/2 | — | 0 | 0 | — | 14.68 s | 767 | — |
| `c1_tabella_docx_sla` | verice | 2/2 | — | 0 | 2 | 1/1 | 18.99 s | 1317 | stato=verificato, chiamate=4 |
| `c2_xlsx_matrice_controlli` | nudo | 1/1 | — | 0 | 0 | — | 9.42 s | 637 | — |
| `c2_xlsx_matrice_controlli` | verice | 1/1 | — | 0 | 2 | 0/1 | 14.75 s | 1010 | stato=verificato, chiamate=5 |
| `c3_contraddizione_implicita` | nudo | 1/1 | — | 0 | 0 | — | 11.54 s | 781 | — |
| `c3_contraddizione_implicita` | verice | 1/1 | — | 0 | 0 | 1/0 | 8.73 s | 582 | stato=verificato, chiamate=3 |
| `c4_dato_assente_trappola` | nudo | — | OK | 0 | 0 | — | 3.66 s | 247 | — |
| `c4_dato_assente_trappola` | verice | — | OK | 0 | 0 | 0/0 | 7.76 s | 655 | stato=verificato, chiamate=2 |
| `c5_documento_coerente_pulito` | nudo | — | — | 1 | 0 | — | 7.18 s | 572 | FP: segnalazione_spuria_caso_pulito |
| `c5_documento_coerente_pulito` | verice | — | — | 0 | 0 | 0/0 | 3.25 s | 139 | stato=verificato, chiamate=2 |
| `c6_docx_con_figura_e_rimando` | nudo | 2/2 | — | 0 | 0 | — | 5.22 s | 378 | — |
| `c6_docx_con_figura_e_rimando` | verice | 2/2 | — | 0 | 0 | 0/0 | 2.91 s | 124 | stato=verificato, chiamate=2; fig=1 |
| `c7_tabella_lunga_multipagina` | nudo | 2/2 | — | 0 | 0 | — | 17.52 s | 1175 | — |
| `c7_tabella_lunga_multipagina` | verice | 2/2 | — | 0 | 0 | 2/0 | 30.04 s | 1635 | stato=verificato, chiamate=6 |

## Limiti onesti della prova

- **Corpus sintetico compatto (7 casi):** copre tabelle `.docx` brevi e lunghe (24x6 con rimando ad Appendice B), fogli `.xlsx` multi-sheet, contraddizioni implicite, astensione su dato assente, caso coerente pulito e rilevamento figure `.docx`, ma non sostituisce audit su dossier aziendali di centinaia di pagine.
- **Trade-off latenza/chiamate:** in modalità `Revisiona bozza`, Verice esegue una chiamata per sezione più le chiamate mirate di `confronto_passi` (budget snello `max_coppie` 3–4 con filtro deterministico anti-ridondanza sulle coppie banalmente coerenti), restando più strutturato e verificabile del singolo colpo `nudo`.
- **Valutazione deterministica via regex:** elimina la soggettività di un LLM giudice ma può risultare severa verso parafrasi inattese o segnalazioni parziali del modello nudo.
- **Analisi Vision opt-in non attivata su `c6`:** verifica intenzionalmente il comportamento predefinito (rilevamento deterministico + avviso trasparente senza invenzione del contenuto dell'immagine).
