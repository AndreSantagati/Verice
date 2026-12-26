# Fase 1: protocollo della misura

Domanda: se ogni valore deve portare la frase che lo dimostra, un modello piccolo fa meno errori
**silenziosi**, senza sommergere l'utente di conferme? Soglie e controlli sono scritti qui e in
`scripts/prova_fase1.py` prima di vedere i casi.

## I tre bracci

| Braccio | Che cosa cambia |
|---|---|
| `nudo` | solo le istruzioni |
| `vincolato` | stesse istruzioni, schema JSON imposto (come Verice oggi) |
| `prova` | in più la frase che dimostra ogni valore, poi un controllo deterministico |

Testo, regole, modello e temperatura (0) sono uguali. Il rapporto aggiunge una quarta riga,
«Vincolato + controllo», calcolata senza altre chiamate: dice se il merito è della prova richiesta
o basta il controllo. Nel braccio `prova` i campi `osservato` li legge un programma, e il modello
non li riceve.

## Quando l'idea passa

Per ogni modello e ogni dominio, tutte insieme:

1. errori silenziosi al massimo **un terzo** del migliore fra `nudo` e `vincolato`;
2. omissioni e risposte scartate non superiori a quelle dello stesso braccio;
3. in revisione meno del **20%** dei campi;
4. mediana entro **10 secondi** a testo, da giudicare sul PC senza scheda video;
5. almeno **60 testi**, e almeno 5 errori silenziosi nel braccio di confronto. Altrimenti
   l'esito è «non conclusivo», non «passa».

Se non passa, il kernel non si costruisce.

I campi `scelto` con una frase valida qui contano come accettati, per misurare quanto sbagliano:
il rapporto li mostra anche a parte.

## Formato dei casi

Un file per dominio in `fase1_casi/`, con `dominio`, `descrizione`, `campi` e `casi`. Ogni campo ha:

- `tipo`: `testo`, `numero`, `data`, `scelta` o `lista_osservati`;
- `prova`: `citato`; `scelto` per le scelte; `osservato` per le liste;
- `unita` per i numeri, `valori` per le scelte, `riconosci` (`ip`, `dominio`, `hash`, `cve`) per le
  liste;
- `descrizione`, facoltativa ma consigliata: una riga che spiega il campo al modello, uguale in
  tutti i bracci. Nelle prove del banco (3 testi, altro dominio) un nome ambiguo senza
  descrizione bastava a far saltare il dato a un 4B.

Ogni caso ha `id`, `categoria`, `testo` e `atteso`, con tutti i campi (`null` se il dato manca).
Solo dati inventati: questi file sono pubblici.

## Come si esegue

```
python scripts/prova_fase1.py --valida
python scripts/prova_fase1.py --modelli granite4.2:3b qwen3.5:4b lfm3:1.7b
```

1. `--valida` segnala anche gli attesi che il testo non contiene. Si correggono **prima** della
   misura: dopo, l'impronta dei casi cambia e la ripresa si rifiuta.
2. Se il giro si interrompe, si rilancia lo stesso comando e riparte da dove era.
3. Il giro di prova con `--limite 3` va scritto altrove, con `--uscita`.
4. Risposte (`.jsonl`) e rapporto (`.md`) finiscono in `fase1_risultati/`.

In tutta `docs/misure/` le risposte grezze (`.jsonl`) restano sul computer di chi misura e non si pubblicano: qui
ci sono casi, risultati aggregati e rapporti.

Prima di cambiare il controllo dopo una misura servono casi nuovi: ritoccarlo sugli stessi testi
misurerebbe la memoria di chi lo scrive.
