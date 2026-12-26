# A/B «Revisiona bozza», casi difficili — serie prova2_lunghi

- **Data (UTC):** 2026-12-22T08:05:46+00:00 · **commit:** `7ab18b5` · **generatore:** versione 1
- **Impronta dei casi:** `9824cf10876e07277b7893044cdf1a928cc0a5e9eb404c82cdc637641dcb2724`
- **Hardware:** Windows, AMD Ryzen 9 9950X3D 16-Core Processor, RAM 62 GiB
- **Modelli e impronte dei pesi:** `qwen3.5:9b` (56671c2ab938), `qwen4:35b-a3b-q4_K_M` (2590105c1e3f)
- **Casi:** 18, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`.

## Risultati

| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | Tempo | Note |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:9b` | verice | 85/90 (94,4%) | 23/108 (21,3%) | 40/108 | 10/18 | 7 | 1031,1 s | 4 revisioni parziali |
| `qwen3.5:9b` | verice_prima | 81/90 (90,0%) | 40/108 (37,0%) | 31/108 | 12/18 | 8 | 1057,8 s | 6 revisioni parziali |
| `qwen4:35b-a3b-q4_K_M` | verice | 89/90 (98,9%) | 12/108 (11,1%) | 25/108 | 14/18 | 21 | 1835,9 s | 2 revisioni parziali |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | 78/90 (86,7%) | 39/108 (36,1%) | 30/108 | 13/18 | 30 | 1953,7 s | 2 revisioni parziali |

## Per tipo di frase

| Modello | Braccio | E1 | E2 | E3 | E4 | E5 | E6 | C1 | C2 | C3 | C4 | A1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:9b` | verice | 13/13 | 13/13 | 12/15 | 14/14 | 15/17 | 18/18 | 10 fp/36 | 10 fp/36 | 1 fp/18 | 2 fp/18 | 10/18 |
| `qwen3.5:9b` | verice_prima | 13/13 | 13/13 | 11/15 | 14/14 | 12/17 | 18/18 | 13 fp/36 | 13 fp/36 | 9 fp/18 | 5 fp/18 | 12/18 |
| `qwen4:35b-a3b-q4_K_M` | verice | 13/13 | 13/13 | 15/15 | 14/14 | 16/17 | 18/18 | 1 fp/36 | 1 fp/36 | 1 fp/18 | 9 fp/18 | 14/18 |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | 11/13 | 13/13 | 8/15 | 14/14 | 14/17 | 18/18 | 12 fp/36 | 15 fp/36 | 8 fp/18 | 4 fp/18 | 13/18 |

Tipi: **E1** soglia della tabella cambiata; **E2** stesso numero, unità diversa; **E3** stato dell'inventario invertito; **E4** deroga dell'appendice ignorata; **E5** applicabilità a due passi (criticità nell'altro foglio); **E6** valore della Rev. 1 superata; **C1** valore giusto, alla lettera; **C2** valore giusto, detto in altro modo; **C3** valore giusto diverso dalla Rev. 1 superata; **C4** deroga usata correttamente; **A1** dato assente dai documenti.

## Per fascia di lunghezza

| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |
|---|---|---|---|
| `qwen3.5:9b` | verice | — | 85/90, 23/108 |
| `qwen3.5:9b` | verice_prima | — | 81/90, 40/108 |
| `qwen4:35b-a3b-q4_K_M` | verice | — | 89/90, 12/108 |
| `qwen4:35b-a3b-q4_K_M` | verice_prima | — | 78/90, 39/108 |

## Confronti appaiati (stesse frasi, test dei segni esatto)

| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |
|---|---|---|---|---:|---|---:|---:|---:|---|

Regola scritta prima: Verice migliora il modello se il recall sale di almeno 10 punti con p < 0.05 e i falsi positivi non salgono di più di 5 punti.

## Fase 7c: Verice dopo contro Verice prima (casi lunghi, stesse frasi)

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio: dopo/prima | Entro il taglio: dopo/prima | Errori: dopo/prima (solo dopo/solo prima) | p | Δ recall | Assenze smentite (annotate) | La correzione funziona? |
|---|---|---:|---|---|---|---:|---:|---|---|
| `qwen3.5:9b` | 23/40 su 108 (13/30) | 0,0137 | 9/30 su 49 | 14/10 su 59 | 85/81 su 90 (7/3) | 0,3438 | 4,4 | 1 (0) | sì |
| `qwen4:35b-a3b-q4_K_M` | 12/39 su 108 (8/35) | < 0,0001 | 3/31 su 49 | 9/8 su 59 | 89/78 su 90 (12/1) | 0,0034 | 12,2 | 0 (0) | sì |

Regola scritta prima: la correzione funziona se i falsi positivi calano con p < 0.05 e gli errori trovati non calano di più di 5 punti. «Oltre il taglio»: frasi la cui riga sta oltre i primi 12500 caratteri della tabella. «Assenze smentite»: quante volte il controllo sulle assenze è scattato con Verice dopo; fra parentesi quelle lasciate nel testo con un'annotazione dopo il primo rifiuto.

## Come si legge

- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano nella regola.
- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono il verdetto; il numero misura quanto il correttore lascia fuori.
- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.
- **verice_prima** (solo casi lunghi): lo stesso braccio senza le due correzioni della Fase 7c (estratto delle tabelle per righe, controllo sulle assenze dichiarate).
