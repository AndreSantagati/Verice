# Memoria di casi: protocollo della prova

Domanda: un modello piccolo, che prima di rispondere vede casi simili già risolti, batte un modello
grande da solo? E serve davvero il modello, o basta un classificatore classico? Soglie e confini sono
scritti qui e negli script prima di misurare.

## I compiti

| Compito | Testo | Risposta giusta, da chi | Ruolo |
|---|---|---|---|
| `debolezza` | descrizione di una vulnerabilità | codice CWE, da chi la pubblica o da NVD | verdetto |
| `gravita` | descrizione di una vulnerabilità | fascia CVSS, da chi la pubblica o da NVD | verdetto |
| `tecnica` | frase su un gruppo o un malware | tecnica ATT&CK, dagli analisti MITRE | verdetto |
| `richiami` | motivo del richiamo di un alimento, farmaco o dispositivo | classe di rischio, dalla FDA | controllo |

`richiami` non c'entra con la sicurezza informatica: è un giudizio di rischio dato da esperti. Non entra
nel verdetto, ma dice se il metodo vale fuori da quel dominio.

Ogni compito ha tre parti separate per data: **memoria**, poi **sviluppo**, poi **prova**. La memoria
è sempre più vecchia dei casi da risolvere. Le date sono in `prepara.py`, le quantità in `impronte.json`.

## I bracci

| Braccio | Che cosa riceve |
|---|---|
| `voto` | nessun modello: l'etichetta più frequente fra gli 8 casi più simili |
| `classificatore` | nessun modello: classificatore lineare addestrato sulla stessa memoria |
| `nudo` | il modello, senza elenco delle etichette (solo `debolezza` e `tecnica`) |
| `elenco` | il modello, con le etichette e il loro nome (al massimo le 120 più frequenti) |
| `ragiona` | come `elenco`, con il ragionamento acceso; solo per il modello grande, su meno casi |
| `simili` | il modello, con gli 8 casi più simili |
| `confine` | il modello fa da arbitro: 4 precedenti per ciascuna delle due etichette proposte dal classificatore |

## Quando passa

Un compito passa se il candidato (un modello fino a 12B con memoria) soddisfa **tutte** le condizioni:

1. batte il grande da solo, nel suo braccio migliore: test dei segni sugli stessi casi, p < 0,05;
2. supera di almeno **5 punti** il migliore fra `voto` e `classificatore`;
3. quando risponde ha ragione almeno nel **95%** dei casi, e risponde ad almeno **metà**.

L'idea passa se passano almeno **2 compiti su 3**. Il braccio `confine` si tiene solo se batte `simili`
su tutti i compiti insieme, p < 0,05. Se non passa, in Verice non si costruisce.

## Contro l'autoinganno

- Modello, braccio, regola e soglia di astensione si scelgono sullo **sviluppo** e si congelano in
  `scelte.json`. La prova si fa **una volta sola**, intera.
- Le risposte già scritte nel testo si tolgono: NVD, per esempio, riporta a volte «security severity: High».
- I testi che differiscono solo per numeri e versioni contano una volta.
- I 300 casi della prova preliminare stanno in `gia_visti.json` e sono esclusi.
- Di ogni modello si registra l'impronta dei pesi, non solo il nome: lo stesso tag può cambiare.

## Esito: non passa

Fermata dopo lo sviluppo, il 2026-12-16. Per `gravita` e `tecnica` il candidato non ha una soglia di
astensione con il 95% di risposte giuste: la condizione 3 era persa su due compiti, e ne devono passare
due su tre. **La prova finale non è stata eseguita.** Questi numeri vengono dai casi di sviluppo, quindi
sono ottimisti per i modelli scelti.

| Compito | Classificatore | 26B, `elenco` | Candidato fino a 12B, con memoria | Contro il classificatore | Contro il 26B `elenco` |
|---|---|---|---|---|---|
| `debolezza` | 211/300 | 180/300 | 194/300, `gemma4:12b` `confine` | 19 a 36, p = 0,03 | 46 a 32, p = 0,14 |
| `gravita` | 194/300 | 149/300 | 200/300, `gemma4:12b` `simili` | 50 a 44, p = 0,61 | 84 a 33, p < 0,001 |
| `tecnica` | 123/235 | 114/235 | 128/235, `gemma4:e4b` `confine` | 14 a 9, p = 0,41 | 44 a 30, p = 0,13 |
| `richiami` | 203/252 | 158/252 | 200/252, `gemma4:e4b` `simili` | 22 a 25, p = 0,77 | 60 a 18, p < 0,001 |

«19 a 36» vuol dire: 19 casi giusti solo per il candidato, 36 solo per il rivale.

- Nessun modello, nemmeno il 26B con la memoria, batte il classificatore in modo significativo.
- `confine` non batte `simili` con nessun modello: far arbitrare il modello non aggiunge nulla.
- Su `debolezza` il classificatore, tacendo quando è incerto, ha ragione 118 volte su 124 e copre il 41% dei casi.

## Che cosa ha insegnato la prova preliminare

300 vulnerabilità, compito `debolezza`, 2026-12-16, MacBook Pro M5 Pro. Il classificatore, aggiunto
dopo, ha ribaltato la conclusione: con la memoria i modelli migliorano molto, ma meno di lui.

| Chi risponde | Da solo | Con 8 casi simili |
|---|---|---|
| `gemma4:e4b` | 117 | 190 |
| `qwen3.5:4b` | 74 | 186 |
| `gemma4:12b` | 145 | 210 |
| `gemma4:26b-a4b-it-qat` | 163 | 207 |
| voto, senza modello | – | 173 |
| **classificatore, senza modello** | – | **225** |

## Come si esegue

```
python docs/misure/memoria_casi/prepara.py          # scarica i casi; l'unico passo che usa internet
python docs/misure/memoria_casi/prova.py sviluppo   # tutti i bracci; si può interrompere e riprendere
python docs/misure/memoria_casi/prova.py scegli     # congela le scelte
python docs/misure/memoria_casi/prova.py prova      # una volta sola
```

Il braccio `ragiona` costa circa 17 secondi a caso su un MacBook Pro M5 Pro, e spesso non conclude entro
3.072 token. Riceve quindi i primi 40 casi di ogni compito sullo sviluppo, e 100 nella prova, dove però si
esegue solo se sullo sviluppo è risultato il modo migliore di usare il modello grande.

I testi restano in `~/.cache/verice_memoria_casi`, fuori dalla repository. NVD corregge le sue schede nel
tempo: chi scarica in un altro giorno può ottenere impronte diverse. Per ripetere la misura su un altro
computer si copia quella cartella.

## Limiti

Testi brevi e quasi tutti in inglese; etichette decise da persone diverse, non sempre d'accordo fra loro.
`tecnica` usa le frasi degli analisti MITRE, non i rapporti originali. Nessun compito misura la chat, la
scrittura di un rapporto o il codice.
