[English](README.md) | Italiano

# Verice

Verice è un banco di lavoro desktop per modelli AI locali. Gira tutto sul tuo computer:
l'app ascolta solo su `127.0.0.1`, parla solo con motori di modelli sulla stessa macchina
(Ollama, LM Studio, `llama-server`) e li avvolge in controlli deterministici in Python che
fanno le parti che non si affidano a un modello: citazioni, calcoli, percorsi dei file,
punteggi.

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

**Chat e Progetti**
- Compressione scorrevole delle conversazioni lunghe; finestra di contesto a gradini
  (`num_ctx` 8k, 16k, 32k, solo Ollama); interruttore Ragionamento per i modelli che lo
  supportano.
- Allegati rapidi, anche PDF cifrati con la sola password del proprietario (spesso AES,
  frequente nelle norme pubblicate); immagini per i modelli vision.
- Progetti: una cartella locale letta in sola lettura, con grafo documentale (indici dei
  documenti), recupero BM25 ed espansione di un passo lungo il grafo.

**Programmatore**
- Legge in streaming fino a 2.000 file di una repository, costruisce un grafo AST/import e
  segnala i percorsi di file e i numeri di riga citati nella risposta che nella repository
  non esistono.
- Propone le modifiche in una `proposta.patch` in sola lettura: i file Python si controllano
  con `ast.parse()` e la patch passa da un revisore critico.
- Sandbox Docker facoltativa per eseguire i test generati.

**Suite Cybersecurity**
- AI Pentester: attacchi controllati a un modello locale o al tuo prompt di sistema, con
  prove sugli agenti (strumenti dirottati), conversazioni multi-turno con arresto anticipato
  e sonde personalizzate con mutazioni a omoglifi e codici canary.
- Vulnerability Scanner: regole fisse su codice, file di configurazione e report di altri
  strumenti, in streaming fino a 2.000 file, con il parere facoltativo del modello.
- Penetration Tester: pianificare, verificare e documentare un test autorizzato su web,
  rete o API, partendo dalle evidenze che incolli.

**Rapporto di rischio GRC**
- Quattro metodologie integrate: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Metodologie con matrice di rischio e senza (verifiche di conformità sul modello di GDPR,
  EU AI Act o NIS2).
- Un assistente guidato crea una nuova metodologia da un file PDF, DOCX o MD, o da un testo.
- Esecuzione a fasi, e una modalità di revisione per una bozza già scritta.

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

Test: 1.800+ test automatici, contati con pytest, compresi 39 test dell'interfaccia su
Chromium headless e i test anti-leak che scansionano i file pubblici.

## Limiti onesti

- I modelli locali (9B–26B) sbagliano: ogni risultato va comunque rivisto da una persona.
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
