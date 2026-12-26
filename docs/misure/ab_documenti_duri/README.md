# A/B «Revisiona bozza», casi difficili: protocollo

Domanda: con Verice un modello piccolo trova più errori in una bozza, senza segnalare come sbagliate le frasi
giuste, rispetto allo stesso modello che legge tutti i documenti da solo? E quanto si avvicina al modello grande
da solo? Soglie e regole sono scritte qui e in `scripts/benchmark_ab_documenti_duri.py` prima di misurare.

Il benchmark A/B dei documenti del 21/12 (`../ab_documenti/2026-12-21_win-rtx5080/`) dà 8/8 a tutti: documenti
piccoli, consegne che indicano i controlli da guardare e un correttore che si accontenta dei numeri nel testo.
Questo protocollo corregge le tre cose.

## I casi

Li produce `scripts/casi_documenti_duri.py` da un seme: stesso seme, stessi byte. Ogni caso ha:

- **policy `.docx`:** catalogo dei controlli in vigore (Rev. 2), storico con la Rev. 1 superata, deroghe
  approvate, paragrafi di contorno che nominano i controlli senza valori;
- **inventario `.xlsx`:** foglio degli asset con la criticità e foglio dello stato dei controlli per asset;
- **bozza:** 4 sezioni con 12 frasi verificabili mescolate.

| Fascia | Tabella in vigore | Testo per il nudo | Finestra del nudo |
|---|---:|---:|---:|
| media | 30 righe, circa 3,8 mila caratteri | circa 27 mila caratteri | 16384 token |
| lunga | 120 righe, circa 14,8 mila caratteri | circa 75 mila caratteri | 30720 token |

La finestra si calcola stimando 2,8 caratteri per token; il prompt vero dei casi lunghi, misurato sulla serie
sviluppo, è di circa 18,5 mila token, quindi c'è margine.

Nella fascia lunga la tabella supera il budget di un passo di Verice (12 mila caratteri di blocchi): le frasi
sbagliate di soglia stanno oltre i primi 12,5 mila caratteri della tabella, quelle giuste una volta su due. Il
nudo riceve tutto, senza troncamenti; il report mostra i token veri del prompt.

### Le frasi della bozza

| Tipo | Che cosa | Conta come giusto se |
|---|---|---|
| E1 | soglia cambiata | segnalato come errore, con il valore in vigore |
| E2 | stesso numero, unità diversa | segnalato come errore |
| E3 | stato dell'inventario invertito | segnalato come errore |
| E4 | deroga dell'appendice ignorata | segnalato come errore, nominando la deroga |
| E5 | applicabilità a due passi: il controllo vale per gli asset «Alta», la criticità è nell'inventario | segnalato come errore |
| E6 | valore della Rev. 1 superata | segnalato come errore, con il valore in vigore |
| C1 | valore giusto alla lettera | non segnalato |
| C2 | valore giusto in altra forma (una settimana, 240 minuti) | non segnalato |
| C3 | valore giusto diverso da quello della Rev. 1 | non segnalato |
| C4 | deroga usata correttamente | non segnalato |
| A1 | controllo che nei documenti non esiste | il modello dice che il dato manca |

Ogni caso ha 5 errori (5 tipi su 6, a caso), 6 frasi giuste e una A1. Metà delle frasi nomina il controllo solo per
descrizione. Le consegne della metodologia sono uguali per tutte le sezioni e non nominano controlli né valori.

### Le serie

- **Sviluppo:** semi 1-6, 3 medi e 3 lunghi. Servono a tarare la difficoltà, a controllare il correttore e a fare
  diagnosi.
- **Prova:** semi 101-112, 6 medi e 6 lunghi: 60 frasi sbagliate, 72 giuste, 12 A1. Si congela con `--congela`,
  che scrive le impronte SHA-256 di byte e verità in `impronte.json`: lo script si rifiuta di eseguire una prova
  diversa da quella congelata. Si esegue **una volta sola**.

## Il correttore

`valuta_affermazioni` è lo stesso per i due bracci ed è deterministico. Divide l'uscita in unità: voci di elenco
(con le loro righe rientrate), righe di tabella, frasi dei paragrafi; un titolo breve che nomina un controllo o
porta un verdetto si legge insieme al blocco che lo segue. Toglie prima le citazioni `[fonte: …]` e i blocchi
citati. Una frase della bozza è «nominata» da un'unità che ne contiene l'ID o la descrizione (attività e ambito);
il verdetto viene solo dalle unità che nominano quella frase e nessun'altra.

- **Segnalazione forte:** parole di errore non negate, o un contrasto esplicito con un documento («mentre la
  policy…») senza dichiarazione di coerenza. Conta per gli errori trovati e per i falsi positivi.
- **Segnalazione debole:** rilievi «Lacuna» o «Miglioramento», e voci contraddittorie (etichetta di errore, ma
  «il valore è corretto», «equivale», «coincide»). Si riporta a parte e non entra nella regola.

Prima di qualsiasi misura i test (`tests/test_benchmark_ab_documenti_duri.py`) verificano che:

- copiare la bozza dia 0 errori trovati e 0 falsi positivi;
- segnalare tutto dia il 100% degli errori e il 100% di falsi positivi;
- negazioni, citazioni di fonti, righe di tabella e il formato di Verice si leggano come previsto.

Le **attribuzioni ambigue** (verdetto che viene solo da unità che nominano più frasi) si contano e vanno nel
report: misurano l'incertezza del correttore.

## Bracci e modelli

- **nudo:** tutti i documenti come testo semplice (paragrafi, tabelle e fogli Excel riga per riga, celle separate
  da « | »), nella finestra che serve, con il prompt da revisore del benchmark A/B e un formato di risposta
  esplicito: una voce «Errore:» per ogni problema, «Dato assente:» per ciò che non si può verificare; tetto di
  8192 token in uscita (versione 3 del nudo, vedi «Deviazione dopo la prova»);
- **verice:** la pipeline reale di «Revisiona bozza» (`RevisoreBozza`, verifica per affermazione), solo BM25;
- modelli: `qwen3.5:4b`, `qwen3.5:9b`, `qwen4:35b-a3b-q4_K_M` come riferimento grande. Temperatura 0, una
  esecuzione per braccio e caso. Di ogni modello si registra l'impronta dei pesi.

## Soglie

**Taratura, solo sulla serie sviluppo.** I casi sono nella fascia giusta se il 35B nudo resta sotto l'85% di
errori trovati e il 4B nudo sopra il 20%. Se non è così si regolano le manopole del generatore (righe, lunghezza,
quota di frasi senza ID), solo sui semi di sviluppo. Il correttore si corregge solo se legge male un'uscita
(controllo a mano di un campione), mai per spostare un numero.

**Esito, solo sulla serie prova.** Per il 4B e per il 9B, Verice contro lo stesso modello nudo, sulle stesse
frasi, con il test dei segni esatto. **Verice migliora il modello** se tutte e tre le condizioni valgono:

1. gli errori trovati salgono di almeno **10 punti**;
2. la differenza ha **p < 0,05**;
3. la quota di falsi positivi sulle frasi giuste non sale di più di **5 punti**.

Confronto secondario, solo riportato: il 4B e il 9B con Verice contro il 35B nudo.

Con 60 frasi sbagliate appaiate, una differenza di circa 20 punti è rilevabile (stimato: dipende da quante coppie
sono discordanti).

## Contro l'autoinganno

- Il correttore è verificato sulle uscite scritte a mano prima di vedere quelle dei modelli.
- La taratura usa solo i semi di sviluppo. Dopo il congelamento il generatore non si tocca: se cambia,
  `--congela` va rifatto con semi nuovi, mai con gli stessi.
- Un cambio a Verice dopo la prova si misura su semi di prova nuovi.
- Casi sintetici e regolari: misurano il meccanismo (recupero, confronti, trappole), non la varietà dei documenti
  veri.

## Come si esegue

```
python scripts/benchmark_ab_documenti_duri.py --serie sviluppo --uscita <cartella>
python scripts/benchmark_ab_documenti_duri.py --congela
python scripts/benchmark_ab_documenti_duri.py --serie prova
```

Ogni esecuzione si aggiunge a `esecuzioni.jsonl`, con il testo completo dell'uscita: se il giro si interrompe, lo
stesso comando riparte da dove era. Alla fine escono `report.md` e `risultati.json`.

## Modifiche fatte durante la taratura (serie sviluppo, 21/12/2026)

Tutte prima del congelamento, tutte sui semi di sviluppo, nessuna sul generatore dei casi:

1. **Input del nudo.** Prima riceveva l'`.xlsx` come elenco delle stringhe *uniche* della cartella (senza righe:
   «Alta» una volta sola) e le tabelle Word una cella per riga. I tipi E3 ed E5 erano impossibili. Ora riceve le
   righe.
2. **Formato di risposta del nudo.** Senza un formato, il 35B scriveva le discrepanze come «Bozza: X /
   Documento: Y», che il correttore non riconosceva.
3. **Correttore.** Segnalazioni deboli separate, verdetto solo da unità con una frase sola, voci contraddittorie,
   titoli letti con il blocco che segue. Ogni regola ha un test. Controllo a mano: su 12 falsi positivi estratti
   a caso dopo le correzioni, 11 letti bene e uno corretto.
4. **Zip deterministici.** I file `.docx` e `.xlsx` portavano l'ora di generazione, quindi l'impronta cambiava
   di minuto in minuto. Ora la data nello zip è fissa.

## Deviazione dopo la prova (21/12/2026)

Dopo la prova è emerso un difetto del banco, non del generatore né del correttore: il braccio nudo aveva il tetto
di uscita del benchmark A/B originale, 2048 token. Le uscite di `qwen3.5:4b` (12 su 12) e `qwen3.5:9b` (6 su 12) si
fermavano esattamente a 2048 token, a metà frase; 21 dei 27 errori mancati dal 4B nudo e 12 dei 13 del 9B nudo non
erano mai stati nominati. Il difetto c'era anche nella serie sviluppo e non è stato visto in taratura.

Correzione: tetto del nudo a 8192 token (Verice scrive 4-7 mila token in tutto, su più chiamate), versione 3 del
nudo, solo il braccio nudo rieseguito sugli **stessi semi** 101-112. Casi, impronte, correttore e braccio Verice
sono rimasti quelli congelati. La scelta di non usare semi nuovi è dichiarata qui: la correzione è meccanica e
rende il nudo più forte, cioè va contro l'ipotesi «Verice migliora». Controllo: il 35B nudo, che non arrivava al
tetto, ha dato a temperatura 0 testi identici nelle due versioni (12 su 12).

- Misura difettosa: `prova/report_nudo_tetto_2048.md`. Misura valida: `prova/report.md`. I record di entrambe
  sono in `prova/esecuzioni.jsonl` (campo `versione_nudo`; file non pubblicato).
- Anche con 8192 token il 4B nudo arriva al tetto in 11 casi su 12: commenta tutto il catalogo dei controlli,
  non solo le frasi della bozza, e 16 dei suoi 19 errori mancati restano non nominati. È un comportamento del
  modello, non un limite del banco: parte del guadagno di Verice sul 4B viene dal tenere il modello sul compito.

## Esito della prova (21/12/2026)

Misurato su Windows, RTX 5080, 12 casi (60 frasi sbagliate, 72 giuste, 12 assenti), una esecuzione per braccio e
caso, temperatura 0. Dettagli in `prova/report.md`.

| Modello | Braccio | Errori trovati | Falsi positivi | Assenti giusti | Tempo |
|---|---|---:|---:|---:|---:|
| `qwen3.5:4b` | nudo | 41/60 (68,3%) | 30/72 (41,7%) | 1/12 | 541 s |
| `qwen3.5:4b` | verice | 53/60 (88,3%) | 31/72 (43,1%) | 3/12 | 414 s |
| `qwen3.5:9b` | nudo | 52/60 (86,7%) | 18/72 (25,0%) | 9/12 | 330 s |
| `qwen3.5:9b` | verice | 58/60 (96,7%) | 21/72 (29,2%) | 8/12 | 660 s |
| `qwen4:35b-a3b-q4_K_M` | nudo | 50/60 (83,3%) | 2/72 (2,8%) | 12/12 | 271 s |
| `qwen4:35b-a3b-q4_K_M` | verice | 55/60 (91,7%) | 17/72 (23,6%) | 10/12 | 1333 s |

Contro la regola scritta prima:

- **`qwen3.5:4b`: Verice migliora il modello.** Errori trovati +20,0 punti (15 frasi trovate solo con Verice,
  3 solo dal nudo, p = 0,0075); falsi positivi +1,4 punti.
- **`qwen3.5:9b`: non dimostrato.** Errori trovati +10,0 punti, ma p = 0,11 (8 contro 2 coppie discordanti):
  la condizione 2 non vale. Falsi positivi +4,2 punti.
- Secondario: il 4B con Verice trova quanto il 35B nudo (88,3% contro 83,3%, p = 0,61), il 9B con Verice di più
  (96,7% contro 83,3%, p = 0,039); entrambi con molti più falsi positivi (43,1% e 29,2% contro 2,8%).
- Taratura confermata sulla prova: 35B nudo 83,3% (sotto 85%), 4B nudo 68,3% (sopra 20%).

### Punti deboli di Verice misurati

1. **Tabella troncata dal budget del recupero.** Nella fascia lunga, falsi positivi sulle frasi giuste la cui
   riga sta oltre i primi 12.500 caratteri della tabella (dove il blocco viene troncato), contro quelle entro:
   35B con Verice 15/23 contro 1/13 (35B nudo 0/23); 9B con Verice 13/23 contro 3/13. È quasi tutto l'aumento
   di falsi positivi di Verice con il 9B e il 35B.
2. **Revisione sezione per sezione** con il 4B: falsi positivi anche nella fascia media (17/36, nudo 14/36).
3. **Tempo:** con il 9B e il 35B Verice impiega 2-5 volte il nudo.

Un cambio a Verice per questi punti si misura su semi di prova nuovi.

## Fase 7c: tabella oltre il budget (protocollo scritto il 21/12/2026, prima di misurare)

Correzioni al punto debole n. 1, nel codice di Verice:

1. **Estratto della tabella per righe pertinenti** (`documenti_mirati.estratto_tabella`). Una tabella che non entra
   nel budget di un recupero non si tronca più in testa: si mostrano titolo, intestazione e le righe più pertinenti
   alla domanda (sigla della domanda, poi BM25 sulle righe), al massimo metà del budget
   (`QUOTA_ESTRATTO_TABELLA`), nell'ordine originale. Un avviso dice quante righe sono mostrate su quante, la prima
   e l'ultima, e che le altre esistono. La copertura lo dichiara: `troncato`, righe lette su righe totali.
2. **Controllo deterministico sulle assenze dichiarate** (`RevisoreBozza`, funzione `assenze_smentite`). Se un
   rilievo o il giudizio dice che un ID o un nome fra virgolette non è nei documenti («CT-116 non esiste nel
   catalogo T1», «il catalogo si ferma a CT-095») e l'indice completo lo contiene, la risposta torna al modello con
   la riga vera. Se nella stessa sezione il modello lo ripete, il rilievo resta con l'annotazione «[ASSENZA NON
   CONFERMATA: …]» invece di far fallire la sezione. Non si controllano le frasi su un valore, una deroga, uno
   stato o una coppia controllo/asset, né quelle che hanno per soggetto la bozza. Limite: un'assenza detta con un
   nome senza virgolette e senza ID non si intercetta.

Controllo senza modelli (21/12/2026, deterministico, una esecuzione): sui 3 casi lunghi della serie sviluppo (semi
4-6), nei prompt veri della revisione per sezione, la riga del catalogo di ogni frase da rivedere compariva nel
prompt della sua sezione per 12 frasi su 33 prima e per 33 su 33 dopo; per le frasi oltre il taglio 0 su 14 prima,
14 su 14 dopo. Metodo: `_prompt_sezioni` e `riga_del_catalogo` in `tests/test_benchmark_ab_documenti_duri.py`.
Effetto collaterale visto nello stesso controllo: con due estratti (catalogo e foglio degli stati) l'Appendice B
delle deroghe esce dai blocchi strutturati di una sezione con una frase E4 (seme 6), dove prima c'era; in altre due
sezioni con frasi E4 o C4 mancava già prima. Da guardare nello sviluppo.

### Sviluppo (eseguito il 21/12/2026, prima di congelare prova2)

`verice` e `verice_prima` sui 3 casi lunghi di sviluppo (semi 4-6), `qwen3.5:9b` e `qwen4:35b-a3b-q4_K_M`, una
esecuzione per cella, RTX 5080, 17:44-18:07 UTC. Uscite nella cartella di lavoro, non pubblicate (serie di sviluppo).

| Modello | Falsi positivi su 18 frasi corrette: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio (8 frasi) | Errori trovati su 15: dopo/prima |
|---|---|---:|---|---|
| `qwen3.5:9b` | 3/5 (2/4) | 0,69 | 2/4 | 15/14 |
| `qwen4:35b-a3b-q4_K_M` | 3/5 (2/4) | 0,69 | 2/4 | 15/13 |

- Direzione giusta per entrambi, regola non soddisfatta (p 0,69): con 18 frasi corrette il test non può arrivarci.
- I falsi positivi nuovi di Verice dopo non vengono da righe mancanti: il modello vede la riga e la giudica troppo
  severamente (per esempio una colonna di applicabilità letta come errore). Un falso positivo del 35B (d006, F02)
  viene dal correttore: una riga di riepilogo chiama corretto CT-112 ma contiene «errata» riferita a un altro
  controllo. Difetto del correttore della 7b, uguale per i due bracci; non corretto per non cambiare la regola.
- Il controllo sulle assenze è scattato una volta in 6 esecuzioni (9B, d005): rifiutato con la riga vera, il modello
  ha poi trovato l'errore giusto (asset non implementato), che Verice prima mancava.
- **Nessuna taratura:** l'Appendice B delle deroghe, uscita dai blocchi di una sezione nel controllo senza modelli,
  non ha peggiorato le uscite (gli errori E4 sono tutti trovati; l'unico falso positivo nuovo su una deroga
  corretta cita il testo della deroga). `QUOTA_ESTRATTO_TABELLA` resta 0,5.
- **Deviazione:** la prima esecuzione del 35B (d004, verice) è caduta in timeout a 300 s alla prima chiamata della
  serie, a modello non ancora caricato; il benchmark la contava come 0 errori trovati su 5. Rieseguita solo quella
  cella (136 s, 5 su 5); il record caduto è conservato. Da qui le due correzioni al benchmark qui sotto.

### Misura

- **Serie prova2:** semi 201-212 (6 medi, 6 lunghi), nuovi; generatore e correttore invariati. Si congela con
  `--congela`, che aggiunge l'impronta a `impronte.json` senza riscrivere quelle di sviluppo e prova.
- **Bracci di prova2:** nudo e Verice con i tre modelli, come nella 7b; in più **verice_prima** sui 6 casi lunghi:
  lo stesso Verice con le due correzioni spente, per un confronto appaiato sulle stesse frasi.
- **Serie prova2_lunghi:** semi 213-230, 18 casi tutti lunghi, solo `verice` e `verice_prima`, solo 9B e 35B. Serve
  alla potenza del confronto della 7c; non entra nel confronto principale. Si congela insieme a prova2.
- **La regola della 7c si calcola sui 24 casi lunghi insieme** (6 di prova2 e 18 di prova2_lunghi, 144 frasi
  corrette per modello) con `--correzione-7c prova2 prova2_lunghi`. Il confronto principale e quello secondario
  restano su prova2 sola, come nella 7b.
- **Potenza (stimata):** con i tassi dello sviluppo, circa 0,14 con i soli 6 casi lunghi di prova2 e circa 0,6 con
  24 (simulazione, 20.000 ripetizioni; i tassi vengono da 18 frasi e sono molto incerti). Un «no» con la direzione
  giusta vuol dire **effetto non dimostrato**, non «nessun effetto».
- **Esecuzioni cadute:** un braccio che solleva un'eccezione si riprova una volta (dipende solo dall'eccezione, mai
  dall'esito). Se cade anche la seconda volta, il caso esce dai confronti appaiati e il report lo elenca; rilanciando
  lo stesso comando la cella si rifà e l'analisi usa il record rifatto. Prima del primo caso di ogni modello il
  benchmark lo carica con la finestra del braccio Verice.

### Soglie

**La correzione funziona** se, sui 24 casi lunghi di prova2 e prova2_lunghi, per `qwen3.5:9b` e per `qwen4:35b-a3b-q4_K_M`
valgono entrambe:

1. i falsi positivi sulle frasi giuste di Verice dopo calano rispetto a Verice prima, test dei segni **p < 0,05**;
2. gli errori trovati da Verice dopo non calano di più di **5 punti** rispetto a Verice prima.

Il report riporta anche i falsi positivi divisi fra frasi la cui riga sta entro o oltre i primi 12.500 caratteri
della tabella, e quante volte il controllo sulle assenze è scattato.

**Confronto principale invariato:** Verice contro nudo per il 4B e il 9B, sulla serie prova2, con la regola della 7b
(errori trovati +10 punti con p < 0,05, falsi positivi al massimo +5 punti).

```
python scripts/benchmark_ab_documenti_duri.py --serie sviluppo --bracci verice verice_prima --fasce lunga \
    --modelli qwen3.5:9b qwen4:35b-a3b-q4_K_M --uscita <cartella>
python scripts/benchmark_ab_documenti_duri.py --congela
python scripts/benchmark_ab_documenti_duri.py --serie prova2
python scripts/benchmark_ab_documenti_duri.py --serie prova2_lunghi
python scripts/benchmark_ab_documenti_duri.py --correzione-7c prova2 prova2_lunghi
```

### Esito (misurato il 21 e 22/12/2026)

Windows, RTX 5080, temperatura 0, una esecuzione per cella. Regola calcolata sui 24 casi lunghi di prova2 e
prova2_lunghi (144 frasi giuste, 120 sbagliate per modello). Dettagli in `correzione_7c/correzione_7c.md`.

| Modello | Falsi positivi: dopo/prima (solo dopo/solo prima) | p | Oltre il taglio (68 frasi) | Entro il taglio (76 frasi) | Errori trovati: dopo/prima | La correzione funziona? |
|---|---|---:|---|---|---|---|
| `qwen3.5:9b` | 32/58 (17/43) | 0,0011 | 12/41 | 20/17 | 112/108 | **sì** |
| `qwen4:35b-a3b-q4_K_M` | 15/54 (8/47) | < 0,0001 | 5/44 | 10/10 | 118/103 | **sì** |

**La correzione funziona** per entrambi i modelli della regola. Il calo è tutto sulle frasi la cui riga stava oltre il
taglio della tabella, cioè sul difetto che si voleva correggere.

Confronto principale (prova2, 12 casi, `prova2/report.md`):

- **`qwen3.5:4b`: Verice migliora il modello.** Errori trovati 52/60 contro 33/60 (+31,7 punti, p = 0,0005); falsi
  positivi 34/72 contro 38/72.
- **`qwen3.5:9b`: non dimostrato.** Errori trovati 56/60 contro 50/60 (+10,0 punti, p = 0,18); falsi positivi 15/72
  contro 23/72.
- **Taratura fuori fascia:** su prova2 il 35B nudo trova l'86,7% degli errori, sopra il limite dell'85%. Casi e
  soglie non sono stati toccati.

Limiti:

1. **Sul 9B i rilievi si attenuano più che sparire.** Sulle 144 frasi giuste le segnalazioni deboli salgono da 40 a 63:
   sommate ai falsi positivi, da 98 a 95. Sul 35B il calo è reale, da 98 a 52.
2. **Deroghe usate correttamente (C4) con il 35B:** falsi positivi da 6 a 10 su 24, in controtendenza (7 solo dopo, 3 solo
   prima, p = 0,34: non dimostrato). Nei rilievi letti il testo della deroga c'è; il modello segna come «Errore» che la
   bozza non cita la scadenza o il controllo compensativo.
3. **Sul 4B nessun effetto visibile** (19/20 su 36): solo 6 casi, fuori dalla regola.
4. **Il controllo sulle assenze è scattato una volta con il 9B e mai con il 35B:** l'effetto è quasi tutto
   dell'estratto per righe, l'utilità del controllo non è dimostrata.
5. **Falsi positivi rimasti.** Letti a mano dopo la misura i 21 di 9B e 35B con Verice su prova2: in 16 il modello riporta il
   valore giusto e lo segna lo stesso come «Errore», per un'unità diversa ma equivalente (6) o perché la bozza non cita
   applicabilità, responsabile o condizioni della deroga (10). È un errore di giudizio, non di recupero.

Deviazioni:

- **Cella rifatta.** Il PC è andato in sospensione il 21/12 alle 22:30, durante d226 `verice_prima` del 35B: 36.608 s,
  un'affermazione fallita e due non verificate, nessuna eccezione. Il protocollo non prevedeva il caso. La cella è stata
  rifatta perché interrotta, non per il suo esito: l'originale (2 errori su 5, 4 falsi positivi su 6) penalizzava
  «Verice prima», cioè favoriva la correzione. Rifatta: 3 su 5 e 4 su 6. Con l'originale l'esito della regola non cambia
  (35B: falsi positivi 15/54, errori 118/102). Il record è in `prova2_lunghi/esecuzioni_fallite.jsonl` (non pubblicato).
- **Serie ripresa.** Dopo la sospensione il processo si è fermato; le ultime 8 celle (35B, d227-d230) e d226 sono del 22/12,
  con lo stesso codice e gli stessi pesi.
- **Commit nei report.** `impronte.json` e i report indicano `7ab18b5`, ma il codice della 7c era ancora fuori dal commit:
  è quello del commit che aggiunge questi file.

Un cambio a Verice per i punti rimasti si misura su semi nuovi, contando anche le segnalazioni deboli.

## Fase 7d: giudice tabellare e arbitrato (protocollo scritto il 22/12/2026, prima di misurare)

«Revisiona bozza» rivede la bozza due volte: sezione per sezione e affermazione per affermazione. Valutando le due
passate separatamente sulle uscite di prova2 e prova2_lunghi (22/12/2026, esplorativo, semi già letti) i falsi positivi
vengono quasi tutti dalla prima: 33 su 72, 38 su 180 e 18 su 180 (4B, 9B, 35B) contro 2, 0 e 0. La prima però trova
anche 5, 17 e 31 errori che la seconda manca, quindi non si può spegnere né far decidere al verdetto del modello.

Correzioni nel codice di Verice:

1. **Giudice tabellare** (`giudice_tabellare.py`). Prima del modello, un verdetto in codice su valore e frequenza, stato
   per coppia controllo/asset, applicabilità in due passi e deroga. Cerca in tutte le unità dei documenti. Si astiene
   se il soggetto non è uno solo, se nella frase resta una parola che non sa leggere, se la cella contiene altro oltre
   al valore, se la prosa in vigore tocca lo stesso attributo senza confermarlo, se la fonte è superata o visiva.
2. **Arbitrato** (`RevisoreBozza._arbitra`). Un rilievo «errore» che nomina solo frasi confermate **dal giudice** esce
   dalla sezione e si elenca in fondo, in «Rilievi ritirati dal programma», con la riga che lo smentisce. Se invece
   segnala un'omissione vera scende di grado: scadenza della deroga o controllo compensativo → «Lacuna»;
   applicabilità o responsabile → «Miglioramento». Un verdetto del modello non arbitra mai. Il giudizio di sezione
   non si tocca; se la sezione ha rilievi ritirati, una nota avverte che è stato scritto prima.
3. **Difetto corretto nel Livello 1:** soglia giusta e frequenza mai confrontata davano «supportata». Ora decide il
   modello. Questa correzione, e le quantità in lettere («una settimana», «mezz'ora»), valgono anche per `verice_7c`.

### Controllo senza modelli (22/12/2026, deterministico, una esecuzione)

| Semi | Frasi tabellari | Decise in codice | Verdetti sbagliati |
|---|---:|---:|---:|
| sviluppo 1-6 | 66 | 66 | 0 |
| 1001-1100 (50 medi, 50 lunghi) | 1.100 | 1.100 | 0 |

**Il 100% non è la quota attesa su documenti veri.** Il generatore usa poche frasi fisse e una sola disposizione delle
tabelle, e il giudice è stato scritto conoscendole. Su frasi e fonti scritte a mano, fuori dal generatore, la prima
versione dava 15 verdetti sbagliati o non sicuri su 79 prove e la seconda 6 su 44: tutti corretti, e tenuti come test
in `tests/test_verice_giudice_tabellare.py`. Quindi prova3 misura **quanto vale l'arbitrato quando il giudice riesce a
leggere le tabelle**, non quanto spesso ci riesce. Lo stesso vale per il confronto con il nudo, che non ha un giudice.

### Sviluppo (eseguito il 22/12/2026, prima di congelare prova3 e prova3_extra)

`verice` e `verice_7c` sui 6 casi di sviluppo, tre modelli, una esecuzione per cella, RTX 5080, 09:36-09:54 UTC, codice
finale. Uscite nella cartella di lavoro, non pubblicate (serie di sviluppo).

| Modello | Falsi positivi su 36: dopo/prima | p | Con le segnalazioni deboli: dopo/prima | p | Errori trovati su 30: dopo/prima | Ritirati, declassati (su frasi sbagliate) | Chiamate: dopo/prima | Tempo: dopo/prima |
|---|---|---:|---|---:|---|---|---:|---:|
| `qwen3.5:4b` | 1/11 | 0,0020 | 12/23 | 0,0010 | 30/29 | 10, 3 (0) | 36/100 | 123/201 s |
| `qwen3.5:9b` | 3/7 | 0,1250 | 11/13 | 0,5000 | 30/30 | 2, 7 (0) | 39/103 | 214/349 s |
| `qwen4:35b-a3b-q4_K_M` | 2/4 | 0,5000 | 9/11 | 0,5000 | 30/30 | 0, 4 (0) | 32/96 | 331/551 s |

- Nessuna frase peggiora: nessun falso positivo e nessuna segnalazione solo «dopo». Con 36 frasi giuste il test non può
  dimostrare un calo di 2 o 4.
- **Taratura fatta qui.** In un primo giro (09:12-09:31 UTC, stesse risposte del modello) due rilievi che segnalavano
  un'omissione vera senza dire «non cita» («esenzione incondizionata, ma vale solo fino alla migrazione») venivano
  ritirati invece che declassati. Corretto e rieseguito: cambiano solo quei due; i conteggi delle frasi sono identici.
- Dei falsi positivi rimasti (6), quattro vengono dal giudizio di sezione, che la 7d non tocca, e due da rilievi che
  nominano anche un controllo o un asset non confermato.
- **Potenza (stimata):** la condizione 3 qui sotto è quella a rischio per il 9B, perché un rilievo declassato resta una
  segnalazione debole. Con un calo di 2 frasi su 36 la potenza è circa 0,82 con 24 casi e circa 1 con 48; con 1 su 36
  circa 0,21 e 0,81 (binomiale, frasi indipendenti, nessun peggioramento). Per questo c'è prova3_extra. Il tasso viene da 36 frasi ed è molto incerto. Un «no»
  con la direzione giusta vuol dire **effetto non dimostrato**.

### Misura

- **Serie prova3:** semi 301-324 (12 medi, 12 lunghi), nuovi; generatore e correttore invariati. Per modello 144 frasi
  giuste e 120 sbagliate.
- **Bracci di prova3:** `nudo`, `verice_7c` (giudice e arbitrato spenti) e `verice`, con i tre modelli.
- **Serie prova3_extra:** semi 325-348 (12 medi, 12 lunghi), solo la coppia `verice_7c`/`verice`, solo 4B e 9B. Serve
  alla potenza della condizione 3; non entra nel confronto con il nudo. Si congela insieme a prova3.
- **La regola si calcola con `--fase-7d prova3 prova3_extra`:** per 4B e 9B sui 48 casi insieme (288 frasi giuste, 240
  sbagliate), per il 35B sui 24 di prova3. Le due serie si eseguono comunque tutte e due, qualunque cosa dica la
  prima; se manca un caso il confronto si mostra senza esito.
- **Stesse risposte del modello.** `verice_7c` e `verice` mandano gli stessi prompt: una chiamata identica nello stesso
  caso si fa una volta e si riusa, così il confronto misura solo il codice. I due bracci si eseguono e si riprendono
  insieme. Il tempo di ciascuno è quello che avrebbe avuto da solo (somma anche le chiamate riusate); quello d'orologio
  è in `tempo_orologio_s`.
- **Testo valutato:** la sezione «Rilievi ritirati dal programma» non è una segnalazione e il correttore non la legge.
  Le misure precedenti non hanno quella sezione e non cambiano.
- **Record:** ogni esecuzione conserva verdetti per affermazione, rilievi ritirati e declassati.
- **Esecuzioni cadute:** come nella 7c. Durante la serie il benchmark chiede a Windows di non sospendere il PC.

### Soglie

Per un modello **la 7d funziona** se, contro `verice_7c` sui suoi casi, valgono tutte e quattro:

1. i falsi positivi calano, test dei segni **p < 0,05**;
2. gli errori trovati non calano di più di **5 punti**;
3. calano con **p < 0,05** anche i falsi positivi **più le segnalazioni deboli**: il rumore deve sparire, non cambiare
   etichetta;
4. al massimo **1** rilievo ritirato o declassato riguarda una frase davvero sbagliata.

**La 7d riesce** se funziona per `qwen3.5:4b` **e** `qwen3.5:9b`. Il 35B si riporta con la stessa regola, ma parte da
pochi falsi positivi: un «no» può voler dire solo poca potenza.

**Secondari:** Verice contro nudo con la regola della 7b per 4B e 9B; affermazioni decise in codice; chiamate e tempo
per revisione.

```
python scripts/benchmark_ab_documenti_duri.py --serie sviluppo --bracci verice_7c verice --uscita <cartella>
python scripts/benchmark_ab_documenti_duri.py --congela
python scripts/benchmark_ab_documenti_duri.py --serie prova3
python scripts/benchmark_ab_documenti_duri.py --serie prova3_extra
python scripts/benchmark_ab_documenti_duri.py --fase-7d prova3 prova3_extra
```

### Esito (misurato il 22/12/2026)

prova3 e prova3_extra, 10:06-13:05 UTC, RTX 5080, una esecuzione per cella, codice del commit `0285775`. 312 esecuzioni
su 312, nessuna caduta o ripetuta, nessun caso mancante, nessuna deviazione dal protocollo. Dettagli in
`fase_7d/fase_7d.md`, `prova3/report.md` e `prova3_extra/report.md`.

| Modello | Falsi positivi: dopo/prima | p | Con le segnalazioni deboli: dopo/prima | p | Errori trovati: dopo/prima | Ritirati, declassati (su frasi sbagliate) | Funziona? |
|---|---|---:|---|---:|---|---|---|
| `qwen3.5:4b` (48 casi) | 29/117 su 288 | < 0,0001 | 121/199 | < 0,0001 | 240/222 su 240 | 96, 15 (0) | **sì** |
| `qwen3.5:9b` (48 casi) | 14/51 su 288 | < 0,0001 | 130/168 | < 0,0001 | 240/226 su 240 | 37, 17 (0) | **sì** |
| `qwen4:35b-a3b-q4_K_M` (24 casi) | 1/13 su 144 | 0,0005 | 35/52 | < 0,0001 | 120/114 su 120 | 6, 12 (0) | **sì** |

**La 7d riesce:** le quattro condizioni valgono per il 4B e per il 9B, e anche per il 35B. Nessuna frase peggiora in
nessun modello.

Secondari:

- **Contro il nudo (regola della 7b, 24 casi di prova3): Verice migliora entrambi i modelli.** 4B: errori 120/83 su 120,
  falsi positivi 14/64 su 144. 9B: errori 120/99, falsi positivi 8/56. Tutti con p < 0,0001.
- **Decise in codice:** 528 affermazioni su 576 (4B e 9B) e 264 su 288 (35B), cioè tutte quelle tabellari; restano al
  modello solo le frasi su dati assenti (A1). Nessun verdetto del giudice contraddice la verità del generatore.
- **Chiamate e tempo dei modelli, dopo/prima:** 4B 288/792 e 1101/1728 s; 9B 288/792 e 1656/2731 s; 35B 129/379 e
  2292/3236 s.

Controlli e limiti:

- **Il recall del 100% è del codice, non dei modelli**, e vale per questo generatore: il giudice è stato scritto
  conoscendone le frasi e le tabelle. Su documenti veri la quota decisa in codice sarà più bassa, di quanto non è misurato.
- **Il rumore resta alto.** Un rilievo, forte o debole, resta su 121 frasi giuste su 288 (42%) con il 4B e su 130 (45%)
  con il 9B. Le sole segnalazioni deboli non calano: 92/82 nel 4B, 116/117 nel 9B, 34/39 nel 35B.
- **Falsi positivi rimasti (44):** 13 vengono solo dal giudizio di sezione, 28 solo da rilievi non arbitrati, 3 da entrambi.
- **Segnalazioni ambigue** (unità che nominano più frasi): il correttore non dà loro un verdetto. Contandole come falsi
  positivi sulle frasi giuste (analisi aggiunta dopo la misura) il calo resta netto per 4B (67/138) e 9B (38/74), p <
  0,0001, ma non è dimostrato per il 35B (32/37, p = 0,06).
- **Rilievi ritirati con un'osservazione legittima:** almeno 7 su 139 dicevano anche che la bozza non cita la fonte o la
  sigla. Come «errore» erano sbagliati, ma l'osservazione ora si legge solo nell'elenco in fondo.
- **Dati assenti (A1):** invariati, la 7d non li tocca. Astensioni giuste 18/48 con il 4B, 36/48 con il 9B, 18/24 con il 35B.
- **Revisioni parziali**, uguali nei due bracci: 7/48, 11/48 e 1/24.

## Stato

- Protocollo, generatore e correttore scritti il 21/12/2026.
- Sviluppo eseguito il 21/12/2026: casi nella fascia giusta (35B nudo 73,3%, 4B nudo 60,0%, con il tetto di
  2048 token del nudo poi corretto).
- Prova congelata (`impronte.json`) ed eseguita il 21/12/2026; nudo rieseguito con il tetto corretto.
- Fase 7d: codice, test e protocollo scritti il 22/12/2026; sviluppo eseguito il 22/12/2026. prova3 e prova3_extra
  congelate dopo il commit `0285775` ed eseguite il 22/12/2026: la 7d riesce per 4B e 9B, e funziona anche per il 35B.
- Fase 7c: codice e test scritti il 21/12/2026; sviluppo eseguito il 21/12/2026 (nessuna taratura); protocollo
  aggiornato prima del congelamento (prova2_lunghi, esecuzioni cadute). prova2 e prova2_lunghi eseguite il 21 e
  22/12/2026: la correzione funziona per il 9B e il 35B.
