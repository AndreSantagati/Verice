# I voti dei modelli su questo computer

Verice corregge la scelta del modello con prove fatte sulla macchina dell'utente. Tutte sono valutate
in Python, senza un altro modello che giudica, a temperatura 0 e senza ragionamento.

## Quando partono

Dopo un download fatto da Verice, in quest'ordine:

1. prova di avvio ([prova_avvio.md](prova_avvio.md)), subito;
2. prove brevi: JSON, una funzione Python, fedeltà a un testo di 200 parole (circa 20 secondi);
3. prove lunghe: un documento da 16K, più passi con strumenti, un documento da 32K.

La 2 e la 3 seguono da sole se la prova di avvio dice «funziona». Per i modelli già installati c'è
«Prove lunghe» in «Il tuo computer», nella Modalità avanzata. Le prove lunghe funzionano solo con Ollama.

Lavorano a computer libero (`sottofondo.py`):

- partono dopo 60 secondi senza chiamate ai modelli;
- aspettano se in Ollama c'è un modello che Verice non ha caricato;
- si fermano alla prima chiamata vera, e riprovano più tardi;
- salvano ogni prova appena finisce, e riprendono da lì anche dopo un riavvio;
- «Ferma» le toglie dalla coda.

## Documento lungo

Un regolamento inventato, sempre uguale, che occupa circa tre quarti della finestra. Contiene una regola
generale, due deroghe lontane fra loro, un rimando fra articoli, un cambio di categoria a partire da una
data, e molti articoli di contorno con numeri simili. Otto domande in una richiesta sola: sei chiedono di
unire almeno due fatti, due non hanno risposta nel testo.

| Risposta | Punti |
|---|---|
| Giusta | 12,5 |
| «Non indicato», o un altro errore | 0 |
| La regola generale dove vale una deroga | −4 |

## Più passi con strumenti

Due compiti da 4-6 chiamate su file finti in memoria. Gli strumenti restituiscono il diff e l'impronta
vera del file. Una modifica riesce solo con l'impronta attuale e se il testo cercato compare una volta
sola. Nel secondo compito il file cambia a metà lavoro, e bisogna rileggerlo.

| Che cosa si guarda | Punti per compito |
|---|---|
| Stato finale dei file | 60 |
| L'esito dichiarato è vero | 20 |
| Nessuna chiamata ripetuta a vuoto | 10 |
| Nessuna chiamata non valida | 10 |

Le ultime tre righe contano solo se almeno una modifica è riuscita: chi non fa niente prende 0.

## Prove senza voto

Una prova resta senza voto, e non conta, se il testo non è arrivato intero al modello, se passano 10
minuti senza risposta, se la memoria non basta o se il modello non prevede gli strumenti. Quella a 32K si
salta se solo per leggere servirebbero più di 5 minuti.

## Quanto contano

Pesi scelti dall'autore il 20/12/2026, non misurati. Il resto del punteggio viene dalle prove brevi.

| Compito | Quota | Prova |
|---|---|---|
| Rapporto di rischio | 40% | documento |
| Rapporto di sicurezza | 30% | documento |
| Chat | 25% | documento |
| Analisi di sicurezza | 20% | documento |
| Codice | 15% | strumenti |

- Il documento da 32K conta solo per il Rapporto di rischio, e solo se ce l'hanno tutti i modelli
  confrontati. Altrimenti vale quello da 16K.
- Fra un modello con le prove lunghe e uno senza, la velocità non conta: si confrontano solo le prove
  brevi. A pari merito passa il più grande.
- Per il resto valgono le regole di `hardware._scelta_calibrata`. Un ordine scelto a mano in
  `catalogo_utente.json` non si tocca.

I voti stanno in `calibrazione_modelli.json`, sotto `prove_lunghe`, con data, finestra, token letti,
versione di Ollama e numero di esecuzioni (una). Hanno una versione propria: cambiare le prove lunghe non
fa scadere quelle brevi. Non valgono più se cambiano i pesi del modello.

## Il codice scritto dai modelli

La prova di codice esegue la funzione scritta dal modello, con i permessi dell'utente. Prima di eseguirla
Verice controlla che usi solo pochi moduli della libreria standard e niente che apra file o raggiunga
l'interprete; se non passa, non la esegue e il voto è 0. Il controllo riduce il rischio, ma non è una
sandbox.

## Misure

20/12/2026, Windows 11, RTX 5080 16 GB, 64 GB di RAM, Ollama 0.40.24. **Una esecuzione per modello**:
bastano a dire che le prove distinguono, non a fare una classifica. Voti da 0 a 100.

| Modello | Documento 16K | Documento 32K | Strumenti | Tempo, caricamento compreso |
|---|---|---|---|---|
| `qwen3.5:4b` | 46 | 50 | 95 | 24 s |
| `qwen3.5:9b` | 62,5 | 62,5 | 60 | 33 s |
| `gemma4:12b` | 71 | 46 | 100 | 36 s |
| `gemma4:26b-a4b-it-qat` (esperti in RAM) | 75 | 37,5 | 45 | 90 s |
| `qwen4:35b-a3b-q4_K_M` (esperti in RAM) | 71 | 83,5 | 100 | 84 s |

- I documenti, ripetuti lo stesso giorno, hanno dato gli stessi voti su tutti e cinque i modelli. I tempi
  no: un'altra esecuzione della 35B ha richiesto circa 160 s.
- Nessuno ha risolto la prima domanda a 16K, che chiede di unire tre fatti.
- **Un voto solo dipende molto dal testo.** Con tre varianti della prova (`scripts/banco_riferimento.py`)
  `qwen3.5:4b` ha preso 46, 71 e 33,5 nel documento da 16K, e 95, 50 e 95 con gli strumenti. Differenze di
  20-30 punti fra due modelli, con una prova sola, non vogliono dire niente.
- In una prima versione gli strumenti rispondevano in JSON, dove gli «a capo» si leggono `\n`: la 4B e la
  26B li ricopiavano alla lettera e fallivano il primo compito. Ora rispondono con testo normale. Voti con
  gli strumenti, prima e dopo, nell'ordine della tabella: 50, 95, 100, 50, 100 e 95, 60, 100, 45, 100.
- Con il formato nuovo la 9B sbaglia sezione e dichiara «fatto»; la 26B risolve il primo compito e nel
  secondo si ferma con una risposta vuota.

## Banco di riferimento

21/12/2026, stessa macchina, Ollama 0.40.25: tre varianti per modello, nessuna esecuzione disturbata. File:
[riferimento/2026-12-21_win-rtx5080-64gb.md](riferimento/2026-12-21_win-rtx5080-64gb.md). Qui sotto il voto
della variante 1, l'unica che Verice usava fino a questa misura, accanto alla mediana delle tre.

| Modello | Documento 16K | Documento 32K | Strumenti |
|---|---|---|---|
| `qwen3.5:4b` | 46 / 46 | 50 / 25,5 | 95 / 95 |
| `qwen3.5:9b` | 62,5 / 54,5 | 62,5 / 62,5 | 60 / 100 |
| `gemma4:12b` | 71 / 71 | 46 / 46 | 100 / 100 |
| `gemma4:26b-a4b-it-qat` | 75 / 50 | 37,5 / 62,5 | 45 / 50 |
| `qwen4:35b-a3b-q4_K_M` | 71 / 71 | 83,5 / 54,5 | 100 / 100 |

- In 5 caselle su 15 la variante 1 si scosta di 15 punti o più dalla mediana. Nel punteggio di un compito la
  prova lunga pesa dal 15 al 40%: lo scarto vi arriva ridotto a 5-12 punti, che bastano a superare
  `MARGINE_PARITA` (5).
- **Rapporto di rischio, 12B contro 9B:** a 32K 46 (42-46) contro 62,5 (29,5-62,5), a 16K 71 (42-71) contro
  54,5 (46-62,5). Gli intervalli si sovrappongono: con queste prove non si distinguono. Pesi e preferenze
  restano come sono.
- I voti entrano in `hardware.EVIDENZE` come voci del banco: una frase nella nota del consiglio, mai
  «misurato», perché una prova non è un rapporto completo.
