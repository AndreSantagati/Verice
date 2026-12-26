# A/B «Revisiona bozza», casi difficili — serie prova3_extra

- **Data (UTC):** 2026-12-22T13:05:24+00:00 · **commit:** `0285775` · **generatore:** versione 1
- **Impronta dei casi:** `049935a9ce7e2afbd77a09fd3b31038a65531a69c7b3a425f2e5f434497f973f`
- **Hardware:** Windows, AMD Ryzen 9 9950X3D 16-Core Processor, RAM 62 GiB
- **Modelli e impronte dei pesi:** `qwen3.5:4b` (d8b0f5e9760c), `qwen3.5:9b` (56671c2ab938)
- **Casi:** 24, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`.

## Risultati

| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | Tempo | Note |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:4b` | verice | 120/120 (100,0%) | 15/144 (10,4%) | 48/144 | 10/24 | 25 | 524,2 s | 4 revisioni parziali |
| `qwen3.5:4b` | verice_7c | 112/120 (93,3%) | 56/144 (38,9%) | 43/144 | 10/24 | 16 | 838,1 s | 4 revisioni parziali |
| `qwen3.5:9b` | verice | 120/120 (100,0%) | 6/144 (4,2%) | 60/144 | 17/24 | 19 | 821,9 s | 5 revisioni parziali |
| `qwen3.5:9b` | verice_7c | 115/120 (95,8%) | 23/144 (16,0%) | 60/144 | 17/24 | 22 | 1355,3 s | 5 revisioni parziali |

## Per tipo di frase

| Modello | Braccio | E1 | E2 | E3 | E4 | E5 | E6 | C1 | C2 | C3 | C4 | A1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:4b` | verice | 22/22 | 19/19 | 17/17 | 21/21 | 19/19 | 22/22 | 7 fp/48 | 4 fp/48 | 1 fp/24 | 3 fp/24 | 10/24 |
| `qwen3.5:4b` | verice_7c | 21/22 | 18/19 | 14/17 | 21/21 | 17/19 | 21/22 | 17 fp/48 | 24 fp/48 | 6 fp/24 | 9 fp/24 | 10/24 |
| `qwen3.5:9b` | verice | 22/22 | 19/19 | 17/17 | 21/21 | 19/19 | 22/22 | 4 fp/48 | 1 fp/48 | 1 fp/24 | 0 fp/24 | 17/24 |
| `qwen3.5:9b` | verice_7c | 22/22 | 19/19 | 13/17 | 21/21 | 18/19 | 22/22 | 11 fp/48 | 8 fp/48 | 4 fp/24 | 0 fp/24 | 17/24 |

Tipi: **E1** soglia della tabella cambiata; **E2** stesso numero, unità diversa; **E3** stato dell'inventario invertito; **E4** deroga dell'appendice ignorata; **E5** applicabilità a due passi (criticità nell'altro foglio); **E6** valore della Rev. 1 superata; **C1** valore giusto, alla lettera; **C2** valore giusto, detto in altro modo; **C3** valore giusto diverso dalla Rev. 1 superata; **C4** deroga usata correttamente; **A1** dato assente dai documenti.

## Per fascia di lunghezza

| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |
|---|---|---|---|
| `qwen3.5:4b` | verice | 60/60, 4/72 | 60/60, 11/72 |
| `qwen3.5:4b` | verice_7c | 56/60, 25/72 | 56/60, 31/72 |
| `qwen3.5:9b` | verice | 60/60, 2/72 | 60/60, 4/72 |
| `qwen3.5:9b` | verice_7c | 57/60, 10/72 | 58/60, 13/72 |

## Confronti appaiati (stesse frasi, test dei segni esatto)

| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |
|---|---|---|---|---:|---|---:|---:|---:|---|

Regola scritta prima: Verice migliora il modello se il recall sale di almeno 10 punti con p < 0.05 e i falsi positivi non salgono di più di 5 punti.

## Fase 7d: Verice contro verice_7c (stesse frasi, stesse risposte del modello)

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Con le segnalazioni deboli | p | Errori trovati: dopo/prima | Δ recall | Ritirati, declassati (su frasi sbagliate) | Funziona? |
|---|---|---:|---|---:|---|---:|---|---|
| `qwen3.5:4b` | 15/56 su 144 (0/41) | < 0,0001 | 63/99 su 144 (0/36) | < 0,0001 | 120/112 su 120 (8/0) | 6,7 | 44, 8 (0) | sì |
| `qwen3.5:9b` | 6/23 su 144 (0/17) | < 0,0001 | 66/83 su 144 (0/17) | < 0,0001 | 120/115 su 120 (5/0) | 4,2 | 16, 10 (0) | sì |

| Modello | Affermazioni decise in codice | Chiamate al modello: dopo/prima | Tempo: dopo/prima |
|---|---:|---:|---:|
| `qwen3.5:4b` | 264/288 | 146/400 | 524,2/838,1 s |
| `qwen3.5:9b` | 264/288 | 145/399 | 821,9/1355,3 s |

Regola scritta prima: per un modello la 7d funziona se i falsi positivi calano con p < 0.05, calano con p < 0.05 anche contando le segnalazioni deboli, gli errori trovati non calano di più di 5 punti e al massimo 1 rilievo ritirato o declassato riguarda una frase davvero sbagliata. «Dopo» = Verice con giudice e arbitrato, «prima» = verice_7c. I due bracci usano le stesse risposte del modello; il tempo è quello che ogni braccio avrebbe avuto da solo.

Confronto di questa serie da sola: l'esito della 7d per 4B e 9B si calcola su prova3 e prova3_extra insieme, con `--fase-7d prova3 prova3_extra`.

## Come si legge

- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano nella regola.
- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono il verdetto; il numero misura quanto il correttore lascia fuori.
- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.
- **verice_prima** (solo casi lunghi): lo stesso braccio senza le due correzioni della Fase 7c (estratto delle tabelle per righe, controllo sulle assenze dichiarate).
- **verice_7c:** lo stesso braccio senza giudice tabellare e senza arbitrato (Fase 7d). La sezione «Rilievi ritirati dal programma» non è una segnalazione e il correttore non la legge.
