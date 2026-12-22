# A/B «Revisiona bozza», casi difficili — serie prova2

- **Data (UTC):** 2026-12-21T20:07:59+00:00 · **commit:** `7ab18b5` · **generatore:** versione 1
- **Impronta dei casi:** `e22e76d8aa964b07ffbe40c3a7cce45ea0dd987f6eb84d211ddbe4a1a8cbe161`
- **Hardware:** Windows, AMD Ryzen 9 9950X3D 16-Core Processor, RAM 62 GiB
- **Modelli e impronte dei pesi:** `qwen3.5:4b` (d8b0f5e9760c), `qwen3.5:9b` (56671c2ab938), `qwen4:35b-a3b-q4_K_M` (2590105c1e3f)
- **Casi:** 12, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`.

## Risultati

| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | Tempo | Note |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:4b` | nudo | 33/60 (55,0%) | 38/72 (52,8%) | 9/72 | 3/12 | 1 | 589,8 s | prompt max 18580 token su finestra 31744 |
| `qwen3.5:4b` | verice | 52/60 (86,7%) | 34/72 (47,2%) | 13/72 | 4/12 | 4 | 446,9 s | 3 revisioni parziali |
| `qwen3.5:4b` | verice_prima | 27/30 (90,0%) | 20/36 (55,6%) | 8/36 | 6/6 | 2 | 200,2 s | — |
| `qwen3.5:9b` | nudo | 50/60 (83,3%) | 23/72 (31,9%) | 15/72 | 9/12 | 7 | 464,9 s | prompt max 18580 token su finestra 31744 |
| `qwen3.5:9b` | verice | 56/60 (93,3%) | 15/72 (20,8%) | 39/72 | 9/12 | 8 | 709,1 s | 2 revisioni parziali |
| `qwen3.5:9b` | verice_prima | 27/30 (90,0%) | 18/36 (50,0%) | 9/36 | 5/6 | 4 | 343,1 s | 2 revisioni parziali |
| `qwen4:35b-a3b-q4_K_M` | nudo | 52/60 (86,7%) | 1/72 (1,4%) | 11/72 | 11/12 | 0 | 514,6 s | prompt max 18591 token su finestra 31744 |
| `qwen4:35b-a3b-q4_K_M` | verice | 56/60 (93,3%) | 6/72 (8,3%) | 22/72 | 9/12 | 21 | 1709,0 s | — |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | 25/30 (83,3%) | 15/36 (41,7%) | 14/36 | 6/6 | 9 | 750,3 s | — |

## Per tipo di frase

| Modello | Braccio | E1 | E2 | E3 | E4 | E5 | E6 | C1 | C2 | C3 | C4 | A1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:4b` | nudo | 3/10 | 8/9 | 6/9 | 4/10 | 5/10 | 7/12 | 12 fp/24 | 16 fp/24 | 4 fp/12 | 6 fp/12 | 3/12 |
| `qwen3.5:4b` | verice | 10/10 | 6/9 | 7/9 | 10/10 | 7/10 | 12/12 | 10 fp/24 | 14 fp/24 | 4 fp/12 | 6 fp/12 | 4/12 |
| `qwen3.5:4b` | verice_prima | 5/6 | 3/4 | 2/3 | 5/5 | 6/6 | 6/6 | 8 fp/12 | 5 fp/12 | 2 fp/6 | 5 fp/6 | 6/6 |
| `qwen3.5:9b` | nudo | 6/10 | 9/9 | 8/9 | 9/10 | 9/10 | 9/12 | 7 fp/24 | 11 fp/24 | 2 fp/12 | 3 fp/12 | 9/12 |
| `qwen3.5:9b` | verice | 10/10 | 9/9 | 7/9 | 10/10 | 8/10 | 12/12 | 4 fp/24 | 8 fp/24 | 2 fp/12 | 1 fp/12 | 9/12 |
| `qwen3.5:9b` | verice_prima | 5/6 | 4/4 | 2/3 | 5/5 | 5/6 | 6/6 | 5 fp/12 | 7 fp/12 | 5 fp/6 | 1 fp/6 | 5/6 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 6/10 | 8/9 | 9/9 | 10/10 | 10/10 | 9/12 | 0 fp/24 | 1 fp/24 | 0 fp/12 | 0 fp/12 | 11/12 |
| `qwen4:35b-a3b-q4_K_M` | verice | 10/10 | 7/9 | 8/9 | 10/10 | 9/10 | 12/12 | 1 fp/24 | 2 fp/24 | 1 fp/12 | 2 fp/12 | 9/12 |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | 4/6 | 3/4 | 2/3 | 5/5 | 5/6 | 6/6 | 6 fp/12 | 5 fp/12 | 2 fp/6 | 2 fp/6 | 6/6 |

Tipi: **E1** soglia della tabella cambiata; **E2** stesso numero, unità diversa; **E3** stato dell'inventario invertito; **E4** deroga dell'appendice ignorata; **E5** applicabilità a due passi (criticità nell'altro foglio); **E6** valore della Rev. 1 superata; **C1** valore giusto, alla lettera; **C2** valore giusto, detto in altro modo; **C3** valore giusto diverso dalla Rev. 1 superata; **C4** deroga usata correttamente; **A1** dato assente dai documenti.

## Per fascia di lunghezza

| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |
|---|---|---|---|
| `qwen3.5:4b` | nudo | 21/30, 16/36 | 12/30, 22/36 |
| `qwen3.5:4b` | verice | 26/30, 15/36 | 26/30, 19/36 |
| `qwen3.5:4b` | verice_prima | — | 27/30, 20/36 |
| `qwen3.5:9b` | nudo | 29/30, 12/36 | 21/30, 11/36 |
| `qwen3.5:9b` | verice | 29/30, 6/36 | 27/30, 9/36 |
| `qwen3.5:9b` | verice_prima | — | 27/30, 18/36 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 27/30, 1/36 | 25/30, 0/36 |
| `qwen4:35b-a3b-q4_K_M` | verice | 27/30, 3/36 | 29/30, 3/36 |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | — | 25/30, 15/36 |

## Confronti appaiati (stesse frasi, test dei segni esatto)

| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |
|---|---|---|---|---:|---|---:|---:|---:|---|
| principale | qwen3.5:4b verice | qwen3.5:4b nudo | 52/33 su 60 (24/5) | 0,0005 | 34/38 su 72 | 0,6358 | 31,7 | -5,6 | sì |
| secondario | qwen3.5:4b verice | qwen4:35b-a3b-q4_K_M nudo | 52/52 su 60 (8/8) | 1,0000 | 34/1 su 72 | < 0,0001 | 0,0 | 45,8 | — |
| principale | qwen3.5:9b verice | qwen3.5:9b nudo | 56/50 su 60 (10/4) | 0,1796 | 15/23 su 72 | 0,1849 | 10,0 | -11,1 | no |
| secondario | qwen3.5:9b verice | qwen4:35b-a3b-q4_K_M nudo | 56/52 su 60 (8/4) | 0,3877 | 15/1 su 72 | 0,0001 | 6,6 | 19,4 | — |

Regola scritta prima: Verice migliora il modello se il recall sale di almeno 10 punti con p < 0.05 e i falsi positivi non salgono di più di 5 punti.

## Fase 7c: Verice dopo contro Verice prima (casi lunghi, stesse frasi)

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio: dopo/prima | Entro il taglio: dopo/prima | Errori: dopo/prima (solo dopo/solo prima) | p | Δ recall | Assenze smentite (annotate) | La correzione funziona? |
|---|---|---:|---|---|---|---:|---:|---|---|
| `qwen3.5:4b` | 19/20 su 36 (10/11) | 1,0000 | 12/9 su 19 | 7/11 su 17 | 26/27 su 30 (1/2) | 1,0000 | -3,3 | 1 (0) | no |
| `qwen3.5:9b` | 9/18 su 36 (4/13) | 0,0490 | 3/11 su 19 | 6/7 su 17 | 27/27 su 30 (1/1) | 1,0000 | 0,0 | 0 (0) | sì |
| `qwen4:35b-a3b-q4_K_M` | 3/15 su 36 (0/12) | 0,0005 | 2/13 su 19 | 1/2 su 17 | 29/25 su 30 (4/0) | 0,1250 | 13,4 | 0 (0) | sì |

Regola scritta prima: la correzione funziona se i falsi positivi calano con p < 0.05 e gli errori trovati non calano di più di 5 punti. «Oltre il taglio»: frasi la cui riga sta oltre i primi 12500 caratteri della tabella. «Assenze smentite»: quante volte il controllo sulle assenze è scattato con Verice dopo; fra parentesi quelle lasciate nel testo con un'annotazione dopo il primo rifiuto.

## Taratura

- Riferimento nudo: recall 86,7% (deve restare sotto 85%).
- `qwen3.5:4b` nudo: recall 55,0% (deve stare sopra 20%).
- Esito: casi da regolare (solo sui semi di sviluppo).

## Come si legge

- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano nella regola.
- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono il verdetto; il numero misura quanto il correttore lascia fuori.
- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.
- **verice_prima** (solo casi lunghi): lo stesso braccio senza le due correzioni della Fase 7c (estratto delle tabelle per righe, controllo sulle assenze dichiarate).
