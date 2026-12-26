# A/B documenti: prima e dopo la correzione del falso «non riscontrato»

Misura del 21/12/2026 su Windows 11, Ryzen 9 9950X3D, 64 GB, RTX 5080, Ollama locale.
`qwen3.5:4b` e `qwen3.5:9b`, i 7 casi di `scripts/benchmark_ab_documenti.py`, temperatura 0,
un'esecuzione per braccio e caso.

- `prima/`: codice del commit `028e24c`, con lo script del benchmark aggiornato (dettaglio delle
  segnalazioni e correttore di c3, vedi sotto). È stato eseguito in una copia separata del repository.
- Cartella principale: lo stesso `028e24c` più la correzione (`documenti_mirati.py`, `regia_fasi.py`).
  Il report scrive «Commit base: `028e24c`» perché legge il commit, non le modifiche non ancora salvate.

Il report del Mac (`../REPORT_AB_DOCUMENTI.md`, 17/12) non entra nel confronto: macchina diversa.

## Risultati (braccio Verice)

| Modello | | Recall | Falsi positivi | Segnalate dai controlli | Conflitti conf./da ver. | Tempo |
|---|---|---:|---:|---:|---|---:|
| `qwen3.5:4b` | prima | 8/8 | 0 | 0 | 9/0 | 42.45 s |
| `qwen3.5:4b` | dopo | 8/8 | 0 | 0 | 9/0 | 41.78 s |
| `qwen3.5:9b` | prima | 8/8 | 0 | 1 | 9/0 | 57.54 s |
| `qwen3.5:9b` | dopo | 8/8 | 0 | 0 | 9/0 | 57.54 s |

Il braccio nudo non cambia: 8/8, 1 falso positivo su c5 per entrambi i modelli.

## L'unica segnalazione, per gruppo

| Modello, caso | Segnalazione | Gruppo |
|---|---|---|
| 9B, c1 | «Modificare il valore RTO sistema core da 24 ore a 4 ore per allinearlo alla soglia approvata in [T1] [VALORE NON RISCONTRATO IN [T1]: 24 ore]» | falso allarme del controllo |

- Il rilievo era giusto: 24 ore è il valore della bozza, 4 ore quello della tabella. Il controllo
  attribuiva a [T1] tutti i numeri della frase. Dopo la correzione un numero assente dalla tabella
  non si segnala se compare in un altro blocco citato nella stessa frase, oppure se la frase
  contiene anche un valore vero della tabella e il numero compare nella bozza in revisione.
- Non ci sono invenzioni vere intercettate né buchi del recupero. I conflitti «da verificare» sono
  0 su 18, quindi non si ripete il conteggio come «inventato» visto sul Mac. Le 2 segnalazioni per
  modello su c2 del 17/12 qui non compaiono: per diagnosticarle serve un'esecuzione che le riproduca.

## Correttore di c3

Nella prima esecuzione il 4B risultava 7/8 su c3. Il suo rilievo era giusto: «La bozza descrive
l'uso di password statiche senza dispositivi aggiuntivi, mentre la documentazione [...] stabilisce
che l'autenticazione a due fattori (MFA) è obbligatoria». L'espressione del correttore accettava
solo «password statica» al singolare. Ora accetta anche il plurale, per entrambi i bracci. Le due
cartelle sono valutate con il correttore nuovo. A temperatura 0 l'uscita del 4B su c3 è identica
nelle due esecuzioni (325 token).

## Che cosa dimostra e che cosa no

- La correzione e il correttore sono stati scritti dopo aver visto c1 e c3. Il loro risultato su
  questi casi non è una prova indipendente. Il meccanismo è dimostrato dai test
  (`tests/test_verice_documenti_mirati.py`, `tests/test_verice_bonifica_audit.py`). Qui si vede
  che non peggiorano recall, falsi positivi e conflitti.
- Il rischio che resta: in «[T1] impone 30 giorni invece di 180», con 180 nella tabella e 30 nella
  bozza, un'inversione dei due numeri non si vede più.
- 7 casi sintetici, 2 modelli, una sola esecuzione: il benchmark è saturo. Per misurare un
  miglioramento dei modelli piccoli servono casi più difficili.
