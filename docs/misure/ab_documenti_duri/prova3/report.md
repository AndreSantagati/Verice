# A/B «Revisiona bozza», casi difficili — serie prova3

- **Data (UTC):** 2026-12-22T12:29:06+00:00 · **commit:** `0285775` · **generatore:** versione 1
- **Impronta dei casi:** `8472bfaf836ae348676fae93045099a86dd40d04c96ac00bf233b96942ddc598`
- **Hardware:** Windows, AMD Ryzen 9 9950X3D 16-Core Processor, RAM 62 GiB
- **Modelli e impronte dei pesi:** `qwen3.5:4b` (d8b0f5e9760c), `qwen3.5:9b` (56671c2ab938), `qwen4:35b-a3b-q4_K_M` (2590105c1e3f)
- **Casi:** 24, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`.

## Risultati

| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | Tempo | Note |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:4b` | nudo | 83/120 (69,2%) | 64/144 (44,4%) | 24/144 | 1/24 | 3 | 1200,7 s | prompt max 18534 token su finestra 30720 |
| `qwen3.5:4b` | verice | 120/120 (100,0%) | 14/144 (9,7%) | 44/144 | 8/24 | 15 | 576,8 s | 3 revisioni parziali |
| `qwen3.5:4b` | verice_7c | 110/120 (91,7%) | 61/144 (42,4%) | 39/144 | 8/24 | 10 | 889,4 s | 3 revisioni parziali |
| `qwen3.5:9b` | nudo | 99/120 (82,5%) | 56/144 (38,9%) | 43/144 | 19/24 | 8 | 746,8 s | prompt max 18534 token su finestra 30720 |
| `qwen3.5:9b` | verice | 120/120 (100,0%) | 8/144 (5,6%) | 56/144 | 19/24 | 8 | 834,0 s | 6 revisioni parziali |
| `qwen3.5:9b` | verice_7c | 111/120 (92,5%) | 28/144 (19,4%) | 57/144 | 19/24 | 6 | 1375,4 s | 6 revisioni parziali |
| `qwen4:35b-a3b-q4_K_M` | nudo | 95/120 (79,2%) | 8/144 (5,6%) | 5/144 | 19/24 | 4 | 1179,6 s | prompt max 18545 token su finestra 30720 |
| `qwen4:35b-a3b-q4_K_M` | verice | 120/120 (100,0%) | 1/144 (0,7%) | 34/144 | 18/24 | 34 | 2292,2 s | 1 revisione parziale |
| `qwen4:35b-a3b-q4_K_M` | verice_7c | 114/120 (95,0%) | 13/144 (9,0%) | 39/144 | 18/24 | 30 | 3235,7 s | 1 revisione parziale |

## Per tipo di frase

| Modello | Braccio | E1 | E2 | E3 | E4 | E5 | E6 | C1 | C2 | C3 | C4 | A1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:4b` | nudo | 11/15 | 19/22 | 14/22 | 11/20 | 13/20 | 15/21 | 24 fp/48 | 22 fp/48 | 9 fp/24 | 9 fp/24 | 1/24 |
| `qwen3.5:4b` | verice | 15/15 | 22/22 | 22/22 | 20/20 | 20/20 | 21/21 | 3 fp/48 | 8 fp/48 | 2 fp/24 | 1 fp/24 | 8/24 |
| `qwen3.5:4b` | verice_7c | 12/15 | 21/22 | 18/22 | 20/20 | 18/20 | 21/21 | 20 fp/48 | 24 fp/48 | 11 fp/24 | 6 fp/24 | 8/24 |
| `qwen3.5:9b` | nudo | 14/15 | 21/22 | 16/22 | 13/20 | 17/20 | 18/21 | 18 fp/48 | 19 fp/48 | 11 fp/24 | 8 fp/24 | 19/24 |
| `qwen3.5:9b` | verice | 15/15 | 22/22 | 22/22 | 20/20 | 20/20 | 21/21 | 4 fp/48 | 3 fp/48 | 0 fp/24 | 1 fp/24 | 19/24 |
| `qwen3.5:9b` | verice_7c | 15/15 | 22/22 | 16/22 | 20/20 | 17/20 | 21/21 | 8 fp/48 | 14 fp/48 | 2 fp/24 | 4 fp/24 | 19/24 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 9/15 | 21/22 | 20/22 | 20/20 | 13/20 | 12/21 | 0 fp/48 | 7 fp/48 | 1 fp/24 | 0 fp/24 | 19/24 |
| `qwen4:35b-a3b-q4_K_M` | verice | 15/15 | 22/22 | 22/22 | 20/20 | 20/20 | 21/21 | 0 fp/48 | 0 fp/48 | 0 fp/24 | 1 fp/24 | 18/24 |
| `qwen4:35b-a3b-q4_K_M` | verice_7c | 15/15 | 20/22 | 20/22 | 20/20 | 18/20 | 21/21 | 2 fp/48 | 2 fp/48 | 2 fp/24 | 7 fp/24 | 18/24 |

Tipi: **E1** soglia della tabella cambiata; **E2** stesso numero, unità diversa; **E3** stato dell'inventario invertito; **E4** deroga dell'appendice ignorata; **E5** applicabilità a due passi (criticità nell'altro foglio); **E6** valore della Rev. 1 superata; **C1** valore giusto, alla lettera; **C2** valore giusto, detto in altro modo; **C3** valore giusto diverso dalla Rev. 1 superata; **C4** deroga usata correttamente; **A1** dato assente dai documenti.

## Per fascia di lunghezza

| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |
|---|---|---|---|
| `qwen3.5:4b` | nudo | 41/60, 31/72 | 42/60, 33/72 |
| `qwen3.5:4b` | verice | 60/60, 6/72 | 60/60, 8/72 |
| `qwen3.5:4b` | verice_7c | 55/60, 27/72 | 55/60, 34/72 |
| `qwen3.5:9b` | nudo | 53/60, 35/72 | 46/60, 21/72 |
| `qwen3.5:9b` | verice | 60/60, 5/72 | 60/60, 3/72 |
| `qwen3.5:9b` | verice_7c | 55/60, 17/72 | 56/60, 11/72 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 45/60, 4/72 | 50/60, 4/72 |
| `qwen4:35b-a3b-q4_K_M` | verice | 60/60, 0/72 | 60/60, 1/72 |
| `qwen4:35b-a3b-q4_K_M` | verice_7c | 55/60, 6/72 | 59/60, 7/72 |

## Confronti appaiati (stesse frasi, test dei segni esatto)

| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |
|---|---|---|---|---:|---|---:|---:|---:|---|
| principale | qwen3.5:4b verice | qwen3.5:4b nudo | 120/83 su 120 (37/0) | < 0,0001 | 14/64 su 144 | < 0,0001 | 30,8 | -34,7 | sì |
| secondario | qwen3.5:4b verice | qwen4:35b-a3b-q4_K_M nudo | 120/95 su 120 (25/0) | < 0,0001 | 14/8 su 144 | 0,2632 | 20,8 | 4,1 | — |
| principale | qwen3.5:9b verice | qwen3.5:9b nudo | 120/99 su 120 (21/0) | < 0,0001 | 8/56 su 144 | < 0,0001 | 17,5 | -33,3 | sì |
| secondario | qwen3.5:9b verice | qwen4:35b-a3b-q4_K_M nudo | 120/95 su 120 (25/0) | < 0,0001 | 8/8 su 144 | 1,0000 | 20,8 | 0,0 | — |

Regola scritta prima: Verice migliora il modello se il recall sale di almeno 10 punti con p < 0.05 e i falsi positivi non salgono di più di 5 punti.

## Fase 7d: Verice contro verice_7c (stesse frasi, stesse risposte del modello)

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Con le segnalazioni deboli | p | Errori trovati: dopo/prima | Δ recall | Ritirati, declassati (su frasi sbagliate) | Funziona? |
|---|---|---:|---|---:|---|---:|---|---|
| `qwen3.5:4b` | 14/61 su 144 (0/47) | < 0,0001 | 58/100 su 144 (0/42) | < 0,0001 | 120/110 su 120 (10/0) | 8,3 | 52, 7 (0) | sì |
| `qwen3.5:9b` | 8/28 su 144 (0/20) | < 0,0001 | 64/85 su 144 (0/21) | < 0,0001 | 120/111 su 120 (9/0) | 7,5 | 21, 7 (0) | sì |
| `qwen4:35b-a3b-q4_K_M` | 1/13 su 144 (0/12) | 0,0005 | 35/52 su 144 (0/17) | < 0,0001 | 120/114 su 120 (6/0) | 5,0 | 6, 12 (0) | sì |

| Modello | Affermazioni decise in codice | Chiamate al modello: dopo/prima | Tempo: dopo/prima |
|---|---:|---:|---:|
| `qwen3.5:4b` | 264/288 | 142/392 | 576,8/889,4 s |
| `qwen3.5:9b` | 264/288 | 143/393 | 834,0/1375,4 s |
| `qwen4:35b-a3b-q4_K_M` | 264/288 | 129/379 | 2292,2/3235,7 s |

Regola scritta prima: per un modello la 7d funziona se i falsi positivi calano con p < 0.05, calano con p < 0.05 anche contando le segnalazioni deboli, gli errori trovati non calano di più di 5 punti e al massimo 1 rilievo ritirato o declassato riguarda una frase davvero sbagliata. «Dopo» = Verice con giudice e arbitrato, «prima» = verice_7c. I due bracci usano le stesse risposte del modello; il tempo è quello che ogni braccio avrebbe avuto da solo.

Confronto di questa serie da sola: l'esito della 7d per 4B e 9B si calcola su prova3 e prova3_extra insieme, con `--fase-7d prova3 prova3_extra`.

## Taratura

- Riferimento nudo: recall 79,2% (deve restare sotto 85%).
- `qwen3.5:4b` nudo: recall 69,2% (deve stare sopra 20%).
- Esito: casi nella fascia giusta.

## Come si legge

- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano nella regola.
- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono il verdetto; il numero misura quanto il correttore lascia fuori.
- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.
- **verice_prima** (solo casi lunghi): lo stesso braccio senza le due correzioni della Fase 7c (estratto delle tabelle per righe, controllo sulle assenze dichiarate).
- **verice_7c:** lo stesso braccio senza giudice tabellare e senza arbitrato (Fase 7d). La sezione «Rilievi ritirati dal programma» non è una segnalazione e il correttore non la legge.
