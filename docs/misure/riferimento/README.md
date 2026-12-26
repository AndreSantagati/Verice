# Banco di riferimento

Le misure vere di Verice, fatte sulle macchine dell'autore: nella CI non ci sono schede video. Lo script è
`scripts/banco_riferimento.py`; ogni misura è una coppia di file `<data>_<macchina>`, `.md` da leggere e
`.json` con le risposte grezze.

## Che cosa misura

Per ogni modello installato in Ollama, tre esecuzioni. Ognuna parte a memoria vuota e fa:

1. la prova di avvio ([prova_avvio.md](../prova_avvio.md)): caricamento, velocità, JSON, uno strumento;
2. le prove lunghe ([calibrazione_lunga.md](../calibrazione_lunga.md)): documento da 16K, più passi con
   strumenti, documento da 32K.

Le tre esecuzioni usano **tre varianti** delle prove lunghe, uguali per tutti i modelli e su tutte le macchine:
stesse regole e stesse domande, con nomi, numeri e articoli diversi. La prima è quella che Verice usa
sul computer dell'utente. A temperatura 0 ripetere lo stesso testo ridà lo stesso voto: non direbbe quanto il
voto dipende dal testo.

I voti non dicono se il modello sa scrivere un rapporto intero o risolvere un compito di codice.

Mediana, minimo e massimo di ogni modello si copiano in `hardware.BANCO_RIFERIMENTO`, e un test li ricalcola
dal `.json`. Nel consiglio compaiono come una frase in più nella nota, solo per il modello con lo stesso nome e
gli stessi pesi; non fanno scrivere «misurato» e non fermano posti nel catalogo.

## Come si legge

- Ogni casella è la mediana, con minimo e massimo fra parentesi.
- Un modello ne supera un altro solo se il suo voto peggiore è più alto del migliore dell'altro. Altrimenti
  i due non sono distinguibili.
- Se un altro programma usa Ollama durante un'esecuzione, lo script la rifà una volta. Se succede ancora, i
  voti restano e i tempi non si contano. Non si vede un altro programma che usa lo stesso modello.
- I flag sono letti dal processo avviato da Ollama, non dalle impostazioni di Verice. Percorsi, porte e
  indirizzi sono tolti.

## Come si esegue

Prima: chiudere Verice e ogni programma che usa Ollama, e collegare il portatile alla corrente. Il codice va
salvato in un commit, altrimenti nei risultati la versione è segnata `dirty`.

```
# Windows
.venv\Scripts\python.exe scripts\banco_riferimento.py --elenco
.venv\Scripts\python.exe scripts\banco_riferimento.py --macchina win-rtx5080-64gb

# macOS (caffeinate tiene sveglio il computer)
.venv/bin/python scripts/banco_riferimento.py --elenco
caffeinate -i .venv/bin/python scripts/banco_riferimento.py --macchina mac-m5pro-24gb
```

- `--elenco` mostra modelli e finestre senza eseguire niente.
- `--modelli a b c` prova solo quelli. Senza, si provano tutti quelli che per la stima entrano in memoria,
  tranne quelli con `num_gpu` fissato, che emulano un'altra macchina.
- `--macchina` è l'etichetta che si pubblica: niente nomi di persone o di computer.
- Si salva dopo ogni esecuzione. Se si interrompe, lo stesso comando riprende da dove era.
