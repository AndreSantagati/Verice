# Verice: guida tecnica

Questa guida è per chi vuole capire come è fatto Verice, scrivere un nuovo strumento o
eseguire i test. Per installare e avviare l'app basta il [README](../README.it.md).

## Architettura

```
src/
  verice/          l'app: server, pagina, motori, vestiti
  regia/           la regia del Rapporto di rischio (frasi numerate, pagine, matrici)
  lexical.py       recupero lessicale BM25 e fusione dei ranghi
scripts/           il generatore del catalogo dei modelli (gira in CI, mai dentro l'app)
tests/             pytest: unità, lanciatori, interfaccia su Chromium headless, anti-leak
```

**`src/verice/`, lo scheletro.** Fa solo chat, archivio, scelta del modello e sicurezza
locale; tutto il resto sono vestiti (plugin).
- `__main__.py`: avvio (`python -m verice` da `src/`), porta libera a partire da 7870,
  finestra dedicata con un browser Chromium già installato, chiusura ordinata.
- `server.py` e `rotte/`: FastAPI modulare, un file di rotte per area più `_contesto.py` e
  `_schemi.py`, senza importare alcun vestito.
- `motori.py`: Ollama (`/api/chat`), LM Studio e `llama-server` (OpenAI-compat); streaming,
  ragionamento, immagini, `schema_json` (con fallback), `logprobs`/confidenza e hook audit.
- `registratore_llm.py`: LLM Recorder SQLite locale (`audit_llm.sqlite`, `0o600`, max 500 voci)
  con soli metadati, SHA-256 del prompt e anteprime mascherate (solo Modalità Avanzata).
- `locale.py`: garanzie di località (vedi sotto) e cartella dei dati.
- `hardware.py`: legge RAM, GPU e memoria unificata; stima dove gira ogni modello (`gguf.py` legge dal
  file quanto pesano gli esperti di un MoE) e sceglie il modello per ogni compito.
- `prova_avvio.py`: dopo un download fa partire davvero il modello, ne controlla velocità, JSON e
  strumenti e, se serve, riduce la finestra o passa a un altro. `problemi_noti.json`: difetti dei
  motori già corretti, con la fonte. Regole, soglie e misure: [misure/prova_avvio.md](misure/prova_avvio.md).
- `calibrazione.py`, `prove_lunghe.py`: voti presi su questo computer, che correggono la scelta del modello.
  Dopo un download `sottofondo.py` li misura da solo, quando nessuno usa Verice: prove brevi, un documento
  lungo, un compito in più passi. Pesi, regole e misure: [misure/calibrazione_lunga.md](misure/calibrazione_lunga.md).
- `conversazioni.py`, `progetti.py`, `indice_progetto.py`, `memoria_chat.py`, `allegati.py`,
  `artefatti.py`, `titoli.py`, `impostazioni.py`: archivio, Progetti (sola lettura, grafo
  documentale, BM25), compressione delle chat lunghe, allegati.
- `catalogo_remoto.py`: catalogo pubblico e ricerca Hugging Face, solo su consenso e clic.
- `utilita_verifica.py`: controlli deterministici comuni (codice finto, mascheramento segreti con
  `regole_sicurezza.json`). I vestiti importano il nucleo, mai il contrario: lo controlla un test.
- `static/`: `index.html`, `verice.css`, `verice.js`, `verice_markdown.js`, `verice_grafo_sicurezza.js` (console
  «Grafo & Ricevute») e `verice_audit_llm.js` (registro chiamate IA in Avanzata). Nessuna risorsa esterna.
- `vestiti/`: `grc` (Rapporto di rischio); nei pacchetti sperimentali `codice` (Programmatore, sandbox
  Docker in `codice/sandbox.py`), `ai_pentester`, `pentester`, `vuln_scanner`.
- `vestiti/_sicurezza/`: grafo SQLite del Vulnerability Scanner (`grafo_fatti.py`, ricevute
  SHA-256 mascherate), `adattatori_motori.py` (regole native, bandit, semgrep, trivy, nmap),
  `correlatore.py` (catene multi-hop osservate/ipotesi) e `sintesi_vincolata.py` (JSON Schema
  sul Valid-Set, prefisso KV immutabile, Sketch e fallback deterministici).

**Pacchetti.** Gli strumenti di Sviluppo e Sicurezza sono spenti finché l'utente non li accende da «Pacchetti». Decide solo
`ContestoApp.attivo`: una rotta nuova che usa uno strumento chiama `esigi_attivo` (409). Leggere e scaricare restano possibili;
una conversazione nata con uno strumento spento è in sola lettura. Con Sviluppo spento non si interroga Docker e la calibrazione
salta la prova di codice, che esegue codice scritto dal modello (`calibrazione.pesi_di`).

**`src/regia/`.** La regia del Rapporto di rischio. Il modello non copia citazioni: indica frasi per numero (S42) e il
codice inserisce il testo esatto; i livelli di rischio li calcola il codice dalle matrici della metodologia.
- `frasi.py`: l'indice delle frasi citabili, ognuna sottostringa letterale del documento.
- `pagine.py`: le pagine ripulite con le frasi numerate dentro.
- `intera.py`: lettura intera e verifiche mirate, a fasi.
- `rischio.py`: lo schema del rapporto e i calcoli secondo la metodologia.

**`src/lexical.py`.** BM25 e fusione dei ranghi (Reciprocal Rank Fusion) per la regia. I Progetti
hanno una selezione BM25 propria in `indice_progetto.py`, con il grafo documentale a un passo.

**`scripts/`, il catalogo dei modelli.** `src/verice/catalogo_modelli.json` non si modifica a
mano: lo scrive `genera_catalogo.py` partendo da `sorgenti_catalogo.json`, il manifesto con i
modelli ammessi, i punteggi di partenza con la loro fonte, i pesi dei compiti e le esclusioni.
- L'ordine scritto nel manifesto è un'indicazione: i benchmark lo superano con oltre 5 punti di
  distacco, salvo dove `hardware.EVIDENZE` ha 3 esecuzioni riuscite (le voci del banco non contano).
- Per aggiungere un modello si modifica il manifesto e si rilancia il generatore. `--offline` non esce
  in rete, `--dry-run` non scrive, `--report-md` salva confronto, età delle fonti e modelli nuovi.
- Se una fonte non risponde restano gli ultimi punteggi validi. I modelli nuovi non entrano da soli.
- Ogni lunedì `.github/workflows/aggiorna-catalogo.yml` lo esegue, lancia i test e apre una pull
  request: se un controllo non passa prende l'etichetta `revisione-manuale` e non entra da sola.

**`scripts/prova_fase1.py` e `scripts/benchmark_ab_sicurezza.py`.** Il primo misura l'estrazione
dati ([misure/README.md](misure/README.md)); il secondo confronta su Ollama locale modello nudo
e `vuln_scanner` su 8 casi sintetici ([misure/ab_sicurezza/REPORT_AB_SICUREZZA.md](misure/ab_sicurezza/REPORT_AB_SICUREZZA.md)).

## Modello di sicurezza

Verice tratta la località come un vincolo del codice, non della configurazione.
- **Solo loopback.** Il server ascolta su `127.0.0.1`. Ogni URL di modello passa da
  `locale.e_locale`: ammessi solo `127.0.0.0/8`, `::1` e `localhost`, senza query, frammento
  o caratteri di controllo. Un URL remoto messo per errore viene rifiutato.
- **Niente proxy di sistema.** I client HTTP usano `trust_env=False`: un `HTTP_PROXY` non
  può far uscire le conversazioni dalla macchina.
- **Difese della pagina.**
  - `Host` solo locale (contro il DNS rebinding);
  - ogni chiamata `/api/` vuole l'header `X-Verice: 1`, che un'altra origine non può
    aggiungere senza un preflight CORS (e Verice non risponde con header CORS);
  - un `Origin` non locale o `Sec-Fetch-Site: cross-site` si rifiutano;
  - l'unica eccezione è `/api/sessione/chiusura` (il beacon della finestra che si chiude),
    che in cambio vuole un `Origin` identico a quello dell'app.
- **Motori di sicurezza esterni solo su richiesta.** Lo Scanner lancia bandit, semgrep o trivy già installati solo se
  l'utente seleziona *Includi motori locali* (o scrive la riga `MOTORI:`). Mai una shell (`shell=False`): programma,
  opzioni e percorsi vengono da un elenco chiuso, le opzioni offline e la disattivazione telemetria/version-check
  (`TRIVY_DISABLE_TELEMETRY`, `SEMGREP_SEND_METRICS=off`, ecc.) sono obbligatorie e il processo riceve un ambiente
  ripulito con cache/config isolate su directory temporanea e proxy su una porta locale chiusa. È una difesa a strati,
  non un firewall. Semgrep parte solo con regole locali (`.semgrep.yml` o `.semgrep/`); a trivy serve il suo archivio,
  da scaricare a parte con `trivy fs --download-db-only`.
- **Niente telemetria, niente CDN.** La pagina carica solo file di `static/`.
- **Internet solo su richiesta.** `catalogo_remoto.py` è l'unico modulo che esce: serve il consenso acceso nelle
  impostazioni e un clic; host ammessi `raw.githubusercontent.com` e `huggingface.co`, senza redirect.
- **Plugin esterni spenti.** Un vestito è codice Python con tutti i permessi del processo:
  quelli aggiunti dall'utente si caricano solo con `VERICE_VESTITI_ESTERNI=1`.
- **Anti-leak.** `tests/test_verice_anti_leak.py` scansiona ogni file pubblico in cerca di
  percorsi di cartelle utente, nomi di host, token, chiavi private ed email reali, e
  controlla che il codice importi solo la libreria standard e le dipendenze dichiarate.

## Dove stanno i dati

| Sistema | Cartella |
|---|---|
| macOS | `~/Library/Application Support/Verice` |
| Windows | `%APPDATA%\Verice` |
| Linux | `$XDG_DATA_HOME/verice`, o `~/.local/share/verice` |

Il grafo dei fatti dello Scanner (`grafo_fatti.sqlite`, segreti nascosti) sta fra gli artefatti della conversazione e
si cancella con lei. Il registro chiamate IA (`audit_llm.sqlite`, max 500 voci, solo metadati e anteprime mascherate,
svuotabile dalla Modalità Avanzata), le conversazioni, i progetti, le impostazioni, gli artefatti e il profilo della
finestra dedicata (`finestra_app/`, separato dal browser personale) stanno lì. La cartella del codice resta pulita: si
può aggiornare con `git pull` senza toccare i dati.

## Variabili d'ambiente

| Variabile | Effetto |
|---|---|
| `VERICE_DATI` | Cartella dei dati al posto di quella predefinita (test, installazioni portabili). |
| `VERICE_VESTITI_ESTERNI` | `1` carica anche i vestiti in `<cartella dati>/vestiti/`. |
| `VERICE_CATALOGO_URL` | URL del catalogo dei modelli al posto di quello ufficiale (fork, test). |
| `VERICE_CHROME` | Solo test: l'eseguibile di Chrome o Chromium per i test dell'interfaccia. |

## Scrivere un vestito

Un vestito è una cartella `<id>/` con due file: `manifest.json` dice chi è e che cosa gli serve,
`plugin.py` fa il lavoro. Quelli interni stanno in `src/verice/vestiti/`; per provarne uno senza
toccare il codice mettilo in `<cartella dati>/vestiti/<id>/` e avvia con `VERICE_VESTITI_ESTERNI=1`.

Un esempio minimo, un vestito di tipo chat che riassume il testo incollato:

```json
{
  "id": "riassunto",
  "nome": "Riassunto",
  "descrizione": "Riassume in cinque punti il testo che incolli",
  "versione": "0.1.0",
  "fascia_minima": "T1",
  "richiede_docker": false,
  "tipo_input": "chat",
  "compito_hardware": "chat",
  "categoria": "Testi",
  "segnaposto": "Incolla il testo da riassumere"
}
```

```python
from verice.motori import chat_stream
from verice.vestiti import traccia_di

SISTEMA = "Riassumi il testo dell'utente in cinque punti brevi, in italiano."


def esegui(contesto):
    yield {"tipo": "stato", "testo": "Riassumo…"}
    messaggi = [{"role": "system", "content": SISTEMA},
                {"role": "user", "content": contesto.testo}]
    for evento in chat_stream(contesto.motore, contesto.modello, messaggi,
                              max_token=contesto.max_token, traccia=traccia_di(contesto)):
        if evento["tipo"] == "testo":
            yield evento
    yield {"tipo": "fine"}
```

**Il manifest.** Obbligatori:
- `id`: minuscole, cifre e `_`, uguale al nome della cartella;
- `nome` (40 caratteri) e `descrizione` (200);
- `versione` nella forma `1.2.3`;
- `fascia_minima`: `T0`…`T3`, la macchina più piccola su cui ha senso;
- `richiede_docker`: `true` o `false`;
- `tipo_input`: `chat` o `lavoro`;
- `compito_hardware`: il compito per cui Verice sceglie il modello (`chat`, `codice`,
  `sicurezza_analisi`, `sicurezza_report`, `rapporto`);
- `pacchetto`: `documenti`, `sviluppo` o `sicurezza`. Obbligatorio per gli interni; un esterno senza si vede sempre.

Facoltativi, fra gli altri: `categoria`, `ordine`, `nota`, `segnaposto`, `num_ctx` (finestra
minima), `opzioni_messaggio` (scelte accanto all'invio, che il plugin riceve già validate in
`contesto.opzioni`), `modello_secondario`, `contesto_progetto`, `alias`. Le chiavi sconosciute si
ignorano. Il controllo completo è `valida_manifest` in `src/verice/vestiti/__init__.py`.

**Il plugin.** Tutte le funzioni sono facoltative tranne quelle del tipo di input.
- `inizializza(ambiente)`: restituisce un oggetto; se c'è, le altre funzioni si cercano lì.
- `stato(ambiente)`: `{"stato": "pronto" | "limitato" | "bloccato", "motivo": …}`, chiamata
  spesso, deve essere veloce.
- `tipo_input` `chat`: `esegui(contesto)` restituisce eventi `{"tipo": "stato" | "testo" |
  "fine" | "errore", …}`, gli stessi dello streaming della chat. `contesto` porta testo,
  storia, motore, modello, `max_token`, `num_ctx`, `opzioni`.
- `tipo_input` `lavoro` (processi lunghi con file): `crea_lavoro`, `aggiungi_file`, `avvia`,
  `stato_lavoro`, `annulla`, `scarica`.
- Gli errori per l'utente si sollevano come `ErroreVestito`.

**Isolamento.** Un manifest non valido o un plugin che fallisce all'import finiscono fra gli
scartati con il motivo; gli altri vestiti si caricano lo stesso.

**Regole della casa** (le controllano i test): nessuna rete oltre ai motori locali (usa
`chat_stream` e `chat_completa` di `verice.motori`), nessuna dipendenza nuova, nessun testo
per un caso specifico cablato nella pagina: la pagina mostra quello che il manifest dichiara.

## Eseguire i test

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Su Windows: `.venv\Scripts\python -m pytest -q`.

- I test girano senza modelli e senza rete: i motori sono finti (anche quelli sugli indirizzi
  standard di Ollama, vedi `tests/conftest.py`) e l'app si crea su cartelle temporanee di pytest.
- I test dell'interfaccia (`tests/test_verice_pagina_chrome.py`) avviano Chromium headless e lo pilotano con il
  protocollo DevTools (`websockets`). Cercano Chrome nei percorsi abituali; altrove indica l'eseguibile:

```
VERICE_CHROME="/percorso/di/chrome" .venv/bin/python -m pytest -q tests/test_verice_pagina_chrome.py
```

  Senza Chrome quei test si saltano: nell'esito compaiono come `skipped`.
- I test dei lanciatori eseguono `avvia_verice.sh` con un Python finto (servono `bash` e, su Windows, Git Bash).
- Su GitHub `.github/workflows/test.yml` li esegue a ogni push e pull request verso `main`, con
  Python 3.11 e 3.14. I test dell'interfaccia restano fuori: vanno lanciati in locale.
- Docker non serve: i test del Programmatore simulano Docker e l'esecuzione nella sandbox. I pacchetti partono
  spenti anche nei test: chi prova i loro strumenti usa la fixture `pacchetti_attivi`.

## Note per sistema

**macOS, Terminale.** Lanciato con doppio clic su `avvia_verice.command`, il Terminale resta
aperto con «[Processo completato]» anche dopo che Verice si è fermato. Per chiuderlo da solo:
Terminale › Impostazioni › Profili › Shell › «Quando la shell esce» › «Chiudi se la shell è
uscita correttamente». L'impostazione vale per tutto il Terminale: Verice non la tocca.

**Linux.** Senza schermo grafico (server, SSH) Verice stampa l'indirizzo e, via SSH, il comando
`ssh -L` per aprirlo da un altro computer. Su Debian e Ubuntu serve il pacchetto `python3-venv`.

**Windows.** `avvia_verice.bat` cerca `py -3` e poi `python`; la finestra dedicata usa, nell'ordine,
Edge (installato di serie), Chrome o Brave.

**Chiusura.** Chiudere la finestra dedicata ferma Verice e scarica dalla memoria i modelli
che Verice ha caricato; con `--resta-aperto` il server resta acceso fino a Ctrl+C.
