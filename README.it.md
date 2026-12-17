[English](README.md) | Italiano

# Verice

Verice analizza in locale documenti riservati e rischio, in modo verificabile, con strumenti
di sicurezza integrati. Gira tutto sul tuo computer: l'app ascolta solo su `127.0.0.1` e parla
solo con motori di modelli sulla stessa macchina (Ollama, LM Studio, `llama-server`). Le parti
che non si affidano a un modello le fanno controlli deterministici in Python: citazioni,
calcoli, percorsi dei file, punteggi.

Verificabile vuol dire che puoi risalire alla frase del documento, non che il modello abbia
ragione: il giudizio finale resta a una persona.

Versione v0.1. L'interfaccia è in italiano.

## Cos'è

- **Solo locale e loopback.** Il server ascolta su `127.0.0.1`; gli URL dei modelli che non
  sono loopback vengono rifiutati nel codice; i client HTTP usano `trust_env=False`, così un
  proxy di sistema non può deviare il traffico. Niente telemetria, niente CDN: ogni risorsa
  della pagina è nella repository.
- **Internet solo su richiesta.** Il catalogo pubblico dei modelli e la ricerca su Hugging
  Face sono spenti in partenza; funzionano solo dopo che li accendi e fai clic.
- **Controlli nel codice, giudizio al modello.** Le citazioni le inserisce il codice dalle
  frasi numerate, i livelli di rischio si calcolano dalle matrici della metodologia, i
  percorsi dei file si confrontano con l'albero vero prima di mostrare qualunque cosa.
- **Strumenti come plugin.** Ogni strumento è una cartella con un `manifest.json` e un
  `plugin.py` (vedi [docs/GUIDA.md](docs/GUIDA.md)).

## Strumenti integrati

**Rapporto di rischio GRC**
- Quattro metodologie integrate: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Metodologie con matrice di rischio e senza (verifiche di conformità sul modello di GDPR,
  EU AI Act o NIS2).
- Un assistente guidato crea una nuova metodologia da un file PDF, DOCX o MD, o da un testo.
- Esecuzione a fasi, e una modalità di revisione per una bozza già scritta.

**Chat e Progetti**
- Compressione scorrevole delle conversazioni lunghe; finestra di contesto a gradini
  (`num_ctx` 8k, 16k, 32k, solo Ollama); interruttore Ragionamento per i modelli che lo
  supportano.
- Allegati rapidi, anche PDF cifrati con la sola password del proprietario (spesso AES,
  frequente nelle norme pubblicate); immagini per i modelli vision.
- Progetti: una cartella locale letta in sola lettura, con grafo documentale (indici dei
  documenti), recupero BM25 ed espansione di un passo lungo il grafo.

**Suite Cybersecurity**
- AI Pentester: attacchi controllati a un modello locale o al tuo prompt di sistema, con
  prove sugli agenti (strumenti dirottati), conversazioni multi-turno con arresto anticipato
  e sonde personalizzate con mutazioni a omoglifi e codici canary.
- Vulnerability Scanner: regole fisse su codice, file di configurazione e report di altri
  strumenti, in streaming fino a 2.000 file, con il parere facoltativo del modello. I problemi
  entrano in un grafo locale dei fatti con ricevute; bandit, semgrep e trivy solo su richiesta.
- Penetration Tester: pianificare, verificare e documentare un test autorizzato su web,
  rete o API, partendo dalle evidenze che incolli.

**Programmatore (sperimentale)**
- Legge in streaming fino a 2.000 file di una repository, costruisce un grafo AST/import e
  segnala i percorsi di file e i numeri di riga citati nella risposta che nella repository
  non esistono.
- Propone le modifiche in una `proposta.patch` in sola lettura: i file Python si controllano
  con `ast.parse()` e la patch passa da un revisore critico.
- Sandbox Docker facoltativa per eseguire i test generati.

## Cosa aspettarsi dal tuo computer

| Uso | Con scheda video da 16 GB o Mac con 24 GB | Solo processore, 16 GB di RAM |
|---|---|---|
| Rapporto di rischio | Sì: 7-10 minuti con Gemma 4 26B | In differita: circa 55 minuti con Gemma 4 E4B |
| Chat | Sì | Sì, se breve: i modelli piccoli consigliati scrivono 10-24 token al secondo |
| Estrazione di dati | Da controllare | Solo una proposta, sempre da confermare |
| Codice | Sperimentale | Sperimentale: non farci affidamento con i modelli piccoli |

Da dove vengono questi numeri:
- Rapporto: tre prove su RTX 5080, una su Mac M5 Pro e una sul solo processore, di un PC fisso
  limitato a 8 thread: un portatile può metterci di più. Gemma 4 E4B sul processore ha
  rispettato 6 criteri di qualità su 8, il 26B 7 o 8. I file di risultato non sono pubblicati.
- Chat: la velocità viene dalla Fase 1, qui sotto. La qualità delle risposte non è misurata.
- Codice: su RTX 5080 il modello da 26B ha superato 21, 0 e 15 test su 25 in tre tentativi
  sullo stesso compito, e non ha risolto gli altri quattro. Nemmeno questi file sono pubblicati.

## Avvio rapido

Requisiti:
- Python 3.11 o più recente;
- un motore locale, per esempio [Ollama](https://ollama.com), con almeno un modello;
- per la finestra dedicata, un browser Chromium (Chrome, Edge, Chromium, Brave).

```
git clone https://github.com/AndreSantagati/verice.git
cd verice
```

Avvio:
- macOS: doppio clic su `avvia_verice.command`, oppure `./avvia_verice.sh` nel Terminale;
- Linux: `./avvia_verice.sh`;
- Windows: doppio clic su `avvia_verice.bat`.

Il primo avvio crea `.venv/` e installa le dipendenze da `requirements.txt`; gli avvii
successivi reinstallano solo quando quel file cambia. Verice si apre in una finestra
dedicata; chiudere la finestra ferma Verice.

Flag principali (dopo il nome del lanciatore, per esempio `./avvia_verice.sh --browser`):

- `--browser`: apre in una scheda del browser predefinito invece che nella finestra dedicata;
- `--no-browser`: non apre nulla, stampa solo l'indirizzo;
- `--resta-aperto`: resta acceso anche dopo la chiusura della finestra dedicata (Ctrl+C per
  fermarlo).

## Fotografia v0.1: numeri misurati

Misurati il 2026-12-13 su un MacBook Pro, una esecuzione ciascuno (analisi in sola lettura
di una repository vera):
- Vulnerability Scanner: 2.000 file (40 MB) letti in 5,9 s; picco delle allocazioni Python
  13 MiB (tracemalloc).
- Analisi della repository (Programmatore): 502 file in 3,3 s; picco delle allocazioni
  Python 19 MiB.

Gestione della memoria provata su:
- una GPU dedicata, RTX 5080 16 GB;
- la memoria unificata di Apple Silicon, M5 Pro 24 GB: per gli strumenti interattivi il
  budget si calcola con una regola, 24 GiB meno il 45%, cioè ~13,20 GiB, per lasciare spazio
  al sistema e alle altre app.

Test: 2.400+ test automatici, contati con pytest, compresi 67 test dell'interfaccia su
Chromium headless e i test anti-leak che scansionano i file pubblici.

## Fase 1: un'idea provata e scartata

Domanda: se un modello piccolo deve indicare la frase che dimostra ogni dato estratto, fa meno
errori silenziosi, cioè valori sbagliati accettati senza avviso? Le soglie erano fissate prima
della misura; fra queste, al massimo un terzo degli errori ed entro 10 secondi a testo.
**Nessun modello le ha raggiunte**, e la funzione non si costruisce.

Misura del 2026-12-16 su un PC con i5-14500, 16 GB di RAM e nessuna scheda video dedicata:

| Modello | Testi | Campi giusti, senza prova | Errori silenziosi, senza prova | Errori silenziosi, con prova | Tempo mediano, senza prova | Esito |
|---|---|---|---|---|---|---|
| `lfm3:1.7b` | carte di casa | 173/300 | 117 | 101 | 4,4 s | non passa |
| `lfm3:1.7b` | sicurezza | 154/300 | 84 | 64 | 4,9 s | non passa |
| `granite4.2:3b` | carte di casa | 205/300 | 81 | 76 | 4,5 s | non passa |
| `granite4.2:3b` | sicurezza | 248/300 | 38 | 37 | 4,9 s | non passa |
| `qwen3.5:4b` | carte di casa | 251/300 | 45 | 52 | 10,6 s | non passa |
| `qwen3.5:4b` | sicurezza | 292/300 | 3 | 1 | 12,3 s | non conclusivo |

- Il limite è dell'idea: la frase dimostra che un valore è scritto, non che riguarda te. La
  bolletta di un parente passa il controllo.
- Dopo questa misura `lfm3:1.7b` è uscito dal catalogo.
- Limiti della misura: 60 testi sintetici per dominio, un solo PC, una esecuzione. Il 292/300
  vale per quei testi, non per i tuoi documenti.
- Gemma 4 E4B, il primo consigliato per i PC senza scheda video, è misurato a parte e solo
  senza prova: 233/300 campi giusti nelle carte di casa, con 61 errori silenziosi, e 297/300
  nei testi di sicurezza, con nessuno. Circa 3 secondi a testo
  ([rapporto](docs/misure/fase1_risultati/t1_gemma4_e4b_nudo.md)).

Rapporto completo: [t1.md](docs/misure/fase1_risultati/t1.md). Soglie e metodo:
[protocollo](docs/misure/README.md).

## Limiti onesti

- I modelli locali sbagliano, anche quelli da 9B–26B e di più quelli piccoli: ogni risultato
  va comunque rivisto da una persona.
- Niente OCR: i PDF scansionati senza livello di testo non si leggono.
- Le metodologie ISO, OWASP e DO sono basi da adattare al tuo contesto normativo, non
  implementazioni certificate.
- La finestra dedicata richiede un browser Chromium locale; senza, Verice ripiega sul
  browser di sistema.
- Eseguire i test nel Programmatore richiede Docker (facoltativo; senza, le altre funzioni
  restano disponibili).

## Documentazione e licenza

- Guida tecnica: [docs/GUIDA.md](docs/GUIDA.md) (architettura, modello di sicurezza,
  variabili `VERICE_*`, come scrivere un nuovo strumento, come eseguire i test).
- Licenza: Apache-2.0, vedi [LICENSE](LICENSE).
