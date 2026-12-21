# Analisi Architetturale di Verice: Limiti, Punti di Forza e Leve per Portare LLM Locali Piccoli verso Prestazioni Frontier

**Data:** 2026-12-18  
**Obiettivo (R1):** Analisi tecnica dell'architettura attuale di Verice, delle evidenze sperimentali già raccolte nel repository e dei colli di bottiglia che impediscono oggi a modelli locali piccoli (`<= 4B–9B` parametri, o `<= 4B` attivi, come `qwen3.5:4b` e `gemma4:e4b`) di raggiungere prestazioni vicine ai modelli frontier, con definizione dei principi progettuali dell'architettura target **R2**.

---

## 1. Sommario Esecutivo, Hardware e Inventario Modelli

Verice (`README.md`, `src/verice/server.py`) è un'applicazione locale-first per l'analisi verificabile di documenti riservati, sicurezza applicativa e supporto allo sviluppo software. La tesi architetturale centrale del progetto è **spostare tutto ciò che è deterministico dal modello al codice Python** (*Inversion of Control*), lasciando al modello locale solo la formulazione semantica e il giudizio entro vincoli controllabili (`src/regia/rischio.py:5-16`, `src/verice/vestiti/_sicurezza/sintesi_vincolata.py:2-15`).

Questa scelta ha già prodotto risultati solidi e misurati nei domini di **sicurezza statica/correlata** e **revisione documentale/GRC**, dove un modello da `4B` (`qwen3.5:4b`) orchestrato da Verice raggiunge **100% di recall e 0 falsi positivi** nei benchmark A/B sintetici (`docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md:18-23`, `docs/misure/ab_documenti/REPORT_AB_DOCUMENTI.md:18-23`). Al contrario, l'analisi del codice mostra un divario netto su due fronti:

1. **Sintesi di codice e riparazione multi-file (`src/verice/vestiti/codice/`):** anche su hardware `T3` con GPU da 16 GiB, l'assenza di Docker disabilita completamente l'esecuzione dei test e i cicli di riparazione (`codice.py:665-672`, `repo.py:1832-1833`, `ttcv.py:66-72`); quando attivo, il ciclo di riparazione è poco diagnostico, i repo multi-file vengono esclusi dai test dinamici (`repo.py:1260-1278`) e le patch `CERCA/SOSTITUISCI` falliscono su semplici slittamenti di indentazione (`repo.py:879-884`).
2. **Estrazione strutturata su testi ambigui e sottoutilizzo del test-time compute:** nella Fase 1 (`docs/misure/fase1_risultati/t1.md`) le soglie su `carte_di_casa` falliscono soprattutto per attribuzione a terzi (`soggetto_terzo`: 31/40 errori silenziosi in `qwen3.5:4b`) e `negazione` (13/40), mentre in `src/verice/motori.py:745` il ragionamento esplicito (`think`) è disattivato di default e privo di escalation adattiva con budget di token protetto.

### 1.1 Ambiente Hardware Rilevato (`hardware.rileva()`)

Verifica eseguita il 2026-12-18 sull'host di riferimento tramite `verice.hardware.rileva()`, `verice.hardware.fascia()`, `verice.hardware.soglie_memoria()` e `verice.server.stato_docker()`:

| Parametro | Valore Osservato | Fonte / Modulo |
|---|---|---|
| Sistema operativo e architettura | Windows 11 (`AMD64`) | `verice.hardware.rileva()` |
| CPU e thread | AMD Ryzen 9 9950X3D 16-Core (32 thread) | `verice.hardware.rileva()` |
| RAM totale / libera al probe | `61.69 GiB` / `32.05 GiB` (`ram_utile_gib`: `57.69 GiB`) | `verice.hardware.rileva()`, `soglie_memoria()` |
| GPU dedicata primaria | `NVIDIA GeForce RTX 5080` (`15.92 GiB` VRAM totale; `10.25 GiB` libera al probe via `nvidia-smi`; `vram_utile_gib`: `14.42 GiB`) | `verice.hardware.rileva()`, `hardware.py:34, 691-695` |
| GPU integrate/virtuali filtrate | `AMD Radeon(TM) Graphics` (`2.0 GiB`), `Meta Virtual Monitor` (escluse da `gpu_dedicata()` via `_INTEGRATE` / `VRAM_DEDICATA_MIN_GIB = 3.5`) | `hardware.py:35, 365-366, 652-656` |
| Fascia Verice rilevata | **`T3`** (`GPU da 16 GB o Mac da 24 GB`, soglia `vram_gib >= 13.5`) | `hardware.fascia()`, `hardware.py:749-750` |
| Stato demone Docker | Non attivo (`(False, 'Docker non è avviato')`) | `verice.server.stato_docker()` |
| Dipendenze runtime consentite | Solo stdlib + `fastapi`, `uvicorn`, `httpx`, `pypdf` (+ `pytest`, `websockets` per i test) | `tests/test_verice_anti_leak.py:265-269` |

### 1.2 Fasce Hardware e Allocazione Contesto (`hardware.py`, `catalogo_modelli.json`)

Verice classifica le macchine in quattro fasce (`T0`–`T3`, `src/verice/hardware.py:4-8, 741-759`) e dimensiona ogni modello alla finestra tipica del compito (`CONTESTO_COMPITO`, `hardware.py:780-781`):

- **`chat`**: `8192` token (`GRADINI_FINESTRA[0]`)
- **`codice`**, **`sicurezza_analisi`**, **`sicurezza_report`**: `16384` token
- **`rapporto`** (GRC): `32768` token

Per i compiti interattivi (`COMPITI_SOLO_VRAM_PRIMA = ("chat", "codice", "sicurezza_analisi", "sicurezza_report")`, `hardware.py:785`), `consiglia()` (`hardware.py:1425-1500+`) privilegia i modelli che entrano interamente in VRAM (`"gpu"`), poi i MoE con pochi parametri attivi ammessi in modalità mista/RAM (`MOE_POCHI_ATTIVI`, `motori.esperti_in_ram()`), infine l'offload misto (`"mista"`) e la sola CPU (`"cpu"`). Su CPU pura (`T1`), `PREFERENZE_CPU` (`src/verice/catalogo_modelli.json:674-718`) mette in testa `gemma4:e4b` per `rapporto`, `chat` e `sicurezza_analisi`, mentre su `codice` preferisce `granite4.2:3b`, `granite4.2:8b` e `qwen3.5:4b`.

### 1.3 Inventario Modelli Locali (Ollama `0.40.24`) e Punteggi Dichiarati

`motori.scopri()` rileva Ollama `0.40.24` su `http://127.0.0.1:11434` con **17 modelli generativi** (`nomic-embed-text:latest` è filtrato da `_SOLO_EMBEDDING`, `motori.py:47, 159-160`). Dalla verifica con `ollama list` e dai metadati in `src/verice/catalogo_modelli.json`:

| Ruolo nell'Analisi | Modello (`ollama list`) | Peso su disco (`ollama list`) | Parametri (Totali / Attivi) | LiveCodeBench (`catalogo_modelli.json`) | ExtractBench / Altri (`catalogo_modelli.json`) | Note Verice (`hardware.py`, `catalogo_modelli.json`) |
|---|---|---:|---:|---:|---:|---|
| **Target piccolo primario** | `qwen3.5:4b` | `3.3 GB` | `4.66B / 4.66B` | `55.8%` | ExtractBench `82.43%`, GPQA `76.2%` | `dimensione_gb: 3.32`; fascia min `T0`; misurato Fase 1 CPU (`t1.md`) e A/B |
| **Target piccolo secondario** | `gemma4:e4b` | `9.6 GB` | `8.0B / 4.0B` | `52.0%` | ExtractBench `69.64%`, GPQA `58.6%` | `dimensione_gb: 6.58`, `8.5 GiB` misurati a 32k f16 (`hardware.py:42`); default `T1` |
| **Target piccolo 9B** | `qwen3.5:9b` | `6.6 GB` | `9.65B / 9.65B` | `65.6%` | ExtractBench `86.1%`, GPQA `81.7%` | Fascia min `T2`; misurato in `docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md` e `docs/misure/ab_documenti/REPORT_AB_DOCUMENTI.md` |
| **Altro locale `<=12B`** | `gemma4:12b` | `7.6 GB` | `12.0B / 12.0B` | `72.0%` | ExtractBench `45.39%`, IFEval `97.2%` | `7.6 GiB` misurati a 32k (`hardware.py:43`); `0/1` test codice dal vivo vs `9/9` di `qwen3.5:9b` (`catalogo_modelli.json:4`) |
| **Riferimento locale alto (non frontier)** | `qwen3.8:27b-q4_K_M` | `17 GB` | `27.8B / 27.8B` | `90.3%` | LiveBench Code `75.69%`, GPQA `89.2%` | Fascia `T3`; denso `27B` |
| **Riferimento locale codice (non frontier)** | `devstral-small-2:24b` | `15 GB` | `24.0B / 24.0B` | — | SWE-bench `68.0%` | Primo nelle `preferenze.codice` (`catalogo_modelli.json:617`); misto CPU/GPU su 16 GB |
| **Riferimento locale MoE (non frontier)** | `gemma4:26b-a4b-it-qat` | `15 GB` | `25.8B / 4.0B` | `77.1%` | GPQA `82.3%`, ExtractBench `70.27%` | Misurato su `rapporto` (`8/8` criteri su RTX 5080) e `codice` (`21, 0, 15 / 25` su `b004`, `0/4` su `b005-b008`) |
| **Altri locali installati** | `qwen4:35b-a3b-q4_K_M` (`36 GB`), `nemotron-3.5-lightning:30b` (`25 GB`), `inkling-2-mini:26b-a5b` (`19 GB`), `gemma4:26b` (`17 GB`), `gpt-oss:latest` (`13 GB`), `phi4-reasoning:latest` (`11 GB`) + varianti `-t1`/`-t2` | `7.6–36 GB` | Vari | `gpt-oss:20b`: `74.6%` | `gpt-oss:20b` SWE-bench `60.7%` | Modelli di riferimento locale o profili emulazione fascia `T1`/`T2` (`motori.py:230`) |

### 1.4 Baseline della Suite di Test Esistente (Verificata il 2026-12-18)

- `tests/test_verice_anti_leak.py`: **55 passed** (controlli su perimetro chiuso, zero percorsi utente reali, zero token/email/host/URL GitHub non ufficiali, zero dipendenze extra).
- Batch unit test chiave (`anti_leak`, `codice_ttcv`, `codice_v2`, `utilita_verifica`, `prova_fase1`, `benchmark_ab_sicurezza`, `benchmark_ab_documenti`): **272 passed, 1 skipped, 1 failed**, dove l'unico fallimento è pre-esistente e specifico dei symlink su Windows (`tests/test_verice_codice_v2.py::test_collegamento_che_esce_dalla_cartella_non_si_segue`, dovuto al prefisso `\\?\` restituito da `os.readlink` su Windows).

---

## 2. Architettura Attuale e Punti di Forza Comprovati

### 2.1 Nucleo Locale-First e Separazione Rigida Nucleo/Vestiti

L'architettura di Verice separa nettamente lo scheletro (`src/verice/*.py`, `src/verice/rotte/*.py`) dai plugin applicativi (`src/verice/vestiti/<id>/`):

1. **Garanzie di località a livello di codice (`src/verice/locale.py`, `src/verice/motori.py`, `src/verice/server.py`):**
   - `locale.e_locale()` e `locale.verifica_locale()` (`locale.py:34-69`) accettano solo `localhost`, `127.0.0.1` e `::1` (`NOMI_LOCALI = {"localhost"}`), vietando query, frammenti, credenziali nell'URL, backslash e caratteri di controllo (`_caratteri_ammessi`, `locale.py:24-31`).
   - `motori._client_locale()` (`motori.py:140-150`) forza `trust_env=False` e `follow_redirects=False` su `httpx.Client` così che eventuali variabili `HTTP_PROXY` o redirect 3xx locali non possano far uscire i prompt dalla macchina.
   - `server.crea_app()` (`server.py:164-176`) impone il middleware `solo_host_locale` (anti DNS-rebinding via `_HOST_VALIDO`, verifica `Origin`, blocco `Sec-Fetch-Site: cross-site`, header obbligatorio `X-Verice: 1` su `/api/`), disabilita OpenAPI/docs e serve solo asset statici in whitelist (`FILE_STATICI`, `server.py:50-58`).
2. **Direzione unica delle dipendenze (`src/verice/utilita_verifica.py`, `src/verice/vestiti/__init__.py`):**
   - Nessun modulo del nucleo (`src/verice/*.py`) può importare direttamente un vestito (`src/verice/vestiti/**`), vincolo verificato automaticamente tramite analisi AST da `tests/test_verice_utilita_verifica.py:26-44`.
   - I controlli deterministici condivisi (`funzioni_stub`, `e_stub`, `carica_regole`, `Libreria.maschera`) risiedono in `src/verice/utilita_verifica.py` e vengono importati dai vestiti e dalla calibrazione senza accoppiamento inverso.
   - I vestiti esterni in `<cartella_dati>/vestiti/` sono disabilitati per default e caricabili solo con `VERICE_VESTITI_ESTERNI=1` (`vestiti/__init__.py:34-38, 58`).

### 2.2 Scaffolding Deterministico Comprovato (*Inversion of Control*)

Nei compiti in cui Verice ha già costruito un'impalcatura deterministica attorno al modello, i modelli da `4B` compensano quasi completamente il divario di capacità rispetto a modelli più grandi:

1. **Valutazione del Rischio GRC (`src/regia/rischio.py`, `src/regia/frasi.py`, `src/verice/vestiti/grc/regia_fasi.py`):**
   - `frasi.indicizza()` (`src/regia/frasi.py:66-89`) segmenta i documenti in frasi atomiche numerate (`S1`, `S2`, …) garantendo `f in testo` come sottostringa letterale. Il modello non copia mai citazioni: emette solo ID (`RIF` in `rischio.py:72`), e `Regia.cita()` (`rischio.py:230-235`) inserisce il testo verbatim da disco.
   - Le matrici NIST SP 800-30 (`G5` e `I2`, `rischio.py:37-47, 142-147`) e i livelli di rischio sono calcolati interamente da Python; `Regia._passo()` (`rischio.py:194-216`) valida il JSON e restituisce errori specifici al modello fino a `MAX_CORREZIONI = 2` volte.
   - `regia_fasi.py` estende il modello a blocchi strutturati (`B#`, `T#`, `IMG#` in `_costruisci_indice_documenti`, `regia_fasi.py:111-162`) con Valid-Set JSON Schema chiuso sugli ID reali (`_schema_fonti_id`, `regia_fasi.py:89-94`), rilevamento troncamenti tabelle (`riepilogo_copertura`, `regia_fasi.py:272-311`) e aggregazione di confidenza dai logprob (`aggrega_confidenza`, `regia_fasi.py:58-86`).
2. **Vulnerability Scanner, Grafo dei Fatti e Sintesi Vincolata (`src/verice/vestiti/vuln_scanner/`, `src/verice/vestiti/_sicurezza/`):**
   - `motore_scan.py` esegue scansioni deterministiche in streaming (`MAX_FILE = 2000`, `MAX_BYTE_TOTALI = 64 MiB`) combinando regex di `regole_sicurezza.json`, controlli AST Python (`CONTROLLI` in `utilita_verifica.py:27-29`) e parser di output (`nmap`, `bandit`, `semgrep`, `trivy`).
   - `grafo_fatti.GrafoFatti` (`grafo_fatti.py:192-400+`) persiste asset, fatti e ricevute in SQLite mascherando sempre i segreti prima dell'impronta SHA-256 (`_inserisci_ricevuta`, `grafo_fatti.py:282-291`) e deduplicando rilievi multi-motore sulla stessa classe CWE entro `FINESTRA_RIGHE = 2` (`_registra_gruppo`, `grafo_fatti.py:329-370`).
   - `correlatore.correla()` (`correlatore.py:361-383`) calcola deterministicamente catene di esposizione, superficie web, cluster e conferme multi-motore, distinguendo i legami verificabili dalle ipotesi (`_LEGAMI_IPOTESI = {"stesso_materiale", "libreria_client"}`, `correlatore.py:81`).
   - `sintesi_vincolata.esegui_sintesi_vincolata()` (`sintesi_vincolata.py:548-723`) impone uno schema JSON dinamico con `enum` chiuso su `F1..Fn` e `C1..Cm` (`costruisci_schema_sintesi`, linee `79-125`), mantiene un **prefisso KV immutabile byte-per-byte** fra tentativo 1 e l'unico retry correttivo (`prefisso_invariato`, linee `130-152, 647-659`), valida ogni slot contro il grafo (`valida_slot_sintesi`, linee `191-359`) e ripiega su `costruisci_fallback_deterministico()` (linee `362-425`) garantendo 0 allucinazioni anche se il modello fallisce.
   - Nella revisione per-riga (`scanner.py:51-78`), l'ordine dei campi nello schema mette `che_cosa_e` *prima* di `stato` sfruttando la decodifica autoregressiva: la classificazione preliminare del contesto riduce i falsi scarti (es. stringhe d'avviso scambiate per vulnerabilità, `scanner.py:57-61`).
3. **Grafo AST di Repository, Anti-Stub e Micro-Calibrazione (`vestiti/codice/grafo.py`, `utilita_verifica.py`, `calibrazione.py`):**
   - `grafo.py` costruisce deterministicamente nodi, complessità McCabe (`_complessita`), annidamento, PageRank (`SMORZAMENTO = 0.85`), cicli Tarjan, snodi critici senza test e selezione del contesto entro budget (`seleziona_contesto`).
   - `utilita_verifica.funzioni_stub()` ed `e_stub()` (`utilita_verifica.py:216-242`) individuano via AST funzioni segnaposto (`pass`, `...`, `NotImplementedError`), ritorni a stringa fissa e implementazioni simulate.
   - `calibrazione.py` esegue 3 micro-prove deterministiche (`json`, `codice`, `fedelta`; `VERSIONE_PROVE = 2`) e dimostra già in `_esegui_casi()` (`calibrazione.py:574-602`) la fattibilità di eseguire codice Python isolato senza Docker tramite `subprocess.run([sys.executable, "-I", "-B", ...], cwd=cartella, stdin=subprocess.DEVNULL, timeout=timeout)`.

### 2.3 Risultati Misurati sui Benchmark A/B Esistenti

I due benchmark A/B pubblicati nel repository dimostrano l'efficacia dello scaffolding deterministico rispetto al modello nudo a `temperatura = 0.0` (valutazione 100% deterministica in Python su hardware Apple M5 Pro 24 GB):

- **Benchmark A/B Sicurezza (`docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md`, 8 casi sintetici, commit `a1ed2df`):**
  - `qwen3.5:4b` **nudo**: recall `17/20 (85.0%)`, `2` falsi positivi, `1/2` catene, `138.36 s`, `9,206` eval token.
  - `qwen3.5:4b` **Verice**: recall **`20/20 (100.0%)`**, **`0` falsi positivi**, **`2/2` catene**, **`72.0 s`**, **`4,546` eval token** (dimezzamento di tempo e token generati).
  - `qwen3.5:9b` **nudo** vs **Verice**: da `20/20` recall, `2` FP, **`2` leak di segreti in chiaro** (`c2`, `c8`), `133.74 s`, `8,702` token a **`20/20` recall, `0` FP, `0` leak, `75.25 s`, `4,785` token**.
- **Benchmark A/B Documenti & GRC (`docs/misure/ab_documenti/REPORT_AB_DOCUMENTI.md`, 7 casi sintetici, commit `0103de6`):**
  - `qwen3.5:4b` **nudo**: recall `7/8 (87.5%)`, `1` falso positivo (`c5_documento_coerente_pulito`), manca la contraddizione implicita `c3`.
  - `qwen3.5:4b` **Verice**: recall **`8/8 (100.0%)`**, **`0` falsi positivi**, `1/1` astensione su `c4`, `7/7` JSON conformi allo schema vincolato (`78.4 s`, `4,837` eval token).

---

## 3. Colli di Bottiglia e Modalità di Fallimento per LLM Piccoli (`<= 4B–9B`)

### 3.1 Collo di Bottiglia 1 — Sintesi di Codice e Patching Multi-File (`codice.py`, `repo.py`, `ttcv.py`, `sandbox.py`)

Il codice è l'area in cui il divario rispetto ai modelli grandi e frontier è più severo e in cui l'attuale pipeline di Verice penalizza maggiormente i modelli `<= 4B–9B`.

**Evidenze empiriche già presenti nel repo:**
- In `src/verice/hardware.py:72-75` (`EVIDENZE`) e `README.md:79, 86-87`, persino un modello da `26B` (`gemma4:26b-a4b-it-qat`, 4B attivi) su GPU RTX 5080 `T3` ha ottenuto sul banco B `b004` `21, 0, 15 / 25` test nascosti in 3 tentativi, e **0/4 compiti risolti** su `b005-b008`.
- In `src/verice/catalogo_modelli.json`, i punteggi LiveCodeBench scendono da `90.3%` (`qwen3.8:27b`) a `65.6%` (`qwen3.5:9b`), `55.8%` (`qwen3.5:4b`) e `52.0%` (`gemma4:e4b`).
- Nel commento in testa a `src/verice/vestiti/codice/codice.py:7-11`, la variante basata sui test scritti dal modello (senza test pubblici) è dichiarata esplicitamente **non ancora misurata** sul banco B.

Analizzando il codice sorgente emergono **quattro difetti architetturali distinti**:

#### (a) Cecità da dipendenza esclusiva da Docker (*Docker-or-Nothing*)
- In `src/verice/vestiti/codice/codice.py:604-612, 665-672`, quando `docker` è `False` (come sull'host Windows RTX 5080 senza demone Docker attivo), `risolvi()`:
  1. forza `n = 1` anche se l'utente ha scelto `"approfondita"`;
  2. salta completamente `valuta_incrociata()` e `_ripara()`;
  3. restituisce `dettagli["verificato"] = False`, `motivo = "docker assente"`, lasciando intatti eventuali errori di sintassi, edge case mancanti o bug logici.
- Analogamente, in `src/verice/vestiti/codice/plugin.py:44-50`, `Programmatore.stato()` marca il vestito `"limitato"` e non offre alcuna esecuzione locale isolata; in `src/verice/vestiti/codice/ttcv.py:58-72` (`budget_ttcv`), sia `docker_attivo=False` sia le fasce `T0`/`T1` impongono `usa_docker=False`, spegnendo completamente `gate_dinamico()` in `repo.py:1832-1833`.
- **Contraddizione interna:** il nucleo (`src/verice/calibrazione.py:574-602`) esegue già prove di codice in un sottoprocesso Python isolato (`sys.executable -I -B`, `TemporaryDirectory`, `stdin=DEVNULL`, timeout), provando che l'esecuzione deterministica è possibile senza Docker purché sia **opt-in**, confinata e trasparente sul minor livello di isolamento rispetto a un container.

#### (b) Riparazione a singolo colpo, cieca ai traceback e vulnerabile a test circolari (`codice.py`)
- In modalità default `"rapida"` (`codice.py:430-432, 638-712`), Verice genera un solo candidato (`T=0.2`), lo esegue una volta e chiama `_ripara()` **al massimo una volta** (`codice.py:679-712`).
- In `_ripara()` (`codice.py:760-774`), il prompt di riparazione riceve **soltanto i nomi dei test falliti** (`falliti_propri(c)[:8]`) o una stringa generica `c.errore`, ma **non riceve**:
  - il messaggio di `AssertionError` né i valori attesi/ottenuti;
  - il traceback o il numero di riga dell'eccezione (`dettaglio` presente in `sandbox.py:67-73` viene scartato in `valuta_incrociata`, `codice.py:294`, che memorizza solo `t.get("esito")`, trattenendo `errori_import` solo per moduli non caricati);
  - un elenco numerato delle righe del sorgente né un'estrazione preliminare di contratto/invarianti prima della generazione.
- In `"approfondita"` (`codice.py:636-643`), il sistema genera 3 candidati indipendenti (`T=0.2, 0.8, 0.8`) alla cieca senza trasferire feedback di esecuzione da un tentativo all'altro, e solo al termine ripara una volta il migliore.
- Inoltre, la valutazione incrociata usa esclusivamente `test_soluzione.py` scritti dallo stesso LLM (`codice.py:283-299`): come documentato in `utilita_verifica.py:126-129`, un modello `4B` può aggirare questo controllo generando una funzione stub e 6 test che asseriscono la stessa stringa simulata; `e_stub()` intercetta gli stub palesi, ma non verifica casi limite o specifiche di contratto non coperte dai test auto-generati.

#### (c) Esclusione totale dei repository multi-file dal TTCV dinamico (`repo.py`, `ttcv.py`)
- In `src/verice/vestiti/codice/repo.py:1260-1278`, `test_adatto(g, nuovi)` impone quattro condizioni restrittive:
  1. `len(nuovi) != 1` → **esclude ogni patch multi-file** (`repo.py:1264-1265`);
  2. `any(a["da"] == p for a in g.archi_di("importa"))` → **esclude ogni file Python che importi un qualsiasi altro modulo locale del repo** (`repo.py:1267`);
  3. `any(a["a"] != p for a in g.archi_di("importa") if a["da"] == t)` → **esclude ogni test che importi helper, fixture o altri moduli del repo** (`repo.py:1274`);
  4. `_prova_test_dettagliata()` (`repo.py:1290-1301`) e `ttcv.gate_dinamico()` (`ttcv.py:253-267`) appiattiscono `{stem}.py` e `{nome_t}` in una singola directory piatta invece di preservare la gerarchia di pacchetto e le radici `src/` (`src/<pkg>`).
- **Conseguenza:** su qualsiasi repository Python reale con pacchetti, helper interni o layout `src/`, **zero patch multi-file ricevono verifica dinamica TTCV**.
- Anche quando un singolo file standalone attiva `gate_dinamico_da_prova()` (`ttcv.py:329-330`), l'errore passato a `prompt_riparazione_ttcv()` (`ttcv.py:336-352`) contiene solo l'intestazione sintetica (`"test post-patch non superati (pd/td): tid1, tid2"`), senza l'output `unittest`, l'eccezione o le righe del file coinvolto.

#### (d) Fragilità del matching `CERCA/SOSTITUISCI` su slittamenti di indentazione (`repo.py`)
- In `src/verice/vestiti/codice/repo.py:853-909`, `applica_modifiche()` normalizza le righe solo tramite `_norma(riga) = MS.neutralizza(riga).rstrip()` (`repo.py:817-818`).
- I modelli da `4B` frequentemente riducono o spostano l'indentazione iniziale dentro i blocchi `<<<<<<< CERCA ... ======= ... >>>>>>> SOSTITUISCI` (ad esempio copiando il corpo di un metodo con 0 o 4 spazi invece di 8). Poiché `_norma()` non tollera alcuno scarto uniforme di indentazione iniziale, `posizioni` risulta vuota (`repo.py:880-884`) e la modifica — anche se logicamente esatta — viene scartata con `"le righe da sostituire non si trovano nel file"`, sprecando un intero turno di generazione o di riparazione TTCV (`repo.py:1806-1822`).

---

### 3.2 Collo di Bottiglia 2 — Errori Silenziosi nell'Estrazione Strutturata e Limiti della Semplice Citazione

I risultati della **Fase 1** (`docs/misure/fase1_risultati/t1.md`, `t1_gemma4_e4b_nudo.md`) e dell'esperimento **Memoria di casi** (`docs/misure/memoria_casi/README.md`, `risultati/sviluppo.md`) chiariscono cosa *non* funziona con gli LLM piccoli quando manca una decomposizione semantica o un oracolo deterministico:

1. **Fase 1 (`docs/misure/fase1_risultati/t1.md:10-18, 131-156`, PC i5-14500, 15.7 GiB RAM, solo CPU):**
   - Su `carte_di_casa` (60 testi, 300 campi), `qwen3.5:4b` non supera le soglie prefissate (errori silenziosi `<= 1/3` del miglior braccio senza prova e mediana `<= 10 s`): ottiene **45 errori silenziosi** in `nudo` (mediana `10.6 s`), **67** in `vincolato` (`10.6 s`) e **52** in `prova` (`16.0 s`, con 34 campi in revisione di cui 7 giusti).
   - Lo schema `vincolato` da solo **peggiora** gli errori silenziosi rispetto a `nudo` sia su `qwen3.5:4b` (`67` vs `45` su `carte_di_casa`; `5` vs `3` su `cti`) sia su `granite4.2:3b` (`87` vs `81` su `carte_di_casa`; `58` vs `38` su `cti`).
   - L'analisi per categoria di `qwen3.5:4b` su `carte_di_casa` (`t1.md:142-150`) mostra che l'85% degli errori silenziosi in `prova` (44/52) si concentra in due sole categorie: **`soggetto_terzo` (`31/40` silenziosi in `prova`, `29/40` in `vincolato`)** e **`negazione` (`13/40` silenziosi + `21/40` in revisione)**. Come sintetizzato in `README.md:175-176`, chiedere al modello di indicare la frase che contiene il dato non basta a verificare la relazione logica di appartenenza (*«la frase prova che un valore è scritto, non che riguardi te»*).
   - `gemma4:e4b` (`t1_gemma4_e4b_nudo.md:21, 27`) conferma la forbice: veloce (`2.8–3.2 s` mediana su CPU), perfetto su `cti` (`297/300` giusti, `0` errori silenziosi), ma con `61` errori silenziosi su `carte_di_casa` (`233/300`).
2. **Memoria di casi (`docs/misure/memoria_casi/README.md:54-86`, `risultati/sviluppo.md:11-96`):**
   - Fornire 8 casi simili recuperati migliora molto i modelli piccoli (es. su `debolezza` preliminare: `qwen3.5:4b` sale da `74/300` a `186/300`, `gemma4:e4b` da `117/300` a `190/300`), ma su 4 compiti di classificazione un semplice **classificatore lineare senza LLM** (`classificatore`: `211/300` su `debolezza`, `203/252` su `richiami`) eguaglia o supera significativamente i modelli da 4B a 26B (`gemma4:12b` `confine` `194/300` vs `211/300`, `p = 0.03`).

---

### 3.3 Collo di Bottiglia 3 — Sottoutilizzo del Test-Time Compute e Rischi di Budget / KV-Cache

1. **Ragionamento spento di default e rischio troncamento silenzioso (`motori.py`, `rotte/chat.py`, `codice.py`, `repo.py`):**
   - In `src/verice/motori.py:745`, `_stream_ollama` imposta `"think": bool(ragionamento)` con default `ragionamento=False`. In `src/verice/rotte/chat.py:42`, il toggle di ragionamento della UI è bloccato per tutti i vestiti (`ragionamento = bool(r.ragionamento) and vestito is None`).
   - Il motivo del default spento è documentato in `motori.py:743-744` e misurato in `docs/misure/memoria_casi/risultati/sviluppo.md:31, 51, 75`: con un budget di token stretto (es. `3072` token o `max_token` di default) o finestre da 32k, `gemma4` e `qwen3.5` possono consumare l'intero budget in token di pensiero (`AVVISO_SOLO_RAGIONAMENTO`, `motori.py:373-375, 389-390, 833`) producendo **zero testo utile** (in `sviluppo.md`, `gemma4:26b` `ragiona` ha avuto `14/40` risposte tagliate su `debolezza` e `12/40` su `tecnica`, con latenza mediana `15–24 s`).
   - Tuttavia, né `codice.py` né `repo.py` usano un meccanismo **adattivo con guardrail**: iniziare veloci a `ragionamento=False, T=0.0` e attivare `ragionamento=True` solo in caso di stallo sulla riparazione con `max_token >= 4096` e fallback automatico a `ragionamento=False` se scatta `AVVISO_SOLO_RAGIONAMENTO` o testo vuoto.
2. **Sensibilità di `num_ctx` e invalidazione KV-cache (`motori.py:339-358`, `codice.py:581-585`, `repo.py:1696-1700, 1770-1774`):**
   - Ogni variazione di `num_ctx` tra chiamate successive costringe Ollama a ricaricare il modello e scartare la KV-cache del prefisso (`motori.py:339-341`). `sintesi_vincolata.py` già sfrutta un prefisso immutabile; al contrario, `codice._ripara()` (`codice.py:779-780`) può innalzare `finestra` di gradino proprio nel turno di riparazione, e il prompt di riparazione ricostruisce il turno assistente invece di riusare diagnostica compatta.

---

### 3.4 Collo di Bottiglia 4 — Saturazione dei Benchmark A/B Esistenti

- Sia `ab_sicurezza` sia `ab_documenti` raggiungono già **100.0% di recall e 0 FP** per `qwen3.5:4b` sotto Verice (`docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md:21`, `docs/misure/ab_documenti/REPORT_AB_DOCUMENTI.md:21`). Pur validando l'approccio nei due vestiti citati, questi due benchmark sono ormai **saturi** e non offrono margine per misurare guadagni verso prestazioni frontier.
- Manca invece un benchmark riproducibile end-to-end per la **sintesi di codice e la riparazione multi-file** (`src/verice/vestiti/codice/`), sia su uno standard pubblico con punteggi frontier pubblicati (`evalplus/humanevalplus` e `evalplus.github.io/results.json`), sia su compiti multi-file di bug-fixing con test nascosti isolati e controllo `delta_sicurezza`.

---

## 4. Principi Progettuali e Architettura Target R2

Dalla diagnosi R1 emergono cinque principi progettuali che guidano l'architettura target **R2** (focalizzata su **sintesi Python e bug-fixing multi-file in `src/verice/vestiti/codice/`**, mantenendo retrocompatibilità totale con i default legacy quando i flag R2 non sono attivati):

1. **Esecuzione Reale Isolata Opt-In anche senza Docker (`sandbox.py`, `codice.py`, `plugin.py`):**
   - Preservare Docker come Tier 1 predefinito quando attivo; introdurre come Tier 2 **esplicitamente opt-in** (`esecuzione_locale=True` o `VERICE_ESECUZIONE_LOCALE=1`) il runner isolato `sandbox.esegui_test_locale()` modellato su `calibrazione._esegui_casi()`, con validazione stretta dei percorsi relativi, ambiente pulito (`sys.executable -I -B`, `PYTHONDONTWRITEBYTECODE=1`), limiti di risorse (`RLIMIT_*` su POSIX / terminazione dell'intero albero processi via `taskkill /F /T /PID` su Windows) e tracciabilità esplicita (`"isolamento": "processo_locale"` e avviso non-sandboxed).
2. **Decomposizione Contract-First e Riparazione Multi-Turno Guidata da Traceback (`codice.py`):**
   - Prima della sintesi (opt-in `contratto=True`), estrarre in JSON fail-open firme, invarianti, casi limite ed errori attesi (`estrai_contratto`), senza sovrascrivere firme esplicite della richiesta.
   - Eseguire verifiche statiche multi-gate (`ast.parse()`, `utilita_verifica.funzioni_stub()`, `ttcv.delta_sicurezza`) e riparazione iterativa fino a `max_riparazioni` passando i dettagli reali di `AssertionError`, `dettaglio`/traceback e sorgente numerato, conservando monotonicamente il miglior candidato secondo `merito()` (non-stub, nessun nuovo finding di sicurezza, punteggio test).
   - Affiancare una giuria di test derivata dal contratto senza vedere il codice candidato (`spec_jury=True`), **non bloccante** (usata come tie-breaker e stimolo a riparazione mirata, mai per scartare un candidato sano a causa di un test rumoroso generato dal 4B).
3. **Test-Time Compute Adattivo con Guardrail anti-`AVVISO_SOLO_RAGIONAMENTO` (`codice.py`, `motori.py`):**
   - Partire veloci (`T=0.0`, `ragionamento=False`) nei primi tentativi e scalare a `ragionamento=True` solo in stallo (`attempt >= 3` con `adatta_ragionamento=True`), garantendo `max_token >= 4096`, `num_ctx` fisso per preservare la KV-cache e fallback automatico a `ragionamento=False` se `testo` è vuoto o scatta `AVVISO_SOLO_RAGIONAMENTO`.
4. **Patching Tollerante all'Indentazione e TTCV Multi-File Package-Aware (`repo.py`, `ttcv.py`):**
   - In `repo.applica_modifiche()`, mantenere l'esatta corrispondenza `_norma` come prima scelta e aggiungere un fallback normalizzato sull'indentazione comune **solo se il match è unico** (`len(posizioni) == 1`) e privo di conflitti tab/spazi.
   - Aggiungere `repo.test_progetto_adatti()` e `repo.file_per_prova_progetto()` che preservino la gerarchia delle directory, le dipendenze locali transitive e le radici `src/` nel `sys.path` del runner isolato, estendendo `ttcv.gate_dinamico()` e arricchendo `ttcv.prompt_riparazione_ttcv()` con gli estratti di traceback `unittest` e il contesto di righe attorno all'errore.
5. **Valutazione Riproducibile Anti-Saturazione con Riferimento Frontier Esterno (`scripts/benchmark_codice_r2.py`):**
   - Confrontare in modo 100% deterministico (zero LLM-as-judge) tre bracci sugli stessi modelli piccoli (`qwen3.5:4b`, `gemma4:e4b`): `bare_nudo`, `verice_pre_r2` (default legacy) e `verice_r2` (flag R2 attivi), rispetto sia ai punteggi frontier pubblicati su **HumanEval / HumanEval+** (`evalplus/humanevalplus` e `evalplus.github.io/results.json`), sia al riferimento locale di fascia superiore (`qwen3.8:27b-q4_K_M`) su HumanEval+ e su una suite locale non satura (`bare_nudo` < 60% al pilot) con test nascosti isolati post-hoc.

---

## 5. Riferimenti Verificati nel Repository

- **Nucleo e hardware:** `src/verice/locale.py`, `src/verice/server.py`, `src/verice/motori.py`, `src/verice/hardware.py`, `src/verice/catalogo_modelli.json`, `src/verice/utilita_verifica.py`, `src/verice/calibrazione.py`, `src/verice/rotte/chat.py`, `src/verice/vestiti/__init__.py`.
- **Scaffolding GRC e Sicurezza:** `src/regia/rischio.py`, `src/regia/frasi.py`, `src/verice/vestiti/grc/regia_fasi.py`, `src/verice/vestiti/vuln_scanner/scanner.py`, `src/verice/vestiti/vuln_scanner/motore_scan.py`, `src/verice/vestiti/_sicurezza/grafo_fatti.py`, `src/verice/vestiti/_sicurezza/correlatore.py`, `src/verice/vestiti/_sicurezza/sintesi_vincolata.py`.
- **Vestito Codice / Programmatore:** `src/verice/vestiti/codice/manifest.json`, `src/verice/vestiti/codice/plugin.py`, `src/verice/vestiti/codice/codice.py`, `src/verice/vestiti/codice/sandbox.py`, `src/verice/vestiti/codice/grafo.py`, `src/verice/vestiti/codice/repo.py`, `src/verice/vestiti/codice/ttcv.py`.
- **Misure e Test:** `docs/misure/README.md`, `docs/misure/ab_sicurezza/REPORT_AB_SICUREZZA.md`, `docs/misure/ab_documenti/REPORT_AB_DOCUMENTI.md`, `docs/misure/fase1_risultati/t1.md`, `docs/misure/fase1_risultati/t1_gemma4_e4b_nudo.md`, `docs/misure/memoria_casi/README.md`, `docs/misure/memoria_casi/risultati/sviluppo.md`, `tests/test_verice_anti_leak.py`, `tests/test_verice_utilita_verifica.py`.
