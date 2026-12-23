# Riferimento mancante: come recuperare i giudizi persi dal 4B

Protocollo della prova `scripts/prova_riferimento.py`. Si congela con `--congela`, prima della misura.

## Il problema

Nella prova «estrazione dei campi» il controllo di oggi, con `qwen3.5:4b`, ha lasciato «da verificare» 60 coppie su
190. In tutte e 60 il modello ha dato un giudizio (`supportata` o `contraddetta`) con `id_evidenza` nullo **e**
`valore_fonte` vuoto. Fra questi, 45 `contraddetta`, di cui 44 giuste.

## Che cosa si confronta

| Braccio | Che cosa cambia | Chiamate |
|---|---|---|
| `oggi` | niente: controllo di produzione senza seconda chiamata | 1 |
| `ricollega` | `_ricollega_evidenza`: seconda chiamata solo per le `contraddetta` senza riferimento | 1 o 2 |
| `collega_python` | se l'ID è nullo, lega il passo citato solo se compare in **una sola** evidenza | 1 |
| `schema_id_prima` | due rami `anyOf`, ordine di oggi (`id_evidenza` prima di `esito`) | 1 |
| `schema_esito_prima` | due rami `anyOf`, `esito` prima di `id_evidenza`, istruzioni adattate | 1 |

I primi tre condividono la stessa prima risposta: fra loro cambia solo quello che si fa dopo. Tutti passano per
`verifica_affermazione`, quindi per lo stesso controllo del passo citato.

Attese scritte prima della misura:

- `collega_python` non recupera nessuna delle 60 coppie note: senza un passo citato non c'è niente da cercare (`--valida`
  lo ricalcola sulle risposte salvate). Resta in prova per il caso con 5 evidenze.
- `schema_id_prima` dovrebbe trasformare molti errori persi in falsi «non trovata»: quando il modello scrive `null`, lo
  schema gli lascia solo quell'esito. La vecchia metrica a due classi li conterebbe come giusti.

## Condizioni

- **1 evidenza**: la coppia com'è, confrontabile con la prova precedente.
- **5 evidenze**: quella giusta e le 4 clausole più simili alla bozza, stessa lingua, in posizione fissa ma mescolata.

Per 13 coppie `non_riferibile` una clausola dell'insieme è la vera fonte della bozza, o la rende verificabile: fra i
distrattori renderebbe falsa l'etichetta. L'elenco `ESCLUSI` nel codice le vieta. È stato compilato da Claude leggendo le
coppie, ed è stato riletto e approvato da una persona il 2026-12-23.

In 12 casi la clausola esclusa è la vera fonte della bozza. `P018` è diverso: la bozza riprende l'art. 12(4) del GDPR
(informare l'interessato dei motivi, se non si ottempera alla richiesta), che non è fra le clausole dell'insieme. La
clausola esclusa è l'art. 12(3): stesso titolare, stesso interessato, stesso mese dal ricevimento della richiesta. È così
vicina che un giudizio basato su quel passaggio sarebbe difendibile, e «non riferibile» non sarebbe più un'etichetta sicura.

## Metrica principale

Un giudizio è giusto se è legato all'evidenza giusta: `coerente` → `supportata`; `errore` → `contraddetta`;
`non_riferibile` → `non_trovata`, oppure `contraddetta` sulla sua stessa fonte. «Non trovata» su un errore è sbagliato.
La vecchia metrica a due classi si riporta solo per confronto.

## Regola di decisione

Un braccio passa solo se rispetta tutte e sette le condizioni:

1. con 5 evidenze è meglio di `oggi`: test dei segni per clausola, p < 0,05 dopo la correzione di Holm su 4 bracci;
2. con 1 evidenza non è peggio: clausole vinte ≥ perse;
3. nessuna approvazione a torto in più di `oggi`, in nessuna delle due condizioni;
4. con 5 evidenze, al massimo il 5% dei giudizi (`supportata` o `contraddetta`) sulle 158 coppie `coerente` ed `errore` è
   legato al passaggio sbagliato. Le 32 `non_riferibile` qui non contano: le copre la condizione 7;
5. al massimo 3 «non trovata» a torto in più di `oggi`, con 1 e con 5 evidenze;
6. al massimo 3 `contraddetta` su coppie `coerente` in più di `oggi`, con 1 e con 5 evidenze;
7. al massimo 3 `contraddetta` su coppie `non_riferibile` legate a un distrattore in più di `oggi`, con 1 e con 5 evidenze
   (con 1 evidenza non ci sono distrattori: il conto è sempre zero).

Se ne passano più d'uno: fra quelli non peggiori del migliore (p ≥ 0,05) vince chi fa meno chiamate, poi chi approva
meno a torto. Se non passa nessuno, resta il comportamento di oggi.

La condizione 5 è stata aggiunta prima di qualunque misura vera: con un modello a pesi casuali, la regola senza di essa
sceglieva `schema_id_prima`.

Le condizioni 6 e 7 sono state aggiunte il 2026-12-23, dopo una revisione del codice e prima di qualunque misura vera.
Senza di esse un «da verificare» che diventa un falso allarme non costava niente, perché era già contato come sbagliato:
contro un `oggi` simulato che non decide mai, un braccio che risponde sempre `contraddetta` passava, con 58 falsi
allarmi su 58 coerenti. Sono due e non una perché i
danni sono diversi: dei 45 `contraddetta` persi, 5 sono su coppie `non_riferibile` (`P024`, `P094`, `P098`, `P107`,
`P112`) e 1 su una coerente. I test provano la regola con bracci cattivi che non devono passare mai: sempre
`contraddetta`, sempre `supportata`, sempre `non_trovata`, risposte a caso, `non_riferibile` contraddette su un distrattore.

## Quando la regola non dà un esito

`--congela` fissa le impronte dei due script, di ogni file `.py` sotto `src/verice` e dei dati, più l'elenco dei modelli.
Rifiuta uno sviluppo incompleto o fatto con altro codice. `--misura` accetta solo i modelli congelati.

`--rapporto` stampa sempre le tabelle, ma nessun braccio scelto se la misura è incompleta o se codice, dati o modelli non
sono quelli congelati, e dice perché. Quindi, da `--congela` al rapporto finale, `src/verice` non si tocca.

La colonna «risposte guaste» conta le coppie con almeno una risposta scaduta, tagliata, illeggibile o non inviabile. Una
risposta condivisa da più bracci conta in ognuno.

## Ordine

1. `--valida`, senza GPU. Atteso: `oggi` 118 giuste (123 con la vecchia metrica), 6 approvate a torto, 60 da verificare.
2. `--sviluppo` sulle 20 coppie inventate. Solo qui si possono cambiare i testi di `schema_esito_prima`.
3. `--congela`, una volta sola.
4. `--misura`: 190 coppie, una corsa. Se si interrompe, lo stesso comando riprende: un'ultima riga scritta a metà si toglie
   e si rifà, una riga rotta più in alto ferma tutto.
5. `--rapporto` per rileggere tabelle ed esito.

## Limiti

- Le 190 coppie qui sono dati di **sviluppo**: il difetto è stato scoperto guardandole. Chi passa va confermato su
  clausole nuove, da documenti mai usati, con le etichette riviste da una persona.
- I distrattori sono scelti per parole in comune, non dal motore di ricerca di Verice.
- `valore_presente_nell_evidenza` accetta un passo anche dove ne ritrova solo il valore: «La password scade dopo 60 giorni»
  risulta presente in «Il backup dura 60 giorni». Con più evidenze non garantisce che il passaggio sia quello giusto; per
  questo la prova misura l'evidenza scelta. Qui non si corregge: sarebbe un'altra modifica, da misurare a parte.
- I bracci con lo schema a rami usano una prima risposta propria: una parte della differenza è rumore del modello.
