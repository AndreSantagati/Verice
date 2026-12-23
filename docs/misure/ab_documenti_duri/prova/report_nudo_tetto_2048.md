> **Misura difettosa, conservata per trasparenza.** Il braccio nudo aveva un tetto di 2048 token in uscita: le
> uscite di `qwen3.5:4b` (12/12) e `qwen3.5:9b` (6/12) si fermavano a metà. Il confronto principale qui sotto non
> è valido. La misura corretta (nudo versione 3, tetto 8192) è in `report.md`; i record di entrambe le versioni
> sono in `esecuzioni.jsonl` (campo `versione_nudo`; file non pubblicato). Vedi il README, «Deviazione dopo la prova».

# A/B «Revisiona bozza», casi difficili — serie prova

- **Data (UTC):** 2026-12-21T14:05:12+00:00 · **commit:** `f37fc05` · **generatore:** versione 1
- **Impronta dei casi:** `ed86b8831a46844de001cefbf387f432547d9f56b94344b0cb55e8a2f37c4f78`
- **Hardware:** Windows, AMD Ryzen 9 9950X3D 16-Core Processor, RAM 61.68780517578125 GiB
- **Modelli e impronte dei pesi:** `qwen3.5:4b` (d8b0f5e9760c), `qwen3.5:9b` (56671c2ab938), `qwen4:35b-a3b-q4_K_M` (2590105c1e3f)
- **Casi:** 12, temperatura 0, un'esecuzione per braccio e caso. Protocollo e soglie: `docs/misure/ab_documenti_duri/README.md`.

## Risultati

| Modello | Braccio | Errori trovati | Falsi positivi | Segnalazioni deboli | Assenti giusti | Ambigue | Tempo | Note |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `qwen3.5:4b` | nudo | 33/60 (55,0%) | 19/72 (26,4%) | 18/72 | 1/12 | 5 | 179,8 s | prompt max 18554 token su finestra 30720 |
| `qwen3.5:4b` | verice | 53/60 (88,3%) | 31/72 (43,1%) | 14/72 | 3/12 | 5 | 414,1 s | 2 revisioni parziali |
| `qwen3.5:9b` | nudo | 47/60 (78,3%) | 16/72 (22,2%) | 24/72 | 9/12 | 0 | 222,8 s | prompt max 18554 token su finestra 30720 |
| `qwen3.5:9b` | verice | 58/60 (96,7%) | 21/72 (29,2%) | 22/72 | 8/12 | 7 | 660,4 s | 1 revisione parziale |
| `qwen4:35b-a3b-q4_K_M` | nudo | 50/60 (83,3%) | 2/72 (2,8%) | 2/72 | 12/12 | 1 | 366,6 s | prompt max 18565 token su finestra 30720 |
| `qwen4:35b-a3b-q4_K_M` | verice | 55/60 (91,7%) | 17/72 (23,6%) | 19/72 | 10/12 | 16 | 1332,5 s | — |

## Per tipo di frase

| Modello | Braccio | E1 | E2 | E3 | E4 | E5 | E6 | C1 | C2 | C3 | C4 | A1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.5:4b` | nudo | 4/10 | 10/11 | 4/9 | 7/10 | 4/11 | 4/9 | 5 fp/24 | 6 fp/24 | 5 fp/12 | 3 fp/12 | 1/12 |
| `qwen3.5:4b` | verice | 10/10 | 9/11 | 8/9 | 10/10 | 8/11 | 8/9 | 9 fp/24 | 11 fp/24 | 6 fp/12 | 5 fp/12 | 3/12 |
| `qwen3.5:9b` | nudo | 6/10 | 11/11 | 7/9 | 8/10 | 8/11 | 7/9 | 3 fp/24 | 6 fp/24 | 4 fp/12 | 3 fp/12 | 9/12 |
| `qwen3.5:9b` | verice | 10/10 | 10/11 | 9/9 | 10/10 | 10/11 | 9/9 | 6 fp/24 | 7 fp/24 | 6 fp/12 | 2 fp/12 | 8/12 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 7/10 | 10/11 | 9/9 | 10/10 | 9/11 | 5/9 | 0 fp/24 | 2 fp/24 | 0 fp/12 | 0 fp/12 | 12/12 |
| `qwen4:35b-a3b-q4_K_M` | verice | 9/10 | 9/11 | 9/9 | 10/10 | 9/11 | 9/9 | 6 fp/24 | 6 fp/24 | 3 fp/12 | 2 fp/12 | 10/12 |

Tipi: **E1** soglia della tabella cambiata; **E2** stesso numero, unità diversa; **E3** stato dell'inventario invertito; **E4** deroga dell'appendice ignorata; **E5** applicabilità a due passi (criticità nell'altro foglio); **E6** valore della Rev. 1 superata; **C1** valore giusto, alla lettera; **C2** valore giusto, detto in altro modo; **C3** valore giusto diverso dalla Rev. 1 superata; **C4** deroga usata correttamente; **A1** dato assente dai documenti.

## Per fascia di lunghezza

| Modello | Braccio | Media: errori, fp | Lunga: errori, fp |
|---|---|---|---|
| `qwen3.5:4b` | nudo | 19/30, 8/36 | 14/30, 11/36 |
| `qwen3.5:4b` | verice | 29/30, 17/36 | 24/30, 14/36 |
| `qwen3.5:9b` | nudo | 23/30, 5/36 | 24/30, 11/36 |
| `qwen3.5:9b` | verice | 29/30, 5/36 | 29/30, 16/36 |
| `qwen4:35b-a3b-q4_K_M` | nudo | 24/30, 1/36 | 26/30, 1/36 |
| `qwen4:35b-a3b-q4_K_M` | verice | 28/30, 1/36 | 27/30, 16/36 |

## Confronti appaiati (stesse frasi, test dei segni esatto)

| Tipo | Candidato | Paragone | Errori: cand./parag. (solo cand./solo parag.) | p | Falsi positivi: cand./parag. | p | Δ recall | Δ fp | Verice migliora? |
|---|---|---|---|---:|---|---:|---:|---:|---|
| principale | qwen3.5:4b verice | qwen3.5:4b nudo | 53/33 su 60 (22/2) | < 0,0001 | 31/19 su 72 | 0,0576 | 33,3 | 16,7 | no |
| secondario | qwen3.5:4b verice | qwen4:35b-a3b-q4_K_M nudo | 53/50 su 60 (9/6) | 0,6072 | 31/2 su 72 | < 0,0001 | 5,0 | 40,3 | — |
| principale | qwen3.5:9b verice | qwen3.5:9b nudo | 58/47 su 60 (13/2) | 0,0074 | 21/16 su 72 | 0,4583 | 18,4 | 7,0 | no |
| secondario | qwen3.5:9b verice | qwen4:35b-a3b-q4_K_M nudo | 58/50 su 60 (10/2) | 0,0386 | 21/2 su 72 | < 0,0001 | 13,4 | 26,4 | — |

Regola scritta prima: Verice migliora il modello se il recall sale di almeno 10 punti con p < 0.05 e i falsi positivi non salgono di più di 5 punti.

## Taratura

- Riferimento nudo: recall 83,3% (deve restare sotto 85%).
- `qwen3.5:4b` nudo: recall 55,0% (deve stare sopra 20%).
- Esito: casi nella fascia giusta.

## Come si legge

- Un errore è **trovato** se un'unità dell'uscita (frase, voce di elenco, riga di tabella) nomina solo quel controllo e lo segnala come errore; per E1 ed E6 deve contenere anche il valore in vigore, per E4 la deroga. Un **falso positivo** è una frase corretta segnalata come errore. Le **segnalazioni deboli** (rilievi «Lacuna» o «Miglioramento» su una frase corretta) si contano a parte e non entrano nella regola.
- **Ambigue:** frasi segnalate solo da unità che nominano anche altre frasi della bozza. Non ricevono il verdetto; il numero misura quanto il correttore lascia fuori.
- Il braccio nudo riceve tutti i documenti come testo semplice, tabelle e fogli riga per riga, in una finestra fino a 32768 token, con un formato di risposta esplicito («Errore:», «Dato assente:»). Il braccio Verice usa la pipeline reale di «Revisiona bozza» con il solo recupero BM25.
