[English](README.md) | Italiano

# Verice

Verice è un banco di verifica epistemica e server MCP locale per documenti riservati, audit GRC e
vulnerability assessment. Gira interamente sul tuo computer: l'app ascolta solo su `127.0.0.1` e
parla solo con motori di modelli sulla stessa macchina (Ollama, LM Studio, `llama-server`). Invece
di chiedere a un modello piccolo di leggere file grezzi, Verice compila lo spazio di lavoro in un
archivio epistemico SQLite locale (`epistemic.sqlite`) ed esegue in Python controlli deterministici
su tabelle, revisioni, deroghe, mascheramento dei segreti, lacune di copertura e matrici di rischio.

Trovi subito Chat e Progetti verificati con Ispettore delle Fonti a doppio pannello, Rapporto di
rischio GRC, Vulnerability Scanner, esportazione di carte di lavoro `.xlsx`/`.docx`/`.md` e server
MCP locale.

Verificabile vuol dire che ogni affermazione rimanda a un passaggio, riga di tabella o rilievo
(`[S1]`, `[T1:r12]`, `[F1]`) e le parti non lette emergono in modo esplicito come
`COVERAGE_UNKNOWN`: il giudizio finale resta sempre a una persona.

Versione v0.3.0. Interfaccia bilingue: inglese predefinito, con piena parità in italiano (`EN` / `IT`).

## Cos'è

- **Solo locale e loopback.** Il server ascolta su `127.0.0.1`; gli URL dei modelli che non
  sono loopback vengono rifiutati nel codice; i client HTTP usano `trust_env=False`, così un
  proxy di sistema non può deviare il traffico. Gli archivi SQLite e i file grezzi salvati usano
  permessi `0o600`. Niente telemetria, niente CDN: ogni risorsa della pagina è nella repository.
- **Compilatore epistemico SQLite a due livelli.** Il Tier-0 gira in Python con `0` chiamate al
  modello: indicizza i passaggi con coordinate PDF, materializza intere tabelle `.xlsx` e `.csv`
  (fino a 50.000 righe per foglio) in tabelle SQLite interrogabili, risolve le catene di revisione
  (`Rev 1` vs `Rev 2`), collega i riferimenti a deroghe, maschera i segreti prima del salvataggio
  e registra le lacune di copertura (come le pagine scansionate prive di OCR). Il Tier-1 esegue su
  richiesta estrazioni atomiche (`< 500` token) sul modello locale con filtro letterale e numerico.
- **Falsificazione prima della fiducia.** Le affermazioni passano da una catena a 3 stadi: il
  Registro Epistemico Umano permanente del progetto, un Giudice deterministico su invarianti e SQL
  (normalizzazione delle unità, superamento delle revisioni, deroghe, copertura) e, solo per le
  parafrasi aperte, un controllo Accusa/Difesa sul modello locale.
- **Internet solo su richiesta.** Il catalogo pubblico dei modelli e la ricerca su Hugging
  Face sono spenti in partenza; funzionano solo dopo che li accendi e fai clic.
- **Strumenti come plugin.** Gli strumenti di dominio vivono in cartelle con un `manifest.json` e
  un `plugin.py` (vedi [docs/GUIDA.md](docs/GUIDA.md)).

## Che cosa trovi di serie

**Banco epistemico a doppio pannello (Chat e Progetti)**
- Pannello sinistro: Chat verificata con ricevuta di copertura in tempo reale, badge di citazione
  cliccabili (`[S1]`, `[T1:r12]`, `[F1]`), compressione scorrevole delle conversazioni lunghe,
  finestra di contesto a gradini (`num_ctx` 8k, 16k, 32k su Ollama) e interruttore Ragionamento.
- Pannello destro (Ispettore delle Fonti): anteprima PDF renderizzata con riquadro SVG sul
  passaggio citato, vista sulle tabelle SQLite materializzate + Esploratore SQL in sola lettura,
  pannello di Audit di Falsificazione con triage a 1 clic (`Conferma` / `Scarta` salvati nel
  Registro Umano), OCR locale facoltativo per le pagine scansionate ed esportazione a 1 clic delle
  carte di lavoro (`.xlsx`, `.docx`, `.md`).
- Progetti: collega una cartella locale in sola lettura rigorosa o carica `.pdf` (anche norme
  cifrate AES con sola password proprietario), `.docx`, `.xlsx`, `.csv`, `.md`, codice e report di
  scanner, con compilazione incrementale su `mtime`/SHA-256, grafo documentale e recupero BM25.

**Documenti: rapporto di rischio GRC**
- Quattro metodologie integrate: `nist_800_30`, `iso_27005`, `owasp_risk`,
  `do326a_356a_355a`.
- Metodologie con matrice di rischio e senza (verifiche di conformità sul modello di GDPR,
  EU AI Act o NIS2).
- Un assistente guidato crea una nuova metodologia da un file PDF, DOCX o MD, o da un testo.
- Esecuzione a fasi e revisione di bozze appoggiate al Motore di Falsificazione Epistemica.

**Vulnerability Scanner**
- Regole deterministiche e controlli AST Python su codice, configurazioni e report di strumenti
  (`nmap`, `bandit`, `semgrep`, `trivy`), in streaming fino a 2.000 file dentro un grafo locale
  SQLite (Evidence & Asset Graph) con ricevute SHA-256 mascherate, deduplica cross-motore e catene
  di rischio multi-hop.
- Motori locali offline opzionali (`bandit`, `semgrep`, `trivy`) solo su richiesta esplicita, più
  sintesi su Valid-Set JSON Schema e console integrata del grafo delle evidenze.

**Registro chiamate IA locale** (solo Modalità avanzata)
- Archivio SQLite con un massimo di 500 chiamate che salva solo metadati mascherati, hash
  SHA-256 del prompt, token, velocità e stato schema/confidenza, mai il testo completo di
  prompt o risposte.

## Server MCP locale e CLI per corpus esterni

Verice espone l'archivio epistemico SQLite e il motore di falsificazione tramite Model Context
Protocol (`JSON-RPC 2.0` su `stdio` e `POST /api/mcp` in loopback) con 5 strumenti in sola
lettura/progetto (`verice_list_workspaces`, `verice_compile_folder`, `verice_query_sql`,
`verice_lookup_evidence`, `verice_verify_claims`; i giudizi umani si registrano solo
dall'interfaccia di Verice). Un client MCP legge solo le cartelle scelte da te: quelle collegate a un
Progetto in Verice e, su `stdio`, quelle indicate con `--allow-folder`, sottocartelle comprese. Può
leggere anche tutti i Progetti di Verice: collega solo programmi di cui ti fidi. C'è anche una CLI di
benchmark zero-leak per dischi esterni che emette solo metriche aggregate e hash SHA-256:

```
python -m verice --mcp
python -m verice --mcp --allow-folder /path/to/audits
python -m verice.bench --corpus /Volumes/T7/audit_corpus --out report.json
```

## Cosa aspettarsi dal tuo computer

| Uso | Con scheda video da 16 GB o Mac con 24 GB | Solo processore, 16 GB di RAM |
|---|---|---|
| Lettura dei documenti e SQL | Secondi, 0 chiamate al modello | Secondi, 0 chiamate al modello |
| Rapporto di rischio | Sì: 7-10 minuti con Gemma 4 26B | In differita: circa 55 minuti con Gemma 4 E4B |
| Chat e falsificazione | Sì | Sì, se breve: i modelli piccoli consigliati scrivono 10-24 token al secondo |
| Estrazione non strutturata | Da controllare | Solo una proposta, sempre da confermare |

Da dove vengono questi numeri:
- Lettura dei documenti: su un PC fisso, circa 1 secondo per una tabella da 10.000 righe e circa 11
  secondi per 3.000 paragrafi di testo. I progetti grandi richiedono di più, solo la prima volta.
- Rapporto: tre prove su RTX 5080, una su Mac M5 Pro e una sul solo processore, di un PC fisso
  limitato a 8 thread: un portatile può metterci di più. Gemma 4 E4B sul processore ha
  rispettato 6 criteri di qualità su 8, il 26B 7 o 8. I file di risultato non sono pubblicati.
- Chat: la velocità viene dalla Fase 1, qui sotto.

## Avvio rapido

Requisiti:
- Python 3.11 o più recente;
- un motore locale, per esempio [Ollama](https://ollama.com), con almeno un modello.
  Per controllare più in fretta le bozze, se la scheda grafica ha memoria libera, avvia Ollama con `OLLAMA_NUM_PARALLEL=4`;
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
  fermarlo);
- `--packs ELENCO`: sceglie i pacchetti facoltativi (`security`, `all` o `none`) e se lo ricorda; dalla pagina: «Pacchetti»;
- `--mcp`: avvia il server MCP locale su `stdio` senza aprire finestre;
- `--allow-folder CARTELLA`: con `--mcp`, permette ai client MCP di leggere anche questa cartella
  (ripetibile).

## Benchmark sintetico v0.3

`scripts/benchmark_reali.py` esegue 17 verifiche etichettate su 8 piccoli spazi di lavoro (4 in inglese,
4 in italiano) con formati di file reali e contenuto inventato: `.pdf` con pagine scansionate, `.xlsx` da
1.100-1.200 righe, policy `.docx` `Rev 1` e `Rev 2` con deroghe, report Nmap, Trivy e Bandit.

| Configurazione | Corrette | Conflitti trovati | Frasi valide segnalate come conflitti | Non decise |
|---|---:|---:|---:|---:|
| Verice, senza modello | 9/17 | 7/8 | 0/8 | 8/17 |
| Verice + `qwen3.5:4b`, RTX 5080 | 15/17 | 8/8 | 2/8 | 0/17 |
| Verice + `qwen3.5:4b`, MacBook Pro | 17/17 | 8/8 | 0/8 | 0/17 |
| Verice + `qwen3.5:9b`, entrambi | 17/17 | 8/8 | 0/8 | 0/17 |

- Due prove sulla RTX 5080, una sul MacBook Pro. Le due righe di `qwen3.5:4b` differiscono di due risposte:
  troppo poche per dire che un computer è più preciso, abbastanza per vedere che questo modello può cambiare idea.
- È un test di regressione, non una stima della precisione sui tuoi documenti: quasi tutte le verifiche
  cambiano un numero, un'unità o uno stato su un controllo che ha una sigla esplicita.
- Senza modello Verice approva solo le frasi scritte come la fonte; le altre restano non decise.
- Protocollo, limiti e il confronto letterale usato come riferimento: [docs/misure/reali/readme.md](docs/misure/reali/readme.md).

## Fotografia v0.1: numeri misurati

Misurati il 2026-12-13 su un MacBook Pro, una esecuzione ciascuno (analisi in sola lettura
di una repository vera; il pacchetto Programmatore è stato archiviato dopo la `v0.2.0`):
- Vulnerability Scanner: 2.000 file (40 MB) letti in 5,9 s; picco delle allocazioni Python
  13 MiB (tracemalloc).
- Analisi della repository (Programmatore archiviato): 502 file in 3,3 s; picco delle allocazioni
  Python 19 MiB.

Gestione della memoria provata su:
- una GPU dedicata, RTX 5080 16 GB;
- la memoria unificata di Apple Silicon, M5 Pro 24 GB: per gli strumenti interattivi il
  budget si calcola con una regola, 24 GiB meno il 45%, cioè ~13,20 GiB, per lasciare spazio
  al sistema e alle altre app.

Test: 2.400+ test automatici in pytest dopo la rimozione dei pacchetti archiviati, compresi i test
UI su Chromium headless per il banco a doppio pannello e i test anti-leak su ogni file pubblico.

## Benchmark A/B sicurezza: modello nudo vs Verice

Misura il Vulnerability Scanner integrato.

Confronto cieco del 2026-12-17 su Ollama locale (`temperatura = 0.0`, Apple M5 Pro 24 GB) su 8
nuovi casi sintetici (SQLi vs placeholder SQLite, RCE + segreto generato a runtime, path
traversal + pickle, codice pulito trappola, porte Nmap, CVE Trivy + catena di esposizione,
deduplica Bandit JSON, progetto multi-file con credenziali URL), valutato in Python in modo
100% deterministico (nessun LLM giudice):

| Braccio | Modello | Recall | Falsi positivi | Allucinazioni | Leak segreti | Catene | Tempo tot. | Eval token |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Modello nudo | `qwen3.5:4b` | 17/20 (85,0%) | 2 | 0 | 0 | 1/2 | 138,4 s | 9.206 |
| **Verice** | `qwen3.5:4b` | **20/20 (100,0%)** | **0** | **0** | **0** | **2/2** | **72,0 s** | **4.546** |
| Modello nudo | `qwen3.5:9b` | 20/20 (100,0%) | 2 | 0 | 2 | 2/2 | 133,7 s | 8.702 |
| **Verice** | `qwen3.5:9b` | **20/20 (100,0%)** | **0** | **0** | **0** | **2/2** | **75,3 s** | **4.785** |

- Anche con divieto esplicito nel prompt, `qwen3.5:9b` nudo ha copiato in chiaro i segreti
  runtime in 2 casi su 2; Verice ha registrato 0 leak su Markdown, JSON e byte grezzi di SQLite.
- Limiti onesti: corpus sintetico ridotto (8 casi), misura su una sola macchina (Apple M5 Pro);
  le regole deterministiche coprono bene pattern noti e report di scanner, ma i bug di logica di
  business richiedono comunque SAST con set di regole completi e revisione umana.
- Rapporto completo:
  [docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md](docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md).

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
- I PDF scansionati privi di livello di testo sono segnalati come `COVERAGE_UNKNOWN` di serie;
  l'OCR locale su richiesta richiede un modello vision locale in Ollama o l'eseguibile locale
  `tesseract`.
- Le metodologie ISO, OWASP e DO sono basi da adattare al tuo contesto normativo, non
  implementazioni certificate.
- La finestra dedicata richiede un browser Chromium locale; senza, Verice ripiega sul
  browser di sistema.
- I pacchetti sperimentali Programmatore, AI Pentester e Penetration Tester della `v0.2.0` sono
  stati archiviati nella `v0.3.0` per concentrare Verice sulla verifica epistemica (restano
  disponibili al tag git `v0.2.0`).

## Documentazione e licenza

- Guida tecnica: [docs/GUIDA.md](docs/GUIDA.md) (architettura, modello di sicurezza,
  variabili `VERICE_*`, come scrivere un nuovo strumento, come eseguire i test).
- Licenza: Apache-2.0, vedi [LICENSE](LICENSE).
