# Fase 1: stato con prova, confronto a tre bracci

Misura del 2026-12-16 · Windows, Intel(R) Core(TM) i5-14500, 15.7 GiB di RAM, fascia T1
Banco `7c20bb1d0aa254e1` · casi carte_di_casa `9bf497cf75bc48a6`, cti `f9211602c762531b`

Errore silenzioso: un valore sbagliato accettato senza avvisare. Omissione: un valore presente nel testo che risulta assente. Entrambi i conti sono sui campi, non sui testi.

## Verdetto

| Modello | Dominio | Esito | Motivi |
|---|---|---|---|
| gemma4:e4b | carte_di_casa | **non conclusivo** | mancano dei bracci: vincolato, prova |
| gemma4:e4b | cti | **non conclusivo** | mancano dei bracci: vincolato, prova |

Soglie fissate prima: errori silenziosi al massimo un terzo del miglior braccio senza prova, omissioni non in aumento, revisione sotto il 20% dei campi, mediana entro 10 s, almeno 60 testi per dominio. I tempi valgono per questo computer.

## gemma4:e4b · carte_di_casa (60 testi)

| Braccio | Giusti | Errori silenziosi (95%) | Omissioni | In revisione | di cui giusti | Scartati | Mediana | Token scritti |
|---|---|---|---|---|---|---|---|---|
| Nudo | 233/300 | 61 (16.2%–25.2%) | 6 | 0 (0%) | 0 | 0 | 2.8 s | 53 |

## gemma4:e4b · cti (60 testi)

| Braccio | Giusti | Errori silenziosi (95%) | Omissioni | In revisione | di cui giusti | Scartati | Mediana | Token scritti |
|---|---|---|---|---|---|---|---|---|
| Nudo | 297/300 | 0 (0.0%–1.3%) | 3 | 0 (0%) | 0 | 0 | 3.2 s | 58 |
