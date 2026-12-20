# Dove gira un modello, e la prova di avvio

Verice sceglie il modello in due passi: una stima prima di scaricarlo, una prova vera dopo.

## La stima (`hardware.adattamento`)

Dal migliore al peggiore:

| Valore | Significato |
|---|---|
| `gpu` | Entra tutto nella VRAM, o nella memoria che macOS concede alla GPU. |
| `moe_offload` | Mixture of experts: una parte degli esperti sta nella RAM, il resto sulla scheda video. |
| `mista` | Diviso per strati interi fra scheda video e processore: più lento. |
| `cpu` | Solo processore. |
| `non_entra` | La memoria non basta. |

`moe_offload` compare solo se:

- c'è una scheda video dedicata;
- i metadati dichiarano degli esperti (i soli parametri attivi non bastano: `gemma4:e4b` non ne ha);
- la parte senza esperti, la cache KV e i buffer stanno nella VRAM utile;
- gli esperti rimasti fuori occupano al massimo il 70% della RAM utile;
- il motore lo sa fare (`motori.esperti_in_ram`): Ollama dalla 0.40.21, pesi GGUF, nessun `num_gpu`
  fissato nel modello. È stato visto nei log solo su Windows con NVIDIA; altrove è un'ipotesi.

I pesi sono «letti dal file» quando Verice può aprire il GGUF, altrimenti «stimati». La velocità è
sempre stimata, e solo come fascia.

## La prova (`prova_avvio.py`)

Parte da sola dopo un download fatto da Verice. Per gli altri modelli c'è «Prova» in «Il tuo computer»,
nella Modalità avanzata. Se intanto arriva un messaggio, la prova si ferma.

| Verifica | Passa se |
|---|---|
| Avvio | Il modello si carica e risponde entro 5 minuti. |
| Lettura, su circa 2.000 token | Almeno 100 token al secondo (soglia scelta, non misurata). |
| Scrittura | Almeno 8 token al secondo. |
| JSON | Rispetta uno schema che il prompt non nomina. |
| Strumenti | Nome e argomenti esatti, per uno strumento finto che non viene mai eseguito. |

Si comincia dalla finestra più grande che la stima ammette (32K, 16K o 8K). Che cosa succede dopo
dipende dalla causa:

| Problema | Reazione |
|---|---|
| Memoria insufficiente | Finestra più piccola; se nessuna va bene, un altro modello. |
| Lento, con una parte fuori dalla VRAM | Finestra più piccola, ma solo per la chat. |
| Lento per altri motivi | Segnalato, e proposto un modello più leggero. |
| JSON non rispettato | In coda per Analisi di sicurezza e Rapporto di rischio. |
| Strumenti rotti | Solo un avviso. |
| Altro errore all'avvio | Un altro modello. |

Un altro modello vuol dire uno già installato. Se non c'è, Verice ne propone uno da scaricare e aspetta
il clic. Un modello andato male si usa comunque se è l'unico, e la nota lo dice.

L'esito sta in `calibrazione_modelli.json`, nella voce del modello, sotto `prova_avvio`. Non vale più se
cambiano i pesi, il motore, il tipo di cache KV o l'hardware. Se cambia solo la versione del motore
resta valido, segnato «da riprovare».

## Perché un «lento» si misura due volte

Su una RTX 5080 (18/12/2026, Ollama 0.40.24, cache KV q8_0, finestra 32K), `gemma4:12b`:

| Quando | Lettura, token/s | Scrittura, token/s |
|---|---|---|
| Prima esecuzione dopo l'aggiornamento di Ollama (1 chiamata) | 44 | 12 |
| Poco dopo, modello ricaricato (6 chiamate) | 2.869-3.734 | 72-73 |

Con una misura sola, un modello veloce sarebbe risultato lento proprio dopo il download. La causa esatta
non è stata accertata.

## Esiti su modelli veri

Stessa macchina e stesso giorno, finestra 32K, **una esecuzione per modello**: dicono che la prova
funziona, non sono un confronto di velocità.

| Modello | Esito | Lettura | Scrittura | Memoria (di cui VRAM), GiB | JSON | Strumenti |
|---|---|---|---|---|---|---|
| `gemma4:12b` | funziona | 2.938 | 73 | 7,6 (7,6) | sì | corretti |
| `gemma4:26b-a4b-it-qat` | funziona | 354 (a freddo) | 99 | 14,7 (12,1) | sì | corretti |
| `qwen4:35b-a3b-q4_K_M` | funziona | 519 (a freddo) | 27 | 34,3 (12,4) | sì | corretti |
| `gpt-oss:latest` | funziona | 175 (a freddo) | 142 | 11,9 (11,9) | sì | corretti |
| `phi4-reasoning:latest` | funziona | 2.467 | 43 | 14,1 (13,4) | sì | non previsti dal modello |

## Problemi noti dei motori

`problemi_noti.json` elenca i difetti corretti da una versione successiva, ognuno con la nota di rilascio
ufficiale e la data in cui è stata letta. Se la versione installata è precedente e un modello è toccato,
Verice lo dice prima che un'analisi fallisca. Se la versione non si conosce, nessun avviso.
