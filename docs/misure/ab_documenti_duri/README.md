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
  sono in `prova/esecuzioni.jsonl` (campo `versione_nudo`).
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

## Stato

- Protocollo, generatore e correttore scritti il 21/12/2026.
- Sviluppo eseguito il 21/12/2026: casi nella fascia giusta (35B nudo 73,3%, 4B nudo 60,0%, con il tetto di
  2048 token del nudo poi corretto).
- Prova congelata (`impronte.json`) ed eseguita il 21/12/2026; nudo rieseguito con il tetto corretto.
