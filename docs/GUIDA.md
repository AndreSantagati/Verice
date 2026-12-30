# Verice: guida tecnica

Questa guida è per chi vuole capire come è fatto Verice, scrivere un nuovo strumento o
eseguire i test. Per installare e avviare l'app basta il [README](../README.it.md).

## Architettura

```
src/
  verice/          l'app: server, pagina bilingue, compilatore epistemico, MCP, motori, vestiti
  regia/           la regia del Rapporto di rischio (frasi numerate, pagine, matrici)
  lexical.py       recupero lessicale BM25 e fusione dei ranghi
scripts/           valutazioni riproducibili multi-formato, sicurezza A/B e Fase 1
tests/             pytest: unità, compilatore epistemico, MCP, Chromium headless, anti-leak
```

**`src/verice/`, il nucleo.** Gestisce chat verificata, archivio epistemico SQLite, esportazione
carte di lavoro, server MCP locale, scelta del modello e sicurezza locale; gli strumenti
verticali sono vestiti (plugin).
- `__main__.py`: avvio (`python -m verice` da `src/`), porta libera da 7870, finestra dedicata
  Chromium, modalità `--mcp` su `stdio` e chiusura ordinata.
- `server.py` e `rotte/`: FastAPI modulare (`chat.py`, `epistemic.py`, `progetti.py`, ecc.) più
  `_contesto.py` e `_schemi.py`, senza mai importare alcun vestito.
- `epistemic/`: Compilatore Epistemico SQLite a due livelli (`schema.py`, `store.py`,
  `compiler.py`, `ingestors_security.py`), operatori simbolici e SQL in sola lettura con
  `sqlite3.Connection.set_authorizer` (`operators.py`), e Motore di Falsificazione a 3 stadi
  (`falsifier.py`: Registro Umano → Giudice deterministico su invarianti/SQL → Accusa/Difesa).
- `export_workpaper.py`: esportazione deterministica di carte di lavoro in `.xlsx`, `.docx` e `.md`.
- `mcp_server.py`: server Model Context Protocol JSON-RPC 2.0 (`stdio` e `POST /api/mcp`).
- `bench.py`: CLI di valutazione zero-leak per corpus locali o dischi esterni (`python -m verice.bench`).
- `i18n.py`: dizionari bilingui (`en` predefinito + `it`) condivisi fra rotte, prompt ed export.
- `motori.py`: Ollama (`/api/chat`), LM Studio e `llama-server` (OpenAI-compat); streaming,
  ragionamento, immagini, `schema_json` (con fallback), `logprobs`/confidenza e hook audit.
- `registratore_llm.py`: LLM Recorder SQLite locale (`audit_llm.sqlite`, `0o600`, max 500 voci)
  con soli metadati, SHA-256 del prompt e anteprime mascherate (solo Modalità Avanzata).
- `locale.py`, `hardware.py`, `gguf.py`, `prova_avvio.py`: vincoli loopback, stima RAM/VRAM/MoE e
  verifica reale del modello dopo il download ([misure/prova_avvio.md](misure/prova_avvio.md)).
- `calibrazione.py`, `sottofondo.py`: micro-prove locali sui modelli installati (senza alcuna
  esecuzione di codice generato sull'host) e coda in sottofondo (incluso Tier-1) che cede subito
  il passo all'utente.
- `conversazioni.py`, `progetti.py`, `indice_progetto.py`, `memoria_chat.py`, `allegati.py`,
  `artefatti.py`, `titoli.py`, `impostazioni.py`: archivio, Progetti in sola lettura, BM25.
- `catalogo_remoto.py` e `catalogo_modelli.json`: catalogo modelli e ricerca Hugging Face su clic.
- `utilita_verifica.py`: controlli deterministici e mascheramento segreti (`regole_sicurezza.json`).
- `static/`: `index.html`, `verice.css`, `verice.js`, `verice_i18n.js`, `verice_inspector.js`
  (Ispettore a doppio pannello: PDF + SVG bbox, SQL, Falsificazione, Export), `verice_markdown.js`,
  `verice_grafo_sicurezza.js` e `verice_audit_llm.js`. Nessuna risorsa esterna.
- `vestiti/`: `grc` (Rapporto di rischio) e `vuln_scanner` (Vulnerability Scanner), entrambi attivi
  di serie. `vestiti/_sicurezza/` ospita `evidenze.py`, `grafo_fatti.py`, `adattatori_motori.py`,
  `correlatore.py` e `sintesi_vincolata.py`.

**`src/regia/` e `src/lexical.py`.** La regia del Rapporto di rischio (`frasi.py`, `pagine.py`,
`intera.py`, `rischio.py`, con verifica appoggiata a `verice.epistemic`) più il recupero BM25 e
Reciprocal Rank Fusion.

**`scripts/`.** `scripts/benchmark_reali.py` valuta il compilatore epistemico su 8 spazi di lavoro
multi-formato EN+IT ([misure/reali/readme.md](misure/reali/readme.md)); la prova cieca del controllo delle bozze è in
[misure/prova_cieca_v03.md](misure/prova_cieca_v03.md); `scripts/prova_fase1.py`
misura la Fase 1 ([misure/README.md](misure/README.md)); `scripts/benchmark_ab_sicurezza.py`
confronta modello nudo e `vuln_scanner` ([misure/ab_sicurezza/REPORT_AB_SICUREZZA.md](misure/ab_sicurezza/REPORT_AB_SICUREZZA.md)).

## Modello di sicurezza

Verice tratta la località come un vincolo del codice, non della configurazione.
- **Solo loopback.** Il server ascolta su `127.0.0.1`. Ogni URL di modello passa da
  `locale.e_locale`: ammessi solo `127.0.0.0/8`, `::1` e `localhost`, senza query, frammento
  o caratteri di controllo. Un URL remoto messo per errore viene rifiutato.
- **Niente proxy di sistema.** I client HTTP usano `trust_env=False`: un `HTTP_PROXY` non
  può far uscire le conversazioni dalla macchina.
- **Difese della pagina.** `Host` solo locale (contro il DNS rebinding); ogni chiamata `/api/`
  vuole l'header `X-Verice: 1`, assenza totale di header CORS, rifiuto di `Origin` non locale o
  `Sec-Fetch-Site: cross-site` (unica eccezione il beacon `/api/sessione/chiusura`, che esige
  `Origin` identico a quello dell'app).
- **SQLite e OCR blindati.** `epistemic.sqlite` e i file grezzi caricati usano permessi `0o600` e
  mascheramento segreti preventivo; l'Esploratore SQL usa un authorizer SQLite in sola lettura
  (`SELECT` su tabelle ammesse, timeout 500 ms). L'OCR locale (`tesseract` o Ollama vision) e i
  motori dello Scanner (`bandit`, `semgrep`, `trivy`) partono solo su richiesta esplicita, con
  `shell=False` e telemetria disattivata.
- **Niente telemetria, niente CDN.** La pagina carica solo file di `static/`. `catalogo_remoto.py`
  esce solo dopo consenso nelle impostazioni e clic (`raw.githubusercontent.com`, `huggingface.co`).
- **Plugin esterni spenti.** Quelli aggiunti dall'utente si caricano solo con `VERICE_VESTITI_ESTERNI=1`.
- **Anti-leak.** `tests/test_verice_anti_leak.py` scansiona ogni file pubblico contro percorsi
  utente, host, token, chiavi private ed email reali, e verifica l'albero delle dipendenze.

## Dove stanno i dati

| Sistema | Cartella |
|---|---|
| macOS | `~/Library/Application Support/Verice` |
| Windows | `%APPDATA%\Verice` |
| Linux | `$XDG_DATA_HOME/verice`, o `~/.local/share/verice` |

Per ogni progetto, `progetti/<id>/epistemic.sqlite` contiene spans, tabelle materializzate,
lacune di copertura e Registro Epistemico Umano (`0o600`). Il grafo dello Scanner
(`grafo_fatti.sqlite`), `audit_llm.sqlite`, conversazioni, impostazioni e profilo `finestra_app/`
vivono nella stessa cartella dati, separata dal codice sorgente.

## Variabili d'ambiente

| Variabile | Effetto |
|---|---|
| `VERICE_DATI` | Cartella dei dati al posto di quella predefinita (test, MCP, installazioni portabili). |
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

**Il manifest.** Obbligatori: `id` (minuscole, cifre e `_`), `nome` (max 40 caratteri),
`descrizione` (max 200), `versione` (`1.2.3`), `fascia_minima` (`T0`…`T3`), `richiede_docker`
(`true`/`false`), `tipo_input` (`chat` o `lavoro`), `compito_hardware` (`chat`,
`sicurezza_analisi`, `sicurezza_report`, `rapporto`) e, per gli interni, `pacchetto`
(`documenti` o `sicurezza`). Il validatore completo è `valida_manifest` in
`src/verice/vestiti/__init__.py`.

**Il plugin.** `inizializza(ambiente)` e `stato(ambiente)` sono facoltative. Per `tipo_input`
`chat`, `esegui(contesto)` genera eventi `stato`, `testo`, `fine` o `errore`; per `lavoro` si
implementano `crea_lavoro`, `aggiungi_file`, `avvia`, `stato_lavoro`, `annulla`, `scarica`. Gli
errori destinati all'utente usano `ErroreVestito`. Nessuna rete oltre a `verice.motori` e nessuna
dipendenza esterna non dichiarata.

## Eseguire i test

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Su Windows: `.venv\Scripts\python -m pytest -q`.

- I test girano senza modelli e senza rete (motori simulati in `tests/conftest.py`).
- I test dell'interfaccia (`tests/test_verice_pagina_chrome.py` e
  `tests/test_verice_epistemic_chrome.py`) pilotano Chromium headless via DevTools (`websockets`):

```
VERICE_CHROME="/percorso/di/chrome" .venv/bin/python -m pytest -q tests/test_verice_epistemic_chrome.py tests/test_verice_pagina_chrome.py
```

## Note per sistema

**macOS, Terminale.** Con doppio clic su `avvia_verice.command`, per chiudere la finestra a fine
esecuzione: Terminale › Impostazioni › Profili › Shell › «Quando la shell esce» › «Chiudi se la
shell è uscita correttamente».

**Linux e Windows.** Senza schermo grafico su Linux Verice stampa l'indirizzo (e `ssh -L` via SSH);
su Debian/Ubuntu serve `python3-venv`. Su Windows `avvia_verice.bat` usa `py -3` o `python` e
apre la finestra dedicata con Edge, Chrome o Brave. Chiudere la finestra dedicata ferma Verice;
con `--resta-aperto` il server resta acceso fino a Ctrl+C.
