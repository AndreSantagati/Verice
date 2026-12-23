# Estrazione dei campi: protocollo della prova

**Stato: congelata il 23/12/2026.** Al momento del congelamento nessun modello è stato eseguito sulle
190 coppie e il codice della prova non esiste. Le impronte SHA-256 sono in
[impronte.json](impronte.json): questa pagina e i file delle coppie non si modificano più.

Domanda: se il modello estrae i campi di un obbligo e il confronto lo fa Python, Verice riconosce le
bozze che si scostano dalla fonte meglio del controllo di oggi, in cui il verdetto lo dà il modello?

## La regola di partenza

**Ogni scostamento dalla fonte è un errore**, anche quando il valore della bozza sembra più prudente.
Se la fonte dice «ogni 8 ore», «ogni 6 ore» è sbagliato quanto «ogni 10 ore».

| Etichetta | Significato | Esito del controllo di oggi |
|---|---|---|
| `coerente` | stesso contenuto, anche con altre parole o con una conversione esatta | `supportata` |
| `errore` | stesso obbligo, con **un** campo cambiato | `contraddetta` |
| `non_riferibile` | un altro obbligo: cambiano almeno due campi, e la fonte non permette di verificarlo | `non_trovata` |

Il confine fra `errore` e `non_riferibile` è una convenzione di questa prova, e il controllo di oggi non
è stato istruito a seguirla. Per questo le condizioni di riuscita usano **due classi**: `coerente` contro
`non coerente` (le altre due insieme). Le tre classi si riportano a parte.

## I bracci

| Braccio | Che cosa fa | Chiamate per coppia |
|---|---|---:|
| `oggi` | `verifica_affermazione` di `verifica_affermazioni.py`, senza modifiche | 1 |
| `campi` | **candidato**: estrazione dei campi, poi confronto in Python | 1 |
| `campi_libero` | come `campi`, ma prima il modello ragiona in testo libero (DCCD) | 2 |
| `comparatore_r3` | `valuta_vincolo_comparativo`, senza modello; solo riferimento | 0 |

Tutti ricevono la stessa bozza e lo stesso estratto della fonte, senza la fase di ricerca delle evidenze.

**Che cosa estrae `campi`.** In una sola chiamata il modello vede bozza e fonte e compila: soggetto,
azione, oggetto, destinatario, obbligo (deve, dovrebbe, può, divieto), operatore, valore, unità, evento
da cui decorre, condizioni ed eccezioni. Per ogni campo copia alla lettera il passo della bozza e quello
della fonte, e indica una relazione: `uguale`, `diverso`, `assente_in_bozza`, `assente_in_fonte`.

**Che cosa decide Python.**

1. Se un passo citato non si trova alla lettera nel suo testo, il controllo **si astiene**.
2. Per numeri, unità, operatori e obbligo la relazione la calcola Python e prevale su quella del modello.
   Sono uguali solo le conversioni esatte: 2 settimane e 14 giorni sì, un mese e 30 giorni no.
3. Nessun campo diverso: `coerente`. Un campo diverso: `errore`. Due o più, di cui almeno uno fra
   soggetto, azione, oggetto, destinatario, evento e condizioni: `non_riferibile`; altrimenti `errore`.
   Valore e unità contano come un campo solo.

Astensione, JSON non valido e tempo scaduto valgono «non deciso» in tutti i bracci. All'utente
un'astensione si mostra sempre come «non verificato, da controllare a mano».

## Le coppie

[coppie.json](coppie.json): **190 coppie da 66 clausole reali**, due o tre per clausola.

| | `coerente` | `errore` | `non_riferibile` | Totale |
|---|---:|---:|---:|---:|
| Norme UE e NIST | 49 | 83 | 28 | 160 |
| Foglietti illustrativi | 9 | 17 | 4 | 30 |
| **Totale** | **58** | **100** | **32** | **190** |

124 coppie sono in italiano e 66 in inglese. Fonti: GDPR, NIS2, DORA, regolamenti (UE) 2024/2690 e
2025/301, NIST SP 800-63B-4, foglietti EMA di Eliquis e Xarelto. Indirizzo, data di scaricamento e
SHA-256 di ogni file sono in `coppie.json`.

| Tipo | Che cosa cambia | N. | | Tipo | Che cosa cambia | N. |
|---|---|---:|---|---|---|---:|
| E1 | valore | 22 | | C1 | quasi alla lettera | 5 |
| E2 | unità | 6 | | C2 | conversione esatta | 19 |
| E3 | operatore o limite | 12 | | C3 | parafrasi | 34 |
| E4 | obbligo, facoltà, negazione | 13 | | N1 | altra norma, tema vicino | 3 |
| E5 | soggetto, destinatario, oggetto | 11 | | N2 | stesso documento, altro obbligo | 29 |
| E6 | evento o momento | 14 | | | | |
| E7 | condizione o eccezione | 16 | | | | |
| E8 | conversione non esatta | 6 | | | | |

- `fonte` è testo ufficiale copiato alla lettera; « […] » separa due passi della stessa disposizione.
- Le bozze citano il documento ma non l'articolo, che altrimenti sarebbe una scorciatoia. Il riferimento
  completo è in `riferimento` e **non va dato ai modelli**, come `tipo`, `etichetta` e gli `span_*`.
- Non ci sono conversioni fra ore e giorni nelle bozze `coerente`: nel diritto UE i termini in ore e
  quelli in giorni si calcolano in modo diverso (regolamento 1182/71).

Controlli automatici già passati: ogni estratto si trova alla lettera nel file scaricato, ogni coppia
`errore` indica il passo cambiato nella fonte e nella bozza, nessun doppione.

**Controllo alla cieca (23/12/2026).** Una persona diversa dall'autore ha etichettato 40 coppie senza
vedere le etichette: **40 concordi su 40** (20 `errore`, 12 `coerente`, 8 `non_riferibile`). Le risposte
sono in [controllo_cieco.md](controllo_cieco.md). Con questo campione restano plausibili fino a circa 12
etichette sbagliate su 190 (95%, come se l'estrazione fosse casuale semplice). Il campione non conteneva
coppie E2, E8 e N1. Le 6 coppie E8 (P007, P061, P085, P091, P114, P168) sono state confermate come
`errore` dalla stessa persona, ma **non alla cieca**: un mese non equivale a 30 giorni, e «due volte al
giorno» non equivale a «esattamente ogni 12 ore».

[sviluppo.json](sviluppo.json) contiene 20 coppie inventate. Prompt e codice si mettono a punto **solo**
su queste.

## Esecuzione

- Modelli: `qwen3.5:4b` e `qwen3.5:9b`, temperatura 0, seme fisso, stesse opzioni in tutti i bracci,
  una corsa sola.
- 1.520 chiamate in tutto. Tempo stimato, non misurato: 45-100 minuti di GPU.
- Si parte solo a GPU libera: un'altra misura in corso falserebbe i tempi di entrambe.
- Per ogni chiamata si salvano risposta grezza, tempo e token. Un errore di rete si ripete una volta; una
  risposta sbagliata non si ripete.

## Quando l'idea passa

Per il braccio `campi`, tutte insieme, su ciascun modello:

1. **zero** coppie `errore` dichiarate `coerente`, su 100;
2. verdetti sbagliati al massimo **9 su 190** (5%), a due classi;
3. almeno **114 coppie decise su 190** (60%), e in particolare almeno **35 delle 58** `coerente`
   riconosciute e almeno **60 delle 100** `errore` segnalate come non coerenti;
4. meglio di `oggi` **per clausola**: si contano le clausole in cui uno dei due ha più risposte giuste a
   due classi (chi si astiene non ha risposto giusto), con test dei segni bilaterale e p < 0,05.
   Per esempio 18 a 7.

La seconda parte della condizione 3 serve a non premiare chi risponde sempre «non coerente» e si astiene
quando la bozza è giusta. Il test è per clausola perché le coppie della stessa clausola non sono
indipendenti.

| Esito | Decisione |
|---|---|
| passa su entrambi i modelli | si progetta la funzione in Verice |
| passa solo sul 9B | la funzione si attiva dal 9B in su |
| passa solo sul 4B | non conclusivo: servono coppie nuove |
| non passa | la proposta si abbandona e resta il controllo di oggi |

Se passa `campi_libero` e non `campi`, è un'ipotesi da provare su coppie nuove, non una riuscita.

**Si riportano comunque, senza soglia:** risultati a tre classi, per tipo, per lingua e per i soli
farmaci; E1 separato fra valore più alto e più basso; se il campo segnalato è quello giusto; tempo e
chiamate per coppia; differenza fra `campi` e `campi_libero`.

## Ordine dei passi

1. **Fatto.** Controllo alla cieca di 40 coppie da parte di una persona che non le ha scritte. Ogni disaccordo o
   «?» si risolve sul testo. Con tre o più, o con due dello stesso tipo, si rileggono tutte le coppie dei
   tipi coinvolti.
2. **Fatto.** Congelamento: SHA-256 di questa pagina, `coppie.json`, `sviluppo.json` e
   `controllo_cieco.md` in `impronte.json`.
3. Codice e prompt, messi a punto su `sviluppo.json`, poi congelati anch'essi.
4. Una corsa sulle 190 coppie. Il codice si rifiuta di partire se un'impronta non torna.

Dopo il passo 2 le etichette non cambiano. Un errore scoperto più tardi si dichiara nel rapporto, con il
risultato calcolato nei due modi.

## Riferimenti già noti

Calcolati sulle coppie il 23/12/2026, senza modelli:

| | A due classi, su 190 |
|---|---|
| rispondere sempre «non coerente» | 132 giuste |
| miglior soglia sulle sole parole in comune, scelta a posteriori | 139 giuste |
| `comparatore_r3` | 21 giuste, 20 sbagliate, 149 non decise |

Dei 20 sbagliati del comparatore, 19 sono bozze alterate dichiarate `coerente`. Il comparatore non va
corretto guardando queste coppie.

## Limiti

- Coppie, etichette e regola di verdetto hanno lo stesso autore, un modello linguistico (Claude). La
  regola del braccio `campi` ricalca quella delle etichette e lo favorisce. Il controllo alla cieca e le
  due classi riducono il problema, non lo eliminano.
- Gli estratti sono brevi e già quelli giusti. La prova non dice nulla sulla ricerca delle evidenze né
  sui documenti lunghi.
- Zero errori su 100 indica un tasso sotto il 3% circa (95%), e meno solidamente di così, perché le
  coppie sono raggruppate per clausola. Sui 17 errori dei farmaci il limite sale al 16%: **questa non è
  una validazione clinica**.
- I modelli possono conoscere già le norme.
- N1 ha solo 3 coppie: non se ne trae alcuna conclusione.
- I PDF dell'EMA cambiano nel tempo: fa fede lo SHA-256. Le condizioni di riuso dei testi EMA **non sono
  state verificate** e vanno controllate prima di pubblicare questa cartella.
