# Fase 7c: Verice dopo contro Verice prima, casi lunghi di più serie

- **Data (UTC):** 2026-12-22T08:18:26+00:00 · **commit:** `7ab18b5` · **generatore:** versione 1
- **prova2:** 6 casi lunghi, 54 esecuzioni lette da `docs/misure/ab_documenti_duri/prova2`, impronta `e22e76d8aa964b07ffbe40c3a7cce45ea0dd987f6eb84d211ddbe4a1a8cbe161`
- **prova2_lunghi:** 18 casi lunghi, 72 esecuzioni lette da `docs/misure/ab_documenti_duri/prova2_lunghi`, impronta `9824cf10876e07277b7893044cdf1a928cc0a5e9eb404c82cdc637641dcb2724`
- Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`, sezione «Fase 7c».

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio: dopo/prima | Entro il taglio: dopo/prima | Errori: dopo/prima (solo dopo/solo prima) | p | Δ recall | Assenze smentite (annotate) | La correzione funziona? |
|---|---|---:|---|---|---|---:|---:|---|---|
| `qwen3.5:4b` | 19/20 su 36 (10/11) | 1,0000 | 12/9 su 19 | 7/11 su 17 | 26/27 su 30 (1/2) | 1,0000 | -3,3 | 1 (0) | no |
| `qwen3.5:9b` | 32/58 su 144 (17/43) | 0,0011 | 12/41 su 68 | 20/17 su 76 | 112/108 su 120 (8/4) | 0,3877 | 3,3 | 1 (0) | sì |
| `qwen4:35b-a3b-q4_K_M` | 15/54 su 144 (8/47) | < 0,0001 | 5/44 su 68 | 10/10 su 76 | 118/103 su 120 (16/1) | 0,0003 | 12,5 | 0 (0) | sì |

Regola scritta prima: la correzione funziona se i falsi positivi calano con p < 0.05 e gli errori trovati non calano di più di 5 punti. «Oltre il taglio»: frasi la cui riga sta oltre i primi 12500 caratteri della tabella. «Assenze smentite»: quante volte il controllo sulle assenze è scattato con Verice dopo; fra parentesi quelle lasciate nel testo con un'annotazione dopo il primo rifiuto.
