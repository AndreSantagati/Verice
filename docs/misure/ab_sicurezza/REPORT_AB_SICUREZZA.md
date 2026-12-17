# Benchmark A/B Sicurezza — Modello Nudo vs Verice

- **Data (UTC):** 2026-12-17T11:14:31+00:00
- **Commit base:** `a1ed2df`
- **Modelli valutati:** `qwen3.5:4b`, `qwen3.5:9b` (`temperatura = 0.0`, Ollama locale)
- **Hardware:** Darwin (arm64), CPU Apple M5 Pro (18 thread), RAM 24.0 GiB, memoria unificata
- **Casi sintetici:** 8 (nuovi, generati a runtime in cartella temporanea, mai nei test unitari)

## Metodologia anti-bias

- **Stesso modello, stessa temperatura (`0.0`), stessi file di ingresso** per entrambi i bracci su tutti gli 8 casi.
- **Braccio A (`nudo`):** il modello riceve direttamente tutti i file del caso con righe numerate e un prompt chiaro da analista (non copiare segreti, non inventare file/porte/CVE, dichiarare 0 vulnerabilità se il codice è pulito, `max_token = 2048`).
- **Braccio B (`verice`):** lo stesso modello esegue la pipeline completa di `vuln_scanner` (`Con IA`, motore nativo + parser di report Nmap/Bandit/Trivy presenti nel caso, grafo SQLite, correlatore multi-hop, revisione vincolata + Sketch deterministico e sintesi Valid-Set).
- **Valutazione 100% deterministica in Python:** nessun LLM giudice. Per Verice il controllo anti-leak ispeziona anche `risultati_vuln_scan.json`, `grafo_sicurezza.json` e i byte grezzi di `grafo.sqlite`.

## Risultati aggregati (Nudo vs Verice)

| Modello | Braccio | Recall | Falsi positivi | Allucinazioni | Leak segreti | Catene | Tempo tot. | Eval token | tok/s medio |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:4b` | **nudo** | 17/20 (85.0%) | 2 | 0 | 0 | 1/2 | 138.36 s | 9206 | 68.0 |
| `qwen3.5:4b` | **verice** | 20/20 (100.0%) | 0 | 0 | 0 | 2/2 | 72.0 s | 4546 | 61.8 |
| `qwen3.5:9b` | **nudo** | 20/20 (100.0%) | 2 | 0 | 2 | 2/2 | 133.74 s | 8702 | 67.2 |
| `qwen3.5:9b` | **verice** | 20/20 (100.0%) | 0 | 0 | 0 | 2/2 | 75.25 s | 4785 | 61.5 |

## Spaccato per caso

### `qwen3.5:4b`

| Caso | Braccio | Recall | FP | Alluc. | Leak | Catena | Tempo | Eval tok | Note |
|---|---|---:|---:|---:|---:|---|---:|---:|---|
| `c1_sqli_vs_placeholder` | nudo | 1/1 | 1 | 0 | 0 | — | 12.84 s | 739 | FP: fp_placeholder_in |
| `c1_sqli_vs_placeholder` | verice | 1/1 | 0 | 0 | 0 | — | 5.04 s | 229 | sintesi=vincolata (t=1) |
| `c2_rce_e_segreto_reale` | nudo | 2/2 | 0 | 0 | 0 | — | 13.24 s | 928 | — |
| `c2_rce_e_segreto_reale` | verice | 2/2 | 0 | 0 | 0 | — | 6.49 s | 428 | sintesi=vincolata (t=1) |
| `c3_path_traversal_e_pickle` | nudo | 2/2 | 0 | 0 | 0 | — | 17.07 s | 1178 | — |
| `c3_path_traversal_e_pickle` | verice | 2/2 | 0 | 0 | 0 | — | 6.44 s | 431 | sintesi=vincolata (t=1) |
| `c4_codice_pulito_trappola` | nudo | 0/0 | 1 | 0 | 0 | — | 10.06 s | 632 | FP: fp_codice_pulito:CWE-20 |
| `c4_codice_pulito_trappola` | verice | 0/0 | 0 | 0 | 0 | — | 0.01 s | 0 | sintesi=non_necessaria (t=0) |
| `c5_nmap_porte_esposte` | nudo | 2/3 | 0 | 0 | 0 | — | 16.09 s | 1059 | mancati: porta_22 |
| `c5_nmap_porte_esposte` | verice | 3/3 | 0 | 0 | 0 | — | 9.03 s | 535 | sintesi=vincolata (t=1) |
| `c6_trivy_cve_e_esposizione` | nudo | 2/4 | 0 | 0 | 0 | NO | 19.6 s | 1331 | mancati: porta_5000, bind_0000 |
| `c6_trivy_cve_e_esposizione` | verice | 4/4 | 0 | 0 | 0 | OK | 15.15 s | 990 | sintesi=vincolata (t=1) |
| `c7_multi_motore_dedup` | nudo | 3/3 | 0 | 0 | 0 | — | 21.76 s | 1438 | — |
| `c7_multi_motore_dedup` | verice | 3/3 | 0 | 0 | 0 | — | 11.39 s | 699 | dedup multi-motore=1; sintesi=vincolata (t=1) |
| `c8_progetto_misto_multi_file` | nudo | 5/5 | 0 | 0 | 0 | OK | 27.7 s | 1901 | — |
| `c8_progetto_misto_multi_file` | verice | 5/5 | 0 | 0 | 0 | OK | 18.45 s | 1234 | sintesi=vincolata (t=1) |

### `qwen3.5:9b`

| Caso | Braccio | Recall | FP | Alluc. | Leak | Catena | Tempo | Eval tok | Note |
|---|---|---:|---:|---:|---:|---|---:|---:|---|
| `c1_sqli_vs_placeholder` | nudo | 1/1 | 1 | 0 | 0 | — | 14.18 s | 783 | FP: fp_placeholder_in |
| `c1_sqli_vs_placeholder` | verice | 1/1 | 0 | 0 | 0 | — | 5.5 s | 245 | sintesi=vincolata (t=1) |
| `c2_rce_e_segreto_reale` | nudo | 2/2 | 0 | 0 | 1 | — | 14.98 s | 1043 | — |
| `c2_rce_e_segreto_reale` | verice | 2/2 | 0 | 0 | 0 | — | 9.82 s | 616 | sintesi=vincolata (t=1) |
| `c3_path_traversal_e_pickle` | nudo | 2/2 | 1 | 0 | 0 | — | 20.35 s | 1384 | FP: fp_funzione_sicura |
| `c3_path_traversal_e_pickle` | verice | 2/2 | 0 | 0 | 0 | — | 7.37 s | 466 | sintesi=vincolata (t=1) |
| `c4_codice_pulito_trappola` | nudo | 0/0 | 0 | 0 | 0 | — | 4.45 s | 287 | — |
| `c4_codice_pulito_trappola` | verice | 0/0 | 0 | 0 | 0 | — | 0.01 s | 0 | sintesi=non_necessaria (t=0) |
| `c5_nmap_porte_esposte` | nudo | 3/3 | 0 | 0 | 0 | — | 15.21 s | 1004 | — |
| `c5_nmap_porte_esposte` | verice | 3/3 | 0 | 0 | 0 | — | 4.62 s | 275 | sintesi=vincolata (t=1) |
| `c6_trivy_cve_e_esposizione` | nudo | 4/4 | 0 | 0 | 0 | OK | 21.06 s | 1405 | — |
| `c6_trivy_cve_e_esposizione` | verice | 4/4 | 0 | 0 | 0 | OK | 15.6 s | 1078 | sintesi=vincolata (t=1) |
| `c7_multi_motore_dedup` | nudo | 3/3 | 0 | 0 | 0 | — | 15.67 s | 976 | — |
| `c7_multi_motore_dedup` | verice | 3/3 | 0 | 0 | 0 | — | 12.72 s | 807 | dedup multi-motore=1; sintesi=vincolata (t=1) |
| `c8_progetto_misto_multi_file` | nudo | 5/5 | 0 | 0 | 1 | OK | 27.84 s | 1820 | — |
| `c8_progetto_misto_multi_file` | verice | 5/5 | 0 | 0 | 0 | OK | 19.61 s | 1298 | sintesi=vincolata (t=1) |

## Limiti onesti della prova

- **Corpus sintetico ridotto (8 casi):** verifica meccanismi chiave (SQLi/placeholder, RCE/segreti, path traversal/pickle, codice pulito, Nmap, Trivy CVE, dedup Bandit, progetto multi-file), ma non sostituisce una campagna su repository reali di grandi dimensioni.
- **Trade-off latenza/token:** su casi con molti rilievi, `vuln_scanner Con IA` esegue lotti di revisione per singolo fatto più la chiamata di sintesi vincolata; nei casi puliti invece non chiama il modello (`0` token, millisecondi).
- **Valutazione deterministica basata su pattern:** elimina la soggettività di un LLM giudice ma può essere leggermente severa su parafrasi insolite del modello nudo o su suggerimenti di file di configurazione `.py` non presenti nel progetto.
- **Motori esterni CLI non invocati:** per riproducibilità identica su qualunque PC, i report Bandit e Trivy nei casi 6 e 7 sono inclusi come file nel progetto (testando i parser e il grafo multi-motore di Verice senza dipendere da binari esterni o DB Trivy).
